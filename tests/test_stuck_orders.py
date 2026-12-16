"""Every order that gets stuck has a way forward for a person (batch 1, lane b2): a supplier's date change on an
Autopilot-issued order, the too-few-quotes stop after the Manager agreed the award, a declined order's lines sourced
again, and the undone order that stays on the Autopilot activity page."""

import json
from datetime import date, datetime, time, timedelta

import pytest
from confirmation_support import send_p
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from supplier_answer_support import answer
from test_autopilot_activity import _log
from test_autopilot_po_release import _draft
from test_autopilot_policy import NOW
from test_orders import TODAY, _headers, _logins, _quote, _sent_rfq, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import autopilot, autopilot_activity
from p2p.formulas.calendar import IST, BusinessCalendar
from p2p.main import app
from p2p.orders import autopilot_release, confirmation, dispatch, quotes, workflow
from p2p.orders import service as ordering
from p2p.platform import exceptions, proposals, sod
from p2p.platform import outbox as delivery
from p2p.sourcing import service as sourcing

client = TestClient(app)


def _decide(shop: Session, user: int, change: int) -> dict[str, object]:
    got = client.post(
        f"/api/supplier-changes/{change}/decide",
        json={"accept": True},
        headers=_headers(shop.info["slug"], user, "Buyer"),
    )
    shop.rollback()
    assert got.status_code == 200, got.text
    return dict(got.json())


def _autopilot_sent(shop: Session, po_no: str) -> None:
    """The order was issued and sent by Autopilot (as in the overnight run): its release says so."""
    shop.execute(text("update autopilot_policy_version set enabled = true, autopilot_limit = 500000"))
    shop.execute(text("insert into gl_account (code, name) values ('AP-GL', 'Materials')"))
    shop.execute(
        text("insert into cost_centre (code, name, location_code, active) values ('AP-CC', 'Plant', 'WH-BLR', true)")
    )
    for period in ("2026-11", "2026-12"):
        shop.execute(
            text(
                "insert into budget (cost_centre_code, gl_code, period, amount, version, policy) "
                "values ('AP-CC', 'AP-GL', :p, 10000000, 1, 'block')"
            ),
            {"p": period},
        )
    shop.execute(text("update request_line set gl_code = 'AP-GL', cost_centre_code = 'AP-CC'"))
    shop.execute(text("update po_line set est_price = unit_price"))
    now = datetime.combine(date(2026, 11, 23), time(10), IST)
    shop.execute(
        text(
            "insert into autopilot_po_release (po_no, version, case_keys, basis, policy_revision, drafted_at, "
            "available_at, state) values (:n, 1, array['request:R-P'], cast(:b as jsonb), 1, :at, :at, 'sent')"
        ),
        {
            "n": po_no,
            "b": json.dumps({"comparison": [], "selected": [], "override_reason": None, "route": []}),
            "at": now,
        },
    )
    shop.commit()


def test_two_date_changes_accepted_on_an_autopilot_order_end_in_one_live_release_and_a_sent_version(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given an order Autopilot issued, and the supplier asks for later dates on two lines (both material)
    po_no, logins, token = send_p(shop, outbox)
    _autopilot_sent(shop, po_no)
    got = answer(client, outbox.sent, token, {"action": "change", "date_1": "2026-12-16", "date_3": "2026-12-23"})
    assert got.status_code == 200, got.text
    shop.rollback()
    first, third = [int(r[0]) for r in shop.execute(text("select id from po_change order by po_line_no"))]

    # when the buyer accepts both
    _decide(shop, logins["buyer"], first)
    _decide(shop, logins["buyer"], third)

    # then the order is not left as a bare draft: its current version has a live release, or a person's approval
    version, status = shop.execute(text("select version, status from po where no = :n"), {"n": po_no}).one()
    release = autopilot_release.find(shop, po_no, int(version))
    assert release is not None and release["state"] in {"held", "awaiting_approval"}, (status, release)

    # and when its undo window has passed Autopilot issues the new version and the supplier gets it
    assert release is not None and release["state"] == "held" and status == "draft"
    outbox.sent.clear()
    later = release["available_at"] + timedelta(minutes=1)
    shown = autopilot_release.release_due(shop, shop.info["slug"], po_no, int(version), now=later)
    assert shown.state == "releasing"
    message = shop.execute(
        text("select intent_ref from autopilot_buying_intent where channel = 'mail' and po_no = :n"), {"n": po_no}
    ).scalar_one()
    shop.rollback()
    assert delivery.deliver(shop, message, shop.info["slug"], now=later) == "sent"
    assert [m["to"] for m in outbox.sent] == ["s1@supplier.example"]
    assert "(version 3)" in outbox.sent[0]["subject"]


def _budget(shop: Session) -> None:
    shop.execute(text("insert into gl_account (code, name) values ('AP-GL', 'Materials')"))
    shop.execute(
        text("insert into cost_centre (code, name, location_code, active) values ('AP-CC', 'Plant', 'WH-BLR', true)")
    )
    shop.execute(
        text(
            "insert into budget (cost_centre_code, gl_code, period, amount, version, policy) "
            "values ('AP-CC', 'AP-GL', :p, 10000000, 1, 'block')"
        ),
        {"p": TODAY.strftime("%Y-%m")},
    )
    shop.execute(text("update request_line set gl_code = 'AP-GL', cost_centre_code = 'AP-CC', est_price = 100"))


def test_an_order_from_a_single_quote_award_the_manager_agreed_goes_on_to_its_normal_approval(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given one quote where two are wanted, awarded with a reason, and the Manager agreeing it
    request, rfq = _sent_rfq(shop, outbox, "R-FEW", [("B", "5", None, "C1")])
    _quote(shop, rfq, "S1", "100")
    shop.execute(text("update buying_route_rule set agree_above = 100 where category_code is null"))
    shop.execute(text("update autopilot_policy_version set enabled = true, autopilot_limit = 500000"))
    _budget(shop)
    shop.commit()
    asked = quotes.award(shop, rfq, {1: "S1"}, sod.user(7), reason="The only supplier that stocks it", as_of=TODAY)
    assert asked.proposal_id is not None
    proposals.approve(shop, asked.proposal_id, _logins(shop)["procurement"])

    # when the order is made
    now = datetime.combine(TODAY, time(12), IST)
    made = ordering.order_request(
        shop, shop.info["slug"], request, autopilot.ACTOR, as_of=TODAY, consolidate=False, now=now
    )

    # then Autopilot does not stop it for too few quotes: it waits for the normal approval by a person
    (po_no,) = made.waiting
    release = autopilot_release.find(shop, po_no, 1)
    assert release is not None and release["state"] == "awaiting_approval" and release["reason_code"] is None
    assert shop.execute(text("select status from po where no = :n"), {"n": po_no}).scalar_one() == "submitted"
    stops = shop.execute(
        text("select count(*) from autopilot_log where decision = 'stop' and subject_ref = :n"), {"n": po_no}
    )
    assert stops.scalar_one() == 0


def test_the_agreement_also_lets_a_retry_of_an_order_already_stopped_for_too_few_quotes_go_on(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    # given an agreed single-quote award whose order Autopilot stopped before the agreement was carried
    request, rfq = _sent_rfq(shop, outbox, "R-FEW", [("B", "5", None, "C1")])
    _quote(shop, rfq, "S1", "100")
    shop.execute(text("update buying_route_rule set agree_above = 100 where category_code is null"))
    shop.execute(text("update autopilot_policy_version set enabled = true, autopilot_limit = 500000"))
    _budget(shop)
    shop.commit()
    asked = quotes.award(shop, rfq, {1: "S1"}, sod.user(7), reason="The only supplier that stocks it", as_of=TODAY)
    proposals.approve(shop, asked.proposal_id or 0, _logins(shop)["procurement"])
    now = datetime.combine(TODAY, time(12), IST)
    with monkeypatch.context() as before:
        before.setattr(autopilot_release, "agreed_by", lambda db, line: None)
        made = ordering.order_request(
            shop, shop.info["slug"], request, autopilot.ACTOR, as_of=TODAY, consolidate=False, now=now
        )
    (po_no,) = made.held
    assert autopilot_release.find(shop, po_no, 1)["reason_code"] == "too_few_quotes"

    # when the stop is retried
    autopilot_release._retry_draft(shop, shop.info["slug"], {"ref": po_no, "version": 1}, "case", "retry-1", now)
    shop.commit()

    # then it is no longer stopped: the order is with its approver
    assert autopilot_release.find(shop, po_no, 1)["state"] == "awaiting_approval"
    assert shop.execute(text("select status from po where no = :n"), {"n": po_no}).scalar_one() == "submitted"


def _declined_order(
    shop: Session, outbox: Outbox, *, quoted_by: tuple[str, ...]
) -> tuple[str, str, dict[str, int], str]:
    """An order made from an awarded quotation, sent, and declined by its supplier; the buyer accepts the decline."""
    request, rfq = _sent_rfq(shop, outbox, "R-DEC", [("B", "5", None, "C1")])
    for n, supplier in enumerate(quoted_by):
        _quote(shop, rfq, supplier, str(100 + 10 * n))
    logins = _logins(shop)
    quotes.award(shop, rfq, {1: "S1"}, sod.user(7), reason="Cheapest, in stock", as_of=TODAY)
    made = ordering.order_request(shop, shop.info["slug"], request, sod.user(1), as_of=TODAY, consolidate=False)
    (po_no,) = made.waiting or made.pos
    if made.waiting:
        workflow.approve(shop, shop.info["slug"], po_no, logins["procurement"])
    dispatch.send_po(shop, po_no, sod.user(logins["buyer"]), tenant=shop.info["slug"])
    (change,) = confirmation.propose(
        shop, shop.info["slug"], po_no, [confirmation.Proposed("decline")], source="link", reason="capacity full",
        actor=confirmation.supplier_actor("S1"),
    )  # fmt: skip
    confirmation.decide(shop, shop.info["slug"], change, logins["buyer"], accept=True)
    shop.rollback()
    return request, rfq, logins, po_no


def test_a_declined_quotation_order_puts_the_award_down_as_declined_and_the_buyer_selects_the_next_quote(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given a supplier that declined the order made from its awarded quote, and another supplier's valid quote
    request, rfq, logins, po_no = _declined_order(shop, outbox, quoted_by=("S1", "S2"))

    # then the old award says it was declined by the supplier, and the quotation request is out again
    reason = shop.execute(text("select lapse_reason from award where supplier_code = 'S1'")).scalar_one()
    assert "Declined by the supplier" in reason and "capacity full" in reason
    assert shop.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one() == "sent"

    # and the buyer's task carries a link to it and the Exceptions screen lists it
    task = shop.execute(text("select payload from task where kind = 'source_again'")).scalar_one()
    assert task["link"] == f"#/rfqs/{rfq}"
    (stuck,) = [s for s in exceptions.collect(shop, TODAY, BusinessCalendar.of([])) if s.kind == "source_again"]
    assert stuck.link == f"#/rfqs/{rfq}" and stuck.ref == po_no

    # and selecting the other supplier's quote works and makes a new order
    shop.execute(text("update buying_route_rule set agree_above = 100000000 where category_code is null"))
    shop.commit()
    got = quotes.award(shop, rfq, {1: "S2"}, sod.user(7), reason="S1 declined", as_of=TODAY)
    assert got.awarded == {1: "S2"}
    ordering.order_request(shop, shop.info["slug"], request, sod.user(1), as_of=TODAY, consolidate=False)
    assert (
        shop.execute(text("select count(*) from po where supplier_code = 'S2' and status <> 'cancelled'")).scalar_one()
        == 1
    )


def test_create_rfq_on_a_request_whose_supplier_declined_its_contract_order_asks_for_quotations(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given a contract order declined by its supplier: its line is the buyer's again
    po_no, logins, token = send_p(shop, outbox)
    got = answer(client, outbox.sent, token, {"action": "decline", "reason": "capacity full"})
    assert got.status_code == 200, got.text
    shop.rollback()
    change = shop.execute(text("select id from po_change where kind = 'decline'")).scalar_one()
    done = client.post(
        f"/api/supplier-changes/{change}/decide",
        json={"accept": True},
        headers=_headers(shop.info["slug"], logins["buyer"], "Buyer"),
    )
    assert done.status_code == 200, done.text
    headers = _headers(shop.info["slug"], logins["buyer"], "Buyer")
    page = client.get("/api/requisitions/R-P", headers=headers).json()
    assert page["approval"]["can_source"] is True

    # when the buyer presses Create RFQ
    made = client.post("/api/requisitions/R-P/source", headers=headers)

    # then quotation requests are made for the declined lines and the request has nothing left to source
    assert made.status_code == 200, made.text
    assert made.json()["rfqs"] and made.json()["rfq"] == 3
    task = shop.execute(text("select payload from task where kind = 'source_again'")).scalar_one()
    assert task["link"] == "#/requisitions/R-P"
    shop.rollback()
    assert shop.execute(text("select count(*) from rfq")).scalar_one() == len(made.json()["rfqs"])
    again = client.get("/api/requisitions/R-P", headers=headers).json()
    assert again["approval"]["can_source"] is False


def test_undoing_an_automatic_order_gives_its_lines_back_to_the_buyer_to_source_again(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given an order Autopilot issued from a request, and a buyer who undid it inside the window
    buyer = _logins(shop)["buyer"]
    no = _draft(shop)
    request = shop.execute(text("select request_no from po_line where po_no = :n"), {"n": no}).scalar_one()
    undone = autopilot_release.undo_release(
        shop, shop.info["slug"], no, 1, sod.user(buyer), "Wrong supplier for this part", now=NOW + timedelta(minutes=5)
    )

    # then the line is the buyer's again with a way forward: a task, a manual decision and the Source again button
    assert undone["status"] == "undone"
    assert sourcing.declined_lines(shop, request) == [1]
    # exactly one open task for the buyer: Source again, carrying which order, who undid it and why
    mine = shop.execute(
        text("select id, kind, title, payload from task where assignee = :b and status in ('open', 'overdue')"),
        {"b": buyer},
    ).all()
    assert [t[1] for t in mine] == ["source_again"], mine
    (task,) = mine
    assert no in task[2] and "Wrong supplier for this part" in task[2]
    assert task[3]["po_no"] == no and task[3]["link"] == f"#/requisitions/{request}"
    assert task[3]["reason"] == "Wrong supplier for this part" and task[3]["undone_by"]
    assert (
        shop.execute(text("select task_id from autopilot_po_release where po_no = :n"), {"n": no}).scalar_one()
        == task[0]
    )
    assert shop.execute(text("select count(*) from task where kind = 'autopilot_undo'")).scalar_one() == 0
    method = shop.execute(
        text("select method from sourcing_decision where request_no = :n"), {"n": request}
    ).scalar_one()
    assert method == "manual"  # nothing orders it from the same supplier by itself
    assert [s.kind for s in exceptions.collect(shop, TODAY, BusinessCalendar.of([])) if s.kind == "source_again"] == [
        "source_again"
    ]


def test_an_order_a_person_undid_stays_on_the_autopilot_activity_page_with_who_and_why(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given an order Autopilot issued and a buyer who undid it inside the undo window
    buyer = _logins(shop)["buyer"]
    no = _draft(shop)
    autopilot_release.undo_release(
        shop, shop.info["slug"], no, 1, sod.user(buyer), "Wrong supplier for this part", now=NOW + timedelta(minutes=5)
    )

    # when the page is read
    page = autopilot_activity.activity(shop, buyer, NOW + timedelta(minutes=10), "week", None)

    # then the order is no longer going out, but it is listed as undone, by whom and why
    assert page["outgoing"] == []
    (row,) = page["undone"]
    assert row["record"]["ref"] == no and row["reason"] == "Wrong supplier for this part"
    assert row["by"] == "A Buyer" and row["at"] is not None


def _autopilot_issued(shop: Session, no: str) -> None:
    """Autopilot's log says it decided to issue the order and then sent it."""
    at = NOW + timedelta(minutes=1)
    _log(shop, "po.issue", "allow", no, at, evidence={"human_approval_role": None})
    decision = shop.execute(
        text("select id from autopilot_log where subject_ref = :n and action = 'po.issue'"), {"n": no}
    ).scalar_one()
    shop.execute(
        text(
            "insert into autopilot_log (case_key, action, attempt_key, subject_type, subject_ref, subject_version, "
            "location_code, occurred_at, business_date, actor, policy_revision, related_rule_versions, decision, "
            "checks, reason_code, reason_text, evidence, phase) select case_key, action, :key, subject_type, "
            "subject_ref, subject_version, location_code, occurred_at + interval '1 minute', business_date, actor, "
            "policy_revision, related_rule_versions, decision, checks, reason_code, reason_text, evidence, 'sent' "
            "from autopilot_log where id = :id"
        ),
        {"key": f"phase:{decision}:sent", "id": decision},
    )
    shop.commit()


def test_an_order_a_person_undid_is_not_counted_as_done_by_autopilot(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given an order Autopilot issued and sent, which counts as done
    buyer = _logins(shop)["buyer"]
    no = _draft(shop)
    _autopilot_issued(shop, no)
    before = autopilot_activity.activity(shop, buyer, NOW + timedelta(minutes=10), "week", None)
    assert [row["record"]["ref"] for row in before["done"]] == [no] and before["summary"]["done"] == 1

    # when a buyer undoes it
    autopilot_release.undo_release(
        shop, shop.info["slug"], no, 1, sod.user(buyer), "Wrong supplier for this part", now=NOW + timedelta(minutes=5)
    )

    # then Done no longer counts it (it is listed as undone), and its value is not in what was done
    page = autopilot_activity.activity(shop, buyer, NOW + timedelta(minutes=10), "week", None)
    assert page["done"] == [] and page["summary"]["done"] == 0 and page["summary"]["done_value"] in (None, "0.00")
    assert [row["record"]["ref"] for row in page["undone"]] == [no]
