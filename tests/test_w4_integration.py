"""Wave-4 integration follow-ups: a negotiation plan whose figures moved closes itself, price holds alert the Buyer,
delivery lateness in working days, the split check before Autopilot releases an order, and rejected registrations."""

from datetime import date, timedelta

import pytest
from confirmation_support import send_p
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from supplier_answer_support import answer
from test_autopilot_po_release import _draft
from test_autopilot_policy import NOW as AP_NOW
from test_autopilot_policy import TODAY as AP_TODAY
from test_autopilot_supplier_controls import People, people  # noqa: F401 - fixture
from test_invoices import _goods, _invoice, ledger  # noqa: F401 - fixture
from test_negotiation_brief import _history
from test_negotiation_tab import _manager, _world
from test_orders import TODAY, _headers, _quote, shop  # noqa: F401 - fixture
from test_receiving import store  # noqa: F401 - fixture
from test_small_decisions import _copy_order, _rules
from test_sourcing import Outbox, _request, _sender, db, outbox  # noqa: F401 - fixtures
from test_supplier_onboarding import _registered, world  # noqa: F401 - fixture
from test_workspace import _notified, _roles

from p2p.agents import autopilot
from p2p.approvals import workflow as approval
from p2p.formulas.calendar import BusinessCalendar, pin_today
from p2p.formulas.deliveries import working_days_late
from p2p.main import app
from p2p.orders import autopilot_release
from p2p.platform import alerts, decisions, proposals, reference, setup_api, sod
from p2p.sourcing import negotiation_ask as ask
from p2p.sourcing.autopilot_buying import advance_buying

client = TestClient(app)

# ---- 1. a negotiation plan whose figures moved ----------------------------------------------------------------------


def _plan(shop: Session, rfq: str) -> int:
    state = ask.ask_approval(
        shop, shop.info["slug"], rfq, ask.AskRequest(line=1, supplier="S1"), sod.user(_sender(shop)), TODAY
    )
    assert state["state"] == "pending"
    return int(state["proposal_id"])


def _status(shop: Session, pid: int) -> tuple[str, str | None]:
    row = shop.execute(text("select status, decision_note from proposal where id = :i"), {"i": pid}).one()
    return str(row[0]), row[1]


def _in_inbox(shop: Session, pid: int) -> bool:
    inbox = decisions.inbox(shop, _manager(shop), TODAY, reference.calendar_for_location(shop, None))
    return any(i.get("proposal_id") == pid for i in inbox["items"])


def _withdrawn_audit(shop: Session, pid: int) -> int:
    return int(
        shop.execute(
            text("select count(*) from audit_event where action = 'proposal.withdrawn' and entity_id = :i"),
            {"i": str(pid)},
        ).scalar_one()
    )


def test_a_cheaper_quote_closes_the_plan_waiting_for_the_manager_with_its_reason(shop: Session, outbox: Outbox) -> None:
    # Given a plan (target 153.00, walk-away 157.50) waiting for the Manager
    rfq = _world(shop, outbox)
    pid = _plan(shop, rfq)
    assert _in_inbox(shop, pid)

    # When two cheaper quotes move the target (the best other quote is now 145.00)
    _quote(shop, rfq, "S2", "140")
    _quote(shop, rfq, "S3", "145")

    # Then the plan is withdrawn with the reason and an audit row, and leaves the Manager's inbox
    status, note = _status(shop, pid)
    assert status == "withdrawn"
    assert note is not None and "target or the walk-away moved" in note and "145.00" in note
    assert _withdrawn_audit(shop, pid) == 1
    assert not _in_inbox(shop, pid)


def test_a_new_walk_away_percent_closes_every_plan_on_the_old_walk_away(shop: Session, outbox: Outbox) -> None:
    rfq = _world(shop, outbox)
    pid = _plan(shop, rfq)
    shop.execute(text("insert into org_setting (key, value) values ('negotiation_walk_away_pct', '8') "
                      "on conflict (key) do update set value = '8'"))  # fmt: skip
    shop.commit()
    setup_api._after_policy(shop, "negotiation_walk_away_pct", "8")
    status, note = _status(shop, pid)
    assert status == "withdrawn" and note is not None and "162.00" in note  # 150.00 + 8%
    assert not _in_inbox(shop, pid)

    # and the buyer can ask for the new figures at once
    assert _plan(shop, rfq) != pid


def test_a_quote_that_leaves_the_figures_alone_keeps_the_plan(shop: Session, outbox: Outbox) -> None:
    rfq = _world(shop, outbox)
    pid = _plan(shop, rfq)
    _quote(shop, rfq, "S3", "199")  # dearer than the best offer: the target and the walk-away stay
    assert _status(shop, pid)[0] == "pending"
    assert _in_inbox(shop, pid)


def test_a_new_tolerance_closes_every_plan_on_the_old_target(shop: Session, outbox: Outbox) -> None:
    rfq = _world(shop, outbox)
    pid = _plan(shop, rfq)
    shop.execute(text("insert into org_setting (key, value) values ('negotiation_tolerance_pct', '5') "
                      "on conflict (key) do update set value = '5'"))  # fmt: skip
    shop.commit()
    setup_api._after_policy(shop, "negotiation_tolerance_pct", "5")
    status, note = _status(shop, pid)
    assert status == "withdrawn" and note is not None and "157.50" in note  # 150.00 + 5%


def test_a_new_last_price_paid_hides_the_plan_and_the_buyers_next_ask_closes_it(shop: Session, outbox: Outbox) -> None:
    # Given a plan on a last price paid of 150.00 waiting for the Manager
    rfq = _world(shop, outbox)
    pid = _plan(shop, rfq)

    # When a later order pays 140.00 (no quote moved, so nothing closed it yet)
    _history(shop, "140.00", date(2026, 10, 20), po="OLD-2")

    # Then the Manager's inbox no longer offers it, and the buyer's next ask closes it and asks for the new figures
    assert not _in_inbox(shop, pid)
    fresh = _plan(shop, rfq)
    assert fresh != pid and _status(shop, pid)[0] == "withdrawn" and _withdrawn_audit(shop, pid) == 1
    assert _in_inbox(shop, fresh)


def test_approving_a_plan_whose_figures_moved_closes_it_and_records_no_approval(shop: Session, outbox: Outbox) -> None:
    # Given a plan whose target moved without any hook seeing it (the setting changed under it)
    rfq = _world(shop, outbox)
    pid = _plan(shop, rfq)
    shop.execute(text("insert into org_setting (key, value) values ('negotiation_tolerance_pct', '4') "
                      "on conflict (key) do update set value = '4'"))  # fmt: skip
    shop.commit()

    # When the Manager approves it
    try:
        proposals.approve(shop, pid, _manager(shop))
        raise AssertionError("a stale plan was approved")
    except proposals.StaleError as exc:
        assert "plan is closed" in str(exc)
    shop.rollback()

    # Then it is withdrawn, audited, and nothing records an approval of the old figures
    assert _status(shop, pid)[0] == "withdrawn"
    assert _withdrawn_audit(shop, pid) == 1
    approved = shop.execute(
        text("select count(*) from audit_event where action = 'rfq.negotiation_plan.approve'")
    ).scalar_one()
    assert approved == 0


# ---- 2. the blocked-invoice alert: price holds to the Buyer, the rest to AP -------------------------------------------


def test_a_hold_that_is_not_about_price_still_alerts_ap_and_not_the_buyer(ledger: Session, outbox: Outbox) -> None:
    # Given an invoice for more than the order holds (12 billed, 10 ordered and received): not a price hold
    people = _roles(ledger)
    po_no, _ = _goods(ledger, qty="10", price="1000")
    held = _invoice(ledger, po_no, "12", "1000", number="Q-1")
    assert ledger.execute(text("select status from invoice where no = :n"), {"n": held.no}).scalar() == "blocked"

    # When it has waited too long
    done = alerts.run(ledger, ledger.info["slug"], today=date(2026, 11, 13))

    # Then AP is told and the buyer is not
    assert done.opened == [f"invoice_blocked:{held.no}"]
    assert _notified(ledger, people["AP"])[0][2] == f"#/invoices/{held.no}"
    assert _notified(ledger, people["Buyer"]) == []


# ---- 3. delivery lateness in working days on the PO list, the record and the delivery tab -----------------------------


def test_working_days_late_counts_the_working_days_after_the_due_date() -> None:
    closed_monday = BusinessCalendar.of({date(2026, 12, 14)})  # Monday to Friday, closed on Monday 14 Dec
    friday = date(2026, 12, 11)
    assert working_days_late(None, date(2026, 12, 18), closed_monday) == 0
    assert working_days_late(friday, friday, closed_monday) == 0  # due today is not late
    assert working_days_late(friday, date(2026, 12, 10), closed_monday) == 0  # not yet due
    assert working_days_late(friday, date(2026, 12, 12), closed_monday) == 0  # Saturday: no working day yet
    assert working_days_late(friday, date(2026, 12, 14), closed_monday) == 0  # the closed Monday
    assert working_days_late(friday, date(2026, 12, 15), closed_monday) == 1
    assert working_days_late(friday, date(2026, 12, 18), closed_monday) == 4


def test_the_order_list_record_and_delivery_tab_count_lateness_in_working_days(shop: Session, outbox: Outbox) -> None:
    # Given scenario P to a Monday-to-Saturday place: line 1 due Monday 7 Dec, line 2 promised Wednesday 9 Dec, line 3
    # due on Monday 14 Dec, and Friday 11 Dec a closed day there
    po_no, logins, token = send_p(shop, outbox)
    assert answer(client, outbox.sent, token, {"action": "accept", "date_2": "2026-12-09"}).status_code == 200
    shop.execute(
        text(
            "insert into ref_holiday (holiday_date, name, kind, scope) values ('2026-12-11', 'Closed', 'closed', 'central')"
        )
    )
    shop.commit()

    # When the buyer and the store read the order on Monday 14 Dec
    pin_today(date(2026, 12, 14))
    slug = shop.info["slug"]
    listed = client.get("/api/purchase-orders", headers=_headers(slug, logins["buyer"], "Buyer")).json()
    record = client.get(f"/api/purchase-orders/{po_no}", headers=_headers(slug, logins["buyer"], "Buyer")).json()
    tab = client.get(f"/api/purchase-orders/{po_no}", headers=_headers(slug, logins["store"], "Store")).json()

    # Then 7 Dec is five working days late (8, 9, 10, 12, 14), not seven calendar days, and 9 Dec three
    (row,) = [o for o in listed if o["id"] == po_no]
    assert row["delivery"]["days_late"] == 5 and row["delivery"]["overdue"] is True
    assert record["delivery_days_late"] == 5
    assert record["delivery"]["days_late"] == 5
    assert tab["delivery_view"] is True and tab["days_late"] == 5
    assert {ln["line_no"]: ln["days_late"] for ln in tab["lines"]} == {1: 5, 2: 3, 3: 0}


# ---- 4. the split check before Autopilot releases an order -------------------------------------------------------------


@pytest.mark.parametrize(
    ("first_band_max", "days_ago", "stopped"),
    [("75000", 1, "split_check"), ("150000", 1, "over_limit_po"), ("150000", 10, None)],
)
def test_autopilot_does_not_release_a_split_purchase_whose_added_up_value_is_in_a_higher_band(
    shop: Session, outbox: Outbox, first_band_max: str, days_ago: int, stopped: str | None
) -> None:
    # Given the split rule (7 days), the PO bands (before GST) with PO-01 up to `first_band_max`, and an Autopilot
    # order of Rs 50,000 before GST waiting for its release
    _rules(shop)
    shop.execute(
        text(
            "update approval_rule set min_value = case rule_code when 'PO-01' then 0 when 'PO-02' then :m + 0.01 "
            "else 500000.01 end, max_value = case rule_code when 'PO-01' then :m when 'PO-02' then 500000 "
            "else 999999999 end where document = 'po'"
        ),
        {"m": first_band_max},
    )
    shop.commit()
    no = _draft(shop)
    tenant = shop.info["slug"]
    assert autopilot_release.find(shop, no, 1)["state"] == "held"  # type: ignore[index]

    # and, before it goes, an earlier order to the same supplier for the same item (50,000 taxable) `days_ago` before
    _copy_order(shop, no, "PO-EARLIER", 0)
    shop.execute(
        text("update po set created_at = cast(:d as timestamptz) where no = 'PO-EARLIER'"),
        {"d": f"{AP_TODAY - timedelta(days=days_ago)} 10:00+05:30"},
    )
    shop.commit()

    # When the release falls due
    result = autopilot_release.release_due(shop, tenant, no, 1, now=AP_NOW + timedelta(minutes=120))

    # Then added up (Rs 1,00,000) it is in PO-02 and goes to approval, audited; inside a wider PO-01 it is still over
    # Autopilot's Rs 50,000 limit and goes to approval (w4 fix 4); an order outside the 7 days is not added: it goes out
    checks = shop.execute(
        text("select after, rule_version from audit_event where action = 'po.split_check' and entity_id = :n"),
        {"n": no},
    ).all()
    status = shop.execute(text("select status from po where no = :n"), {"n": no}).scalar()
    if stopped == "over_limit_po":
        assert (result.state, result.reason_code) == ("awaiting_approval", "over_limit_po")
        assert status != "approved"
        # no band crossed, so no Autopilot split row; the approval judges it on the added-up value
        assert [(after.get("released"), after["judged"]) for after, _ in checks] == [(None, "100000.00")]
    elif stopped:
        assert (result.state, result.reason_code) == ("awaiting_approval", "split_check")
        assert status != "approved"
        # Autopilot's own row (not released), then the approval's (the order judged on the added-up value)
        held = [(after, version) for after, version in checks if after.get("released") is False]
        ((after, rule_version),) = held
        assert after["orders"] == ["PO-EARLIER"] and after["band"] == "PO-02" and rule_version == "SMALL-4 v1"
        assert all(after["orders"] == ["PO-EARLIER"] for after, _ in checks)
    else:
        assert result.state == "releasing" and status in ("approved", "sent")
        assert checks == []


def _second_draft(shop: Session, number: str) -> str:
    """Another Autopilot order of the same contract item from S1 (as `_draft`, with its budget already set up)."""
    request = _request(shop, number, [("A", "50", None, "C1")], status="draft", total="10000.00")
    shop.execute(
        text(
            "update request_line set est_price = 1000, gl_code = 'AP-GL', cost_centre_code = 'AP-CC' where request_no = :n"
        ),
        {"n": request},
    )
    approval.submit(shop, shop.info["slug"], request, autopilot.ACTOR, today=AP_TODAY)
    progress = advance_buying(shop, shop.info["slug"], request, now=AP_NOW, attempt_key=request)
    assert len(progress.po_nos) == 1, progress
    return progress.po_nos[0]


def test_a_split_purchase_found_when_autopilot_drafts_the_order_goes_straight_to_its_approvers(
    shop: Session, outbox: Outbox
) -> None:
    # Given the split rule, PO-01 up to Rs 75,000 before GST, and an Autopilot order of Rs 50,000 to S1 for item A
    _rules(shop)
    shop.execute(
        text(
            "update approval_rule set min_value = case rule_code when 'PO-01' then 0 when 'PO-02' then 75000.01 "
            "else 500000.01 end, max_value = case rule_code when 'PO-01' then 75000 when 'PO-02' then 500000 "
            "else 999999999 end where document = 'po'"
        )
    )
    shop.commit()
    first = _draft(shop, number="PR-AP-6")
    shop.execute(
        text("update po set created_at = cast(:d as timestamptz) where no = :n"),
        {"d": f"{AP_TODAY} 09:00+05:30", "n": first},
    )
    shop.commit()

    # When Autopilot drafts a second Rs 50,000 order of the same item from the same supplier that day
    second = _second_draft(shop, "PR-AP-8")

    # Then added up (Rs 1,00,000) it is never held for release: it is submitted to the PO-02 approvers, audited
    release = autopilot_release.find(shop, second, 1)
    assert release is not None and release["state"] == "awaiting_approval"
    status = shop.execute(text("select status from po where no = :n"), {"n": second}).scalar()
    steps = shop.execute(
        text("select count(*) from po_approval_step where po_no = :n and status = 'pending'"), {"n": second}
    ).scalar_one()
    assert status == "submitted" and steps >= 1
    held = (
        shop.execute(
            text(
                "select after from audit_event where action = 'po.split_check' and entity_id = :n "
                "and after->>'released' = 'false'"
            ),
            {"n": second},
        )
        .scalars()
        .all()
    )
    assert len(held) == 1 and held[0]["orders"] == [first] and held[0]["band"] == "PO-02"


# ---- 5. a rejected registration is not under review --------------------------------------------------------------------


def test_a_rejected_registration_leaves_the_buyers_under_review_list(world: tuple[People, Outbox]) -> None:
    # Given a registration waiting for Finance: a draft supplier the Buyer sees under review
    p, box = world
    inv, _, code = _registered(p, box)

    def listed(status: str | None = None) -> dict[str, str]:
        url = "/api/vendors" + (f"?status={status}" if status else "")
        got = client.get(url, headers=p.h(p.buyer, "Buyer"))
        assert got.status_code == 200, got.text
        return {r["id"]: r["status"] for r in got.json()}

    assert listed("draft").get(code) == "draft" and code in listed()

    # When Finance rejects it
    gone = client.post(
        f"/api/supplier-invitations/{inv}/reject",
        json={"reason": "Not a manufacturer"},
        headers=p.h(p.finance, "Finance"),
    )
    assert gone.status_code == 200

    # Then it is in no supplier list of the Buyer's, while its record stays readable
    assert code not in listed("draft") and code not in listed()
    assert client.get(f"/api/vendors/{code}", headers=p.h(p.buyer, "Buyer")).status_code == 200

    # and the same company invited again is under review under its new code
    _, _, again = _registered(p, box)
    assert again != code and listed("draft").get(again) == "draft" and code not in listed("draft")
