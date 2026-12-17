"""E220: a person's manual request asks the store, and the purchase request comes only from the storekeeping check.

Independent oracle: the shelf is set to zero by a count the eval makes as the storekeeper, and the request asks for 25 of
an item the dataset's own `master/item.csv` names; so the shortfall is exactly 25 and the purchase request's one line
must be exactly that. The eval also knows, from `master/user.csv` and `master/cost_centre.csv`, which department the
person is in and which cost centre that department has at the plant. Before the storekeeper confirms, nothing may be set
aside and no purchase request may exist at all.
"""

from typing import Any

import flow_mrp
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E220"
TITLE = "A manual request asks the store; the purchase request comes only from the confirmed check"
REQUIREMENT = (
    "WP5: the form makes a material request of kind stock at the person's place and department, with their reason and "
    "urgency; the store check is proposed and nothing is reserved or bought; on confirmation the purchase request asks "
    "exactly the shortfall and keeps the material request's cost centre and the item's account"
)
PREFIX = "e220"
PLANT = flow_mrp.PLANT


def run(ctx: Any) -> Outcome:
    from p2p.agents import intake
    from p2p.platform.sod import user
    from p2p.receiving.stock import post_count
    from p2p.requests import stock_check

    out = Outcome(True)
    items = {r["code"]: r for r in lib.rows("master", "item") if r.get("stocked") == "true"}
    item = sorted(c for c, r in items.items() if r.get("kind", "goods") != "service")[0]
    people = {r["code"]: r for r in lib.rows("master", "user")}
    asker = [r for r in lib.rows("master", "user_role") if r["user_code"] in people and r["role"] in ("requester", "operations")]
    person = people[sorted({r["user_code"] for r in asker})[0]]
    centre = [
        r for r in lib.rows("master", "cost_centre")
        if r["department_code"] == person["department_code"] and r["location_code"] == PLANT and r["active"] == "true"
    ]  # fmt: skip
    want_centre = next(r["code"] for r in centre if r["code"].startswith(f"CC-{person['department_code']}"))
    want_gl = items[item]["default_gl"]
    need = lib.D("25")
    need_by = lib.TODAY.replace(day=28)

    company = flow_mrp.make(PREFIX, with_mrp=False)
    try:
        db = company.db
        asker_id = company.uid(company.email(person["code"]))
        store_id = company.login("store")
        store = user(store_id)
        post_count(db, store_id, item, PLANT, lib.D(0), "eval set-up")

        made = intake.create_from_form(
            db, asker_id, [(item, need)], need_by, PLANT, "eval: for the line", today=lib.TODAY
        )

        # ---- before the store looks: a material request and a proposal, never a reservation or a purchase ----------
        flow_mrp.check(out, made.status == "drafted" and len(made.material_request_nos) == 1,
                       f"the form made {made.material_request_nos}, not one material request")  # fmt: skip
        flow_mrp.check(out, made.request_nos == [], f"the form raised a purchase request by itself: {made.request_nos}")
        (mr,) = made.material_request_nos
        head = db.execute(
            text(
                "select no, source_kind, requested_by, department_code, location_code, need_by from material_request "
                "where no = :n"
            ),
            {"n": mr},
        ).mappings().one()  # fmt: skip
        flow_mrp.check(
            out,
            (head["source_kind"], head["requested_by"], head["department_code"], head["location_code"], str(head["need_by"])) ==
            ("manual", person["code"], person["department_code"], PLANT, need_by.isoformat()),
            f"the material request reads {dict(head)}",
        )  # fmt: skip
        requirement = db.execute(
            text(
                "select requirement_kind, source_kind, demand_key, qty, status from material_requirement "
                "where source_doc_no = :n"
            ),
            {"n": mr},
        ).mappings().one()  # fmt: skip
        flow_mrp.check(
            out,
            (requirement["requirement_kind"], requirement["source_kind"], requirement["status"], lib.D(requirement["qty"])) ==
            ("stock", "manual", "open", need),
            f"the requirement reads {dict(requirement)}",
        )  # fmt: skip
        flow_mrp.check(out, requirement["demand_key"] == f"manual:{head['no']}:{item}",
                       f"its key is {requirement['demand_key']}")  # fmt: skip
        waiting = stock_check.pending(db, mr_no=mr)
        flow_mrp.check(out, len(waiting) == 1 and waiting[0]["mr_no"] == head["no"],
                       f"the proposals waiting for {mr} are {[w['no'] for w in waiting]}, one is wanted")  # fmt: skip
        reserved = db.execute(
            text("select coalesce(sum(reserved_qty), 0) from material_request_line where mr_no = :m"), {"m": mr}
        ).scalar_one()
        flow_mrp.check(out, lib.D(reserved) == 0, f"{reserved} was set aside before the store confirmed (D-4)")
        bought_now = db.execute(text("select count(*) from request where source_ref = :m"), {"m": mr}).scalar_one()
        flow_mrp.check(out, bought_now == 0, "a purchase request exists before the store confirmed")

        # ---- the storekeeper confirms: the shortfall is bought, and only it --------------------------------------
        check_id = int(db.execute(text("select id from stock_check where mr_no = :m"), {"m": head["no"]}).scalar_one())
        # Operations raised the request and keeps the store: someone else answers the check (the Manager, who may)
        stock_check.confirm(db, user(company.login("manager")), check_id, tenant=company.slug)
        bought = (
            db.execute(
                text(
                    "select rl.item_code, rl.qty, rl.cost_centre_code, rl.gl_code, r.status, r.source_ref, r.owner_code "
                    "from request_line rl join request r on r.no = rl.request_no where r.source_ref = :m"
                ),
                {"m": mr},
            )
            .mappings()
            .all()
        )
        flow_mrp.check(
            out, len(bought) == 1, f"the confirmation raised {len(bought)} purchase request lines, one is wanted"
        )
        if bought:
            line = bought[0]
            flow_mrp.check(out, line["item_code"] == item and lib.D(line["qty"]) == need,
                           f"the purchase request asks {line['qty']} of {line['item_code']}, not {need} of {item}")  # fmt: skip
            flow_mrp.check(out, line["cost_centre_code"] == want_centre,
                           f"the line is charged to {line['cost_centre_code']}, {person['department_code']}'s own cost centre at the plant is {want_centre}")  # fmt: skip
            flow_mrp.check(out, line["gl_code"] == want_gl,
                           f"the line's account is {line['gl_code']}, the item's is {want_gl}")  # fmt: skip
            flow_mrp.check(out, line["source_ref"] == head["no"],
                           f"the request names {line['source_ref']}, the material request is {head['no']}")  # fmt: skip
        out.metrics["shortfall bought"] = str(need)
        out.metrics["cost centre"] = want_centre
        out.notes.append(f"{item} 25 at {PLANT}, shelf 0 by a count: one material request, one proposal, nothing reserved; "
                         f"the confirmation buys exactly 25 on {want_centre} / {want_gl}.")  # fmt: skip
    finally:
        company.close()
    return out
