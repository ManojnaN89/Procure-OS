"""Statements in the layout a bank or a supplier really sends: the columns are found by code, a person confirms them once
for the bank account or the supplier, and the next files load by themselves. Given, when, then in each test. All names,
numbers and amounts are invented."""

import io
import json
from datetime import date, datetime
from decimal import Decimal

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_bank_statement import _run
from test_invoices import TODAY, _goods, _headers, _invoice, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import _people
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.invoices import bank_statement, statement_columns, vendor_statement
from p2p.invoices.service import InvoiceError
from p2p.invoices.statement_columns import BankLayout, NeedsMapping, VendorLayout
from p2p.main import app
from p2p.platform import users
from p2p.platform.sod import user

client = TestClient(app)
D = Decimal


def _xlsx(rows: list[list[object]]) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _csv(rows: list[list[str]]) -> bytes:
    return ("\n".join(",".join(f'"{c}"' if "," in c else c for c in r) for r in rows) + "\n").encode()


def hdfc_like(pay_no: str, amount: str = "1,180.00") -> list[list[object]]:
    """Account lines above the headings, headings with dots, dd/mm/yy dates, a summary block below."""
    return [
        ["Synthetic Bank Ltd", "", "", "", "", "", ""],
        ["Account Branch : RAMPUR PUNE", "", "", "", "", "", ""],
        ["Statement From : 01/11/26 To : 30/11/26", "", "", "", "", "", ""],
        ["Account No : 50100000000001  Currency : INR", "", "", "", "", "", ""],
        ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"],
        [
            "13/11/26",
            f"NEFT DR-SYNB0000123-S1 SUPPLIES-{pay_no}",
            "SYNBN26317000001",
            "13/11/26",
            amount,
            "",
            "98,820.00",
        ],
        ["14/11/26", "INTEREST PAID TILL 14/11/26", "0000000000000001", "14/11/26", "", "31.50", "98,851.50"],
        ["", "", "", "", "", "", ""],
        ["STATEMENT SUMMARY :-", "", "", "", "", "", ""],
        ["Opening Balance", "Dr Count", "Cr Count", "Debits", "Credits", "Closing Bal", ""],
        ["100,000.00", "1", "1", "1,180.00", "31.50", "98,851.50", ""],
        ["Generated On: 30/11/26", "", "", "", "", "", ""],
    ]


# ---- the three typical layouts, by code ----------------------------------------------------------------------


def _read(rows: list[list[str]]) -> tuple[list[bank_statement.Line], list[dict[str, str]], list[dict[str, object]]]:
    proposal = BankLayout.propose(rows)
    assert proposal.header_row is not None and not proposal.problems, proposal
    cols = BankLayout.columns_of(rows, proposal.header_row, proposal.mapping)
    return bank_statement.parse_rows(rows, proposal.header_row, cols)  # type: ignore[return-value]


def test_an_sbi_like_export_with_description_ref_no_and_debit_credit_columns_is_read() -> None:
    rows = [
        ["Account Name :", "ASHA TOOLS PVT LTD"], ["Account Number :", "00000000123456"],
        ["Txn Date", "Value Date", "Description", "Ref No./Cheque No.", "Debit", "Credit", "Balance"],
        ["13 Nov 2026", "13 Nov 2026", "NEFT PAY-1 S1 SUPPLIES", "SBIN0000000123", "1,180.00", "", "9,000.00"],
        ["14 Nov 2026", "14 Nov 2026", "BY TRANSFER RTN PAY-2", "SBIN0000000124", "", "500.00", "9,500.00"],
        ["Total", "", "", "", "1,180.00", "500.00", ""],
    ]  # fmt: skip

    lines, bad, skipped = _read(rows)

    assert bad == []
    assert [(ln.paid_on, ln.utr, ln.direction, ln.amount) for ln in lines] == [
        (date(2026, 11, 13), "SBIN0000000123", "debit", D("1180.00")),
        (date(2026, 11, 14), "SBIN0000000124", "credit", D("500.00")),
    ]
    assert lines[0].reference == "NEFT PAY-1 S1 SUPPLIES"
    assert [s["why"] for s in skipped] == [
        "account information above the column headings", "account information above the column headings",
        "a total or summary line",
    ]  # fmt: skip


def test_an_hdfc_like_export_with_dots_two_digit_years_and_a_summary_block_is_read() -> None:
    rows = [[str(c) for c in r] for r in hdfc_like("PAY-9")]

    lines, bad, skipped = _read(rows)

    assert bad == []
    assert [(ln.paid_on, ln.utr, ln.direction, ln.amount) for ln in lines] == [
        (date(2026, 11, 13), "SYNBN26317000001", "debit", D("1180.00")),
        (date(2026, 11, 14), "0000000000000001", "credit", D("31.50")),
    ]
    reasons = [s["why"] for s in skipped]
    assert reasons.count("account information above the column headings") == 4
    assert "after the end of the statement" in reasons and "no date and no amount" in reasons


def test_an_icici_like_excel_with_real_date_cells_and_a_dr_cr_marker_column_is_read() -> None:
    sheet = _xlsx(
        [
            ["Detailed Statement", None, None, None, None, None],
            ["S No.", "Value Date", "Transaction Date", "Cheque Number", "Transaction Remarks", "Withdrawal Amount (INR )", "Deposit Amount (INR )", "Balance (INR )"],
            [1, datetime(2026, 11, 13), datetime(2026, 11, 13), "", "NEFT/PAY-3/S1 SUPPLIES", 1180.0, 0, 5000.5],  # noqa: DTZ001 - Excel dates have no zone
            [2, datetime(2026, 11, 15), datetime(2026, 11, 14), "", "CREDIT RTN PAY-4", 0, 250, 5250.5],  # noqa: DTZ001
        ]
    )  # fmt: skip
    marker = _xlsx(
        [
            ["Date", "Particulars", "Amount", "Dr/Cr", "Balance"],
            ["13-11-2026", "NEFT PAY-5", "1,180.00", "DR", "9,000.00 Cr"],
            ["14-11-2026", "REFUND PAY-6", "99.00 CR", "", "9,099.00 Cr"],
            ["15-11-2026", "CHARGES", "(17.70)", "", "9,081.30 Cr"],
        ]
    )  # fmt: skip

    lines, bad, _ = _read(statement_columns.read_rows(sheet, "s.xlsx"))
    lines2, bad2, _ = _read(statement_columns.read_rows(marker, "s.xlsx"))

    assert bad == [] and bad2 == []
    assert [(ln.paid_on, ln.direction, ln.amount) for ln in lines] == [
        (date(2026, 11, 13), "debit", D("1180")),
        (date(2026, 11, 14), "credit", D("250")),
    ]  # the transaction date, not the value date
    assert [(ln.direction, ln.amount) for ln in lines2] == [
        ("debit", D("1180.00")),
        ("credit", D("99.00")),
        ("debit", D("17.70")),
    ]


def test_a_row_with_a_date_nobody_can_read_goes_to_a_person_and_a_row_with_no_date_at_all_is_left_out() -> None:
    rows = [
        ["Date", "Narration", "Debit", "Credit"],
        ["sometime", "NEFT PAY-7", "100.00", ""],
        ["", "A REMARK ONLY", "", ""],
        ["", "PAY-8 NO DATE", "55.00", ""],
    ]

    lines, bad, skipped = _read(rows)

    assert [b["why"] for b in bad] == ["the date 'sometime' cannot be read", "the date '' cannot be read"]
    assert len(lines) == 2 and lines[1].paid_on is None  # the dateless payment is not dropped: a person reads it
    assert [s["why"] for s in skipped] == ["no date and no amount"]


def test_our_own_template_needs_no_confirmation_and_a_file_with_no_known_columns_is_refused() -> None:
    tidy = [["date", "utr", "narration", "debit", "credit"], ["2026-11-13", "U1", "PAY-1", "10.00", ""]]
    assert BankLayout.propose(tidy).exact is True
    assert BankLayout.propose([["Txn. Date", "Narration", "Withdrawal Amt."]] + tidy[1:]).exact is False
    assert BankLayout.propose([["when", "what"], ["1", "2"]]).problems


# ---- a bank's file for a bank account: confirmed once, then automatic -------------------------------------------


def test_given_an_hdfc_like_excel_when_posted_then_the_columns_are_proposed_and_after_one_confirmation_it_loads(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given a filed run, when the bank's own Excel export is posted, then it is not loaded but its columns are proposed
    run_no, _, pay_no, finance, _ = _run(ledger, outbox)
    slug = ledger.info["slug"]
    h = _headers(slug, finance, "Finance")
    book = _xlsx(hdfc_like(pay_no))
    upload = {"file": ("statement.xlsx", book, "application/octet-stream")}

    first = client.post("/api/payment-runs/statement", files=upload, headers=h)

    assert first.status_code == 409, first.text
    proposal = first.json()["detail"]["proposal"]
    assert first.json()["detail"]["needs_mapping"] is True and proposal["header_row"] == 5
    found = {c["field"]: c["header"] for c in proposal["columns"] if c["header"]}
    assert found["date"] == "Date" and found["utr"] == "Chq./Ref.No." and found["value_date"] == "Value Dt"
    assert (found["debit"], found["credit"]) == ("Withdrawal Amt.", "Deposit Amt.")
    assert ledger.execute(text("select count(*) from bank_statement_line")).scalar_one() == 0

    # when the person confirms the columns, then the same file loads and settles the payment
    saved = client.put(
        "/api/reconciliation/bank-statement/columns",
        files=upload,
        data={"columns": json.dumps(found | {"balance": "Closing Balance"}), "reason": "checked with the bank"},
        headers=h,
    )
    assert saved.status_code == 200 and saved.json()["version"] == 1, saved.text
    done = client.post("/api/payment-runs/statement", files=upload, headers=h)

    assert done.status_code == 200, done.text
    body = done.json()
    assert [s["payment"] for s in body["settled"]] == [pay_no] and body["lines"] == 2
    assert {s["why"] for s in body["skipped_rows"]} == {
        "account information above the column headings",
        "after the end of the statement",
    }  # the blank line is dropped by the Excel reader
    assert ledger.execute(text("select status from payment_run where no = :r"), {"r": run_no}).scalar_one() == "paid"
    (mapping,) = ledger.execute(text("select after from audit_event where action = 'statement.mapping'")).scalars()
    assert mapping["debit"] == "Withdrawal Amt."

    # and the next file of that bank account loads at once, with no new question
    later = _xlsx(hdfc_like("PAY-NOT-OURS", "77.00"))
    again = client.post("/api/payment-runs/statement", files={"file": ("later.xlsx", later, "x/y")}, headers=h)
    assert again.status_code == 200 and again.json()["for_a_person"]


def test_a_mapping_with_a_heading_that_is_not_in_the_file_or_no_amount_is_refused(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    run_no, _, pay_no, finance, _ = _run(ledger, outbox)
    h = _headers(ledger.info["slug"], finance, "Finance")
    ap = users.create_user(ledger.info["slug"], f"ap2{ledger.info['sfx']}@x.example", PASSWORD, "Another AP", "AP")
    upload = {"file": ("s.xlsx", _xlsx(hdfc_like(pay_no)), "x/y")}
    base = {"date": "Date", "narration": "Narration", "debit": "Withdrawal Amt.", "credit": "Deposit Amt."}

    wrong_heading = client.put(
        "/api/reconciliation/bank-statement/columns",
        files=upload,
        data={"columns": json.dumps(base | {"utr": "Nope"})},
        headers=h,
    )
    no_amount = client.put(
        "/api/reconciliation/bank-statement/columns",
        files=upload,
        data={"columns": json.dumps({"date": "Date", "narration": "Narration"})},
        headers=h,
    )
    ap = client.put(
        "/api/reconciliation/bank-statement/columns",
        files=upload,
        data={"columns": json.dumps(base)},
        headers=_headers(ledger.info["slug"], ap, "AP"),
    )

    assert wrong_heading.status_code == 422 and no_amount.status_code == 422 and ap.status_code == 403
    assert (
        ledger.execute(text("select count(*) from erp_column_map where kind like 'bank_statement:%'")).scalar_one() == 0
    )
    assert run_no


def test_the_tidy_csv_of_our_template_loads_with_no_confirmation_over_the_api(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    run_no, _, pay_no, finance, _ = _run(ledger, outbox)
    h = _headers(ledger.info["slug"], finance, "Finance")
    csv_text = f"date,utr,narration,debit,credit\n2026-11-13,UTRTIDY01,{pay_no},1180.00,0.00\n"

    got = client.post("/api/payment-runs/statement", json={"csv": csv_text}, headers=h)

    assert got.status_code == 200 and [s["payment"] for s in got.json()["settled"]] == [pay_no]
    assert run_no


# ---- a supplier's own ledger ---------------------------------------------------------------------------------


def tally_like(invoice_no: str) -> list[list[str]]:
    day = f"{TODAY:%d-%b-%Y}"
    return [
        ["Alpha Traders", "", "", "", "", "", ""],
        ["Ledger Account", "", "", "", "", "", ""],
        ["CBC Private Limited", "", "", "", "", "", ""],
        ["1-Nov-2026 to 30-Nov-2026", "", "", "", "", "", ""],
        ["Date", "Particulars", "Vch Type", "Vch No.", "Debit", "Credit", "Balance"],
        [f"{TODAY.replace(day=1):%d-%b-%Y}", "Opening Balance", "", "", "500.00", "", "500.00 Dr"],
        [day, "CBC Private Limited", "Sales", invoice_no, "1,180.00", "", "1,680.00 Dr"],
        [day, "ICICI Bank", "Receipt", "NEFT-OTHER", "", "999.00", "681.00 Dr"],
        [day, "Adjustment", "Journal", "JV-1", "10.00", "", "691.00 Dr"],
        ["", "Closing Balance", "", "", "", "", "691.00 Dr"],
        ["", "Total", "", "", "1,690.00", "999.00", ""],
    ]  # fmt: skip


def test_a_tally_like_ledger_is_read_by_its_columns_types_and_balances_once_confirmed(ledger: Session) -> None:  # noqa: F811
    # given a supplier with an invoice on our books, when its own ledger comes, then the columns are proposed first
    _, _, ap_user = _people(ledger)
    po1, _ = _goods(ledger, qty="10", price="100")
    _invoice(ledger, po1, "10", "100", number="S1-1")
    data = _csv(tally_like("S1-1"))

    with pytest.raises(NeedsMapping) as asked:
        vendor_statement.import_statement(ledger, "S1", data, "ledger.csv", ap_user)

    found = {c["field"]: c["header"] for c in asked.value.proposal["columns"] if c["header"]}
    assert found["doc_no"] == "Vch No." and found["doc_type"] == "Vch Type" and found["description"] == "Particulars"
    assert (found["debit"], found["credit"]) == ("Debit", "Credit")
    assert ledger.execute(text("select count(*) from vendor_statement")).scalar_one() == 0

    # when the AP clerk confirms the columns, then the ledger is compared with our books
    rows = statement_columns.read_rows(data, "ledger.csv")
    VendorLayout.save(ledger, user(ap_user), "S1", rows, {k: v for k, v in found.items() if v}, "confirmed")
    got = vendor_statement.import_statement(ledger, "S1", data, "ledger.csv", ap_user)

    assert [(r["doc_type"], r["doc_no"], r["outcome"]) for r in got["results"]] == [
        ("opening", "OPENING", "balance"), ("invoice", "S1-1", "matched"), ("payment", "NEFT-OTHER", "only_theirs"),
    ]  # fmt: skip
    assert [b["why"] for b in got["unreadable"]] == [
        "the type 'Journal' is not invoice, credit note, debit note, payment, opening or closing"
    ]
    assert {s["why"] for s in got["skipped"]} >= {
        "account information above the column headings", "a total, summary or balance line without a date",
    }  # fmt: skip


def test_with_no_type_column_a_debit_is_their_invoice_and_a_credit_their_receipt_unless_turned_round() -> None:
    rows = [
        ["Date", "Particulars", "Vch No.", "Debit", "Credit"],
        ["01-Nov-2026", "Sales", "A-1", "100.00", ""],
        ["02-Nov-2026", "Bank receipt", "R-1", "", "60.00"],
        ["03-Nov-2026", "Credit note for return", "C-1", "", "10.00"],
    ]
    proposal = VendorLayout.propose(rows)
    cols = VendorLayout.columns_of(rows, 0, proposal.mapping)

    lines, bad, _ = vendor_statement.read_theirs(rows, 0, cols, {})
    turned, _, _ = vendor_statement.read_theirs(rows, 0, cols, {"_debit_is": "payment"})

    assert bad == [] and [(t.doc_type, t.amount) for t in lines] == [
        ("invoice", D("100.00")), ("payment", D("60.00")), ("credit_note", D("10.00")),
    ]  # fmt: skip
    assert [t.doc_type for t in turned] == ["payment", "invoice", "invoice"]


def test_our_vendor_template_still_loads_and_other_layouts_say_template_in_the_refusal() -> None:
    mine = b"date,type,document_no,amount,reference\n2026-11-02,Invoice,S1-1,1180.00,\n"

    lines, bad, _ = vendor_statement.parse_with_skipped(mine, "s.csv")

    assert bad == [] and [(t.doc_type, t.doc_no) for t in lines] == [("invoice", "S1-1")]
    with pytest.raises(InvoiceError, match="template"):
        vendor_statement.parse(b"when,what\n1,2\n", "s.csv")


def test_the_supplier_ledger_columns_are_asked_for_and_saved_over_the_api(ledger: Session) -> None:  # noqa: F811
    _, _, ap_user = _people(ledger)
    po1, _ = _goods(ledger, qty="10", price="100")
    _invoice(ledger, po1, "10", "100", number="S1-1")
    h = _headers(ledger.info["slug"], ap_user, "AP")
    upload = {"file": ("ledger.csv", _csv(tally_like("S1-1")), "text/csv")}

    first = client.post("/api/reconciliation/vendor-statements?supplier=S1", files=upload, headers=h)
    proposal = client.post("/api/reconciliation/vendor-statements/columns?supplier=S1", files=upload, headers=h)

    assert first.status_code == 409 and first.json()["detail"]["needs_mapping"] is True
    assert proposal.status_code == 200 and proposal.json()["saved"] == {}
    found = {c["field"]: c["header"] for c in proposal.json()["columns"] if c["header"]}
    saved = client.put(
        "/api/reconciliation/vendor-statements/columns?supplier=S1",
        files=upload,
        data={"columns": json.dumps(found | {"_debit_is": "invoice"})},
        headers=h,
    )
    done = client.post("/api/reconciliation/vendor-statements?supplier=S1", files=upload, headers=h)

    assert saved.status_code == 200 and done.status_code == 200, (saved.text, done.text)
    assert {r["doc_no"]: r["outcome"] for r in done.json()["results"]}["S1-1"] == "matched"
