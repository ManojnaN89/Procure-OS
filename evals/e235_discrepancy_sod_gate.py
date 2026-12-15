"""E235: a correction opens a case and a count a second person decides; nobody confirms their own check; the gate is off.

Independence: written from WP6, G11, G12 and G13 and the dataset. The check is the demo's own plan proposal; the
correction is this eval's (the bearing counted at thirty against the generator's A0 shelf of forty). The arithmetic in
this file: the balance stays at forty until a second storekeeper approves the count, and then it is thirty; the person
who asked for the material cannot confirm its check; the automation gate for a confirmation is at `propose` (a person).

Read back: `POST /api/store-checks/{no}/lines/{line}/correct`, `GET /api/inventory/count-proposals`, `POST
/api/inventory/count-proposals/{id}/decide`, `POST /api/store-checks/{no}/confirm`, and the stock the company holds.
"""

from decimal import Decimal
from typing import Any

import block1 as b
import env
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E235"
TITLE = (
    "A correction opens a case and a count a second person approves; no one confirms their own check; the gate is off"
)
REQUIREMENT = (
    "WP6, G11, G12 and G13: a correction raises a discrepancy case and a count proposal; only the approval of a second "
    "person (through the stock count) changes the balance; the requester cannot confirm; `stock_check.confirm` is off"
)
PREFIX = "e235"
CKN = "PLT-CKN"
ITEM = "RM-06"  # the bearing: the generator's A0 shelf is forty
D = Decimal
COUNTED = D(30)


def run(ctx: Any) -> Outcome:
    env.forget_tenants(PREFIX)
    try:
        return _run(ctx)
    finally:
        env.forget_tenants(PREFIX)


def _run(ctx: Any) -> Outcome:
    from fastapi.testclient import TestClient

    from p2p.main import app
    from p2p.platform import routing, tenants, users
    from p2p.platform.tokens import create_access_token
    from p2p.requests import demand

    out = Outcome(True)
    check = b.Checker(out)
    lib.capture_mail()
    world = lib.build_world(PREFIX)
    try:
        client = TestClient(app)
        report = demand.import_demand(world.db, lib.DATASET, tenant=world.slug)
        check(report.rejected == [], f"the dataset's demand was not loaded: {report.rejected[:3]}")
        books = D(
            next(
                r["usable"]
                for r in lib.rows("truth", "truth_stock_position")
                if r["scenario"] == "A0" and r["step"] == "reset" and r["item_code"] == ITEM
            )
        )
        check(books == D(40), f"the bearing's A0 shelf is {books}, expected 40 (self-check)")

        # the gate: the decision type exists and leaves a confirmation to a person
        level = world.db.execute(
            text("select level from autonomy_setting where decision_type = 'stock_check.confirm'")
        ).scalar()
        check(
            level == "propose",
            f"`stock_check.confirm` is {level}, expected 'propose': Phase 1 never confirms by itself",
        )

        # a count difference worth more than the company's automatic limit waits for a second person (a smaller one is
        # posted at once): the limit is a policy this eval sets below the value of ten bearings
        world.db.execute(
            text("insert into org_setting (key, value, description) values ('count_auto_value', '1', 'eval E235') "
                 "on conflict (key) do update set value = '1'")
        )  # fmt: skip
        world.db.commit()
        mo1 = _propose(client, world)
        line = next(ln for ln in mo1["lines"] if ln["item_code"] == ITEM)
        check(D(line["usable"]) == books, f"the check shows {line['usable']} usable, expected {books}")

        # when the storekeeper corrects the line down, with a reason
        corrected = client.post(
            f"/api/store-checks/{mo1['no']}/lines/{line['mr_line_id']}/correct",
            headers=world.headers("Store"),
            json={"counted": str(COUNTED), "reason": "ten bearings are missing from the rack"},
        )
        check(corrected.status_code == 200, f"the correction answered {corrected.status_code}: {corrected.text[:300]}")

        # then the balance is untouched, a case waits and a count waits for a second person
        check(_shelf(world) == books, f"the correction moved the balance to {_shelf(world)}, expected {books}")
        case = world.db.execute(text("select title from task where kind = 'stock_discrepancy'")).scalars().first()
        check(bool(case) and ITEM in str(case), f"no discrepancy case names {ITEM}: {case!r}")
        proposals = client.get("/api/inventory/count-proposals", headers=world.headers("Store")).json()["proposals"]
        mine = [p for p in proposals if p["item_code"] == ITEM]
        if not check(len(mine) == 1, f"{len(mine)} count proposals for {ITEM}, expected one"):
            return out
        proposal = mine[0]
        check(
            (D(proposal["books_qty"]), D(proposal["counted_qty"])) == (books, COUNTED),
            f"the count proposal says {proposal['books_qty']} on the books and {proposal['counted_qty']} counted",
        )

        # the person who counted may not approve it
        mine_decision = client.post(
            f"/api/inventory/count-proposals/{proposal['id']}/decide",
            headers=world.headers("Store"),
            json={"decision": "approve"},
        )
        check(
            mine_decision.status_code == 422,
            f"the storekeeper approving their own count answered "
            f"{mine_decision.status_code}: {mine_decision.text[:200]}",
        )
        check(_shelf(world) == books, "a refused approval changed the balance")

        # a second storekeeper approves it, and the balance becomes the counted figure, once
        other = users.create_user(
            world.slug, f"store2{world.slug[-4:]}@eval.example", lib.PASSWORD, "Store Two", "Store"
        )
        headers = {"Authorization": f"Bearer {create_access_token(other, world.slug, 'Store')}"}
        decided = client.post(
            f"/api/inventory/count-proposals/{proposal['id']}/decide", headers=headers,
            json={"decision": "approve", "note": "count checked"},
        )  # fmt: skip
        check(
            decided.status_code == 200,
            f"the second storekeeper's approval answered {decided.status_code}: {decided.text[:300]}",
        )
        check(_shelf(world) == COUNTED, f"the balance is {_shelf(world)} after the approval, expected {COUNTED}")

        # and the person who asked for the material cannot confirm its check
        fresh = _propose(client, world)
        world.db.execute(
            text("update material_request set created_by = :by, source_kind = 'manual' where no = :m"),  # a store person's own request, not the ERP's demand
            {"by": f"user:{world.logins['Store']}", "m": fresh["mr_no"]},
        )
        world.db.commit()
        own = client.post(f"/api/store-checks/{fresh['no']}/confirm", headers=world.headers("Store"))
        check(
            own.status_code == 409 and "segregation of duties" in own.text,
            f"the requester confirming their own check answered {own.status_code}: {own.text[:200]}",
        )
        theirs = client.post(f"/api/store-checks/{fresh['no']}/confirm", headers=headers)
        check(
            theirs.status_code == 200,
            f"another storekeeper confirming answered {theirs.status_code}: {theirs.text[:300]}",
        )
        out.metrics.update({"checks": check.done, "failed": len(check.failed), "counted": COUNTED})
        out.notes.append(
            "The count proposal is a row of its own; approving it is the only path that writes the balance, and it goes "
            "through the stock count service (one audited adjustment)."
        )
        return out
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(world.slug)


def _propose(client: Any, world: lib.World) -> dict[str, Any]:
    asked = client.post("/api/material-requests/check", headers=world.headers("Store"), json={})
    assert asked.status_code == 200, asked.text
    proposals = client.get("/api/store-checks", headers=world.headers("Store")).json()
    return next(p for p in proposals if str(p.get("order_no")) == "PRO-CKN-2627-00001")


def _shelf(world: lib.World) -> Decimal:
    found = world.db.execute(
        text("select on_hand from stock_level where item_code = :i and location_code = :l"), {"i": ITEM, "l": CKN}
    ).scalar_one()
    return D(found)
