"""The store check a storekeeper confirms (D-4, brief 5.4): the proposal sets nothing aside and buys nothing; confirming
revalidates it; a correction may only lower a line; and one company never sees another's checks."""

import uuid
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from stock_check_support import copy_demo_with_login_domain
from test_material_requests import APEX, MO1, Apex, _orders, _set_stock, apex  # noqa: F401 - fixtures
from test_material_requests import isolated_company as company  # noqa: F401 - fixture

from p2p.approvals import workflow
from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.platform import demo, notifications, routing, tenants, workspace_api
from p2p.platform.sod import user
from p2p.receiving.stock import post_count
from p2p.requests import demand_sources, material, stock_check

D = Decimal
client = TestClient(app, raise_server_exceptions=False)


def _propose(apex: Apex) -> list[dict[str, object]]:
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    return stock_check.pending(apex.db)


def _line(check: dict[str, object], item: str) -> dict[str, object]:
    return next(ln for ln in check["lines"] if ln["item_code"] == item)  # type: ignore[index,union-attr]


def test_the_check_is_only_a_proposal(apex: Apex) -> None:
    # given PRO-CKN-2627-00001 loaded: nothing is set aside yet
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})

    # when the store check runs
    checks = _propose(apex)

    # then one proposal shows the brief's figures and nothing was reserved or bought
    assert len(checks) == 1
    check = checks[0]
    assert {ln["item_code"]: ln["from_stock"] for ln in check["lines"]} == {
        "RM-01": "0.0000", "RM-03": "50.0000", "RM-06": "40.0000", "RM-08": "50.0000", "PK-01": "20.0000",
    }  # fmt: skip
    assert {ln["item_code"]: ln["uncovered"] for ln in check["lines"] if D(ln["uncovered"]) > 0} == {
        "RM-01": "50.0000", "RM-06": "60.0000", "RM-08": "40.0000", "PK-01": "30.0000",
    }  # fmt: skip
    assert apex.db.execute(text("select sum(reserved_qty) from material_request_line")).scalar() == 0
    assert apex.db.execute(text("select count(*) from request")).scalar() == 0


def test_confirming_sets_the_stock_aside_and_raises_the_draft_request(apex: Apex) -> None:
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    (check,) = _propose(apex)

    done = stock_check.confirm(apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), tenant=apex.slug)

    assert done["status"] == "confirmed"
    assert D(done["set_aside"]["RM-03"]) == D(50) and D(done["set_aside"]["RM-06"]) == D(40)
    assert len(done["requests"]) == 1
    bought = [line for line in done["purchases"] if line["request_no"] == done["requests"][0]]
    assert bought and all(D(line["qty"]) > 0 for line in bought)
    total = apex.db.execute(text("select total_value from request where no = :n"), {"n": done["requests"][0]}).scalar()
    assert D(total) == D("72930.00")
    # nothing is submitted for the owner: the request waits for them
    assert (
        apex.db.execute(text("select status from request where no = :n"), {"n": done["requests"][0]}).scalar()
        == "draft"
    )
    (no,) = done["requests"]
    owner, department = apex.db.execute(
        text("select u.name, d.name from request r join org_user u on u.code = r.owner_code "
             "join department d on d.code = r.department_code where r.no = :n"),
        {"n": no},
    ).one()  # fmt: skip
    handoff = done["draft_handoffs"][no]
    assert handoff["owner"] == owner and handoff["department"] == department
    assert (
        handoff["approval_note"] == "Made by the system: needs no approval."
    )  # a shortage request has no approver (9 Dec)
    buyer = apex.headers("buyer", "Buyer")
    register = client.get("/api/requisitions", headers=buyer)
    assert register.status_code == 200, register.text
    row = next(item for item in register.json() if item["id"] == no)
    assert row["stock_check_no"] == check["no"]
    assert row["requested_by"] == f"Stock check {check['no']} · {owner}"
    notice = apex.db.scalar(
        text("select body from notification where user_id = :uid and link = :link order by id desc limit 1"),
        {"uid": apex.uid("production"), "link": f"#/requisitions/{no}"},
    )
    assert f"Stock check {check['no']}" in notice and "Review and submit" in notice
    reopened = stock_check.detail(apex.db, str(check["no"]))
    assert reopened and reopened["result"]["draft_handoffs"][no] == handoff
    assert stock_check.pending(apex.db) == []
    audited = set(apex.db.execute(text("select action from audit_event")).scalars())
    assert {"stock_check.propose", "stock_check.confirm"} <= audited


def test_a_counted_shortfall_buys_whole_units_and_keeps_the_exact_stock_allocation(apex: Apex) -> None:
    _set_stock(apex, "RM-01", "0.5")
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", [("RM-01", "50")])})
    (check,) = _propose(apex)
    done = stock_check.confirm(apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), tenant=apex.slug)
    (no,) = done["created_requests"]
    assert D(done["set_aside"]["RM-01"]) == D("0.5")
    bought = apex.db.execute(text("select qty, base_qty from request_line where request_no = :n"), {"n": no}).one()
    assert bought == (D(50), D(50))
    assert apex.db.scalar(text("select qty from material_request_buy where request_no = :n"), {"n": no}) == D("49.5")


@pytest.mark.parametrize(
    ("enabled", "explicit", "expected"),
    [
        ("true", None, "submitted"),
        ("true", True, "submitted"),
        ("false", None, "draft"),
        ("true", False, "draft"),
    ],
)
def test_the_company_can_send_new_shortfalls_straight_to_a_person_for_approval(
    apex: Apex, enabled: str, explicit: bool | None, expected: str
) -> None:
    key = material.AUTO_SUBMIT_STOCK_CHECK_REQUESTS
    params = {"k": key, "v": enabled}
    apex.db.execute(text("insert into org_setting (key, value) values (:k, :v)"), params)
    apex.db.commit()
    try:
        # Even a small shortage goes to a person when enabled. The ordinary value band would auto-approve it.
        _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", [("PK-01", "50")])})
        store = user(apex.uid("store"))
        material.store_check(apex.db, store, tenant=apex.slug, submit=explicit)
        (check,) = stock_check.pending(apex.db)

        done = stock_check.confirm(apex.db, store, _id(apex, str(check["no"])), tenant=apex.slug)

        (no,) = done["created_requests"]
        assert apex.db.scalar(text("select status from request where no = :n"), {"n": no}) == expected
        assert apex.db.scalar(text("select total_value from request where no = :n"), {"n": no}) < D("10000")
        assert done["submitted_requests"] == ({no: "submitted"} if expected == "submitted" else {})
        assert not done["submission_errors"]
        if expected == "submitted":
            (first, *_) = workflow.steps_of(apex.db, no)
            assert first["status"] == "pending" and first["approver_name"]
            assert workflow.org_code_of(apex.db, apex.uid("store")) not in (first["approver"], first["delegate"])
        else:
            assert done["draft_handoffs"][no]["owner"]
    finally:
        apex.db.rollback()
        apex.db.execute(text("delete from org_setting where key = :k"), params)
        apex.db.commit()


@pytest.mark.parametrize(("action", "status"), [("send-back", "sent_back"), ("reject", "rejected")])
def test_the_store_closes_a_check_with_a_reason_and_notifies_planning(apex: Apex, action: str, status: str) -> None:
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    (check,) = _propose(apex)
    path = f"/api/store-checks/{check['no']}"
    store = apex.headers("store", "Store")
    planner = apex.headers("planner", "Planner")

    assert client.post(f"{path}/{action}", headers=store, json={"reason": "   "}).status_code == 409
    reason = "The production quantity is wrong."
    response = client.post(f"{path}/{action}", headers=store, json={"reason": reason})

    assert response.status_code == 200, response.text
    assert response.json()["status"] == status
    assert stock_check.pending(apex.db) == []
    assert _propose(apex) == []
    assert apex.db.scalar(text("select sum(reserved_qty) from material_request_line")) == 0
    assert apex.db.scalar(text("select count(*) from request")) == 0
    assert apex.db.scalar(text("select count(*) from supply_peg")) == 0
    assert (
        apex.db.scalar(
            text(
                "select reason from audit_event where entity = 'stock_check' and entity_id = :no and action = :action"
            ),
            {"no": check["no"], "action": f"stock_check.{action.replace('-', '_')}"},
        )
        == reason
    )
    path_link = f"#/store-check/{check['no']}"
    assert (
        apex.db.scalar(
            text("select body from notification where user_id = :user and link = :link order by id desc limit 1"),
            {"user": apex.uid("planner"), "link": path_link},
        )
        == reason
    )
    record = client.get(path, headers=planner).json()
    assert record["status"] == status and record["reason"] == reason
    assert record["can_resend"] is (status == "sent_back")
    assert client.post(f"{path}/confirm", headers=store, json={}).status_code == 409
    if status == "rejected":
        assert client.post(f"{path}/resend", headers=planner, json={}).status_code == 409


def test_a_planner_corrects_the_returned_demand_and_sends_a_fresh_check(apex: Apex) -> None:
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    (check,) = _propose(apex)
    path = f"/api/store-checks/{check['no']}"
    store = apex.headers("store", "Store")
    planner = apex.headers("planner", "Planner")
    assert client.post(f"{path}/send-back", headers=store, json={"reason": "Review the bearings."}).is_success
    line_id = str(_line(check, "RM-06")["mr_line_id"])

    payload = {"note": "Confirmed with production.", "lines": {line_id: {"qty": "75", "need_by": "2026-12-07"}}}
    buyer = apex.headers("buyer", "Buyer")  # Operations store and plan alike now; the buyer may do neither
    assert client.post(f"{path}/resend", headers=buyer, json=payload).status_code == 403
    resent = client.post(f"{path}/resend", headers=planner, json=payload)

    assert resent.status_code == 200, resent.text
    (fresh,) = stock_check.pending(apex.db)
    assert fresh["no"] == resent.json()["check"] != check["no"]
    assert fresh["mr_no"] == check["mr_no"]
    line = _line(fresh, "RM-06")
    assert D(str(line["need_qty"])) == D(75)
    assert str(line["need_by"]) == "2026-12-07"
    assert apex.db.scalar(text("select count(*) from request")) == 0
    assert apex.db.scalar(text("select sum(reserved_qty) from material_request_line")) == 0
    assert client.get(path, headers=planner).json()["replacement"] == fresh["no"]
    assert client.post(f"{path}/resend", headers=planner, json=payload).status_code == 409


@pytest.mark.parametrize("action", ["send-back", "reject"])
def test_people_without_confirmation_permission_cannot_answer_the_check(apex: Apex, action: str) -> None:
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    (check,) = _propose(apex)
    no = check["no"]

    refused = client.post(
        f"/api/store-checks/{no}/{action}", headers=apex.headers("buyer", "Buyer"), json={"reason": "Wrong quantity."}
    )

    assert refused.status_code == 403
    assert stock_check.pending(apex.db)[0]["no"] == no
    assert (
        apex.db.scalar(
            text("select count(*) from audit_event where entity = 'stock_check' and entity_id = :no"), {"no": no}
        )
        == 0
    )


def test_a_failed_confirmation_rolls_back_stock_and_requests_before_retry(
    apex: Apex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug, submit=True)
    (check,) = stock_check.pending(apex.db)
    path = f"/api/store-checks/{check['no']}"
    store = apex.headers("store", "Store")

    def fail_after_reserving(*args: object) -> None:
        raise RuntimeError("simulate failure while pegging incoming stock")

    with monkeypatch.context() as mock:
        mock.setattr(stock_check, "_pegs", fail_after_reserving)
        assert client.post(f"{path}/confirm", headers=store, json={}).status_code == 500

    assert apex.db.scalar(text("select sum(reserved_qty) from material_request_line")) == 0
    assert apex.db.scalar(text("select count(*) from request")) == 0
    assert stock_check.pending(apex.db)[0]["no"] == check["no"]
    retry = client.post(f"{path}/confirm", headers=store, json={})
    assert retry.status_code == 200, retry.text
    data = retry.json()
    assert data["status"] == "confirmed"
    assert D(data["set_aside"]["RM-06"]) == D(40)
    assert len(data["created_requests"]) == 1
    assert stock_check.pending(apex.db) == []
    (destination,) = data["next"]["documents"]
    assert destination["no"] in data["created_requests"]
    assert destination["status"] == "approved"  # made by the system: no approval, so it is already with the buyer
    reopened = client.get(path, headers=store).json()
    assert reopened["result"]["requests"] == data["created_requests"]
    assert reopened["result"]["next"]["documents"] == data["next"]["documents"]


@pytest.mark.parametrize("also_pr_requester", [False, True])
def test_final_approval_queues_one_notice_per_linked_manual_requester(apex: Apex, also_pr_requester: bool) -> None:
    db, slug = apex.db, apex.slug
    today = business_today()
    # Apex has four roles: Operations asks, so the Manager confirms the checks (the asker never confirms their own).
    store = user(apex.uid("manager"))
    # Three manual needs share a purchase line; another person's need is not linked to the purchase request.
    manual_nos: list[str] = []
    for role in ("planner", "planner", "quality", "buyer"):
        uid = apex.uid(role)
        code = workflow.org_code_of(db, uid)
        assert code is not None
        mr = demand_sources.manual(
            db,
            user(uid),
            person_code=code,
            department_code="PRD",
            location_code="PLT-CKN",
            need_by=today + timedelta(days=14),
            lines=[demand_sources.ManualLine("RM-08", D(120), "KGS", D(120))],
            source="Approval notification test",
            today=today,
        )
        db.commit()
        manual_nos.append(mr.no)
        if role != "buyer":
            check = stock_check.propose_one(db, user(uid), mr.no, tenant=slug, today=today)
            assert check is not None
            stock_check.confirm(db, store, _id(apex, check), tenant=slug, today=today, submit=False)

    links = db.execute(
        text(
            "select b.request_no, b.request_line_no, l.mr_no from material_request_buy b "
            "join material_request_line l on l.id = b.mr_line_id where b.qty > 0"
        )
    ).all()
    ((no, _),) = {(r[0], r[1]) for r in links}
    assert {r[2] for r in links} == set(manual_nos[:3])
    requester, owner = db.execute(text("select requester, owner_code from request where no = :n"), {"n": no}).one()
    assert requester is None and owner == workflow.org_code_of(db, apex.uid("production"))
    if also_pr_requester:
        db.execute(
            text("update request set requester = :r where no = :n"),
            {"r": workflow.org_code_of(db, apex.uid("planner")), "n": no},
        )
        db.commit()

    # Use the real approval and notification services, rather than asserting on a mocked send call. The purchase request
    # is the system's own (a shortfall), so it needs no approval: submitting approves it and tells its linked requesters.
    mail_cutoff = db.scalar(text("select coalesce(max(id), 0) from email_message"))
    note_cutoff = db.scalar(text("select coalesce(max(id), 0) from notification"))
    submitted = workflow.submit(db, slug, no, user(apex.uid("buyer")), today=today)
    if also_pr_requester:  # a person is now its requester: the approval rules apply, and its approvers decide it
        assert submitted.status == "submitted" and submitted.approvers
        for index, approver in enumerate(submitted.approvers, start=1):
            login = notifications.login_of(db, slug, approver)
            assert login is not None
            assert workflow.approve(db, slug, no, login) == (
                "approved" if index == len(submitted.approvers) else "submitted"
            )
    else:
        assert submitted.status == "approved" and not submitted.approvers

    params = {"title": f"Request {no} approved", "cutoff": mail_cutoff}
    mails = db.execute(
        text(
            "select to_addr, status, body_text, message_id from email_message "
            "where id > :cutoff and subject = :title and direction = 'out' order by to_addr"
        ),
        params,
    ).all()
    # the needs were raised by Operations (twice) and Finance; the buyer's need is not linked to this purchase request
    assert [(mail.to_addr, mail.status) for mail in mails] == [
        (f"finance@{apex.login_domain}", "queued"),
        (f"operations@{apex.login_domain}", "queued"),
    ]
    safe_body = "The purchase request for your material shortfall was approved."
    assert mails[0].body_text == safe_body
    if also_pr_requester:
        assert mails[1].body_text.endswith("The buyer takes it from here.")
    else:
        assert mails[1].body_text == safe_body
    queued = db.execute(
        text("select count(*) from audit_event where action = 'email.queue' and entity_id = any(:ids)"),
        {"ids": [mail.message_id for mail in mails]},
    ).scalar_one()
    assert queued == 2
    notes = db.execute(
        text("select user_id, link from notification where id > :cutoff and kind = 'request' and title = :title"),
        {**params, "cutoff": note_cutoff},
    ).all()
    assert len(notes) == 2
    assert dict(notes) == {
        apex.uid("quality"): None,
        apex.uid("planner"): f"#/requisitions/{no}" if also_pr_requester else None,
    }


def test_a_check_whose_stock_moved_is_replaced_and_not_confirmed(apex: Apex) -> None:
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    (check,) = _propose(apex)
    post_count(apex.db, apex.uid("store"), "RM-06", "PLT-CKN", D(10), "count found fewer bearings")

    with pytest.raises(stock_check.Stale) as stale:
        stock_check.confirm(apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), tenant=apex.slug)

    status = apex.db.execute(text("select status from stock_check where no = :n"), {"n": check["no"]}).scalar()
    assert status == "superseded"
    (fresh,) = stock_check.pending(apex.db)
    assert stale.value.replacement == fresh["no"]
    assert _line(fresh, "RM-06")["from_stock"] == "10.0000"
    assert apex.db.execute(text("select sum(reserved_qty) from material_request_line")).scalar() == 0


def test_a_correction_lowers_the_line_and_can_never_raise_it(apex: Apex) -> None:
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    (check,) = _propose(apex)
    line = _line(check, "RM-06")

    with pytest.raises(stock_check.StockCheckError):
        stock_check.correct(
            apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), int(line["mr_line_id"]), D(45), ""
        )
    with pytest.raises(stock_check.StockCheckError, match="only lower"):
        stock_check.correct(
            apex.db,
            user(apex.uid("store")),
            _id(apex, str(check["no"])),
            int(line["mr_line_id"]),
            D(45),
            "more on the shelf",
        )

    done = stock_check.correct(
        apex.db,
        user(apex.uid("store")),
        _id(apex, str(check["no"])),
        int(line["mr_line_id"]),
        D(30),
        "physical count shows 30",
    )

    assert D(done["from_stock"]) == D(30) and D(done["uncovered"]) == D(70)
    confirmed = stock_check.confirm(apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), tenant=apex.slug)
    assert confirmed["status"] == "corrected"
    reserved = apex.db.execute(
        text("select reserved_qty from material_request_line where item_code = 'RM-06'"), {}
    ).scalar()
    assert D(reserved) == D(30)
    bought = apex.db.execute(text("select qty from request_line where item_code = 'RM-06'"), {}).scalar()
    assert D(bought) == D(70)


def test_another_company_never_sees_these_checks(apex: Apex, tmp_path: Path) -> None:
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    _propose(apex)
    other = "sc" + uuid.uuid4().hex[:8]
    profile = demo.company("brightwave")
    dataset = tmp_path / "brightwave-dataset"
    copy_demo_with_login_domain(profile, profile.dataset, dataset, other)
    try:
        demo.reset_company(profile, dataset, credentials=None, slug=other)
        with Session(routing.engine_for(other)) as db:
            theirs = stock_check.pending(db)
            ours = {(r["mr_no"], r["no"]) for r in stocks_of(apex)}
            # the second company has its own checks from its own import, and never one of the first company's
            assert theirs, "the brightwave reset proposes its own checks"
            assert not ({(r["mr_no"], r["no"]) for r in theirs} & ours)
            assert all(r["mr_no"].startswith("MR-BLR") for r in theirs)
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)


def stocks_of(apex: Apex) -> list[dict[str, object]]:
    return stock_check.pending(apex.db)


def test_a_check_may_ask_for_the_request_to_go_for_approval(apex: Apex) -> None:
    # a manual check can say "send what is short for approval"; the proposal remembers it for the confirmation
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug, submit=True)
    (check,) = stock_check.pending(apex.db)

    done = stock_check.confirm(apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), tenant=apex.slug)

    (no,) = done["requests"]
    # the request is the system's, so it needs no approval: sending it on approves it at once (9 Dec)
    assert apex.db.execute(text("select status from request where no = :n"), {"n": no}).scalar() == "approved"


def test_the_store_sees_the_check_on_their_work(apex: Apex) -> None:
    # given a proposal waiting, the storekeeper's home lists it (it is what they must act on first)
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    (check,) = _propose(apex)

    sections = workspace_api._store(apex.db)  # noqa: SLF001 - the role's own inbox builder

    section = next(s for s in sections if s["key"] == "store_checks")
    assert section["title"] == "Stock check to confirm"
    assert [r["id"] for r in section["rows"]] == [check["no"]]
    assert "#/store-check/" in section["rows"][0]["link"]
    # and the other store sections are still there (the first one is not dropped)
    assert {"to_receive", "inspections"} <= {s["key"] for s in sections}


def _id(apex: Apex, no: str) -> int:
    return int(apex.db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())
