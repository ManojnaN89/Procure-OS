"""Every order that gets stuck has a way forward for a person (batch 1, lane b2): a supplier's date change on an
Autopilot-issued order, the too-few-quotes stop after the Manager agreed the award, a declined order's lines sourced
again, and the undone order that stays on the Autopilot activity page."""

from datetime import datetime, time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import TODAY, _headers, _logins, _quote, _sent_rfq, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import autopilot
from p2p.formulas.calendar import IST
from p2p.main import app
from p2p.orders import autopilot_release, quotes
from p2p.orders import service as ordering
from p2p.platform import proposals, sod

client = TestClient(app)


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
