"""Confirming a consolidation option into a purchase order (WP10, A11.4).

The worked three-line group is priced by A11.3 and confirmed here as option B: one 210-unit line at 36.10, three request
sources, freight 1,200, taxable 8,781.00, IGST 1,580.58 and total 10,361.58. The tests also pin the maker rule, directed
touchless refusal, stale re-evaluation, departure reason, held-line exclusion, release jobs and A9 allocation carry.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_consolidation_pricing import TODAY, _freight, _stored, _three, _world

from p2p.agents import autonomy
from p2p.approvals import rules
from p2p.formulas import touchless as tl
from p2p.orders import service as orders
from p2p.orders import touchless, workflow
from p2p.platform import routing, sod, tenants, users, worker
from p2p.sourcing import consolidation

D = Decimal
PASSWORD = "correct horse battery"


@pytest.fixture
def shop(control_db: str) -> Iterator[Session]:
    slug = "cc" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with Session(routing.engine_for(slug)) as session:
            session.info["slug"] = slug
            _world(session)
            session.execute(
                text(
                    "insert into number_series (document_type, prefix, scope, format, reset) "
                    "values ('po', 'PO', 'location', '{prefix}-{loc}-{fy4}-{seq:05d}', 'fy')"
                )
            )
            session.execute(
                text("update location set gstin = '29BBBBB0000B1ZP', state_code = '29' where code = 'WH-BLR'")
            )
            session.execute(
                text(
                    "update supplier set state_code = '27', gstin = '27AAAAA0000A1Z2', gst_reg_type = 'regular' "
                    "where code = 'S1'"
                )
            )
            session.execute(
                text(
                    "insert into supplier_document (supplier_code, doc_type, number, issued_on, verified) "
                    "values ('S1', 'gst_cert', 'G', '2020-01-01', true)"
                )
            )
            session.execute(text("update item_category set buyer_user = 'U-BUY' where code = 'C1'"))
            session.execute(
                text(
                    "insert into org_user (code, name, designation, email, active) values "
                    "('U-BUY', 'Casey Buyer', 'Buyer', :buyer, true), "
                    "('U-PM', 'Priya Manager', 'Purchase Manager', :manager, true), "
                    "('U-DIR', 'Dana Director', 'Director', :director, true)"
                ),
                {
                    "buyer": f"buyer-{slug}@x.example",
                    "manager": f"manager-{slug}@x.example",
                    "director": f"director-{slug}@x.example",
                },
            )
            session.execute(
                text(
                    "insert into approver_role (role, source, value) values "
                    "('purchase_manager', 'designation', 'Purchase Manager'), "
                    "('director', 'designation', 'Director') "
                    "on conflict (role) do update set source = excluded.source, value = excluded.value"
                )
            )
            session.execute(
                text("insert into gl_account (code, name, type) values ('5000', 'Stores spend', 'expense')")
            )
            session.execute(
                text(
                    "insert into cost_centre (code, name, location_code, active) values "
                    "('CC-PRD', 'Production', 'WH-BLR', true), ('CC-MNT', 'Maintenance', 'WH-BLR', true)"
                )
            )
            session.commit()
            logins = {
                "buyer": users.create_user(slug, f"buyer-{slug}@x.example", PASSWORD, "Casey Buyer", "Buyer"),
                "manager": users.create_user(
                    slug,
                    f"manager-{slug}@x.example",
                    PASSWORD,
                    "Priya Manager",
                    "Approver",
                ),
                "director": users.create_user(
                    slug,
                    f"director-{slug}@x.example",
                    PASSWORD,
                    "Dana Director",
                    "Approver",
                ),
            }
            session.info["logins"] = logins
            yield session
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _proposal(db: Session) -> int:
    _freight(db, "1200")
    _three(db)
    return _suggest(db)


def _suggest(db: Session) -> int:
    assert consolidation.suggest(db, TODAY).held == 3
    db.commit()
    return int(_stored(db)[0]["id"])


def _jobs(db: Session) -> list[dict[str, Any]]:
    with tenants.control_engine().connect() as control:
        return list(
            control.execute(
                text(
                    "select payload from job where tenant_slug = :t and kind = 'order_request' "
                    "and status = 'queued' order by id"
                ),
                {"t": db.info["slug"]},
            ).scalars()
        )


def _po(db: Session) -> dict[str, Any]:
    return dict(db.execute(text("select * from po")).mappings().one())


def _sources(db: Session, po_no: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in db.execute(
            text("select * from po_line_source where po_no = :p order by need_by, request_no"),
            {"p": po_no},
        ).mappings()
    ]


def _buyer(db: Session) -> sod.Actor:
    return sod.user(db.info["logins"]["buyer"])


def _allocate(db: Session) -> None:
    for request_no, seq, cost_centre, qty, amount in (
        ("PR-1", 1, "CC-PRD", "30", "1140.00"),
        ("PR-1", 2, "CC-MNT", "30", "1140.00"),
        ("PR-2", 1, "CC-MNT", "50", "1900.00"),
        ("PR-3", 1, "CC-PRD", "100", "3800.00"),
    ):
        db.execute(
            text(
                "insert into pr_line_allocation (request_no, line_no, seq, cost_centre_code, gl_code, qty, amount) "
                "values (:r, 1, :s, :cc, '5000', :q, :a)"
            ),
            {"r": request_no, "s": seq, "cc": cost_centre, "q": qty, "a": amount},
        )
    db.commit()


def test_option_b_makes_the_worked_order_and_the_buyer_is_a_maker(
    shop: Session,
) -> None:
    proposal_id = _proposal(shop)
    buyer = _buyer(shop)

    result = consolidation.confirm(shop, buyer, proposal_id, "B", None)

    assert len(result.pos) == 1 and result.waiting == result.pos
    po = _po(shop)
    assert (po["request_no"], po["supplier_code"], po["consolidation_proposal_id"]) == (
        "PR-1",
        "S1",
        proposal_id,
    )
    assert (po["taxable"], po["igst"], po["total"]) == (
        D("8781.00"),
        D("1580.58"),
        D("10361.58"),
    )
    assert (po["status"], po["rule_code"], po["approval_tier"], po["touchless"]) == (
        "submitted",
        "PO-02",
        "purchase_manager",
        False,
    )
    line = shop.execute(text("select * from po_line where po_no = :p"), {"p": po["no"]}).mappings().one()
    assert (
        line["request_no"],
        line["request_line_no"],
        line["qty"],
        line["unit_price"],
        line["need_by"],
    ) == (
        None,
        None,
        D("210"),
        D("36.10"),
        date(2026, 12, 5),
    )
    assert (line["taxable"], line["igst"]) == (D("7581.00"), D("1364.58"))
    sources = _sources(shop, po["no"])
    assert [(s["request_no"], s["qty"], s["need_by"]) for s in sources] == [
        ("PR-1", D("60"), date(2026, 12, 5)),
        ("PR-2", D("50"), date(2026, 12, 10)),
        ("PR-3", D("100"), date(2026, 12, 15)),
    ]
    assert all(s["source_ref"] == "reorder" and s["status"] == "open" for s in sources)
    charge = shop.execute(
        text("select type, amount, igst from po_charge where po_no = :p"),
        {"p": po["no"]},
    ).one()
    assert charge == ("freight", D("1200.00"), D("216.00"))
    assert shop.execute(text("select status from request order by no")).scalars().all() == ["closed"] * 3
    assert (
        shop.execute(text("select state from consolidation_line order by request_no")).scalars().all()
        == ["ordered"] * 3
    )

    confirmed = shop.execute(
        text("select status, chosen, recommended, saving, confirmed_by_user from consolidation_proposal where id = :i"),
        {"i": proposal_id},
    ).one()
    assert confirmed == (
        "confirmed",
        "B",
        "B",
        D("3776.75"),
        shop.info["logins"]["buyer"],
    )
    assert "U-BUY" in workflow.makers(shop, po)
    (step,) = shop.execute(text("select role, approver from po_approval_step")).all()
    assert step == ("purchase_manager", "U-PM")
    with pytest.raises(workflow.ApprovalError):
        workflow.approve(shop, shop.info["slug"], po["no"], shop.info["logins"]["buyer"])
    band = rules.find_rule(shop, "po", po["total"], TODAY)
    facts = touchless.facts(shop, po["no"], band, TODAY)
    assert facts.directed is True
    directed = next(
        check for check in tl.checks(facts, touchless.rule_for(shop, TODAY)) if check.test == "touchless.directed"
    )
    assert directed.passed is False

    audit = (
        shop.execute(text("select after from audit_event where action = 'sourcing.consolidation_confirmed'"))
        .mappings()
        .one()
    )
    assert audit["after"]["chosen"] == "B" and audit["after"]["recommended"] == "B"
    assert audit["after"]["saving"] == "3776.75"
    assert audit["after"]["comparison_total"] == "9303.25" and audit["after"]["order_total"] == "10361.58"


def test_x_and_a_departure_without_a_reason_are_refused(shop: Session) -> None:
    proposal_id = _proposal(shop)
    buyer = _buyer(shop)

    with pytest.raises(consolidation.ConsolidationError, match="option X cannot be confirmed") as x:
        consolidation.confirm(shop, buyer, proposal_id, "X", None)
    assert x.value.status == 422
    with pytest.raises(consolidation.ConsolidationError, match="a reason is needed") as departure:
        consolidation.confirm(shop, buyer, proposal_id, "C", None)
    assert departure.value.status == 422

    assert shop.execute(text("select count(*) from po")).scalar_one() == 0
    assert shop.execute(
        text("select status from consolidation_proposal where id = :i"),
        {"i": proposal_id},
    ).scalar_one() == ("proposed")


def test_a_departure_with_a_reason_is_recorded_and_priced(shop: Session) -> None:
    proposal_id = _proposal(shop)

    result = consolidation.confirm(shop, _buyer(shop), proposal_id, "C", "keep each delivery date")

    po = _po(shop)
    assert len(result.pos) == 1
    assert (po["taxable"], po["igst"], po["total"]) == (
        D("11181.00"),
        D("2012.58"),
        D("13193.58"),
    )
    assert shop.execute(text("select count(*) from po_line where po_no = :p"), {"p": po["no"]}).scalar_one() == 3
    assert shop.execute(text("select amount from po_charge where po_no = :p"), {"p": po["no"]}).scalar_one() == D(
        "3600.00"
    )
    row = shop.execute(
        text("select chosen, saving, decision_reason from consolidation_proposal where id = :i"),
        {"i": proposal_id},
    ).one()
    assert row == ("C", D("1399.00"), "keep each delivery date")


def test_a_changed_need_date_supersedes_and_reprices_instead_of_confirming(
    shop: Session,
) -> None:
    proposal_id = _proposal(shop)
    shop.execute(text("update request_line set need_by = '2026-12-11' where request_no = 'PR-2'"))
    shop.commit()

    with pytest.raises(consolidation.ConsolidationError, match="stale") as stale:
        consolidation.confirm(shop, _buyer(shop), proposal_id, "B", None)

    assert stale.value.status == 409
    assert shop.execute(text("select count(*) from po")).scalar_one() == 0
    old = shop.execute(
        text("select status, superseded_by from consolidation_proposal where id = :i"),
        {"i": proposal_id},
    ).one()
    assert old[0] == "superseded" and old[1] is not None and old[1] != proposal_id
    fresh = shop.execute(
        text("select status, recommended from consolidation_proposal where id = :i"),
        {"i": old[1]},
    ).one()
    assert fresh == ("proposed", "B")
    assert shop.execute(text("select count(*) from consolidation_line where state = 'held'")).scalar_one() == 3
    jobs = _jobs(shop)
    assert len(jobs) == 3 and all(job["order_normally"] is True for job in jobs)


def test_held_lines_are_not_ordered_and_confirmed_sources_are_not_ordered_twice(
    shop: Session,
) -> None:
    _freight(shop, "1200")
    _three(shop)

    result = orders.order_request(shop, shop.info["slug"], "PR-1", as_of=TODAY)
    proposal_id = int(_stored(shop)[0]["id"])
    ready, notes = orders.ready_lines(shop, "PR-1", TODAY)

    assert ready == [] and result.pos == []
    assert any("held while a consolidation proposal waits" in note for note in notes)
    assert shop.execute(text("select count(*) from po")).scalar_one() == 0
    consolidation.confirm(shop, _buyer(shop), proposal_id, "B", None)
    again = orders.order_request(shop, shop.info["slug"], "PR-2", as_of=TODAY, consolidate=False)
    assert again.pos == []
    assert shop.execute(text("select count(*) from po")).scalar_one() == 1


def test_rejection_releases_the_lines_and_queues_normal_ordering(shop: Session) -> None:
    proposal_id = _proposal(shop)
    autonomy.configure(shop, sod.user(1), "po.issue", level="off")

    assert consolidation.reject(shop, proposal_id, _buyer(shop), "buy separately") == 3

    jobs = _jobs(shop)
    assert len(jobs) == 3 and all(job["order_normally"] is True for job in jobs)
    assert worker.run_once(datetime.now(UTC), tenant=shop.info["slug"]) == 3
    assert shop.execute(text("select count(*) from po")).scalar_one() == 3
    assert shop.execute(text("select count(*) from consolidation_proposal where status = 'proposed'")).scalar_one() == 0
    assert shop.execute(text("select count(*) from po_line_source")).scalar_one() == 3


def test_a9_allocations_are_carried_for_every_source_on_the_combined_line(
    shop: Session,
) -> None:
    _freight(shop, "1200")
    _three(shop)
    _allocate(shop)
    proposal_id = _suggest(shop)

    consolidation.confirm(shop, _buyer(shop), proposal_id, "B", None)

    rows = shop.execute(
        text("select seq, cost_centre_code, gl_code, qty, amount from po_line_allocation order by seq")
    ).all()
    assert rows == [
        (1, "CC-PRD", "5000", D("30.0000"), D("1083.00")),
        (2, "CC-MNT", "5000", D("30.0000"), D("1083.00")),
        (3, "CC-MNT", "5000", D("50.0000"), D("1805.00")),
        (4, "CC-PRD", "5000", D("100.0000"), D("3610.00")),
    ]
    assert sum((row[4] for row in rows), D("0.00")) == D("7581.00")


def test_a_consolidated_order_in_the_automatic_band_is_still_directed(
    shop: Session,
) -> None:
    shop.execute(text("update approval_rule set max_value = 20000 where document = 'po' and rule_code = 'PO-01'"))
    shop.execute(text("update approval_rule set min_value = 20000.01 where document = 'po' and rule_code = 'PO-02'"))
    shop.commit()
    proposal_id = _proposal(shop)

    result = consolidation.confirm(shop, _buyer(shop), proposal_id, "B", None)

    po = _po(shop)
    assert result.waiting == [po["no"]]
    assert po["status"] == "submitted" and po["touchless"] is False
    assert po["rule_code"] == "PO-02" and po["approval_tier"] == "purchase_manager"
    assert any(check["test"] == "touchless.directed" and check["passed"] is False for check in po["touchless_checks"])
