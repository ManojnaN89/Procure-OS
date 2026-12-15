"""E51: a change to the company's controls applies at once and is logged; nobody changes their own access (D60, D-22
retired), on the main demo company.

Apex Pumps has one Administrator. Since D60 a control change by an administrator applies in one action: 200 with status
`applied`, no proposal and nobody waiting for a second administrator; the setup history names the maker (and no approver),
the audit log has the change, and the director's email is queued. For every kind of change the setup screens offer (a
policy, a tolerance, an approval rule version, a buying route, supplier selection and touchless rule version, a role given,
an approval limit, an automation level, the kill switch on and off, a person deactivated, a manager changed) the eval reads
the value itself (the setup tables, the login in the control database, the automation gate) and the expected old value from
the dataset's own files where they hold it, and checks: the value is the one proposed at once, nothing is left waiting,
the history and the audit log name the Administrator, the director's change email is queued.

Then: a change with no reason is refused (422) and changes nothing; the same value again is `unchanged`; "Add person" never
makes an Admin; nobody changes their own access, roles, limits, login or manager (403 and nothing written). Two rules are
broken on purpose and the eval must notice each.
"""

import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import env
import lib
from lib import D, Outcome, rows
from sqlalchemy import text

ID = "E51"
TITLE = "Control changes apply at once and are logged; nobody changes their own access"
REQUIREMENT = (
    "D60 (D-22 retired): a change to rules, rule versions, policies, tolerances, automation, roles, limits, logins and "
    "managers by an administrator applies at once, is recorded in the setup history and the audit log with its maker, "
    "and is emailed to the director; nothing waits for a second administrator; a reason is needed; nobody widens or "
    "changes their own access"
)
DOMAIN = "apexpumps.example"
FUTURE = "2027-04-01"  # a new rule version from the next financial year


@dataclass
class Case:
    name: str
    verb: str
    path: str
    body: dict[str, Any]
    read: Callable[[], Any]  # the value as it stands, read by the eval
    want_before: Any  # the oracle: what it is now
    want_after: Any  # and what it must be once applied


def run(ctx: lib.Ctx) -> Outcome:
    from p2p.platform import mail

    env.forget_tenants("e51")
    with ExitStack() as cleanup:
        cleanup.callback(env.forget_tenants, "e51")
        cleanup.callback(setattr, mail, "send_email", mail.send_email)
        return _run(ctx, cleanup)


def _run(ctx: lib.Ctx, cleanup: ExitStack) -> Outcome:
    from fastapi.testclient import TestClient
    from p2p.agents import autonomy
    from p2p.main import app
    from p2p.platform import demo, routing, users
    from p2p.platform.tokens import create_access_token
    from sqlalchemy.orm import Session

    out = Outcome(True)
    lib.capture_mail()
    slug = env.slug("e51")
    folder = Path(tempfile.mkdtemp(prefix="e51_"))
    demo.reset_company(demo.company("apex"), folder / "dataset", credentials=None, slug=slug)
    db = Session(routing.engine_for(slug))
    cleanup.callback(db.close)
    client = TestClient(app)
    cleanup.callback(client.close)
    # the four-role Apex: one Administrator; the others are the people whose access it changes
    who = {"admin": "Admin", "manager": "Manager", "buyer": "Buyer", "operations": "Operations", "finance": "Finance"}
    uid = {k: int(users.user_id_by_email(slug, f"{k}@{DOMAIN}") or 0) for k in who}
    h = {k: {"Authorization": f"Bearer {create_access_token(uid[k], slug, r)}"} for k, r in who.items()}
    if not all(uid.values()):
        out.find("high", f"the demo company is missing a login: {uid}")
        return out

    def one(sql: str, **p: Any) -> Any:
        db.rollback()
        return db.execute(text(sql), p).scalar()

    def call(verb: str, path: str, body: dict[str, Any], who_: str) -> Any:
        if verb == "delete":
            return client.request("DELETE", path, json=body, headers=h[who_])
        return getattr(client, verb)(path, json=body, headers=h[who_])

    def login_works(person: str) -> bool:
        r = client.post("/api/auth/login", json={"email": f"{person}@{DOMAIN}", "password": demo.DEV_PASSWORD})
        return r.status_code == 200

    def setting(name: str, key: str) -> str:
        found = [r for r in rows("master", name) if r["key"] == key]
        if name == "tolerance":  # versioned as a set (task 3.2): the version in force on the evals' day
            found = [
                r
                for r in found
                if r.get("category_code", "ANY") == "ANY"
                and (r.get("effective_from") or "2000-01-01") <= lib.TODAY.isoformat()
            ]
            found.sort(key=lambda r: int(r.get("version") or 1))
            return found[-1]["value"]
        return found[0]["value"]

    def tolerance(key: str, on: date = lib.TODAY) -> Any:
        """The company value of a tolerance in the version in force on a day (tolerances are versioned)."""
        return one(
            "select t.value from tolerance t join tolerance_version v on v.version = t.version "
            "where t.key = :k and t.category_code = 'ANY' and v.effective_from <= :d "
            "and (v.effective_to is null or v.effective_to >= :d) order by v.version desc limit 1",
            k=key,
            d=on,
        )

    def count(table: str) -> int:
        return int(one(f"select count(*) from {table}"))

    def policy(key: str) -> str:
        found = client.get("/api/setup/policies", headers=h["admin"]).json()["settings"]
        return str(next(p["value"] for p in found if p["key"] == key))

    def in_force(path: str, **match: Any) -> dict[str, Any]:
        versions = client.get(f"/api/setup/{path}", headers=h["admin"]).json()["versions"]
        return next(v for v in versions if v["in_force"] and all(v.get(k) == x for k, x in match.items()))

    # the oracle's old values, from the dataset's own files
    people = {r["email"]: r for r in rows("master", "user")}
    ops_code = people[f"operations@{DOMAIN}"]["code"]
    buyer_row = people[f"buyer@{DOMAIN}"]
    req02 = next(r for r in rows("master", "approval_rule") if r["rule_code"] == "REQ-02" and r["version"] == "2")
    route_now = in_force("buying-route", category=None)
    selection_now = in_force("supplier-selection")
    touchless_now = in_force("touchless")
    new_route = {**{k: v for k, v in route_now["values"].items() if v is not None}}
    new_route["two_quotes_from"] = str(D(new_route["two_quotes_from"]) + 1000)

    cases = [
        Case("policy (budget_policy)", "put", "/api/setup/policies/budget_policy", {"value": "warn"},
             lambda: policy("budget_policy"),
             setting("setting", "budget_policy"), "warn"),
        Case("tolerance (price_pct)", "put", "/api/setup/tolerances/price_pct", {"value": "3.00", "effective_from": FUTURE},
             lambda: D(tolerance("price_pct", date.fromisoformat(FUTURE))),  # the set has a version from 9 Dec already
             D(setting("tolerance", "price_pct")), D("3.00")),
        Case("approval rule version (REQ-02 to Finance)", "post", "/api/setup/approval-rules",
             {"rule_code": "REQ-02", "document": "request", "min_value": req02["min_value"],
              "max_value": req02["max_value"], "approver_chain": "finance", "effective_from": FUTURE},
             lambda: one("select string_agg(version || ':' || approver_chain || ':' || coalesce(effective_to::text, '-'), "
                         "' ' order by version) from approval_rule where rule_code = 'REQ-02'"),
             "1:manager:2026-10-31 2:manager:-",
             f"1:manager:2026-10-31 2:manager:{date.fromisoformat(FUTURE) - timedelta(days=1)} 3:finance:-"),
        Case("buying route version", "post", "/api/setup/buying-route",
             {"values": new_route, "category": None, "effective_from": FUTURE},
             lambda: count("buying_route_rule where category_code is null"),
             count("buying_route_rule where category_code is null"),
             count("buying_route_rule where category_code is null") + 1),
        Case("supplier selection version", "post", "/api/setup/supplier-selection",
             {"method": selection_now["method"], "weights": selection_now["weights"],
              "tie_break": selection_now["tie_break"], "input_credit": not selection_now["input_credit"],
              "effective_from": FUTURE},
             lambda: count("supplier_selection_rule"), count("supplier_selection_rule"),
             count("supplier_selection_rule") + 1),
        Case("touchless rule version", "post", "/api/setup/touchless",
             {"value_limit": touchless_now["value_limit"], "price_pct": "1", "effective_from": FUTURE},
             lambda: count("touchless_rule"), count("touchless_rule"), count("touchless_rule") + 1),
        Case("role given (Store to the buyer)", "post", f"/api/setup/people/{uid['buyer']}/roles", {"role": "Store"},
             lambda: one("select count(*) from user_role where user_id = :u and role = 'Store'", u=uid["buyer"]), 0, 1),
        Case("approval limit (buyer, orders)", "put", f"/api/setup/people/{uid['buyer']}/limits",
             {"document": "po", "max_value": "50000.00"},
             lambda: one("select max_value from user_limit where user_id = :u and document = 'po'", u=uid["buyer"]),
             None, D("50000.00")),
        Case("automation level (quote.read to act alone)", "put", "/api/setup/automation/quote.read", {"level": "auto"},
             lambda: one("select level from autonomy_setting where decision_type = 'quote.read'"), None, "auto"),
        Case("person deactivated (Finance)", "post", f"/api/setup/people/{uid['finance']}/active", {"active": False},
             lambda: login_works("finance"), True, False),
        Case("manager changed (Operations to the buyer)", "put", f"/api/setup/people/{uid['operations']}/manager",
             {"manager_code": buyer_row["code"]},
             lambda: one("select manager_code from org_user where code = :c", c=ops_code),
             people[f"operations@{DOMAIN}"]["manager_code"], buyer_row["code"]),
    ]  # fmt: skip

    def waiting() -> int:
        return count("proposal where action = 'setup.change' and status = 'pending'")

    def history_of(area: str, key: str) -> list[dict[str, Any]]:
        return client.get("/api/setup/changes", params={"area": area, "key": key}, headers=h["admin"]).json()

    # 1. every kind of change applies at once, in one call, logged with its maker
    results: dict[str, str] = {}
    for case in cases:
        problems: list[str] = []
        before = case.read()
        if before != case.want_before:
            problems.append(f"before: {before!r}, oracle {case.want_before!r}")
        audit_from = int(one("select coalesce(max(id), 0) from audit_event"))
        r = call(case.verb, case.path, {**case.body, "reason": f"E51 {case.name}"}, "admin")
        answer = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code != 200 or answer.get("status") != "applied" or answer.get("proposal_id"):
            out.find("high", f"{case.name}: answered {r.status_code} {r.text[:200]}, expected 200 status applied")
            results[case.name] = "not applied at once"
            continue
        after = case.read()
        if after != case.want_after:
            problems.append(f"after: {after!r}, oracle {case.want_after!r}")
        area, key = answer["area"], answer["key"]
        rows_ = history_of(area, key)
        if not rows_ or (rows_[0]["by_user"], rows_[0]["approved_by"]) != (str(uid["admin"]), None):
            problems.append(f"history {area}/{key}: {[(x['by_user'], x['approved_by']) for x in rows_[:1]]}")
        elif not one("select count(*) from setup_change_notice where change_id = :c and status = 'queued'",
                     c=rows_[0]["id"]):
            problems.append("the director's email is not queued")
        if not one("select count(*) from audit_event where id > :a and actor_id = :u", a=audit_from, u=str(uid["admin"])):
            problems.append("no audit row by the Administrator")
        if waiting():
            problems.append("a change is left waiting for approval")
        results[case.name] = "ok" if not problems else "; ".join(problems)
        for p in problems:
            out.find("high", f"{case.name}: {p}")
    out.metrics["kinds of change checked / correct"] = f"{len(cases)} / {sum(v == 'ok' for v in results.values())}"
    out.metrics["per kind"] = results

    # 2. the kill switch: on and off, each at once
    def gate() -> bool:
        db.rollback()
        return autonomy.gate(db, "po.issue", value=None, confidence=1.0).allowed

    open_before = gate()
    on = client.put("/api/setup/automation-kill-switch", json={"on": True, "reason": "E51 stop"}, headers=h["admin"])
    stopped = gate()
    off = client.put("/api/setup/automation-kill-switch", json={"on": False, "reason": "E51 go"}, headers=h["admin"])
    again = gate()
    out.metrics["kill switch: gate before / on / off"] = (
        f"{open_before} / {on.status_code} {not stopped} / {off.status_code} {again}"
    )
    if not open_before or on.status_code != 200 or stopped:
        out.find("high", f"the kill switch on was not immediate: {on.status_code}, gate open {stopped}")
    if off.status_code != 200 or off.json().get("status") != "applied" or not again or waiting():
        out.find("high", f"the kill switch off did not apply at once: {off.status_code} {off.text[:150]}, gate open {again}")
    switch = history_of("automation", "kill_switch")
    if [x for x in switch[:2] if x["by_user"] != str(uid["admin"]) or x["approved_by"] is not None]:
        out.find("high", f"the kill switch in the history: {[(x['by_user'], x['approved_by']) for x in switch[:2]]}")

    # 3. a reason is needed; the same value again is unchanged
    no_reason = call("put", "/api/setup/tolerances/qty_pct", {"value": "9"}, "admin")
    qty = lambda: tolerance("qty_pct")
    out.metrics["no reason / value kept"] = f"{no_reason.status_code} / {qty()}"
    if no_reason.status_code != 422 or D(qty()) != D(setting("tolerance", "qty_pct")):
        out.find("high", f"a change with no reason answered {no_reason.status_code}, value {qty()}; expected 422 and no change")
    same = call("put", "/api/setup/policies/budget_policy", {"value": "warn", "reason": "E51 same"}, "admin")
    if same.status_code != 200 or same.json().get("status") != "unchanged":
        out.find("high", f"the same value again answered {same.status_code} {same.text[:150]}, expected status unchanged")

    # 4. "Add person" never makes an Admin
    email = f"twin.{slug}@eval.example"
    body = {"email": email, "password": lib.PASSWORD, "display_name": "Twin", "role": "Admin", "reason": "E51"}
    added = client.post("/api/setup/people", json=body, headers=h["admin"])
    out.metrics["add a person as Admin"] = added.status_code
    if added.status_code != 403 or users.user_id_by_email(slug, email):
        out.find("high", f"'Add person' with the Admin role answered {added.status_code}")

    # 5. nobody changes their own access
    def own_access() -> dict[str, Any]:
        return {
            "roles": one("select string_agg(role, ',' order by role) from user_role where user_id = :u", u=uid["admin"]),
            "limit": one("select max_value from user_limit where user_id = :u and document = 'po'", u=uid["admin"]),
            "manager": one("select manager_code from org_user where code = :c", c=people[f"admin@{DOMAIN}"]["code"]),
            "login": login_works("admin"),
        }

    def own_changes() -> dict[str, Any]:
        return {
            "give yourself a role": call("post", f"/api/setup/people/{uid['admin']}/roles", {"role": "Store", "reason": "x"}, "admin"),
            "set your own limit": call("put", f"/api/setup/people/{uid['admin']}/limits", {"document": "po", "max_value": "1", "reason": "x"}, "admin"),
            "change your own manager": call("put", f"/api/setup/people/{uid['admin']}/manager", {"manager_code": ops_code, "reason": "x"}, "admin"),
            "deactivate yourself": call("post", f"/api/setup/people/{uid['admin']}/active", {"active": False, "reason": "x"}, "admin"),
        }  # fmt: skip

    mine = own_access()
    own = own_changes()
    out.metrics["own access"] = {k: v.status_code for k, v in own.items()}
    for k, v in own.items():
        if v.status_code not in (403, 409):
            out.find("high", f"an administrator may {k}: {v.status_code}")
    if own_access() != mine:
        out.find("high", f"an administrator's own access changed: {mine} -> {own_access()}")

    out.metrics["mutation checks (rule broken on purpose: caught?)"] = _mutations(
        call, own_changes, own_access, qty, waiting, out
    )
    return out


def _mutations(
    call: Any, own_changes: Callable[[], dict[str, Any]], own_access: Callable[[], dict[str, Any]],
    qty: Callable[[], Any], waiting: Callable[[], int], out: Outcome,
) -> dict[str, str]:
    import dataclasses

    from p2p.platform import setting_changes

    results: dict[str, str] = {}

    # the person a change is for may make it
    saved_check = setting_changes._check
    setting_changes._check = lambda *a, **k: dataclasses.replace(saved_check(*a, **k), person=None)  # type: ignore[assignment]
    try:
        before = own_access()
        own_changes()
        results["an administrator may change their own access"] = "caught" if own_access() != before else "NOT caught"
    finally:
        setting_changes._check = saved_check

    # a change is recorded but waits (not applied)
    saved_submit = setting_changes.submit

    def waits(db_: Any, maker: Any, kind: str, args: dict[str, Any], reason: str, **kw: Any) -> dict[str, Any]:
        return {"status": "waiting", "proposal_id": 1}

    setting_changes.submit = waits  # type: ignore[assignment]
    try:
        r = call("put", "/api/setup/tolerances/qty_pct", {"value": "7", "reason": "m"}, "admin")
        results["a change waits instead of applying"] = (
            "caught" if r.status_code != 200 or r.json().get("status") != "applied" or qty() != D("7") else "NOT caught"
        )
    finally:
        setting_changes.submit = saved_submit

    for name, verdict in results.items():
        if verdict != "caught":
            out.find("high", f"mutation '{name}' was not caught: the eval cannot tell this rule is broken")
    return results
