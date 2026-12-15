"""E221: a request that mixes what the store can supply with a service makes one material request and one purchase request.

Independent oracle: the dataset's `master/item.csv` says which items are stocked goods and which is a service (kind
`service`, `stocked` false). The eval asks for one of each and knows, before anything runs, that only the good may reach
the store and only the service may be bought at once; the service must never appear on a material request, and the good
must not appear on a purchase request until the store has looked.
"""

from typing import Any

import flow_mrp
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E221"
TITLE = "A mixed request makes one material request for the store and one purchase request for the service"
REQUIREMENT = (
    "WP4/WP5: a service or non-stock need skips the store entirely (it is bought), a stocked need asks the store, and one "
    "submission that holds both makes exactly one material request and one purchase request, for the same person and place"
)
PREFIX = "e221"
PLANT = flow_mrp.PLANT


def run(ctx: Any) -> Outcome:
    from p2p.agents import intake
    from p2p.requests import stock_check

    out = Outcome(True)
    items = {r["code"]: r for r in lib.rows("master", "item")}
    services = sorted(c for c, r in items.items() if r.get("kind") == "service")
    goods = sorted(c for c, r in items.items() if r.get("stocked") == "true" and r.get("kind", "goods") != "service")
    if not services:
        out.notes.append("the dataset has no service item: nothing to mix")
        return out
    service, good = services[0], goods[0]
    people = {r["code"]: r for r in lib.rows("master", "user")}
    asker = sorted({r["user_code"] for r in lib.rows("master", "user_role") if r["role"] in ("requester", "operations")})
    person = people[asker[0]]

    company = flow_mrp.make(PREFIX, with_mrp=False)
    try:
        db = company.db
        made = intake.create_from_form(
            db,
            company.uid(company.email(person["code"])),
            [(good, lib.D("4")), (service, lib.D("1"))],
            lib.TODAY.replace(day=28),
            PLANT,
            "eval: one of each",
            today=lib.TODAY,
        )

        flow_mrp.check(out, made.status == "drafted", f"the mixed request came back {made.status}: {made.message}")
        flow_mrp.check(out, len(made.material_request_nos) == 1 and len(made.request_nos) == 1,
                       f"the mixed request made {made.material_request_nos} material and {made.request_nos} purchase requests, one of each is wanted")  # fmt: skip
        (mr,) = made.material_request_nos
        (no,) = made.request_nos
        asked = {
            str(r[0])
            for r in db.execute(text("select item_code from material_request_line where mr_no = :m"), {"m": mr})
        }
        flow_mrp.check(out, asked == {good}, f"the store was asked for {sorted(asked)}, only {good} can come from it")
        bought = {
            str(r[0]) for r in db.execute(text("select item_code from request_line where request_no = :n"), {"n": no})
        }
        flow_mrp.check(out, bought == {service}, f"the purchase request holds {sorted(bought)}, only {service} may be bought now")  # fmt: skip
        kinds = {
            str(r[0]): str(r[1])
            for r in db.execute(
                text("select item_code, requirement_kind from material_requirement where source_doc_no = :m"), {"m": mr}
            )
        }
        flow_mrp.check(out, kinds.get(good) == "stock", f"{good}'s requirement is {kinds.get(good)}, not stock")
        flow_mrp.check(
            out, stock_check.pending(db, mr_no=mr) != [], "the store was not asked to check the stocked line"
        )
        reserved = db.execute(
            text("select coalesce(sum(reserved_qty), 0) from material_request_line where mr_no = :m"), {"m": mr}
        ).scalar_one()
        flow_mrp.check(out, lib.D(reserved) == 0, f"{reserved} was set aside without the storekeeper confirming")

        # ---- the service is a purchase request of its own, at the person's place and department -----------------
        head = db.execute(
            text("select type, ship_to_location, department_code, requester from request where no = :n"), {"n": no}
        ).mappings().one()  # fmt: skip
        flow_mrp.check(out, (head["ship_to_location"], head["department_code"], head["requester"]) == (PLANT, person["department_code"], person["code"]),
                       f"the purchase request reads {dict(head)}")  # fmt: skip
        out.metrics["material requests"] = len(made.material_request_nos)
        out.metrics["purchase requests"] = len(made.request_nos)
        out.notes.append(f"{good} 4 asked of the store, {service} 1 bought: one of each, nothing reserved.")
    finally:
        company.close()
    return out
