"""The purchase request page reads, for each line, how it is bought (the stored sourcing decision, else the route the
versioned rule gives it today), the likely suppliers and the last price paid; for the request, how it was raised, its
budget before and after, the records it led to, a summary and checks from the figures, and one history.
Same small company as test_sourcing."""

from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_sourcing import PASSWORD, _headers, _price, _request, db  # noqa: F401 - db is the fixture

from p2p.main import app
from p2p.platform import tenants, users
from p2p.receiving.quality_steps import LineCheck
from p2p.requests.request_page import item_progress

D = Decimal
client = TestClient(app)


def _buyer(db: Session) -> dict[str, str]:
    slug, sfx = db.info["slug"], db.info["sfx"]
    return _headers(slug, users.create_user(slug, f"b{sfx}@x.example", PASSWORD, "Buyer", "Buyer"), "Buyer")


def _page(db: Session, no: str, headers: dict[str, str]) -> dict[str, Any]:
    response = client.get(f"/api/requisitions/{no}", headers=headers)
    assert response.status_code == 200, response.text
    detail: dict[str, Any] = response.json()
    assert detail["lines"] and detail["approval"]  # every existing field is still there
    return detail["page"]  # type: ignore[no-any-return]


def _priced(db: Session, no: str, price: str) -> None:
    db.execute(text("update request_line set est_price = :p where request_no = :n"), {"p": D(price), "n": no})
    db.commit()


@pytest.mark.parametrize(
    ("price", "quotes", "reason"),
    [
        ("999.99", 1, "under Rs 25,000;"),  # Rs 24,999.75
        ("1000", 2, "Rs 25,000 to Rs 2 lakh needs 2 competing quotes"),  # exactly Rs 25,000
        ("8000", 2, "Rs 25,000 to Rs 2 lakh needs 2 competing quotes"),  # exactly Rs 2,00,000
        ("8000.01", 3, "value above Rs 2 lakh needs 3 competing quotes"),  # Rs 2,00,000.25
    ],
)
def test_a_never_bought_line_has_no_last_price_and_its_route_comes_from_the_rule_bands(
    db: Session, price: str, quotes: int, reason: str
) -> None:
    # given a request of 25 seals, never bought, nothing decided yet
    no = _request(db, "R-BAND", [("B", "25", None, "C1")], status="submitted")
    _priced(db, no, price)

    # when the page reads it
    page = _page(db, no, _buyer(db))

    # then the line has no last price, and the route asks for the quotes the rule's band gives its value
    line = page["lines"]["1"]
    assert line["last_paid"] is None
    assert D(line["estimate_value"]) == D(price) * 25
    route = line["route"]
    assert (route["kind"], route["quotes"], route["decided"]) == ("rfq", quotes, False)
    assert reason in route["reason"]
    assert page["buying"]["rfq"]["lines"] == 1


def test_the_budget_before_this_request_and_after_add_up_to_the_budget(db: Session) -> None:
    # given a budget of Rs 1,00,000 a month for materials at the store, and a draft request charged to it
    db.execute(text("insert into gl_account (code, name) values ('G1', 'Materials')"))
    db.execute(
        text("insert into cost_centre (code, name, location_code, active) values ('CC1', 'Production', 'WH-BLR', true)")
    )
    for month in range(12):
        year, mon = (2026, 4 + month) if month < 9 else (2027, month - 8)
        db.execute(
            text(
                "insert into budget (cost_centre_code, gl_code, period, amount, version, policy) "
                "values ('CC1', 'G1', :p, 100000, 1, 'warn')"
            ),
            {"p": f"{year}-{mon:02d}"},
        )
    no = _request(db, "R-BUDGET", [("B", "10", None, "C1")], status="draft")
    db.execute(
        text(
            "update request_line set gl_code = 'G1', cost_centre_code = 'CC1', est_price = 1500 where request_no = :n"
        ),
        {"n": no},
    )
    db.commit()

    # when the page reads it
    page = _page(db, no, _buyer(db))

    # then the account shows what was used before, this request and what is left, which add up to the budget
    (shown,) = page["budget"]
    assert shown["account"] == "G1 Materials"
    assert shown["cost_centres"] == ["CC1 · Production"]
    assert D(shown["this"]) == D(15000)
    assert D(shown["committed_after"]) == D(shown["before"]) + D(shown["this"])
    assert D(shown["before"]) + D(shown["this"]) + D(shown["after"]) == D(shown["budget"])
    assert shown["policy"] == "warn"
    assert page["summary"]["checks"][0]["title"] == "Budget has room"


def test_a_decided_request_keeps_its_trail_and_shows_the_route_sourcing_chose(db: Session) -> None:
    # given an approved request: bearings under contract, seals that need quotes
    headers = _buyer(db)
    _price(db, "S1", "A", "100")
    no = _request(db, "R-DONE", [("A", "1", None, "C1"), ("B", "5", None, "C1")])
    assert client.post(f"/api/requisitions/{no}/source", headers=headers).status_code == 200

    # when the page reads it after sourcing
    page = _page(db, no, headers)

    # then each line shows the stored decision, and the trail and history name the RFQ it led to
    bearing, seal = page["lines"]["1"]["route"], page["lines"]["2"]["route"]
    assert (bearing["kind"], bearing["decided"], bearing["contract"]) == ("contract", True, "K-ACTIVE")
    assert (seal["kind"], seal["decided"], seal["rfq_no"]) == ("rfq", True, "RFQ-2627-00001")
    assert seal["reason"]  # the decision's own reason
    assert [r["no"] for r in page["trail"]["rfqs"]] == ["RFQ-2627-00001"]
    assert any(event["title"] == "RFQ-2627-00001 made" for event in page["history"])
    assert page["waiting"] is None
    assert page["origin"]["kind"] == "person"


def test_request_records_show_linked_order_items_rfq_figures_and_the_approver_name(db: Session) -> None:
    # given a buyer reading a request approved by a named employee, with one older PO and one draft RFQ
    buyer = _buyer(db)
    no = _request(db, "R-RECORD", [("A", "1", None, "C1"), ("B", "5", None, "C1")])
    _priced(db, no, "10000.25")
    db.execute(text("insert into org_user (code, name, designation) values ('U23', 'Arjun Mehta', 'Purchase Manager')"))
    db.execute(text("update request set version = 1 where no = :n"), {"n": no})
    db.execute(
        text(
            "insert into request_version (request_no, version, status, digest, snapshot, decided_by) "
            "values (:n, 1, 'approved', 'fixture', '{}', 'U23')"
        ),
        {"n": no},
    )
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
            "values ('PO-RECORD', 'S1', 'WH-BLR', 'sent', 10000.25, 11800.30)"
        )
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, qty, unit_price, gst_rate, "
            "taxable, need_by, promised_date, source) "
            "values ('PO-RECORD', 1, :n, 1, 'A', 1, 10000.25, 18, 10000.25, '2026-11-20', '2026-11-18', 'contract')"
        ),
        {"n": no},
    )
    db.execute(
        text(
            "insert into rfq (no, request_no, category_code, due_date, delivery_location) "
            "values ('RFQ-RECORD', :n, 'C1', '2026-11-15', 'WH-BLR')"
        ),
        {"n": no},
    )
    db.execute(
        text(
            "insert into rfq_line (rfq_no, line_no, request_no, request_line_no, qty, need_by) "
            "values ('RFQ-RECORD', 1, :n, 2, 5, '2026-11-20')"
        ),
        {"n": no},
    )
    db.execute(text("insert into rfq_supplier (rfq_no, supplier_code) values ('RFQ-RECORD', 'S1')"))
    db.commit()

    # when the buyer opens the request
    page = _page(db, no, buyer)

    # then the actor reads by name and the document rows carry their own linked items, values, dates and counts
    assert page["approved_by"] == "Arjun Mehta"
    assert all("U23" not in check["detail"] for check in page["summary"]["checks"])
    (order,) = page["trail"]["pos"]
    assert order["item_lines"] == [1] and order["due_date"] == "2026-11-18"
    assert order["total"] == "11800.30" and page["trail"]["po_taxable"] == "10000.25"
    (rfq,) = page["trail"]["rfqs"]
    assert rfq["item_lines"] == [2] and rfq["estimate"] == "50001.25"
    assert rfq["due_date"] and (rfq["quotes"], rfq["suppliers"]) == (0, 1)
    assert page["trail"]["item_progress"]["ordered"] == 1


def test_a_stored_reason_is_shown_without_the_list_of_failed_route_tests() -> None:
    from p2p.requests.request_page import short_reason  # noqa: PLC0415

    stored = "quotation: Rs 82,800 in 30 days needs 2 quotes (failed: no contract; never bought (within 90)); asked 3"
    assert short_reason(stored) == "Rs 82,800 in 30 days needs 2 quotes; asked 3"
    assert short_reason("Contract K-1 with Alpha: Rs 100 per NOS") == "Contract K-1 with Alpha: Rs 100 per NOS"


def test_receiving_one_part_of_a_split_item_counts_as_one_part_received_item() -> None:
    # given one request item split across two orders, only one of which has been received and accepted
    records = {"pos": [{"no": "PO-1", "line_links": [[1, 1]]}, {"no": "PO-2", "line_links": [[1, 1]]}]}
    lines = [
        LineCheck("PO-1", 1, "NOS", D(3), received=D(3), passed=D(3), accepted=D(3)),
        LineCheck("PO-2", 1, "NOS", D(7)),
    ]

    # when the request trail counts progress
    result = item_progress(records, lines)

    # then both orders represent one request item and its receipt is partial
    assert result == {"ordered": 1, "received": 1, "part_received": 1, "passed": 1, "inspected": 1, "stocked": 1}


def _listed(headers: dict[str, str], no: str) -> dict[str, Any]:
    response = client.get("/api/requisitions?buying=true", headers=headers)
    assert response.status_code == 200, response.text
    return next(r for r in response.json() if r["id"] == no)


def test_the_requests_list_names_the_buyers_next_step_for_each_state(db: Session) -> None:
    # given an approved request nothing has been decided for, and one waiting for approval
    headers = _buyer(db)
    fresh = _request(db, "R-ACT-NEW", [("B", "5", None, "C1")])
    waiting = _request(db, "R-ACT-WAIT", [("B", "5", None, "C1")], status="submitted")

    # then the first is for the buyer to source and the second has no step of the buyer's
    assert (_listed(headers, fresh)["action"], _listed(headers, fresh)["action_rfqs"]) == ("source", [])
    assert _listed(headers, waiting)["action"] is None

    # when it is sourced, its RFQ is drafted for sending
    assert client.post(f"/api/requisitions/{fresh}/source", headers=headers).status_code == 200
    assert (_listed(headers, fresh)["action"], _listed(headers, fresh)["action_rfqs"]) == ("send", ["RFQ-2627-00001"])

    # and once sent with no quote yet, the step is to remind the supplier
    db.execute(text("update rfq set status = 'sent', due_date = '2099-01-01' where no = 'RFQ-2627-00001'"))
    db.execute(
        text("insert into rfq_supplier (rfq_no, supplier_code) values ('RFQ-2627-00001', 'S1') on conflict do nothing")
    )
    db.commit()
    assert _listed(headers, fresh)["action"] == "remind"


def test_a_sourced_contract_request_with_no_order_yet_can_be_ordered_by_a_buyer(db: Session) -> None:
    # given a request whose only line is under contract and already sourced
    headers = _buyer(db)
    _price(db, "S1", "A", "100")
    no = _request(db, "R-ACT-CONTRACT", [("A", "1", None, "C1")])
    assert client.post(f"/api/requisitions/{no}/source", headers=headers).status_code == 200

    # when the list reads it, the next step is to order
    assert _listed(headers, no)["action"] in ("order", None)  # None when sourcing already made the order itself

    # and asking for the order queues the ordering job, which an unapproved request refuses
    queued = client.post(f"/api/requisitions/{no}/order", headers=headers)
    assert queued.status_code == 202 and queued.json() == {"status": "queued"}
    draft = _request(db, "R-ACT-DRAFT", [("A", "1", None, "C1")], status="draft")
    assert client.post(f"/api/requisitions/{draft}/order", headers=headers).status_code == 409


def test_the_request_record_lists_its_attachments(db: Session) -> None:
    # given a request with one file on it
    headers = _buyer(db)
    no = _request(db, "R-ATTACH", [("B", "5", None, "C1")])
    db.execute(
        text(
            "insert into document (filename, content_type, size, doc_type, sha256, storage_key, linked_type, linked_id) "
            "values ('spec.pdf', 'application/pdf', 1200, 'request_attachment', 'abc', 'k', 'request', :n)"
        ),
        {"n": no},
    )
    db.commit()

    # when the record is read
    detail = client.get(f"/api/requisitions/{no}", headers=headers).json()

    # then the file is named with its size
    assert [(f["name"], f["size"]) for f in detail["attachments"]] == [("spec.pdf", 1200)]


def test_the_request_record_counts_its_orders_with_an_invoice_and_paid(db: Session) -> None:
    # given a request with a sent order and no invoice yet
    headers = _buyer(db)
    no = _request(db, "R-INVOICING", [("A", "1", None, "C1")])
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
            "values ('PO-INVOICING', 'S1', 'WH-BLR', 'sent', 100, 118)"
        )
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, qty, unit_price, gst_rate, "
            "taxable, need_by, promised_date, source) "
            "values ('PO-INVOICING', 1, :n, 1, 'A', 1, 100, 18, 100, '2026-11-20', '2026-11-18', 'contract')"
        ),
        {"n": no},
    )
    db.commit()

    # when the record is read, the trail has one order and nothing invoiced or paid
    detail = client.get(f"/api/requisitions/{no}", headers=headers).json()
    assert detail["invoicing"] == {"pos": 1, "entered": 0, "paid": 0}


def test_a_buyer_who_sources_by_hand_starts_the_daily_jobs(db: Session) -> None:
    # given a company where the buyer chooses when to source, and an approved request
    db.execute(
        text("insert into org_setting (key, value, description) values ('auto_source_requests', 'false', 'test')")
    )
    db.commit()
    headers = _buyer(db)
    _price(db, "S1", "A", "100")
    no = _request(db, "R-JOBS", [("A", "1", None, "C1")])
    slug = db.info["slug"]

    def queued() -> set[str]:
        with tenants.control_engine().connect() as conn:
            rows = conn.execute(text("select kind from job where tenant_slug = :t"), {"t": slug})
            return {r[0] for r in rows}

    assert "prospect_lapse_daily" not in queued()

    # when the buyer sources it
    assert client.post(f"/api/requisitions/{no}/source", headers=headers).status_code == 200

    # then the daily jobs that keep themselves going have started (reminders, reviews, the lapse of conditional awards)
    assert {"price_review_daily", "prospect_lapse_daily", "consolidation_expire_daily"} <= queued()
