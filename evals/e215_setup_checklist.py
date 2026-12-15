"""E215: the setup checklist in the main app is readiness, in order (WP2), written from the review's WP2 2.3.

There is one answer to "is this company set up": the go-live readiness check. The checklist the company works through
shows those same checks - the same codes, the same problems, the same severity - in the order it does the work, with the
area it belongs to. So a gap found in one is a gap in the other, and the checklist cannot pass what readiness refuses.
Checked through the two endpoints side by side (an independent comparison: neither is read from the other's code), the
arithmetic of its own counts, a gap planted through the admin API, and what each role may read.
"""

import json
import uuid

import env
import lib
from block1 import Checker, js
from fastapi.testclient import TestClient
from lib import Outcome
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.main import app
from p2p.masters.importer import import_masters
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token

ID = "E215"
TITLE = "The setup checklist shows exactly the readiness checks, in the order the company sets up, with its own counts right"
REQUIREMENT = (
    "Review §2.2 row 2 (a setup checklist in the main app) and §10 WP2 2.3 (over readiness.py, one source of truth); "
    "task 7.3 (readiness)"
)
PASSWORD = "correct horse battery"


def run(ctx: lib.Ctx) -> Outcome:
    env.forget_tenants("e215")
    try:
        return _run(ctx)
    finally:
        env.forget_tenants("e215")


def _run(ctx: lib.Ctx) -> Outcome:
    out = Outcome(True)
    check = Checker(out)
    lib.capture_mail()
    client = TestClient(app)
    slug = env.slug("e215")
    assert tenants.create_tenant(slug, load_reference=False).ok
    db = Session(routing.engine_for(slug))
    assert import_masters(db, lib.DATASET).rejected == []
    db.execute(text("delete from stock_opening"))  # nothing loaded yet: several areas are open
    db.commit()
    heads = {}
    for who in ("admin", "admin2"):
        uid = users.create_user(slug, f"{who}.{uuid.uuid4().hex[:6]}@eval.example", PASSWORD, who, "Admin")
        heads[who] = {"Authorization": f"Bearer {create_access_token(uid, slug, 'Admin')}"}

    def checklist(group: str = "all", who: str = "admin") -> dict:
        r = client.get("/api/setup/checklist", params={"group": group}, headers=heads[who])
        found = js(r) if r.status_code == 200 else {}
        found["_status"] = r.status_code
        return found

    def readiness(group: str = "all") -> dict:
        r = client.get("/api/company/readiness", params={"group": group}, headers=heads["admin"])
        return js(r) if r.status_code == 200 else {}

    for group in ("all", "setup", "cutover"):
        listed = checklist(group)
        report = readiness(group)
        checks = report.get("checks", [])
        areas = listed.get("areas", [])
        flat = [c for area in areas for c in area.get("checks", [])]
        check(
            listed.get("_status") == 200,
            f"the checklist answered {listed.get('_status')} for {group}",
        )
        check(
            [
                (
                    c.get("code"),
                    c.get("severity"),
                    c.get("ok"),
                    tuple(c.get("problems") or []),
                )
                for c in flat
            ]
            == [
                (
                    c.get("code"),
                    c.get("severity"),
                    c.get("ok"),
                    tuple(c.get("problems") or []),
                )
                for c in checks
            ],
            f"the checklist and readiness differ for {group}",
        )
        check(
            [area.get("code") for area in areas] == list(dict.fromkeys(c.get("code") for c in checks)),
            f"the checklist's areas are not the readiness checks in order for {group}",
        )
        check(
            (listed.get("profile") or {}).get("code") == report.get("profile"),
            f"the profile differs: {listed.get('profile')} / {report.get('profile')}",
        )
        check(listed.get("state") == report.get("state"), f"the state differs for {group}")
        check(listed.get("ready") == report.get("ready"), f"ready differs for {group}")

        counts = listed.get("counts", {})
        check(
            counts.get("areas") == len(areas),
            f"the area count is {counts.get('areas')}, there are {len(areas)}",
        )
        check(
            counts.get("done", 0) + counts.get("open", 0) == counts.get("areas"),
            f"done plus open is not the total for {group}: {counts}",
        )
        check(
            counts.get("blockers", 0) + counts.get("warnings", 0) == counts.get("open"),
            f"blockers plus warnings is not open for {group}: {counts}",
        )
        check(
            counts.get("done") == sum(1 for a in areas if a.get("ok")),
            f"done does not count the areas that are ok for {group}",
        )
        check(
            counts.get("blockers") == sum(1 for a in areas if not a.get("ok") and a.get("blocked")),
            f"blockers does not count the blocked areas for {group}",
        )
        out.metrics[f"{group} areas"] = (
            f"{counts.get('done')} of {counts.get('areas')} done, {counts.get('blockers')} blocking"
        )

    # an area's own line: ok only when every check that proves it is; blocked only by a blocker
    every = checklist()
    for area in every.get("areas", []):
        own = [c for c in area.get("checks", [])]
        check(
            area.get("ok") == all(c.get("ok") for c in own),
            f"{area.get('code')}: ok is {area.get('ok')} with checks {[(c.get('ok'), c.get('severity')) for c in own]}",
        )
        check(
            bool(area.get("blocked")) == any(not c.get("ok") and c.get("severity") == "blocker" for c in own),
            f"{area.get('code')}: blocked is {area.get('blocked')}",
        )

    # a gap shows at once, and clearing it clears the checklist. A setting an administrator changes applies at once
    # (D60), so nothing new waits; what can still wait is a change queued before D60: planted as the row it left.
    open_before = int(db.execute(text("select count(*) from audit_event")).scalar_one())
    waiting = int(
        db.execute(
            text(
                "insert into proposal (action, summary, payload, proposed_by_type, proposed_by_id, risk, "
                "required_permission) values ('setup.change', 'eval: a change queued before D60', "
                "cast(:p as jsonb), 'user', '1', 'medium', 'setup.manage') returning id"
            ),
            {"p": json.dumps({"area": "policy", "key": "combine_window_days", "value": "9"})},
        ).scalar_one()
    )
    db.commit()
    planted = next(
        (a for a in checklist().get("areas", []) if a.get("code") == "pending_changes"),
        {},
    )
    check(
        planted.get("blocked") is True and planted.get("ok") is False,
        f"the planted change is {planted}",
    )
    check(
        "pending_changes" in [c.get("code") for c in readiness().get("checks", []) if not c.get("ok")],
        "readiness does not see the planted change",
    )
    db.execute(text("update proposal set status = 'rejected' where id = :i"), {"i": waiting})
    db.commit()
    cleared = next(
        (a for a in checklist().get("areas", []) if a.get("code") == "pending_changes"),
        {},
    )
    check(cleared.get("blocked") is False, f"the rejected change still blocks: {cleared}")

    # reading writes nothing; only the setup people and auditors read it
    read_before = int(db.execute(text("select count(*) from audit_event")).scalar_one())
    checklist()
    readiness()
    check(
        int(db.execute(text("select count(*) from audit_event")).scalar_one()) == read_before,
        "reading the checklist or readiness wrote audit rows",
    )
    check(open_before > 0, "the company wrote no audit row at all while it was made")
    store = users.create_user(slug, f"store.{uuid.uuid4().hex[:6]}@eval.example", PASSWORD, "Store", "Store")
    as_store = {"Authorization": f"Bearer {create_access_token(store, slug, 'Store')}"}
    check(
        checklist(who="admin")["_status"] == 200,
        "the administrator could not read the checklist",
    )
    check(
        client.get("/api/setup/checklist", headers=as_store).status_code == 403,
        "the store read the checklist",
    )
    check(
        client.get("/api/setup/checklist", params={"group": "nope"}, headers=heads["admin"]).status_code == 422,
        "an unknown group is not 422",
    )
    db.close()
    return out
