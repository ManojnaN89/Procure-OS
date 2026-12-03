"""Assemble the screen pack from the independently validated Narmada data."""

from decimal import Decimal
from pathlib import Path
from shutil import copyfile, copytree
from unittest.mock import patch

import build_pack as legacy
from narmada_v2_guide import CASES, MASTER_FILES, STEPS, write_guides
from p2p.formulas.reconciliation import Ours, match_statement
from p2p.invoices import bank_statement, vendor_statement
from p2p.masters.importer import CHECKS
from p2p.requests import demand
from p2p.requests.demand_files import KINDS
from reportlab.pdfgen.canvas import Canvas
from validate_pack import MASTER, Pack, parse, table

CLEAN = "CLEAN"
MESSY = "MESSY"
RECEIPTS = "12-goods-receipt-and-inspection"
STATEMENTS = "16-bank-and-supplier-statements"
BAD = "B-bad-rows"
CHANGES = "C-demand-changes"
BANK_CASES = "F-receipts-and-bank"

QUANTITY = Decimal(30)
RATE = Decimal("880.00")
TAXABLE = QUANTITY * RATE
TAX = (TAXABLE * Decimal("0.09")).quantize(Decimal("0.01"))
TOTAL = TAXABLE + TAX * 2


def copy_pair(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for path in (source, source.with_suffix(".xlsx")):
        if path.is_file():
            copyfile(path, target / path.name)


def write_statements(source: Path, clean: Path, messy: Path) -> None:
    finance = source / legacy.FINANCE
    copy_pair(finance / "goods_receipt.csv", clean / RECEIPTS)
    header, (matched, unmatched) = legacy.read_csv(finance / "bank_statement.csv")
    legacy.write_table(
        clean / STATEMENTS / "bank_statement.csv",
        header,
        [{**matched, "debit": str(TOTAL)}],
        excel=False,
    )
    legacy.write_table(
        messy / BANK_CASES / "unmatched-bank.csv", header, [unmatched], excel=False
    )

    header, (invoice, payment) = legacy.read_csv(finance / "supplier_statement.csv")
    invoice.update(amount=str(TOTAL), reference="Copper earthing tape")
    payment.update(amount=str(TOTAL))
    legacy.write_table(
        clean / STATEMENTS / "supplier_statement.csv", header, [invoice, payment]
    )
    legacy.write_table(
        messy / BANK_CASES / "supplier-difference.csv",
        header,
        [{**invoice, "amount": str(TOTAL + Decimal("100.00"))}, payment],
    )


def write_bank_proofs(source: Path, out: Path) -> None:
    out.mkdir()
    masters = source / legacy.MASTERS / "master"
    _, suppliers = legacy.read_csv(masters / "supplier.csv")
    _, accounts = legacy.read_csv(masters / "supplier_bank_account.csv")
    names = {row["code"]: row["legal_name"] for row in suppliers}
    for account in accounts:
        code = account["supplier_code"]
        proof = Canvas(str(out / f"{code}.pdf"), invariant=1)
        proof.setTitle(f"Narmada rehearsal bank proof for {code}")
        lines = (
            "Synthetic bank letter - Narmada screen rehearsal",
            "Test fixture only. This document has no banking validity.",
            f"Supplier: {names[code]} ({code})",
            f"Bank: {account['bank_code']}",
            f"Account: {account['account_no']}",
            f"IFSC: {account['ifsc']}",
        )
        for index, line in enumerate(lines):
            proof.drawString(54, 780 - 24 * index, line)
        proof.save()


def write_bad_rows(source: Path, out: Path) -> None:
    components = source / legacy.DEMAND / "inputs/production_order_line.csv"
    header, rows = legacy.read_csv(components)
    breaker = next(row for row in rows if row["item_code"] == "NSW-ACB-1600")
    legacy.write_table(
        out / "negative-and-fractional-nos.csv",
        header,
        [{**breaker, "qty": "-1"}, {**breaker, "qty": "1.5"}],
    )
    legacy.write_table(out / "unknown-unit.csv", header, [{**breaker, "unit": "BLORP"}])

    masters = source / legacy.MASTERS / "master"
    header, rates = legacy.read_csv(masters / "price_record.csv")
    legacy.write_table(
        out / "price-with-text.csv", header, [{**rates[0], "price": "Rs eight hundred"}]
    )
    header, items = legacy.read_csv(masters / "item.csv")
    new_item = {**items[0], "code": "NSW-CASE-TEST"}
    legacy.write_table(
        out / "duplicate-code-case.csv",
        header,
        [new_item, {**new_item, "code": "nsw-case-test"}],
    )
    header, suppliers = legacy.read_csv(masters / "supplier.csv")
    supplier = suppliers[0]
    legacy.write_table(
        out / "invalid-gstin.csv",
        header,
        [{**supplier, "code": "NSV-BAD-GST", "gstin": supplier["gstin"][:-1] + "0"}],
    )
    legacy.write_table(
        out / "gstin-state-mismatch.csv",
        header,
        [{**supplier, "code": "NSV-BAD-STATE", "state_code": "33"}],
    )
    (out / "empty.csv").write_bytes(b"")
    header, _ = legacy.read_csv(source / legacy.DEMAND / "inputs/production_order.csv")
    legacy.write_table(out / "header-only.csv", header, [])
    copyfile(masters / "supplier.csv", out / "supplier-as-items.csv")
    header, rows = legacy.read_csv(source / legacy.MASTERS / "erp/bom.csv")
    row = next(row for row in rows if row["parent_item_code"] == "NSW-LTDB")
    legacy.write_table(
        out / "bom-self-loop.csv",
        header,
        [{**row, "line_no": "99", "component_item_code": "NSW-LTDB", "uom": "NOS"}],
    )


def write_demand_changes(source: Path, out: Path) -> None:
    header, (ltdb, mcc, apfc, _) = legacy.read_csv(
        source / legacy.DEMAND / "inputs/production_order.csv"
    )
    legacy.write_table(out / "changed-quantity.csv", header, [{**ltdb, "qty": "4"}])
    legacy.write_table(
        out / "changed-date.csv", header, [{**mcc, "need_by": "2027-01-22"}]
    )
    legacy.write_table(
        out / "cancelled-order.csv",
        [*header, "status"],
        [{**apfc, "status": "cancelled"}],
    )


def build_screen_pack(source: Path, out: Path) -> None:
    clean, messy = out / CLEAN, out / MESSY
    for folder in STEPS:
        (clean / folder).mkdir(parents=True)
    for stem, _ in MASTER_FILES:
        folder = "erp" if stem == "bom" else "master"
        copy_pair(
            source / legacy.MASTERS / folder / f"{stem}.csv", clean / "01-masters"
        )
    copy_pair(
        source / legacy.STOCK / "master/stock_opening.csv", clean / "04-opening-stock"
    )
    demand = source / legacy.DEMAND
    for path in sorted((demand / "inputs").glob("*.csv")):
        folder = (
            "05-production-orders"
            if path.stem == "production_order"
            else "06a-other-demand"
        )
        copy_pair(path, clean / folder)
    copy_pair(demand / "vadodara-mrp-expected.csv", clean / "06-mrp-and-release")
    copytree(source / legacy.VARIANTS, messy / "A-column-names")
    copytree(source / legacy.CHECKS, messy / BAD)
    write_bad_rows(source, messy / BAD)
    write_demand_changes(source, messy / CHANGES)
    write_bank_proofs(source, clean / "02-supplier-and-contract-checks/bank-proofs")
    write_statements(source, clean, messy)
    write_guides(out, source)


def validate_bad_rows(pack: Pack, bad: Path) -> None:
    for filename, fragments in {
        "negative-and-fractional-nos": ("more than zero", "whole number"),
        "unknown-unit": ("no conversion",),
    }.items():
        problems = pack.demand(
            bad / f"{filename}.csv", "production_order_line", None, records=pack.ref
        )
        assert len(problems) == len(fragments) and all(
            part in problem for part, problem in zip(fragments, problems, strict=True)
        ), problems

    rows, errors = parse(bad / "price-with-text.csv", MASTER["price_record"])
    assert not rows and len(errors) == 1 and "price" in errors[0].lower(), errors
    for filename, fragment in {
        "invalid-gstin": "not a valid GSTIN",
        "gstin-state-mismatch": "does not match",
    }.items():
        rows, errors = parse(bad / f"{filename}.csv", MASTER["supplier"])
        assert not errors and len(rows) == 1, errors
        assert fragment in (CHECKS["supplier"](rows[0][1]) or ""), filename
    assert not (bad / "empty.csv").read_bytes()
    header, rows = table(bad / "header-only.csv")
    assert header and not rows
    _, rows = table(bad / "duplicate-code-case.csv")
    first, second = (row["code"] for row in rows)
    assert first != second and first.casefold() == second.casefold()
    header, rows = table(bad / "supplier-as-items.csv")
    assert "legal_name" in header and "base_uom" not in header and len(rows) == 15
    _, rows = table(bad / "bom-self-loop.csv")
    assert "loops" in pack.bom(rows, baseline=True)[0]


def validate_statements(out: Path) -> None:
    clean = out / CLEAN / STATEMENTS
    messy = out / MESSY / BANK_CASES
    for path, amount in (
        (clean / "bank_statement.csv", TOTAL),
        (messy / "unmatched-bank.csv", Decimal("587.23")),
    ):
        lines, bad, skipped = bank_statement.parse(path.read_text(encoding="utf-8"))
        assert not (bad or skipped) and len(lines) == 1 and lines[0].amount == amount, (
            path
        )
    for path, wanted in (
        (clean / "supplier_statement.csv", ["matched", "matched"]),
        (messy / "supplier-difference.csv", ["amount_differs", "matched"]),
    ):
        their, bad = vendor_statement.parse(path.read_bytes(), path.name)
        assert not bad and len(their) == 2, path
        ours = [
            Ours("NS-PI", "invoice", legacy.INVOICE, their[0].on, TOTAL),
            Ours(
                legacy.PAYMENT_PLACEHOLDER,
                "payment",
                legacy.PAYMENT_PLACEHOLDER,
                their[1].on,
                TOTAL,
                "NSW-UTR-1202A",
            ),
        ]
        assert [result.outcome for result in match_statement(their, ours)] == wanted, (
            path
        )


def validate_demand_changes(pack: Pack, folder: Path, baseline: Path) -> None:
    kind = KINDS["production_order"]
    rows, errors = parse(baseline, kind.spec(), optional=kind.optional)
    assert not errors, errors
    existing = {}
    for index, (_, row) in enumerate(rows, 1):
        record = {**kind.record(row, pack.ref), "id": index}
        kind.accepted(record, pack.ref)
        existing[(row["order_no"],)] = record
    for filename, expected in (
        ("changed-quantity", "qty"),
        ("changed-date", "need_by"),
        ("cancelled-order", "cancelled"),
    ):
        path = folder / f"{filename}.csv"
        rows, errors = parse(path, kind.spec(), optional=kind.optional)
        assert not errors and len(rows) == 1, path
        report = demand.DemandReport(dry_run=True)
        with patch.object(demand, "_existing", return_value=existing):
            got = demand._check_rows(None, kind, rows, pack.ref, report)
        assert not report.rejected and got.rows == 0 and len(got.changes) == 1, path
        change = got.changes[0]
        if expected == "cancelled":
            assert change.after["status"] == "cancelled"
        else:
            assert change.before[expected] != change.after[expected], path


def validate_screen_pack(source: Path, out: Path) -> None:
    for folder in STEPS:
        guide = (out / CLEAN / folder / "STEP.md").read_text(encoding="utf-8")
        assert "## WHAT YOU SHOULD SEE" in guide, folder
    for path in sorted(out.rglob("*.xlsx")):
        assert table(path) == table(path.with_suffix(".csv")), path
    variants = out / MESSY / "A-column-names"
    assert {path.name for path in variants.iterdir() if path.suffix != ".md"} == {
        path.name for path in (source / legacy.VARIANTS).iterdir()
    }
    for folder in CASES:
        directory = out / MESSY / folder
        guide = (directory / "CASES.md").read_text(encoding="utf-8")
        for path in directory.iterdir():
            if path.name != "CASES.md":
                assert path.name in guide or (
                    path.suffix == ".xlsx" and path.with_suffix(".csv").name in guide
                ), path
    pack = Pack(source)
    validate_demand_changes(
        pack,
        out / MESSY / CHANGES,
        out / CLEAN / "05-production-orders/production_order.csv",
    )
    _, accounts = legacy.read_csv(
        source / legacy.MASTERS / "master/supplier_bank_account.csv"
    )
    proofs = out / CLEAN / "02-supplier-and-contract-checks/bank-proofs"
    assert {path.stem for path in proofs.glob("*.pdf")} == {
        account["supplier_code"] for account in accounts
    }
    assert all(path.read_bytes().startswith(b"%PDF-") for path in proofs.glob("*.pdf"))
    validate_bad_rows(pack, out / MESSY / BAD)
    validate_statements(out)
    print(
        "V2 validator passed: step guides, case coverage, CSV/XLSX pairs, bad rows, demand keys and statements."
    )
