"""Canonical feed schemas and adapters to the corresponding audited import services."""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from p2p.erp import external_ref, ownership, uom
from p2p.erp.base import DEMAND_FILE_KINDS as DEMAND
from p2p.erp.base import ENTITIES, filenames
from p2p.formulas.money import round_money
from p2p.masters import importer
from p2p.masters.import_rules import key_columns
from p2p.masters.schema import TABLES, Table
from p2p.platform import audit
from p2p.platform.sod import Actor
from p2p.receiving import erp_receipts
from p2p.requests import demand
from p2p.requests.demand_files import KINDS, check_status

MASTER_ENTITIES = {
    "plants": "location",
    "store_locations": "location",
    "cost_centres": "cost_centre",
    "gl_accounts": "gl_account",
    "supplier_master": "supplier",
    "contracts": "contract",
    "prices": "price_record",
    "budgets": "budget",
}
MASTERS = {entity: next(s for s in TABLES if s.name == table) for entity, table in MASTER_ENTITIES.items()}
KEYS = {
    "item_master": ("code",),
    "bom": ("parent_item_code", "version", "line_no"),
    "stock": ("item_code", "location_code"),
    "open_po": ("po_no",),
    "production_plan": ("order_no",),
    "production_order_line": ("order_no", "item_code"),
    "mrp_results": ("plan_no", "line_no"),
    "planned_orders": ("plan_no", "line_no"),
    "erp_purchase_requests": ("pr_no", "line_no"),
    "sales_orders": ("order_no", "product_code"),
    "demand_plan": ("plan_no", "product_code"),
    "goods_receipts": ("erp_receipt_no", "erp_line"),
    "invoices": ("invoice_no", "supplier_code"),
    "payment_status": ("payment_ref", "invoice_no", "supplier_code"),
    "unit_conversions": ("item_code", "from_uom", "to_uom"),
    "item_supplier_sources": ("item_code", "supplier_code", "location_code"),
    **{entity: key_columns(spec) for entity, spec in MASTERS.items()},
}
LEGACY_COLUMNS = {
    "item_master": "code name description category_code kind base_uom purchase_uom moq standard_price "
    "default_lead_days make_or_buy lot_size_min low_level_code external_key",
    "bom": "parent_item_code version effective_from status line_no component_item_code qty_per uom scrap_pct "
    "bom_type batch_qty yield_pct",
    "stock": "item_code location_code qty uom",
    "open_po": "po_no supplier_code location_code item_code qty uom price promised_date status",
}
EXTRA_COLUMNS = {
    "unit_conversions": "item_code from_uom to_uom factor:numeric note",
    "item_supplier_sources": "item_code supplier_code location_code supplier_item_code order_uom status",
    "invoices": "supplier_code invoice_no invoice_date:date po_no taxable:numeric gst:numeric total:numeric currency status",
    "payment_status": "payment_ref invoice_no supplier_code status amount:numeric currency paid_on:date as_of:date",
}


def schema(entity: str) -> Table:
    if entity in MASTERS:
        spec = MASTERS[entity]
        if entity in {"plants", "store_locations"}:
            extra: tuple[tuple[str, str], ...] = (("parent_code", "text"), ("status", "text"))
            if entity == "store_locations":
                extra += (("plant_code", "text"), ("location_code", "text"))
            return Table(spec.csv, spec.name, spec.columns + extra, spec.pk, spec.foreign_keys)
        return spec
    if entity in DEMAND or entity == "planned_orders":
        return KINDS[DEMAND.get(entity, "mrp_result")].spec()
    if entity == "goods_receipts":
        return erp_receipts.spec()
    cols = (LEGACY_COLUMNS | EXTRA_COLUMNS)[entity].split()
    columns = tuple((col.partition(":")[0], col.partition(":")[2] or "text") for col in cols)
    return Table(entity, entity, columns, None, ())


def required(entity: str) -> tuple[str, ...]:
    if entity in DEMAND or entity == "planned_orders":
        return KINDS[DEMAND.get(entity, "mrp_result")].required
    return {
        "item_master": ("code", "name", "category_code"),
        "bom": (*KEYS["bom"], "effective_from", "component_item_code", "qty_per"),
        "stock": (*KEYS["stock"], "qty"),
        "open_po": (*KEYS["open_po"], "supplier_code", "location_code", "item_code", "qty", "price"),
        "plants": ("code", "name"),
        "store_locations": ("code", "name"),
        "supplier_master": ("code", "legal_name"),
        "cost_centres": ("code", "name"),
        "gl_accounts": ("code", "name"),
        "contracts": ("code", "supplier_code", "type", "valid_from"),
        "prices": ("supplier_code", "item_code", "uom", "price", "version"),
        "budgets": ("period", "amount", "version"),
        "unit_conversions": (*KEYS["unit_conversions"], "factor"),
        "item_supplier_sources": ("item_code", "supplier_code", "order_uom", "status"),
        "invoices": (*KEYS["invoices"], "invoice_date", "taxable", "gst", "total", "currency", "status"),
        "payment_status": (*KEYS["payment_status"], "status", "amount", "currency", "as_of"),
    }.get(entity, KEYS[entity])


def templates() -> list[dict[str, Any]]:
    return [
        {
            "entity": entity,
            "files": [
                {
                    "name": name,
                    "columns": [col for col, _ in schema(entity).columns],
                    "key": list(KEYS[entity]),
                    "required": list(required(entity)),
                }
                for name in filenames(entity)
            ],
        }
        for entity in ENTITIES
    ]


@dataclass
class Outcome:
    entity: str
    key: str
    outcome: str
    reason: str | None = None
    row_no: int | None = None
    refusals: dict[str, str] = field(default_factory=dict)


def key_for(entity: str, row: dict[str, Any]) -> str:
    if entity == "item_master" and row.get("external_key"):
        return str(row["external_key"]).strip()
    separator = "@" if entity == "stock" else "/"
    return separator.join(
        str(row.get(name) or "").strip().replace("%", "%25").replace(separator, f"%{ord(separator):02X}")
        for name in KEYS[entity]
    )


def open_po_line_key(row: dict[str, Any]) -> str:
    """Keep separate lines of one order in the observation store."""
    if row.get("source_line"):
        return external_ref.po_line_key(key_for("open_po", row), row["source_line"])
    item = str(row["item_code"]).strip().replace("%", "%25").replace("/", "%2F")
    return f"{key_for('open_po', row)}/{item}"


@dataclass(frozen=True)
class ImportContext:
    system: str
    run_id: int
    source_at: datetime | None
    tenant: str | None
    modes: dict[str, str]


def _typed_rows(
    entity: str, rows: list[dict[str, Any]], ctx: ImportContext, db: Session
) -> tuple[list[tuple[int, dict[str, Any]]], dict[int, str], dict[int, dict[str, str]]]:
    from p2p.erp.dynamics365 import SOURCE_PREFIX

    dynamics = ctx.system.startswith(SOURCE_PREFIX)
    projected: list[dict[str, Any]] = rows
    refusals: dict[int, dict[str, str]] = {}
    if entity in MASTERS:
        spec = MASTERS[entity]
        permitted = ownership.connector_fields(db, spec)
        projected = []
        known = {column for column, _ in schema(entity).columns}
        for index, row in enumerate(rows, 1):
            accepted = {c: v for c, v in row.items() if c in permitted or c in known - {k for k, _ in spec.columns}}
            refused = {
                c: "field is owned by the platform" for c, v in row.items() if c not in accepted and v not in ("", None)
            }
            if entity == "prices" and row.get("contract_code") and not row.get("status"):
                accepted.pop("status", None)
            if refused:
                refusals[index] = refused
            projected.append(accepted)
    report = importer.ImportReport(dry_run=False)
    typed = importer.parse_rows(projected, schema(entity), report)
    errors = {problem.line: problem.reason for problem in report.rejected}
    accepted_rows = []
    for index, row in typed:
        if missing := [
            c
            for c in required(entity)
            if row[c] is None
            and (entity not in MASTERS or c in key_columns(MASTERS[entity]) or c in projected[index - 1])
        ]:
            errors[index] = f"{', '.join(missing)} is required"
            continue
        linked = None
        external = None
        if entity in {"goods_receipts", "invoices"} and row.get("po_no"):
            external = row["po_no"]
            linked = external_ref.resolve(db, "po", ctx.system, external)
            if linked is None and (
                dynamics
                or (entity == "goods_receipts" and ctx.system.startswith("erp:odoo:") and ctx.modes["receipt"] == "erp")
            ):
                errors[index] = (
                    "Link the Dynamics purchase order before importing a related document."
                    if dynamics
                    else "import the Odoo purchase order before receiving against its source line"
                )
                continue
            row["po_no"] = linked or external
        if entity == "open_po" and ctx.system.startswith("erp:odoo:"):
            row["ordered_qty"] = rows[index - 1].get("ordered_qty")
        if entity == "open_po" and dynamics:
            row["source_line"] = rows[index - 1].get("source_line")
            if not row["source_line"]:
                errors[index] = "The Dynamics purchase order line number must be a positive whole number."
                continue
        if entity == "planned_orders" and ctx.system.startswith("erp:odoo:"):
            for key in ("proposal_no", "proposal_line", "orderpoint_ref"):
                row[key] = rows[index - 1].get(key)
        if entity == "goods_receipts" and (dynamics or ctx.system.startswith("sap:")):
            source_name = "Dynamics" if dynamics else "SAP"
            row["receipt_uom"] = rows[index - 1].get("receipt_uom")
            row["reverses_line"] = rows[index - 1].get("reverses_line")
            if ctx.modes["receipt"] == "erp":
                if linked is None or external is None or row.get("po_line_no") is None:
                    errors[index] = f"Link the {source_name} purchase order and its line before importing its receipt."
                    continue
                try:
                    row["po_line_no"] = external_ref.resolve_po_line(
                        db, ctx.system, external, row["po_line_no"], linked
                    )
                except external_ref.ExternalRefError as exc:
                    errors[index] = str(exc)
                    continue
                order_line = db.execute(
                    text("select item_code, uom from po_line where po_no = :po_no and line_no = :po_line_no"), row
                ).first()
                if (
                    not order_line
                    or order_line.item_code != rows[index - 1].get("receipt_item")
                    or not row["receipt_uom"]
                    or not order_line.uom
                    or row["qty_received"] is None
                ):
                    errors[index] = f"Map the {source_name} receipt and its purchase order item to known units."
                    continue
                try:
                    row["qty_received"] = uom.convert(
                        db, order_line.item_code, row["qty_received"], row["receipt_uom"], order_line.uom
                    )
                    if dynamics and row["qty_rejected"]:
                        row["qty_rejected"] = uom.convert(
                            db, order_line.item_code, row["qty_rejected"], row["receipt_uom"], order_line.uom
                        )
                except ValueError as exc:
                    errors[index] = str(exc)
                    continue
        if entity in {"mrp_results", "planned_orders", "erp_purchase_requests", "invoices"} and ctx.system.startswith(
            "sap:"
        ):
            raw = rows[index - 1]
            for column in ("planning_provenance", "planned_order", "owning_pr", "owning_pr_line", "supplier_reference"):
                if column in raw:
                    row[column] = raw[column]
        if entity in MASTERS:
            row = {c: v for c, v in row.items() if c in projected[index - 1]}
        for column in ("price", "max_value", "amount", "taxable", "gst", "total"):
            if isinstance(row.get(column), Decimal):
                row[column] = round_money(row[column])
        accepted_rows.append((index, row))
    return accepted_rows, errors, refusals


def apply(db: Session, actor: Actor, entity: str, rows: list[dict[str, Any]], ctx: ImportContext) -> list[Outcome]:
    typed, errors, refusals = _typed_rows(entity, rows, ctx, db)
    outcomes: dict[int, str] = {}
    notes: dict[int, str] = {}
    if entity in DEMAND and _domain_demand(entity, ctx):
        if entity == "mrp_results" and ctx.system.startswith("sap:"):
            typed, observations = _sap_mrp(db, actor, typed, ctx)
            outcomes.update(observations)
        changed, problems = demand.import_rows(
            db, actor, DEMAND[entity], typed, source=f"ERP:{ctx.system}", tenant=ctx.tenant
        )
        outcomes.update(changed)
        errors.update((p.line, p.reason) for p in problems)
        if entity == "erp_purchase_requests" and ctx.system.startswith("sap:"):
            for index, row in typed:
                if changed.get(index) in {"loaded", "updated", "unchanged"} and index not in errors:
                    observe(db, actor, entity, key_for(entity, row), row, ctx)
    elif entity == "goods_receipts" and ctx.modes["receipt"] == "erp":
        batches: list[list[tuple[int, dict[str, Any]]]] = [typed]
        if ctx.system.startswith("erp:odoo:"):
            groups: dict[str, list[tuple[int, dict[str, Any]]]] = {}
            bad_groups = {str(rows[index - 1].get("erp_receipt_no")) for index in errors}
            for index, row in sorted(typed, key=lambda entry: str(rows[entry[0] - 1].get("source_at") or "")):
                receipt_no = str(row["erp_receipt_no"])
                if receipt_no in bad_groups:
                    errors[index] = "another row in this Odoo receipt was refused"
                else:
                    groups.setdefault(receipt_no, []).append((index, row))
            batches = list(groups.values())
        elif ctx.system.startswith("sap:"):
            # A snapshot can include a receipt and its later reversal together.
            batches = [
                [entry for entry in typed if bool(entry[1].get("reverses")) == reversals] for reversals in (False, True)
            ]
        for batch in batches:
            if ctx.system.startswith("sap:"):
                batch = _sap_reversal_batch(db, batch, errors)
            if not batch:
                continue
            report = erp_receipts.ReceiptReport(dry_run=False)
            erp_receipts.apply_rows(db, ctx.tenant, batch, report, actor=actor, source=f"ERP:{ctx.system}")
            outcomes.update(report.outcomes)
            errors.update((p.line, p.reason) for p in report.rejected)
    else:
        seen: set[str] = set()
        for index, row in typed:
            key = key_for(entity, rows[index - 1])
            if entity == "open_po":
                key = open_po_line_key(row)
            if key in seen:
                errors[index] = "duplicate natural key in the export"
                continue
            try:
                with db.begin_nested():
                    outcomes[index], message = _write_row(db, actor, entity, key, row, ctx)
            except (ValueError, IntegrityError, DataError) as exc:
                errors[index] = str(exc.orig) if isinstance(exc, (IntegrityError, DataError)) else str(exc)
                continue
            if message and outcomes[index] == "rejected":
                errors[index] = message
            elif message:
                notes[index] = message
                refusals.setdefault(index, {})["protected_fields"] = message
            seen.add(key)
    return [
        Outcome(
            entity,
            key_for(entity, row),
            "rejected" if index in errors else outcomes.get(index, "ignored"),
            "; ".join(
                filter(
                    None,
                    (
                        errors.get(index),
                        notes.get(index),
                        *(f"{c}: {why}" for c, why in refusals.get(index, {}).items()),
                    ),
                )
            )
            or None,
            index,
            refusals.get(index, {}),
        )
        for index, row in enumerate(rows, 1)
    ]


def _sap_reversal_batch(
    db: Session, batch: list[tuple[int, dict[str, Any]]], errors: dict[int, str]
) -> list[tuple[int, dict[str, Any]]]:
    accepted = []
    for index, row in batch:
        if row.get("reverses"):
            original = erp_receipts._existing(db, row["reverses"], row["reverses_line"])
            if original is None or any(original[key] != row[key] for key in ("po_no", "po_line_no", "qty_received")):
                errors[index] = "The SAP reversal must match the original receipt item and its full accepted quantity."
                continue
        accepted.append((index, row))
    return accepted


def _sap_mrp(
    db: Session, actor: Actor, typed: list[tuple[int, dict[str, Any]]], ctx: ImportContext
) -> tuple[list[tuple[int, dict[str, Any]]], dict[int, str]]:
    actionable = []
    observed = {}
    for index, row in typed:
        if ctx.modes["request"] == "erp" and row.get("owning_pr"):
            pr_key = key_for("erp_purchase_requests", {"pr_no": row["owning_pr"], "line_no": row["owning_pr_line"]})
            accepted = db.execute(
                text(
                    "select payload from erp_document_observation where external_system = :system "
                    "and entity = 'erp_purchase_requests' and external_key = :key and active"
                ),
                {"system": ctx.system, "key": pr_key},
            ).scalar()
            same_need = ("item_code", "qty", "unit", "need_by", "location_code", "basis")
            if not accepted or any(
                Decimal(accepted[key]) != row[key] if key == "qty" else str(accepted[key]) != str(row[key])
                for key in same_need
            ):
                raise ValueError("Sync the matching SAP purchase requisition before accepting its MRP precursor.")
            status = observe(db, actor, "mrp_results", key_for("mrp_results", row), row, ctx)
            observed[index] = status
            # The same requirement may previously have been actionable before the PR took ownership.
            if db.execute(
                text(
                    "select 1 from material_requirement where source_kind = 'mrp' "
                    "and source_doc_no = :plan_no and line_key = :line_no"
                ),
                row,
            ).scalar():
                actionable.append((index, {**row, "status": "cancelled"}))
        else:
            observe(db, actor, "mrp_results", key_for("mrp_results", row), row, ctx)
            actionable.append((index, row))
    return actionable, observed


def _domain_demand(entity: str, ctx: ImportContext) -> bool:
    if entity == "production_order_line" and ctx.system.startswith("erp:odoo:"):
        # Native component moves document the MO; local MRP explodes its BOM and ERP MRP supplies its net results.
        return False
    if entity == "mrp_results":
        return ctx.modes["mrp"] == "erp"
    if entity == "erp_purchase_requests":
        return ctx.modes["request"] != "off"
    if entity in {"production_plan", "production_order_line"}:
        return ctx.modes["mrp"] != "off"
    return True


def _write_row(
    db: Session, actor: Actor, entity: str, key: str, row: dict[str, Any], ctx: ImportContext
) -> tuple[str, str | None]:
    if entity in MASTERS:
        return _master(db, actor, entity, key, row, ctx)
    if entity == "unit_conversions":
        return _conversion(db, actor, row)
    if entity == "item_supplier_sources":
        return _source(db, actor, key, row, ctx)
    _check_observation(db, entity, row, ctx.system)
    return observe(db, actor, entity, key, row, ctx), None


def _master(
    db: Session, actor: Actor, entity: str, key: str, row: dict[str, Any], ctx: ImportContext
) -> tuple[str, str | None]:
    spec = MASTERS[entity]
    hierarchy: dict[str, Any] = {}
    if spec.name == "location":
        hierarchy = {c: row.pop(c) for c in ("parent_code", "plant_code", "location_code", "status") if c in row}
        if entity == "plants":
            row.setdefault("type", "plant")
        else:
            row.setdefault("type", "store")
            row.setdefault("is_stock_location", True)
    outcome, note = importer.apply_erp_master(db, actor, spec, row)
    if outcome == "rejected":
        return outcome, note
    if spec.name in {"supplier", "location"} and external_ref.resolve(db, spec.name, ctx.system, key) is None:
        external_ref.remember(db, actor, entity=spec.name, system=ctx.system, external_key=key, internal_id=row["code"])
    if hierarchy and _location_tree(db, actor, row["code"], hierarchy) and outcome == "unchanged":
        outcome = "updated"
    if entity == "contracts" and outcome != "unchanged":
        observe(db, actor, entity, key, row, ctx)
    return outcome, note


def _location_tree(db: Session, actor: Actor, location: str, row: dict[str, Any]) -> bool:
    unit = (
        db.execute(
            text("select code, parent_code, active from org_unit where location_code = :code"), {"code": location}
        )
        .mappings()
        .one()
    )
    parent_code = row.get("parent_code") or row.get("plant_code") or row.get("location_code")
    parent = unit["parent_code"]
    if parent_code:
        parent = db.execute(
            text(
                "select code from org_unit where location_code = :p or code = :p order by location_code nulls last limit 1"
            ),
            {"p": parent_code},
        ).scalar()
        if not parent:
            raise ValueError(f"parent location '{parent_code}' not found")
        cycle = db.execute(
            text(
                "with recursive ancestors as (select code, parent_code from org_unit where code = :p union "
                "select u.code, u.parent_code from org_unit u join ancestors a on a.parent_code = u.code) "
                "select 1 from ancestors where code = :c"
            ),
            {"p": parent, "c": unit["code"]},
        ).scalar()
        if cycle:
            raise ValueError("location parent would create a cycle")
    status = row.get("status")
    if status and status not in {"active", "inactive"}:
        raise ValueError("location status must be active or inactive")
    active = status == "active" if status else unit["active"]
    if parent == unit["parent_code"] and active == unit["active"]:
        return False
    db.execute(
        text("update org_unit set parent_code = :p, active = :a where code = :c"),
        {"p": parent, "a": active, "c": unit["code"]},
    )
    audit.record(
        db,
        actor,
        "erp.location_hierarchy",
        "org_unit",
        unit["code"],
        before=dict(unit),
        after={"parent_code": parent, "active": active},
    )
    return True


def _conversion(db: Session, actor: Actor, row: dict[str, Any]) -> tuple[str, str | None]:
    current = db.execute(
        text(
            "select factor, note from item_uom_conversion where item_code = :item_code "
            "and from_uom = :from_uom and to_uom = :to_uom"
        ),
        row,
    ).first()
    value = row["factor"]
    if value <= 0 or value != value.quantize(Decimal("0.000001")):
        raise ValueError("conversion factor must be positive and fit six decimal places")
    if current and tuple(current) == (value, row["note"]):
        return "unchanged", None
    # Use the same validation and audited write as a manually entered conversion.
    with Session(bind=db.connection(), join_transaction_mode="create_savepoint") as writer:
        uom.add(writer, actor, row["item_code"], row["from_uom"], row["to_uom"], value, note=row["note"])
    return ("updated" if current else "loaded"), None


def _source(db: Session, actor: Actor, key: str, row: dict[str, Any], ctx: ImportContext) -> tuple[str, str | None]:
    base = db.execute(text("select base_uom from item where code = :item_code"), row).scalar()
    if base is None:
        raise ValueError(f"item_code '{row['item_code']}' not found")
    if db.execute(text("select 1 from supplier where code = :supplier_code"), row).first() is None:
        raise ValueError(f"supplier_code '{row['supplier_code']}' not found")
    if (
        row["location_code"]
        and db.execute(text("select 1 from location where code = :location_code"), row).first() is None
    ):
        raise ValueError(f"location_code '{row['location_code']}' not found")
    if uom.factor(db, row["item_code"], row["order_uom"], base) is None:
        raise ValueError(uom.conflict(row["item_code"], row["order_uom"], base))
    if row["status"] not in {"active", "inactive"}:
        raise ValueError("source status must be active or inactive")
    old = (
        db.execute(
            text(
                "select supplier_item_code, order_uom, status, external_system, external_key "
                "from erp_item_supplier_source where item_code = :item_code and supplier_code = :supplier_code "
                "and location_code is not distinct from :location_code"
            ),
            row,
        )
        .mappings()
        .first()
    )
    values = {
        "supplier_item_code": row["supplier_item_code"],
        "order_uom": row["order_uom"],
        "status": row["status"],
        "external_system": ctx.system,
        "external_key": key,
    }
    if old is not None and old["external_system"] != ctx.system:
        raise ValueError("this source belongs to another ERP system")
    if old is not None and dict(old) == values:
        return "unchanged", None
    db.execute(
        text(
            "insert into erp_item_supplier_source (item_code, supplier_code, location_code, supplier_item_code, "
            "order_uom, status, external_system, external_key) values (:item_code, :supplier_code, :location_code, "
            ":supplier_item_code, :order_uom, :status, :external_system, :external_key) "
            "on conflict (item_code, supplier_code, location_code) do update set supplier_item_code = :supplier_item_code, "
            "order_uom = :order_uom, status = :status"
        ),
        {**row, **values},
    )
    audit.record(
        db, actor, "erp.source", "erp_item_supplier_source", key, before=dict(old) if old else None, after=values
    )
    return ("updated" if old else "loaded"), None


def _check_observation(db: Session, entity: str, row: dict[str, Any], system: str) -> None:
    if (
        row.get("supplier_code")
        and db.execute(text("select 1 from supplier where code = :supplier_code"), row).first() is None
    ):
        raise ValueError(f"supplier_code '{row['supplier_code']}' not found")
    if entity in {"planned_orders", "mrp_results", "erp_purchase_requests", "production_order_line", "production_plan"}:
        kind = DEMAND.get(entity, "mrp_result")
        from p2p.requests.demand_files import check_qty

        ref = demand.reference_for_import(db)
        reason = check_qty(row["qty"])
        if not reason and entity == "production_order_line" and system.startswith("erp:odoo:"):
            reason = check_status(row) or ref.check_material(row)
        elif not reason:
            reason = KINDS[kind].check(row, ref)
        if reason:
            raise ValueError(reason)
        if entity == "planned_orders":
            row["mrp_requirement_id"] = db.execute(
                text(
                    "select id from material_requirement where source_kind = 'mrp' "
                    "and source_doc_no = :plan_no and line_key = :line_no"
                ),
                row,
            ).scalar()
    if entity == "open_po":
        from p2p.erp import open_orders

        if system.startswith("erp:odoo:"):
            open_orders._check(db, {**row, "qty": row["ordered_qty"], "status": "acknowledged"})
        else:
            open_orders._check(db, row)
    if entity == "goods_receipts" and not row.get("reverses"):
        if not all(row.get(c) is not None for c in ("po_no", "po_line_no", "received_on", "qty_received")):
            raise ValueError("po_no, po_line_no, received_on and qty_received are required")
        if row["qty_received"] <= 0 or not 0 <= (row["qty_rejected"] or 0) <= row["qty_received"]:
            raise ValueError("receipt quantity must be positive and rejected quantity within the receipt quantity")
    if (
        entity == "invoices"
        and row.get("po_no")
        and db.execute(text("select 1 from po where no = :po_no"), row).first() is None
    ):
        raise ValueError(f"po_no '{row['po_no']}' not found")
    if entity == "payment_status":
        observed = db.execute(
            text(
                "select 1 from erp_document_observation where entity = 'invoices' and external_system = :system "
                "and payload ->> 'supplier_code' = :supplier_code and payload ->> 'invoice_no' = :invoice_no"
            ),
            {**row, "system": system},
        ).first()
        if (
            observed is None
            and db.execute(
                text(
                    "select 1 from invoice where supplier_code = :supplier_code and supplier_invoice_no = :invoice_no"
                ),
                row,
            ).first()
            is None
        ):
            raise ValueError(f"invoice '{row['invoice_no']}' not found for supplier '{row['supplier_code']}'")


def observe(db: Session, actor: Actor, entity: str, key: str, row: dict[str, Any], ctx: ImportContext) -> str:
    payload = json.dumps(row, default=str, sort_keys=True)
    digest = hashlib.sha256(payload.encode()).hexdigest()
    params = {
        "s": ctx.system,
        "e": entity,
        "k": key,
        "p": payload,
        "h": digest,
        "at": ctx.source_at,
        "r": ctx.run_id,
        "active": str(row.get("status") or "").lower() not in {"cancelled", "inactive", "reversed"},
    }
    old = (
        db.execute(
            text(
                "select version_hash, payload, source_at from erp_document_observation "
                "where external_system = :s and entity = :e and external_key = :k for update"
            ),
            params,
        )
        .mappings()
        .first()
    )
    if old and old["version_hash"] == digest:
        return "unchanged"
    if old and old["source_at"] and ctx.source_at and old["source_at"] > ctx.source_at:
        raise ValueError("the observation is older than the accepted version")
    db.execute(
        text(
            "insert into erp_document_observation (external_system, entity, external_key, payload, version_hash, "
            "source_at, active, sync_id) values (:s, :e, :k, cast(:p as jsonb), :h, :at, :active, :r) "
            "on conflict (external_system, entity, external_key) do update set payload = excluded.payload, "
            "version_hash = excluded.version_hash, source_at = excluded.source_at, active = excluded.active, "
            "sync_id = excluded.sync_id, accepted_at = now()"
        ),
        params,
    )
    audit.record(
        db,
        actor,
        "erp.observation",
        entity,
        key,
        before=old["payload"] if old else None,
        after={"external_system": ctx.system, "payload": json.loads(payload), "run_id": ctx.run_id},
    )
    return "updated" if old else "loaded"
