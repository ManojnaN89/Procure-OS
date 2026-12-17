"""E356: an award is allowed before the quote deadline once every invited supplier has replied (owner, 9 December 2026).

The decision: the buyer need not wait for the closing date when every invited supplier has replied.

Oracle: a quotation request goes out to its invited suppliers (the dataset's approved suppliers for the item's category,
three of them) with its closing date ahead of the pinned business day (read from the RFQ itself). Every invited supplier
quotes; the comparison must then wait for nobody, and the buyer's award of the recommended supplier, with no reason given,
must be accepted (200) and stored while the closing date is still ahead. A second request is awarded after only two of the
three have replied; the decision does not say what happens then, so what the platform does is recorded as a note, not
judged. A supplier that declines instead of quoting also counts as having replied; the buyer cannot enter a decline, only
the supplier can (its own portal login), so that half of the rule is not driven here.
"""

from datetime import date
from decimal import Decimal
from typing import Any

import g9
from g9 import Apex
from lib import Outcome

ID = "E356"
TITLE = "The buyer may award before the quote deadline once every invited supplier has replied"
REQUIREMENT = "Owner, 9 Dec 2026: an award is allowed before the quote deadline once every invited supplier has replied"
PREFIX = "e356"


def run(ctx: Any) -> Outcome:
    return g9.run_in_company(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: g9.Check, box: Any) -> None:
    co.autopilot_off()
    co.selection_by_total_cost()
    price = Decimal(str(co.one("select standard_price from item where code = 'RM-06'")))
    rfq = co.rfq_for("RM-06", 100)
    inv = co.invited(rfq)
    due = co.one("select due_date from rfq where no = :r", r=rfq)
    check(
        isinstance(due, date) and due > g9.today(),
        f"{rfq}: its closing date {due} is not ahead of {g9.today()}; the case needs it ahead",
    )
    check(len(inv) == 3, f"{rfq}: {len(inv)} suppliers invited; three are wanted")

    # every invited supplier has replied; the closing date is still ahead
    for n, sup in enumerate(inv):
        co.quote(rfq, sup, (price * (Decimal(100) + 10 * n) / 100).quantize(g9.CENT))
    waiting = co.get(co.who("Buyer"), f"/api/rfqs/{rfq}")["comparison"].get(
        "waiting_for"
    )
    check(
        not waiting,
        f"{rfq}: the comparison still waits for {waiting} though all three quoted",
    )
    check(
        co.one("select due_date from rfq where no = :r", r=rfq) > g9.today(),
        f"{rfq}: the closing date is not ahead any more",
    )
    done = co.award(rfq, {1: inv[0]})
    check(
        done.status_code == 200,
        f"{rfq}: every invited supplier has replied and the closing date is ahead, yet the award answered "
        f"{done.status_code} {done.text[:200]}",
    )
    check(bool(co.awards(rfq)), f"{rfq}: the accepted award stored nothing")

    # the case the decision does not settle: one invited supplier still silent
    rfq2 = co.rfq_for("RM-07", 100)
    inv2 = co.invited(rfq2)
    price2 = Decimal(
        str(co.one("select standard_price from item where code = 'RM-07'"))
    )
    co.quote(rfq2, inv2[0], price2)
    co.quote(rfq2, inv2[1], (price2 * Decimal("1.1")).quantize(g9.CENT))
    silent = co.award(rfq2, {1: inv2[0]})
    out.notes.append(
        f"observed, not judged: with {inv2[2]} still silent and the closing date ahead, an award with no reason answered "
        f"{silent.status_code}{'' if silent.status_code == 200 else ' ' + silent.text[:120]}"
    )
    out.metrics["closing date / business day"] = f"{due} / {g9.today()}"
    out.metrics["award when all replied"] = done.status_code
    out.metrics["award with one silent (observed)"] = silent.status_code
    out.metrics["checks"] = check.done
