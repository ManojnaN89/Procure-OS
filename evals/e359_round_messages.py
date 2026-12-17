"""E359: the round messages (negotiation spec section 3), written from the spec alone.

The RFQ of the worked example plus a fourth supplier (SUP-002) that quotes only the bearing, dearest (460.00). Round 1 has been
sent and answered. Checked, from the platform's own draft and from the mail that actually leaves (the outbox):
- round 1 asks each supplier for the last price paid (858.00, 415.00, 18.50) and carries no target, no walk-away, no other
  supplier's name or price; one mail per supplier;
- round 2 (the final round) is proposed with the default ticks: per item the lead plus the next two cheapest who replied, so with
  four suppliers on the bearing the dearest (SUP-002, 460.00) is NOT ticked and the three others are; copper and gasket go to
  everyone who quoted them (three suppliers each);
- the asks are the targets 875.16, 423.30 and 18.87, net unit prices before freight (the walk-away is never sent: 900.90, 435.75, 19.43 appear nowhere), one message
  per supplier listing exactly its ticked items, each with its own ask; Deccan (no copper) gets only the bearing and the gasket;
- unticking an item (the buyer's choice: Shree's gasket) removes it from that supplier's message and only from it; a supplier with
  nothing ticked (SUP-002) gets no round-2 mail;
- no message names another supplier or carries another supplier's price (the recipient's own prices are its own: 445.00 is both
  Shree's own bearing price and Deccan's first one, and is fine in Shree's mail).
"""

from typing import Any

import negot as N
from g9 import Apex
from lib import Outcome

# --- routes and fields (all in evals/negot.py): ROUND_DRAFT and ROUND_SEND are per supplier; `negot.draft_round` makes the whole round
# --- out of them (round 1 asks every supplier about every item it quoted, later rounds use the platform's own default ticks) ---

ID = "E359"
TITLE = "Round messages: one per supplier, asks as the spec says, no walk-away or other supplier's name or price, target only in the final round"
REQUIREMENT = (
    "Negotiation spec s3: round 1 asks the last paid, round 2 (final) the target; default ticks are the lead plus the next 2; "
    "one message per supplier listing its ticked items; never the walk-away, another supplier's name or price, or the target "
    "before the final round"
)
PREFIX = "e359"
FOURTH = "SUP-002"


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    sc = N.spec_scene(co, box, 1, extra=[(FOURTH, {N.BEARING: "460.00"}, "0.00")])
    ln = sc.lines
    everyone = [N.SHREE, N.PUNE, N.DECCAN, FOURTH]
    prices: dict[str, set[str]] = {s: set() for s in everyone}
    for table in (N.FIRST, N.ROUND1, N.ROUND2):
        for sup, per in table.items():
            prices[sup] |= {p for p in per.values() if p}
    prices[FOURTH] |= {"460.00"}
    targets = {c: N.target_of(N.D(lp)) for c, _, lp, _ in N.SPEC_ITEMS}
    walks = {c: N.walk_away_of(N.D(lp)) for c, _, lp, _ in N.SPEC_ITEMS}
    paid = {c: N.D(lp) for c, _, lp, _ in N.SPEC_ITEMS}
    quoted = {  # who quoted which item (the first quotes)
        N.SHREE: [N.COPPER, N.BEARING, N.GASKET], N.PUNE: [N.COPPER, N.BEARING, N.GASKET],
        N.DECCAN: [N.BEARING, N.GASKET], FOURTH: [N.BEARING],
    }  # fmt: skip

    def audit(
        label: str, sup: str, body: str, asks: list[Any], forbidden: list[Any]
    ) -> None:
        others = [p for s in everyone if s != sup for p in prices[s]]
        for problem in N.audit_message(
            body, own_prices=prices[sup], other_prices=others, asks=asks, forbidden_figures=forbidden,
            other_names=N.other_name_tokens(co, sup, everyone),
        ):  # fmt: skip
            check(False, f"{label}, to {sup}: {problem}")

    # ---- round 1 (sent while the scene was made): the last paid, never the target or the walk-away ----------------------
    mails1 = sc.mails.get(1) or []
    check(bool(mails1), "round 1 sent no mail")
    for sup in everyone:
        got = N.mails_to(sc, sup, mails1)
        check(
            len(got) == 1,
            f"round 1: {sup} got {len(got)} mails, one message per supplier is wanted",
        )
        if got:
            audit(
                "round 1",
                sup,
                str(got[0]["body"]),
                [paid[c] for c in quoted[sup]],
                [*targets.values(), *walks.values()],
            )

    # ---- round 2 as proposed: the final round, default ticks ----------------------------------------------------------------
    draft = N.draft_round(co, sc)
    check(
        int(draft.get(N.F_ROUND) or 0) == 2,
        f"the draft is round {draft.get(N.F_ROUND)}, expected round 2",
    )
    check(
        draft.get(N.F_FINAL) is True,
        f"round 2 should be marked final, the draft says {draft.get(N.F_FINAL)!r}",
    )
    by_sup = {str(m[N.F_SUPPLIER]): m for m in draft[N.F_MESSAGES]}
    code_of_line = {v: k for k, v in ln.items()}
    for sup in (N.SHREE, N.PUNE, N.DECCAN):
        check(sup in by_sup, f"round 2: no message drafted for {sup}")
    for sup, m in by_sup.items():
        ticked = {
            code_of_line[int(i[N.F_LINE])]
            for i in m[N.F_ITEMS]
            if i.get(N.F_TICKED, True)
        }
        if sup == FOURTH:
            check(
                not ticked,
                f"round 2: {FOURTH} is the dearest of four on the bearing (460.00) and must not be ticked, the draft ticks {sorted(ticked)}",
            )
            continue
        check(
            ticked == set(quoted[sup]),
            f"round 2: {sup} should be asked for {sorted(quoted[sup])}, the draft ticks {sorted(ticked)}",
        )
        for i in m[N.F_ITEMS]:
            code = code_of_line[int(i[N.F_LINE])]
            if i.get(N.F_TICKED, True) and i.get(N.F_ASK) is not None:
                check(
                    N.D(i[N.F_ASK]) == targets[code],
                    f"round 2: {sup}'s ask for {code} is {i[N.F_ASK]}, the target is {targets[code]}",
                )
    if FOURTH not in by_sup:
        out.notes.append(
            f"{FOURTH} has no message in the round 2 draft at all (nothing ticked): accepted"
        )

    # ---- round 2 as sent: the buyer unticks Shree's gasket ------------------------------------------------------------------
    ticks = N.default_ticks(draft)
    ticks[N.SHREE] = [x for x in ticks.get(N.SHREE, []) if x != ln[N.GASKET]]
    mails2 = N.send_round(co, sc, ticks)
    check(
        not N.mails_to(sc, FOURTH, mails2),
        f"round 2: {FOURTH} had nothing ticked and still got a mail",
    )
    expected = {
        N.SHREE: [N.COPPER, N.BEARING],
        N.PUNE: [N.COPPER, N.BEARING, N.GASKET],
        N.DECCAN: [N.BEARING, N.GASKET],
    }
    for sup, items in expected.items():
        got = N.mails_to(sc, sup, mails2)
        check(
            len(got) == 1,
            f"round 2: {sup} got {len(got)} mails, one message per supplier is wanted",
        )
        if not got:
            continue
        body = str(got[0]["body"])
        skipped = [
            targets[c] for c in (N.COPPER, N.BEARING, N.GASKET) if c not in items
        ]
        audit(
            "round 2",
            sup,
            body,
            [targets[c] for c in items],
            [*walks.values(), *skipped],
        )
    out.metrics["round 1 mails"] = len(mails1)
    out.metrics["round 2 mails"] = len(mails2)
    out.metrics["checks"] = check.done
