"""Round 2 integration: the tax at source rows carry the nature of payment and where the section came from."""

from sqlalchemy import text
from test_invoices import _headers
from test_invoices import ledger as ledger
from test_orders import shop as shop
from test_payments import _people, _two_suppliers, client
from test_receiving import store as store
from test_sourcing import db as db
from test_sourcing import outbox as outbox


def test_a_tax_row_to_confirm_names_its_nature_of_payment_and_where_the_section_came_from(ledger):
    # Given two proposed rows on an invoice: one the item category named, one from the supplier's default.
    finance, _, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    ref = ledger.execute(
        text("select id, nature from ref_tds_section where section = '194Q' and nature is not null order by id limit 1")
    ).first()
    assert ref is not None
    ledger.execute(text("update tds_entry set status = 'cancelled' where invoice_no = :n"), {"n": inv_no})
    ledger.execute(
        text(
            "insert into tds_entry (invoice_no, section, section_code, ref_tds_section_id, base, rate, amount, "
            "booked_on, quarter, status, proposed) values "
            "(:n, 'Goods', '194Q', :r, 1000, 0.1, 1, '2026-11-02', 'Q3', 'proposed', '{\"from_category\": true}'), "
            "(:n, 'Contract', '194C', null, 500, 1, 5, '2026-11-02', 'Q3', 'proposed', '{\"from_category\": false}')"
        ),
        {"n": inv_no, "r": ref.id},
    )
    ledger.commit()

    # When Finance reads the rows waiting for confirmation.
    got = client.get("/api/tds?status=proposed", headers=_headers(ledger.info["slug"], finance, "Finance"))

    # Then each row says its nature (from the section table row it used) and where its section came from; no rate moved.
    assert got.status_code == 200
    rows = {row["section_code"]: row for row in got.json() if row["invoice"] == inv_no}
    assert rows["194Q"]["nature"] == ref.nature and rows["194Q"]["from_category"] is True
    assert rows["194Q"]["rate"] == "0.100" and rows["194Q"]["amount"] == "1.00"
    assert rows["194C"]["nature"] is None and rows["194C"]["from_category"] is False
