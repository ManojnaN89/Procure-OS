"""Read ERP feeds and persist audited runs with one outcome per source row."""

import json
from collections import defaultdict, deque
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from p2p.agents import autopilot
from p2p.config import get_settings
from p2p.erp import dynamics365, entity_import, external_ref, freshness, master_sync, open_orders, uom
from p2p.erp.base import ENTITIES, LEGACY_ENTITIES, ErpConnector, PullResult, checked_at, export_timestamp, filenames
from p2p.erp.entity_import import ImportContext, Outcome
from p2p.erp.folder import FolderErp
from p2p.erp.odoo import OdooErp, source_config
from p2p.erp.rest import RestErp
from p2p.erp.sap import DRIVER as SAP_DRIVER
from p2p.erp.sap import SYSTEM as SAP_SYSTEM
from p2p.erp.sap import SapErp, source_identity
from p2p.erp.simulated import SimulatedErp, enabled_entities, files_held
from p2p.formulas.calendar import business_now, business_today
from p2p.formulas.money import round_money, to_decimal
from p2p.masters import bom_import
from p2p.platform import audit, settings, tenants
from p2p.platform.sod import Actor
from p2p.receiving import stock as stock_service
from p2p.requests import demand_list

DEFAULT_NAME = "ERP"  # a company that names no connection gets its system's own word, never a demo's
DEFAULT_SYSTEMS = {"simulated": SimulatedErp.system, "sftp": FolderErp.system, "api": RestErp.system}
QTY = Decimal("0.0001")
LABELS = {
    "item_master": "the item master",
    "bom": "the bills of materials",
    "stock": "stock on hand",
    "open_po": "the open orders",
    "production_plan": "the production plan",
}  # what a run's note calls the entity that failed, in words a person reads


def default_system(kind: str) -> str:
    """What a connection of this kind is called when nobody names the system behind it."""
    return DEFAULT_SYSTEMS.get(kind, "ERP")


def external_system(connection: dict[str, Any]) -> str:
    """The name a key from this connection is kept under: its own when its config gives one, else its connector."""
    config = connection.get("config") or {}
    if connection["kind"] == "api" and config.get("driver") == dynamics365.DRIVER:
        return dynamics365.source_identity(config)
    if connection["kind"] == "api" and config.get("driver") == SAP_DRIVER:
        try:
            return source_identity(config)
        except ValueError as exc:
            raise ErpError(str(exc)) from None
    named = str(config.get("external_system") or "").strip()
    return named or f"erp:{connection['kind']}"


class ErpError(Exception):
    """The connection or the event makes no sense (no dataset yet, no open order, nothing to retry)."""


class InvalidSync(ErpError):
    """An invalid entity selection."""


# ---- the connection ---------------------------------------------------------------------------------------------


def _default_dataset(slug: str | None) -> Path | None:
    """The dataset of the demo company this tenant is, or None when no profile describes it. Never another company's."""
    if not slug:
        return None
    try:
        from p2p.platform import demo  # noqa: PLC0415 - the generators are not loaded unless a connection is made

        return demo.dataset_for(slug)
    except Exception:  # noqa: BLE001 - no profile, no dataset: the caller sets the folder instead
        return None


def ensure_connection(
    db: Session,
    actor: Actor,
    *,
    slug: str | None = None,
    dataset: Path | None = None,
    name: str | None = None,
    system: str | None = None,
    exported_at: datetime | None = None,
) -> int:
    """The company's ERP connection, made once. Nothing passed: this tenant's own demo dataset, when it has one.
    `name` and `system` label the connection; without them it is called after its connector, never after a demo company."""
    found = db.execute(text("select id, kind, config from erp_connection order by id limit 1")).mappings().first()
    folder = Path(dataset) if dataset is not None else _default_dataset(slug)
    config = {"dataset": str(folder)} if folder is not None else {}
    if folder is not None and exported_at is not None:
        config["exported_at"] = exported_at.isoformat()
    if found is not None:
        # the dataset is the simulated ERP's folder; a real connection's own config is never overwritten by it
        if folder is not None and found["kind"] == "simulated" and not (found["config"] or {}).get("dataset"):
            db.execute(
                text("update erp_connection set config = cast(:c as jsonb) where id = :i"),
                {"c": json.dumps(config), "i": found["id"]},
            )
            audit.record(
                db, actor, "erp.connection", "erp_connection", found["id"],
                after=config, reason="the folder the simulated ERP reads",
            )  # fmt: skip
            db.commit()
        _schedule(db, slug, int(found["id"]))
        return int(found["id"])
    shown_name, shown_system = name or DEFAULT_NAME, system or default_system("simulated")
    made = db.execute(
        text(
            "insert into erp_connection (name, system, kind, schedule, status, config) "
            "values (:n, :s, 'simulated', 'daily 05:00', 'connected', cast(:c as jsonb)) returning id"
        ),
        {"n": shown_name, "s": shown_system, "c": json.dumps(config)},
    ).scalar_one()
    audit.record(
        db, actor, "erp.connection", "erp_connection", made,
        after={"name": shown_name, "system": shown_system, "kind": "simulated", "schedule": "daily 05:00", **config},
        reason=f"the ERP connection for {slug}" if slug else "the ERP connection",
    )  # fmt: skip
    _seed_policy(db, actor, int(made))
    db.commit()
    _schedule(db, slug, int(made))
    return int(made)


def _seed_policy(db: Session, actor: Actor, connection_id: int) -> None:
    from p2p.erp import jobs

    jobs.seed(db, actor, connection_id)


def _schedule(db: Session, slug: str | None, connection_id: int) -> None:
    """A folder-drop or API connection is pulled every morning; the simulated ERP is left to Sync now."""
    if slug is None:
        return
    from p2p.erp import jobs  # noqa: PLC0415 - jobs pulls this module for the sync itself

    jobs.schedule(db, slug, connection_id)


def set_connection(
    db: Session,
    actor: Actor,
    *,
    tenant: str,
    kind: str,
    name: str | None = None,
    system: str | None = None,
    config: dict[str, Any] | None = None,
    client_secret: str | None = None,
) -> int:
    """Point the company's one connection at another system (a folder drop or an API), audited. A change of kind is
    the platform team's act, so the kinds are checked here rather than left to the table's constraint alone."""
    if kind not in ("simulated", "sftp", "api"):
        raise ErpError(f"there is no connector for a {kind} ERP; it is simulated, sftp or api")
    values = dict(config or {})
    bootstrap_from = values.pop("bootstrap_from", None)
    dynamics = values.get("driver") == dynamics365.DRIVER
    if dynamics and kind != "api":
        raise ErpError("Use an API connection for Dynamics.")
    if client_secret is not None and not dynamics:
        raise ErpError("A client secret can only be saved for a Dynamics connection.")
    if kind == "api" and values.get("driver") == "odoo":
        try:
            values = source_config({key: value for key, value in values.items() if key != "checkpoint_generation"})
        except ValueError as exc:
            raise ErpError(str(exc)) from None
        system = OdooErp.system
    elif kind == "api" and values.get("driver") == SAP_DRIVER:
        try:
            source_identity(values)
        except ValueError as exc:
            raise ErpError(str(exc)) from None
        system = SAP_SYSTEM
    elif dynamics:
        try:
            values = dynamics365.source_config(values)
        except ValueError as exc:
            raise ErpError(str(exc)) from None
        system = dynamics365.SYSTEM
    if kind == "sftp" and not str(values.get("folder") or "").strip():
        raise ErpError('a folder connection needs the folder the ERP\'s export is dropped in (config: {"folder": ...})')
    row = db.execute(text("select id from erp_connection order by id limit 1")).scalar()
    shown = {"kind": kind, "name": name or DEFAULT_NAME, "system": system or default_system(kind), "config": values}
    if row is None:
        stored = _dynamics_config(values, {}, client_secret) if dynamics else values
        if values.get("driver") == "odoo":
            values["checkpoint_generation"] = uuid4().hex
        row = db.execute(
            text(
                "insert into erp_connection (name, system, kind, schedule, status, config) "
                "values (:n, :s, :k, 'daily 05:00', 'connected', cast(:c as jsonb)) returning id"
            ),
            {"n": shown["name"], "s": shown["system"], "k": kind, "c": json.dumps(stored)},
        ).scalar_one()
        action, before = "erp.connection", None
    else:
        db.execute(text("select pg_advisory_xact_lock(hashtext(:key))"), {"key": f"erp-connection:{row}"})
        before = dict(
            db.execute(text("select name, system, kind, config from erp_connection where id = :i"), {"i": row})
            .mappings()
            .one()
        )
        previous_config = before["config"] or {}
        if previous_config.get("driver") == "odoo" or values.get("driver") == "odoo":
            changed_scope = external_system(dict(before)) != external_system(shown) or previous_config.get(
                "baseline", ""
            ) != values.get("baseline", "")
            if changed_scope:
                db.execute(text("delete from erp_sync_observation where connection_id = :i"), {"i": row})
            if values.get("driver") == "odoo":
                generation = None if changed_scope else previous_config.get("checkpoint_generation")
                values["checkpoint_generation"] = generation or uuid4().hex
        if (
            previous_config.get("driver") in (SAP_DRIVER, dynamics365.DRIVER)
            or dynamics
            or values.get("driver") == SAP_DRIVER
        ):
            _bootstrap_api_source(db, actor, int(row), before, shown, bootstrap_from)
        stored = _dynamics_config(values, previous_config, client_secret) if dynamics else values
        if dynamics365.CREDENTIAL_FIELD in previous_config:
            before = {
                **before,
                "config": {k: v for k, v in previous_config.items() if k != dynamics365.CREDENTIAL_FIELD},
            }
        db.execute(
            text(
                "update erp_connection set name = :n, system = :s, kind = :k, config = cast(:c as jsonb) where id = :i"
            ),
            {"n": shown["name"], "s": shown["system"], "k": kind, "c": json.dumps(stored), "i": row},
        )
        action = "erp.connection.change"
    audit.record(
        db, actor, action, "erp_connection", row,
        before=before, after=shown,
        reason=f"the ERP connection is now a {kind} one",
    )  # fmt: skip
    if client_secret is not None:
        audit.record(db, actor, "erp.credential.change", "erp_connection", row, after="Key set")
    _seed_policy(db, actor, int(row))
    db.commit()
    _schedule(db, tenant, int(row))
    return int(row)


def _dynamics_config(values: dict[str, Any], before: dict[str, Any], secret: str | None) -> dict[str, Any]:
    try:
        return dynamics365.stored_config(values, before, secret)
    except ValueError as exc:
        raise ErpError(str(exc)) from None


def _bootstrap_api_source(
    db: Session, actor: Actor, connection_id: int, before: dict[str, Any], after: dict[str, Any], confirm: Any
) -> None:
    previous, current = external_system(before), external_system(after)
    if previous == current:
        return
    if not db.execute(
        text("select pg_try_advisory_xact_lock(hashtext(:key))"), {"key": f"erp-connection:{connection_id}"}
    ).scalar():
        raise ErpError("An ERP sync is running. Retry the source change after it finishes.")
    params = {"id": connection_id}
    used = db.execute(text("select 1 from erp_sync_run where connection_id = :id limit 1"), params).scalar()
    if used and confirm != previous:
        raise ErpError(f"Confirm a fresh ERP bootstrap by setting bootstrap_from to {previous}.")
    if db.execute(
        text("select 1 from erp_posting where connection_id = :id and status = 'pending' limit 1"), params
    ).scalar():
        raise ErpError("Resolve pending ERP postings before changing the source.")
    db.execute(text("delete from erp_sync_observation where connection_id = :id"), params)
    db.execute(text("update erp_connection set last_sync_at = null where id = :id"), params)
    audit.record(db, actor, "erp.source_bootstrap", "erp_connection", connection_id, before=previous, after=current)


def _connection(db: Session, connection_id: int | None) -> dict[str, Any]:
    sql = "select id, name, system, kind, schedule, status, last_sync_at, config from erp_connection"
    if connection_id is None:
        found = db.execute(text(sql + " order by id limit 1")).mappings().first()
    else:
        found = db.execute(text(sql + " where id = :i"), {"i": connection_id}).mappings().first()
    if found is None:
        raise ErpError("there is no such ERP connection")
    return dict(found)


def _folder(connection: dict[str, Any]) -> Path:
    dataset = (connection["config"] or {}).get("dataset")
    if not dataset:
        raise ErpError("this connection has no dataset folder yet; set one when the connection is made")
    return Path(str(dataset)) / "erp"


def _token(db: Session, connection: dict[str, Any]) -> str | None:
    """The API token, read from the company setting the config names; the connection row never holds it."""
    auth = (connection["config"] or {}).get("auth")
    setting = str(auth.get("token_setting") or "").strip() if isinstance(auth, dict) else ""
    if not setting:
        return None
    return settings.value(db, setting, "") or None


def _connector(db: Session, connection: dict[str, Any]) -> ErpConnector:
    """The reader for the connection's kind; an unknown kind says so in plain words instead of pretending."""
    kind = str(connection["kind"])
    name, system = str(connection["name"]), str(connection["system"])
    if kind == "simulated":
        pinned = connection["config"].get("exported_at")
        return SimulatedErp(_folder(connection), name=name, pinned_at=export_timestamp(str(pinned)) if pinned else None)
    if kind == "sftp":
        drop = (connection["config"] or {}).get("folder")
        if not drop:
            raise ErpError("this folder connection has no folder yet; set one when the connection is made")
        return FolderErp(Path(str(drop)), name=name, system=system)
    if kind == "api":
        driver = (connection["config"] or {}).get("driver")
        if driver in ("odoo", SAP_DRIVER, dynamics365.DRIVER):
            bind = db.get_bind()
            engine = bind if isinstance(bind, Engine) else bind.engine
            tenant = tenants.slug_of(str(engine.url.database or ""))
            if driver == "odoo":
                return OdooErp(dict(connection["config"]), tenant=tenant, name=name)
            try:
                if driver == dynamics365.DRIVER:
                    stored = connection["config"]
                    profile = {k: v for k, v in stored.items() if k != dynamics365.CREDENTIAL_FIELD}
                    return dynamics365.DynamicsErp(
                        profile, secret=dynamics365.load_secret(stored), tenant=tenant, name=name
                    )
                return SapErp(connection["config"], settings=get_settings(), tenant=tenant, name=name)
            except ValueError as exc:
                raise ErpError(str(exc)) from None
        if driver not in (None, "", "rest"):
            raise ErpError("this ERP API driver is not installed")
        return RestErp(dict(connection["config"] or {}), token=_token(db, connection), name=name, system=system)
    raise ErpError(f"no connector is written for a {kind} ERP yet")


def test_connection(db: Session, connection_id: int | None = None) -> dict[str, Any]:
    """Ask the connector whether it answers; never raises for a connection that cannot be reached."""
    try:
        connection = _connection(db, connection_id)
    except ErpError as exc:
        return {"ok": False, "message": str(exc), "checked_at": checked_at(), "system": ""}
    try:
        result = _connector(db, connection).test()
    except (ErpError, ValueError) as exc:
        result = {"ok": False, "message": str(exc), "checked_at": checked_at()}
    return {**result, "system": connection["system"], "display_system": _display(connection)}


def _display(connection: Any) -> str:
    return "Simulated" if connection["kind"] == "simulated" else str(connection["system"])


def connections(db: Session) -> list[dict[str, Any]]:
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "system": row["system"],
            "kind": row["kind"],
            "display_system": _display(row),
            "schedule": row["schedule"],
            "status": row["status"],
            "last_sync_at": row["last_sync_at"].isoformat() if row["last_sync_at"] else None,
            "simulated": row["kind"] == "simulated",
        }
        for row in db.execute(
            text("select id, name, system, kind, schedule, status, last_sync_at from erp_connection order by id")
        ).mappings()
    ]


# ---- the sync ---------------------------------------------------------------------------------------------------


OUTCOMES = ("loaded", "updated", "unchanged", "rejected", "ignored")


class _CountView(dict[str, Any]):
    """A Python summary with indexed access to the other count shape."""

    def __init__(self, primary: dict[str, Any], aliases: dict[str, Any]) -> None:
        super().__init__(primary)
        self._aliases = aliases

    def __missing__(self, key: str) -> Any:
        return self._aliases[key]


def configured_entities(connection: dict[str, Any]) -> list[str]:
    """Feeds offered by the connection. The sync can also probe for feeds it has yet to discover."""
    config = connection["config"]
    if config.get("enabled_entities") is not None:
        return list(config["enabled_entities"])
    if connection["kind"] == "api":
        return list(ENTITIES if config.get("driver") == SAP_DRIVER else config.get("entities") or ())
    folder: Path | None
    if connection["kind"] == "simulated":
        if not config.get("dataset"):
            return []
        folder = _folder(connection)
    else:
        folder = Path(str(config["folder"])) if config.get("folder") else None
    offered = set(files_held(folder)) if folder is not None else set()
    return [entity for entity in ENTITIES if offered.intersection(filenames(entity))]


def _wanted(connection: dict[str, Any], entities: list[str] | tuple[str, ...] | None) -> list[str]:
    if entities is None:
        config = connection["config"]
        if config.get("enabled_entities") is not None or connection["kind"] == "api":
            entities = configured_entities(connection)
            if config.get("enabled_entities") is None and not entities:
                entities = LEGACY_ENTITIES
        elif connection["kind"] == "simulated":
            entities = enabled_entities(_folder(connection)) if config.get("dataset") else LEGACY_ENTITIES
        else:
            entities = enabled_entities(Path(str(config.get("folder") or "")))
    if not entities or any(e not in ENTITIES for e in entities):
        raise InvalidSync(f"choose one or more ERP entities from {', '.join(ENTITIES)}")
    ordered = [e for e in ENTITIES if e in entities]
    if (connection.get("config") or {}).get("driver") == SAP_DRIVER and {"mrp_results", "erp_purchase_requests"} <= set(
        ordered
    ):
        ordered.remove("erp_purchase_requests")
        ordered.insert(ordered.index("mrp_results"), "erp_purchase_requests")
    return ordered


def _source_checkpoint(connection: dict[str, Any]) -> str:
    config = connection.get("config") or {}
    return json.dumps([external_system(connection), config.get("checkpoint_generation", "")], separators=(",", ":"))


def _accepted_cursor(db: Session, connection_id: int, source: str, entity: str) -> str | None:
    result = db.execute(
        text(
            "select entities -> cast(:entity as text) ->> 'cursor' from erp_sync_run "
            "where connection_id = :connection and status in ('complete', 'partial') "
            "and entities -> cast(:entity as text) ->> 'checkpoint_source' = :source "
            "and entities -> cast(:entity as text) ->> 'cursor_accepted' = 'true' "
            "order by id desc limit 1"
        ),
        {"entity": entity, "connection": connection_id, "source": source},
    ).scalar_one_or_none()
    return str(result) if result is not None else None


def sync(
    db: Session,
    actor: Actor,
    *,
    connection_id: int | None = None,
    entities: list[str] | None = None,
    trigger: str = "manual",
    tenant: str | None = None,
    now: datetime | None = None,
    scheduled_for: datetime | None = None,
) -> dict[str, Any]:
    """Serialise the run and return outcome totals and the legacy per-entity counts."""
    from p2p.erp import jobs

    if entities is not None and (not entities or any(entity not in ENTITIES for entity in entities)):
        raise InvalidSync(f"choose one or more ERP entities from {', '.join(ENTITIES)}")
    connection = _connection(db, connection_id)
    connection_id = int(connection["id"])
    system = external_system(connection)
    clock = now
    now = now or business_now()
    if now.utcoffset() is None:
        raise InvalidSync("the observation clock must include a time-zone offset")
    bind = db.get_bind()
    engine = bind if isinstance(bind, Engine) else bind.engine
    if tenant is None:
        tenant = tenants.slug_of(str(engine.url.database or ""))
    # This independent transaction holds both locks while domain writers may commit.
    with engine.begin() as lock:
        for key in (f"erp-connection:{connection_id}", f"erp-source:{system}"):
            if not lock.execute(text("select pg_try_advisory_xact_lock(hashtext(:key))"), {"key": key}).scalar():
                raise ErpError("an overlapping ERP sync is already running")
        current = _connection(db, connection_id)
        if current["kind"] != connection["kind"] or current["config"] != connection["config"]:
            raise ErpError("the ERP connection changed before the sync started; sync again")
        plan = jobs.policy(db, connection_id)
        inputs = jobs.mrp_inputs(connection)
        modes = {
            stage: autopilot.stage_mode(db, stage, business_today())
            for stage in ("mrp", "request", "po", "receipt", "invoice")
        }
        existing = (
            db.execute(
                text("select id from erp_sync_run where connection_id = :c and scheduled_for = :slot"),
                {"c": connection_id, "slot": scheduled_for},
            ).scalar()
            if scheduled_for
            else None
        )
        previous = run_detail(db, int(existing)) if existing is not None else None
        if previous is not None and previous["status"] != "running":
            result = previous
        else:
            wanted = _wanted(connection, entities)
            try:
                connector = _connector(db, connection)
                reader_error = None
            except (ValueError, ErpError) as exc:
                connector, reader_error = None, str(exc)
            run_id = (
                previous["id"]
                if previous
                else _start_run(db, actor, connection_id, trigger, now, plan.revision, scheduled_for)
            )
            statuses: dict[str, Any] = previous["entities"] if previous else {}
            source = _source_checkpoint(connection)
            snapshot = next((value["cursor"] for value in statuses.values() if value.get("cursor")), None)
            for entity in wanted:
                if entity in statuses:
                    continue
                pulled = PullResult(entity, note=reader_error or "", status="failed")
                try:
                    if connector is not None:
                        if connector.incremental:
                            pulled = connector.pull_since(entity, _accepted_cursor(db, connection_id, source, entity))
                        else:
                            pulled = connector.pull(entity)
                    if pulled.cursor is not None and isinstance(connector, (FolderErp, SimulatedErp)):
                        if snapshot is not None and pulled.cursor != snapshot:
                            raise ValueError("the ERP snapshot changed during the run")
                        snapshot = pulled.cursor
                    observed = (
                        datetime.now(UTC)
                        if clock is None
                        and (system.startswith("sap:") or (connector is not None and connector.incremental))
                        else now
                    )
                    report = _apply_feed(
                        db, actor, entity, pulled, connection_id, run_id, system, tenant, modes, observed
                    )
                    if connector is not None and connector.incremental:
                        report["checkpoint_source"] = source
                        if report["status"] == "complete" and report["cursor"] and not report["cursor_accepted"]:
                            report.update(status="partial", reason="older ERP snapshot")
                except Exception as exc:  # noqa: BLE001 - another feed can still be accepted
                    db.rollback()
                    report = {
                        "status": "failed",
                        "reason": str(exc) or type(exc).__name__,
                        "counts": {outcome: int(outcome == "rejected") for outcome in OUTCOMES},
                    }
                    _save_outcomes(db, run_id, [Outcome(entity, "", "rejected", report["reason"])], pulled.exported_at)
                if system.startswith("sap:"):
                    report["source_system"] = system
                    if report["status"] != "complete":
                        report["stale"] = True
                statuses[entity] = report
                db.execute(
                    text("update erp_sync_run set entities = cast(:e as jsonb) where id = :id"),
                    {"id": run_id, "e": json.dumps(statuses, default=str)},
                )
                db.commit()
            clean = sum(data["status"] == "complete" for data in statuses.values())
            status = (
                "complete"
                if clean == len(statuses)
                else "partial"
                if clean or any(value["accepted"] for value in statuses.values() if "accepted" in value)
                else "failed"
            )
            note = next(
                (
                    f"{LABELS.get(entity, entity)} could not be loaded: {report['reason']}"
                    for entity, report in statuses.items()
                    if report.get("reason")
                ),
                None,
            )
            finished = clock or business_now()
            db.execute(
                text(
                    "update erp_sync_run set status = :s, finished_at = :at, entities = cast(:e as jsonb), "
                    "note = :note where id = :id"
                ),
                {"id": run_id, "s": status, "at": finished, "e": json.dumps(statuses, default=str), "note": note},
            )
            db.execute(
                text("update erp_connection set last_sync_at = :at where id = :c"), {"at": finished, "c": connection_id}
            )
            audit.record(
                db,
                actor,
                "erp.sync",
                "erp_sync_run",
                run_id,
                after={"status": status, "entities": statuses},
                rule_version=str(plan.revision),
            )
            db.commit()
            result = run_detail(db, run_id)
        if tenant and any(
            report.get("accepted") or report.get("status") == "complete"
            for entity in ("production_plan", "production_order_line", "mrp_results", "erp_purchase_requests")
            if (report := result["entities"].get(entity))
        ):
            # Advance only once the sync's demand and freshness facts are both committed.
            demand_list.process_planning(db, tenant, now=clock or business_now(), source_system=system)
        if (
            tenant
            and modes["mrp"] == "local"
            and result["status"] == "complete"
            and all(result["entities"].get(entity, {}).get("status") == "complete" for entity in inputs)
            and (
                not system.startswith("sap:")
                or all(
                    result["entities"][entity].get("source_system") == system
                    and not result["entities"][entity].get("stale")
                    for entity in inputs
                )
            )
        ):
            jobs.enqueue_mrp(tenant, result["id"], connection_id, now=now)
        by_entity = result["counts"]
        return {
            **result,
            "counts": _CountView(result["outcome_counts"], by_entity),
            "counts_by_entity": by_entity,
        }


def _start_run(
    db: Session,
    actor: Actor,
    connection_id: int,
    trigger: str,
    now: datetime,
    policy_revision: int,
    scheduled_for: datetime | None,
) -> int:
    made = db.execute(
        text(
            "insert into erp_sync_run (connection_id, trigger, status, ran_by, started_at, policy_revision, scheduled_for) "
            "values (:c, :t, 'running', :actor, :now, :revision, :slot) returning id"
        ),
        {
            "c": connection_id,
            "t": trigger,
            "actor": int(actor.id) if actor.kind == "user" and actor.id.isdigit() else None,
            "now": now,
            "revision": policy_revision,
            "slot": scheduled_for,
        },
    ).scalar_one()
    audit.record(
        db, actor, "erp.sync_start", "erp_sync_run", made, after={"connection_id": connection_id, "trigger": trigger}
    )
    db.commit()
    return int(made)


def _apply_feed(
    db: Session,
    actor: Actor,
    entity: str,
    pulled: PullResult,
    connection_id: int,
    run_id: int,
    system: str,
    tenant: str | None,
    modes: Mapping[str, str],
    now: datetime,
) -> dict[str, Any]:
    source_at = pulled.exported_at
    status: str = pulled.status
    reason = None
    skipped = False
    if status != "complete":
        reason = pulled.note.removeprefix("missing: ")
        records = [Outcome(entity, "", "rejected", reason)]
    elif source_at is not None and source_at > now:
        status, reason = "failed", "ERP export timestamp is in the future"
        records = [Outcome(entity, "", "rejected", reason)]
    else:
        previous = db.execute(
            text("select last_synced_at from erp_sync_observation where connection_id = :c and entity = :e"),
            {"c": connection_id, "e": entity},
        ).scalar()
        if source_at is not None and previous is not None and source_at < previous:
            skipped = True
            records = [
                Outcome(entity, entity_import.key_for(entity, row), "ignored", "older ERP snapshot", index)
                for index, row in enumerate(pulled.rows, 1)
            ]
        else:
            ctx = ImportContext(system, run_id, source_at, tenant, dict(modes))
            with Session(bind=db.connection(), join_transaction_mode="create_savepoint") as writer:
                records = _apply(writer, actor, entity, pulled.rows, ctx)
                writer.commit()
        if any(record.outcome == "rejected" or record.refusals for record in records):
            status = "partial" if any(record.outcome != "rejected" for record in records) else "failed"
        elif not skipped:
            freshness.record(db, entity, connection_id=connection_id, run_id=run_id, at=source_at or now)
    _save_outcomes(db, run_id, records, source_at)
    state = freshness.state(db, entity, now, connection_id=connection_id, required=True)
    return {
        "status": status,
        "pull_status": pulled.status,
        "reason": reason,
        "source_at": source_at.isoformat() if source_at else None,
        "cursor": pulled.cursor,
        "cursor_accepted": pulled.cursor is not None and status == "complete" and not skipped,
        "last_synced_at": state.last_synced_at.isoformat() if state.last_synced_at else None,
        "stale": state.stale,
        "threshold_hours": state.threshold_hours,
        "hours_old": state.hours_old,
        "counts": {outcome: sum(row.outcome == outcome for row in records) for outcome in OUTCOMES},
        "accepted": sum(r.outcome in ("loaded", "updated", "unchanged") for r in records),
    }


def _save_outcomes(db: Session, run_id: int, records: list[Outcome], source_at: datetime | None) -> None:
    if records:
        db.execute(
            text(
                "insert into erp_sync_record (run_id, entity, key, outcome, reason, row_no, source_at, refusals) "
                "values (:r, :e, :k, :o, :why, :n, :at, cast(:refusals as jsonb))"
            ),
            [
                {
                    "r": run_id,
                    "e": r.entity,
                    "k": r.key,
                    "o": r.outcome,
                    "why": r.reason,
                    "n": r.row_no,
                    "at": source_at,
                    "refusals": json.dumps(r.refusals),
                }
                for r in records
            ],
        )


def _apply(db: Session, actor: Actor, entity: str, rows: list[dict[str, Any]], ctx: ImportContext) -> list[Outcome]:
    if not rows:
        return []
    if entity == "item_master":
        got = master_sync.sync_items(db, actor, rows, system=ctx.system)
        return [
            Outcome(
                entity,
                entity_import.key_for(entity, raw),
                outcome,
                reason,
                index,
                {
                    part.removeprefix("kept the platform's own "): "field is owned by the platform"
                    for part in (reason or "").split("; ")
                    if part.startswith("kept the platform's own ")
                },
            )
            for index, (raw, (_, outcome, reason)) in enumerate(zip(rows, got.rows, strict=True), 1)
        ]
    if entity == "bom":
        return _bom(db, actor, rows)
    if entity == "stock":
        return [
            Outcome(entity, entity_import.key_for(entity, row), out.outcome, out.reason, index)
            for index, (row, out) in enumerate(zip(rows, _stock(db, actor, rows), strict=True), 1)
        ]
    if entity == "open_po" and ctx.system.startswith("sap:"):
        return _sap_orders(db, actor, rows, ctx)
    if entity == "open_po" and ctx.modes["po"] != "off":
        return _orders(db, actor, rows, ctx)
    return entity_import.apply(db, actor, entity, rows, ctx)


def _sap_orders(db: Session, actor: Actor, rows: list[dict[str, Any]], ctx: ImportContext) -> list[Outcome]:
    groups: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for index, row in enumerate(rows, 1):
        groups[row["po_no"]].append((index, row))
    outcomes: list[Outcome] = []
    for number, group in groups.items():
        local = external_ref.resolve(db, "po", ctx.system, number)
        try:
            actions = _sap_order_group(db, actor, group, ctx, local)
        except ValueError as exc:
            actions = [("rejected", str(exc))] * len(group)
        outcomes.extend(
            Outcome("open_po", entity_import.key_for("open_po", row), status, reason, index)
            for (index, row), (status, reason) in zip(group, actions, strict=True)
        )
    return sorted(outcomes, key=lambda r: r.row_no or 0)


def _sap_order_group(
    db: Session, actor: Actor, group: list[tuple[int, dict[str, Any]]], ctx: ImportContext, local: str | None
) -> list[tuple[str, str | None]]:
    rows = [row for _, row in group]
    active = [row for row in rows if row["status"] in open_orders.ACKNOWLEDGED]
    if ctx.modes["po"] != "off":
        if local:
            for row in rows:
                _check_sap_order_balance(db, ctx.system, local, row)
        elif active:
            if len(active) != len(rows):
                raise ValueError("Reconcile mixed open and closed SAP order items before importing the order.")
            if open_orders._exists(db, rows[0]["po_no"]):
                raise ValueError("Link this SAP order to the existing platform number before importing it.")
            to_write = [{**row, "qty": row["ordered_qty"]} if ctx.modes["receipt"] == "erp" else row for row in rows]
            for row in to_write:
                open_orders._check(db, row)
            written = open_orders.record(db, actor, to_write, system=ctx.system)
            if written.rejected:
                raise ValueError(written.rejected[0][1])
    return [
        (entity_import.observe(db, actor, "open_po", external_ref.sap_po_line_key(row), row, ctx), None) for row in rows
    ]


def _check_sap_order_balance(db: Session, system: str, local: str, row: dict[str, Any]) -> None:
    native = external_ref.sap_po_line_number(row.get("po_line_no"))
    line = external_ref.resolve_po_line(db, system, row["po_no"], native, local)
    stored = (
        db.execute(
            text(
                "select p.supplier_code, p.ship_to_location, l.item_code, l.qty, l.received_qty, l.uom, l.unit_price, "
                "coalesce(l.promised_date, l.need_by) as due, l.status "
                "from po p join po_line l on l.po_no = p.no where p.no = :no and l.line_no = :line"
            ),
            {"no": local, "line": line},
        )
        .mappings()
        .first()
    )
    if stored is None:
        raise ValueError("The SAP purchase order item does not match a linked platform order line.")
    expected = (row["supplier_code"], row["location_code"], row["item_code"], row["uom"], row["price"])
    actual = tuple(stored[key] for key in ("supplier_code", "ship_to_location", "item_code", "uom", "unit_price"))
    if expected != actual or row["promised_date"] != (stored["due"].isoformat() if stored["due"] else None):
        raise ValueError("The linked SAP purchase order differs from the platform order. Reconcile the order.")
    outstanding = (
        Decimal(0)
        if stored["status"] in {"closed", "cancelled", "short_closed"}
        else max(Decimal(0), stored["qty"] - stored["received_qty"])
    )
    if row["qty"] != outstanding:
        raise ValueError("SAP reports a different outstanding order quantity. Reconcile receipts or short closure.")


def _orders(db: Session, actor: Actor, rows: list[dict[str, Any]], ctx: ImportContext) -> list[Outcome]:
    native_lines = ctx.system.startswith(dynamics365.SOURCE_PREFIX)
    by_order: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for index, row in enumerate(rows, 1):
        by_order[_text(row, "po_no")].append((index, row))
    results: list[Outcome] = []
    observations: list[tuple[int, dict[str, Any], str | None]] = []
    for group in by_order.values():
        if ctx.system.startswith("erp:odoo:"):
            try:
                with db.begin_nested():
                    outcomes = open_orders.record_odoo(db, actor, [row for _, row in group], system=ctx.system)
            except ValueError as exc:
                outcomes = [("rejected", str(exc)) for _ in group]
            results.extend(
                Outcome("open_po", entity_import.key_for("open_po", row), status, reason, index)
                for (index, row), (status, reason) in zip(group, outcomes, strict=True)
            )
            continue
        valid = []
        for index, row in group:
            try:
                if native_lines and not row.get("source_line"):
                    raise ValueError("The Dynamics purchase order line number must be a positive whole number.")
                open_orders._check(db, row)
            except ValueError as exc:
                results.append(Outcome("open_po", entity_import.key_for("open_po", row), "rejected", str(exc), index))
            else:
                valid.append((index, {**row, "price": str(round_money(_text(row, "price")))}))
        if native_lines:
            complete = len(valid) == len(group) and len({row["source_line"] for _, row in valid}) == len(group)
            if not complete:
                results.extend(
                    Outcome(
                        "open_po",
                        entity_import.key_for("open_po", row),
                        "rejected",
                        "Another line in this Dynamics order was refused or repeats its line number.",
                        index,
                    )
                    for index, row in valid
                )
                continue
            number = _text(valid[0][1], "po_no")
            local = external_ref.resolve(db, "po", ctx.system, number)
            if local:
                current_lines = set(
                    db.execute(text("select line_no from po_line where po_no = :p"), {"p": local}).scalars()
                )
                if current_lines != {row["source_line"] for _, row in valid}:
                    results.extend(
                        Outcome(
                            "open_po",
                            entity_import.key_for("open_po", row),
                            "rejected",
                            "The Dynamics order has a different set of lines. Reconcile it before retrying.",
                            index,
                        )
                        for index, row in valid
                    )
                    continue
        ordered = open_orders.record(db, actor, [row for _, row in valid], system=ctx.system, native_lines=native_lines)
        for (index, row), (number, status, reason) in zip(valid, ordered.rows, strict=True):
            if number in ordered.missing_tax and ctx.modes["po"] == "erp" and ctx.modes["mrp"] != "local":
                observations.append((index, row, reason))
                continue
            if status == "updated":
                conflict = _order_conflict(db, row, ctx.system)
                if conflict:
                    status, reason = "rejected", conflict
                else:
                    status = "unchanged"
            results.append(Outcome("open_po", entity_import.key_for("open_po", row), status, reason, index))
    # The order writer can roll back a failed group. Save the observations after it has finished.
    for index, row, reason in observations:
        key = entity_import.open_po_line_key(row)
        status = entity_import.observe(db, actor, "open_po", key, row, ctx)
        results.append(
            Outcome(
                "open_po",
                entity_import.key_for("open_po", row),
                status,
                f"Recorded as an ERP observation. {reason}",
                index,
            )
        )
    return sorted(results, key=lambda r: r.row_no or 0)


def _order_conflict(db: Session, row: dict[str, Any], system: str) -> str | None:
    number = _text(row, "po_no")
    local = external_ref.resolve(db, "po", system, number) or number
    line = open_orders._line(db, row)
    stored = db.execute(
        text(
            "select p.supplier_code, p.ship_to_location, l.qty, l.uom, l.unit_price, l.promised_date "
            "from po p join po_line l on l.po_no = p.no where p.no = :no and l.item_code = :item "
            "and (cast(:line_no as integer) is null or l.line_no = :line_no)"
        ),
        {
            "no": local,
            "item": line.item.code,
            "line_no": row.get("source_line") if system.startswith(dynamics365.SOURCE_PREFIX) else None,
        },
    ).all()
    expected = (_text(row, "supplier_code"), _text(row, "location_code"), line.qty, line.uom, line.price, line.promised)
    if expected not in map(tuple, stored):
        return "the existing acknowledged order differs from the ERP row; reconcile the order before retrying"
    return None


def _bom(db: Session, actor: Actor, rows: list[dict[str, Any]]) -> list[Outcome]:
    results = []
    changed: list[dict[str, Any]] = []
    indexes: dict[str, deque[int]] = defaultdict(deque)
    items = {code: base for code, base in db.execute(text("select code, base_uom from item"))}
    for index, row in enumerate(rows, 1):
        key = entity_import.key_for("bom", row)
        try:
            parent, version, start, status, kind, batch, yield_pct = bom_import._header(row)
            line = bom_import._line(row, index)
            if parent not in items:
                raise ValueError(f"parent {parent} is not an item")
            if line.component not in items:
                raise ValueError(f"component {line.component} is not an item")
            base = items[line.component]
            if line.uom and base and uom.factor(db, line.component, line.uom, base) is None:
                raise ValueError(uom.conflict(line.component, line.uom, base))
        except ValueError as exc:
            results.append(Outcome("bom", key, "rejected", str(exc), index))
            continue
        current = db.execute(
            text(
                "select b.effective_from, b.status, b.bom_type, b.batch_qty, b.yield_pct, "
                "l.component_item_code, l.qty_per, l.uom, l.scrap_pct from bom b "
                "join bom_line l on l.bom_id = b.id where b.parent_item_code = :p and b.version = :v and l.line_no = :n"
            ),
            {"p": parent, "v": version, "n": line.line_no},
        ).first()
        if current and tuple(current) == (
            start,
            status,
            kind,
            batch,
            yield_pct,
            line.component,
            line.qty_per,
            line.uom,
            line.scrap_pct,
        ):
            results.append(Outcome("bom", key, "unchanged", None, index))
        else:
            changed.append(row)
            indexes[line.key].append(index)
    if changed:
        for label, status, reason in bom_import.import_bom(db, actor, changed).rows:
            index = indexes[label].popleft()
            results.append(Outcome("bom", entity_import.key_for("bom", rows[index - 1]), status, reason, index))
    return sorted(results, key=lambda r: r.row_no or 0)


# ---- one entity at a time ---------------------------------------------------------------------------------------


def _text(row: dict[str, Any], name: str) -> str:
    value = row.get(name)
    return "" if value is None else str(value).strip()


def _quantity(value: str, name: str) -> Decimal:
    try:
        number = to_decimal(value).quantize(QTY)
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} '{value}' is not a number") from None
    if not number.is_finite():
        raise ValueError(f"{name} '{value}' is not a number")
    return number


def _shown(value: Any) -> str:
    """A value as the same text on both sides of a comparison (Decimal 20.0000 and '20.00' are one quantity)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, Decimal)):
        return f"{Decimal(value).normalize():f}"
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _item_exists(db: Session, code: str) -> bool:
    return db.execute(text("select 1 from item where code = :c"), {"c": code}).first() is not None


def _person(db: Session, actor: Actor) -> int:
    """The login a stock count is signed in as: the caller, or the company's ERP administrator when a service syncs."""
    if actor.kind == "user" and actor.id.isdigit():
        return int(actor.id)
    found = db.execute(text("select user_id from user_role where role = 'Admin' order by user_id limit 1")).scalar()
    if found is None:
        raise ErpError("a stock count is a person's act, and this company has no administrator login to sign it in as")
    return int(found)


def _stock(db: Session, actor: Actor, rows: list[dict[str, Any]]) -> list[Outcome]:
    """Usable on hand as the ERP has it, as a stock count by the store's own service (never an insert).

    A row may name its unit (`uom`): a different one is converted to the item's own before the count, and a pair with no
    conversion is refused with the reason that names it (the conflict report)."""
    person = _person(db, actor)
    out: list[Outcome] = []
    for row in rows:
        item, location = _text(row, "item_code"), _text(row, "location_code")
        key = f"{item}@{location}"
        try:
            if not item:
                raise ValueError("item_code is missing")
            if not location:
                raise ValueError("location_code is missing")
            qty = _quantity(_text(row, "qty"), "qty")
            if qty < 0:
                raise ValueError("qty must not be negative")
            if not _item_exists(db, item):
                raise ValueError(f"{item} is not an item")
            sent_uom = _text(row, "uom")
            if sent_uom:
                base = db.execute(text("select base_uom from item where code = :c"), {"c": item}).scalar()
                if base and sent_uom != base:
                    qty = uom.convert(db, item, qty, sent_uom, str(base))
            if (
                db.execute(
                    text("select 1 from location where code = :c and is_stock_location"), {"c": location}
                ).first()
                is None
            ):
                raise ValueError(f"{location} is not a stock location")
            on_hand = db.execute(
                text("select on_hand from stock_level where item_code = :i and location_code = :l"),
                {"i": item, "l": location},
            ).scalar()
            have = Decimal(on_hand) if on_hand is not None else Decimal(0)
            if have == qty:
                # the record's outcome is one of the three the table allows; the reason says nothing was written
                out.append(Outcome("stock", key, "unchanged", "the shelf already agrees"))
                continue
            stock_service.post_count(db, person, item, location, qty, "ERP stock on hand, synced")
            out.append(Outcome("stock", key, "updated", f"{_shown(have)} on the books, {_shown(qty)} at the ERP"))
        except (ValueError, stock_service.StockError) as exc:
            out.append(Outcome("stock", key or "a stock row", "rejected", str(exc)))
    return out


# ---- the plan-change event --------------------------------------------------------------------------------------


def _open_orders(db: Session) -> str:
    """The open orders in plain words, so a message can say which ones the event could change instead."""
    return ", ".join(
        f"{row[0]} ({row[1]})"
        for row in db.execute(
            text("select order_no, product_code from production_order where status = 'open' order by need_by, order_no")
        )
    )


def plan_change(
    db: Session, actor: Actor, *, product_code: str | None = None, qty_delta: Decimal | str
) -> dict[str, Any]:
    """The demo event: the ERP raised (or lowered) how much of a product it wants. The next MRP run shows it.

    With no product named it changes the first open order, so a plain reset has one the event can change.
    """
    product = str(product_code or "").strip()
    try:
        delta = to_decimal(qty_delta).quantize(QTY)
    except (InvalidOperation, ValueError, TypeError):
        raise ErpError("the change must be a quantity") from None
    if delta == 0:
        raise ErpError("the change is nothing: say how many more or fewer")
    sql = "select order_no, qty, product_code from production_order where status = 'open'"
    params: dict[str, Any] = {}
    if product:
        sql += " and product_code = :p"
        params["p"] = product
    found = db.execute(text(sql + " order by need_by, order_no limit 1"), params).mappings().first()
    if found is None:
        if not product:
            raise ErpError("the plan has no open production order to change")
        raise ErpError(f"there is no open production order for {product}; the open ones are {_open_orders(db)}")
    product = str(found["product_code"])
    was = Decimal(found["qty"])
    now_qty = (was + delta).quantize(QTY)
    if now_qty <= 0:
        raise ErpError(f"{found['order_no']} would be left with nothing to make")
    db.execute(text("update production_order set qty = :q where order_no = :n"), {"q": now_qty, "n": found["order_no"]})
    audit.record(
        db, actor, "erp.plan_change", "production_order", found["order_no"],
        before={"qty": _shown(was)}, after={"qty": _shown(now_qty)},
        reason=f"the ERP changed the plan: {delta:+f} of {product}",
    )  # fmt: skip
    db.commit()
    return {
        "order_no": found["order_no"],
        "product_code": product,
        "qty": _shown(now_qty),
        "message": f"{found['order_no']} is now {_shown(now_qty)} of {product}; the next MRP run shows the change",
    }


# ---- the sync log -----------------------------------------------------------------------------------------------


def list_runs(db: Session, *, connection_id: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
    ids = db.execute(
        text(
            "select id from erp_sync_run where (cast(:c as bigint) is null or connection_id = :c) "
            "order by id desc limit :n"
        ),
        {"c": connection_id, "n": limit},
    ).scalars()
    return [run_detail(db, run_id) for run_id in ids]


def run_detail(db: Session, run_id: int) -> dict[str, Any]:
    found = (
        db.execute(
            text(
                "select r.id, r.connection_id, r.started_at, r.finished_at, r.status, r.trigger, r.entities, r.policy_revision, "
                "r.note, c.system, c.kind from erp_sync_run r join erp_connection c on c.id = r.connection_id where r.id = :i"
            ),
            {"i": run_id},
        )
        .mappings()
        .first()
    )
    if found is None:
        raise ErpError("there is no such sync run")
    records = [
        {**row, "source_at": row["source_at"].isoformat() if row["source_at"] else None}
        for row in db.execute(
            text(
                "select entity, key, row_no, outcome, reason, source_at, refusals from erp_sync_record "
                "where run_id = :i order by id"
            ),
            {"i": run_id},
        ).mappings()
    ]
    counts = {entity: dict.fromkeys(("loaded", "updated", "rejected"), 0) for entity in found["entities"]}
    outcome_counts = dict.fromkeys(OUTCOMES, 0)
    for row in records:
        outcome = row["outcome"]
        outcome_counts[outcome] += 1
        entity_counts = counts.setdefault(row["entity"], dict.fromkeys(("loaded", "updated", "rejected"), 0))
        # The legacy summary counted already loaded rows as updated.
        if outcome != "ignored":
            entity_counts["updated" if outcome == "unchanged" else outcome] += 1
    return {
        "id": found["id"],
        "run_id": found["id"],
        "connection_id": found["connection_id"],
        "started_at": found["started_at"].isoformat(),
        "trigger": found["trigger"],
        "finished_at": found["finished_at"].isoformat() if found["finished_at"] else None,
        "last_sync_at": found["finished_at"].isoformat() if found["finished_at"] else None,
        "status": "complete" if found["status"] == "done" else found["status"],
        "policy_revision": found["policy_revision"],
        "entities": found["entities"],
        "counts": counts,
        "outcome_counts": outcome_counts,
        "display_system": _display(found),
        "records": records,
        "note": found["note"],
    }


def retry(db: Session, actor: Actor, run_id: int, *, tenant: str | None = None) -> dict[str, Any]:
    previous = run_detail(db, run_id)
    entities = [e for e, details in previous["entities"].items() if details["status"] != "complete"]
    if not previous["entities"]:
        entities = sorted({r["entity"] for r in previous["records"] if r["outcome"] == "rejected"})
    if not entities:
        raise ErpError("that run has nothing to retry")
    result = sync(db, actor, connection_id=previous["connection_id"], entities=entities, trigger="retry", tenant=tenant)
    return {**result, "counts": _CountView(result["counts_by_entity"], result["outcome_counts"])}
