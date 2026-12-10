"""Payment and statement summaries used on the Finance canvas screens."""

from datetime import date
from decimal import Decimal

from sqlalchemy import text
from test_invoices import _headers
from test_invoices import ledger as ledger
from test_orders import shop as shop
from test_payments import _due_on, _file, _people, _propose, _two_suppliers, client
from test_receiving import store as store
from test_sourcing import db as db
from test_sourcing import outbox as outbox

from p2p.platform import payment_api, reconciliation_api


def test_run_details_show_real_amounts_and_mask_the_generated_bank_file(ledger, outbox):
    # Given a filed run with an invoice and a beneficiary account.
    finance, approver, _ = _people(ledger)  # the logins are made once, before the goods are sent
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))  # due inside the run's window
    run = _propose(ledger, finance)
    file = _file(ledger, outbox, run, finance, approver)
    headers = _headers(ledger.info["slug"], finance, "Finance")

    # When Finance reads the list and the run.
    detail = client.get(f"/api/payment-runs/{run}", headers=headers)
    listed = client.get("/api/payment-runs", headers=headers)

    # Then the figures follow the filed run and the preview masks the full account.
    assert detail.status_code == listed.status_code == 200
    data = detail.json()
    account = file.splitlines()[1].split(",")[2]
    # the mask never shows a whole number: a short test account shows its last three characters, a long one four
    shown = account[-4:] if len(account) > 5 else account[-3:]
    assert account not in data["bank_preview"] and "****" + shown in data["bank_preview"]
    assert data["created_at"] and data["approved_at"]
    assert Decimal(data["totals"]["invoice_total"]) == Decimal("1180.00")
    assert data["payments"][0]["due_date"] and data["payments"][0]["account_mask"] == "****" + shown
    row = next(row for row in listed.json() if row["id"] == run)
    assert row["approved_at"] and row["bank_matched"] == 0


def test_challan_data_contains_only_confirmed_tax_for_the_last_business_month(ledger, monkeypatch):
    # Given confirmed and proposed deductions across two months.
    finance, _, _ = _people(ledger)
    monkeypatch.setattr(payment_api, "business_today", lambda: date(2026, 12, 2))
    ledger.execute(
        text("""
        insert into tds_entry (section, section_code, base, rate, amount, booked_on, quarter, status)
        values ('Goods', '194Q', 10000, 0.1, 10, '2026-11-02', 'Q3', 'confirmed'),
               ('Goods', '194Q', 20000, 0.1, 20, '2026-11-02', 'Q3', 'proposed'),
               ('Goods', '194Q', 30000, 0.1, 30, '2026-12-02', 'Q3', 'confirmed')
    """)
    )
    ledger.commit()
    headers = _headers(ledger.info["slug"], finance, "Finance")

    # When Finance reads and downloads the challan data.
    summary = client.get("/api/tds/monthly", headers=headers)
    csv = client.get("/api/tds/monthly?download=true", headers=headers)

    # Then only the previous business month's confirmed amount is included.
    assert summary.status_code == csv.status_code == 200
    assert summary.json()["month"] == "2026-11"
    assert Decimal(summary.json()["total"]) == Decimal("10.00")
    assert "2026-11,194Q,0.100,10.00" in csv.text
    assert "2026-12,194Q" not in csv.text


def test_statement_comparison_subtracts_payments_and_excludes_uncompared_balances():
    # Given a statement with an opening balance, one matched payment and an unmatched invoice.
    rows = [
        {
            "doc_type": "opening",
            "their_amount": Decimal("98.72"),
            "our_amount": None,
            "row_no": 1,
            "outcome": "balance",
        },
        {
            "doc_type": "payment",
            "their_amount": Decimal("20.00"),
            "our_amount": Decimal("20.00"),
            "row_no": 2,
            "outcome": "matched",
        },
        {
            "doc_type": "invoice",
            "their_amount": Decimal("80.01"),
            "our_amount": None,
            "row_no": 3,
            "outcome": "only_theirs",
        },
    ]

    # When its comparison is summarised.
    result = reconciliation_api._statement_comparison(rows)

    # Then the balance is excluded and only the signed movement is compared.
    assert result == {
        "theirs": Decimal("60.01"),
        "ours": Decimal("-20.00"),
        "difference": Decimal("80.01"),
        "matched": 1,
        "imported": 2,
    }


def test_reconciliation_tab_counts_use_the_live_work_queues(ledger):
    # Given Finance can read the reconciliation queues.
    finance, _, _ = _people(ledger)
    headers = _headers(ledger.info["slug"], finance, "Finance")

    # When Finance asks for the tabs' counts.
    result = client.get("/api/reconciliation/counts", headers=headers)

    # Then the API reports these queues and unauthenticated requests are refused.
    assert result.status_code == 200, result.text
    assert result.json() == {"grni": 0, "statements": 0, "bank": 0, "msme": 0}
    assert client.get("/api/reconciliation/counts").status_code == 401


def test_supplier_statement_detail_returns_the_same_comparison_as_import(ledger):
    # Given a synthetic supplier statement with an unmatched invoice.
    finance, _, ap = _people(ledger)
    slug = ledger.info["slug"]
    uploaded = client.post(
        "/api/reconciliation/vendor-statements?supplier=S1",
        files={
            "file": ("synthetic.csv", "date,type,document_no,amount,reference\n2026-11-02,invoice,BOOKS-1,180.11,\n")
        },
        headers=_headers(slug, ap, "AP"),
    )
    assert uploaded.status_code == 200, uploaded.text

    # When Finance opens the stored statement.
    viewed = client.get(
        f"/api/reconciliation/vendor-statements/{uploaded.json()['id']}", headers=_headers(slug, finance, "Finance")
    )

    # Then both entry points display the same exact comparison.
    assert viewed.status_code == 200, viewed.text
    comparison = viewed.json()["comparison"]
    assert comparison == uploaded.json()["comparison"]
    assert Decimal(comparison["difference"]) == Decimal("180.11")
    assert comparison["matched"] == 0 and comparison["imported"] == 1
