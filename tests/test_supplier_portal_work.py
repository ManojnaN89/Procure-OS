"""What waits for a supplier on its portal: one set of counts, RFQ and order states, declining a request, and what
another supplier can never see."""

from datetime import date, timedelta

from sqlalchemy import text
from test_supplier_portal import PATH, START, _invite, _login, client
from test_supplier_portal import (
    portal_world as portal_world,  # noqa: PLC0414 - expose pytest fixture
)
from test_supplier_portal_dashboard import _get, _order

from p2p.formulas import portal_work as states
from p2p.formulas.calendar import BusinessCalendar
from p2p.platform import outbox

WORK_KEYS = {
    "type", "doc", "ref", "item", "qty", "uom", "value", "due", "late_days", "late_words", "sort", "days_left", "from_name",
}  # fmt: skip


# What each list may carry for a supplier: its own records and the words around them, never an internal field.
RFQ_KEYS = {
    "id", "no", "revision", "status", "quote_cutoff_at", "lines", "state", "tab", "quote_by", "days_left", "declined",
    "received_at", "quoted_at", "po_no", "buyer",
}  # fmt: skip
ORDER_KEYS = {
    "id", "no", "version", "status", "answer_status", "lines", "pdf_url", "total", "taxable", "gst", "charges",
    "deliver_to", "payment_terms", "buyer", "buyer_phone", "contract", "dispatched", "dispatched_on", "expected_on",
    "delivery_terms", "sent_at", "answered_at", "can_dispatch", "state", "confirm_late_days", "due_on", "late_days",
}  # fmt: skip
PAYMENT_KEYS = {
    "id", "invoice_no", "status", "invoice_date", "gross_amount", "tds_deducted", "currency", "net_paid", "due_date",
    "paid_date", "payments", "holds", "orders", "discount", "tab", "lines", "msme_deadline", "short",
}  # fmt: skip
INVOICE_LINE_KEYS = {"line_no", "item", "invoiced", "uom", "received", "difference", "amount"}
MESSAGE_KEYS = {"id", "subject", "sent_at", "linked_type", "linked_id", "attachment_count", "unread", "from_name"}


def _plant(db):
    db.execute(text("insert into location (code, name) values ('PORTAL-PLANT', 'Fixture plant')"))


def _accept(db, no):
    db.execute(text("update po_version set acknowledged_at = :t where po_no = :n"), {"t": START, "n": no})
    db.commit()


def _quote(db, rfq, supplier, no):
    db.execute(
        text(
            "insert into quote (no, rfq_no, supplier_code, revision, received_at, received_on, channel) "
            "values (:no, :r, :s, 1, :t, :d, 'portal')"
        ),
        {"no": no, "r": rfq, "s": supplier, "t": START, "d": START.date()},
    )
    db.commit()


def test_every_count_comes_from_one_list_and_none_is_cut_short(portal_world):
    # Given a supplier with nine accepted orders still to ship and an order to confirm
    make, _, sent = portal_world
    company = make()
    _plant(company.db)
    headers = _login(company, sent)
    for number in range(9):
        _order(company.db, f"PO-S{number}", "A")
        _accept(company.db, f"PO-S{number}")
    _order(company.db, "PO-NEW", "A")
    company.db.commit()

    # When it opens its work list and its orders list
    work = _get("/work", headers)
    listed = _get("/orders", headers)["items"]

    # Then the badge, the rows and the order states all say the same ten, not seven
    assert work["counts"]["orders"] == 10 == len([row for row in work["items"] if row["type"] in ("ship", "confirm")])
    assert sorted(row["state"] for row in listed).count("to_ship") == 9
    assert [row["state"] for row in listed if row["no"] == "PO-NEW"] == ["to_confirm"]
    assert work["counts"]["total"] == len(work["items"]) == 10


def test_an_order_part_received_still_waits_for_what_is_left(portal_world):
    # Given an accepted order of ten of which the store has received four
    make, _, sent = portal_world
    company = make()
    _plant(company.db)
    headers = _login(company, sent)
    _order(company.db, "PO-SOME", "A")
    _accept(company.db, "PO-SOME")

    # When the supplier lists its orders
    row = _get("/orders", headers)["items"][0]

    # Then the line says six are left and the order is still to ship
    assert row["lines"][0]["left"] == "6.0000"
    assert row["state"] == "to_ship"
    assert row["due_on"] == "2026-11-06"


def test_days_late_count_working_days_only_and_are_zero_on_the_due_day():
    # Given a calendar with a weekend and one holiday (Monday 9 Nov 2026)
    calendar = BusinessCalendar.of([date(2026, 11, 9)])
    friday = date(2026, 11, 6)

    # Then the due day and the days before it are not late, and weekends and the holiday are skipped
    assert states.late_working_days(friday, friday, calendar) == 0
    assert states.late_working_days(date(2026, 11, 7), friday, calendar) == 0
    assert states.late_working_days(friday, date(2026, 11, 7), calendar) == 0  # Saturday: no working day has passed
    assert states.late_working_days(friday, date(2026, 11, 10), calendar) == 1  # Tuesday: the holiday Monday is skipped
    assert states.late_working_days(friday, date(2026, 11, 13), calendar) == 4
    assert states.late_working_days(None, friday, calendar) == 0
    assert states.working_days_left(date(2026, 11, 10), friday, calendar) == 1


def test_order_and_request_states_follow_the_supplier_s_own_records():
    from decimal import Decimal  # noqa: PLC0415

    assert states.order_state("sent", "unanswered", Decimal(5)) == states.TO_CONFIRM
    assert states.order_state("sent", "change_pending", Decimal(5)) == states.CHANGE_ASKED
    assert states.order_state("sent", "accepted", Decimal(5)) == states.TO_SHIP
    assert states.order_state("part_received", "accepted", Decimal(0)) == states.SHIPPED
    assert states.order_state("received", "accepted", Decimal(0)) == states.CLOSED
    assert states.order_state("sent", "declined", Decimal(5)) == states.CLOSED
    state = states.rfq_state
    assert state(is_open=True, declined=False, quoted=False, awarded=False, decided=False) == states.TO_QUOTE
    assert state(is_open=True, declined=False, quoted=True, awarded=False, decided=False) == states.QUOTED
    assert state(is_open=False, declined=False, quoted=True, awarded=False, decided=True) == states.NOT_AWARDED
    assert state(is_open=False, declined=False, quoted=True, awarded=True, decided=True) == states.AWARDED
    assert state(is_open=False, declined=False, quoted=False, awarded=False, decided=True) == states.RFQ_CLOSED
    assert state(is_open=True, declined=True, quoted=False, awarded=False, decided=False) == states.DECLINED


def test_a_quote_entered_from_email_makes_the_request_quoted_and_an_award_shows_only_the_suppliers_own_result(
    portal_world,
):
    # Given a request both suppliers were invited to, a quote from each, and an award to supplier B
    make, _, sent = portal_world
    company = make()
    a, b = _login(company, sent), _login(company, sent, "B")
    _invite(company, "RFQ-X", "A")
    company.db.execute(
        text("insert into rfq_supplier (rfq_no, supplier_code, invited_at) values ('RFQ-X', 'B', :t)"), {"t": START}
    )
    _quote(company.db, "RFQ-X", "A", "Q-A")
    _quote(company.db, "RFQ-X", "B", "Q-B")
    company.db.execute(
        text(
            "insert into award (rfq_no, rfq_line_no, supplier_code, quote_no, qty, price, status) "
            "values ('RFQ-X', 1, 'B', 'Q-B', 10, 77, 'approved')"
        )
    )
    company.db.execute(text("update rfq set status = 'awarded' where no = 'RFQ-X'"))
    company.db.commit()

    # When each supplier lists its requests
    mine = _get("/rfqs", a)["items"][0]
    winner = _get("/rfqs", b)["items"][0]

    # Then the loser sees it was not awarded without the winner's name or price, and the winner sees an award
    assert mine["state"] == "not_awarded" and mine["tab"] == "closed"
    assert winner["state"] == "awarded"
    assert "'B'" not in str(mine) and "77" not in str(mine) and "Q-B" not in str(mine)
    assert _get("/work", a)["counts"]["rfqs"] == 0


def test_declining_a_request_is_audited_repeatable_and_refused_after_a_quote(portal_world):
    # Given an open request for supplier A, one for supplier B, and a quote A already sent on a third
    make, _, sent = portal_world
    company = make()
    a, b = _login(company, sent), _login(company, sent, "B")
    _invite(company, "RFQ-1", "A")
    _invite(company, "RFQ-2", "B")
    _invite(company, "RFQ-3", "A")
    _quote(company.db, "RFQ-3", "A", "Q-3")
    revision = _get("/rfqs/RFQ-1", a)["revision"]
    path = f"{PATH}/rfqs/RFQ-1/decline"
    body = {"revision": revision, "reason": "We do not make this item"}

    # When A declines with and without a reason, and repeats the call with the same key
    blank = client.post(path, headers={**a, "Idempotency-Key": "k0"}, json={**body, "reason": "  "})
    first = client.post(path, headers={**a, "Idempotency-Key": "k1"}, json=body)
    again = client.post(path, headers={**a, "Idempotency-Key": "k1"}, json=body)
    after_quote = client.post(f"{PATH}/rfqs/RFQ-3/decline", headers={**a, "Idempotency-Key": "k2"}, json=body)
    foreign = client.post(f"{PATH}/rfqs/RFQ-2/decline", headers={**a, "Idempotency-Key": "k3"}, json=body)

    # Then a reason is needed, the decline is recorded once with its reason, a sent quote cannot be declined, and the
    # other supplier's request is out of reach
    assert blank.status_code == 422
    assert first.status_code == again.status_code == 200 and again.json() == first.json()
    assert after_quote.status_code == 409 and after_quote.json()["code"] == "quote_sent"
    assert foreign.status_code == 404
    row = company.db.execute(
        text("select declined, decline_reason from rfq_supplier where rfq_no = 'RFQ-1' and supplier_code = 'A'")
    ).one()
    assert tuple(row) == (True, "We do not make this item")
    assert (
        company.db.execute(
            text("select count(*) from audit_event where action = 'rfq.supplier_declined' and entity_id = 'RFQ-1'")
        ).scalar_one()
        == 1
    )
    assert _get("/rfqs/RFQ-1", a)["state"] == "declined"
    assert _get("/work", a)["counts"]["rfqs"] == 0
    assert _get("/work", b)["counts"]["rfqs"] == 1


def test_another_supplier_never_sees_or_reaches_this_suppliers_work(portal_world):
    # Given supplier A with an order, an open request and an invoice on hold, and supplier B with nothing
    make, _, sent = portal_world
    company = make()
    _plant(company.db)
    a, b = _login(company, sent), _login(company, sent, "B")
    _order(company.db, "PO-A", "A")
    _invite(company, "RFQ-A", "A")
    company.db.execute(
        text(
            "insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, received_on, "
            "taxable, total, status) values ('INV-A', 'A', 'SUP-A', 'K', :d, '2026-27', :d, 100, 118, 'blocked')"
        ),
        {"d": START.date()},
    )
    company.db.commit()

    # When each supplier reads its work and the other's records
    mine = _get("/work", a)
    theirs = _get("/work", b)
    held = _get("/payments", a)["items"][0]

    # Then B sees nothing of A's, each row carries only the fields meant for a supplier, and B cannot open A's records
    assert theirs["counts"] == {"rfqs": 0, "orders": 0, "payments": 0, "messages": 0, "total": 0}
    assert theirs["items"] == [] and theirs["buyers"] == []
    assert mine["counts"]["total"] == 3
    assert all(set(row) <= WORK_KEYS for row in mine["items"])
    assert all(set(row) <= RFQ_KEYS for row in _get("/rfqs", a)["items"])
    assert all(set(row) <= ORDER_KEYS for row in _get("/orders", a)["items"])
    assert all(set(row) <= PAYMENT_KEYS for row in _get("/payments", a)["items"])
    assert all(set(line) <= INVOICE_LINE_KEYS for row in _get("/payments", a)["items"] for line in row["lines"])
    assert held["tab"] == "on_hold" and held["status"] == "on_hold"
    for path in ("/rfqs/RFQ-A", "/orders/PO-A", "/rfqs/RFQ-A/pdf"):
        assert client.get(PATH + path, headers=b).status_code == 404, path
    assert client.get(PATH + "/payments", headers=b).json()["items"] == []
    summary = client.get(PATH + "/payments/summary", headers=b).json()
    assert summary["held"] == {"amount": "0.00", "count": 0}


def test_messages_list_only_what_a_person_wrote_and_marks_it_unread_until_opened(portal_world):
    # Given a purchase order mail written by a buyer, an automatic order mail and a sign-in code
    make, _, sent = portal_world
    company = make()
    headers = _login(company, sent)

    def send(subject, person):
        wire = outbox.queue_email(
            company.db,
            to="shop@supplier.example",
            subject=subject,
            body="Hello",
            linked_type="po",
            linked_ref="PO-1",
            supplier_code="A",
        )
        company.db.commit()
        assert outbox.deliver(company.db, wire, now=START + timedelta(minutes=1)) == "sent"
        if person:
            company.db.execute(
                text(
                    "insert into audit_event (actor_type, actor_id, action, entity, entity_id, after) "
                    "values ('user', :u, 'po.message_sent', 'po', 'PO-1', cast(:a as jsonb))"
                ),
                {"u": f"user:{company.buyer}", "a": f'{{"message": "{wire}"}}'},
            )
            company.db.commit()

    send("Order PO-1", person=False)
    send("When can you dispatch?", person=True)

    # When the supplier opens Messages and the work list
    listed = _get("/messages", headers)["items"]
    work = _get("/work", headers)

    # Then only the person's message is listed, as unread, with who wrote it, and the work list counts it once
    assert [row["subject"] for row in listed] == ["When can you dispatch?"]
    assert listed[0]["unread"] is True and listed[0]["from_name"]
    assert all(set(row) <= MESSAGE_KEYS for row in listed)
    searched = client.post(f"{PATH}/messages/search", headers=headers, json={"q": "dispatch"}).json()["items"]
    assert [row["subject"] for row in searched] == ["When can you dispatch?"]  # search is limited to the same messages
    assert work["counts"]["messages"] == 1 and [r["type"] for r in work["items"]] == ["message"]
    assert client.post(f"{PATH}/messages/{listed[0]['id']}/read", headers=headers).status_code == 204
    assert _get("/work", headers)["counts"]["messages"] == 0
