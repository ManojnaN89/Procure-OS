"""A company with approver tiers above the buyer, for the evals of the maker rule (C1, D43).

The demo company Apex has one Manager (owner decision, 4 December): the chain above the buyer has one person, so an order
the Manager made has nobody left to approve it. The maker rule is the same in a company with a purchase manager and a
director, and the approval rules are data, so the evals that need a person to go up to ("the maker is skipped and the
order goes up a tier") run on Apex with two more people and the earlier three-band `po` rows: up to Rs 1,00,000 only a
touchless order (the rule), to Rs 5,00,000 the purchase manager, above it the director; a price above the estimate or a
supplier's price rise is the purchase manager's.

`dataset(folder)` copies the Apex dataset with those people and rows; `roles(db)` adds the two chain roles to a company
made from it (`lib.build_world(dataset=...)`, whose chain roles come from the Apex profile).
"""

import contextlib
import csv
import dataclasses
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import lib
from sqlalchemy import text

PEOPLE = (
    {
        "code": "U08", "employee_no": "EMP0008", "name": "Sanjay Rao", "designation": "Purchase Manager",
        "email": "purchasemanager@apexpumps.example", "phone": "+91 00000 00008", "department_code": "PUR",
        "location_code": "PLT-CKN", "manager_code": "U07", "approval_limit": "500000.00", "notify_by": "both",
        "active": "true",
    },
    {
        "code": "U09", "employee_no": "EMP0009", "name": "Meera Iyer", "designation": "Director",
        "email": "director@apexpumps.example", "phone": "+91 00000 00009", "department_code": "MGT",
        "location_code": "PLT-CKN", "manager_code": "U07", "approval_limit": "99999999.00", "notify_by": "both",
        "active": "true",
    },
)  # fmt: skip
CHAIN_ROLES = (("purchase_manager", "designation", "Purchase Manager"), ("director", "designation", "Director"))
# the three-band purchase order rows, the one row for a supplier's price rise on an order (`po_amendment`) and the one for
# a price above the estimate (`price_variance`), in the dataset's column order
RULES = (
    ("PO-01", "po", "0.00", "100000.00", "ANY", "ANY", "ANY", "auto", "1", "2025-04-01", "", "ANY"),
    ("PO-02", "po", "100000.01", "500000.00", "ANY", "ANY", "ANY", "purchase_manager", "1", "2025-04-01", "", "ANY"),
    ("PO-03", "po", "500000.01", "999999999.00", "ANY", "ANY", "ANY", "director", "1", "2025-04-01", "", "ANY"),
    ("POA-01", "po_amendment", "0.00", "999999999.00", "ANY", "ANY", "ANY", "purchase_manager", "1", "2025-04-01", "", "ANY"),
    ("VAR-01", "price_variance", "0.00", "999999999.00", "ANY", "ANY", "ANY", "purchase_manager", "1", "2025-04-01", "", "ANY"),
)  # fmt: skip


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
    """The people, their roles and the rows written into a copy of the Apex dataset's master files."""
    master = folder / "master"
    header, users = _read(master / "user.csv")
    _write(master / "user.csv", header, users + [dict(p) for p in PEOPLE])
    header, user_roles = _read(master / "user_role.csv")
    added = [
        {"user_code": p["code"], "role": "manager", "scope_location": "ANY", "scope_department": "ANY"} for p in PEOPLE
    ]
    _write(master / "user_role.csv", header, user_roles + added)
    header, rules = _read(master / "approval_rule.csv")
    kept = [r for r in rules if r["document"] not in ("po", "po_amendment", "price_variance")]
    _write(master / "approval_rule.csv", header, kept + [dict(zip(header, row, strict=True)) for row in RULES])


def dataset(folder: Path) -> Path:
    """A copy of the Apex dataset with the tiers, in `folder`."""
    target = folder / "apex-tiers"
    shutil.copytree(lib.DATASET, target)
    patch(target)
    return target


def roles(db: Any) -> None:
    """The chain roles the rows name, in a company made from the dataset above."""
    for role, source, value in CHAIN_ROLES:
        db.execute(
            text("insert into approver_role (role, source, value) values (:r, :s, :v) on conflict (role) do nothing"),
            {"r": role, "s": source, "v": value},
        )
    db.commit()


@contextlib.contextmanager
def apex_with_tiers() -> Iterator[None]:
    """For evals that make their companies through `demo.reset_company` (the block harnesses): while it is open, Apex is made
    with the people, rows and chain roles above, and every other demo company as it is."""
    from p2p.platform import demo

    saved = demo.reset_company

    def reset(company: Any, dataset: Any, **kw: Any) -> Any:
        if company.slug == "apex":
            demo.ensure_dataset(dataset, company)
            patch(dataset)
            company = dataclasses.replace(company, approver_roles=[*company.approver_roles, *CHAIN_ROLES])
        return saved(company, dataset, **kw)

    demo.reset_company = reset
    try:
        yield
    finally:
        demo.reset_company = saved
