"""E222: the cost centre a manual request is charged to comes from the masters, and a chosen one wins.

Independent oracle: `master/user.csv` says which department the person is in, `master/cost_centre.csv` which cost centre
that department has at the plant (the one named after it, CC-<department>), and `master/item.csv` the item's account. The
eval asks for a stocked item, and after the storekeeper confirms, reads the purchase request's cost centre and account
against those files. Then it chooses the department's other cost centre on the form, for another item (the same item at
the same place would join the first request line), and checks that one is used instead.
"""

from typing import Any

import flow_mrp
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E222"
TITLE = "A manual request is charged to its department's cost centre and the item's account, or the one chosen"
REQUIREMENT = (
    "WP5 (G7): the cost centre is derived from the department and the place and the account from the item or its category; "
    "the purchase request raised for the shortfall carries both, and a cost centre chosen on the form overrides them"
)
PREFIX = "e222"
PLANT = flow_mrp.PLANT


def run(ctx: Any) -> Outcome:
    from p2p.agents import intake
    from p2p.platform.sod import user
    from p2p.receiving.stock import post_count
    from p2p.requests import stock_check

    out = Outcome(True)
    items = {r["code"]: r for r in lib.rows("master", "item") if r.get("stocked") == "true"}
    goods = sorted(c for c, r in items.items() if r.get("kind", "goods") != "service")
    good = goods[0]
    second_good = goods[1] if len(goods) > 1 else goods[0]
    people = {r["code"]: r for r in lib.rows("master", "user")}
    person = people[sorted({r["user_code"] for r in lib.rows("master", "user_role") if r["role"] in ("requester", "operations")})[0]]
    centres = [
        r for r in lib.rows("master", "cost_centre")
        if r["department_code"] == person["department_code"] and r["location_code"] == PLANT and r["active"] == "true"
    ]  # fmt: skip
    own = next(r["code"] for r in centres if r["code"].startswith(f"CC-{person['department_code']}"))
    other = next((r["code"] for r in centres if r["code"] != own), None)
    need = lib.D("6")

    company = flow_mrp.make(PREFIX, with_mrp=False)
    try:
        db = company.db
        asker = company.uid(company.email(person["code"]))
        store_id = company.login("store")

        def ask(item: str, chosen: str | None) -> dict[str, Any]:
            post_count(db, store_id, item, PLANT, lib.D(0), "eval set-up")
            made = intake.create_from_form(
                db, asker, [(item, need)], lib.TODAY.replace(day=28), PLANT, f"eval: {chosen or 'derived'}",
                today=lib.TODAY, cost_centre=chosen,
            )  # fmt: skip
            (mr,) = made.material_request_nos
            check_id = int(db.execute(text("select id from stock_check where mr_no = :m"), {"m": mr}).scalar_one())
            # Operations raised the request and keeps the store: someone else answers the check (the Manager, who may)
            stock_check.confirm(db, user(company.login("manager")), check_id, tenant=company.slug)
            no = (
                db.execute(
                    text(
                        "select distinct b.request_no from material_request_buy b "
                        "join material_request_line l on l.id = b.mr_line_id where l.mr_no = :m"
                    ),
                    {"m": mr},
                )
                .scalars()
                .first()
            )
            return dict(
                db.execute(
                    text(
                        "select item_code, cost_centre_code, gl_code from request_line "
                        "where request_no = :n and item_code = :i"
                    ),
                    {"n": no, "i": item},
                )
                .mappings()
                .one()
            )

        derived = ask(good, None)
        flow_mrp.check(out, derived["item_code"] == good and derived["cost_centre_code"] == own,
                       f"the derived cost centre is {derived['cost_centre_code']}, the department's own at the plant is {own}")  # fmt: skip
        flow_mrp.check(out, derived["gl_code"] == items[good]["default_gl"],
                       f"the account is {derived['gl_code']}, the item's is {items[good]['default_gl']}")  # fmt: skip

        if other is None:
            out.notes.append(f"{person['department_code']} has one cost centre at the plant: no override to test")
        else:
            chosen = ask(second_good, other)
            flow_mrp.check(out, chosen["cost_centre_code"] == other,
                           f"choosing {other} charged the request to {chosen['cost_centre_code']}")  # fmt: skip
            flow_mrp.check(out, chosen["gl_code"] == items[second_good]["default_gl"],
                           f"the account became {chosen['gl_code']}")  # fmt: skip
            out.metrics["override tested"] = other
        out.metrics["derived cost centre"] = own
        out.metrics["account"] = items[good]["default_gl"]
        out.notes.append(
            f"{person['code']} ({person['department_code']}) at {PLANT}: {own} / {items[good]['default_gl']}, then "
            f"{other} on {second_good}."
        )
    finally:
        company.close()
    return out
