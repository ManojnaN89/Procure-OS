"""E355: "Tell the other suppliers" at award (owner, 9 December 2026).

The decision: at award there is a box, "Tell the other suppliers", on by default. With it on, each supplier who quoted and
won nothing gets one polite note with no prices, no winner and no reason. A supplier who won part of the quantity gets
none; neither does one who was invited and never quoted.

Oracle: four quotation requests to four invited suppliers each, awarded through the API as the buyer. The notes are read
from the mail the platform sent after the award (the evals catch mail; nothing leaves). Expected recipients come from the
award itself and the quotes the eval entered (who won something, who quoted, who was only invited), with the addresses from
`master/supplier_contact.csv`. A note's text is judged by what it must not say: none of the quoted prices in any form
(95, 95.00, 1,04,500.00), no currency sign, no supplier's name or code, and not the buyer's reason (a marker phrase the eval
gave); and by what it must be: addressed to the supplier, thanking it, naming the quotation request.
Cases: whole line to one supplier (two losers, one never quoted); a line split between two suppliers (one loser); the box
unticked (nobody told); and the field left out (the box's default, recorded).
"""

import re
from decimal import Decimal
from typing import Any

import g9
from g9 import Apex
from lib import Outcome

ID = "E355"
TITLE = "Tell the other suppliers: one polite note to each who quoted and won nothing, with no price, winner or reason"
REQUIREMENT = (
    "Owner, 9 Dec 2026: 'Tell the other suppliers' at award, on by default: each supplier who quoted and won nothing gets "
    "one polite note with no prices, no winner, no reason; a supplier who won part gets none"
)
PREFIX = "e355"
REASON = (
    "ZZ-MARKER-BECAUSE-OF-DELIVERY"  # a phrase that must never reach a losing supplier
)


def run(ctx: Any) -> Outcome:
    return g9.run_in_company(PREFIX, _run)


def price_forms(price: Decimal) -> list[str]:
    whole, _, frac = f"{price:.2f}".partition(".")
    groups = f"{int(whole):,}"
    indian = whole if len(whole) <= 3 else re.sub(r"(?<=\d)(?=(\d\d)+\d$)", ",", whole)
    return sorted(
        {
            str(price.normalize()),
            f"{price:.2f}",
            whole,
            groups + "." + frac,
            indian + "." + frac,
            groups,
            indian,
        }
    )


def found_in(text_: str, token: str) -> bool:
    return re.search(rf"(?<![\d\-.,]){re.escape(token)}(?![\d])", text_) is not None


def notes_since(co: Apex, mark: int, rfq: str) -> dict[str, list[dict[str, Any]]]:
    """The mails the platform sent after `mark` that are about this quotation request, by recipient address."""
    co.work()
    got: dict[str, list[dict[str, Any]]] = {}
    for m in co.box.sent[mark:]:
        if rfq in f"{m.get('subject') or ''} {m.get('body') or ''}":
            got.setdefault(str(m.get("to") or "").lower(), []).append(m)
    return got


def judge(co: Apex, check: g9.Check, label: str, rfq: str, got: dict[str, list[dict[str, Any]]],
          told: set[str], not_told: set[str], prices: dict[str, Decimal], names: dict[str, str]) -> None:  # fmt: skip
    addr = {s: co.contact_email(s).lower() for s in set(told) | set(not_told)}
    for sup in sorted(told):
        mails = got.get(addr[sup], [])
        if not check(
            len(mails) == 1,
            f"{label}: {sup} ({addr[sup]}) got {len(mails)} notes after the award; exactly one is wanted",
        ):
            continue
        body = f"{mails[0].get('subject') or ''}\n{mails[0].get('body') or ''}"
        low = body.lower()
        check(
            "thank" in low,
            f"{label}: the note to {sup} does not thank it: {body[:200]!r}",
        )
        check(rfq in body, f"{label}: the note to {sup} does not name {rfq}")
        for other, price in prices.items():
            for form in price_forms(price):
                check(
                    not found_in(body, form),
                    f"{label}: the note to {sup} shows a quoted price '{form}' ({other}'s)",
                )
        check(
            not any(sign in body for sign in ("₹", "Rs.", "Rs ", "INR")),
            f"{label}: the note to {sup} carries a currency sign",
        )
        for code, name in names.items():
            if code == sup:  # the note may greet its own supplier by name
                continue
            check(code not in body and name.lower() not in low,
                  f"{label}: the note to {sup} names {name} ({code}), a supplier: no winner and no other quoter may be named")  # fmt: skip
        check(
            REASON not in body, f"{label}: the note to {sup} carries the buyer's reason"
        )
    for sup in sorted(not_told):
        mails = got.get(addr[sup], [])
        check(
            not mails,
            f"{label}: {sup} ({addr[sup]}) is told ({len(mails)} mails after the award); it must get none",
        )


def _run(co: Apex, out: Outcome, check: g9.Check, box: Any) -> None:
    co.autopilot_off()
    co.selection_by_total_cost()
    names = {r["code"]: r["legal_name"] for r in co.rows("master", "supplier")}
    summary: dict[str, Any] = {}

    def setup(item: str) -> tuple[str, Decimal, Decimal, list[str]]:
        on_hand = co.one(
            "select coalesce(sum(on_hand), 0) from stock_level where item_code = :i",
            i=item,
        )
        rfq = co.rfq_for(item, 100 + int((on_hand + 100) % 2), suppliers=4)
        qty = Decimal(
            str(
                co.one(
                    "select qty from rfq_line where rfq_no = :r and line_no = 1", r=rfq
                )
            )
        )
        price = Decimal(
            str(co.one("select standard_price from item where code = :i", i=item))
        )
        inv = co.invited(rfq)
        check(len(inv) == 4, f"{rfq}: {len(inv)} suppliers invited; four are needed")
        return rfq, qty, price, inv

    # ---- 1. the whole line to the cheapest; two others quoted; one was only invited ----------------------------------------
    rfq, qty, price, inv = setup("RM-06")
    quoted = {
        inv[0]: price,
        inv[1]: price * Decimal("1.10"),
        inv[2]: price * Decimal("1.20"),
    }  # inv[3] never quotes
    prices = {s: p.quantize(g9.CENT) for s, p in quoted.items()}
    for sup, p in prices.items():
        co.quote(rfq, sup, p)
    mark = len(co.box.sent)
    r = co.award(rfq, {1: inv[0]}, reason=REASON, tell_others=True)
    check(
        r.status_code == 200,
        f"{rfq}: the award answered {r.status_code} {r.text[:200]}",
    )
    got = notes_since(co, mark, rfq)
    judge(co, check, "whole line to one supplier", rfq, got, {inv[1], inv[2]}, {inv[0], inv[3]}, prices,
          {s: names[s] for s in prices})  # fmt: skip
    summary["whole line"] = {s: len(v) for s, v in got.items()}

    # ---- 2. a split: two suppliers win parts, one quoted and won nothing, one was only invited ---------------------------------
    rfq, qty, price, inv = setup("RM-07")
    half = (qty / 2).quantize(Decimal(1))
    p1 = (price * Decimal("0.90")).quantize(g9.CENT)
    p2 = (price * Decimal("0.95")).quantize(g9.CENT)
    p3 = (price * Decimal("1.25")).quantize(g9.CENT)
    co.quote(rfq, inv[0], p1, half)
    co.quote(rfq, inv[1], p2, half + 5)
    co.quote(rfq, inv[2], p3)
    mark = len(co.box.sent)
    r = co.award(
        rfq,
        {1: inv[0]},
        splits={1: [[inv[0], str(half)], [inv[1], str(qty - half)]]},
        reason=REASON,
        tell_others=True,
    )
    check(
        r.status_code == 200,
        f"{rfq}: the split award answered {r.status_code} {r.text[:200]}",
    )
    check({a["supplier_code"] for a in co.awards(rfq)} == {inv[0], inv[1]},
          f"{rfq}: the split award stored {co.awards(rfq)}; two winners were wanted")  # fmt: skip
    got = notes_since(co, mark, rfq)
    judge(co, check, "a split between two suppliers", rfq, got, {inv[2]}, {inv[0], inv[1], inv[3]},
          {inv[0]: p1, inv[1]: p2, inv[2]: p3}, {s: names[s] for s in inv[:3]})  # fmt: skip
    summary["split"] = {s: len(v) for s, v in got.items()}

    # ---- 3. the box unticked: nobody is told ----------------------------------------------------------------------------------
    rfq, qty, price, inv = setup("RM-08")
    for n, sup in enumerate(inv[:3]):
        co.quote(rfq, sup, (price * (Decimal(100) + 10 * n) / 100).quantize(g9.CENT))
    mark = len(co.box.sent)
    r = co.award(rfq, {1: inv[0]}, tell_others=False)
    check(
        r.status_code == 200,
        f"{rfq}: the award answered {r.status_code} {r.text[:200]}",
    )
    got = notes_since(co, mark, rfq)
    check(not got, f"{rfq}: the box was not ticked, yet mail went to {sorted(got)}")
    summary["box unticked"] = {s: len(v) for s, v in got.items()}

    # ---- 4. the field left out: the box's default is on ---------------------------------------------------------------------------
    rfq, qty, price, inv = setup("RM-09")
    for n, sup in enumerate(inv[:3]):
        co.quote(rfq, sup, (price * (Decimal(100) + 10 * n) / 100).quantize(g9.CENT))
    mark = len(co.box.sent)
    r = co.award(rfq, {1: inv[0]})
    check(
        r.status_code == 200,
        f"{rfq}: the award answered {r.status_code} {r.text[:200]}",
    )
    got = notes_since(co, mark, rfq)
    told = {s for s in inv[1:3] if co.contact_email(s).lower() in got}
    check(told == set(inv[1:3]),
          f"{rfq}: with the box left as it comes (on by default) the losing quoters {inv[1:3]} should be told; told: {sorted(told)}",
          "low")  # fmt: skip
    summary["field left out"] = {s: len(v) for s, v in got.items()}
    out.metrics["notes by recipient, by case"] = summary
    out.metrics["checks"] = check.done
    out.notes.append(
        "The box is sent as the field `tell_others` of the award request (the name the award service itself uses; the screen's "
        "box has no other name the API documents). The last case leaves it out and is recorded as low: whether the API itself "
        "or only the screen defaults it on is a design choice the decision does not settle."
    )
