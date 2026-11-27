"""The one writer of an ERP sync.

A sync reads what the connector sends and writes it through the services that already own each kind of data:

* items — `erp/master_sync.py`, a small audited upsert of the fields the ERP owns;
* bills of materials — `masters/bom_import.py`;
* stock — `receiving/stock.py:post_count`, so a synced quantity is a count with a reason, never an insert;
* open orders — `erp/open_orders.py`, written as the acknowledged orders they are, so MRP counts them as incoming supply;
* the production plan — one `demand_import` row for the run, then `production_order` upserted by order number.

Every row the ERP sent leaves one `erp_sync_record` (loaded, updated or rejected with the reason), the counts on the
screen are read from those records, and a second sync of the same rows updates instead of adding. An entity that raises
leaves one record for the whole pull and makes the run `failed`, so Retry pulls that entity again and nothing else.
"""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.erp import external_ref, freshness, master_sync, open_orders, uom
from p2p.erp.base import ENTITIES, ErpConnector, checked_at
from p2p.erp.folder import FolderErp
from p2p.erp.rest import RestErp
from p2p.erp.simulated import SimulatedErp
from p2p.formulas.money import to_decimal
from p2p.masters import bom_import
from p2p.platform import audit, settings
from p2p.platform.sod import Actor
from p2p.receiving import stock as stock_service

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
    named = str((connection.get("config") or {}).get("external_system") or "").strip()
    return named or f"erp:{connection['kind']}"


class ErpError(Exception):
    """The connection or the event makes no sense (no dataset yet, no open order, nothing to retry)."""


@dataclass
class Outcome:
    entity: str
    key: str
    outcome: str  # loaded, updated or rejected
    reason: str | None = None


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
) -> int:
    """The company's ERP connection, made once. Nothing passed: this tenant's own demo dataset, when it has one.
    `name` and `system` label the connection; without them it is called after its connector, never after a demo company."""
    found = db.execute(text("select id, kind, config from erp_connection order by id limit 1")).mappings().first()
    folder = Path(dataset) if dataset is not None else _default_dataset(slug)
    if found is not None:
        # the dataset is the simulated ERP's folder; a real connection's own config is never overwritten by it
        if folder is not None and found["kind"] == "simulated" and not (found["config"] or {}).get("dataset"):
            db.execute(
                text("update erp_connection set config = cast(:c as jsonb) where id = :i"),
                {"c": json.dumps({"dataset": str(folder)}), "i": found["id"]},
            )
            audit.record(
                db, actor, "erp.connection", "erp_connection", found["id"],
                after={"dataset": str(folder)}, reason="the folder the simulated ERP reads",
            )  # fmt: skip
            db.commit()
        _schedule(db, slug, int(found["id"]))
        return int(found["id"])
    shown_name, shown_system = name or DEFAULT_NAME, system or default_system("simulated")
    config = {"dataset": str(folder)} if folder is not None else {}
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
    db.commit()
    _schedule(db, slug, int(made))
    return int(made)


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
) -> int:
    """Point the company's one connection at another system (a folder drop or an API), audited. A change of kind is
    the platform team's act, so the kinds are checked here rather than left to the table's constraint alone."""
    if kind not in ("simulated", "sftp", "api"):
        raise ErpError(f"there is no connector for a {kind} ERP; it is simulated, sftp or api")
    values = config if config is not None else {}
    if kind == "sftp" and not str(values.get("folder") or "").strip():
        raise ErpError('a folder connection needs the folder the ERP\'s export is dropped in (config: {"folder": ...})')
    row = db.execute(text("select id from erp_connection order by id limit 1")).scalar()
    shown = {"kind": kind, "name": name or DEFAULT_NAME, "system": system or default_system(kind), "config": values}
    if row is None:
        row = db.execute(
            text(
                "insert into erp_connection (name, system, kind, schedule, status, config) "
                "values (:n, :s, :k, 'daily 05:00', 'connected', cast(:c as jsonb)) returning id"
            ),
            {"n": shown["name"], "s": shown["system"], "k": kind, "c": json.dumps(values)},
        ).scalar_one()
        action, before = "erp.connection", None
    else:
        before = (
            db.execute(text("select name, system, kind, config from erp_connection where id = :i"), {"i": row})
            .mappings()
            .one()
        )
        db.execute(
            text(
                "update erp_connection set name = :n, system = :s, kind = :k, config = cast(:c as jsonb) where id = :i"
            ),
            {"n": shown["name"], "s": shown["system"], "k": kind, "c": json.dumps(values), "i": row},
        )
        action = "erp.connection.change"
    audit.record(
        db, actor, action, "erp_connection", row,
        before=dict(before) if before is not None else None, after=shown,
        reason=f"the ERP connection is now a {kind} one",
    )  # fmt: skip
    db.commit()
    _schedule(db, tenant, int(row))
    return int(row)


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
        return SimulatedErp(_folder(connection), name=name)
    if kind == "sftp":
        drop = (connection["config"] or {}).get("folder")
        if not drop:
            raise ErpError("this folder connection has no folder yet; set one when the connection is made")
        return FolderErp(Path(str(drop)), name=name, system=system)
    if kind == "api":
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
    except ErpError as exc:
        result = {"ok": False, "message": str(exc), "checked_at": checked_at()}
    return {**result, "system": connection["system"]}


def connections(db: Session) -> list[dict[str, Any]]:
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "system": row["system"],
            "kind": row["kind"],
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


def _wanted(entities: list[str] | tuple[str, ...] | None) -> list[str]:
    if entities is None:
        return list(ENTITIES)
    unknown = [e for e in entities if e not in ENTITIES]
    if unknown:
        raise ErpError(f"there is no entity {', '.join(unknown)}; the ERP sends {', '.join(ENTITIES)}")
    return [e for e in ENTITIES if e in entities]


def sync(
    db: Session,
    actor: Actor,
    *,
    connection_id: int | None = None,
    entities: list[str] | None = None,
    trigger: str = "manual",
) -> dict[str, Any]:
    """Pull what the ERP has and write it. Returns the run, its counts and when the connection last synced."""
    wanted = _wanted(entities)
    if connection_id is None:
        connection_id = ensure_connection(db, actor)
    connection = _connection(db, connection_id)
    connector = _connector(db, connection)  # a connection that cannot be read leaves no half-run behind
    run_id = _start_run(db, actor, connection_id, trigger, wanted)
    records: list[Outcome] = []
    failures: list[tuple[str, str]] = []
    for entity in wanted:
        try:
            got = _apply(
                db,
                entity,
                connector,
                actor,
                source=f"ERP ({connection['kind']})",
                system=external_system(connection),
            )
            freshness.record(db, entity, run_id=run_id)  # the entity arrived whole, at this moment
            db.commit()
        except Exception as exc:  # noqa: BLE001 - one entity's trouble is recorded and the rest still run
            db.rollback()  # what it wrote before it broke goes with it: nothing is half-loaded
            message = str(exc) or type(exc).__name__
            got = [Outcome(entity, "(the whole pull)", "rejected", message)]
            failures.append((entity, message))
        for outcome in got:
            db.execute(
                text(
                    "insert into erp_sync_record (run_id, entity, key, outcome, reason) values (:r, :e, :k, :o, :why)"
                ),
                {"r": run_id, "e": entity, "k": outcome.key, "o": outcome.outcome, "why": outcome.reason},
            )
        db.commit()
        records.extend(got)
    counts = _counts(wanted, records)
    finished = _finish_run(db, run_id, connection_id, counts, failures)
    return {
        "run_id": run_id,
        "status": "failed" if failures else "done",
        "counts": counts,
        "last_sync_at": finished,
    }


def _start_run(db: Session, actor: Actor, connection_id: int, trigger: str, wanted: list[str]) -> int:
    made = db.execute(
        text(
            "insert into erp_sync_run (connection_id, trigger, status, ran_by, note) "
            "values (:c, :t, 'running', :by, :note) returning id"
        ),
        {
            "c": connection_id,
            "t": trigger,
            "by": int(actor.id) if actor.kind == "user" and actor.id.isdigit() else None,
            "note": f"pulling {', '.join(wanted)}",
        },
    ).scalar_one()
    db.commit()
    return int(made)


def _finish_run(
    db: Session, run_id: int, connection_id: int, counts: dict[str, dict[str, int]], failures: list[tuple[str, str]]
) -> str | None:
    """Close the run. An entity that raised makes it `failed` with a note naming it, so Retry is offered; rows merely
    left out for their own reasons still finish `done` with how many."""
    rejected = sum(c["rejected"] for c in counts.values())
    if failures:
        status = "failed"
        note = f"{', '.join(LABELS.get(e, e) for e, _ in failures)} could not be loaded: {failures[0][1]}"
    else:
        status = "done"
        note = f"{rejected} rows left out" if rejected else "every row was taken in"
    db.execute(
        text("update erp_sync_run set finished_at = now(), status = :s, note = :n where id = :i"),
        {"n": note, "s": status, "i": run_id},
    )
    db.execute(text("update erp_connection set last_sync_at = now() where id = :i"), {"i": connection_id})
    db.commit()
    value = db.execute(text("select last_sync_at from erp_connection where id = :i"), {"i": connection_id}).scalar()
    return value.isoformat() if value is not None else None


def _counts(wanted: list[str], records: list[Outcome]) -> dict[str, dict[str, int]]:
    counts = {e: {"loaded": 0, "updated": 0, "rejected": 0} for e in wanted}
    for outcome in records:
        counts[outcome.entity][outcome.outcome] += 1
    return counts


def _apply(
    db: Session,
    entity: str,
    connector: ErpConnector,
    actor: Actor,
    *,
    source: str,
    system: str = external_ref.DEFAULT_SYSTEM,
) -> list[Outcome]:
    pulled = connector.pull(entity)
    if not pulled.rows:
        # a file the ERP does not send is a problem; a file with no rows in it is simply nothing to do
        if not pulled.note.startswith("missing:"):
            return []
        return [Outcome(entity, "(nothing sent)", "rejected", pulled.note.removeprefix("missing: "))]
    if entity == "item_master":
        got = master_sync.sync_items(db, actor, pulled.rows, system=system)
        return [Outcome(entity, *row) for row in got.rows]
    if entity == "bom":
        made = bom_import.import_bom(db, actor, pulled.rows)
        return [Outcome(entity, *row) for row in made.rows]
    if entity == "stock":
        return _stock(db, actor, pulled.rows)
    if entity == "open_po":
        ordered = open_orders.record(db, actor, pulled.rows, system=system)
        return [Outcome(entity, *row) for row in ordered.rows]
    if entity == "production_plan":
        return _plan(db, actor, pulled.rows, source=source)
    raise ErpError(f"nothing writes the entity {entity}")


# ---- one entity at a time ---------------------------------------------------------------------------------------


def _text(row: dict[str, Any], name: str) -> str:
    return str(row.get(name) or "").strip()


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
                out.append(Outcome("stock", key, "updated", "the shelf already agrees"))
                continue
            stock_service.post_count(db, person, item, location, qty, "ERP stock on hand, synced")
            out.append(Outcome("stock", key, "updated", f"{_shown(have)} on the books, {_shown(qty)} at the ERP"))
        except (ValueError, stock_service.StockError) as exc:
            out.append(Outcome("stock", key or "a stock row", "rejected", str(exc)))
    return out


def _plan_values(db: Session, row: dict[str, Any]) -> dict[str, Any]:
    order_no, product = _text(row, "order_no"), _text(row, "product_code")
    if not order_no:
        raise ValueError("order_no is missing")
    if not product:
        raise ValueError("product_code is missing")
    if not _item_exists(db, product):
        raise ValueError(f"{product} is not an item")
    qty = _quantity(_text(row, "qty"), "qty")
    if qty <= 0:
        raise ValueError("qty must be above zero")
    try:
        need_by = date.fromisoformat(_text(row, "need_by"))
    except ValueError:
        raise ValueError(f"need_by '{_text(row, 'need_by')}' is not a date") from None
    location = _text(row, "location_code")
    if not location:
        raise ValueError("location_code is missing")
    return {
        "order_no": order_no,
        "product_code": product,
        "qty": qty,
        "need_by": need_by,
        "location_code": location,
        "reason": _text(row, "reason") or None,
    }


def _plan(db: Session, actor: Actor, rows: list[dict[str, Any]], *, source: str) -> list[Outcome]:
    """The production plan as demand: one demand_import row for the run, then the orders by their number."""
    import_id = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected, imported_by) "
            "values (:s, cast(:f as jsonb), 0, 0, 0, :by) returning id"
        ),
        {"s": source, "f": json.dumps({"production_plan.csv": len(rows)}), "by": actor.identity},
    ).scalar_one()
    out: list[Outcome] = []
    for row in rows:
        try:
            order = _plan_values(db, row)
        except ValueError as exc:
            out.append(
                Outcome("production_plan", _text(row, "order_no") or "an order without a number", "rejected", str(exc))
            )
            continue
        before = (
            db.execute(
                text(
                    "select qty, need_by, location_code, reason, product_code from production_order where order_no = :n"
                ),
                {"n": order["order_no"]},
            )
            .mappings()
            .first()
        )
        if before is None:
            db.execute(
                text(
                    "insert into production_order (order_no, product_code, qty, need_by, reason, location_code, "
                    "status, import_id) values (:order_no, :product_code, :qty, :need_by, :reason, :location_code, "
                    "'open', :import_id)"
                ),
                {**order, "import_id": import_id},
            )
            audit.record(
                db, actor, "erp.production_order", "production_order", order["order_no"],
                after={k: str(v) for k, v in order.items()}, reason="the ERP sent this production order",
            )  # fmt: skip
            out.append(Outcome("production_plan", order["order_no"], "loaded", None))
            continue
        changed = {
            k: _shown(order[k])
            for k in ("qty", "need_by", "location_code", "reason", "product_code")
            if _shown(before[k]) != _shown(order[k])
        }
        if changed:
            db.execute(
                text(
                    "update production_order set qty = :qty, need_by = :need_by, reason = :reason, "
                    "location_code = :location_code, product_code = :product_code where order_no = :order_no"
                ),
                order,
            )
            audit.record(
                db, actor, "erp.production_order", "production_order", order["order_no"],
                before={k: _shown(before[k]) for k in changed}, after=changed,
                reason="the ERP changed this production order",
            )  # fmt: skip
        out.append(Outcome("production_plan", order["order_no"], "updated", "the order was already here"))
    loaded = sum(1 for o in out if o.outcome == "loaded")
    already = sum(1 for o in out if o.outcome == "updated")
    db.execute(
        text("update demand_import set loaded = :l, already_loaded = :a, rejected = :r where id = :i"),
        {"l": loaded, "a": already, "r": len(rows) - len(out), "i": import_id},
    )
    audit.record(
        db, actor, "demand.import", "demand_import", import_id,
        after={"file": "production_plan.csv", "rows": len(rows), "loaded": loaded, "rejected": len(rows) - len(out)},
        reason="the ERP sent its production plan",
    )  # fmt: skip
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
    """The runs newest first, each with the counts its records add up to."""
    sql = "select id, connection_id, started_at, finished_at, status, trigger, note from erp_sync_run"
    params: dict[str, Any] = {"n": limit}
    if connection_id is not None:
        sql += " where connection_id = :c"
        params["c"] = connection_id
    runs = [dict(r) for r in db.execute(text(sql + " order by id desc limit :n"), params).mappings()]
    if not runs:
        return []
    counts = _run_counts(db, [int(r["id"]) for r in runs])
    return [
        {
            "id": r["id"],
            "connection_id": r["connection_id"],
            "started_at": r["started_at"].isoformat() if r["started_at"] else None,
            "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
            "status": r["status"],
            "trigger": r["trigger"],
            "note": r["note"],
            "counts": counts.get(int(r["id"]), {}),
        }
        for r in runs
    ]


def _run_counts(db: Session, run_ids: list[int]) -> dict[int, dict[str, dict[str, int]]]:
    out: dict[int, dict[str, dict[str, int]]] = {}
    for row in db.execute(
        text(
            "select run_id, entity, outcome, count(*) as n from erp_sync_record "
            "where run_id = any(:ids) group by run_id, entity, outcome"
        ),
        {"ids": run_ids},
    ):
        out.setdefault(int(row[0]), {}).setdefault(str(row[1]), {"loaded": 0, "updated": 0, "rejected": 0})
        out[int(row[0])][str(row[1])][str(row[2])] = int(row[3])
    return out


def run_detail(db: Session, run_id: int) -> dict[str, Any]:
    """One run with every row it touched, in the order it was written."""
    found = (
        db.execute(
            text(
                "select id, connection_id, started_at, finished_at, status, trigger, note from erp_sync_run where id = :i"
            ),
            {"i": run_id},
        )
        .mappings()
        .first()
    )
    if found is None:
        raise ErpError("there is no such sync run")
    records = [
        {"entity": r["entity"], "key": r["key"], "outcome": r["outcome"], "reason": r["reason"]}
        for r in db.execute(
            text("select entity, key, outcome, reason from erp_sync_record where run_id = :i order by id"),
            {"i": run_id},
        ).mappings()
    ]
    return {
        "id": found["id"],
        "connection_id": found["connection_id"],
        "started_at": found["started_at"].isoformat() if found["started_at"] else None,
        "finished_at": found["finished_at"].isoformat() if found["finished_at"] else None,
        "status": found["status"],
        "trigger": found["trigger"],
        "note": found["note"],
        "counts": _counts_from_records(records),
        "records": records,
    }


def _counts_from_records(records: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {}
    for r in records:
        counts.setdefault(str(r["entity"]), {"loaded": 0, "updated": 0, "rejected": 0})
        counts[str(r["entity"])][str(r["outcome"])] += 1
    return counts


def retry(db: Session, actor: Actor, run_id: int) -> dict[str, Any]:
    """Pull each entity with a refused row again in full (every row of it), as a new run."""
    found = db.execute(text("select connection_id from erp_sync_run where id = :i"), {"i": run_id}).mappings().first()
    if found is None:
        raise ErpError("there is no such sync run")
    entities = list(
        db.execute(
            text(
                "select distinct entity from erp_sync_record where run_id = :i and outcome = 'rejected' order by entity"
            ),
            {"i": run_id},
        ).scalars()
    )
    if not entities:
        raise ErpError("that run has nothing to retry: every row was taken in")
    return sync(db, actor, connection_id=int(found["connection_id"]), entities=entities, trigger="retry")
