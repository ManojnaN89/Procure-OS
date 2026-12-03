"""The Narmada demo's amendment, supplier change, and stock count limits."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from supplier_answer_support import answer
from test_invoices import (
    _invoice,
    ledger,  # noqa: F401 - fixture
)
from test_orders import PASSWORD, _headers, _logins, shop  # noqa: F401 - fixture
from test_price_variance_bands import _bands, _order
from test_receiving import store  # noqa: F401 - fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_supplier_confirmation import _sent, client

from p2p.approvals import rules
from p2p.formulas.calendar import business_today
from p2p.orders import approved_versions, confirmation
from p2p.platform import users
from p2p.receiving import stock
from p2p.requests import stock_check

D = Decimal


def test_setup_publishes_the_stock_limit_supplier_tolerances_and_amendment_cap(shop: Session) -> None:
    slug = shop.info["slug"]
    admin = users.create_user(slug, f"config{shop.info['sfx']}@x.example", PASSWORD, "Config Admin", "Admin")
    headers = _headers(slug, admin, "Admin")
    on = business_today().isoformat()
    why = "Demo stock and order limits"
    _amendment_bands(shop)

    policy = client.put("/api/setup/policies/count_auto_value", headers=headers, json={"value": "4500", "reason": why})
    tolerances = client.put(
        "/api/setup/tolerances", headers=headers,
        json={"reason": why, "effective_from": on, "values": [
            {"key": "supplier_price_pct", "value": "2", "category": "ANY"},
            {"key": "supplier_price_buyer_pct", "value": "5", "category": "ANY"},
            {"key": "supplier_date_days", "value": "3", "category": "ANY"},
        ]},
    )  # fmt: skip
    body = {
        "rule_code": "DEMO-POA-0", "document": "po_amendment", "min_value": "0", "max_value": "10000",
        "approver_chain": "auto", "effective_from": on, "max_pct": "1.75", "reason": why,
    }  # fmt: skip
    invalid = client.post("/api/setup/approval-rules", headers=headers, json={**body, "max_pct": "0.00001"})
    assert invalid.status_code == 422
    rule = client.post("/api/setup/approval-rules", headers=headers, json=body)
    assert all(response.status_code == 200 for response in (policy, tolerances, rule)), [
        response.text for response in (policy, tolerances, rule)
    ]

    config = client.get("/api/setup/policies", headers=headers).json()
    count = next(row for row in config["settings"] if row["key"] == "count_auto_value")
    assert D(count["value"]) == D("4500")
    buyer = next(row for row in config["tolerances"] if row["key"] == "supplier_price_buyer_pct")
    assert D(buyer["values"][0]["value"]) == D("5")
    settings = client.get("/api/settings", headers=headers).json()
    assert (settings["count_auto_value"], settings["supplier_price_buyer_pct"]) == ("4500", "5")
    active = next(
        row for row in client.get("/api/setup/approval-rules", headers=headers).json()["rules"]
        if row["rule_code"] == "DEMO-POA-0" and row["in_force"]
    )  # fmt: skip
    assert active["version"] == 2 and D(active["max_pct"]) == D("1.75")


def _amendment_bands(session: Session) -> None:
    session.execute(text("delete from approval_rule where document = 'po_amendment'"))
    session.execute(
        text("""
        insert into approval_rule
            (rule_code, document, min_value, max_value, approver_chain, version, effective_from, max_pct,
             category_code, department_code, spend_type)
        values
            ('DEMO-POA-0', 'po_amendment', 0, 10000, 'auto', 1, '2024-11-01', 2, 'ANY', 'ANY', 'ANY'),
            ('DEMO-POA-1', 'po_amendment', 10000.01, 999999999, 'procurement_head', 1, '2024-11-01', null,
             'ANY', 'ANY', 'ANY')
    """)
    )
    session.commit()


@pytest.mark.parametrize(
    ("increase", "base", "automatic"),
    [
        ("10000.00", "500000", True),
        ("10000.01", "600000", False),
        ("10000.00", "499999", False),
    ],
)
def test_both_amendment_caps_must_pass_at_the_paisa(
    shop: Session,  # noqa: F811
    increase: str,
    base: str,
    automatic: bool,
) -> None:
    _amendment_bands(shop)

    band = rules.amendment_rule(shop, "po_amendment", D(increase), D(base), business_today())

    assert band.is_automatic is automatic


@pytest.mark.parametrize(("price", "automatic"), [("1020", True), ("1020.01", False)])
def test_amend_po_applies_under_both_caps_and_sends_other_rises_to_the_manager(
    ledger: Session, outbox: Outbox, price: str, automatic: bool,  # noqa: F811
) -> None:  # fmt: skip
    ap = _bands(ledger)
    _amendment_bands(ledger)
    ledger.execute(text("update tolerance set value = '0' where key in ('price_pct', 'price_abs')"))
    po_no, logins = _order(ledger)
    invoice = _invoice(ledger, po_no, "10", price, user=ap)
    assert invoice.status == "blocked"
    original_version = ledger.scalar(text("select version from po where no = :po"), {"po": po_no})

    response = client.post(
        f"/api/invoices/{invoice.no}/amend-po",
        headers=_headers(ledger.info["slug"], logins["buyer"], "Buyer"),
        json={"reason": "Agreed price for the order"},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    ledger.rollback()

    if automatic:
        assert result["status"] == "applied" and result["proposal_id"] is None
        assert result["version"] == original_version + 1
        assert "Approved automatically (rule DEMO-POA-0 v1)" in result["reason"]
        assert ledger.scalar(text("select unit_price from po_line where po_no = :po"), {"po": po_no}) == D(price)
        audit_reason = ledger.execute(text("""
            select reason, rule_version from audit_event
            where entity_id = :invoice and action = 'po.amendment_automatic'
        """), {"invoice": invoice.no}).one()  # fmt: skip
        assert audit_reason == (result["decision"], "DEMO-POA-0 v1")
    else:
        assert result["status"] == "pending" and "Procure Vikram" in result["reason"]
        proposal = ledger.scalar(text("select payload from proposal where id = :id"), {"id": result["proposal_id"]})
        assert (proposal["approver"], proposal["rule"]) == ("U5", "DEMO-POA-1")
        assert ledger.scalar(text("select version from po where no = :po"), {"po": po_no}) == original_version


@pytest.mark.parametrize(("price", "route"), [("102", "automatic"), ("105", "buyer"), ("105.01", "manager")])
def test_supplier_price_rises_use_three_bands(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
    price: str,
    route: str,
) -> None:
    po_no, logins, token = _sent(shop, outbox)
    _amendment_bands(shop)
    shop.execute(text("""
        insert into order_history (po_no, line_no, item_code, location_code, ordered_on, qty, uom, unit_price)
        select 'HIST-DEMO-BAND', 1, l.item_code, p.ship_to_location, '2026-11-01', 10, l.uom, 100
        from po p join po_line l on l.po_no = p.no where p.no = :po
    """), {"po": po_no})  # fmt: skip
    shop.execute(text("update autopilot_policy_version set enabled = true, autopilot_limit = 50000"))
    shop.execute(
        text("insert into tolerance (key, value, category_code) values ('supplier_price_buyer_pct', '5', 'ANY')")
    )
    shop.commit()

    done = answer(client, outbox.sent, token, {"action": "change", "price_1": price})
    assert done.status_code == 200
    shop.rollback()

    if route == "automatic":
        assert shop.scalar(text("select unit_price from po_line where po_no = :po"), {"po": po_no}) == D(price)
        reason = shop.scalar(text("select reason from audit_event where action = 'po.supplier_amendment'"))
        assert "Approved automatically" in reason
        return
    change = shop.execute(text("select id, status, proposal_id from po_change")).one()
    if route == "buyer":
        assert change.status == "proposed" and change.proposal_id is None
        applied = confirmation.decide(shop, shop.info["slug"], change.id, logins["buyer"], accept=True)
        assert applied["status"] == "accepted"
        assert shop.scalar(text("select unit_price from po_line where po_no = :po"), {"po": po_no}) == D(price)
    else:
        assert change.status == "waiting_approval"
        assert (
            shop.scalar(
                text("select payload->>'approver' from proposal where id = :id"),
                {"id": change.proposal_id},
            )
            == "U5"
        )


@pytest.mark.parametrize(("day", "accepted"), [(date(2026, 11, 26), True), (date(2026, 11, 27), False)])
def test_supplier_date_limit_skips_the_delivery_locations_weekend_and_holiday(
    shop: Session, outbox: Outbox, day: date, accepted: bool,  # noqa: F811
) -> None:  # fmt: skip
    po_no, _, _ = _sent(shop, outbox)
    shop.execute(
        text("update po_line set need_by = '2026-11-20' where po_no = :po"),
        {"po": po_no},
    )
    shop.execute(text("update location set working_days = 'Mon-Fri' where code = (select ship_to_location from po where no = :po)"), {"po": po_no})  # fmt: skip
    shop.execute(text("""
        insert into ref_holiday (holiday_date, scope, kind, name)
        select '2026-11-23', state_code, 'closed', 'Test holiday'
        from location where code = (select ship_to_location from po where no = :po)
    """), {"po": po_no})  # fmt: skip
    approved_versions.record(
        shop,
        po_no,
        approved_by="service:test",
        rule_code=None,
        rule_version=None,
        band=None,
    )
    po = dict(shop.execute(text("select * from po where no = :po"), {"po": po_no}).mappings().one())

    pending, reasons, dates, _, _, _ = confirmation._answer_changes(
        shop,
        po,
        {"kind": "change", "promised_dates": [{"line_no": 1, "date": day}]},
        business_today(),
    )

    assert dates == ({1: day} if accepted else {})
    assert bool(pending) is not accepted
    if not accepted:
        assert "3 working days" in reasons[0]


@pytest.mark.parametrize(("counted", "status"), [("50", "posted"), ("50.0001", "pending"), ("0", "unchanged")])
def test_inventory_count_reports_the_outcome_and_reason(
    shop: Session, counted: str, status: str,  # noqa: F811
) -> None:  # fmt: skip
    item, place = shop.execute(text("select i.code, l.code from item i cross join location l order by i.code, l.code limit 1")).one()  # fmt: skip
    shop.execute(text("update item set standard_price = 100 where code = :item"), {"item": item})
    shop.execute(
        text("update location set is_stock_location = true where code = :place"),
        {"place": place},
    )
    slug = shop.info["slug"]
    counter = _logins(shop)["store"]
    other = users.create_user(slug, f"counts{shop.info['sfx']}@x.example", PASSWORD, "Count Reviewer", "Store")
    shop.commit()

    headers = _headers(slug, counter, "Store")
    response = client.post(
        "/api/inventory/count", headers=headers,
        json={"item_code": item, "location": place, "counted_qty": counted, "reason": "Counted the shelf"},
    )  # fmt: skip
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == status
    shop.rollback()

    if status == "posted":
        assert result["movement"] and result["proposal_id"] is None
        assert "within the ₹ 5,000.00 automatic limit" in result["reason"]
        assert stock.on_hand(shop, item, place) == D(counted)
        reason = shop.scalar(text("select reason from audit_event where action = 'stock.adjust'"))
        assert "5,000.00" in reason and "Posted automatically" in reason
        assert not stock_check.count_proposals(shop)
    elif status == "pending":
        assert result["proposal_id"] and result["movement"] is None
        assert "₹ 5,000.01" in result["reason"] and "above" in result["reason"]
        assert stock.on_hand(shop, item, place) == 0
        path = f"/api/inventory/count-proposals/{result['proposal_id']}/decide"
        refused = client.post(path, headers=headers, json={"decision": "approve"})
        assert refused.status_code == 422 and "second person" in refused.json()["detail"]
        decided = client.post(path, headers=_headers(slug, other, "Store"), json={"decision": "approve"})
        assert decided.status_code == 200, decided.text
        shop.rollback()
        assert decided.json()["status"] == "approved" and decided.json()["movement"]
        assert stock.on_hand(shop, item, place) == D(counted)
    else:
        assert result["reason"] == "The books already match the count."
        assert result["movement"] is None and result["proposal_id"] is None
