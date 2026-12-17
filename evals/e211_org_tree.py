"""E211: the unit tree over places, departments and cost centres agrees with the dataset's own organisation.

Independence: every expected row is read from `master/location.csv`, `master/department.csv` and
`master/cost_centre.csv`. Given a company built from those masters, then:

* each place has exactly one unit, of the kind the place is (plant, office or store; an untyped place is a plain
  location unit), linked to that place;
* each department has one unit linked to it, each cost centre has one -- and no unit is two things at once (a place and
  a set of people are different things);
* the tree has one root (the company, named after the company's short name) and every other unit reaches it;
* no place carries a kind outside the three the product accepts.
"""

import lib
import org_flow
from lib import Outcome
from sqlalchemy import text

ID = "E211"
TITLE = "Every place, department and cost centre of the dataset has one unit of its own kind, under the company"
REQUIREMENT = (
    "Plan §1.2 rows 4-5: organisational units at any depth (type and parent), with location, department and cost centre "
    "kept as distinct entities linked to a unit, not interchangeable"
)
PREFIX = "e211"
KINDS = ("plant", "office", "store", "location")


def run(ctx: object) -> Outcome:
    out = Outcome(True)
    why = org_flow.missing_masters()
    if why:
        return org_flow.skip(out, why)

    places = lib.rows("master", "location")
    departments = lib.rows("master", "department")
    cost_centres = lib.rows("master", "cost_centre")
    (company,) = lib.rows("master", "company")
    expected = (
        {(f"LOC-{p['code']}", "place", p["code"]) for p in places}
        | {(f"DEPT-{d['code']}", "department", d["code"]) for d in departments}
        | {(f"COST-{c['code']}", "cost_centre", c["code"]) for c in cost_centres}
    )

    world = org_flow.build(PREFIX)
    db = world.db
    try:
        units = {
            str(r[0]): {"name": str(r[1]), "type": str(r[2]), "parent": r[3], "place": r[4], "dept": r[5], "cc": r[6]}
            for r in db.execute(
                text(
                    "select code, name, type, parent_code, location_code, department_code, cost_centre_code from org_unit"
                )
            )
        }

        # ---- one unit per master row, linked to that row ----------------------------------------------
        missing = [code for code, _, _ in expected if code not in units]
        extra = [code for code in units if code != "ORG" and code not in {e[0] for e in expected}]
        org_flow.check(out, not missing, f"{len(missing)} master rows have no unit: {sorted(missing)[:6]}")
        org_flow.check(out, not extra, f"{len(extra)} units have no master row: {sorted(extra)[:6]}")

        wrong: list[str] = []
        for code, link, master in expected:
            unit = units.get(code)
            if unit is None:
                continue
            field = {"place": "place", "department": "dept", "cost_centre": "cc"}[link]
            if unit[field] != master:
                wrong.append(f"{code} is linked to {unit[field]}, not {master}")
            links = [unit["place"], unit["dept"], unit["cc"]]
            if sum(1 for value in links if value is not None) != 1:
                wrong.append(f"{code} carries {sum(1 for v in links if v is not None)} links: {links}")
            if link == "place" and unit["type"] not in KINDS:
                wrong.append(f"{code} is a {unit['type']}, not a place kind")
            if link == "department" and unit["type"] != "department":
                wrong.append(f"{code} is a {unit['type']}, not a department")
            if link == "cost_centre" and unit["type"] != "cost_centre":
                wrong.append(f"{code} is a {unit['type']}, not a cost centre")
        org_flow.check(out, not wrong, f"{len(wrong)} units are linked wrongly: {wrong[:4]}")

        # ---- the kind of a place is the kind the dataset gives it --------------------------------------
        kinds = {p["code"]: (p.get("type") or "").strip() or "location" for p in places}
        bad_kinds = [f"{p['code']}={p.get('type')}" for p in places if p.get("type") and p["type"] not in KINDS]
        org_flow.check(out, not bad_kinds, f"places carry a kind the product does not accept: {bad_kinds}")
        for code, kind in kinds.items():
            unit = units.get(f"LOC-{code}")
            if unit is not None and unit["type"] != kind:
                out.find("high", f"LOC-{code} is a {unit['type']}, the dataset says {kind}")
        org_flow.check(
            out,
            len(
                db.execute(
                    text("select 1 from location where type is not null and type not in ('plant','office','store')")
                ).all()
            )
            == 0,
            "a place outside the dataset carries a kind outside plant, office or store",
        )

        # ---- one root, and everything reaches it ------------------------------------------------------
        roots = [code for code, unit in units.items() if unit["parent"] is None]
        org_flow.check(out, roots == ["ORG"], f"the tree has these roots: {roots}")
        org_flow.check(
            out,
            units.get("ORG", {}).get("type") == "company",
            f"the root is a {units.get('ORG', {}).get('type')}, not the company",
        )
        org_flow.check(
            out,
            units.get("ORG", {}).get("name") == company["short_name"],
            f"the root is called {units.get('ORG', {}).get('name')}, the company is {company['short_name']}",
        )
        lost = [code for code, unit in units.items() if unit["parent"] is not None and unit["parent"] not in units]
        org_flow.check(out, not lost, f"{len(lost)} units have a parent that is not in the tree: {lost[:5]}")
        loops = [
            code
            for code in units
            if _depth(units, code) > len(units)  # walking up never reaches a root
        ]
        org_flow.check(out, not loops, f"{len(loops)} units never reach the root: {loops[:5]}")

        out.metrics["places"] = len(places)
        out.metrics["departments"] = len(departments)
        out.metrics["cost centres"] = len(cost_centres)
        out.metrics["units"] = len(units)
        out.metrics["place kinds"] = sorted(set(kinds.values()))
        out.notes.append(
            f"codes: LOC-<place>, DEPT-<department>, COST-<cost centre> and ORG for the company; "
            f"{len(units)} units for {len(expected)} master rows plus the root."
        )
    finally:
        org_flow.close(world)
    return out


def _depth(units: dict[str, dict[str, object]], code: str) -> int:
    """How far up the chain goes: more steps than there are units means it loops."""
    steps, cursor = 0, units[code]["parent"]
    while cursor is not None and steps <= len(units):
        steps += 1
        cursor = units[str(cursor)]["parent"] if str(cursor) in units else None
    return steps if cursor is not None else 0
