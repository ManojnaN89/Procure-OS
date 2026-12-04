"""The read-only views preserve document and plant boundaries."""

import uuid
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import _goods, _invoice, ledger  # noqa: F401 - fixture
from test_orders import _headers, shop  # noqa: F401 - fixture
from test_read_permissions import client
from test_receiving import _sent, store  # noqa: F401 - fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.platform import routing, tenants, users

PASSWORD = "observation-test"


def _person(session: Session, code: str, role: str, designation: str, location: str | None = None) -> dict[str, str]:
    slug, suffix = session.info["slug"], session.info["sfx"]
    email = f"{code.lower()}.{suffix}@x.example"
    uid = users.create_user(slug, email, PASSWORD, code, role)
    session.execute(
        text(
            "insert into org_user (code, name, email, designation, location_code, active) "
            "values (:code, :code, :email, :designation, :location, true)"
        ),
        {"code": code, "email": email, "designation": designation, "location": location},
    )
    session.commit()
    return _headers(slug, uid, role)


def test_track_resolves_owned_documents_without_exposing_other_requests_or_tenants(
    ledger: Session,
    outbox: Outbox,  # noqa: F811 - fixtures
) -> None:
    po_no, _ = _sent(ledger)
    own = _person(ledger, "OBS-MINE", "Requester", "Requester")
    other = _person(ledger, "OBS-OTHER", "Requester", "Requester")
    request = ledger.execute(text("select request_no from po_request where po_no = :no"), {"no": po_no}).scalar_one()
    ledger.execute(text("update request set requester = 'OBS-MINE' where no = :no"), {"no": request})
    ledger.execute(
        text("update request_line set est_source = :source where request_no = :no"),
        {"source": f"last price paid on {po_no}", "no": request},
    )
    ledger.execute(
        text(
            "insert into request (no, requester, ship_to_location, type, channel) "
            "values ('REQ/OBS/1', 'OBS-MINE', 'WH-BLR', 'goods', 'form')"
        )
    )
    ledger.commit()

    search = client.get("/api/search", params={"q": request}, headers=own)
    assert search.status_code == 200 and [(row["type"], row["id"]) for row in search.json()] == [("track", request)]
    tracked = client.get(f"/api/track/{request}", headers=own)
    assert tracked.status_code == 200 and tracked.json()["document"] == request
    order = next(stage for stage in tracked.json()["stages"] if stage["stage"] == "po")
    assert order["restricted"]
    assert order["items"] == [] and po_no not in tracked.text
    document = client.get("/api/track", params={"no": request, "document": True}, headers=own)
    assert document.status_code == 200 and document.json()["lines"][0]["price_basis"] == "Last price paid"
    assert po_no not in document.text
    assert client.get("/api/track", params={"no": "REQ/OBS/1", "document": True}, headers=own).status_code == 200
    assert client.get(f"/api/track/{request}", headers=other).status_code == 404
    assert client.get("/api/search", params={"q": request}, headers=other).json() == []
    assert client.get("/api/reports/spend", headers=own).status_code == 403

    outside = "obs" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(outside, load_reference=False).ok
    try:
        uid = users.create_user(outside, f"observer.{outside}@x.example", PASSWORD, "Outside Buyer", "Buyer")
        headers = _headers(outside, uid, "Buyer")
        assert client.get(f"/api/track/{request}", headers=headers).status_code == 404
        assert client.get("/api/search", params={"q": request}, headers=headers).json() == []
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(outside)


def test_po_approver_reads_unassigned_orders_and_the_receipts_and_invoices_behind_their_decision(
    ledger: Session,
    outbox: Outbox,  # noqa: F811 - fixtures
) -> None:
    assigned, logins = _goods(ledger)
    unassigned, _ = _sent(ledger, qty="20", logins=logins)
    invoice = _invoice(ledger, assigned)
    receipt = ledger.execute(text("select no from goods_receipt where po_no = :po"), {"po": assigned}).scalar_one()
    approver = _person(ledger, "OBS-APP", "Approver", "Approver")
    ledger.execute(
        text("""
            insert into po_approval_step (po_no, round, step, role, approver, status)
            select no, approval_round + 1, 1, 'procurement_head', 'OBS-APP', 'approved'
            from po where no = :po
        """),
        {"po": assigned},
    )
    ledger.commit()

    for number in (assigned, receipt, invoice.no):
        response = client.get(f"/api/track/{number}/document", headers=approver)
        assert response.status_code == 200, response.text
        assert response.json()["no"] == number and response.json()["lines"]
    result = client.get("/api/track", params={"no": unassigned, "document": True}, headers=approver)
    assert result.status_code == 200 and result.json()["no"] == unassigned
    response = client.get(f"/api/track/{receipt}/document", headers=approver).json()
    assert response["amount"] is None and response["amount_restricted"]
    assert all("unit_price" not in row and "amount" not in row for row in response["lines"])
    assert client.post(f"/api/track/{receipt}/document", headers=approver).status_code == 405


def test_plant_inbound_and_report_spend_stay_within_own_plant(
    ledger: Session,
    outbox: Outbox,  # noqa: F811 - fixtures
) -> None:
    local, logins = _sent(ledger)
    elsewhere, _ = _sent(ledger, qty="20", logins=logins)
    ledger.execute(
        text("insert into location (code, name, is_stock_location) values ('OBS-OTHER', 'Other Plant', true)")
    )
    ledger.execute(text("update po set ship_to_location = 'OBS-OTHER' where no = :po"), {"po": elsewhere})
    ledger.commit()
    plant = _person(ledger, "OBS-PLANT", "Approver", "Plant Head", "WH-BLR")
    director = _person(ledger, "OBS-DIR", "Approver", "Director")
    purchase_manager = _person(ledger, "OBS-PM", "Approver", "Purchase Manager")
    generic = _person(ledger, "OBS-GENERIC", "Approver", "Supervisor")
    finance = _person(ledger, "OBS-FIN", "Finance", "Finance")

    inbound = client.get("/api/read-only/inbound", headers=plant)
    assert inbound.status_code == 200, inbound.text
    assert {row["no"] for row in inbound.json()} == {local}
    assert all("amount" not in row for row in inbound.json())
    document = client.get(f"/api/track/{local}/document", headers=plant)
    assert document.status_code == 200 and document.json()["amount_restricted"]
    assert client.get(f"/api/track/{elsewhere}/document", headers=plant).status_code == 404
    stock = client.get("/api/read-only/stock", headers=plant)
    assert stock.status_code == 200 and all(row["plant"] != "Other Plant" for row in stock.json())
    assert client.get("/api/read-only/inbound", headers=director).status_code == 403
    assert client.get("/api/read-only/stock", headers=director).status_code == 403
    assert client.get("/api/read-only/commitments", headers=plant).status_code == 403
    commitments = client.get("/api/read-only/commitments", headers=finance)
    assert commitments.status_code == 200
    assert {row["no"]: Decimal(row["amount"]) for row in commitments.json()} == {
        local: Decimal("1000.00"),
        elsewhere: Decimal("2000.00"),
    }

    path = "/api/reports/spend?start=2020-01-01&end=2030-01-01&group=supplier"
    for headers, amount in ((plant, "1000.00"), (director, "3000.00"), (purchase_manager, "3000.00")):
        result = client.get(path, headers=headers)
        assert result.status_code == 200, result.text
        assert sum(Decimal(row["amount"]) for row in result.json()["rows"]) == Decimal(amount)
    export = client.get("/api/export/report-spend?start=2020-01-01&end=2030-01-01&group=supplier", headers=plant)
    assert export.status_code == 200 and "1000.00" in export.text and "3000.00" not in export.text
    assert client.get("/api/export/report-spend", headers=generic).status_code == 403
    for group in ("category", "month"):
        grouped = client.get(
            "/api/reports/spend", params={"start": "2020-01-01", "end": "2030-01-01", "group": group}, headers=plant
        )
        assert grouped.status_code == 200
        assert sum(Decimal(row["amount"]) for row in grouped.json()["rows"]) == Decimal("1000.00")
    empty = client.get("/api/reports/spend?start=2010-01-01&end=2010-12-31", headers=plant)
    assert empty.status_code == 200 and empty.json()["rows"] == []
    assert client.get("/api/reports/spend?start=2030-01-01&end=2020-01-01", headers=plant).status_code == 422
    for report in ("savings", "supplier-performance", "cycle-times"):
        assert client.get(f"/api/reports/{report}", headers=generic).status_code == 403
        response = client.get(f"/api/reports/{report}?start=2020-01-01&end=2030-01-01", headers=plant)
        assert response.status_code == 200, response.text
        assert isinstance(response.json()["rows"], list)


def test_savings_compare_only_prior_price_and_verified_market_evidence(
    ledger: Session,
    outbox: Outbox,  # noqa: F811 - fixture
) -> None:
    po, _ = _sent(ledger, qty="10", price="100")
    manager = _person(ledger, "OBS-SAVINGS", "Approver", "Purchase Manager")
    ledger.execute(
        text("""
        insert into order_history (po_no, line_no, item_code, location_code, ordered_on, qty, uom, unit_price)
        select 'OBS-HISTORY', l.line_no, l.item_code, p.ship_to_location,
               (p.created_at at time zone 'Asia/Kolkata')::date - 1, 10, l.uom, 120
        from po p join po_line l on l.po_no = p.no where p.no = :po
    """),
        {"po": po},
    )
    ledger.execute(
        text("""
        insert into market_benchmark (item_code, price, uom, effective_date, source_kind, source_name, status)
        select l.item_code, evidence.price, l.uom, (p.created_at at time zone 'Asia/Kolkata')::date - 1,
               'index', evidence.name, evidence.status
        from po p join po_line l on l.po_no = p.no
        cross join (values (110, 'Test market index', 'verified'),
                           (70, 'Quote without evidence', 'unverified')) evidence(price, name, status)
        where p.no = :po
    """),
        {"po": po},
    )
    ledger.commit()
    response = client.get("/api/reports/savings?start=2020-01-01&end=2030-01-01", headers=manager)
    assert response.status_code == 200, response.text
    assert {row["basis"]: Decimal(row["amount"]) for row in response.json()["rows"]} == {
        "Last Price Paid": Decimal("200.00"),
        "Market Price": Decimal("100.00"),
    }
