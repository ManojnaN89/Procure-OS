"""Savings opportunities for the Purchase Manager: six kinds, each worked out by code from our own orders (rules and the
conservative way each saving is counted: `formulas/savings.py`), and "Assign", which gives one to a buyer as a task.

Everything here reads the last twelve months of issued orders. Nothing is estimated by a model, and a figure we cannot
base on our own data is left empty rather than guessed.
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas import savings as rules
from p2p.formulas.money import format_inr
from p2p.orders import contracts as contract_usage
from p2p.orders.reassign import buyers
from p2p.orders.spend import placed_lines
from p2p.platform import audit, reference, settings, tasks
from p2p.platform.reports import market_price
from p2p.platform.rows import rows as _rows
from p2p.platform.sod import user

KINDS = {
    "off_contract": "Off-contract spend",
    "price_creep": "Price creep",
    "several_suppliers": "Same item, several prices",
    "combine_orders": "Small orders to combine",
    "single_source": "Single source",
    "near_ceiling": "Contract near its ceiling",
}
TASK_KIND = "savings_opportunity"
WINDOW_DAYS = 365
DEFAULT_TASK_DAYS = "5"


class AssignError(Exception):
    """The opportunity cannot be assigned (gone, no such buyer, already with a buyer)."""

    status = 409


def _setting(db: Session, key: str, default: Decimal) -> Decimal:
    return settings.number(db, key, str(default))


def _buys(db: Session, locations: list[str] | None, today: date) -> dict[tuple[str, str], list[rules.Buy]]:
    """The last twelve months' order lines per (item, unit)."""
    out: dict[tuple[str, str], list[rules.Buy]] = defaultdict(list)
    for line in placed_lines(db, locations, today - timedelta(days=WINDOW_DAYS), today):
        if not line["item_code"] or not line["uom"] or Decimal(line["qty"]) <= 0:
            continue
        out[(line["item_code"], line["uom"])].append(
            rules.Buy(
                line["no"],
                line["supplier_code"],
                Decimal(line["qty"]),
                Decimal(line["unit_price"]),
                line["ordered_on"],
                Decimal(line["taxable"]),
                line["source"] == "contract",
            )  # fmt: skip
        )
    return out


def _names(db: Session) -> tuple[dict[str, str], dict[str, str]]:
    items = {r["code"]: r["name"] for r in _rows(db, "select code, name from item")}
    suppliers = {
        r["code"]: r["name"] for r in _rows(db, "select code, coalesce(trade_name, legal_name) as name from supplier")
    }
    return items, suppliers


def _contracted_items(db: Session) -> set[str]:
    """Items that have a price on an active contract today (buying them off it is a compliance matter)."""
    return {
        r["item_code"]
        for r in _rows(
            db, "select distinct item_code from price_record where contract_code is not null and status = 'active'"
        )
        if r["item_code"]
    }


def _freight(db: Session, po_nos: list[str]) -> dict[str, Decimal]:
    """Freight and packing the supplier quoted for each order's request (the latest quote revision)."""
    found = _rows(
        db,
        """select p.no, coalesce(q.freight, 0) + coalesce(q.packing_forwarding, 0) as amount
           from po p join lateral (select freight, packing_forwarding from quote q where q.rfq_no = p.rfq_no
              and q.supplier_code = p.supplier_code order by revision desc limit 1) q on true
           where p.no = any(:nos)""",
        nos=po_nos,
    )
    return {r["no"]: Decimal(r["amount"]) for r in found}


def _key(kind: str, subject: str) -> str:
    return f"{kind}:{subject}"


def _row(
    kind: str, subject: str, label: str, spend: Decimal, saving: Decimal | None, how: str, **extra: Any
) -> dict[str, Any]:
    return {
        "key": _key(kind, subject), "kind": kind, "kind_label": KINDS[kind], "subject": label,
        "spend": str(spend.quantize(rules.PAISE)), "saving": None if saving is None else str(saving),
        "how": how, **extra,
    }  # fmt: skip


def collect(db: Session, locations: list[str] | None, today: date) -> list[dict[str, Any]]:
    """Every opportunity, the biggest possible saving first (those with no figure last)."""
    items, suppliers = _names(db)
    buys = _buys(db, locations, today)
    contracted = _contracted_items(db)
    min_orders = int(_setting(db, "opportunity_off_contract_orders", Decimal(rules.OFF_CONTRACT_MIN_ORDERS)))
    creep = _setting(db, "opportunity_price_creep_pct", rules.PRICE_CREEP_PCT)
    min_spend = _setting(db, "opportunity_single_source_spend", rules.SINGLE_SOURCE_MIN_SPEND)
    out: list[dict[str, Any]] = []
    for (item, uom), lines in sorted(buys.items()):
        label = f"{items.get(item) or item}"
        spend = sum((b.spend for b in lines), Decimal(0))
        if item not in contracted and rules.is_off_contract(lines, min_orders):
            saving, how = rules.off_contract_saving(lines)
            if saving > 0:
                n = len({b.po_no for b in lines})
                out.append(_row("off_contract", item, f"{label} · bought {n} times, no contract", spend, saving, how,
                                item_code=item))  # fmt: skip
        by_supplier: dict[str, list[rules.Buy]] = defaultdict(list)
        for b in lines:
            by_supplier[b.supplier].append(b)
        for supplier, mine in sorted(by_supplier.items()):
            found = rules.price_creep(mine, creep)
            if found:
                saving, rise, how = found
                out.append(_row("price_creep", f"{item}:{supplier}",
                                f"{label} · {suppliers.get(supplier) or supplier} · up {rise}%",
                                sum((b.spend for b in mine), Decimal(0)), saving, how, item_code=item,
                                supplier_code=supplier))  # fmt: skip
            run = rules.combinable_orders(mine, rules.COMBINE_DAYS, rules.COMBINE_MIN_ORDERS)
            if run:
                freight = _freight(db, sorted({b.po_no for b in run}))
                saving_c, how_c = rules.combine_saving(list(freight.values()))
                n = len({b.po_no for b in run})
                out.append(_row("combine_orders", f"{item}:{supplier}",
                                f"{label} · {suppliers.get(supplier) or supplier} · {n} orders within "
                                f"{rules.COMBINE_DAYS} days", sum((b.spend for b in run), Decimal(0)), saving_c, how_c,
                                item_code=item, supplier_code=supplier))  # fmt: skip
        several = rules.several_suppliers_saving(lines)
        if several:
            saving_s, how_s = several
            if saving_s > 0:
                n = len({b.supplier for b in lines})
                out.append(_row("several_suppliers", item, f"{label} · {n} suppliers at different prices", spend,
                                saving_s, how_s, item_code=item))  # fmt: skip
        if rules.is_single_source(lines, min_spend):
            supplier = lines[0].supplier
            place = _rows(db, "select ship_to_location from po where no = :n", n=lines[0].po_no)
            market = market_price(db, item, uom, place[0]["ship_to_location"] if place else None, None, today)
            saving_o, how_o = rules.single_source_saving([(b.qty, b.price) for b in lines], market)
            out.append(_row("single_source", item, f"{label} · {suppliers.get(supplier) or supplier} only", spend,
                            saving_o, how_o, item_code=item, supplier_code=supplier))  # fmt: skip
    out += _near_ceiling(db, today, buys, items)
    with_buyer = _assigned(db)
    for row in out:
        row["assigned_to"] = with_buyer.get(row["key"])
    out.sort(key=lambda r: (r["saving"] is None, -Decimal(r["saving"] or 0), r["key"]))
    return out


def _near_ceiling(
    db: Session, today: date, buys: dict[tuple[str, str], list[rules.Buy]], items: dict[str, str]
) -> list[dict[str, Any]]:
    pct = _setting(db, "opportunity_contract_ceiling_pct", rules.CEILING_USED_PCT)
    out = []
    for c in _rows(
        db,
        "select code, supplier_code from contract where status = 'active' and max_value is not null "
        "and (valid_to is null or valid_to >= :d) order by code",
        d=today,
    ):
        use = contract_usage.usage(db, c["code"])
        if use.max_value is None or not rules.near_ceiling(use.used, use.max_value, pct):
            continue
        prices = _rows(
            db, "select item_code, price from price_record where contract_code = :c and status = 'active'", c=c["code"]
        )
        uplift: Decimal | None = None
        for p in prices:
            off = [(b.qty, b.price) for (item, _u), lines in buys.items() if item == p["item_code"]
                   for b in lines if not b.contract]  # fmt: skip
            part = rules.off_contract_uplift(off, Decimal(p["price"]))
            if part is not None:
                uplift = (uplift or Decimal(0)) + part
        share = rules.ceiling_used_pct(use.used, use.max_value)
        out.append(_row("near_ceiling", c["code"], f"Contract {c['code']} · {share}% of the ceiling used", use.used,
                        uplift, "What buying the same items off the contract cost over its price", contract_code=c["code"]))  # fmt: skip
    return out


def _assigned(db: Session) -> dict[str, str]:
    """Opportunities that already sit with a buyer as an open task: key -> the buyer's name."""
    out = {}
    for r in _rows(
        db, "select case_key, assignee from task where kind = :k and status in ('open', 'overdue')", k=TASK_KIND
    ):
        code = org_code_of(db, int(r["assignee"]))
        out[str(r["case_key"]).removeprefix("opportunity:")] = name_of(db, code) if code else "a buyer"
    return out


# ---- assign -------------------------------------------------------------------------------------------------------------


def assign(db: Session, tenant: str, key: str, to_code: str, note: str, by: int, today: date) -> int:
    """Give an opportunity to a buyer as a task (one open task per opportunity), audited, and tell the buyer."""
    found = next((r for r in collect(db, None, today) if r["key"] == key), None)
    if found is None:
        raise AssignError("This opportunity is no longer there.")
    target = next((b for b in buyers(db, tenant) if b["code"] == to_code), None)
    if target is None:
        raise AssignError("Choose a buyer.")
    case_key = f"opportunity:{key}"
    open_task = db.execute(
        text("select assignee from task where case_key = :k and status in ('open', 'overdue')"), {"k": case_key}
    ).first()
    if open_task is not None:
        raise AssignError("This opportunity is already with a buyer.")
    days = _setting(db, "opportunity_task_days", Decimal(DEFAULT_TASK_DAYS))
    hours = reference.calendar_for(db).hours_per_day * days
    saving = f"Possible saving {format_inr(Decimal(found['saving']))} over 12 months. " if found["saving"] else ""
    task_id = tasks.create_task(
        db, tenant, kind=TASK_KIND, title=f"{found['kind_label']}: {found['subject']}", assignee=int(target["user_id"]),
        sla_hours=hours, case_key=case_key, actor=user(by), email_note=f"{saving}{note}".strip(),
        payload={"opportunity": key, "kind": found["kind"], "spend": found["spend"], "saving": found["saving"],
                 "note": note.strip(), "assigned_by": by, "link": "#/reports?report=savings"},
        notification_title=f"Savings opportunity for you: {found['subject']}",
    )  # fmt: skip
    audit.record(
        db, user(by), "savings.assign", "task", task_id,
        after={"opportunity": key, "assignee": to_code, "saving": found["saving"]}, reason=note.strip() or None,
    )  # fmt: skip
    db.commit()
    return task_id
