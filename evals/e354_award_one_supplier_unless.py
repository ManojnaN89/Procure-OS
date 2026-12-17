"""E354: the award recommends one supplier unless a split is needed or saves 2% (owner, 9 December 2026).

The decision:
- one supplier by default;
- a split is recommended only when the best supplier cannot cover the quantity or the date, or when the split saves at
  least 2% of the best single supplier's landed cost;
- at most 3 suppliers;
- what the system awards by itself is unchanged: a line with any positive split saving is never awarded by the system.

Oracle: the eval makes quotation requests through the stock-level run and enters the quotes as the buyer, with prices worked
out here from the item's standard price so that the split's saving is an exact number of paise: a supplier offering half
the quantity at 96.00% of the price saves exactly 2.00% of the full-quantity supplier's cost (the 2.00% boundary, split),
at 96.00% plus two paise it saves 1.99% (the same boundary, one supplier). The company compares quotes on landed cost
with no freight and one GST rate, so landed cost is quantity times price. What the comparison recommends is read from the
RFQ page's comparison (the suppliers it names and how much each).
Cases: saving exactly 2.00%; saving 1.99%; nobody covers the quantity; four suppliers each offering 40%; and what the
system awards by itself after every invited supplier has replied (a positive split saving must leave it to the buyer).
"""

from decimal import Decimal
from typing import Any

import g9
from g9 import Apex
from lib import Outcome

ID = "E354"
TITLE = "The award recommends one supplier; a split only when needed or saving 2%, at most 3 suppliers, never auto-awarded"
REQUIREMENT = (
    "Owner, 9 Dec 2026: one supplier by default; split recommended only when the best supplier cannot cover the quantity "
    "or date, or the split saves at least 2% of the best single-supplier landed cost; at most 3 suppliers; a line with any "
    "positive split saving is never auto-awarded"
)
PREFIX = "e354"


def run(ctx: Any) -> Outcome:
    return g9.run_in_company(PREFIX, _run)


def make(
    co: Apex, item: str, suppliers: int = 3
) -> tuple[str, Decimal, Decimal, list[str]]:
    """An RFQ with a quantity the eval can halve exactly: (rfq, quantity, the item's standard price, invited)."""
    on_hand = co.one(
        "select coalesce(sum(on_hand), 0) from stock_level where item_code = :i", i=item
    )
    rfq = co.rfq_for(item, 100 + int((on_hand + 100) % 2), suppliers)
    qty = Decimal(
        str(co.one("select qty from rfq_line where rfq_no = :r and line_no = 1", r=rfq))
    )
    price = Decimal(
        str(co.one("select standard_price from item where code = :i", i=item))
    )
    return rfq, qty, price, co.invited(rfq)


def parts(co: Apex, rfq: str) -> dict[str, Decimal]:
    return co.recommended_parts(rfq)


def _run(co: Apex, out: Outcome, check: g9.Check, box: Any) -> None:
    co.autopilot_off()
    co.selection_by_total_cost()
    rows: dict[str, Any] = {}

    # ---- the split saves exactly 2.00%: recommended -----------------------------------------------------------------------
    rfq, qty, price, inv = make(co, "RM-07")
    check(
        qty % 2 == 0,
        f"{rfq}: quantity {qty} is odd; the eval cannot make an exact 2.00% saving",
    )
    half = qty / 2
    part, full, third = inv[0], inv[1], inv[2]
    at = (price * Decimal("0.96")).quantize(g9.CENT)
    saving = half * (price - at)
    single = price * qty
    check(
        saving * 100 == single * 2,
        f"the eval's own figures are wrong: saving {saving} of {single} is not 2.00%",
    )
    co.quote(rfq, part, at, half)
    co.quote(rfq, full, price)
    co.quote(rfq, third, (price * Decimal("1.3")).quantize(g9.CENT))
    got = parts(co, rfq)
    want = {part: half, full: qty - half}
    check(
        got == want,
        f"saving exactly 2.00% ({saving} of {single}): the comparison recommends {got}, a split {want} is wanted",
    )
    rows["saving 2.00%"] = got

    # ---- the split saves 1.99%: one supplier ------------------------------------------------------------------------------
    rfq2, qty, price, inv = make(co, "RM-08")
    half = qty / 2
    part, full, third = inv[0], inv[1], inv[2]
    at = (price * Decimal("0.96")).quantize(g9.CENT)
    below = at + Decimal("0.02")
    saving = half * (price - below)
    single = price * qty
    check(
        saving > 0 and saving * 100 < single * 2,
        f"the eval's own figures are wrong: {saving} of {single} should be under 2%",
    )
    co.quote(rfq2, part, below, half)
    co.quote(rfq2, full, price)
    last = co.quote(rfq2, third, (price * Decimal("1.3")).quantize(g9.CENT))
    got = parts(co, rfq2)
    check(
        got == {full: qty},
        f"saving {saving} of {single} (1.99%): the comparison recommends {got}; one supplier, {full}, takes all {qty}",
    )
    rows["saving 1.99%"] = got
    # every invited supplier has replied and a positive saving exists: the system leaves the award to the buyer
    check(
        not co.awards(rfq2),
        f"{rfq2}: the system awarded a line with a positive split saving: {co.awards(rfq2)}",
    )
    check(
        not g9.js(last).get("auto_awarded"),
        f"{rfq2}: the last quote was auto-awarded though a split saves {saving}",
    )

    # ---- nobody covers the quantity: a split whatever the saving ------------------------------------------------------------
    rfq3, qty, price, inv = make(co, "RM-09")
    each = (qty * Decimal("0.6")).quantize(Decimal(1))
    co.quote(rfq3, inv[0], price, each)
    co.quote(rfq3, inv[1], (price * Decimal("1.05")).quantize(g9.CENT), each)
    got = parts(co, rfq3)
    check(len(got) == 2 and sum(got.values()) == qty and all(q <= each for q in got.values()) and set(got) == {inv[0], inv[1]},
          f"nobody covers {qty} (two offer {each}): the comparison recommends {got}; a split of the two covering exactly {qty} is wanted")  # fmt: skip
    rows["nobody covers the quantity"] = got

    # ---- four suppliers each offering 40%: three at most ---------------------------------------------------------------------
    rfq4, qty, price, inv = make(co, "RM-10", suppliers=4)
    check(
        len(inv) == 4,
        f"{rfq4}: {len(inv)} suppliers invited; four are needed for this case",
    )
    each = (qty * Decimal("0.4")).quantize(Decimal(1))
    for n, sup in enumerate(inv[:4]):
        co.quote(rfq4, sup, (price * (Decimal(100) + n) / 100).quantize(g9.CENT), each)
    got = parts(co, rfq4)
    check(
        len(got) <= 3,
        f"four suppliers each offering {each}: the comparison names {len(got)} suppliers {sorted(got)}; at most 3",
    )
    check(
        not got or sum(got.values()) == qty,
        f"{rfq4}: the recommended parts add to {sum(got.values())}, not {qty}",
    )
    rows["four suppliers at 40%"] = got

    # ---- the control: one clear cheapest and no split saving; what does the system award by itself? -------------------------
    rfq5, qty, price, inv = make(co, "RM-11")
    results = [
        co.quote(rfq5, sup, (price * (Decimal(100) + 10 * n) / 100).quantize(g9.CENT))
        for n, sup in enumerate(inv)
    ]
    auto = bool(co.awards(rfq5)) or any(g9.js(r).get("auto_awarded") for r in results)
    out.notes.append(
        f"control {rfq5}: with every invited supplier replied and one clear cheapest, the system "
        f"{'awarded by itself' if auto else 'did not award by itself (this company awards nothing by itself, so the no-auto-award checks above hold trivially)'}"
    )
    out.metrics["recommended parts by case"] = {
        k: {s: str(q) for s, q in v.items()} for k, v in rows.items()
    }
    out.metrics["checks"] = check.done
    out.notes.append(
        "The company's selection rule is set to landed cost (total cost) from the pinned day as the Administrator; prices are "
        "worked out from the item's standard price. The date half of 'cannot cover the quantity or the date' is not tested here."
    )
