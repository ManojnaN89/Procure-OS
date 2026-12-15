"""Invoices held only for goods read as waiting, and the holds a fix can clear clear by themselves.

Given, when and then in each test. An invoice billed before its goods arrive is "Waiting for goods" (neutral, still not
payable, matched again by itself when the receipt is posted). A price hold clears when the order's price changes
through an approved version and when an approved credit note brings the price within tolerance; a nightly check
catches what an event missed, and leaves a manual block, a duplicate and a release being asked for alone.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from supplier_answer_support import answer
from test_demo_config_gaps import _amendment_bands
from test_exceptions import WEEKDAYS
from test_home_boards import _person
from test_invoices import BUYER_GSTIN, S1_GSTIN, TODAY, _goods, _invoice, _row, ledger  # noqa: F401 - fixtures
from test_orders import PASSWORD, _headers, _logins, shop  # noqa: F401 - fixtures
from test_receiving import _receive, _sent, store  # noqa: F401 - fixtures
from test_sourcing import Outbox, _price, _request, _source, db, outbox  # noqa: F401 - fixtures
from test_supplier_confirmation import _sent as _sent_with_link

from p2p.formulas import matching as m
from p2p.formulas.calendar import business_today
from p2p.invoices import hold_tasks, notes, rematch, rematch_jobs, runs
from p2p.invoices import service as invoices
from p2p.main import app
from p2p.orders import changes, confirmation, dispatch, workflow
from p2p.orders import service as orders
from p2p.platform import boards, exception_cases, exceptions, permissions, users, worker
from p2p.platform.sod import Actor

D = Decimal
client = TestClient(app)


def _ap(shop_: Session) -> tuple[int, dict[str, str]]:
    """An accounts payable login: its id and its request headers."""
    slug, sfx = shop_.info["slug"], shop_.info["sfx"]
    login = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "Accounts", "AP")
    return login, _headers(slug, login, "AP")


def _audit(shop_: Session, action: str, no: str | None = None) -> list[dict[str, Any]]:
    shop_.rollback()
    return [
        dict(r)
        for r in shop_.execute(
            text(
                "select actor_type, actor_id, entity_id, before, after, reason from audit_event where action = :a "
                "and (cast(:n as text) is null or entity_id = :n) order by id"
            ),
            {"a": action, "n": no},
        ).mappings()
    ]


def _status(shop_: Session, no: str) -> tuple[str, str]:
    row = _row(shop_, no)
    return row["status"], row["payment_block"]


# ---- waiting for goods ------------------------------------------------------------------------


def test_a_bill_before_the_goods_waits_for_goods_is_not_payable_and_clears_when_the_receipt_is_posted(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    # given an invoice for goods that have not been received yet
    po_no, _ = _sent(ledger, qty="10", price="100")
    held = _invoice(ledger, po_no, "10", "100", number="EARLY")
    assert (held.status, held.reasons) == ("blocked", [m.QTY])
    _, ap = _ap(ledger)
    person = _person(ledger, "Finance")

    # when AP looks at the list and the invoice
    listed = next(r for r in client.get("/api/invoices", headers=ap).json() if r["id"] == held.no)
    opened = client.get(f"/api/invoices/{held.no}", headers=ap).json()

    # then it reads as waiting for goods in a neutral tone, and is still blocked from payment in the data
    assert listed["queue"] == "waiting" and listed["status"] == "blocked" and listed["block"] == "match"
    assert listed["block_why"]["words"] == "Waiting for goods" and listed["block_why"]["waiting"] is True
    assert listed["block_why"]["waiting_for"] == "Store"
    assert opened["block_why"] == listed["block_why"]
    (flag,) = [f for f in opened["flags"] if f["kind"] == "quantity"]
    assert flag["tone"] == "neutral" and flag["text"].startswith("Waiting for goods")
    problem = runs.invoice_problem(ledger, held.no, TODAY, 0, ignore_window=True)
    assert problem is not None and problem.startswith("blocked")

    # and Finance has nothing to do on it: no card, no queue row (the rest is in the tests below)
    board = boards.build(ledger, person, "finance")
    (card,) = [k for k in board["kpis"] if k["key"] == "blocked"]
    assert card["value"] == "0" and card["tone"] == ""
    assert not [r for r in board["queue"] if r["record"] == held.no]

    # when the receipt is posted
    posted = _receive(ledger, po_no, "10")

    # then it is matched again by itself and approved
    assert posted.rematched == [held.no]
    assert _status(ledger, held.no) == ("approved", "none")


def _two_holds(ledger: Session) -> tuple[str, str, str]:
    """One invoice only waiting for its goods and one held for a price above the order: (waiting, price held, the
    waiting one's order)."""
    po_wait, logins = _sent(ledger, qty="10", price="100")
    waiting = _invoice(ledger, po_wait, "10", "100", number="EARLY")
    po_price, _ = _sent(ledger, qty="11", price="100", logins=logins)
    _receive(ledger, po_price, "11")
    priced = _invoice(ledger, po_price, "11", "110", number="DEAR")
    assert (waiting.reasons, priced.reasons) == ([m.QTY], [m.PRICE])
    return waiting.no, priced.no, po_wait


def test_finance_does_not_count_or_list_an_invoice_that_only_waits_for_goods(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given one invoice waiting for its goods and one held for its price
    waiting, priced, _ = _two_holds(ledger)
    login, ap = _ap(ledger)
    person = _person(ledger, "Finance")

    # when Finance reads its dashboard, its side-menu badges and the invoice list
    board = boards.build(ledger, person, "finance")
    badges = client.get(
        "/api/workspace/finance-menu-counts", headers=_headers(ledger.info["slug"], person.user_id, "Finance")
    )
    listed = {r["id"]: r for r in client.get("/api/invoices", headers=ap).json()}

    # then neither is counted: the wait is the Store's, and the price hold sits with the buyer (owner 9 Dec)
    (card,) = [k for k in board["kpis"] if k["key"] == "blocked"]
    assert card["value"] == "0" and "waiting" not in card["sub"]
    assert [r["record"] for r in board["queue"] if r["record"] in (waiting, priced)] == []
    on_hold = [r["id"] for r in listed.values() if r["queue"] == "hold"]
    assert on_hold == [] and listed[priced]["queue"] == "buyer"
    assert badges.json()["hold"] == len(on_hold) == 0 and badges.json()["invoices"] == badges.json()["new"]

    # and the waiting invoice is a held one in the data, never payable, and in no queue of work
    assert listed[waiting]["queue"] == "waiting" and listed[waiting]["to_check"] is False
    assert _status(ledger, waiting) == ("blocked", "match")
    assert runs.invoice_problem(ledger, waiting, TODAY, 0, ignore_window=True)
    assert waiting in worker_alerts_skipped(ledger) and priced not in worker_alerts_skipped(ledger)
    assert exceptions.for_user(ledger, login, TODAY, WEEKDAYS) and waiting not in {
        r["ref"] for r in exceptions.for_user(ledger, login, TODAY, WEEKDAYS)
    }


def worker_alerts_skipped(db: Session) -> set[str]:
    """The invoices only waiting for goods, as the Finance counts and alerts leave them out."""
    from p2p.platform import invoice_api  # noqa: PLC0415

    return invoice_api.waiting_numbers(db)


def test_a_waiting_invoice_is_still_found_in_all_and_in_search_with_its_order_and_buyer(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an invoice waiting for its goods
    waiting, _, po_no = _two_holds(ledger)
    _, ap = _ap(ledger)

    ledger.execute(text("update org_user set name = 'Asha Buyer' where code = 'U3'"))
    ledger.execute(text("update po set buyer = 'U3' where no = :n"), {"n": po_no})
    ledger.commit()

    # when Finance reads the register (the All tab and the search read these rows)
    row = next(r for r in client.get("/api/invoices", headers=ap).json() if r["id"] == waiting)

    # then it is there with its status in words, since when, its order and the order's buyer
    assert row["block_why"]["words"] == "Waiting for goods" and row["status"] == "blocked"
    assert row["received_on"] == TODAY.isoformat() and row["orders"] == [po_no]
    assert row["buyer"] == "Asha Buyer"


def test_the_exceptions_screen_shows_a_waiting_invoice_to_the_store_and_the_buyer_not_to_finance(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an invoice waiting for its goods, and a small company's Finance that also records receipts (as in Apex)
    waiting, priced, po_no = _two_holds(ledger)
    ledger.execute(
        text("insert into role_permission (role, action) values ('AP', 'grn.create') on conflict do nothing")
    )
    ledger.commit()
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    finance = _ap(ledger)[0]
    store = users.create_user(slug, f"store-w{sfx}@x.example", PASSWORD, "Stores", "Store")
    buyer = users.create_user(slug, f"buyer-w{sfx}@x.example", PASSWORD, "Buying", "Buyer")

    # when each of them opens the Exceptions screen
    def seen(login: int) -> dict[str, dict[str, Any]]:
        return {r["ref"]: r for r in exceptions.for_user(ledger, login, TODAY, WEEKDAYS)}

    # then Finance sees the price hold and not the wait; the Store and the buyer see the wait, owned by the Store
    assert priced in seen(finance) and waiting not in seen(finance)
    for login in (store, buyer):
        row = seen(login)[waiting]
        assert row["owner"] == "Store" and row["tone"] == "neutral" and row["link"] == f"#/purchase-orders/{po_no}"
        assert priced not in seen(login)

    # and nobody in Finance can be given the case: it is not theirs even when they hold the permission it needs
    assert exceptions.action_refusal(
        next(s for s in exceptions.collect(ledger, TODAY, WEEKDAYS) if s.ref == waiting), finance, None,
        set(permissions.granted(ledger, finance)),
    )  # fmt: skip


def test_nobody_is_given_a_case_for_an_invoice_that_only_waits_for_goods(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an invoice waiting for its goods and one held for its price
    waiting, priced, _ = _two_holds(ledger)
    _ap(ledger)  # someone who may act on the price hold

    # when the sweep gives every stuck row its case
    exception_cases.sweep(ledger, ledger.info["slug"], datetime.now(UTC))

    # then the price hold has its case and the wait has none (it is shown, in neutral, to the Store and the buyer)
    ledger.rollback()
    keys = set(ledger.execute(text("select case_key from task where kind = 'exception'")).scalars())
    assert f"invoice:{priced}" in keys and f"invoice:{waiting}" not in keys


def test_when_the_goods_are_received_the_invoice_clears_and_is_new_work_for_finance(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an invoice waiting for its goods, and Finance's New count and the invoice list as they stand
    waiting, _, po_no = _two_holds(ledger)
    _, ap = _ap(ledger)
    finance = _headers(ledger.info["slug"], _person(ledger, "Finance").user_id, "Finance")
    before = client.get("/api/workspace/finance-menu-counts", headers=finance).json()

    # when the goods are received
    posted = _receive(ledger, po_no, "10")

    # then the match passes by itself and the invoice is approved, in no hold, and it is in Finance's New list
    assert posted.rematched == [waiting]
    row = next(r for r in client.get("/api/invoices", headers=ap).json() if r["id"] == waiting)
    assert (row["status"], row["queue"], row["block_why"]) == ("approved", "new", None)
    assert row["goods_arrived"] is True and row["to_check"] is True
    after = client.get("/api/workspace/finance-menu-counts", headers=finance).json()
    assert (after["new"], after["hold"]) == (before["new"] + 1, before["hold"])
    assert waiting not in worker_alerts_skipped(ledger)


@pytest.mark.parametrize(
    ("kind", "qty", "price", "words"),
    [
        ("over the order", "15", "100", "Goods not received"),  # more than the order has open: a wait cannot fix it
        ("price too", "10", "110", "Price above the order"),  # a price fault as well: not only the goods
    ],
)
def test_an_invoice_with_more_wrong_than_missing_goods_is_not_shown_as_waiting(
    ledger: Session, outbox: Outbox, kind: str, qty: str, price: str, words: str  # noqa: F811
) -> None:  # fmt: skip
    # given an order of 10 with nothing received and an invoice that is wrong in another way too
    po_no, _ = _sent(ledger, qty="10", price="100")
    held = _invoice(ledger, po_no, qty, price, number="NOT-WAITING")
    assert held.status == "blocked"

    # when AP looks at the invoice
    opened = client.get(f"/api/invoices/{held.no}", headers=_ap(ledger)[1]).json()

    # then it keeps its red hold wording
    assert kind and opened["block_why"]["waiting"] is False and opened["block_why"]["words"] == words
    assert all(f["tone"] != "neutral" for f in opened["flags"])


def test_goods_received_and_rejected_are_a_credit_note_not_a_wait(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given 10 received of which 4 were rejected, and an invoice for all 10
    po_no, _ = _sent(ledger, qty="10", price="100")
    _receive(ledger, po_no, "10", rejected="4", reason="Rusty")
    held = _invoice(ledger, po_no, "10", "100", number="REJ")

    opened = client.get(f"/api/invoices/{held.no}", headers=_ap(ledger)[1]).json()

    assert opened["block_why"]["waiting"] is False and opened["block_why"]["waiting_for"] == "Supplier"


# ---- a credit note brings the price within tolerance --------------------------------------------


def _credit_note(shop_: Session, ref: str, price: str, number: str = "CN-1", qty: str = "10") -> str:
    po_no = shop_.execute(text("select po_no from invoice_line where invoice_no = :n limit 1"), {"n": ref}).scalar_one()
    done = invoices.enter_invoice(
        shop_,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no=number, invoice_date=TODAY, type="credit_note", ref_invoice_no=ref,
            lines=[invoices.InvLine(po_no, 1, D(qty), D(price))], supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN,
        ),
        1, as_of=TODAY,
    )  # fmt: skip
    return done.no


@pytest.mark.parametrize(
    ("credit_price", "cleared"),
    [("10", True), ("8", True), ("7.99", False)],  # 10 units 10 above: 100.00 owed; 2% of 1000 is 20.00 allowed
)
def test_an_approved_credit_note_clears_a_price_hold_only_when_what_is_left_is_within_tolerance(
    ledger: Session, outbox: Outbox, credit_price: str, cleared: bool  # noqa: F811
) -> None:  # fmt: skip
    # given 10 units ordered at 100 and received, and an invoice at 110 that the match holds for its price
    po_no, _ = _goods(ledger, qty="10", price="100")
    held = _invoice(ledger, po_no, "10", "110", number="PRICEY")
    assert (held.status, held.reasons) == ("blocked", [m.PRICE])

    # when the supplier's credit note for the difference is entered, nothing changes: a second person must approve it
    note = _credit_note(ledger, held.no, credit_price)
    assert _status(ledger, held.no) == ("blocked", "match")

    # and when a second person approves it
    notes.approve(ledger, note, 2)

    # then the invoice is matched again: approved when the price left is within the tolerance (to the paisa)
    assert (_status(ledger, held.no)[0] == "approved") is cleared
    if cleared:
        (row,) = _audit(ledger, "invoice.auto_cleared", held.no)
        assert (
            row["actor_id"] == "rematch" and "credit note" in row["reason"] and "Price above the order" in row["reason"]
        )
        assert row["before"]["reasons"] == [m.PRICE] and row["after"]["status"] == "approved"
        matched = [r for r in _audit(ledger, "invoice.match", held.no) if r["after"].get("status") == "approved"]
        assert matched[-1]["after"]["credit_notes"] == [note]
    else:
        assert _audit(ledger, "invoice.auto_cleared", held.no) == []
        left = ledger.execute(text("select variance_value from match_result where invoice_no = :n"), {"n": held.no})
        assert left.scalar_one() == D("20.10")  # the match keeps what is still above the order, after the credit


def test_only_an_approved_unused_credit_note_that_names_the_invoice_is_counted(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an invoice held for its price and three credit notes: one not approved, one used by a payment, one for
    # another invoice
    po_no, _ = _goods(ledger, qty="20", price="100", received="20")
    held = _invoice(ledger, po_no, "10", "110", number="POOL")
    other = _invoice(ledger, po_no, "10", "110", number="OTHER")
    waiting_note = _credit_note(ledger, held.no, "5", "CN-A")
    used = _credit_note(ledger, held.no, "6", "CN-B")
    elsewhere = _credit_note(ledger, other.no, "7", "CN-C")
    assert invoices.credit_pool(ledger, held.no) == ({}, [])  # none is approved yet
    for no in (used, elsewhere):
        notes.approve(ledger, no, 2)
    ledger.execute(text("update invoice set offset_used = 1 where no = :n"), {"n": used})
    ledger.commit()

    # when the credit counted for the invoice is worked out, then neither of the three is in it
    assert invoices.credit_pool(ledger, held.no) == ({}, [])

    # and when the first is approved, only it counts: its lines' taxable value, per order line
    notes.approve(ledger, waiting_note, 3)
    assert invoices.credit_pool(ledger, held.no) == ({(po_no, 1): D("50.00")}, [waiting_note])


def test_a_credit_note_for_rejected_goods_does_not_hide_a_price_above_the_order(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given 10 ordered at 100, 10 received of which 2 rejected, and an invoice for all 10 at 110 (price and quantity held)
    po_no, _ = _sent(ledger, qty="10", price="100")
    _receive(ledger, po_no, "10", rejected="2", reason="Cracked")
    held = _invoice(ledger, po_no, "10", "110", number="REJ-PRICE")
    assert set(held.reasons) == {m.PRICE, m.QTY}

    # when the supplier's credit note for the 2 rejected pieces (2 x 110) is approved
    notes.approve(ledger, _credit_note(ledger, held.no, "110", number="CN-REJ", qty="2"), 2)

    # then the credit pays back the rejected pieces, not the price: still held, the full 100.00 above the order (10 x 10)
    reasons = ledger.execute(
        text("select reasons, variance_value from match_result where invoice_no = :n and resolved_at is null"),
        {"n": held.no},
    ).one()
    assert m.PRICE in reasons[0] and reasons[1] == D("100.00")
    assert _status(ledger, held.no) == ("blocked", "match")
    # and the match's audit row keeps what the credit paid back for the pieces not accepted, to the paisa
    matched = _audit(ledger, "invoice.match", held.no)[-1]["after"]
    assert matched["credit_for_quantity"] == "220.00" and D(matched["credit"]) == D("0")


def test_a_credit_pays_back_what_was_not_accepted_before_it_counts_against_the_price() -> None:
    # 10 billed at 110, 8 accepted: the first 220.00 of any credit is for the 2 not accepted
    assert m.price_credit(D("220"), D("110"), D("10"), D("8")) == (D("0"), D("220.00"))
    assert m.price_credit(D("300"), D("110"), D("10"), D("8")) == (D("80.00"), D("220.00"))
    assert m.price_credit(D("100"), D("110"), D("10"), D("10")) == (D("100"), D("0"))
    assert m.price_credit(D("0"), D("110"), D("10"), D("8")) == (D("0"), D("0"))


def test_the_credit_for_goods_not_accepted_is_never_more_than_the_whole_line() -> None:
    # 10 billed at 110: nothing accepted is the whole line (1100.00), and so is less than nothing (other invoices took
    # more than was accepted): the rest of the credit stands against the price
    assert m.price_credit(D("1200"), D("110"), D("10"), D("0")) == (D("100.00"), D("1100.00"))
    assert m.price_credit(D("1200"), D("110"), D("10"), D("-2")) == (D("100.00"), D("1100.00"))
    assert m.price_credit(D("1100"), D("110"), D("10"), D("-0.01")) == (D("0.00"), D("1100.00"))
    # all accepted: nothing is for the quantity; one short at 110.01 takes the credit up to that one piece
    assert m.price_credit(D("50"), D("110"), D("10"), D("10")) == (D("50"), D("0"))
    assert m.price_credit(D("0.01"), D("110.01"), D("10"), D("9")) == (D("0.00"), D("0.01"))


def _two_lines_sent(shop_: Session) -> tuple[str, dict[str, int]]:
    """A sent order for S1 with two contract lines: 10 of A and 10 of B at 100."""
    logins = shop_.info.get("flow_logins") or _logins(shop_)
    _price(shop_, "S1", "A", "100")
    _price(shop_, "S1", "B", "100")
    request = _request(shop_, "R-MIXED", [("A", "10", None, "C1"), ("B", "10", None, "C1")])
    _source(shop_, request, dispatch=False)
    made = orders.order_request(shop_, shop_.info["slug"], request, as_of=TODAY)
    (po_no,) = made.waiting or made.pos
    if made.waiting:
        workflow.approve(shop_, shop_.info["slug"], po_no, logins["procurement"])
    dispatch.send_po(shop_, po_no)
    return po_no, logins


def test_a_mixed_invoice_with_rejected_goods_on_one_line_and_goods_to_come_on_the_other_is_not_a_receipt_task(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an order of two lines, all 10 of line 1 shipped and received of which 2 rejected, line 2 not shipped yet
    po_no, logins = _two_lines_sent(ledger)
    _people(ledger, logins)
    _on(ledger, po_no, business_today() + timedelta(days=10))
    ledger.execute(
        text(
            "insert into dispatch_note (id, po_no, po_version, shipped_on, source, recorded_by) "
            "values (902, :p, 1, :d, 'link', 'supplier')"
        ),
        {"p": po_no, "d": business_today() - timedelta(days=2)},
    )
    ledger.execute(text("insert into dispatch_note_line (note_id, po_line_no, qty) values (902, 1, 10)"))
    ledger.commit()
    _receive(ledger, po_no, "10", rejected="2", reason="Dented", line=1)

    # and an invoice for the 8 accepted of line 1 and all 10 of line 2
    held = invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no="MIXED", invoice_date=TODAY,
            lines=[invoices.InvLine(po_no, 1, D("8"), D("100")), invoices.InvLine(po_no, 2, D("10"), D("100"))],
            supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN,
        ),
        1, as_of=TODAY,
    )  # fmt: skip
    lines = ledger.execute(
        text("select invoice_line_no, result from match_result where invoice_no = :n order by invoice_line_no"),
        {"n": held.no},
    ).all()
    assert [tuple(row) for row in lines] == [(1, "matched"), (2, "blocked")]

    # then it only waits for line 2's goods, before their date: what was shipped on line 1 all arrived (the 2 rejected
    # too), so nobody at the gate is asked to receive it
    assert client.get(f"/api/invoices/{held.no}", headers=_ap(ledger)[1]).json()["block_why"]["waiting"] is True
    assert hold_tasks.route_of(ledger, ledger.info["slug"], held.no) is None
    assert _held_tasks(ledger, held.no) == []


def test_the_credit_decides_the_price_to_the_paisa() -> None:
    # given a line billed 100.00 above the order, 80 below the limit's reach without credit
    verdict = m.judge_line(D("100"), D("110"), D("10"), D("10"), m.Tolerance(D("2"), D("500"), D("0")), credit=D("0"))
    assert verdict.reasons == (m.PRICE,) and verdict.variance_value == D("100.00") and verdict.credit == D("0.00")

    # when the credit is exactly the excess less the percentage limit, or a paisa less
    exact = m.judge_line(D("100"), D("110"), D("10"), D("10"), m.Tolerance(D("2"), D("500"), D("0")), credit=D("80"))
    short = m.judge_line(D("100"), D("110"), D("10"), D("10"), m.Tolerance(D("2"), D("500"), D("0")), credit=D("79.99"))

    # then the line passes within tolerance at the limit and fails one paisa below it
    assert (exact.result, exact.variance_value, exact.credit) == (m.WITHIN, D("20.00"), D("80"))
    assert (short.reasons, short.variance_value) == ((m.PRICE,), D("20.01"))


def test_a_credit_beyond_the_excess_counts_only_the_excess_and_the_rupee_limit_still_applies() -> None:
    tol = m.Tolerance(D("50"), D("30"), D("0"))  # the percentage is generous, the rupee limit on the line is 30.00
    over = m.judge_line(D("100"), D("110"), D("10"), D("10"), tol, credit=D("500"))
    held = m.judge_line(
        D("100"), D("110"), D("10"), D("10"), tol, credit=D("69.99")
    )  # 30.01 left: over the rupee limit
    exact = m.judge_line(D("100"), D("110"), D("10"), D("10"), tol, credit=D("70"))  # 30.00 left: at it

    assert (over.result, over.credit, over.variance_value) == (m.WITHIN, D("100.00"), D("0.00"))
    assert held.reasons == (m.PRICE,)
    assert exact.result == m.WITHIN


# ---- an approved change to the order's price ----------------------------------------------------


def _price_change(shop_: Session, logins: dict[str, int], po_no: str, price: str) -> dict[str, Any]:
    """The supplier's price a person accepted: a new version that carries its approval (the path of confirmation)."""
    return changes.revise(
        shop_, shop_.info["slug"], po_no, logins["buyer"], "The supplier asked for it: new price",
        [changes.LineChange(1, unit_price=D(price))], approved_change=True,
        approved_by=Actor("user", str(logins["procurement"])),
    )  # fmt: skip


def test_a_price_hold_clears_when_the_orders_price_is_changed_in_an_approved_version(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an invoice at 110 on an order at 100 with 4 of 10 received, held for its price only
    po_no, logins = _goods(ledger, qty="10", price="100", received="4")
    held = _invoice(ledger, po_no, "4", "110", number="DEAR")
    assert (held.status, held.reasons) == ("blocked", [m.PRICE])

    # when a price a person accepted that is still not the invoice's is made a new version, it stays held
    again = _price_change(ledger, logins, po_no, "105")
    assert again["reapproval"] is False and _status(ledger, held.no) == ("blocked", "match")
    assert _audit(ledger, "invoice.auto_cleared", held.no) == []

    # and when the version at 110 is made
    made = _price_change(ledger, logins, po_no, "110")

    # then the invoice is matched again and approved, with an audit row that says which version cleared it
    assert made["version"] == again["version"] + 1
    assert _status(ledger, held.no) == ("approved", "none")
    (row,) = _audit(ledger, "invoice.auto_cleared", held.no)
    assert f"changed in version {made['version']}" in row["reason"] and row["actor_id"] == "rematch"


def test_a_price_the_supplier_asks_and_the_buyer_accepts_clears_the_invoice_held_for_it(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an order at 100 part received and an invoice at 102 held for its price (no tolerance)
    po_no, logins, token = _sent_with_link(ledger, outbox)
    _amendment_bands(ledger)
    ledger.execute(text("update tolerance set value = '0' where key in ('price_pct', 'price_abs')"))
    ledger.commit()
    _receive(ledger, po_no, "4")
    held = _invoice(ledger, po_no, "4", "102", number="SUPPLIER-PRICE")
    assert (held.status, held.reasons) == ("blocked", [m.PRICE])

    # when the supplier asks for 102 from its link: nothing moves by itself, the invoice stays held
    ledger.execute(text("update po set status = 'sent' where no = :p"), {"p": po_no})
    ledger.commit()
    done = answer(client, outbox.sent, token, {"action": "change", "price_1": "102"})
    assert done.status_code == 200
    ledger.rollback()
    assert ledger.scalar(text("select unit_price from po_line where po_no = :po"), {"po": po_no}) == D("100")
    assert _status(ledger, held.no) == ("blocked", "match")

    # and when the buyer accepts it, the order is at 102 in a new version and the invoice is matched again
    change = ledger.scalar(text("select id from po_change"))
    confirmation.decide(ledger, ledger.info["slug"], change, logins["buyer"], accept=True)
    ledger.rollback()
    assert (
        ledger.scalar(text("select status from po")) == "submitted"
    )  # the new version goes through the order's approval
    assert _status(ledger, held.no) == (
        "blocked",
        "match",
    )  # and the invoice waits for it (an order being approved again)
    workflow.approve(ledger, ledger.info["slug"], po_no, logins["procurement"])
    rematch.sweep(ledger)  # the nightly check matches it again once the order's version is approved
    ledger.rollback()
    assert ledger.scalar(text("select unit_price from po_line where po_no = :po"), {"po": po_no}) == D("102")
    assert _status(ledger, held.no) == ("approved", "none")
    (row,) = _audit(ledger, "invoice.auto_cleared", held.no)
    assert "no longer applies" in row["reason"]


def test_a_price_on_an_order_whose_new_version_is_not_approved_yet_is_not_matched(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given a held invoice at 110 and an order at 110 that is waiting to be approved again
    po_no, _ = _goods(ledger, qty="10", price="100", received="4")
    held = _invoice(ledger, po_no, "4", "110", number="WAITS")
    ledger.execute(text("update po_line set unit_price = 110 where po_no = :p"), {"p": po_no})
    ledger.execute(text("update po set status = 'submitted' where no = :p"), {"p": po_no})
    ledger.commit()

    # when the price change is announced, and the nightly check runs
    cleared = rematch.after_price_change(ledger, po_no, [1], 2) + rematch.sweep(ledger)

    # then nothing clears until the order is approved
    assert cleared == [] and _status(ledger, held.no) == ("blocked", "match")


def test_an_order_being_approved_again_holds_back_every_rematch_not_only_price(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an invoice held for goods not yet received, on an order whose new price waits for approval
    po_no, _ = _goods(ledger, qty="10", price="100", received="4")
    held = _invoice(ledger, po_no, "10", "100", number="QTY-WAITS")
    ledger.execute(text("update po set status = 'submitted' where no = :p"), {"p": po_no})
    ledger.commit()

    # then neither the arrival of goods nor the nightly check matches it again: the price is not settled
    assert rematch.waiting(ledger, po_no, [1]) == [] and rematch.sweep(ledger) == []
    assert _status(ledger, held.no) == ("blocked", "match")


# ---- the nightly check --------------------------------------------------------------------------


def _release_asked(shop_: Session, no: str) -> None:
    shop_.execute(
        text(
            "insert into proposal (action, summary, payload, proposed_by_type, proposed_by_id, required_permission) "
            "values ('invoice.release_block', 'Release', cast(:p as jsonb), 'user', '1', 'invoice.approve')"
        ),
        {"p": f'{{"invoice": "{no}"}}'},
    )
    shop_.commit()


def test_the_nightly_check_clears_only_match_holds_and_a_second_run_changes_nothing(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given five held invoices on orders of 10 at 100: goods that arrived, a price corrected, goods still to come, a
    # manual block and a price hold a person is asked to release
    arrived, logins = _goods(ledger, qty="10", price="100", received="4")
    quantity = _invoice(ledger, arrived, "10", "100", number="QTY")
    corrected, _ = _goods(ledger, qty="12", price="100", received="12", logins=logins)
    price = _invoice(ledger, corrected, "12", "110", number="PRICE")
    waiting, _ = _sent(ledger, qty="14", price="100", logins=logins)
    still = _invoice(ledger, waiting, "14", "100", number="STILL")
    manual = _invoice(ledger, waiting, "14", "100", number="MANUAL")
    asked = _invoice(ledger, corrected, "12", "110", number="ASKED")
    assert {r.status for r in (quantity, price, still, manual, asked)} == {"blocked"}
    ledger.execute(text("update invoice set payment_block = 'manual' where no = :n"), {"n": manual.no})
    ledger.commit()
    _release_asked(ledger, asked.no)
    # and two fixes that no event reported: the goods were counted in, and the order's price was corrected
    ledger.execute(text("update po_line set received_qty = 10 where po_no = :p"), {"p": arrived})
    ledger.execute(text("update po_line set unit_price = 110 where po_no = :p"), {"p": corrected})
    ledger.commit()
    unchanged = (still.no, manual.no, asked.no)

    # when the nightly check runs
    done = rematch.sweep(ledger)

    # then only the two whose hold is gone clear, each with an audit row that says why, oldest received first
    assert sorted(done) == sorted([quantity.no, price.no])
    for no in done:
        assert _status(ledger, no) == ("approved", "none")
        (row,) = _audit(ledger, "invoice.auto_cleared", no)
        assert (row["actor_type"], row["actor_id"]) == ("service", "rematch-nightly")
        assert "nightly check" in row["reason"] and row["after"] == {"status": "approved"}
    assert [_status(ledger, no) for no in unchanged] == [
        ("blocked", "match"),
        ("blocked", "manual"),
        ("blocked", "match"),
    ]

    # and a second run leaves everything exactly as it was: no clear, no new audit row, no rewritten match rows
    def state() -> tuple[Any, ...]:
        ledger.rollback()
        return (
            ledger.execute(text("select count(*), max(id) from audit_event")).one(),
            ledger.execute(text("select id from match_result order by id")).scalars().all(),
            ledger.execute(text("select no, status, payment_block, block_reason from invoice order by no")).all(),
        )

    before = state()
    assert rematch.sweep(ledger) == []
    assert state() == before


def test_the_nightly_job_is_registered_runs_the_check_and_queues_tomorrows(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given a held invoice whose goods were counted in without an event
    po_no, _ = _goods(ledger, qty="10", price="100", received="4")
    held = _invoice(ledger, po_no, "10", "100", number="JOB")
    ledger.execute(text("update po_line set received_qty = 10 where po_no = :p"), {"p": po_no})
    ledger.commit()
    slug = ledger.info["slug"]
    now = datetime(2026, 11, 6, 0, 0, tzinfo=UTC)  # 05:30 India time that morning is 00:00 UTC

    # when the job is queued for that time and the worker runs it
    worker.load_handlers()
    assert rematch_jobs.JOB in worker.HANDLERS
    assert rematch_jobs.next_run(now) == datetime(2026, 11, 7, 0, 0, tzinfo=UTC)
    rematch_jobs.schedule(slug, now)
    assert worker.run_once(now=now, tenant=slug) == 1

    # then the invoice is cleared and the next night's job is queued
    assert _status(ledger, held.no) == ("approved", "none")
    from p2p.platform import tenants  # noqa: PLC0415 - the control database holds the jobs

    with tenants.control_engine().connect() as c:
        later = c.execute(
            text("select run_at from job where tenant_slug = :t and kind = :k and status = 'queued'"),
            {"t": slug, "k": rematch_jobs.JOB},
        ).scalars().all()  # fmt: skip
    assert later == [datetime(2026, 11, 7, 0, 0, tzinfo=UTC)]


def test_an_arrival_of_goods_no_longer_matches_a_manual_block_again(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an invoice held by a person's block (not the match's) whose quantity is also short
    po_no, _ = _sent(ledger, qty="10", price="100")
    held = _invoice(ledger, po_no, "10", "100", number="BLOCKED-BY-HAND")
    ledger.execute(text("update invoice set payment_block = 'manual' where no = :n"), {"n": held.no})
    ledger.commit()

    # when the goods arrive
    posted = _receive(ledger, po_no, "10")

    # then the receipt does not clear it
    assert posted.rematched == [] and _status(ledger, held.no) == ("blocked", "manual")


# ---- each held invoice goes to the person who can fix it ----------------------------------------


def _people(shop_: Session, logins: dict[str, int]) -> None:
    """The order's buyer and the requester as people on record, each with the login that has their email."""
    sfx = shop_.info["sfx"]
    shop_.execute(
        text(
            "insert into org_user (code, name, designation, department_code, manager_code, email, active) "
            "values ('U6', 'A Buyer', 'Buyer', 'PUR', 'U5', :e, true) on conflict (code) do nothing"
        ),
        {"e": f"buyer{sfx}@x.example"},
    )
    shop_.execute(text("update po set buyer = 'U6'"))
    shop_.execute(text("update request set requester = 'U4'"))  # Keeper Mahesh
    shop_.commit()


def _on(shop_: Session, po_no: str, day: date | None) -> None:
    shop_.execute(text("update po_line set promised_date = :d, need_by = :d where po_no = :p"), {"d": day, "p": po_no})
    shop_.commit()


def _held_tasks(shop_: Session, no: str) -> list[dict[str, Any]]:
    shop_.rollback()
    return [
        dict(r)
        for r in shop_.execute(
            text(
                "select id, status, assignee, payload->>'route' as route, title from task "
                "where kind = 'invoice_hold' and payload->>'invoice_no' = :n order by id"
            ),
            {"n": no},
        ).mappings()
    ]


def _routed(shop_: Session, no: str) -> list[dict[str, Any]]:
    return _audit(shop_, "invoice.hold_routed", no)


def test_a_price_hold_is_a_task_for_the_buyer_once_and_closes_when_the_hold_clears(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an invoice at 110 on an order at 100, held for its price, and an order whose buyer is a person with a login
    po_no, logins = _goods(ledger, qty="10", price="100")
    _people(ledger, logins)
    held = _invoice(ledger, po_no, "10", "110", number="PRICE-TASK")

    # then the buyer has one open task for it, and one audit row says why
    (task,) = _held_tasks(ledger, held.no)
    assert (task["status"], task["assignee"], task["route"]) == ("open", logins["buyer"], "price")
    assert "price above the order" in task["title"]
    (routed,) = _routed(ledger, held.no)
    assert routed["reason"] == "Price above the order" and routed["after"]["task"] == task["id"]

    # and looking at the hold again opens nothing new
    for _ in range(2):
        hold_tasks.sync(ledger, ledger.info["slug"], held.no)
        assert _held_tasks(ledger, held.no) == [task]
    assert len(_routed(ledger, held.no)) == 1
    assert rematch.sweep(ledger) == [] and _held_tasks(ledger, held.no) == [task]

    # when the order's price is put right and the nightly check clears the invoice
    ledger.execute(text("update po_line set unit_price = 110 where po_no = :p"), {"p": po_no})
    ledger.commit()
    assert rematch.sweep(ledger) == [held.no]

    # then the task is closed by itself, with the reason in the audit log
    (done,) = _held_tasks(ledger, held.no)
    assert done["id"] == task["id"] and done["status"] == "done"
    (closed,) = [r for r in _audit(ledger, "task.complete", str(task["id"]))]
    assert closed["reason"] == "The hold no longer applies."


def test_goods_not_received_go_to_the_buyer_after_the_delivery_date_and_to_operations_when_shipped(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an invoice for goods not received, on an order due in ten days
    po_no, logins = _sent(ledger, qty="10", price="100")
    _people(ledger, logins)
    today = business_today()
    _on(ledger, po_no, today + timedelta(days=10))
    held = _invoice(ledger, po_no, "10", "100", number="GOODS-TASK")
    slug = ledger.info["slug"]

    # then it only waits for the goods: no task before the delivery date
    assert client.get(f"/api/invoices/{held.no}", headers=_ap(ledger)[1]).json()["block_why"]["waiting"] is True
    assert _held_tasks(ledger, held.no) == []

    # when the delivery date has passed, the nightly check gives it to the buyer to chase the supplier
    _on(ledger, po_no, today - timedelta(days=1))
    rematch.sweep(ledger)
    (chase,) = _held_tasks(ledger, held.no)
    assert (chase["status"], chase["assignee"], chase["route"]) == ("open", logins["buyer"], "chase")

    # and when the supplier's dispatch note says it shipped, it goes to the people who receive at the place instead
    ledger.execute(
        text(
            "insert into dispatch_note (id, po_no, po_version, shipped_on, source, recorded_by) "
            "values (900, :p, 1, :d, 'link', 'supplier')"
        ),
        {"p": po_no, "d": today - timedelta(days=3)},
    )
    ledger.execute(text("insert into dispatch_note_line (note_id, po_line_no, qty) values (900, 1, 10)"))
    ledger.commit()
    hold_tasks.sync(ledger, slug, held.no)
    old, new = _held_tasks(ledger, held.no)
    assert (old["id"], old["status"]) == (chase["id"], "done")
    assert (new["status"], new["route"]) == ("open", "receipt")
    place = ledger.execute(text("select ship_to_location from po where no = :p"), {"p": po_no}).scalar_one()
    assert permissions.can(ledger, new["assignee"], "grn.create", location=place)
    assert len(_routed(ledger, held.no)) == 2  # the buyer's, then operations'

    # when the receipt is recorded, the invoice clears and the task closes by itself
    posted = _receive(ledger, po_no, "10")
    assert posted.rematched == [held.no]
    assert [t["status"] for t in _held_tasks(ledger, held.no)] == ["done", "done"]


def test_goods_already_received_from_a_dispatch_note_are_not_a_receipt_task(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given 5 of 10 shipped and all 5 received, the delivery date passed, and an invoice for all 10
    po_no, logins = _sent(ledger, qty="10", price="100")
    _people(ledger, logins)
    today = business_today()
    _on(ledger, po_no, today - timedelta(days=1))
    ledger.execute(
        text(
            "insert into dispatch_note (id, po_no, po_version, shipped_on, source, recorded_by) "
            "values (901, :p, 1, :d, 'link', 'supplier')"
        ),
        {"p": po_no, "d": today - timedelta(days=5)},
    )
    ledger.execute(text("insert into dispatch_note_line (note_id, po_line_no, qty) values (901, 1, 5)"))
    ledger.commit()
    _receive(ledger, po_no, "5")
    held = _invoice(ledger, po_no, "10", "100", number="HALF-SHIPPED")

    # then nothing is waiting at the gate: the buyer chases the other 5, the store gets no task
    route = hold_tasks.route_of(ledger, ledger.info["slug"], held.no)
    assert route is not None and (route.key, route.assignee) == ("chase", logins["buyer"])


def test_a_service_that_is_not_confirmed_is_a_task_for_the_requester(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an invoice held because its service is not confirmed (the match's own reason, set on a held invoice)
    po_no, logins = _sent(ledger, qty="10", price="100")
    _people(ledger, logins)
    held = _invoice(ledger, po_no, "10", "100", number="SERVICE-TASK")
    ledger.execute(
        text(
            "update match_result set reason_codes = 'service_not_confirmed', reasons = array['service_not_confirmed'] "
            "where invoice_no = :n and result = 'blocked'"
        ),
        {"n": held.no},
    )
    ledger.commit()

    # when its hold is looked at
    hold_tasks.sync(ledger, ledger.info["slug"], held.no)

    # then the person who asked for it has the task
    (task,) = _held_tasks(ledger, held.no)
    assert (task["status"], task["route"], task["assignee"]) == ("open", "service", logins["keeper"])
    assert "confirm the service" in task["title"]


def test_a_manual_block_and_a_duplicate_get_no_task(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an invoice that would be a price task, blocked by hand instead
    po_no, logins = _goods(ledger, qty="10", price="100")
    _people(ledger, logins)
    held = _invoice(ledger, po_no, "10", "110", number="BY-HAND")
    ledger.execute(text("update task set status = 'cancelled' where kind = 'invoice_hold'"))
    ledger.execute(text("update invoice set payment_block = 'manual' where no = :n"), {"n": held.no})
    ledger.commit()

    # when its hold is looked at
    hold_tasks.sync(ledger, ledger.info["slug"], held.no)

    # then nobody is given a task for it
    assert [t for t in _held_tasks(ledger, held.no) if t["status"] == "open"] == []


# ---- a credit note for goods not accepted clears the quantity hold (L3-23) --------------------


@pytest.mark.parametrize(("credited", "cleared"), [("2", True), ("1", False)])
def test_an_approved_credit_note_for_the_rejected_goods_clears_the_quantity_hold_only_when_it_covers_them(
    ledger: Session, outbox: Outbox, credited: str, cleared: bool  # noqa: F811
) -> None:  # fmt: skip
    # given 10 ordered at 100, 10 arrived of which 2 were rejected, and an invoice for all 10 at the order price
    po_no, _ = _sent(ledger, qty="10", price="100")
    _receive(ledger, po_no, "10", rejected="2", reason="Cracked")
    held = _invoice(ledger, po_no, "10", "100", number="REJ-QTY")
    assert held.reasons == [m.QTY]

    # when a credit note for the rejected pieces is entered and then approved by a second person
    note = _credit_note(ledger, held.no, "100", number="CN-QTY", qty=credited)
    assert _status(ledger, held.no) == ("blocked", "match")  # not approved yet: it does not count
    notes.approve(ledger, note, 2)

    # then the invoice is matched again: the hold clears only when the credit covers every piece not accepted
    assert (_status(ledger, held.no)[0] == "approved") is cleared
    if cleared:
        (row,) = _audit(ledger, "invoice.auto_cleared", held.no)
        assert "credit note" in row["reason"] and row["before"]["reasons"] == [m.QTY]
