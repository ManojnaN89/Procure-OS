"""Shared setup for the WP11 evals (E252-E255): a demo company, its plan read from the dataset's own files, and the
numbers no agent may change.

The company is the Apex demo as `demo reset` leaves it: masters and stock from the dataset, the production plan imported
from `inputs/` and the store check proposed on it. The oracles read `inputs/`, `erp/`, `changes/` and `truth/`; they never
read the platform's own formulas.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import flow_mrp
import lib

Dataset = "apex"
check = flow_mrp.check
skip = flow_mrp.skip


def make(prefix: str) -> flow_mrp.Company:
    """The demo company in setup, with the dataset's stock and its production plan imported (the store check proposed)."""
    return flow_mrp.make(prefix, with_mrp=False)


def pin(day: date) -> None:
    from p2p.formulas.calendar import pin_today

    pin_today(day)


def unpin() -> None:
    """Back to the day the evals run on (their environment pins it): clearing the pin would hand the next eval the
    machine's own date."""
    from p2p.formulas.calendar import pin_today

    pin_today(lib.TODAY)


def plan_rows() -> list[dict[str, str]]:
    """The production plan the company was built from (`inputs/production_order.csv`), as the plain file says."""
    return lib.rows("inputs", "production_order")


def shortfall_of(order_no: str) -> dict[str, str]:
    """What the dataset's own truth says each order is short of, item -> quantity (scenario A0, before any step)."""
    out: dict[str, str] = {}
    for row in lib.rows("truth", "truth_stock_requests"):
        if (
            row["scenario"] == "A0"
            and row["step"] == "base"
            and row["order_no"] == order_no
        ):
            for part in row["lines"].split(";"):
                item, _, qty = part.partition(":")
                out[item] = qty
    return out


def truth_position() -> dict[tuple[str, str], dict[str, str]]:
    """The dataset's truth of the stock position at the reset, per item and place."""
    return {
        (r["item_code"], r["location_code"]): r
        for r in lib.rows("truth", "truth_stock_position")
        if r["scenario"] == "A0" and r["step"] == "reset"
    }


def department_head(department: str | None = None) -> str:
    """The person who answers for a department, from the masters (`department.head_user`)."""
    wanted = department or lib.department()
    return next(
        r["head_user"] for r in lib.rows("master", "department") if r["code"] == wanted
    )


def manager_of(person: str) -> str | None:
    """The person's manager, from the masters (`user.manager_code`)."""
    found = next((r for r in lib.rows("master", "user") if r["code"] == person), None)
    return str(found["manager_code"]) if found and found["manager_code"] else None


def signals(company: flow_mrp.Company, now: Any = None) -> dict[str, int]:
    """Run the trigger sweep and return its counts."""
    from p2p.agents import triggers

    return triggers.sweep(company.db, company.slug, now)


def signal_tasks(company: flow_mrp.Company) -> list[dict[str, Any]]:
    from p2p.agents import triggers

    return triggers.open_signals(company.db)


def grounded(company: flow_mrp.Company, today: date) -> dict[str, Any]:
    """The numbers no signal may change: what was asked for, ordered, set aside, and the prices in force."""
    db = company.db
    from sqlalchemy import text

    db.rollback()
    return {
        "requests": int(db.execute(text("select count(*) from request")).scalar_one()),
        "order_lines": int(
            db.execute(text("select count(*) from po_line")).scalar_one()
        ),
        "set_aside": str(
            db.execute(
                text("select coalesce(sum(reserved_qty), 0) from material_request_line")
            ).scalar()
        ),
        "prices": int(
            db.execute(text("select count(*) from price_record")).scalar_one()
        ),
        "quotes": int(db.execute(text("select count(*) from quote")).scalar_one()),
    }


def change_folder(scenario: str) -> Path:
    return lib.DATASET / "changes" / scenario


def confirm_all(company: flow_mrp.Company) -> list[dict[str, Any]]:
    """The storekeeper answers every stock check waiting (a superseded one is replaced and answered in its turn)."""
    from p2p.platform.sod import user
    from p2p.requests import stock_check
    from sqlalchemy import text

    done: list[dict[str, Any]] = []
    for _ in range(50):
        waiting = stock_check.pending(company.db)
        if not waiting:
            break
        for proposal in waiting:
            check_id = company.db.execute(
                text("select id from stock_check where no = :n"),
                {"n": str(proposal["no"])},
            ).scalar()
            if check_id is None:
                continue
            try:
                done.append(
                    stock_check.confirm(
                        company.db,
                        user(company.login("store")),
                        int(check_id),
                        tenant=company.slug,
                    )
                )
            except stock_check.Stale:
                company.db.rollback()
    return done


@dataclass(frozen=True)
class Changed:
    doc_no: str
    what: str


def changed_rows(scenario: str) -> list[Changed]:
    """What the change folder says moved, read as the plain file it is (the oracle of a plan change)."""
    folder = change_folder(scenario)
    plan = {r["order_no"]: r for r in plan_rows()}
    out: list[Changed] = []
    for row in list(
        csv.DictReader(
            (folder / "production_order.csv").open(encoding="utf-8-sig", newline="")
        )
    ):
        before = plan.get(row["order_no"])
        if before is None:
            out.append(Changed(row["order_no"], "new"))
        elif before["need_by"] != row["need_by"]:
            out.append(
                Changed(
                    row["order_no"],
                    "earlier" if row["need_by"] < before["need_by"] else "later",
                )
            )
    return out


def money(value: str | Decimal | None) -> Decimal:
    return lib.D(value)
