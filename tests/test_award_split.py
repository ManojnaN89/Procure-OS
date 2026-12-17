"""One supplier by default (owner decisions 9 Dec): a line is shared only when no one supplier covers it or the split
saves the rule's percent; the reason is in words and a model may only reword it with the code's own numbers; an award can
be made as soon as every invited supplier has replied; the suppliers that won nothing can be told, once, with no price."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_ai_steps import Scripted
from test_orders import TODAY, _quote, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_supplier_selection import _one_line, _owner_rule, _quote_part

from p2p.ai_steps import sourcing_note
from p2p.ai_steps.gateway import Gateway
from p2p.formulas import selection as sel
from p2p.orders import quotes, selection_rule
from p2p.platform import sod, timeline, worker
from p2p.sourcing import award_notice

D = Decimal
BUYER = sod.user(7)
SPLIT = [("S1", D(3)), ("S2", D(2))]


def _split_rfq(shop: Session, outbox: Outbox, *, owner_rule: bool = True) -> str:  # noqa: F811
    """S1 offers 3 of 5 at 100, S2 and S3 offer all 5 at 120 and 130: the recommended split is S1 3 and S2 2."""
    if owner_rule:
        _owner_rule(shop)
    _, rfq = _one_line(shop, outbox)
    _quote_part(shop, rfq, "S1", "100", "3")
    _quote(shop, rfq, "S2", "120")
    _quote(shop, rfq, "S3", "130")
    return rfq


# ---- the reason, and the supplier who is later but cheaper -------------------------------------------------


def test_a_cheaper_supplier_that_cannot_deliver_in_time_is_named_and_the_others_are_split(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given the cheapest supplier is six days late and one of the others can supply only part
    _owner_rule(shop)
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "80", days=20)
    _quote_part(shop, rfq, "S2", "90", "3")
    _quote(shop, rfq, "S3", "120")

    (line,) = quotes.comparison(shop, rfq, TODAY).lines

    # then the late supplier is not recommended, the on-time ones are split, and the reason says so
    assert line.split_recommended and line.recommended is None
    assert line.why == (
        "Splitting saves ₹ 90.00 (15.00%), at least the 2% the rule asks: Bravo Supplies 3 NOS and Charlie Works 2 NOS; "
        "Alpha Traders is cheaper but delivers 6 days after the need-by date"
    )


def test_the_capacity_reason_is_in_the_comparison(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    # given neither supplier can supply all 5
    _, rfq = _one_line(shop, outbox)
    _quote_part(shop, rfq, "S1", "100", "3")
    _quote_part(shop, rfq, "S2", "120", "4")

    (line,) = quotes.comparison(shop, rfq, TODAY).lines

    assert line.split is not None and line.split.single is None and line.split_recommended
    assert line.why == "Alpha Traders can give only 3 of 5 NOS; Bravo Supplies delivers the rest"


def test_one_supplier_is_recommended_when_the_split_saves_less_than_the_rule_asks(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given S1 offers 3 at 119.50 against S2's 120 for all 5: the split saves 1.50 of 600, which is 0.25%
    _owner_rule(shop)
    _, rfq = _one_line(shop, outbox)
    _quote_part(shop, rfq, "S1", "119.50", "3")
    _quote(shop, rfq, "S2", "120")

    (line,) = quotes.comparison(shop, rfq, TODAY).lines

    assert not line.split_recommended and line.recommended == "S2"
    assert line.why.endswith("Splitting saves ₹ 1.50 (0.25%), below the 2% the rule asks: all to Bravo Supplies")


# ---- the reason reworded by a model, checked against the code's facts --------------------------------------


def _gateway(*answers: str) -> Gateway:
    provider = Scripted({"cheap": list(answers)})
    return Gateway({"fake": provider}, {"award_reason": [("fake", "cheap")]}, sleep=lambda s: None)


def _ranking(db: Session) -> dict[str, Any]:
    return dict(
        db.execute(text("select * from recommendation where kind = 'ranking' order by id desc limit 1"))
        .mappings()
        .one()
    )


def test_the_models_wording_of_the_reason_is_kept_when_its_numbers_are_the_codes(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _split_rfq(shop, outbox)
    rec = _ranking(shop)
    assert "Splitting saves ₹ 60.00 (10.00%), at least the 2% the rule asks" in rec["summary"]

    words = "Alpha Traders can supply 3 and Bravo Supplies 2; splitting saves ₹ 60.00 (10.00%), more than the 2% the rule asks."
    assert sourcing_note.explain(shop, rec["id"], _gateway(f'{{"note": "{words}"}}')) == "ai"

    assert _ranking(shop)["ai_note"] == words
    step = shop.execute(text("select action, actor_id from audit_event where action = 'ai_step.accepted'")).one()
    assert tuple(step) == ("ai_step.accepted", "award_reason")
    assert rfq  # the ranking belongs to this RFQ


def test_a_model_that_invents_a_number_is_refused_and_the_codes_sentence_stays(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    _split_rfq(shop, outbox)
    rec = _ranking(shop)

    invented = "Splitting between Alpha Traders and Bravo Supplies saves ₹ 75.00 (12.50%)."
    assert sourcing_note.explain(shop, rec["id"], _gateway(f'{{"note": "{invented}"}}')) == "template"

    kept = _ranking(shop)
    assert kept["ai_note"] is None and kept["summary"] == rec["summary"]
    why = shop.execute(
        text("select reason from audit_event where action = 'ai_step.rejected' order by id desc limit 1")
    ).scalar_one()
    assert why.startswith("not in the evidence: number 12.5")


# ---- the rule's versions -----------------------------------------------------------------------------------


def test_old_awards_keep_the_rule_version_they_used_and_a_new_version_carries_the_new_fields(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _split_rfq(shop, outbox, owner_rule=False)
    quotes.award(shop, rfq, {}, BUYER, as_of=TODAY, splits={1: SPLIT})

    tomorrow = TODAY + timedelta(days=1)
    version = selection_rule.save_rule(
        shop, sod.user(1), effective_from=tomorrow, split_min_saving_pct=D("5.5"), max_suppliers=2
    )

    assert version == 2
    old, new = selection_rule.rule_for(shop, TODAY), selection_rule.rule_for(shop, tomorrow)
    # the version that was in force before this rule existed kept its meaning: 0 percent, 8 suppliers
    assert (old.version, old.split_min_saving_pct, old.max_suppliers) == (1, D("0.00"), 8)
    assert (new.version, new.split_min_saving_pct, new.max_suppliers) == (2, D("5.50"), 2)
    assert shop.execute(text("select distinct selection_rule from award")).scalar_one() == "supplier_selection v1"
    change = shop.execute(
        text("select before, after from audit_event where action = 'supplier_selection.change'")
    ).one()
    assert (D(change[0]["split_min_saving_pct"]), D(change[1]["split_min_saving_pct"])) == (D("0"), D("5.5"))
    # what is not given is kept, and a rule that makes no sense is refused
    kept = selection_rule.save_rule(shop, sod.user(1), effective_from=tomorrow + timedelta(days=1), method="weighted")
    assert selection_rule.rule_for(shop, tomorrow + timedelta(days=1)).max_suppliers == 2 and kept == 3
    with pytest.raises(selection_rule.SelectionRuleError, match="at least one supplier"):
        selection_rule.save_rule(shop, sod.user(1), effective_from=tomorrow + timedelta(days=2), max_suppliers=0)


def _open_lines(n: int = 4, **kw: Any) -> list[quotes.LineComparison]:
    return [
        quotes.LineComparison(i, i, None, f"Item {i}", D(10), "NOS", None, [], f"S{i}", "x", **kw)
        for i in range(1, n + 1)
    ]


def _offer(code: str, price: str = "100") -> sel.SplitOffer:
    return sel.SplitOffer(code, D(price), D(0), None, None, D(0))


RULE3 = sel.SelectionRule(1, "total_cost", sel.Weights(D(40), D(30), D(20), D(10)), (), True, max_suppliers=3)


def test_the_supplier_limit_caps_the_recommendation_of_a_whole_rfq() -> None:
    # four open lines, each recommended to a different supplier: the cap brings them to three
    lines = _open_lines()
    inputs = {n: (D(10), [_offer(f"S{n}"), _offer("S5", "101")]) for n in range(1, 5)}

    assert quotes._cap_suppliers(lines, inputs, RULE3) is None

    # S1 and S2 keep their own lines at 100; S5 (101) covers the other two: three suppliers, the cheapest such set
    assert [x.recommended for x in lines] == ["S1", "S2", "S5", "S5"]
    # each line keeps its earlier words and gets the cap note; a buyer decides these lines, never the system
    assert all(x.why.startswith("x; At most 3 suppliers are allowed for the award") and x.capped for x in lines)


def test_when_the_limit_cannot_be_met_the_recommendations_stay_and_one_note_says_so() -> None:
    lines = _open_lines()
    only = {n: (D(10), [_offer(f"S{n}")]) for n in range(1, 5)}

    note = quotes._cap_suppliers(lines, only, RULE3)

    assert note == "More than 3 suppliers would be needed to cover every line: the buyer chooses"
    assert [x.recommended for x in lines] == ["S1", "S2", "S3", "S4"] and not any(x.capped for x in lines)


def test_suppliers_already_awarded_on_earlier_lines_count_toward_the_limit() -> None:
    done = [quotes.LineComparison(9, 9, None, "Done", D(10), "NOS", None, [], None, "x", awarded="S8",
                                  awarded_parts=[("S8", D(10))])]  # fmt: skip
    lines = done + _open_lines(3)
    # S8 cannot supply the open lines: S8 plus S1, S2, S3 is four suppliers
    own = {n: (D(10), [_offer(f"S{n}")]) for n in (1, 2, 3)}
    note = quotes._cap_suppliers(lines, {**own, 9: (D(10), [])}, RULE3)
    assert (
        note
        == "More than 3 suppliers would be needed to cover every line counting those already awarded: the buyer chooses"
    )
    # when S8 also quoted the open lines, they go to S8 and one more, within the limit
    wide = {n: (D(10), [_offer(f"S{n}"), _offer("S8", "101")]) for n in (1, 2, 3)}
    lines = done + _open_lines(3)
    assert quotes._cap_suppliers(lines, {**wide, 9: (D(10), [])}, RULE3) is None
    assert [x.recommended for x in lines[1:]] == ["S1", "S2", "S8"]
    # three awarded and one more open supplier is within the limit: nothing to change
    fine = done + _open_lines(2)
    assert (
        quotes._cap_suppliers(fine, {1: (D(10), [_offer("S1")]), 2: (D(10), [_offer("S2")]), 9: (D(10), [])}, RULE3)
        is None
    )
    assert not any(x.capped for x in fine)


def test_inside_the_chosen_set_a_line_is_split_only_when_it_passes_the_rules_test() -> None:
    # S1 offers 5 of 10 at 96 and S2 all 10 at 100: sharing saves 2% of 1000
    offers = [sel.SplitOffer("S1", D(96), D(0), D(5), None, D(0)), _offer("S2")]
    line = sel.CapLine(D(10), offers)
    both = {"S1", "S2"}
    assert [p.supplier_code for p in sel.line_cover(line, both, D(2), 3) or []] == ["S1", "S2"]
    assert [p.supplier_code for p in sel.line_cover(line, both, D("2.01"), 3) or []] == ["S2"]  # 2.00% is below 2.01%
    # when S1 is the only one in the set, no one covers the line
    assert sel.line_cover(line, {"S1"}, D(2), 3) is None
    # no single supplier covers it: it is shared whatever the percent
    only_parts = sel.CapLine(D(10), [sel.SplitOffer("S1", D(96), D(0), D(5), None, D(0)),
                                     sel.SplitOffer("S2", D(100), D(0), D(5), None, D(0))])  # fmt: skip
    assert len(sel.line_cover(only_parts, both, D(50), 3) or []) == 2


def test_under_the_weighted_method_the_cap_keeps_the_recommendation_and_follows_the_rules_order() -> None:
    # S2 is dearer but scores best; S1 is the cheapest. Line 1 recommends S2, line 2 recommends S3.
    s2_part = _offer("S2", "110").as_part(D(10))
    s3_part = _offer("S3", "110").as_part(D(10))
    lines = {
        1: sel.CapLine(D(10), [_offer("S1"), _offer("S2", "110")], (s2_part,), ("S2", "S1")),
        2: sel.CapLine(D(10), [_offer("S1"), _offer("S3", "110")], (s3_part,), ("S3", "S1")),
    }
    # with room for one supplier only S1 can cover both lines, and S1 is picked by the same order
    got = sel.cover_within(lines, 1)
    assert got is not None and {p.supplier_code for parts in got.values() for p in parts} == {"S1"}
    # with room for two, both recommendations are kept (S2 and S3 are dearer than S1, but they are what the rule chose)
    two = sel.cover_within({1: lines[1], 2: lines[2]}, 2)
    assert two is not None
    assert {n: [p.supplier_code for p in parts] for n, parts in two.items()} == {1: ["S2"], 2: ["S3"]}
    # a recommendation outside the set is replaced by the best-ranked supplier inside it, not the cheapest
    ranked = sel.CapLine(D(10), [_offer("S1", "90"), _offer("S4", "120"), _offer("S5", "130")], (), ("S5", "S4", "S1"))
    assert [p.supplier_code for p in sel.line_cover(ranked, {"S1", "S4"}, D(2), 3) or []] == ["S4"]


def test_the_reason_names_the_recommended_supplier_when_it_is_not_the_cheapest_single() -> None:
    plan = sel.plan_split(
        D(10), [sel.SplitOffer("S1", D("99.9"), D(0), D(5), None, D(0)), _offer("S2"), _offer("S3", "105")]
    )
    assert plan is not None and not plan.worthwhile
    assert plan.reason({"S2": "Shree", "S3": "Deccan"}, chosen="S3").endswith("all to Deccan")
    assert plan.reason({"S2": "Shree", "S3": "Deccan"}).endswith("all to Shree")


def test_the_autopilot_close_selects_only_what_quotes_auto_award_would() -> None:
    from p2p.sourcing import autopilot_buying

    plain = _open_lines(1)[0]
    assert autopilot_buying._recommended(plain) == [("S1", D(10))]
    # a line that sharing would save on (here 1%, below the rule's percent) waits for the buyer
    saving = quotes.LineComparison(2, 2, None, "Item 2", D(10), "NOS", None, [], "S2", "x")
    saving.split = sel.plan_split(D(10), [sel.SplitOffer("S1", D(99), D(0), D(5), None, D(0)), _offer("S2")])
    assert saving.split is not None and saving.split.saving > 0 and not saving.split.worthwhile
    assert autopilot_buying._recommended(saving) == []
    # so does a line that is shared because it saves enough, one nobody covers, and one the supplier limit changed
    shared = quotes.LineComparison(3, 3, None, "Item 3", D(10), "NOS", None, [], None, "x")
    shared.split = sel.plan_split(D(10), [sel.SplitOffer("S1", D(90), D(0), D(5), None, D(0)), _offer("S2")])
    assert shared.split is not None and shared.split.worthwhile
    assert autopilot_buying._recommended(shared) == []
    capped = quotes.LineComparison(4, 4, None, "Item 4", D(10), "NOS", None, [], "S5", "x", capped=True)
    assert autopilot_buying._recommended(capped) == []


# ---- awarding before the deadline -------------------------------------------------------------------------


def test_an_award_is_possible_before_the_deadline_once_every_invited_supplier_has_replied_or_declined(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given the RFQ is still open (its deadline is ahead) and only two of three invited suppliers have quoted
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100")
    _quote(shop, rfq, "S2", "110")
    assert shop.execute(text("select due_date from rfq where no = :n"), {"n": rfq}).scalar_one() > TODAY
    assert quotes.comparison(shop, rfq, TODAY).waiting_for == ["S3"]
    # the system never selects by itself while a supplier is still to reply
    assert quotes.auto_award(shop, shop.info["slug"], rfq, as_of=TODAY) is None
    assert shop.execute(text("select count(*) from award")).scalar_one() == 0

    # when the third declines, nobody is awaited
    shop.execute(text("update rfq_supplier set declined = true where rfq_no = :n and supplier_code = 'S3'"), {"n": rfq})
    shop.commit()
    assert quotes.comparison(shop, rfq, TODAY).waiting_for == []

    # then the buyer awards now, before the deadline
    done = quotes.award(shop, rfq, {1: "S1"}, BUYER, as_of=TODAY)
    assert done.complete and done.awarded == {1: "S1"}


# ---- telling the suppliers that won nothing ----------------------------------------------------------------


def _sent_to(db: Session) -> dict[str, dict[str, str]]:
    worker.run_once(tenant=db.info["slug"], limit=50)
    return {
        r["to_addr"]: dict(r)
        for r in db.execute(
            text(
                "select to_addr, subject, body_text from email_message where linked_type = 'award' "
                "and direction = 'out' and status = 'sent'"
            )
        ).mappings()
    }


def test_each_supplier_that_won_nothing_gets_one_polite_note_with_no_price_or_winner(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given S1 and S2 share the line and S3 quoted too, and the buyer keeps the box ticked
    rfq = _split_rfq(shop, outbox)

    done = quotes.award(shop, rfq, {}, BUYER, as_of=TODAY, splits={1: SPLIT}, tell_others=True)

    # then only S3, who won no part of anything, is told: once, in the fixed words
    assert done.complete
    got = _sent_to(shop)
    assert list(got) == ["s3@supplier.example"]
    note = got["s3@supplier.example"]
    assert note["subject"] == f"Your quotation for {rfq}"
    assert note["body_text"].startswith("Dear ")
    for secret in ("₹", "Rs", "130", "Alpha", "Bravo", "price", "cheaper"):
        assert secret not in note["body_text"]
    assert (
        f"Thank you for your quotation for {rfq}; on this occasion we have placed the order elsewhere."
        in note["body_text"]
    )
    # it is audited with the Message-ID, shown in the RFQ's activity, and not sent twice
    sent = shop.execute(
        text("select after from audit_event where action = :a"), {"a": award_notice.ACTION}
    ).scalar_one()
    assert list(sent["sent"]) == ["S3"]
    assert award_notice.losers(shop, rfq) == []
    what = [e["what"] for e in timeline.rfq_timeline(shop, rfq)]
    assert "Told Charlie Works that the order went to another supplier" in what


def test_nobody_is_told_when_the_box_is_not_ticked(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _split_rfq(shop, outbox)
    quotes.award(shop, rfq, {}, BUYER, as_of=TODAY, splits={1: SPLIT})  # the default: no note
    assert _sent_to(shop) == {}
    assert (
        shop.execute(
            text("select count(*) from audit_event where action = :a"), {"a": award_notice.ACTION}
        ).scalar_one()
        == 0
    )


def test_a_supplier_without_an_email_address_is_skipped_and_one_that_declined_is_not_told(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given S3 has no contact email, and S2 won nothing
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100")
    _quote(shop, rfq, "S2", "110")
    _quote(shop, rfq, "S3", "120")
    shop.execute(text("update supplier_contact set email = null where supplier_code = 'S3'"))
    shop.commit()

    quotes.award(shop, rfq, {1: "S1"}, BUYER, as_of=TODAY, tell_others=True)

    assert list(_sent_to(shop)) == ["s2@supplier.example"]
    after = shop.execute(
        text("select after from audit_event where action = :a"), {"a": award_notice.ACTION}
    ).scalar_one()
    assert list(after["sent"]) == ["S2"] and after["skipped"] == {"S3": "no email address on file"}


def test_a_lapsed_award_is_not_a_win(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    rfq = _split_rfq(shop, outbox)
    quotes.award(shop, rfq, {}, BUYER, as_of=TODAY, splits={1: SPLIT})
    assert award_notice.losers(shop, rfq) == ["S3"]

    shop.execute(text("update award set lapsed_at = now() where supplier_code = 'S2'"))
    shop.commit()

    assert award_notice.losers(shop, rfq) == ["S2", "S3"]
