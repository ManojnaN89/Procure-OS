"""Requests that come from the ERP (its requisitions, its MRP results) skip approval when the company setting
`system_requests_need_approval` is false; a person's request, the platform's own shortfalls (stock check, reorder point)
and forward buying never do. The fixture's automatic band is up to
15,000; above it the manager (U3, head of Stores) approves."""

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approval_edges import _priced
from test_approvals import TODAY, Logins, _audit, _request, _row, _submit, db, logins  # noqa: F401 - fixtures
from test_autopilot_policy import NOW, activate, company, made_company, settings_hook  # noqa: F401 - fixtures
from test_budget import _ask, _budgets

from p2p.approvals import system_requests, workflow
from p2p.platform import sod

SETTING = system_requests.SETTING
WHY = "Created by the system from {}; company setting: system requests need no approval."


def _setting(db: Session, value: str | None) -> None:
    if value is not None:
        db.execute(text("insert into org_setting (key, value) values (:k, :v)"), {"k": SETTING, "v": value})
        db.commit()


def _planned(db: Session, no: str, value: str, *, requester: str | None = None, source_ref: str | None = None) -> str:
    """A priced request written the way the platform writes its own (channel planning), by default for the ERP's MRP."""
    _request(db, no, value)
    _priced(db, no, value)
    db.execute(
        text("update request set channel = 'planning', requester = :r, source_ref = :s where no = :n"),
        {"n": no, "r": requester, "s": source_ref or f"MR-{no}"},
    )
    db.commit()
    if source_ref is None:
        _material_need(db, no, "mrp", key=no)
    return no


def _material_need(db: Session, no: str, kind: str, *, key: str, by: str | None = None) -> None:
    """Make the request buy for a material request of this kind (what a shortfall does)."""
    import_id = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected) values ('t', '{}', 1, 0, 0) returning id"
        )
    ).scalar_one()
    requirement = db.execute(
        text(
            "insert into material_requirement (source_kind, source_doc_no, line_key, item_code, qty, unit, base_qty, "
            "need_by, location_code, import_id) values ('production_order', :k, 'A', 'A', 5, 'NOS', 5, :d, 'WH-BLR', :i) "
            "returning id"
        ),
        {"k": key, "d": TODAY, "i": import_id},
    ).scalar_one()
    db.execute(
        text(
            "insert into material_request (no, order_no, location_code, need_by, source_kind, requested_by) "
            "values (:m, :k, 'WH-BLR', :d, :kind, :by)"
        ),
        {"m": f"MR-{key}", "k": key, "d": TODAY, "kind": kind, "by": by},
    )
    line = db.execute(
        text(
            "insert into material_request_line (mr_no, line_no, requirement_id, item_code, location_code, uom, need_qty, "
            "need_by) values (:m, 1, :q, 'A', 'WH-BLR', 'NOS', 5, :d) returning id"
        ),
        {"m": f"MR-{key}", "q": requirement, "d": TODAY},
    ).scalar_one()
    db.execute(
        text("insert into material_request_buy (mr_line_id, request_no, request_line_no, qty) values (:l, :n, 1, 5)"),
        {"l": line, "n": no},
    )
    db.commit()


def _steps(db: Session, no: str) -> int:
    return db.execute(text("select count(*) from approval_step where request_no = :n"), {"n": no}).scalar_one()


def test_a_system_request_above_the_automatic_band_approves_itself_and_history_says_why(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    # given a restock of 20,000 (above the 15,000 band) and the company setting off
    no = _planned(db, "R-S1", "20000.00")
    _setting(db, "false")

    # when it is submitted
    result = _submit(db, no)

    # then it is approved at once, with no approval step, and the decision and the audit rows carry the reason
    assert result.status == "approved" and result.approvers == []
    assert _steps(db, no) == 0
    assert _row(db, no)["status"] == "approved"
    assert _row(db, no)["decision_reason"].startswith(WHY.format("the ERP's MRP"))
    (auto,) = _audit(db, "request.auto_approve", no)
    assert auto["reason"].startswith(WHY.format("the ERP's MRP"))
    assert auto["after"]["system_request"] == "the ERP's MRP" and auto["actor_type"] == "rule"
    assert _audit(db, "request.submit", no)[0]["after"]["approvers"] == []
    version = db.execute(text("select status, decided_by from request_version where request_no = :n"), {"n": no}).one()
    assert version.status == "approved" and version.decided_by.startswith("rule ")


def test_the_same_system_request_goes_to_the_manager_while_the_setting_is_on_or_absent(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    # given two system requests above the band: the company has never set the value, and one sets it to true
    absent = _planned(db, "R-S2", "20000.00")
    on = _planned(db, "R-S3", "20000.00")
    db.execute(text("insert into org_setting (key, value) values (:k, 'true')"), {"k": SETTING})
    db.commit()

    # when both are submitted
    first, second = _submit(db, absent), _submit(db, on)

    # then the rules decide as before: the manager
    assert (first.status, first.approvers) == ("submitted", ["U3"])
    assert (second.status, second.approvers) == ("submitted", ["U3"])
    assert _audit(db, "request.auto_approve", absent) == []


def test_a_request_typed_in_by_a_person_above_the_band_still_goes_to_the_manager_with_the_setting_off(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    # given a form request, and a planning-channel request with a requester (a person's own restock), setting off
    form = _request(db, "R-P1", "20000.00")
    _priced(db, form, "20000.00")
    own = _planned(db, "R-P2", "20000.00", requester="U4")
    _setting(db, "false")

    # when submitted
    results = [_submit(db, form), _submit(db, own)]

    # then both keep the value-based matrix
    assert [(r.status, r.approvers) for r in results] == [("submitted", ["U3"]), ("submitted", ["U3"])]


@pytest.mark.parametrize("source", ["assistant:7", "FB-12"])
def test_an_assistant_draft_and_a_forward_buy_are_not_counted_as_system_requests(
    db: Session,
    logins: Logins,
    source: str,  # noqa: F811
) -> None:
    # given a planning-channel request with no requester whose source is the assistant (a person confirmed it) or forward
    # buying (not one of the sources the owner named), setting off
    no = _planned(db, "R-P3", "20000.00", source_ref=source)
    _setting(db, "false")

    # when submitted, then the manager still decides it
    assert _submit(db, no).approvers == ["U3"]


def test_only_an_erp_request_skips_approval_and_the_platform_s_own_shortfalls_keep_it(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    # given requests above the band, setting off: one for the ERP's MRP, one for a production order's stock-check
    # shortfall, one reorder-point restock, and one mixing the ERP's MRP with a person's manual need
    erp = _planned(db, "R-M1", "20000.00")
    shortfall = _planned(db, "R-M2", "20000.00", source_ref="MR-PO2")
    _material_need(db, shortfall, "production_order", key="PO2")
    restock = _planned(db, "R-M3", "20000.00", source_ref=f"replenishment:{TODAY}:abc")
    mixed = _planned(db, "R-M4", "20000.00")
    _material_need(db, mixed, "manual", key="MAN1", by="U4")
    _setting(db, "false")

    # when submitted
    results = [_submit(db, no) for no in (erp, shortfall, restock, mixed)]

    # then only the ERP's request approves itself; the others go to the manager
    assert results[0].status == "approved" and "the ERP's MRP" in results[0].reason
    assert [(r.status, r.approvers) for r in results[1:]] == [("submitted", ["U3"])] * 3


def test_a_system_request_needs_no_approver_to_exist(db: Session, logins: Logins) -> None:  # noqa: F811
    # given a restock with no department (so no manager can be found for it), setting off
    no = _planned(db, "R-S4", "20000.00")
    db.execute(text("update request set department_code = null where no = :n"), {"n": no})
    db.commit()
    _setting(db, "false")

    # when submitted, then it still approves itself: nothing has to resolve a chain
    assert _submit(db, no).status == "approved"


def test_a_system_request_over_budget_goes_to_the_manager_while_the_budget_must_allow_auto_approval(
    db: Session,  # noqa: F811
) -> None:
    # given CC1 with 5,000 left and a system request of 20,000 on it, setting off, auto_approve_requires_budget on
    _budgets(db)
    _ask(db, "R-A", "795000", cc="CC1", status="approved")
    no = _ask(db, "R-S5", "20000", cc="CC1")
    db.execute(text("update request set channel = 'planning', source_ref = 'MR-x' where no = :n"), {"n": no})
    db.commit()
    _material_need(db, no, "mrp", key=no)
    _setting(db, "false")

    # when submitted
    result = _submit(db, no)

    # then a person decides it, and the reason says the system request would have needed none
    assert (result.status, result.approvers) == ("submitted", ["U3"])
    reason = _row(db, no)["decision_reason"]
    assert "Over budget" in reason and "cannot approve itself" in reason
    step = db.execute(text("select route_reason from approval_step where request_no = :n"), {"n": no}).scalar_one()
    assert (
        "created by the system from the ERP's MRP, needs no approval, but the request is over budget"
        in step
    )
    assert _audit(db, "request.auto_approve", no) == []


def test_a_system_request_over_budget_approves_itself_when_the_company_lets_auto_approval_ignore_the_budget(
    db: Session,  # noqa: F811
) -> None:
    # given the same over-budget system request, with auto_approve_requires_budget off
    _budgets(db)
    _ask(db, "R-A", "795000", cc="CC1", status="approved")
    no = _ask(db, "R-S6", "20000", cc="CC1")
    db.execute(text("update request set channel = 'planning', source_ref = 'MR-x' where no = :n"), {"n": no})
    db.execute(text("insert into org_setting (key, value) values ('auto_approve_requires_budget', 'false')"))
    db.commit()
    _material_need(db, no, "mrp", key=no)
    _setting(db, "false")

    # then it approves itself and the budget warning stays in the reason
    result = _submit(db, no)
    assert result.status == "approved" and "Over budget: GL G1" in result.reason


def test_a_system_request_with_an_unpriced_line_still_goes_to_a_person(db: Session, logins: Logins) -> None:  # noqa: F811
    # given a restock of 20,000 whose line has no estimate or account, setting off
    no = _planned(db, "R-S7", "20000.00")
    db.execute(text("update request_line set est_price = null, gl_code = null where request_no = :n"), {"n": no})
    db.commit()
    _setting(db, "false")

    # when submitted, then its value and budget cannot be known, so the manager decides it
    assert _submit(db, no).approvers == ["U3"]
    step = db.execute(text("select route_reason from approval_step where request_no = :n"), {"n": no}).scalar_one()
    assert "needs no approval, but line 1 has no estimated price or account" in step


def test_an_explicit_send_to_a_person_wins_over_the_setting(db: Session, logins: Logins) -> None:  # noqa: F811
    # given a system request, setting off, submitted with require_human (the stock check setting that sends its
    # requests to approval, and Autopilot's own stop)
    no = _planned(db, "R-S8", "20000.00")
    _setting(db, "false")

    # when submitted that way
    result = workflow.submit(db, db.info["slug"], no, sod.user(1), today=TODAY, require_human=True)

    # then a person decides it
    assert (result.status, result.approvers) == ("submitted", ["U3"])


# ---- an ERP requisition through Autopilot -----------------------------------------------------------------


def _erp_requisition(company, value: str) -> str:  # noqa: ANN001 - the fixture from test_autopilot_policy
    """A priced ERP-imported requisition of `value` on CC1, linked to its demand line the way the import does."""
    db = company.db
    _budgets(db)
    no = _ask(db, "R-ERP", value, cc="CC1")
    db.execute(text("update request set channel = 'planning', source_ref = 'case-erp' where no = :n"), {"n": no})
    demand = db.execute(
        text(
            "insert into autopilot_demand_line (source_kind, source_system, source_ref, source_line, qty, need_by, "
            "location_code, case_key) values ('erp_pr', 'ERP', 'PR-1', '10', 5, :d, 'WH-BLR', 'case-erp') returning id"
        ),
        {"d": TODAY},
    ).scalar_one()
    db.execute(
        text(
            "insert into autopilot_demand_link (demand_id, document_type, document_ref, document_line, role, qty, "
            "source_revision) values (:i, 'request', :n, '1', 'request', 5, 1)"
        ),
        {"i": demand, "n": no},
    )
    db.commit()
    return no


def _through_autopilot(company, no: str) -> None:  # noqa: ANN001
    stopped = workflow.submit_autopilot(
        company.db,
        company.slug,
        no,
        now=NOW,
        attempt_key="t",
        source_facts={"source_kind": "erp_pr", "duplicates": [], "requires_erp": False},
    )
    assert stopped is None


def test_an_erp_pr_above_the_autopilot_limit_approves_itself_with_the_setting_off_and_goes_to_the_manager_otherwise(
    company,  # noqa: ANN001, F811
) -> None:
    # given the 50,000 Autopilot limit, and two ERP requisitions of 60,000 (above it, in the manager's band)
    activate(company)
    off = _erp_requisition(company, "60000")
    db = company.db
    _setting(db, "false")

    # when the first goes through Autopilot with the setting off
    _through_autopilot(company, off)

    # then it is approved by the system, with the reason, and no approver was needed
    assert _row(db, off)["status"] == "approved"
    assert _row(db, off)["decision_reason"].startswith(WHY.format("an ERP purchase requisition"))
    assert _steps(db, off) == 0

    # and with the setting on (the default) the same kind of request is sent to the manager, as before
    db.execute(text("update org_setting set value = 'true' where key = :k"), {"k": SETTING})
    db.commit()
    again = _ask(db, "R-ERP2", "60000", cc="CC1")
    db.execute(text("update request set channel = 'planning', source_ref = 'case-erp' where no = :n"), {"n": again})
    db.execute(
        text(
            "insert into autopilot_demand_line (source_kind, source_system, source_ref, source_line, qty, need_by, "
            "location_code, case_key) values ('erp_pr', 'ERP', 'PR-2', '10', 5, :d, 'WH-BLR', 'case-erp2')"
        ),
        {"d": TODAY},
    )
    db.execute(
        text(
            "insert into autopilot_demand_link (demand_id, document_type, document_ref, document_line, role, qty, "
            "source_revision) select id, 'request', :n, '1', 'request', 5, 1 from autopilot_demand_line "
            "where source_ref = 'PR-2'"
        ),
        {"n": again},
    )
    db.commit()
    _through_autopilot(company, again)
    assert _row(db, again)["status"] == "submitted" and _steps(db, again) == 1


def test_an_erp_pr_within_the_autopilot_limit_is_still_approved_by_the_autopilot_policy(
    company,  # noqa: ANN001, F811
) -> None:
    # given a 20,000 ERP requisition, inside the 50,000 limit, setting off
    activate(company)
    no = _erp_requisition(company, "20000")
    _setting(company.db, "false")

    # when it goes through Autopilot, then the policy approves it as before (its own reason and audit row)
    _through_autopilot(company, no)
    assert _row(company.db, no)["status"] == "approved"
    assert _row(company.db, no)["decision_reason"].startswith("Autopilot policy v")
