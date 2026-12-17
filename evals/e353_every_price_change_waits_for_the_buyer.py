"""E353: every supplier price change, of any size and by any channel, waits for the buyer (owner, 9 December 2026).

The decision: a supplier asking for a new price waits for the buyer whether the rise is small or large and whether it
comes from the link in the order mail or by email. Nothing is accepted automatically, not even a rise inside the old
2% allowance.

Oracle: four orders to one supplier are made through the stock-level run (Autopilot off, so they go out), then the
Autopilot is switched on again: the company the decision is about is the one whose policy used to accept a small rise by
itself. The supplier then asks, as a supplier does: +1.00% (inside the old allowance) and +2.00% (exactly on it) and
+5.00% (above it) each from the link in its order mail (a one-time code mailed to it, then the answer), and +1.00% by an
email reply (stored by the mailbox's own intake and read with a scripted model, never a live one). For each, read after
the answer: the order is exactly as it was (version, status, line price and the order's total), and the Buyer holds an open
task that names the order (the decision is the buyer's, not the Manager's or Finance's); the Buyer sees the change in the
supplier's answer on the order. The prices asked are worked out here, to the paisa, from the order's own price.
"""

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import g9
from g9 import Apex
from lib import Outcome

ID = "E353"
TITLE = "Every supplier price change, of any size and by link or email, waits for the buyer; nothing is accepted by itself"
REQUIREMENT = (
    "Owner, 9 Dec 2026: every supplier price change, of any size and by any channel (supplier link or email), waits for "
    "the buyer; nothing is accepted automatically"
)
PREFIX = "e353"
ASKS = (  # (label, channel, rise in per cent, item the order is for)
    ("link +1.00% (inside the old allowance)", "link", Decimal("1.00"), "RM-01"),
    ("link +2.00% (on the old allowance)", "link", Decimal("2.00"), "RM-02"),
    ("link +5.00% (above it)", "link", Decimal("5.00"), "RM-03"),
    ("email +1.00%", "email", Decimal("1.00"), "RM-04"),
)


def run(ctx: Any) -> Outcome:
    return g9.run_in_company(PREFIX, _run)


def state(co: Apex, po: str) -> tuple[Any, ...]:
    """What the order is, to compare before and after the supplier's ask: nothing of it may move."""
    head = co.qd("select version, status, total, taxable from po where no = :p", p=po)[
        0
    ]
    lines = co.qd(
        "select line_no, qty, unit_price from po_line where po_no = :p order by line_no",
        p=po,
    )
    return (
        head["version"],
        head["status"],
        head["total"],
        head["taxable"],
        [(x["line_no"], x["qty"], x["unit_price"]) for x in lines],
    )


def _run(co: Apex, out: Outcome, check: g9.Check, box: Any) -> None:
    co.autopilot_off()
    buyer = co.who("Buyer")
    orders = {item: co.reorder_po(item, 20) for _, _, _, item in ASKS}
    co.autopilot(
        True
    )  # the company's own state: the Autopilot is the one that used to take a small rise by itself
    out.metrics["orders"] = orders

    for label, channel, pct, item in ASKS:
        po = orders[item]
        old = co.po_line(po)["unit_price"]
        new = (old * (Decimal(100) + pct) / 100).quantize(g9.CENT)
        before = state(co, po)
        assert before[1] == "sent", (
            f"{po} is '{before[1]}', not sent: nothing for a supplier to answer"
        )
        tasks_before = {t["id"] for t in co.open_tasks_for(po)}
        if channel == "link":
            got = co.supplier_post(
                co.order_token(po),
                {"action": "change", "price_1": str(new), "reason": "steel went up"},
            )
            check(
                got.status_code == 200,
                f"{label}: the supplier's change from its link answered {got.status_code}",
            )
        else:
            co.supplier_email(
                po,
                f"Steel prices have risen. New price Rs {new} per piece instead of Rs {old.quantize(g9.CENT)}.",
                {
                    "type": "price_change",
                    "old_price": str(old.quantize(g9.CENT)),
                    "new_price": str(new),
                    "confidence": 0.95,
                },
            )
        after = state(co, po)
        check(
            after == before,
            f"{label}: the order moved on the supplier's ask: {before} -> {after}; nothing may be accepted by itself",
        )
        new_tasks = [t for t in co.open_tasks_for(po) if t["id"] not in tasks_before]
        who = [co.name_of(t["person"]) if t["person"] else None for t in new_tasks]
        check(
            bool(new_tasks),
            f"{label}: nobody was given the supplier's ask on {po}: no task names the order",
        )
        check(
            any(t["person"] == buyer for t in new_tasks),
            f"{label}: the ask on {po} waits for {who}; the decision is the buyer's ({co.name_of(buyer)})",
        )
        check(
            all(t["person"] == buyer for t in new_tasks),
            f"{label}: more than the buyer was given the ask on {po}: {who}",
            "medium",
        )
        if (
            channel == "link"
        ):  # the buyer sees the change on the order's supplier answer, not yet decided
            answer = co.get(buyer, f"/api/purchase-orders/{po}/supplier-answer")
            asked = [
                c for c in answer.get("changes", []) if str(c.get("kind")) == "price"
            ]
            check(
                bool(asked)
                and all(Decimal(str(c.get("new_value"))) == new for c in asked),
                f"{label}: the order's supplier answer shows {[(c.get('kind'), c.get('new_value')) for c in asked]}, not the asked {new}",
            )
            check(
                all(
                    str(c.get("status")) in ("proposed", "waiting_approval", "pending")
                    for c in asked
                ),
                f"{label}: the change is already '{[c.get('status') for c in asked]}' with no one deciding",
            )
        out.metrics[label] = f"{old} -> {new}; order unchanged; task for {who}"
    # a day later: nothing the Autopilot holds on a timer may have applied a change by itself
    after_asks = {item: state(co, orders[item]) for _, _, _, item in ASKS}
    open_after = {
        item: {t["id"] for t in co.open_tasks_for(orders[item])}
        for _, _, _, item in ASKS
    }
    later = g9.TODAY + timedelta(days=3)  # the Monday after
    with g9.pinned(later):
        co.work(now=datetime.combine(later, time(12, 0), tzinfo=UTC))
        for label, _, _, item in ASKS:
            po = orders[item]
            check(
                state(co, po) == after_asks[item],
                f"{label}: the order moved by itself after the next business day: {after_asks[item]} -> {state(co, po)}",
            )
            gone = open_after[item] - {t["id"] for t in co.open_tasks_for(po)}
            check(
                not gone,
                f"{label}: tasks {sorted(gone)} on {po} were closed by themselves after the next business day",
            )
    out.metrics["checks"] = check.done
    out.notes.append(
        "Written to the owner's rule, not to the 1 Dec policy it replaces (a rise within 2% used to be accepted by the "
        "Autopilot). The email is read by a scripted model that answers a price change; the rise asked is also in the mail's text."
    )
