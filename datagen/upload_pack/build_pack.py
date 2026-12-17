"""Build and validate the independent Narmada upload pack without a database."""

import argparse
import csv
import io
import random
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from openpyxl import Workbook

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "backend"), str(ROOT / "datagen" / "generator")]

from validate_pack import validate  # noqa: E402

from p2p.erp import entity_import  # noqa: E402
from p2p.requests.demand_files import ERP_RECEIPT, KINDS  # noqa: E402

DATA = ROOT / "data" / "datasets"
SOURCE = DATA / "narmada-v1"
OUTPUT = DATA / "upload-pack-narmada-v1"
ARCHIVE = DATA / "ProcureOS-upload-pack-narmada-v1.zip"
STAMP = (2026, 12, 2, 9, 0, 0)
SEED = 20261202
MASTERS = "01-masters"
STOCK = "02-stock"
DEMAND = "03-demand"
FINANCE = "04-receiving-and-finance"
VARIANTS = "05-column-variants"
CHECKS = "06-checks"
RECEIPT_DATE = "2026-12-02"
PO_PLACEHOLDER = "NSW-REPLACE-PO"
PAYMENT_PLACEHOLDER = "NSW-REPLACE-PAYMENT"
INVOICE = "VANTA-NSW-1202"
RECEIPT_QTY = "20.0000"
PAYMENT_AMOUNT = "32922.00"

COMMON_ALIASES = {
    "product_code": "Material",
    "item_code": "Material",
    "need_by": "Basic Finish Date",
    "qty": "Order Quantity",
    "location_code": "Plant",
    "unit": "Order Unit",
    "order_no": "Production Order",
    "plan_no": "Plan ID",
    "status": "Document Status",
    "line_no": "Line Item",
}
KIND_ALIASES = {
    "production_order_line": {"item_code": "Component Material"},
    "mrp_result": {"basis": "Netting Basis", "location_code": "Storage Location"},
    "erp_pr": {"pr_no": "Purchase Requisition", "department_code": "Dept"},
    "sales_order": {"order_no": "Sales Document", "customer": "Sold-to Party", "need_date": "Requested Delivery Date"},
    "demand_plan": {"period": "Planning Month"},
    "joiner_kit": {"kit": "Kit ID"},
    "joiner_plan": {
        "kit": "Kit ID",
        "start_date": "Joining Date",
        "department": "Department Code",
        "count": "Headcount",
    },
    "goods_receipt": {
        "erp_receipt_no": "Material Document",
        "erp_line": "Material Document Item",
        "po_no": "Purchase Order",
        "po_line_no": "Purchase Order Item",
        "received_on": "Posting Date",
        "qty_received": "Received Qty",
        "qty_rejected": "Rejected Quantity",
        "challan": "Delivery Challan",
        "received_by": "Entered By",
    },
    "item": {"code": "Item Code", "description": "Material Description", "base_uom": "Base Unit", "hsn_sac": "HSN"},
    "supplier": {"code": "Supplier Code", "legal_name": "Legal Name"},
    "stock_opening": {"as_of": "Stock Date"},
    "bom": {"parent_item_code": "Parent Item Code", "component_item_code": "Component Item Code"},
    "supplier_statement": {
        "date": "Document Date",
        "type": "Document Type",
        "document_no": "Doc No",
        "amount": "Value",
    },
    "bank_statement": {
        "date": "Value Date",
        "utr": "Bank Reference",
        "narration": "Particulars",
        "debit": "Withdrawal",
    },
}
ALTERNATES = [
    {"item_code": "NSW-AL-FLAT", "substitute_code": "NSW-AL-ALT", "note": "Engineering approval required for rework"},
]


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        return list(reader.fieldnames or []), list(reader)


def zip_member(archive, name, data):
    entry = ZipInfo(name, STAMP)
    archive.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=9)


def write_workbook(path, header, rows):
    book = Workbook()
    book.properties.creator = "Narmada Switchgear"
    book.properties.created = datetime(*STAMP)  # noqa: DTZ001 - XLSX stores this UTC metadata without a zone
    sheet = book.active
    sheet.title = "Upload"
    sheet.freeze_panes = "A2"
    for values in [header, *[[row.get(key, "") for key in header] for row in rows]]:
        sheet.append(values)
    for cell in sheet[1]:
        sheet.column_dimensions[cell.column_letter].width = max(16, min(34, len(cell.value) + 3))
    original = io.BytesIO()
    book.save(original)
    book.close()
    with ZipFile(original) as source, ZipFile(path, "w") as target:
        for name in sorted(source.namelist()):
            payload = source.read(name)
            if name == "docProps/core.xml":
                payload = re.sub(
                    rb"(<dcterms:modified\b[^>]*>)[^<]+",
                    rb"\g<1>2026-12-02T09:00:00Z",
                    payload,
                )
            zip_member(target, name, payload)


def write_table(path, header, rows, *, excel=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, header, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    if excel:
        write_workbook(path.with_suffix(".xlsx"), header, rows)


def columns(spec):
    return [name for name, _ in spec.columns]


def write_variant(root, kind, header, rows, rng):
    aliases = COMMON_ALIASES | KIND_ALIASES.get(kind, {})
    if kind.endswith("-confirm"):
        aliases = aliases | {"need_by": "Basic Fnish Dte"}
    renamed = [aliases.get(key, key) for key in header]
    if renamed == header:
        renamed[0] = header[0].replace("_", " ").title()
    mapping = dict(zip(renamed, header, strict=True))
    if len(mapping) != len(header):
        raise ValueError(f"{kind}: overlapping aliases")
    rng.shuffle(renamed)
    rewritten = [{label: row.get(key, "") for label, key in mapping.items()} for row in rows]
    if kind.removesuffix("-confirm") == "production_order":
        renamed += (
            ["Material Description", "Storage Location"] if kind.endswith("-confirm") else ["Material Description"]
        )
        _, items = read_csv(SOURCE / "master" / "item.csv")
        names = {item["code"]: item["name"] for item in items}
        for row in rewritten:
            row["Material Description"] = names[row["Material"]]
            if kind.endswith("-confirm"):
                row["Storage Location"] = {"NSW-VAD": "V001", "NSW-HSR": "H001"}[row["Plant"]]
    write_table(root / VARIANTS / f"{kind}.csv", renamed, rewritten, excel=kind != "bank_statement")
    return mapping


def write_masters(root):
    variants = {}
    for path in sorted((SOURCE / "master").glob("*.csv")):
        header, rows = read_csv(path)
        if path.stem == "item_substitute":
            rows = ALTERNATES
        base = STOCK if path.stem == "stock_opening" else MASTERS
        write_table(root / base / "master" / path.name, header, rows)
        if rows:
            variants[path.stem] = header, rows
    shutil.copyfile(ROOT / "datagen/catalog/narmada/company.yaml", root / MASTERS / "company.yaml")
    bom = read_csv(SOURCE / "erp/bom.csv")
    write_table(root / MASTERS / "erp/bom.csv", *bom)
    _, rates = read_csv(SOURCE / "master/price_record.csv")
    pairs = {}
    for rate in rates:
        item, supplier = rate["item_code"], rate["supplier_code"]
        for place in ("NSW-VAD", "NSW-HSR"):
            if rate["location_code"] and rate["location_code"] != place:
                continue
            pairs[item, supplier, place] = {
                "item_code": item,
                "supplier_code": supplier,
                "location_code": place,
                "supplier_item_code": f"{supplier[4:]}-{item[4:]}",
                "order_uom": rate["uom"],
                "status": "active",
            }
    write_table(
        root / MASTERS / "erp/item_supplier_source.csv",
        columns(entity_import.schema("item_supplier_sources")),
        list(pairs.values()),
        excel=False,
    )
    _, places = read_csv(SOURCE / "master/location.csv")
    stores = [
        {
            **place,
            "code": f"{place['code']}-BUF",
            "name": f"{place['city']} inbound buffer store",
            "type": "store",
            "loc_short": f"{place['loc_short']}B",
            "plant_code": place["code"],
            "status": "active",
        }
        for place in places
        if place["type"] == "plant"
    ]
    write_table(
        root / MASTERS / "erp/store_location.csv", columns(entity_import.schema("store_locations")), stores, excel=False
    )
    for path in sorted((SOURCE / "history").glob("*.csv")):
        write_table(root / STOCK / "history" / path.name, *read_csv(path), excel=path.stem == "stock_movement")
    return variants | {"bom": bom}


def write_finance(root):
    files = {
        "goods_receipt": (
            columns(ERP_RECEIPT.spec()),
            [
                {
                    "erp_receipt_no": "NSERP-GR-1202",
                    "erp_line": "10",
                    "po_no": PO_PLACEHOLDER,
                    "po_line_no": "1",
                    "received_on": RECEIPT_DATE,
                    "qty_received": RECEIPT_QTY,
                    "qty_rejected": "0",
                    "challan": "VANTA-NSDC-1202-B",
                    "received_by": "operations@narmadaswitchgear.example",
                }
            ],
        ),
        "supplier_statement": (
            ["date", "type", "document_no", "amount", "reference"],
            [
                dict(
                    date=RECEIPT_DATE,
                    type="invoice",
                    document_no=INVOICE,
                    amount=PAYMENT_AMOUNT,
                    reference="Copper flat",
                ),
                dict(
                    date=RECEIPT_DATE,
                    type="payment",
                    document_no=PAYMENT_PLACEHOLDER,
                    amount=PAYMENT_AMOUNT,
                    reference="NSW-UTR-1202A",
                ),
            ],
        ),
        "bank_statement": (
            ["date", "utr", "narration", "debit", "credit"],
            [
                dict(
                    date=RECEIPT_DATE,
                    utr="NSW-UTR-1202A",
                    narration=f"NEFT {PAYMENT_PLACEHOLDER}",
                    debit=PAYMENT_AMOUNT,
                ),
                dict(date=RECEIPT_DATE, utr="NSW-UTR-1202X", narration="Unidentified debit", debit="587.23"),
            ],
        ),
    }
    for kind, (header, rows) in files.items():
        write_table(root / FINANCE / f"{kind}.csv", header, rows, excel=kind != "bank_statement")
    return files


def write_checks(root, demand, bom, finance):
    prefix = root / CHECKS
    header, rows = demand["production_order_line"]
    row = rows[0]
    write_table(
        prefix / "unknown-and-negative.csv",
        header,
        [
            {**row, "item_code": "NSW-NOT-REGISTERED"},
            {**row, "qty": "-3"},
        ],
    )
    header, rows = demand["production_order"]
    write_table(prefix / "impossible-date.csv", header, [{**rows[0], "need_by": "2027-02-30"}])
    write_table(prefix / "duplicate-key.csv", header, [{**rows[0], "order_no": "NSMO-INVALID-DUP"}] * 2)
    write_table(
        prefix / "missing-column.csv",
        [key for key in header if key != "qty"],
        [{key: value for key, value in rows[0].items() if key != "qty"}],
    )
    header, rows = bom
    cycle = next(row for row in rows if row["parent_item_code"] == "NSW-SUB-JOINT")
    write_table(
        prefix / "bom-cycle.csv", header, [{**cycle, "line_no": "99", "component_item_code": "NSW-LTDB", "uom": "NOS"}]
    )
    header, rows = finance["bank_statement"]
    write_table(prefix / "bank-invalid.csv", header, [{**rows[0], "date": "2026-12-99"}], excel=False)
    header, rows = finance["supplier_statement"]
    write_table(prefix / "supplier-invalid.csv", header, [{**rows[0], "type": "transfer instruction"}])
    header, rows = finance["goods_receipt"]
    write_table(prefix / "receipt-invalid.csv", header, [{**rows[0], "received_on": "2026-12-99"}])


def build(out):
    rng = random.Random(SEED)  # noqa: S311 - stabilise the order of synthetic client headers
    masters = write_masters(out)
    demand = {kind: read_csv(SOURCE / "inputs" / f"{kind}.csv") for kind in KINDS}
    for kind, (header, rows) in demand.items():
        write_table(out / DEMAND / "inputs" / f"{kind}.csv", header, rows)
    shutil.copyfile(SOURCE / "erp/mrp_expected.csv", out / DEMAND / "vadodara-mrp-expected.csv")
    finance = write_finance(out)
    bom = read_csv(SOURCE / "erp/bom.csv")
    tables = masters | demand | finance | {"production_order-confirm": demand["production_order"]}
    mappings = {kind: write_variant(out, kind, *data, rng) for kind, data in tables.items()}
    write_checks(out, demand, bom, finance)
    shutil.copyfile(HERE / "README.md", out / "00-README.md")
    validate(out, mappings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUTPUT)
    parser.add_argument("--zip", type=Path, default=ARCHIVE)
    args = parser.parse_args()
    build(args.out)
    args.zip.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(args.zip, "w") as archive:
        for file in sorted(args.out.rglob("*")):
            if file.is_file():
                zip_member(archive, file.relative_to(args.out).as_posix(), file.read_bytes())
    print(f"\nZIP written to {args.zip}")


if __name__ == "__main__":
    main()
