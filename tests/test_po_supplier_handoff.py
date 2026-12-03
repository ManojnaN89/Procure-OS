"""The emailed order opens a scoped portal session. An answer is final until the buyer reopens it."""

# ruff: noqa: F811 - imported pytest fixtures

from datetime import date, timedelta

import pytest
from confirmation_support import audits, count, link_of, send_p, token_in
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from supplier_answer_support import acceptance_for, code_from
from test_orders import _headers, shop  # noqa: F401 - fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import business_today, pin_today
from p2p.main import app
from p2p.orders import supplier_links
from p2p.suppliers import scoring

client = TestClient(app)
PORTAL = "/api/supplier-portal"
LOGIN = f"{PORTAL}/auth/order-link"


def _login(token: str, outbox: Outbox) -> dict[str, str]:
    sent = client.post(f"{LOGIN}/code", json={"token": token})
    assert sent.status_code == 202, sent.text
    verified = client.post(f"{LOGIN}/verify", json={"token": token, "code": code_from(outbox.sent)})
    assert verified.status_code == 200, verified.text
    return {"Authorization": f"Bearer {verified.json()['token']}", "Idempotency-Key": "answer"}


@pytest.mark.parametrize(
    ("kind", "changes", "status", "words"),
    [
        ("accept", [], "accepted", "Accepted"),
        ("decline", [], "declined", "Declined"),
        (
            "change",
            [{"line_no": 1, "field": "delivery_on", "value": "2026-12-15"}],
            "change_pending",
            "Asked for a change",
        ),
    ],
)
def test_email_code_opens_only_its_order_then_leaves_one_answer_and_a_receipt(
    shop: Session, outbox: Outbox, kind: str, changes: list[dict[str, object]], status: str, words: str,
) -> None:  # fmt: skip
    # Given the emailed link and a supplier contact without a full portal account.
    po_no, people, token = send_p(shop, outbox)
    url = f"/supplier/{token}"
    order = f"{PORTAL}/orders/{po_no}"
    buyer = _headers(shop.info["slug"], people["buyer"], "Buyer")
    page = client.get(url, follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"] == f"/portal.html#/order-link/{token}"
    assert client.get(order).status_code == 401
    before = client.get("/api/supplier-order-stages", headers=buyer).json()[po_no]
    assert before["sent_at"] and before["kind"] is None

    # When the recipient signs in and records an answer.
    headers = _login(token, outbox)
    offered = client.get(order, headers=headers)
    assert offered.status_code == 200 and offered.json()["order_link_only"] and offered.json()["version"] == 1
    assert client.get(offered.json()["pdf_url"], headers=headers).status_code == 200
    assert client.get(f"{PORTAL}/orders/OTHER-ORDER", headers=headers).status_code == 404
    assert client.get(f"{PORTAL}/dashboard", headers=headers).status_code == 404
    body = {"po_version": 1, "answer": kind, "changes": changes, "reason": "Supplier's reason"}
    if kind == "accept":
        body["acceptance"] = acceptance_for(shop, po_no)
    first = client.post(f"{order}/answer", headers=headers, json=body)
    assert first.status_code == 200 and first.json()["status"] == status, first.text

    # Then the same submission is safe to retry, another answer is refused, and both viewers see the recorded stage.
    assert client.post(f"{order}/answer", headers=headers, json=body).json() == first.json()
    other = {**body, "answer": "decline" if kind == "accept" else "accept", "changes": []}
    other.pop("acceptance", None)
    if other["answer"] == "accept":
        other["acceptance"] = acceptance_for(shop, po_no)
    another = client.post(f"{order}/answer", headers={**headers, "Idempotency-Key": "another"}, json=other)
    assert another.status_code == 409
    assert len(audits(shop, "po.supplier_answer")) == 1
    receipt = client.get(order, headers=headers).json()["answer_receipt"]
    assert receipt["kind"] == kind and receipt["at"]
    reopened_link = client.get(url)
    assert reopened_link.status_code == 409 and "Already " in reopened_link.text and words.lower() in reopened_link.text
    assert f"/portal.html#/order-link/{token}/view" in reopened_link.text
    assert "brandmark" in reopened_link.text and "portal.css" in reopened_link.text
    assert client.post(f"{LOGIN}/code", json={"token": token}).status_code == 409
    if kind == "accept":
        assert client.post(f"{LOGIN}/code", json={"token": token, "view": True}).status_code == 202
        verified = client.post(
            f"{LOGIN}/verify",
            json={"token": token, "view": True, "code": code_from(outbox.sent)},
        )
        assert verified.status_code == 200, verified.text
        view_headers = {"Authorization": f"Bearer {verified.json()['token']}", "Idempotency-Key": "view"}
        viewed = client.get(order, params={"view": True}, headers=view_headers).json()
        assert viewed["read_only"] and viewed["lines"] and viewed["answer_receipt"]["kind"] == "accept"
        assert client.post(f"{order}/answer", headers=view_headers, json=body).status_code == 403
        assert client.get(f"{PORTAL}/orders/OTHER-ORDER", headers=view_headers).status_code == 404
    stage = client.get("/api/supplier-order-stages", params={"order": po_no}, headers=buyer).json()[po_no]
    assert stage["kind"] == kind and stage["answered_at"] and stage["reason"] == "Supplier's reason"


def test_bad_change_date_renders_the_entered_values_on_the_link_page(shop: Session, outbox: Outbox) -> None:
    # Given a supplier answering the emailed link.
    _, _, token = send_p(shop, outbox)
    path = f"/supplier/{token}"
    assert client.post(path + "/code").status_code == 200

    # When a requested delivery date contains a typo.
    failed = client.post(
        path,
        data={
            "action": "change",
            "date_1": "2026-12-O9",
            "qty_1": "2",
            "price_1": "125.75",
            "reason": "Parts & packing",
            "code": code_from(outbox.sent),
        },
    )

    # Then the change stays open with the typed values and nothing is recorded.
    assert failed.status_code == 409, failed.text
    assert "id=change open" in failed.text
    assert all(f"value='{value}'" in failed.text for value in ("2026-12-O9", "2", "125.75"))
    assert "Parts &amp; packing</textarea>" in failed.text
    assert count(shop, "select count(*) from supplier_link where used_at is not null") == 0


def test_forwarded_link_and_other_contact_cannot_open_the_order_session(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _, token = send_p(shop, outbox)
    shop.execute(
        text("""
        insert into supplier_contact (supplier_code, name, email, is_primary)
        values ('S1', 'Other contact', 'other@supplier.example', false)
    """)
    )
    shop.commit()
    outbox.sent.clear()
    assert client.get(f"/supplier/{token}", follow_redirects=False).status_code == 303
    asked = client.post(f"{LOGIN}/code", json={"token": token, "email": "other@supplier.example"})
    assert asked.status_code == 202 and asked.json()["sent_to"] == "s****@supplier.example"
    assert [mail["to"] for mail in outbox.sent] == ["s1@supplier.example"]
    code = code_from(outbox.sent)
    wrong = "111111" if code == "000000" else "000000"
    assert client.post(f"{LOGIN}/verify", json={"token": token, "code": wrong}).status_code == 409
    assert client.get(f"{PORTAL}/orders/{po_no}").status_code == 401
    assert audits(shop, "supplier_portal.order_login") == []


def test_expired_order_link_cannot_send_a_code_or_open_a_session(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    _, _, token = send_p(shop, outbox)
    shop.execute(
        text("update supplier_link set expires_at = now() - interval '1 second' where id = :id"),
        {"id": link_of(token).id},
    )
    shop.commit()
    outbox.sent.clear()
    page = client.get(f"/supplier/{token}")
    assert page.status_code == 409 and "expired" in page.text
    assert client.post(f"{LOGIN}/code", json={"token": token}).status_code == 409
    assert client.post(f"{LOGIN}/verify", json={"token": token, "code": "123456"}).status_code == 409
    assert outbox.sent == []


def test_portal_code_resend_gap_and_window_follow_the_policy(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    _, _, token = send_p(shop, outbox)
    outbox.sent.clear()
    body = {"token": token}
    assert client.post(f"{LOGIN}/code", json=body).status_code == 202
    resend = client.post(f"{LOGIN}/code", json=body)
    assert resend.status_code == 409 and "a moment ago" in resend.json()["detail"]
    for _ in range(2):
        shop.execute(text("update one_time_code set created_at = now() - interval '1 minute'"))
        shop.commit()
        assert client.post(f"{LOGIN}/code", json=body).status_code == 202
    blocked = client.post(f"{LOGIN}/code", json=body)
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) > 0
    assert len(outbox.sent) == 3


@pytest.mark.parametrize("kind", ["accept", "decline"])
def test_buyer_reopens_with_a_reason_and_the_used_link_stays_read_only(
    shop: Session, outbox: Outbox, kind: str
) -> None:
    po_no, people, token = send_p(shop, outbox)
    supplier = _login(token, outbox)
    answer: dict[str, object] = {"po_version": 1, "answer": kind, "reason": "Supplier selected the wrong answer"}
    if kind == "accept":
        answer["acceptance"] = acceptance_for(shop, po_no)
    answered = client.post(
        f"{PORTAL}/orders/{po_no}/answer",
        headers=supplier,
        json=answer,
    )
    assert answered.status_code == 200, answered.text
    buyer = _headers(shop.info["slug"], people["buyer"], "Buyer")
    store = _headers(shop.info["slug"], people["store"], "Store")
    path = f"/api/purchase-orders/{po_no}/reopen-answer"
    body = {"version": 1, "reason": "Supplier called to correct the answer"}
    assert client.post(path, headers=store, json=body).status_code == 403
    assert client.post(path, headers=buyer, json={**body, "reason": " "}).status_code == 422

    done = client.post(path, headers=buyer, json=body)
    assert done.status_code == 200 and done.json()["version"] == 2, done.text
    new_link = token_in(next(mail["body"] for mail in outbox.sent if "please answer again" in mail["subject"]))
    assert new_link != token and link_of(new_link).po_no == po_no
    assert client.post(path, headers=buyer, json=body).status_code == 409
    old_answer = client.get(f"/supplier/{token}")
    assert ("Already accepted on" if kind == "accept" else "Already declined on") in old_answer.text
    assert count(shop, "select count(*) from po_change where status = 'withdrawn'") == int(kind == "decline")
    assert (
        shop.execute(text("select reason from audit_event where action = 'po.supplier_answer_reopened'")).scalar_one()
        == body["reason"]
    )
    fresh = _login(new_link, outbox)
    result = client.post(
        f"{PORTAL}/orders/{po_no}/answer",
        headers=fresh,
        json={
            "po_version": 2,
            "answer": "accept",
            "acceptance": acceptance_for(shop, po_no, 2),
        },
    )
    assert result.status_code == 200 and result.json()["status"] == "accepted", result.text


@pytest.mark.parametrize(
    ("answer", "late", "outcome"),
    [("decline", False, "Declined"), ("change", False, "Change requested"), ("accept", True, "Accepted late")],
)
def test_supplier_answer_reasons_reduce_the_next_vendor_score(
    shop: Session, outbox: Outbox, answer: str, late: bool, outcome: str,
) -> None:  # fmt: skip
    po_no, _, token = send_p(shop, outbox)
    sent = business_today()
    baseline = scoring.score_supplier(shop, "S1", sent).total
    if late:
        pin_today(sent + timedelta(days=7))
    headers = _login(token, outbox)
    body = {"po_version": 1, "answer": answer, "reason": "Material unavailable"}
    if answer == "change":
        body["changes"] = [{"line_no": 1, "field": "delivery_on", "value": "2026-12-15"}]
    if answer == "accept":
        body["acceptance"] = acceptance_for(shop, po_no)
    result = client.post(f"{PORTAL}/orders/{po_no}/answer", headers=headers, json=body)
    assert result.status_code == 200, result.text

    shop.rollback()
    score = scoring.score_supplier(shop, "S1", business_today())
    assert score.total < baseline
    (issue,) = score.numbers()["answer_issues"]
    assert issue["po_no"] == po_no and issue["outcome"] == outcome and issue["reason"] == body["reason"]
    assert issue["late"] is late and issue["due_on"] == date(2026, 11, 26).isoformat()
    ranked = scoring.rank(shop, [("S1", score.price), ("S2", score.price)], business_today())
    assert [supplier.supplier_code for supplier in ranked] == ["S2", "S1"]


def test_a_shipped_order_cannot_be_reopened(shop: Session, outbox: Outbox) -> None:
    po_no, people, token = send_p(shop, outbox)
    headers = _login(token, outbox)
    result = client.post(
        f"{PORTAL}/orders/{po_no}/answer",
        headers=headers,
        json={
            "po_version": 1,
            "answer": "accept",
            "acceptance": acceptance_for(shop, po_no),
        },
    )
    assert result.status_code == 200, result.text
    dispatch_link = token_in(outbox.sent[-1]["body"])
    assert link_of(dispatch_link).purpose == "dispatch"
    assert client.post(f"/supplier/{dispatch_link}", data={"action": "dispatch", "ship_1": "1"}).status_code == 200
    buyer = _headers(shop.info["slug"], people["buyer"], "Buyer")
    refused = client.post(
        f"/api/purchase-orders/{po_no}/reopen-answer",
        headers=buyer,
        json={"version": 1, "reason": "Supplier wants to correct the answer"},
    )
    assert refused.status_code == 409
    assert audits(shop, "po.supplier_answer_reopened") == []
    assert supplier_links.read(token).po_no == po_no
