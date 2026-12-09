"""The Buyer's screens tell one story on the populated review company (Apex).

Given, when and then in each test. The contradictions were found on the review site: a request's History and its
order's History said different things about who made the order and when; an order was one status in the list and
another in its header; a request had three requesters and its approval read differently on each screen.
"""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_demo_populate import REVIEW_DAY, Review, review  # noqa: F401 - fixture

from p2p.formulas.calendar import business_today, pin_today, today_is_pinned
from p2p.main import app
from p2p.platform import demo

pytestmark = pytest.mark.shipped_demo  # the company as `demo reset` leaves it

SYSTEM_MADE = "PR-CKN-2627-00085"  # the ERP requisition of production order PR-4711 (approved when made)
TYPED_ABOVE_LIMIT = "PR-CKN-2627-00086"  # a person's request above Rs 50,000, waiting for the Manager


class Buyer:
    """The Buyer's own reads of the API, with the review day pinned."""

    def __init__(self, client: TestClient) -> None:
        signed = client.post(
            "/api/auth/login", json={"email": "buyer@apexpumps.example", "password": demo.DEV_PASSWORD}
        )
        assert signed.status_code == 200, signed.text
        self.client = client
        self.headers = {"Authorization": "Bearer " + signed.json()["access_token"]}

    def get(self, path: str) -> Any:
        found = self.client.get(path, headers=self.headers)
        assert found.status_code == 200, (path, found.text)
        return found.json()


@pytest.fixture
def buyer(review: Review) -> Iterator[Buyer]:  # noqa: F811
    previous = business_today() if today_is_pinned() else None
    pin_today(REVIEW_DAY)
    try:
        with TestClient(app) as client:
            yield Buyer(client)
    finally:
        pin_today(previous)


def _requisitions(buyer: Buyer) -> dict[str, dict[str, Any]]:
    return {r["id"]: buyer.get(f"/api/requisitions/{r['id']}") for r in buyer.get("/api/requisitions")}


def test_a_requests_history_and_its_orders_and_rfqs_history_say_the_same_about_who_made_and_sent_them(
    buyer: Buyer,
) -> None:
    # given every request that led to an order or a quotation request
    requests = _requisitions(buyer)
    checked = 0
    for no, request in requests.items():
        history = request["page"]["history"]
        trail = request["page"]["trail"]

        # then its History runs oldest first
        stamps = [e["at"] for e in history[1:] if e["at"] and not e.get("now")]
        assert stamps == sorted(stamps), (no, history)

        # and for each order it names the one who made it and sent it, and when, as the order's own History does
        for po in trail["pos"]:
            events = buyer.get(f"/api/purchase-orders/{po['no']}/timeline")["events"]
            made = next(e for e in events if e["what"].startswith("Order created"))
            sent = [e for e in events if e["what"].startswith("Issued and sent")]
            line = next(e for e in history if e["title"].startswith(f"{po['no']} made for"))
            assert (line["at"], line["by"]) == (made["at"], made["who"]), (no, po["no"])
            if sent:
                line = next(e for e in history if e["title"].startswith(f"{po['no']} sent to"))
                assert (line["at"], line["by"]) == (sent[-1]["at"], sent[-1]["who"]), (no, po["no"])
            checked += 1

        # and the same for each quotation request it was sent
        for rfq in trail["rfqs"]:
            events = buyer.get(f"/api/rfqs/{rfq['no']}/timeline")["events"]
            sent = next((e for e in events if e["what"].startswith("Sent to")), None)
            line = next((e for e in history if e["title"].startswith(f"{rfq['no']} sent to")), None)
            if sent and line:
                assert (line["at"], line["by"]) == (sent["at"], sent["who"]), (no, rfq["no"])
                checked += 1
    assert checked >= 10


def test_an_orders_delivery_status_is_the_same_reading_in_the_list_and_on_the_record(buyer: Buyer) -> None:
    # given the orders of the list
    listed = {p["id"]: p for p in buyer.get("/api/purchase-orders")}
    partly = [no for no, p in listed.items() if p["delivery"]["part_received"]]
    assert partly

    # when each is opened
    for no, row in listed.items():
        record = buyer.get(f"/api/purchase-orders/{no}")

        # then the record carries the same delivery facts as its list row, so one function words its status for both
        assert record["delivery"] == row["delivery"], no


def test_a_request_has_one_requester_on_the_list_the_record_and_its_header(buyer: Buyer) -> None:
    # given the requests of the list and each opened
    for no, request in _requisitions(buyer).items():
        # then the list, the record and the header name the requester the same way
        listed = request["requested_by"]
        assert request["page"]["requester"] == listed, no
        if request["stock_check_no"]:
            assert listed.startswith(f"Stock check {request['stock_check_no']}") and "Automated" not in listed


def test_a_request_the_system_made_reads_as_needing_no_approval_on_every_screen(buyer: Buyer) -> None:
    # given the ERP requisition made by the system, above the limit a person's request would wait at
    request = buyer.get(f"/api/requisitions/{SYSTEM_MADE}")
    page = request["page"]
    assert Decimal(request["amount"]) > Decimal(50000) and page["system_made"] is True

    # then its History, its Approval tab and its checks all say it needed no approval
    titles = [e["title"] for e in page["history"]]
    assert any(t.startswith("No approval needed") for t in titles), titles
    assert not any("human review" in t for t in titles), titles  # no stop and no person took over
    assert page["approval"]["automatic"] is True and not page["approval"]["levels"]
    checks = {c["title"]: c for c in page["summary"]["checks"]}
    assert "No approval needed" in checks and "Above the automatic limit" not in checks
    assert "needs a person" not in " ".join(c["detail"] for c in checks.values())
    # and its history starts with its being raised (the order is the audit log's, not the stored dates')
    assert page["history"][0]["title"].startswith("Raised for production order")


def test_a_typed_request_above_the_limit_reads_as_waiting_for_the_manager_on_every_screen(buyer: Buyer) -> None:
    # given a person's request above the limit
    request = buyer.get(f"/api/requisitions/{TYPED_ABOVE_LIMIT}")
    page = request["page"]
    assert page["system_made"] is False and page["waiting"]["name"] == "Vikram Joshi"

    # then the History ends waiting for the same person, and the check says the same
    assert page["history"][-1]["title"] == "Waiting for Vikram Joshi"
    checks = {c["title"]: c for c in page["summary"]["checks"]}
    assert "needs Vikram Joshi" in checks["Above the automatic limit"]["detail"]


def test_one_price_change_asked_by_a_supplier_is_one_change_record(review: Review) -> None:  # noqa: F811
    # given the order the foundry asked a higher price on (an email read and also proposed when the case was made)
    po = review.result.cases["Supplier asks for a price change on an order"]

    # then the buyer has one change to decide on it, not two
    changes = review.db.execute(
        text("select po_line_no, kind, new_value, status from po_change where po_no = :n"), {"n": po}
    ).all()
    assert len(changes) == 1 and changes[0].status == "proposed", changes
