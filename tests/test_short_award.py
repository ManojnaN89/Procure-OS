"""An award with too few counting quotes waits for the Manager, one at a time per RFQ (AWARD-FIX, 3 Dec).

Given an RFQ with one quote of the two wanted and a value above the route's agreement limit, when the buyer awards it,
then one proposal waits and the RFQ shows 'award_proposed'; a second award is refused while it waits; rejecting or
withdrawing it puts the RFQ back to 'sent'; approving it makes the award and its order; approving a proposal whose
line was awarded since closes it cleanly; the inbox row names the RFQ, the supplier and the amount."""

from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _setup as order_setup
from test_prospects import _quote, _rfq, client, world  # noqa: F401 - fixtures
from test_sourcing import TODAY, Outbox, _headers, db, outbox  # noqa: F401 - fixtures

from p2p.orders import quotes, short_award
from p2p.platform import audit, permissions, proposals
from p2p.platform.sod import user

D = Decimal


@pytest.fixture
def short(world: Session, outbox: Outbox) -> Iterator[tuple[Session, str]]:  # noqa: F811
    """One quote of two, Rs 10,000 against a Rs 1,000 agreement limit."""
    world.execute(text("update buying_route_rule set agree_above = 1000"))
    world.commit()
    rfq = _rfq(world, outbox)
    _quote(world, rfq, "S1", "100")
    yield world, rfq


def _propose(db_: Session, rfq: str, supplier: str = "S1", **kw: object) -> int:
    got = quotes.award(db_, rfq, {1: supplier}, user(db_.info["buyer"]), reason="only one replied", as_of=TODAY, **kw)  # type: ignore[arg-type]
    assert got.proposal_id is not None
    return got.proposal_id


def _status(db_: Session, rfq: str) -> str:
    return str(db_.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one())


def test_a_second_award_while_one_waits_is_refused_with_who_and_since_when(short: tuple[Session, str]) -> None:
    db_, rfq = short
    pid = _propose(db_, rfq)

    assert _status(db_, rfq) == "award_proposed"
    assert db_.execute(text("select value from proposal where id = :i"), {"i": pid}).scalar_one() == D("10000.00")
    with pytest.raises(
        quotes.QuoteError, match=rf"{rfq} already has an award waiting for the Manager since .+; withdraw it first"
    ):
        quotes.award(db_, rfq, {1: "S1"}, user(db_.info["buyer"]), reason="again", as_of=TODAY)

    db_.execute(text("update rfq set status = 'sent' where no = :n"), {"n": rfq})  # as the live RFQ was left
    db_.commit()
    with pytest.raises(quotes.QuoteError, match="already has an award waiting"):
        quotes.award(db_, rfq, {1: "S1"}, user(db_.info["buyer"]), reason="again", as_of=TODAY)
    assert db_.execute(text("select count(*) from proposal where action = 'rfq.award_short'")).scalar_one() == 1


def test_rejecting_puts_the_rfq_back_out_and_a_new_award_can_be_proposed(short: tuple[Session, str]) -> None:
    db_, rfq = short
    pid = _propose(db_, rfq)

    proposals.reject(db_, pid, db_.info["director"], "ask a third supplier")

    assert _status(db_, rfq) == "sent"
    assert _propose(db_, rfq) != pid
    assert _status(db_, rfq) == "award_proposed"


def test_only_the_proposing_buyer_withdraws_and_the_rfq_goes_back_out(short: tuple[Session, str]) -> None:
    db_, rfq = short
    pid = _propose(db_, rfq)

    with pytest.raises(permissions.PermissionDenied):
        short_award.withdraw(db_, rfq, db_.info["director"])
    assert short_award.withdraw(db_, rfq, db_.info["buyer"], "wrong supplier") == [pid]

    assert _status(db_, rfq) == "sent"
    assert db_.execute(text("select status from proposal where id = :i"), {"i": pid}).scalar_one() == "expired"
    assert _propose(db_, rfq) != pid


def test_the_buyer_page_shows_the_waiting_award_and_withdraws_it_through_the_award_route(
    short: tuple[Session, str],
) -> None:
    db_, rfq = short
    slug = db_.info["slug"]
    pid = _propose(db_, rfq)

    page = client.get(f"/api/rfqs/{rfq}", headers=_headers(slug, db_.info["buyer"], "Buyer")).json()["award_waiting"]
    assert (page["proposal_id"], page["waiting_for"], page["can_withdraw"], page["can_decide"]) == (
        pid, "the Manager", True, False,
    )  # fmt: skip
    assert (page["value"], page["reason"], page["stale"]) == ("10000.00", "only one replied", None)
    seen = client.get(f"/api/rfqs/{rfq}", headers=_headers(slug, db_.info["director"], "Approver")).json()
    assert seen["award_waiting"]["can_decide"] is True

    again = client.post(
        f"/api/rfqs/{rfq}/award", json={"choices": {"1": "S1"}, "reason": "again"},
        headers=_headers(slug, db_.info["buyer"], "Buyer"),
    )  # fmt: skip
    assert again.status_code == 409 and "already has an award waiting for the Manager" in again.text
    gone = client.post(f"/api/rfqs/{rfq}/award/withdraw", json={}, headers=_headers(slug, db_.info["buyer"], "Buyer"))
    assert gone.status_code == 200, gone.text
    assert _status(db_, rfq) == "sent"


def test_the_award_answer_says_the_real_reason_it_waits_for_the_manager(short: tuple[Session, str]) -> None:
    db_, rfq = short
    buyer = _headers(db_.info["slug"], db_.info["buyer"], "Buyer")

    # too few counting quotes: that is the reason said
    few = client.post(
        f"/api/rfqs/{rfq}/award", json={"choices": {"1": "S1"}, "reason": "only one replied"}, headers=buyer
    )
    assert few.status_code == 200 and few.json()["status"] == "waiting"
    assert few.json()["message"].startswith("Waiting for the Manager: too few counting quotes (line 1: only 1 quote")
    assert client.post(f"/api/rfqs/{rfq}/award/withdraw", json={}, headers=buyer).status_code == 200


def test_approving_makes_the_award_and_its_order(short: tuple[Session, str]) -> None:
    db_, rfq = short
    order_setup(db_)  # states, GST registrations, the PO number series and the order approval rules
    pid = _propose(db_, rfq, tenant=db_.info["slug"])

    proposals.approve(db_, pid, db_.info["director"])

    execution, result = db_.execute(text("select execution, result from proposal where id = :i"), {"i": pid}).one()
    assert execution == "ok", result
    assert result["awarded"] == {"1": "S1"} and result["complete"] is True
    assert db_.execute(text("select supplier_code from award where rfq_no = :n"), {"n": rfq}).scalar_one() == "S1"
    assert _status(db_, rfq) == "awarded"
    made = db_.execute(text("select no from po where supplier_code = 'S1'")).scalars().all()
    assert result["orders"] == made and len(made) == 1
    buyer = _headers(db_.info["slug"], db_.info["buyer"], "Buyer")
    detail = client.get(f"/api/rfqs/{rfq}", headers=buyer)
    assert detail.status_code == 200, detail.text
    assert detail.json()["short_award_approved"] is True

    path = f"/api/rfqs/{rfq}/award-orders?line=1"
    response = client.get(path, headers=buyer)
    assert response.status_code == 200, response.text
    orders = response.json()
    assert orders["ready"] and [(order["no"], order["acknowledged"]) for order in orders["orders"]] == [
        (made[0], False)
    ]

    db_.execute(
        text("update po set status = 'part_received', acknowledged_version = version where no = :no"),
        {"no": made[0]},
    )
    db_.commit()
    assert client.get(path, headers=buyer).json()["orders"][0]["acknowledged"] is True


def test_approving_a_proposal_whose_line_was_awarded_since_closes_it_without_a_500(short: tuple[Session, str]) -> None:
    db_, rfq = short
    first = _propose(db_, rfq)
    payload = dict(db_.execute(text("select payload from proposal where id = :i"), {"i": first}).scalar_one())
    second = proposals.propose(  # two waiting for one RFQ, as before the fix
        db_, user(db_.info["buyer"]), action=short_award.ACTION, summary="again", payload={**payload, "reason": "x"},
        required_permission=short_award.PERMISSION,
    )  # fmt: skip
    proposals.approve(db_, first, db_.info["director"])

    refused = client.post(
        f"/api/admin/proposals/{second}/approve",
        json={},
        headers=_headers(db_.info["slug"], db_.info["director"], "Approver"),
    )

    assert refused.status_code == 409
    assert f"line 1 of {rfq} already has a supplier selected" in refused.json()["detail"]
    db_.rollback()
    assert db_.execute(text("select status from proposal where id = :i"), {"i": second}).scalar_one() == "expired"
    assert db_.execute(text("select count(*) from award where rfq_no = :n"), {"n": rfq}).scalar_one() == 1


def test_a_lapsed_award_no_longer_holds_its_line_against_a_new_proposal(short: tuple[Session, str]) -> None:
    db_, rfq = short
    order_setup(db_)
    first = _propose(db_, rfq, tenant=db_.info["slug"])
    payload = dict(db_.execute(text("select payload from proposal where id = :i"), {"i": first}).scalar_one())
    proposals.approve(db_, first, db_.info["director"])
    assert "already has a supplier selected" in str(short_award.stale_reason(db_, payload))

    # the quote expired before the order was made: the award lapsed and the RFQ went back out
    db_.execute(text("update award set lapsed_at = now() where rfq_no = :n"), {"n": rfq})
    db_.execute(text("update rfq set status = 'sent' where no = :n"), {"n": rfq})
    db_.commit()

    assert short_award.stale_reason(db_, payload) is None


def test_the_inbox_row_names_the_rfq_the_supplier_and_the_amount(short: tuple[Session, str]) -> None:
    db_, rfq = short
    pid = _propose(db_, rfq)

    inbox = client.get("/api/decisions", headers=_headers(db_.info["slug"], db_.info["director"], "Approver")).json()

    # The inbox row's record is its subject (the RFQ) now, not "proposal {id}"; proposal_id still names this proposal.
    row = next(i for i in inbox["items"] if i.get("proposal_id") == pid)
    assert (row["kind"], row["link"], row["rfq_no"], row["value"]) == (
        "rfq.award_short", f"#/rfqs/{rfq}", rfq, "10000.00",
    )  # fmt: skip
    assert row["supplier_name"] and row["reason"] == "only one replied"


def test_with_nothing_waiting_the_page_offers_the_award_as_before(short: tuple[Session, str]) -> None:
    db_, rfq = short

    page = client.get(f"/api/rfqs/{rfq}", headers=_headers(db_.info["slug"], db_.info["buyer"], "Buyer")).json()

    assert page["award_waiting"] is None and page["comparison"]["can_award"] is True
    assert page["short_award_approved"] is False


@pytest.mark.parametrize("with_terms", [True, False])
def test_rfq_comparison_shows_the_supplier_quote_terms_delivery_and_exact_total(
    world: Session, outbox: Outbox, with_terms: bool
) -> None:
    rfq = _rfq(world, outbox)
    replied = datetime.combine(TODAY, time(10), tzinfo=UTC)
    world.execute(text("update supplier set gst_reg_type = 'regular' where code = 'S1'"))
    world.execute(text("insert into payment_terms (code, name, days) values ('RFQ45', '45 days', 45)"))
    world.execute(
        text("update rfq_supplier set line_nos = array[1] where rfq_no = :r and supplier_code = 'S1'"),
        {"r": rfq},
    )
    quote_no = quotes.enter_quote(
        world,
        rfq,
        quotes.QuoteInput(
            "S1",
            [quotes.QuoteLineInput(1, D("100.25"), D("18"), delivery_days=3, qty=D("50") if with_terms else None)],
            payment_terms_code="RFQ45" if with_terms else None,
            warranty_months=18 if with_terms else None,
            freight=D("3000.25"),
            packing_forwarding=D("100.10"),
        ),
        user(world.info["buyer"]),
        now=replied,
        after_quote=False,
    )

    headers = _headers(world.info["slug"], world.info["buyer"], "Buyer")
    response = client.get(f"/api/rfqs/{rfq}", headers=headers)

    assert response.status_code == 200, response.text
    page = response.json()
    category = world.execute(
        text("select c.name from rfq r join item_category c on c.code = r.category_code where r.no = :r"), {"r": rfq}
    ).scalar_one()
    assert page["category_name"] == category
    supplier = next(s for s in page["suppliers"] if s["code"] == "S1")
    assert supplier["asked_lines"] == [1]
    assert datetime.fromisoformat(supplier["responded_at"]) == replied
    [quote] = page["comparison"]["suppliers"]
    assert quote["quote_no"] == quote_no and quote["lines_quoted"] == 1
    assert D(quote["total_before_gst"]) == (D("8112.85") if with_terms else D("13125.35"))
    assert D(quote["total_gst"]) == (D("1460.31") if with_terms else D("2362.56"))
    assert D(quote["total_with_gst"]) == (D("9573.16") if with_terms else D("15487.91"))
    basis = page["comparison"]["basis"]
    assert D(quote["total_compared"]) == D(quote["total_before_gst" if "claimed back" in basis else "total_with_gst"])
    assert quote["payment_days"] == (45 if with_terms else None)
    assert quote["warranty_months"] == (18 if with_terms else None)
    [offer] = page["comparison"]["lines"][0]["offers"]
    assert offer["delivery_date"] == (TODAY + timedelta(days=3)).isoformat()


def test_rfq_requested_items_show_the_estimate_for_the_quantity_requested(world: Session, outbox: Outbox) -> None:
    # Given an RFQ for part of an estimated request line
    rfq = _rfq(world, outbox)
    world.execute(text("update request_line set est_price = 118.25, est_source = 'last price paid'"))
    world.execute(text("update rfq_line set qty = 40 where rfq_no = :n"), {"n": rfq})
    world.commit()

    # When the buyer reads the RFQ
    headers = _headers(world.info["slug"], world.info["buyer"], "Buyer")
    response = client.get(f"/api/rfqs/{rfq}", headers=headers)

    # Then the estimate uses the RFQ quantity and keeps the request line's source
    assert response.status_code == 200, response.text
    [line] = response.json()["lines"]
    assert line["estimate"] == "4730.00"
    assert line["estimate_source"] == "last price paid"


def test_rfq_activity_identifies_the_supplier_and_sequence_for_a_reminder(world: Session, outbox: Outbox) -> None:
    # Given a buyer's reminder for an invited supplier
    rfq = _rfq(world, outbox)
    buyer = world.info["buyer"]
    audit.record(world, user(buyer), "rfq.remind", "rfq", rfq, after={"supplier": "S1", "number": 2})
    world.commit()

    # When the buyer reads the record's activity
    response = client.get(f"/api/records/rfq/{rfq}/activity", headers=_headers(world.info["slug"], buyer, "Buyer"))

    # Then the reminder has enough detail to identify it in the timeline
    assert response.status_code == 200, response.text
    reminder = next(row for row in response.json()["items"] if row["action"] == "rfq.remind")
    assert {change["field"]: change["after"] for change in reminder["changes"]} == {"supplier": "S1", "number": 2}
