"""A buyer moves an order Autopilot stopped forward by choosing a supplier with a reason; choosing the supplier the
order already has is allowed and must not make a second live award (a 500 from the unique index `award_live`)."""

import json
from datetime import datetime, time
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import TODAY, _logins, _quote, _sent_rfq, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import IST
from p2p.orders import autopilot_release, quotes
from p2p.orders import service as ordering
from p2p.platform import sod
from p2p.sourcing.autopilot_buying import comparison_basis

D = Decimal


def _stopped_for_too_few_quotes(shop: Session, outbox: Outbox) -> tuple[str, dict, datetime]:
    """One quote came in where the category wants two; the order was made from it and Autopilot stopped it."""
    request, rfq = _sent_rfq(shop, outbox, "R-FEW", [("B", "5", None, "C1")])
    _quote(shop, rfq, "S1", "100")
    quotes.award(shop, rfq, {1: "S1"}, sod.user(7), reason="The only supplier that stocks it", as_of=TODAY)
    now = datetime.combine(TODAY, time(12), IST)
    ordering.order_request(shop, shop.info["slug"], request, sod.user(1), as_of=TODAY, consolidate=False, now=now)
    po = shop.execute(text("select * from po where supplier_code = 'S1'")).mappings().one()
    shop.execute(
        text(
            "insert into autopilot_po_release (po_no, version, case_keys, basis, policy_revision, drafted_at, "
            "available_at, state, reason_code) values (:n, :v, '{}', cast(:b as jsonb), 1, :at, :at, 'stopped', "
            "'too_few_quotes')"
        ),
        {
            "n": po["no"],
            "v": po["version"],
            "at": now,
            "b": json.dumps(comparison_basis(shop, dict(po), TODAY), default=str),
        },
    )
    shop.commit()
    return rfq, dict(po), now


def test_the_buyer_chooses_the_same_supplier_with_a_reason_for_an_order_stopped_for_too_few_quotes(
    shop: Session, outbox: Outbox
) -> None:
    rfq, po, now = _stopped_for_too_few_quotes(shop, outbox)
    buyer = sod.user(_logins(shop)["buyer"])
    choice = [{"rfq_no": rfq, "line_no": 1, "supplier_code": "S1", "qty": D(5)}]

    got = autopilot_release.override_selection(
        shop, shop.info["slug"], po["no"], po["version"], buyer, "Only Shree stocks this part", choice, now=now
    )

    assert got["status"] == "rebuilt" and len(got["po_nos"]) == 1
    live = shop.execute(
        text("select supplier_code, lapsed_at is null from award where rfq_no = :n and status = 'final' order by id"),
        {"n": rfq},
    ).all()
    assert [tuple(a) for a in live].count(("S1", True)) == 1  # one live award for the supplier, no duplicate
    assert shop.execute(text("select status from po where no = :n"), {"n": po["no"]}).scalar_one() == "cancelled"
    new_po = shop.execute(text("select status, supplier_code from po where no = :n"), {"n": got["po_nos"][0]}).one()
    assert new_po[1] == "S1" and new_po[0] in {"draft", "submitted", "approved"}
    # the rebuilt order is the buyer's own: Autopilot prepares it for a person's approval, it does not stop it again
    new_version = shop.execute(text("select version from po where no = :n"), {"n": got["po_nos"][0]}).scalar_one()
    release = autopilot_release.prepare_release(shop, shop.info["slug"], got["po_nos"][0], new_version, now=now)
    assert release.state == "awaiting_approval"
    audited = {
        (entity, action)
        for entity, action in shop.execute(
            text("select entity, action from audit_event where entity_id = any(:n)"),
            {"n": [po["no"], rfq, *got["po_nos"]]},
        )
    }
    assert {("po", "autopilot.supplier_choice"), ("rfq", "rfq.award")} <= audited


def test_above_the_routes_agreement_limit_the_choice_is_refused_in_words_and_changes_nothing(
    shop: Session, outbox: Outbox
) -> None:
    rfq, po, now = _stopped_for_too_few_quotes(shop, outbox)
    shop.execute(text("update buying_route_rule set agree_above = 100 where category_code is null"))
    shop.commit()
    buyer = sod.user(_logins(shop)["buyer"])
    choice = [{"rfq_no": rfq, "line_no": 1, "supplier_code": "S1", "qty": D(5)}]

    with pytest.raises(autopilot_release.ReleaseError, match="needs the Manager's approval") as raised:
        autopilot_release.override_selection(
            shop, shop.info["slug"], po["no"], po["version"], buyer, "Only Shree stocks this part", choice, now=now
        )

    assert raised.value.status == 422
    assert shop.execute(text("select status from po where no = :n"), {"n": po["no"]}).scalar_one() == po["status"]
    awards = shop.execute(text("select lapsed_at is null from award where rfq_no = :n"), {"n": rfq}).scalars().all()
    assert awards == [True]
