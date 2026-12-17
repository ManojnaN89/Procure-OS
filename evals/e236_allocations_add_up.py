"""E236: a request line split between cost centres adds up to the line to the paisa, and each part is checked
against the budget of the cost centre that will pay it.

Independence: the oracle is `master/budget.csv` and `master/cost_centre.csv`, read as plain CSV, plus the eval's own
Decimal arithmetic. The eval never asks the platform what a split should be: it shares the line itself (half up to
the paisa, the last part taking the remainder) and sums the dataset's own monthly budgets from April to today.
"""

from __future__ import annotations

import csv
from decimal import ROUND_HALF_UP, Decimal

import lib
import org_flow
from lib import World
from sqlalchemy import text

ID = "E236"
TITLE = "A line split between cost centres adds up to the line and each part's budget is checked where it is charged"
REQUIREMENT = (
    "Plan §1.9 row 1 / G7: a request line says which cost centre and GL account it spends, and the budget is checked "
    "for each part, not against the department's cost centres together"
)
PREFIX = "e236"
PAISE = Decimal("0.01")


def _csv(name: str) -> list[dict[str, str]]:
    path = lib.DATASET / "master" / f"{name}.csv"
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _split(parts: list[Decimal], total: Decimal) -> list[Decimal]:
    """The eval's own sharing: each part's fraction of the line, in paise, the last taking the remainder."""
    whole = sum(parts, Decimal(0))
    got = [
        ((total * p / whole).quantize(PAISE, rounding=ROUND_HALF_UP))
        for p in parts[:-1]
    ]
    return [*got, total - sum(got, Decimal("0.00"))]


def run(ctx: object) -> lib.Outcome:
    out = lib.Outcome(True)
    why = org_flow.missing_masters()
    if why or not (lib.DATASET / "master" / "budget.csv").is_file():
        return org_flow.skip(out, why or "the dataset has no master/budget.csv")
    from p2p.approvals import budget
    from p2p.platform import sod
    from p2p.requests import structure

    world: World = lib.build_world(PREFIX, with_stock=False)
    try:
        db = world.db
        # ---- the oracle: two cost centres of the plan, each with the account it is budgeted on ----------------
        # the budget counts from April to the end of the company's budget period (decision 12: month, quarter, year)
        basis = next((r["value"] for r in _csv("setting") if r["key"] == "budget_period"), "month")
        step = {"quarter": 2 - (lib.TODAY.month - 4) % 3, "year": (3 - lib.TODAY.month) % 12}.get(basis, 0)
        end_month = (lib.TODAY.month - 1 + step) % 12 + 1
        upto = f"{lib.TODAY.year + (lib.TODAY.month + step > 12)}-{end_month:02d}"
        budgets = [
            r
            for r in _csv("budget")
            if r["cost_centre_code"]
            and r["gl_code"]
            and r["period"][:7] >= "2026-04"
            and r["period"][:7] <= upto
        ]
        by_place: dict[tuple[str, str], Decimal] = {}
        for r in budgets:
            key = (r["cost_centre_code"], r["gl_code"])
            by_place[key] = by_place.get(key, Decimal(0)) + Decimal(r["amount"])
        centres = [r for r in _csv("cost_centre") if r["active"].lower() == "true"]
        pair: list[tuple[dict[str, str], str]] = []
        for centre in centres:  # each cost centre on the first account the plan budgets for it
            account = next((gl for (cc, gl) in by_place if cc == centre["code"]), None)
            if account is not None:
                pair.append((centre, account))
            if len(pair) == 2:
                break
        org_flow.check(
            out,
            len(pair) == 2,
            "the dataset has fewer than two cost centres with a budget",
        )
        if len(pair) < 2:
            return out
        (cc1, gl1), (cc2, gl2) = pair[0], pair[1]
        item = _csv("item")[0]
        location = next(
            r for r in _csv("location") if r["is_stock_location"].lower() == "true"
        )

        # ---- a draft request for one line of 1,000.00, and a 60/40 split on the two places -------------------
        value = Decimal("1000.00")
        db.execute(
            text(
                "insert into request (no, requester, department_code, ship_to_location, type, channel, status, "
                "total_value) values ('E236-1', null, :d, :l, 'goods', 'form', 'draft', :t)"
            ),
            {"d": cc1["department_code"], "l": location["code"], "t": value},
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, est_price, gl_code, need_by) "
                "values ('E236-1', 1, :i, 10, 'NOS', :p, :g, '2026-12-01')"
            ),
            {"i": item["code"], "p": value / 10, "g": gl1},
        )
        db.commit()
        split = structure.set_line(
            db,
            world.slug,
            "E236-1",
            1,
            [
                structure.Split(
                    cost_centre_code=cc1["code"], gl_code=gl1, pct=Decimal(60)
                ),
                structure.Split(
                    cost_centre_code=cc2["code"], gl_code=gl2, pct=Decimal(40)
                ),
            ],
            sod.user(world.logins["Requester"]),
        )

        # the parts are the eval's own 600.00 and 400.00, to the paisa, and they add up to the line
        expected = _split([Decimal(60), Decimal(40)], value)
        org_flow.check(
            out,
            [p["amount"] for p in split] == expected,
            f"the parts are {[str(p['amount']) for p in split]}, the eval's own sharing gives {[str(e) for e in expected]}",
        )
        org_flow.check(
            out,
            sum((p["amount"] for p in split), Decimal("0.00")) == value,
            "the parts do not add up to the line",
        )

        # ---- the budget of each part, from the dataset's own monthly rows ------------------------------------
        checks = budget.check_request(db, "E236-1", lib.TODAY)
        by_cc = {tuple(c.cost_centres): c for c in checks}
        for place, account, part in (
            (cc1["code"], gl1, Decimal("600.00")),
            (cc2["code"], gl2, Decimal("400.00")),
        ):
            got = by_cc.get((place,))
            org_flow.check(
                out,
                got is not None,
                f"no budget check was made against cost centre {place}",
            )
            if got is None:
                continue
            held = by_place.get((place, account), Decimal(0))
            org_flow.check(
                out,
                got.check.budget == held,
                f"cost centre {place} has a budget of {held} up to today in the dataset, the platform checked {got.check.budget}",
            )
            org_flow.check(
                out,
                got.check.requested == part,
                f"the part charged to {place} is {part}, the platform checked {got.check.requested}",
            )
        org_flow.check(
            out,
            sum((c.check.requested for c in checks if c.level != "location"), Decimal("0.00")) == value,
            "the budget checks of the parts do not add up to the request's value",
        )

        # ---- a split that does not add up is refused and leaves nothing behind -------------------------------
        refused = False
        try:
            structure.set_line(
                db,
                world.slug,
                "E236-1",
                1,
                [
                    structure.Split(
                        cost_centre_code=cc1["code"], gl_code=gl1, pct=Decimal(60)
                    ),
                    structure.Split(
                        cost_centre_code=cc2["code"], gl_code=gl2, pct=Decimal("39.99")
                    ),
                ],
                sod.user(world.logins["Requester"]),
            )
        except Exception as exc:  # noqa: BLE001 - a refusal is the answer we want
            refused = "100" in str(exc)
            db.rollback()
        org_flow.check(out, refused, "a split of 99.99% was accepted")
        org_flow.check(
            out,
            int(
                db.execute(
                    text(
                        "select count(*) from pr_line_allocation where request_no = 'E236-1'"
                    )
                ).scalar_one()
            )
            == 2,
            "the refused split changed the line's allocations",
        )

        out.metrics["cost centres"] = f"{cc1['code']}, {cc2['code']}"
        out.metrics["line value"] = str(value)
        out.notes.append(
            "The split and the budgets are the eval's own arithmetic on master/budget.csv; the platform is only asked "
            "what it did."
        )
        return out
    finally:
        org_flow.close(world)
