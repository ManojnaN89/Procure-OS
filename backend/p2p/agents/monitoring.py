"""The monitoring capability's rules (task 11.3): the plain things that are stuck and must reach a person.

Four items, found by rule and never by a model: a stock check nobody confirmed, a check the store confirmed lower than
the books (a discrepancy nobody counted), a draft request nobody submitted, and a background job that failed. Nothing is
written here: each item is a row of the exceptions screen by the same shape every other stuck item has, so the hourly
case sweep (`platform/exception_cases.py`) gives it one case, an owner, a deadline counted in working days on the
business calendar and the one manager escalation path — the same path an approval or a demand change takes, never a
second one. The item goes away when the cause does and the sweep then completes the case by itself.

The failed job is already a case (`task` kind `job_failed`, opened by the worker's last attempt,
`platform/exception_cases.py::open_job_failure`, shown by `exceptions._job_failed`); monitoring reuses it and does not
raise a second one. No agent per item: this is the monitoring capability's whole rule set, one module.

The `monitoring` capability's switch (`agents/capabilities.py`) governs its model work, of which there is none yet; its
rows are plain data like the alerts, so a company can use them with the capability off.
"""

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST, BusinessCalendar, business_today
from p2p.formulas.kpis import working_days_between
from p2p.formulas.money import format_inr
from p2p.formulas.words import count
from p2p.platform import reference, settings

log = logging.getLogger(__name__)
KINDS = ("draft_request", "stock_check_unconfirmed", "stock_discrepancy")
UNCONFIRMED_DAYS = "1"  # a check nobody answered within a working day
DRAFT_DAYS = "2"  # a draft nobody submitted within two working days


@dataclass(frozen=True)
class Item:
    """One stuck thing, in the shape the exceptions screen shows: who acts, what they do, and since when."""

    kind: str
    ref: str
    reason: str
    owner: str
    next_step: str
    since: date
    link: str
    act: str | None = None
    people: frozenset[str] = frozenset()
    not_by: frozenset[str] = frozenset()
    see: tuple[str, ...] = field(default_factory=tuple)


def _waited(since: date, today: date, calendar: BusinessCalendar) -> int:
    return working_days_between(since, today, calendar)


def _unconfirmed_checks(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Item]:
    """A check the store was asked to answer and has not: the stock stays unreserved and nothing is bought."""
    days = settings.number(db, "stock_check_due_days", UNCONFIRMED_DAYS)
    for r in db.execute(
        text(
            "select c.no, c.mr_no, c.as_of, m.location_code, m.order_no, m.source_kind, "
            "(select count(*) from stock_check_line l where l.check_id = c.id and l.uncovered > 0) as short "
            "from stock_check c join material_request m on m.no = c.mr_no where c.status = 'proposed' order by c.no"
        )
    ).mappings():
        if _waited(r["as_of"], today, calendar) < days:
            continue
        yield Item(
            "stock_check_unconfirmed", str(r["no"]),
            f"Stock check {r['no']} for {r['order_no'] or r['mr_no']} at {r['location_code']} has waited "
            f"{count(_waited(r['as_of'], today, calendar), 'working day')} for the store: "
            f"{count(int(r['short']), 'line')} would be short",
            "Store", "Confirm the check, or correct what the shelf really holds and confirm it",
            r["as_of"], f"#/store-check/{r['no']}", act="material.manage",
            see=("material.manage", "stock.view"), people=frozenset(),
        )  # fmt: skip


def _discrepancies(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Item]:
    """A check the store confirmed with a correction: the shelf held less than the books, and nobody has counted it.
    A stock count by a second person is the only thing that changes a balance (`receiving/stock.post_count`), so the row
    lasts only until a count of that item at that place is posted on or after the day the check was taken."""
    for r in db.execute(
        text(
            "select c.no, c.mr_no, m.location_code, c.as_of, c.confirmed_by, c.correction_reason, m.order_no, "
            "(select string_agg(distinct l.item_code, ', ' order by l.item_code) from stock_check_line l "
            " where l.check_id = c.id and l.counted_qty is not null) as items, "
            "(select string_agg(distinct l.counted_qty::text, ', ') from stock_check_line l "
            " where l.check_id = c.id and l.counted_qty is not null) as counted "
            "from stock_check c join material_request m on m.no = c.mr_no "
            "where c.status = 'corrected' order by c.no"
        )
    ).mappings():
        counted_since = db.execute(
            text(
                "select 1 from stock_movement mv where mv.type = 'adjust' and mv.ref_doc = 'stock count' "
                "and mv.location_code = :l and mv.item_code = any(string_to_array(:i, ', ')) and mv.date >= :d limit 1"
            ),
            {"l": r["location_code"], "i": r["items"], "d": r["as_of"]},
        ).first()
        if counted_since is not None:
            continue  # a person counted the shelf: the books are right again
        who = str(r["confirmed_by"] or "")
        not_by = frozenset({who.split(":")[1]}) if who.startswith("user:") else frozenset()
        yield Item(
            "stock_discrepancy", str(r["no"]),
            f"Stock check {r['no']} at {r['location_code']} found less than the books for {r['items']} "
            f"(counted {r['counted']}): {r['correction_reason'] or 'no reason given'}; nobody has counted it since",
            "Store (not who confirmed the check)", "Count the shelf and post the count, or send it to the store manager",
            r["as_of"], f"#/store-check/{r['no']}", act="stock.adjust",
            see=("stock.view", "stock.adjust", "material.manage"), not_by=not_by,
        )  # fmt: skip


def _drafts(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Item]:
    """A draft request nobody submitted: a restock the platform raised for its owner, or a request a person started.
    The owner is the person the request names, so a platform draft reaches the person who answers for it."""
    days = settings.number(db, "draft_age_days", DRAFT_DAYS)
    for r in db.execute(
        text(
            "select r.no, r.created_at, r.total_value, r.ship_to_location, r.source_ref, "
            "coalesce(r.owner_code, r.requester) as person, "
            "(select count(*) from request_line l where l.request_no = r.no and l.status <> 'cancelled') as lines "
            "from request r where r.status = 'draft' order by r.created_at, r.no"
        )
    ).mappings():
        since = r["created_at"].astimezone(IST).date()
        if _waited(since, today, calendar) < days:
            continue
        person = str(r["person"] or "")
        yield Item(
            "draft_request", str(r["no"]),
            f"Draft request {r['no']} ({count(int(r['lines']), 'line')}, value {format_inr(r['total_value'])}) "
            f"has waited {count(_waited(since, today, calendar), 'working day')} to be submitted",
            "Its owner", "Submit it for approval, change it, or cancel it",
            since, f"#/requisitions/{r['no']}", act="request.submit",
            see=("request.view", "request.create", "request.submit"),
            people=frozenset({person}) if person else frozenset(),
        )  # fmt: skip


DETECTORS = (_unconfirmed_checks, _discrepancies, _drafts)


def items(db: Session, today: date | None = None, calendar: BusinessCalendar | None = None) -> list[Item]:
    """Every monitoring item of the company today. Read only; one broken rule never hides the others."""
    today = today or business_today()
    calendar = calendar or reference.calendar_for(db)
    out: list[Item] = []
    for detect in DETECTORS:
        try:
            out.extend(detect(db, today, calendar))
        except Exception:  # noqa: BLE001 - the exceptions screen must not fail for one rule
            db.rollback()
            log.warning("monitoring rule %s failed", detect.__name__, exc_info=True)
    return out
