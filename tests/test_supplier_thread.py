"""The supplier email thread of an order and of a quotation request: what we sent and what the supplier wrote, what the
system understood, the reply a buyer sends into it (mailed, linked to the document, audited), the permission it needs,
and that another company never reads it."""

import uuid
from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _headers, _logins, _sent_rfq, shop  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures
from test_supplier_agent import _handle, _placed, _reading

from p2p.main import app
from p2p.platform import audit, doc_messages, sod, tenants, users
from p2p.platform.mailbox import IncomingMail
from p2p.platform.sod import Actor

client = TestClient(app)
SELLER = "Contact S1 <s1@supplier.example>"


def _as(shop: Session, role: str) -> dict[str, str]:
    """Headers of the company's one person with this role (the order helpers have already made them)."""
    user = shop.execute(text("select user_id from user_profile where role = :r order by user_id"), {"r": role}).scalar()
    return _headers(shop.info["slug"], int(user), role)


def _buyer(shop: Session) -> dict[str, str]:
    return _as(shop, "Buyer")


def _thread(shop: Session, po_no: str, headers: dict[str, str]) -> dict:
    reply = client.get(f"/api/purchase-orders/{po_no}/messages", headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.json()["suppliers"][0]


def test_the_order_thread_lists_what_we_sent_and_hides_the_suppliers_signed_link(shop: Session, outbox: Outbox) -> None:
    # Given an order sent to its supplier and a reminder whose mail carries the supplier's one-time link
    po_no = _placed(shop, promised=None)
    buyer = _buyer(shop)
    assert client.post(f"/api/purchase-orders/{po_no}/remind", json={"kind": "order"}, headers=buyer).status_code == 200
    assert "/supplier/" in outbox.sent[-1]["body"]

    # When the buyer opens the thread
    supplier = _thread(shop, po_no, buyer)

    # Then both mails are there, the reminder is automated or the buyer's, and no link that acts as the supplier shows
    assert supplier["code"] == "S1" and supplier["count"] == 2
    order, reminder = supplier["messages"]
    assert order["direction"] == reminder["direction"] == "out" and po_no in order["subject"]
    assert reminder["sender"] == "A Buyer"
    assert "/supplier/" not in reminder["body"] and doc_messages.SECURE_LINK in reminder["body"]


def test_only_links_with_a_long_token_are_hidden_and_plain_addresses_stay() -> None:
    body = "Open https://app.example/supplier/" + "x" * 40 + " or see https://www.example.com/about."
    shown = doc_messages.hide_links(body)
    assert doc_messages.SECURE_LINK in shown and "https://www.example.com/about." in shown and "x" * 40 not in shown


def test_a_supplier_reply_shows_what_the_system_understood_and_counts_as_waiting(shop: Session, outbox: Outbox) -> None:
    # Given an order and a supplier mail asking for a later date, read by the supplier agent
    po_no = _placed(shop)
    _handle(
        shop, po_no, "We can deliver only by 26 Nov 2026.", _reading("date_change", new_date=date(2026, 11, 26)),
        sender=SELLER,
    )  # fmt: skip

    # When the buyer opens the thread
    supplier = _thread(shop, po_no, _buyer(shop))

    # Then the reply is in it with the one-line understanding, and it waits for an answer
    reply = supplier["messages"][-1]
    assert reply["direction"] == "in" and reply["sender"] == "Contact S1"
    assert reply["understood"].startswith("Understood: a new delivery date")
    assert supplier["unanswered"] == 1


def test_a_buyers_reply_is_mailed_linked_to_the_order_audited_and_answers_the_waiting_mail(
    shop: Session, outbox: Outbox
) -> None:
    # Given an order with a supplier mail waiting
    po_no = _placed(shop)
    _handle(shop, po_no, "Please confirm the date.", _reading("question"), sender=SELLER)
    outbox.sent.clear()
    buyer = _buyer(shop)

    # When the buyer replies
    reply = client.post(f"/api/purchase-orders/{po_no}/messages", json={"body": "26 Nov is fine."}, headers=buyer)

    # Then the supplier's contact got it, its replies thread back to the order, and an audit row names the buyer
    assert reply.status_code == 201, reply.text
    assert [m["to"] for m in outbox.sent] == ["s1@supplier.example"]
    assert "26 Nov is fine." in outbox.sent[0]["body"]
    assert outbox.sent[0]["subject"].startswith("Re:")
    row = shop.execute(
        text("select actor_id, after->>'message' from audit_event where action = 'po.message_sent' and entity_id = :n"),
        {"n": po_no},
    ).one()
    assert (
        row[0] == str(shop.execute(text("select user_id from user_profile where role = 'Buyer'")).scalar_one())
        and row[1] == reply.json()["message"]
    )
    linked = shop.execute(
        text("select linked_type, linked_id, reply_to from email_message where message_id = :m"),
        {"m": reply.json()["message"]},
    ).one()
    assert linked[:2] == ("po", po_no) and linked[2].startswith(f"po+{po_no}")
    # and the thread now names the buyer as its sender and no mail waits
    supplier = _thread(shop, po_no, buyer)
    assert supplier["messages"][-1]["sender"] == "A Buyer" and supplier["unanswered"] == 0


def test_an_empty_reply_is_refused_and_nothing_is_mailed(shop: Session, outbox: Outbox) -> None:
    po_no = _placed(shop)
    outbox.sent.clear()

    reply = client.post(f"/api/purchase-orders/{po_no}/messages", json={"body": "   "}, headers=_buyer(shop))

    assert reply.status_code == 422 and outbox.sent == []


def test_a_role_without_the_send_permission_can_neither_read_nor_reply(shop: Session, outbox: Outbox) -> None:
    # Given an order and a store person, who may not send orders
    po_no = _placed(shop)
    store = _as(shop, "Store")
    outbox.sent.clear()

    # When they try both
    read = client.get(f"/api/purchase-orders/{po_no}/messages", headers=store)
    write = client.post(f"/api/purchase-orders/{po_no}/messages", json={"body": "Hello"}, headers=store)

    # Then both are refused, nothing is mailed, and no audit row exists
    assert read.status_code == write.status_code == 403
    assert outbox.sent == []
    assert shop.execute(text("select count(*) from audit_event where action = 'po.message_sent'")).scalar_one() == 0


def test_mail_for_other_people_linked_to_the_order_is_not_in_the_suppliers_thread(
    shop: Session, outbox: Outbox
) -> None:
    # Given a notice to a colleague linked to the same order
    po_no = _placed(shop)
    shop.execute(
        text(
            "insert into email_message (message_id, direction, from_addr, to_addr, subject, body_text, linked_type, "
            "linked_id, status, queued_at) values (:m, 'out', 'a@x.example', 'store@x.example', 'Goods due', "
            "'Store notice', 'po', :n, 'sent', now())"
        ),
        {"m": f"<{uuid.uuid4().hex}@x>", "n": po_no},
    )
    shop.commit()

    # When the buyer reads the supplier's thread
    supplier = _thread(shop, po_no, _buyer(shop))

    # Then the notice is not in it
    assert all(m["subject"] != "Goods due" for m in supplier["messages"])


def test_another_company_gets_not_found_for_this_orders_thread(shop: Session, outbox: Outbox) -> None:
    # Given an order in one company and a buyer of another
    po_no = _placed(shop)
    slug = "w" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        other = users.create_user(slug, f"buyer-{slug}@x.example", PASSWORD, "Buyer", "Buyer")
        headers = _headers(slug, other, "Buyer")

        # When that buyer guesses the number
        read = client.get(f"/api/purchase-orders/{po_no}/messages", headers=headers)
        write = client.post(f"/api/purchase-orders/{po_no}/messages", json={"body": "Hello"}, headers=headers)

        # Then neither the thread nor a reply exists for them
        assert read.status_code == write.status_code == 404
    finally:
        tenants.drop_tenant(slug)


def test_the_rfq_thread_has_one_thread_per_invited_supplier_and_a_reply_needs_the_supplier_named(
    shop: Session, outbox: Outbox
) -> None:
    # Given a quotation request sent to its suppliers, and one supplier's reply
    _, rfq = _sent_rfq(shop, outbox)
    incoming = IncomingMail(
        message_id=f"<{uuid.uuid4().hex}@supplier>", in_reply_to=None, references=[], from_addr=SELLER,
        to_addrs=[f"rfq+{rfq}@cbcpl.example"], subject="Our quote", body="Quote attached.",
        sent_at=None, attachments=[], raw=b"raw",
    )  # type: ignore[arg-type]  # fmt: skip
    from p2p.platform import emails

    assert emails.ingest(shop, shop.info["slug"], incoming) is not None
    buyer = _buyer(shop)

    # When the buyer reads the thread
    body = client.get(f"/api/rfqs/{rfq}/messages", headers=buyer).json()

    # Then every invited supplier has its own thread, with what we sent each and the one reply in the right one
    codes = [s["code"] for s in body["suppliers"]]
    assert len(codes) == len(set(codes)) >= 2
    by_code = {s["code"]: s for s in body["suppliers"]}
    assert all(any(m["direction"] == "out" for m in s["messages"]) for s in by_code.values())
    assert [m["subject"] for m in by_code["S1"]["messages"] if m["direction"] == "in"] == ["Our quote"]
    assert by_code["S1"]["unanswered"] == 1
    assert not any(m["direction"] == "in" for code, s in by_code.items() if code != "S1" for m in s["messages"])

    # And a reply without naming the supplier is refused, with it the supplier gets it and the audit row says rfq
    outbox.sent.clear()
    assert client.post(f"/api/rfqs/{rfq}/messages", json={"body": "Thanks"}, headers=buyer).status_code == 422
    done = client.post(f"/api/rfqs/{rfq}/messages", json={"body": "Thanks", "supplier": "S1"}, headers=buyer)
    assert done.status_code == 201, done.text
    assert [m["to"] for m in outbox.sent] == ["s1@supplier.example"]
    assert shop.execute(text("select count(*) from audit_event where action = 'rfq.message_sent'")).scalar_one() == 1


def test_a_role_without_rfq_send_cannot_reply_on_a_quotation_request(shop: Session, outbox: Outbox) -> None:
    _, rfq = _sent_rfq(shop, outbox)
    _logins(shop)
    store = _as(shop, "Store")

    reply = client.post(f"/api/rfqs/{rfq}/messages", json={"body": "Hi", "supplier": "S1"}, headers=store)

    assert reply.status_code == 403


def test_an_order_autopilot_sent_is_an_automated_action_even_if_a_person_is_named_on_the_delivery_attempt(
    shop: Session, outbox: Outbox
) -> None:
    # Given a mail of the order that Autopilot issued, and a delivery-attempt row that names a buyer
    po_no = _placed(shop)
    buyer = int(shop.execute(text("select user_id from user_profile where role = 'Buyer'")).scalar_one())
    shop.execute(
        text(
            "insert into email_message (message_id, direction, from_addr, to_addr, subject, body_text, linked_type, "
            "linked_id, status, queued_at, job_kind, po_version) values ('<auto@x>', 'out', 'a@x.example', "
            "'s1@supplier.example', 'Purchase order again', 'Order', 'po', :n, 'sent', now(), 'po_dispatch', 9)"
        ),
        {"n": po_no},
    )
    audit.record(shop, Actor("service", "autopilot"), "po.send", "po", po_no, after={"version": 9})
    audit.record(shop, sod.user(buyer), "po.send_attempt_succeeded", "po", po_no, after={"message_id": "<auto@x>"})
    shop.commit()

    # When the buyer opens the thread
    sent = next(m for m in _thread(shop, po_no, _buyer(shop))["messages"] if m["subject"] == "Purchase order again")

    # Then the sender is the automated action, as the History says, not the buyer
    assert (sent["sender"], sent["automated"]) == (doc_messages.AUTOMATED, True)


def test_the_invitations_of_a_quotation_request_are_from_whoever_confirmed_sending_it(
    shop: Session, outbox: Outbox
) -> None:
    # Given a sent quotation request that a buyer confirmed
    _, rfq = _sent_rfq(shop, outbox)
    buyer = (
        int(shop.execute(text("select user_id from user_profile where role = 'Buyer'")).scalar_one())
        if (shop.execute(text("select count(*) from user_profile where role = 'Buyer'")).scalar_one())
        else int(_logins(shop)["buyer"])
    )
    shop.execute(
        text("update rfq set confirmed_by = :u, confirmed_via = 'proposal' where no = :r"), {"u": buyer, "r": rfq}
    )
    shop.commit()

    # When the buyer reads the thread
    body = client.get(f"/api/rfqs/{rfq}/messages", headers=_buyer(shop)).json()

    # Then every invitation names that buyer, not an automated action
    senders = {m["sender"] for s in body["suppliers"] for m in s["messages"] if m["direction"] == "out"}
    named = shop.execute(text("select display_name from user_profile where user_id = :u"), {"u": buyer}).scalar_one()
    assert senders == {named}
