"""Publish a full connector snapshot from a generated synthetic company or replay dataset."""

import csv
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from master_files import HEADERS, read, write_csv

INPUTS = {
    "production_plan": ("production_order", "order_no product_code qty need_by location_code reason status"),
    "production_order_line": ("production_order_line", "order_no item_code qty unit need_by status"),
    "mrp_result": ("mrp_result", "plan_no line_no item_code qty unit need_by location_code basis status"),
    "planned_order": ("planned_order", "plan_no line_no item_code qty unit need_by location_code basis status"),
    "erp_pr": ("erp_pr", "pr_no line_no item_code qty unit need_by location_code department_code basis status"),
    "sales_order": ("sales_order", "order_no customer product_code qty need_date"),
    "demand_plan": ("demand_plan", "plan_no product_code qty period status"),
    "goods_receipt": ("goods_receipt", "erp_receipt_no erp_line po_no po_line_no received_on qty_received "
                                   "qty_rejected reject_reason challan received_by serials reverses"),
}
INVOICE = "supplier_code invoice_no invoice_date po_no taxable gst total currency status".split()
PAYMENT = "payment_ref invoice_no supplier_code status amount currency paid_on as_of".split()


def _rows(path: Path) -> list[dict[str, str]]:
    return read(path) if path.is_file() else []


def _publish_csv(folder: Path, name: str, fields: list[str], rows: list[dict[str, Any]]) -> None:
    write_csv(folder / f"{name}.csv", fields, [{field: row.get(field, "") for field in fields} for row in rows])


def _finance(dataset: Path, exported_at: datetime) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    history = dataset / "history"
    day = exported_at.date().isoformat()
    companies = _rows(dataset / "master" / "company.csv")
    currency = (companies[0].get("currency") or "INR") if companies else "INR"
    invoices = {
        row["no"]: {
            "supplier_code": row["supplier_code"], "invoice_no": row["supplier_invoice_no"],
            "invoice_date": row["invoice_date"], "taxable": row["taxable"],
            "gst": f"{sum((Decimal(row.get(field) or '0') for field in ('cgst', 'sgst', 'igst', 'cess')), Decimal(0)):.2f}",
            "total": row["total"], "currency": currency, "status": row["status"],
        }
        for row in _rows(history / "invoice.csv")
        if row["supplier_invoice_no"] and row["invoice_date"] <= day
    }
    canonical_invoices = {(r["supplier_code"], r["invoice_no"]): r for r in invoices.values()}
    payments = {r["no"]: r for r in _rows(history / "payment.csv") if r["paid_on"] and r["paid_on"] <= day}
    allocations = []
    for row in _rows(history / "payment_allocation.csv"):
        payment, invoice = payments.get(row["payment_no"]), invoices.get(row["invoice_no"])
        if payment is None or invoice is None:
            continue
        allocations.append({
            "payment_ref": payment["no"], "invoice_no": invoice["invoice_no"], "supplier_code": invoice["supplier_code"],
            "status": "paid", "amount": row["amount"], "currency": currency, "paid_on": payment["paid_on"], "as_of": day,
        })
    unique = {(r["payment_ref"], r["supplier_code"], r["invoice_no"]): r for r in allocations}
    return list(canonical_invoices.values()), list(unique.values())


def write(
    profile: Any, dataset: Path, *, exported_at: datetime, destination: Path | None = None,
) -> dict[str, int]:
    """Opt in after dataset generation. Use the replay export clock supplied by the caller."""
    import erp_mrp

    if exported_at.utcoffset() is None:
        raise ValueError("connector snapshot timestamp needs a time-zone offset")
    target = destination or dataset / "erp"
    target.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target) as tmp:
        folder = Path(tmp)
        master = dataset / "master"
        counts: dict[str, int] = {}

        def emit(name: str, columns: list[str], rows: list[dict[str, Any]]) -> None:
            _publish_csv(folder, name, columns, rows)
            counts[name] = len(rows)

        for name in ("supplier", "contract", "price_record", "cost_centre", "gl_account", "budget"):
            columns = HEADERS[name].split(",")
            # Workflow, activation and certificates are managed by the company.
            held = {"supplier": {"status", "registered_by", "pan_status", "lower_tds_rate", "lower_tds_limit", "lower_tds_valid_to"},
                    "contract": {"status"}, "cost_centre": {"owner_user"}}.get(name, set())
            rows = _rows(master / f"{name}.csv")
            for row in rows:
                for field in held:
                    row[field] = ""
            if name == "price_record":
                for row in rows:
                    if row.get("contract_code"):
                        row["status"] = ""
            emit(name, columns, rows)

        locations = _rows(master / "location.csv")
        emit("plant", HEADERS["location"].split(",") + ["parent_code", "status"],
             [r for r in locations if r.get("type") not in {"store", "warehouse"}])
        emit("store_location", HEADERS["location"].split(",") + ["parent_code", "status", "plant_code", "location_code"],
             [r for r in locations if r.get("type") in {"store", "warehouse"}])
        prices = _rows(master / "price_record.csv")
        sources = {}
        for row in prices:
            key = (row["item_code"], row["supplier_code"], row.get("location_code", ""))
            sources[key] = {"item_code": key[0], "supplier_code": key[1], "location_code": key[2],
                            "order_uom": row["uom"], "status": "active"}
        emit("item_supplier_source", "item_code supplier_code location_code supplier_item_code order_uom status".split(),
             list(sources.values()))
        emit("item_uom_conversion", "item_code from_uom to_uom factor note".split(),
             _rows(master / "item_uom_conversion.csv"))

        inputs = dataset / "inputs"
        mrp_profile = profile.data.get("mrp")
        for name, columns in erp_mrp.FILES.items():
            if name in {"mrp_expected", "production_plan"}:
                continue
            existing = target / f"{name}.csv"
            if name == "items":
                planning = {row["code"]: row for row in erp_mrp._master(profile)} if mrp_profile else {}
                rows = [{**row, **planning.get(row["code"], {})} for row in _rows(master / "item.csv")]
            elif existing.is_file():
                rows = read(existing)
                with existing.open(encoding="utf-8", newline="") as stream:
                    columns = next(csv.reader(stream), columns)
            elif name == "bom":
                rows = _rows(inputs / "bom.csv")
            elif name == "stock_on_hand" and mrp_profile:
                rows = erp_mrp._stock(profile)
            elif name == "open_pos" and mrp_profile:
                rows = erp_mrp._open_pos(profile)
            else:
                rows = []
            if name == "stock_on_hand":
                item_codes = {row["code"] for row in _rows(master / "item.csv")}
                rows = [row for row in rows if row["item_code"] in item_codes]
            emit(name, columns, rows)

        for name, (input_name, fields) in INPUTS.items():
            path = inputs / f"{input_name}.csv"
            rows = _rows(path)
            if name == "planned_order" and not path.is_file():
                rows = _rows(inputs / "mrp_result.csv")
            emit(name, fields.split(), rows)

        invoices, payments = _finance(dataset, exported_at)
        emit("invoice", INVOICE, invoices)
        emit("payment_status", PAYMENT, payments)
        files = [{"name": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                 for path in sorted(folder.glob("*.csv"))]
        snapshot_id = hashlib.sha256(json.dumps([exported_at.isoformat(), files], sort_keys=True).encode()).hexdigest()
        manifest = folder / "manifest.json"
        manifest.write_text(json.dumps({"snapshot_id": snapshot_id, "exported_at": exported_at.isoformat(),
                                        "files": files}, indent=2) + "\n", encoding="utf-8")
        for entry in files:
            (folder / entry["name"]).replace(target / entry["name"])
        manifest.replace(target / "manifest.json")
    return counts
