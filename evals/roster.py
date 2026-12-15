"""The Apex company with the people the older journeys (E34) act as: a Production Manager, a Plant Head, a Storekeeper,
a Quality Inspector and an AP Executive beside the four working roles, and above the buyer a Purchase Manager and a
Director (`tiers.py`). Requests above Rs 50,000 go to the Plant Head, above Rs 1,00,000 to the Director (rules and roles are
data). The people are the ones the tests' `legacy_roster` names.
"""

import csv
import dataclasses
import sys
from pathlib import Path
from typing import Any

import lib
import tiers

sys.path.insert(0, str(lib.ROOT / "tests"))
import legacy_roster  # noqa: E402

PLANT_HEAD_ROLE = ("plant_head", "designation", "Plant Head")
EXTRA = ("U02", "U04", "U12", "U14", "U15")  # store, ap, quality, production, plant head (the chain people come from tiers)


def _read(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def _write(path: Path, header: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)


def patch(folder: Path) -> None:
    """Tiers first, then the extra people and the request rows."""
    tiers.patch(folder)
    everyone = legacy_roster.PEOPLE
    legacy_roster.PEOPLE = tuple(p for p in everyone if p[0] in EXTRA)  # type: ignore[assignment]
    try:
        legacy_roster.add_people(folder)
    finally:
        legacy_roster.PEOPLE = everyone
    master = folder / "master"
    header, rules = _read(master / "approval_rule.csv")
    for r in rules:
        if r["document"] == "request" and r["approver_chain"] == "manager" and r["department_code"] == "ANY":
            r["approver_chain"] = "plant_head" if lib.D(r["max_value"]) <= 100000 else "director"
    _write(master / "approval_rule.csv", header, rules)


def company(demo: Any, name: str = "apex") -> Any:
    """The demo company with the chain roles those rows name, and its Autopilot off (the person-confirmed flow)."""
    base = demo.company(name)
    data = dict(base.data)
    policy = data.get("autopilot_policy")
    if policy:
        data["autopilot_policy"] = {**policy, "enabled": False}
    return dataclasses.replace(
        base, data=data, approver_roles=[*base.approver_roles, *tiers.CHAIN_ROLES, PLANT_HEAD_ROLE]
    )
