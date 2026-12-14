"""E366: an item never bought, late replies and changed terms (negotiation spec section 3), written from the spec alone.

An item with no last paid (an Apex item no order has ever bought; the eval looks for one in the company's own order rows) on an
RFQ of 100, two suppliers quoting 100.00 and 110.00:
- it goes straight to ONE best-and-final round: the first draft is round 1 and marked final, the mail asks for the page's target
  (which must be one of the quotes, 'the best other quote, as quoted'), never carries the walk-away (target + 5%, half up, which the
  page shows), and no further round can be drafted; outcomes show after it. When the target is another supplier's quote the mail
  asks for 'your best and final price' with NO figure (owner rule: a competitor's price is never sent);
- with no target either (a single quote, nobody to compare with) the mail asks for 'your best and final price' and carries no figure;
- a reply after the deadline: the buyer records it (the day pinned after the counter-offer's reply-by date), an audit row says it
  was entered late (after the deadline) by the buyer; after the award a reply can no longer be recorded;
- a supplier's reply may change delivery days and payment days: the change waits as pending until the buyer accepts or rejects it.
In this build the target of an item never bought is the best OTHER quote (here 110.00) and the lead (100.00) is already inside it, so the
item is closed ('The best offer is already inside the target') and no round can be drafted: the first part stops there with that
finding, and the late reply and the changed terms are then judged on an item that was bought (last paid 100.00), which is all they need.
"""

import re
from datetime import timedelta
from typing import Any

import g9
import negot as N
from g9 import Apex
from lib import Outcome

# --- routes (all in evals/negot.py): ROUND_DRAFT, ROUND_SEND (per supplier), REPLY_RECORD (late-reply), CHANGE_DECIDE (terms); the supplier's own
# --- answers are made with `negot.supplier_reply` (what the portal route does) ---

ID = "E366"
TITLE = "An item never bought: one best-and-final round; late replies recorded by the buyer; changed terms accepted or rejected"
REQUIREMENT = (
    "Negotiation spec s3: no last paid goes straight to one best-and-final round asking for the target (else 'your best and final "
    "price'); a late reply may be recorded by the buyer until the award, audited; a supplier may change delivery and payment days "
    "and the buyer accepts or rejects"
)
PREFIX = "e366"
CANDIDATES = ["FA-01", "CA-01", "RM-12"]  # no order line of the dataset names them


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def never_bought(co: Apex, avoid: str = "") -> str:
    """An item no order of the company's history has ever bought (read from the dataset's own order lines)."""
    bought = {x["item_code"] for x in co.rows("history", "po_line")}
    for code in CANDIDATES:
        if code not in bought and code != avoid:
            return code
    raise N.Setup(f"every candidate item {CANDIDATES} has been bought before")


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    item = never_bought(co)
    try:
        _best_and_final(co, check, box, item)
    except N.Refused as exc:
        check(
            False,
            f"{item}: the one best-and-final round of an item never bought could not be drafted or sent: {exc}",
        )
    _terms_and_late(co, check, box)
    _no_target(co, check, box, never_bought(co, avoid=item))
    out.metrics["never bought item"] = item
    out.metrics["checks"] = check.done


def _best_and_final(co: Apex, check: Any, box: Any, item: str) -> None:
    sc = N.make_rfq(co, [(item, 100, None)], [N.SHREE, N.PUNE], box=box)
    N.enter_ok(co, sc, N.SHREE, {item: "100.00"}, "0.00")
    N.enter_ok(co, sc, N.PUNE, {item: "110.00"}, "0.00")
    ln = sc.lines[item]
    plan = sc.item(item)["plan"] or {}
    check(
        plan.get("ask") is None,
        f"{item}: the page shows a last paid {plan.get('ask')} for an item never bought",
    )
    target = plan.get("target")
    if target is None:
        check(
            False,
            "a never-bought item with two quotes has no target: the best other quote should set one",
            "medium",
        )
    else:
        check(
            N.D(target) in (N.D("100.00"), N.D("110.00")),
            f"the target {target} is not one of the quotes (the best other quote, as quoted)",
        )
        check(
            N.D(plan["walk_away"]) == N.paise(N.D(target) * N.D("1.05")),
            f"the walk-away {plan['walk_away']} is not the target {target} + 5% = {N.paise(N.D(target) * N.D('1.05'))}",
        )
    draft = N.draft_round(
        co, sc
    )  # a refusal (the item is closed, say) ends this part with one finding
    check(
        int(draft.get(N.F_ROUND) or 0) == 1,
        f"the first draft for a never-bought item is round {draft.get(N.F_ROUND)}, expected round 1",
    )
    check(
        draft.get(N.F_FINAL) is True,
        f"a never-bought item goes to ONE best-and-final round: the draft says final {draft.get(N.F_FINAL)!r}",
    )
    mails = N.send_round(co, sc)
    for sup in (N.SHREE, N.PUNE):
        got = N.mails_to(sc, sup, mails)
        check(
            len(got) == 1, f"the final round sent {sup} {len(got)} mails, one is wanted"
        )
        if got:
            body = str(got[0]["body"])
            others = {N.SHREE: "110.00", N.PUNE: "100.00"}  # the other supplier's quote: never sent
            check(
                re.search(r"best and final price", body, re.IGNORECASE) is not None,
                f"the mail to {sup} does not ask for 'your best and final price'",
            )
            check(
                not N.figure(body, others[sup]),
                f"the mail to {sup} carries the other supplier's price {others[sup]}",
            )
            if target is not None:
                check(
                    not N.figure(body, target),
                    f"the mail to {sup} carries the target {target}, which is another supplier's quote",
                )
            if plan.get("walk_away"):
                check(
                    not N.figure(body, plan["walk_away"]),
                    f"the mail to {sup} carries the walk-away {plan['walk_away']}",
                )
    again = N._ask(co, sc, N.ROUND_DRAFT, "ROUND_DRAFT", N.SHREE, [ln])
    check(
        again.status_code in (409, 422),
        f"a second round was offered for a never-bought item ({again.status_code}); there is only one",
    )
    N.supplier_reply(co, sc, N.SHREE, {item: "100.00"})
    lanes = sc.item(item)["lanes"]
    check(
        all(lane.get("outcome") for lane in lanes if lane.get("supplier") == N.SHREE),
        f"after the final round the supplier that answered should show an outcome: {[lane.get('outcome') for lane in lanes]}",
    )


def _terms_and_late(co: Apex, check: Any, box: Any) -> None:
    """Changed terms and a late reply, on an item that was bought (last paid 100.00): one round is sent to three suppliers."""
    sc = N.make_rfq(
        co, [(N.BEARING, 100, "100.00")], [N.SHREE, N.PUNE, N.DECCAN], box=box
    )
    for sup, price in ((N.SHREE, "110.00"), (N.PUNE, "112.00"), (N.DECCAN, "115.00")):
        N.enter_ok(co, sc, sup, {N.BEARING: price}, "0.00")
    ln = sc.lines[N.BEARING]
    N.send_round(co, sc)

    # ---- changed terms: pending until the buyer decides -----------------------------------------------------------------------
    offer = N.supplier_reply(
        co, sc, N.SHREE, {N.BEARING: "108.00"}, delivery_days=3, payment_days=60
    )
    changes = N.terms_changes(sc.page())
    check(
        [c["id"] for c in changes] == [offer],
        f"a reply that changes the delivery to 3 days and payment to 60 days is not listed as a change for the buyer to decide: {changes}",
    )
    for change in changes[:1]:
        d = N.call(
            co,
            "Buyer",
            "POST",
            N.CHANGE_DECIDE.format(rfq=sc.rfq, offer=change["id"]),
            "CHANGE_DECIDE",
            {"decision": "accept"},
        )
        check(
            d.status_code == 200,
            f"the buyer's accept answered {d.status_code} {d.text[:200]}",
        )
    check(
        not N.terms_changes(sc.page()),
        "a decided change is still waiting for the buyer",
    )

    # ---- a late reply: recorded by the buyer, audited, until the award ------------------------------------------------------------
    pune, deccan = N.open_offer(co, sc, N.PUNE), N.open_offer(co, sc, N.DECCAN)
    late_day = pune["reply_by"] + timedelta(days=1)
    while late_day.weekday() >= 5:
        late_day += timedelta(days=1)
    with g9.pinned(late_day):
        mark = co.one("select coalesce(max(id), 0) from audit_event")
        late = {
            "action": "revise",
            "prices": {str(ln): "95.00"},
            "how": "email",
            "note": "E366: the reply came on paper",
        }
        r = N.call(
            co,
            "Buyer",
            "POST",
            N.REPLY_RECORD.format(rfq=sc.rfq, offer=pune["id"]),
            "REPLY_RECORD",
            late,
        )
        check(
            r.status_code == 200,
            f"the buyer recording Pune's reply after its deadline ({late_day}) answered {r.status_code} {r.text[:200]}",
        )
        rows = co.qd(
            "select action, actor_id, coalesce(after::text, '') || ' ' || coalesce(reason, '') as blob from audit_event where id > :m",
            m=mark,
        )
        check(
            any(
                re.search(
                    r"late|after the deadline|after_deadline",
                    f"{x['action']} {x['blob']}",
                    re.IGNORECASE,
                )
                and re.search(r"buyer", f"{x['actor_id']} {x['blob']}", re.IGNORECASE)
                for x in rows
            ),
            f"no audit row says the reply was entered late by the buyer: {[x['action'] for x in rows]}",
        )
        won = co.award(
            sc.rfq, {ln: N.PUNE}, reason="E366: the late reply is the best price"
        )
        check(
            won.status_code in (200, 202),
            f"awarding after recording the late reply answered {won.status_code} {won.text[:200]}",
        )
        r = N.call(
            co,
            "Buyer",
            "POST",
            N.REPLY_RECORD.format(rfq=sc.rfq, offer=deccan["id"]),
            "REPLY_RECORD",
            {**late, "prices": {str(ln): "90.00"}},
        )
        check(
            r.status_code in (409, 422),
            f"a reply recorded after the award answered {r.status_code}, expected a refusal",
        )


def _no_target(co: Apex, check: Any, box: Any, other: str) -> None:
    """No target either: 'your best and final price', no figure."""
    sc2 = N.make_rfq(co, [(other, 100, None)], [N.SHREE, N.PUNE], box=box)
    N.enter_ok(co, sc2, N.SHREE, {other: "100.00"}, "0.00")
    plan2 = sc2.item(other)["plan"] or {}
    check(
        plan2.get("target") is None,
        f"a never-bought item with one quote has a target {plan2.get('target')}: nobody to compare with",
    )
    mails = N.send_round(co, sc2)
    got = N.mails_to(sc2, N.SHREE, mails)
    check(
        len(got) == 1, f"the single-quote round sent {len(got)} mails to the supplier"
    )
    if got:
        body = str(got[0]["body"])
        check(
            re.search(r"best and final price", body, re.IGNORECASE) is not None,
            "the mail does not ask for 'your best and final price'",
        )
        check(
            not re.search(r"\d+\.\d{2}", body),
            f"the mail carries a figure though there is no target: {re.findall(r'.{20}[0-9]+[.][0-9]{2}.{5}', body)[:2]}",
        )
