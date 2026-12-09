"""E351: an invoice for goods not received yet is "Waiting for goods", and it is not Finance's work (owner, 9 Dec 2026).

The decision: an invoice that bills goods not yet received (within what the order still has open) is held, reads
"Waiting for goods", is never payable, and is not in Finance's work: not in the Finance dashboard's counts, not in the
On hold tab, not in the menu badge. It is findable in All and in search. When the goods are received and accepted it
clears by itself and appears in Finance's New list.

Oracle: Finance's counts, dashboard and lists are read before the invoice is entered and again after; the waiting invoice
must move none of them (deltas, so nothing depends on what the demo company already holds). A control invoice that is
wrong in a way waiting cannot fix (more than the order has open) must move the hold count, or the eval would pass on a
screen that hides everything. "Never payable" is read from the payment run: Finance plans a run on the invoice's due
date, and no payment line may name the invoice. After the receipt the same run (a positive control, reported as a note
when the run cannot be planned) takes it. Orders are made through the stock-level run with the Autopilot off.
"""

from datetime import date, timedelta
from typing import Any

import g9
from g9 import Apex
from lib import Outcome

ID = "E351"
TITLE = "An invoice for goods not yet received waits for the goods and is out of Finance's work until they arrive"
REQUIREMENT = (
    "Owner, 9 Dec 2026: an invoice billing goods not yet received (within the order's open quantity) is held, shows "
    "'Waiting for goods', is never payable and is not in Finance's counts, On hold tab or menu badge; it is findable in "
    "All and search; when the goods are accepted it clears by itself and appears in Finance's New list"
)
PREFIX = "e351"


def run(ctx: Any) -> Outcome:
    return g9.run_in_company(PREFIX, _run)


def words_of(row: dict[str, Any]) -> str:
    why = row.get("block_why") or {}
    return f"{why.get('words') or ''} {why.get('cause') or ''}".lower()


def board_held(co: Apex) -> tuple[str, list[str]]:
    """The Finance dashboard's held-invoices figure and the records in its work list."""
    board = co.get(co.who("Finance"), "/api/workspace/board/finance")
    card = next(
        (
            k
            for k in board.get("kpis", [])
            if "hold" in str(k.get("href", "")) or k.get("key") == "blocked"
        ),
        {},
    )
    return str(card.get("value")), [
        str(r.get("record")) for r in board.get("queue", [])
    ]


def plan_run(co: Apex, on: date) -> tuple[str, list[str]]:
    """Finance plans a payment run with the business day pinned to `on` (a run is planned for the day it is made); the answer's
    status and the invoices any payment of the run names."""
    while on.weekday() >= 5:  # the bank is closed at the weekend
        on += timedelta(days=1)
    with g9.pinned(on):
        before = {r[0] for r in co.q("select no from payment_run")}
        got = co.call(
            co.who("Finance"),
            "POST",
            "/api/payment-runs",
            {"run_date": on.isoformat(), "window_days": 7},
        )
        made = [r[0] for r in co.q("select no from payment_run") if r[0] not in before]
        named = [
            r[0]
            for r in co.q(
                "select a.invoice_no from payment_allocation a join payment p on p.no = a.payment_no "
                "where p.run_no = any(:r)",
                r=made,
            )
        ]
    return f"{got.status_code} {got.text[:160]}", named


def _run(co: Apex, out: Outcome, check: g9.Check, box: Any) -> None:
    co.autopilot_off()
    ops, finance = co.who("Operations"), co.who("Finance")
    po = co.reorder_po("RM-03", 40)
    ctl_po = co.reorder_po("RM-05", 20)
    line = co.po_line(po)
    qty, price = line["qty"], line["unit_price"]
    ctl_line = co.po_line(ctl_po)

    # ---- before: what Finance's screens say with nothing waiting ---------------------------------------------------
    counts0 = co.finance_counts()
    held0, _ = board_held(co)

    # ---- an invoice for the whole order before any goods arrive ----------------------------------------------------
    inv = co.invoice(po, qty, price, "E351-WAIT")["invoice"]
    row = co.invoice_row(inv)
    detail = co.get(finance, f"/api/invoices/{inv}")
    check(
        row.get("status") == "blocked",
        f"{inv}: status '{row.get('status')}'; an invoice for goods not received is held",
    )
    check("waiting for goods" in words_of(detail) or "waiting for goods" in words_of(row),
          f"{inv}: it should read 'Waiting for goods'; the invoice says {detail.get('block_why')}")  # fmt: skip

    counts1 = co.finance_counts()
    held1, queue1 = board_held(co)
    for key in ("new", "hold", "invoices"):
        check(counts1[key] == counts0[key],
              f"Finance's menu count '{key}' went from {counts0[key]} to {counts1[key]} for an invoice that only waits for goods")  # fmt: skip
    check(
        held1 == held0,
        f"the Finance dashboard's held invoices went from {held0} to {held1} for an invoice that waits for goods",
    )
    check(inv not in queue1, f"{inv} is in the Finance dashboard's work list: {queue1}")
    check(row.get("queue") not in ("hold", "new"),
          f"{inv} is in Finance's '{row.get('queue')}' tab; waiting for goods belongs in neither On hold nor New")  # fmt: skip

    # findable: in the list of every invoice and in search
    check(bool(row), f"{inv} is not in the list of all invoices")
    found = co.get(finance, "/api/search", params={"q": inv})
    check(
        any(str(x.get("id")) == inv for x in found if isinstance(x, dict)),
        f"search for {inv} does not find it: {found}",
    )

    # never payable: a run planned on its due date carries no payment for it
    due = date.fromisoformat(
        str(
            row.get("due_date")
            or detail.get("due_date")
            or g9.TODAY + timedelta(days=30)
        )
    )
    waiting_run = plan_run(co, due)
    named = waiting_run[1]
    check(
        inv not in named,
        f"a payment run planned on {due} pays {inv}, an invoice waiting for goods",
    )
    check(
        co.one("select status from invoice where no = :n", n=inv) != "approved",
        f"{inv} is approved while its goods are not in",
    )

    # ---- the control: more than the order has open is not a wait ---------------------------------------------------
    ctl = co.invoice(ctl_po, ctl_line["qty"] + 5, ctl_line["unit_price"], "E351-OVER")[
        "invoice"
    ]
    counts2 = co.finance_counts()
    check(counts2["hold"] == counts1["hold"] + 1,
          f"an invoice for more than the order has open ({ctl}) should be in Finance's held count: "
          f"{counts1['hold']} -> {counts2['hold']}", "medium")  # fmt: skip
    ctl_row = co.invoice_row(ctl)
    check(
        "waiting for goods" not in words_of(ctl_row),
        f"{ctl} reads 'Waiting for goods' though no wait can fix it",
        "medium",
    )

    # ---- the goods arrive and are accepted: it clears by itself and is new work for Finance -------------------------
    got = co.receive(po, qty, by=ops)
    check(
        got.status_code == 200,
        f"receiving {po} answered {got.status_code} {got.text[:200]}",
    )
    co.work()
    after = co.invoice_row(inv)
    counts3 = co.finance_counts()
    check(co.one("select status from invoice where no = :n", n=inv) == "approved",
          f"{inv} did not clear by itself when the goods were accepted: {co.one('select status from invoice where no = :n', n=inv)}")  # fmt: skip
    check(
        after.get("queue") == "new",
        f"{inv} is in Finance's '{after.get('queue')}' list after the goods came; it should be New",
    )
    check(
        counts3["new"] == counts0["new"] + 1,
        f"Finance's New count is {counts3['new']}, expected {counts0['new'] + 1}",
    )
    check(
        counts3["hold"] == counts2["hold"],
        f"the held count moved on the receipt: {counts2['hold']} -> {counts3['hold']}",
    )
    status, named = plan_run(co, due)
    out.metrics["payment run planned on the due date: waiting / after the receipt"] = [
        {"answer": waiting_run[0], "pays": waiting_run[1]},
        {"answer": status, "pays": named},
    ]
    if inv in named:
        out.notes.append(
            "positive control: after the receipt the run planned on the due date does pay the invoice, so the run check above is not vacuous"
        )
    else:
        out.notes.append(
            f"the run check is NOT verified: after the receipt the run planned on {due} (answer {status}) did not pay {inv} either "
            f"(payments {named}); 'never payable' is judged here only by the invoice not being approved"
        )
    out.metrics["finance counts before / waiting / control / cleared"] = [
        counts0,
        counts1,
        counts2,
        counts3,
    ]
    out.metrics["dashboard held before / waiting"] = [held0, held1]
    out.metrics["checks"] = check.done
    out.notes.append(
        "Orders are bought through the stock-level run with the Autopilot switched off (the demo's Autopilot parks a stock "
        "order at its budget check); the reorder plan is given to the item as the owner. Goods are received by Operations."
    )
