"""E217: a deputy for the store check and a draft request, and the duties matrix (WP3), from review §2.4 rows 3 and 4.

A person who is away names a deputy for named work - approvals, the store check, draft requests - and only for the days
the delegation runs. The deputy acts with the delegator's roles (so a store role limited to Sanand can answer a Chakan
check as Chakan's storekeeper and nowhere else), and the row keeps whose work it was. The duties matrix is checked at the
same time: one person holding all five duties of a case is a blocker before go-live, and giving a fifth duty to a fourth
person makes it one. Nothing here reads the implementation: the delegations are named through the public API and the
duties are read from readiness.
"""

import uuid

import env
import lib
from block0d import Company, failed, master, problems_of
from block1 import Checker, js
from lib import Outcome
from sqlalchemy import text

from p2p.platform import users

ID = "E217"
TITLE = "A deputy answers a stock check and takes a draft request back for the person who named them, and the five duties stay five"
REQUIREMENT = (
    "Review §2.4 rows 3 and 4 (delegation beyond approvals; a test per conflicting pair of duties) and §10 WP3 3.2 and "
    "3.3; FR32 (five different people for the five duties of a case); D-22 (a control change by maker-checker)"
)
PASSWORD = "correct horse battery"
CHAKAN, SANAND = "PLT-CKN", "PLT-SND"


def run(ctx: lib.Ctx) -> Outcome:
    env.forget_tenants("e217")
    try:
        return _run(ctx)
    finally:
        env.forget_tenants("e217")


def _run(ctx: lib.Ctx) -> Outcome:
    out = Outcome(True)
    check = Checker(out)
    lib.capture_mail()
    co = Company.make("e217", "apex", autopilot=False)
    today = lib.TODAY
    tomorrow, later = (
        today.replace(day=today.day + 1),
        today.replace(day=today.day + 3),
    )

    # the deputy: a login of its own, a store role that reaches Sanand only, linked to a person of the organisation
    name = f"deputy{uuid.uuid4().hex[:5]}"
    email = co.email(name)
    uid = users.create_user(co.slug, email, PASSWORD, "Deputy", "Requester")
    users.grant_role(co.slug, uid, "Store", location=SANAND)
    # Apex has five people: the login's person (U11) is one more of the organisation, at Chakan like Operations
    co.db.execute(
        text(
            "insert into org_user (code, employee_no, name, designation, email, phone, department_code, location_code, "
            "manager_code, approval_limit, notify_by, active) select 'U11', 'EMP0011', 'Deputy at Sanand', designation, "
            ":e, '+91 00000 00011', department_code, location_code, manager_code, 0, notify_by, true "
            "from org_user where code = 'U01'"
        ),
        {"e": email},
    )
    co.db.commit()
    store = (co.holders("store") or co.holders("operations"))[0]  # Apex: Operations keeps the store
    requesting = co.holders("requester") or co.holders("operations")
    requester = next((who for who in requesting if co.people[who]["code"] == "U01"), requesting[0])

    def name_deputy(who: str, person: str, start, end, covers) -> object:
        body: dict[str, object] = {
            "deputy": person,
            "start": start.isoformat(),
            "end": end.isoformat(),
        }
        if covers is not None:
            body["covers"] = covers
        return co.call(who, "POST", "/api/me/deputies", body)

    def clear_deputies() -> None:
        for who in (store, requester):
            listed = js(co.call(who, "GET", "/api/me/deputies")).get("deputies", [])
            for d in listed:
                co.call(who, "DELETE", f"/api/me/deputies/{d['id']}")

    # a check waiting for the store: the demo starts with the ERP's demand and the check proposed on it
    proposed = co.q("select no, mr_no from stock_check where status = 'proposed' order by id")
    check(
        bool(proposed),
        "the demo company has no proposed stock check to answer",
        "medium",
    )
    if not proposed:
        co.drop()
        return out
    no = str(proposed[0]["no"])
    out.metrics["the check"] = f"{no} on {proposed[0]['mr_no']}"

    def confirm(who: str) -> object:
        return co.call(who, "POST", f"/api/store-checks/{no}/confirm")

    # 1. on their own the deputy does not reach Chakan; the storekeeper does
    alone = confirm(name)
    check(
        alone.status_code == 403,
        f"a store role limited to {SANAND} confirmed a {CHAKAN} check: {alone.status_code}",
    )
    check(
        SANAND in str(alone.text) or CHAKAN in str(alone.text),
        f"the refusal names no place: {alone.text[:160]}",
    )
    check(
        co.one("select status from stock_check where no = :n", n=no) == "proposed",
        "the refused confirmation changed the check",
    )

    # 2. a delegation that does not cover the store check does not help
    clear_deputies()
    named = name_deputy(store, "U11", today, later, ["draft_requests"])
    check(
        named.status_code == 201,
        f"naming a drafts-only deputy answered {named.status_code} {named.text[:160]}",
    )
    still = confirm(name)
    check(
        still.status_code == 403,
        f"a deputy named for drafts only confirmed the check: {still.status_code}",
    )

    # 3. a delegation named for the store check, for these days, lets them answer it for the storekeeper
    clear_deputies()
    named = name_deputy(store, "U11", today, later, ["stock_check", "draft_requests"])
    check(
        named.status_code == 201,
        f"the store check deputy was not named: {named.status_code} {named.text[:200]}",
    )
    mine = js(co.call(store, "GET", "/api/me/deputies")).get("deputies", [])
    check(bool(mine) and sorted(mine[0].get("covers") or []) == ["draft_requests", "stock_check"],
          f"the delegation's covers are {mine[0].get('covers') if mine else None}")  # fmt: skip
    done = confirm(name)
    check(
        done.status_code == 200,
        f"the deputy could not confirm for the storekeeper: {done.status_code} {done.text[:200]}",
    )
    if done.status_code == 200:
        check(
            js(done).get("on_behalf_of") == co.people[store]["code"],
            f"the confirmation does not say whose it was: {js(done)}",
        )
        check(
            co.one("select status from stock_check where no = :n", n=no) == "confirmed",
            "the check is not confirmed",
        )
        row = co.one("select after from audit_event where action = 'stock_check.confirm' order by id desc limit 1")
        check(
            isinstance(row, dict) and row.get("on_behalf_of") == co.people[store]["code"],
            f"the audit row says {row}",
        )
    out.metrics["a deputy's confirmation"] = f"{no}: {done.status_code}"

    # 4. outside the days named, it is refused again (a fresh check, because this one is answered)
    clear_deputies()
    name_deputy(store, "U11", tomorrow, later, ["stock_check"])
    fresh = co.q("select no from stock_check where status = 'proposed' order by id")
    if not fresh:  # nothing else is waiting: the store's own run proposes another
        co.call(store, "POST", "/api/material-requests/check", {})
        fresh = co.q("select no from stock_check where status = 'proposed' order by id")
    if fresh:
        outside = co.call(name, "POST", f"/api/store-checks/{fresh[0]['no']}/confirm")
        check(
            outside.status_code == 403,
            f"a delegation that starts tomorrow confirmed today: {outside.status_code}",
        )
    else:
        out.notes.append("no second check was proposed, so the 'starts tomorrow' refusal could not be observed")

    # 5. a draft request: the deputy takes it back for the person who raised it, and only then
    clear_deputies()
    item = next(i["code"] for i in master(co.dataset, "item") if i["category_code"] == "RAW")
    made = co.call(
        requester,
        "POST",
        "/api/requisitions",
        {"lines": [{"item_code": item, "qty": "50"}], "need_by": today.replace(day=today.day + 14).isoformat(),
         "location": CHAKAN, "reason": "eval: a draft the deputy will take back"},
    )  # fmt: skip
    check(
        made.status_code == 200,
        f"the requester could not raise a request: {made.status_code} {made.text[:160]}",
    )
    no_req = str(js(made).get("id") or "") if made.status_code == 200 else ""
    if no_req:
        sent = co.call(requester, "POST", f"/api/requisitions/{no_req}/submit", {})
        check(
            sent.status_code == 200,
            f"the request was not submitted: {sent.status_code} {sent.text[:160]}",
        )
        back = co.call(name, "POST", f"/api/requisitions/{no_req}/withdraw", {})
        check(
            back.status_code in (403, 409),
            f"withdraw without a delegation answered {back.status_code}",
        )
        name_deputy(requester, "U11", today, later, ["draft_requests"])
        mine = js(co.call(name, "GET", f"/api/requisitions/{no_req}"))
        check(
            mine.get("approval", {}).get("can_withdraw") is True,
            f"the deputy is not offered the withdraw button: {mine.get('approval')}",
        )
        taken = co.call(name, "POST", f"/api/requisitions/{no_req}/withdraw", {})
        check(
            taken.status_code == 200,
            f"the deputy could not take it back: {taken.status_code} {taken.text[:200]}",
        )
        check(
            co.one("select status from request where no = :n", n=no_req) == "draft",
            "the request is not a draft again",
        )
        row = co.one("select after from audit_event where action = 'request.withdraw' order by id desc limit 1")
        check(
            isinstance(row, dict) and row.get("on_behalf_of") == co.people[requester]["code"],
            f"the audit row says {row}",
        )
        out.metrics["a deputy's withdraw"] = f"{no_req}: {taken.status_code}"

    # 6. the duties matrix: one person who is the only holder of two duties blocks go-live, and a second holder clears it
    check(
        "duties" not in failed(co.readiness("setup")),
        "the demo company fails the duties check before anything is planted",
    )

    # Apex lets the match rule approve a clean invoice (clean_match_approver = rule): the rule holds that duty, so the
    # people who must differ are the four others (requester, approver, receiver and payer)
    def one_holder_of_two() -> None:
        """As the owner: receiving and payment are one person, and nobody else may do either."""
        with lib.owner_session(co.slug) as owner:
            owner.execute(text("delete from role_permission where action in ('grn.create', 'payment.approve')"))
            owner.execute(
                text(
                    "insert into role_permission (role, action) values ('AllFive', 'grn.create'), "
                    "('AllFive', 'payment.approve') on conflict do nothing"
                )
            )
            owner.execute(
                text("insert into user_role (user_id, role) values (:u, 'AllFive')"),
                {"u": uid},
            )
            owner.commit()

    def a_second_holder() -> None:
        """As the owner: Operations receives and Finance pays again, so the two duties are two people."""
        with lib.owner_session(co.slug) as owner:
            owner.execute(
                text(
                    "insert into role_permission (role, action) values ('Operations', 'grn.create'), "
                    "('Finance', 'payment.approve') on conflict do nothing"
                )
            )
            owner.commit()

    try:
        one_holder_of_two()
        planted = co.readiness("setup")
        said = problems_of(planted, "duties")
        check(
            "duties" in failed(planted),
            f"one person holding two duties is not a blocker: {sorted(failed(planted))}",
        )
        check(
            "no four different people" in " ".join(said),
            f"the duties problem is {said}",
        )
        if said:
            check(
                "Deputy" in said[0],
                f"the duties problem does not name the person: {said[0]}",
            )
        a_second_holder()
        cleared = co.readiness("setup")
        check(
            "duties" not in failed(cleared),
            f"the duties check does not clear again: {sorted(failed(cleared))}",
        )
        out.metrics["duties"] = (
            f"one person for two duties: {sorted(failed(planted))}; after: {sorted(failed(cleared))}"
        )
    finally:
        with lib.owner_session(co.slug) as owner:
            owner.execute(text("delete from user_role where role = 'AllFive'"))
            owner.execute(text("delete from role_permission where role = 'AllFive'"))
            owner.commit()

    co.drop()
    return out
