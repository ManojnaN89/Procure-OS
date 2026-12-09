"""Supplier selection (plan step 6, P1-34): the must-haves that drop a quote, the total cost compared (GST shown but not
counted when the input credit is claimed), the weighted score and the tie-break as versioned data, splitting a line only
when it saves the rule's percent of the single award, the written reasons, the orders per supplier, the printable RFQ and the Apex
copper wire example."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_buying_route import _apex, _ask, _bought
from test_order_changes import _pdf_text
from test_orders import TODAY, _comp, _headers, _logins, _quote, _sent_rfq, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, _auto_send, _source, db, outbox  # noqa: F401 - fixtures

from p2p.agents import autonomy
from p2p.formulas import selection as sel
from p2p.main import app
from p2p.orders import quotes, selection_rule, service
from p2p.platform import permissions, proposals, sod

D = Decimal
client = TestClient(app)
BUYER = sod.user(7)
PROPOSER = sod.user(90007)  # a buyer who is nobody else in the test company, so the Manager may approve
NEED_BY = date(2026, 11, 20)  # every test request line is needed fourteen days after TODAY
RULE = sel.SelectionRule(1, "total_cost", sel.Weights(D(40), D(30), D(20), D(10)), ("delivery", "vendor_score"), True)


def facts(**kw: object) -> sel.OfferFacts:
    """A quote that passes every must-have unless told otherwise."""
    base: dict[str, object] = {
        "as_of": TODAY,
        "qty": D(5),
        "need_by": NEED_BY,
        "valid_until": date(2026, 12, 31),
        "delivery_days": 5,
        "moq": None,
        "gst_rate": D(18),
        "expected_gst_rate": D(18),
        "supplier_status": "active",
        "approved": True,
        "gst_reg_type": "regular",
        "gstin": "27AAAAA0000A1Z5",
    }
    return sel.OfferFacts(**{**base, **kw})  # type: ignore[arg-type]


# ---- the must-haves ------------------------------------------------------------------------------


@pytest.mark.parametrize(("days", "dropped"), [(13, []), (14, []), (15, ["delivers 1 day after it is needed"])])
def test_delivery_on_the_need_by_date_qualifies_and_one_day_late_is_dropped(days: int, dropped: list[str]) -> None:
    # given a line needed in fourteen days, when a quote delivers in 13, 14 or 15 days, then only 15 is dropped
    assert sel.must_haves(facts(delivery_days=days)) == dropped


@pytest.mark.parametrize(
    ("valid_until", "dropped"),
    [(TODAY + timedelta(days=1), []), (TODAY, []), (TODAY - timedelta(days=1), ["expired on 05 Nov 2026"])],
)
def test_a_quote_expiring_today_still_qualifies_and_one_that_expired_yesterday_does_not(
    valid_until: date, dropped: list[str]
) -> None:
    assert sel.must_haves(facts(valid_until=valid_until)) == dropped


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"supplier_status": "blocked"}, "supplier is blocked, not active"),
        ({"supplier_status": None}, "supplier is not set up, not active"),
        ({"approved": False}, "supplier is not approved for this category"),
        ({"gstin": None}, "GST details missing: no GSTIN on file for a registered supplier"),
        ({"gst_reg_type": "composition", "gstin": ""}, "GST details missing"),
        ({"gst_rate": D(12)}, "GST rate 12% differs from the expected 18%"),
    ],
)
def test_each_failed_must_have_drops_the_quote_with_its_reason(change: dict[str, object], reason: str) -> None:
    (got,) = sel.must_haves(facts(**change))
    assert got.startswith(reason)


def test_every_must_have_is_listed_with_its_result_and_the_dropping_reasons_are_the_failures() -> None:
    # given a quote that is a day late and from a supplier not approved for the category
    f = facts(delivery_days=15, approved=False)

    checks = sel.must_have_checks(f)

    # then all seven checks are there, two fail, and must_haves names exactly the failures
    assert len(checks) == 7
    assert [c.name for c in checks if not c.passed] == ["Delivers by the due date", "Approved for this category"]
    assert [c.detail for c in checks if not c.passed and c.drops] == sel.must_haves(f)
    assert all(c.passed for c in sel.must_have_checks(facts()))


def test_an_inactive_supplier_fails_two_checks_but_is_dropped_for_one_reason() -> None:
    # given a blocked supplier that is also not approved for the category
    f = facts(supplier_status="blocked", approved=False)

    # then both checks show as not met, while the quote is dropped once, for the status
    assert [c.name for c in sel.must_have_checks(f) if not c.passed] == [
        "Supplier active",
        "Approved for this category",
    ]
    assert sel.must_haves(f) == ["supplier is blocked, not active"]


def test_the_best_total_is_the_lowest_among_quotes_for_every_line_else_among_all() -> None:
    quoted = [("S1", D("500"), 2), ("S2", D("300"), 1), ("S3", D("450"), 2)]
    # given two lines, then the quote for one line only is not the best although it is the cheapest
    assert sel.best_total(quoted, 2) == ("S3", D("450"))
    # when nobody prices every line, the cheapest of those that priced some is shown; equal totals go by code
    assert sel.best_total([("S2", D("300"), 1), ("S1", D("300"), 1)], 2) == ("S1", D("300"))
    assert sel.best_total([], 1) is None


def test_an_unregistered_supplier_needs_no_gstin_and_charges_no_gst() -> None:
    assert sel.must_haves(facts(gst_reg_type="unregistered", gstin=None, gst_rate=D(18))) == []
    assert sel.charged_rate(D(18), "unregistered") == 0 and sel.charged_rate(D(18), "composition") == 0
    assert sel.charged_rate(D(18), "regular") == D(18) and sel.charged_rate(D(18), None) == D(18)


# ---- what is compared ----------------------------------------------------------------------------


def test_gst_is_shown_but_not_counted_when_the_input_credit_is_claimed() -> None:
    # given 900 of goods, 100 of freight and 180 of GST
    assert sel.total_cost(D(900), D(100), D(180), input_credit=True) == D(1000)
    assert sel.total_cost(D(900), D(100), D(180), input_credit=False) == D(1180)


def c(code: str, cost: str, days: int | None = 5, vendor: str = "70", score: str | None = None) -> sel.Candidate:
    return sel.Candidate(code, D(cost), days, D(vendor), D(score) if score else None)


def test_equal_totals_go_to_the_earlier_delivery_then_the_higher_vendor_score_then_the_code() -> None:
    by_delivery = sel.rank([c("S1", "1000", 9), c("S2", "1000", 4)], RULE)
    assert [x.supplier_code for x in by_delivery] == ["S2", "S1"]
    assert sel.tie_reason(by_delivery, RULE) == "tied with S1, decided by earlier delivery"

    by_vendor = sel.rank([c("S1", "1000", 5, "60"), c("S2", "1000", 5, "80")], RULE)
    assert [x.supplier_code for x in by_vendor] == ["S2", "S1"]
    assert sel.tie_reason(by_vendor, RULE) == "tied with S1, decided by higher vendor score"

    same = sel.rank([c("S2", "1000"), c("S1", "1000")], RULE)
    assert [x.supplier_code for x in same] == ["S1", "S2"]
    assert sel.tie_reason(same, RULE) == "tied with S2, decided by supplier code"
    assert sel.tie_reason(sel.rank([c("S1", "999.99"), c("S2", "1000")], RULE), RULE) is None  # no tie at all


def test_the_tie_break_order_is_data() -> None:
    vendor_first = sel.SelectionRule(2, "total_cost", RULE.weights, ("vendor_score", "delivery"), True)
    offers = [c("S1", "1000", 4, "60"), c("S2", "1000", 9, "80")]

    assert sel.rank(offers, RULE)[0].supplier_code == "S1"  # earlier delivery first
    assert sel.rank(offers, vendor_first)[0].supplier_code == "S2"  # higher vendor score first


def test_the_weighted_score_counts_price_delivery_quality_and_payment_terms_by_their_weights() -> None:
    w = sel.Weights(D(40), D(30), D(20), D(10))
    assert sel.weighted_score(w, D(1), D(1), D(1), D(1)) == D("100.0")
    # 40 x 0.9 + 30 x 0.8 + 20 x 0.7 + 10 x 0.5 = 79 of 100
    assert sel.weighted_score(w, D("0.9"), D("0.8"), D("0.7"), D("0.5")) == D("79.0")
    assert sel.price_score(D(900), D(1000)) == D("0.9") and sel.price_score(D(900), D(900)) == 1
    assert sel.terms_score(30, 45) == D(30) / D(45) and sel.terms_score(45, 45) == 1
    assert sel.terms_score(0, 0) == 1  # nobody offers credit: no one is better on terms


def test_a_rule_that_makes_no_sense_is_refused() -> None:
    zero = sel.Weights(D(0), D(0), D(0), D(0))
    assert sel.check_rule("weighted", zero, ()) == ["a weighted comparison needs at least one weight above zero"]
    assert sel.check_rule("cheapest", RULE.weights, ()) == ["the method must be lowest total cost or weighted score"]
    assert sel.check_rule("total_cost", RULE.weights, ("delivery", "delivery"))
    assert sel.check_rule("total_cost", sel.Weights(D(-1), D(0), D(0), D(0)), ()) == ["a weight must not be negative"]
    assert sel.check_rule("total_cost", zero, ("vendor_score",)) == []


# ---- splitting a line ----------------------------------------------------------------------------


def so(code: str, price: str, available: str | None = None, fixed: str = "0", moq: str | None = None) -> sel.SplitOffer:
    return sel.SplitOffer(code, D(price), D(0), D(available) if available else None, D(moq) if moq else None, D(fixed))


def _split_pair(p1: str, fixed: str = "0") -> sel.SplitPlan:
    """10 needed: S1 offers only 5 at p1 (with its own freight), S2 supplies all 10 at 100, so the single award costs
    1000 and the split costs 5 x p1 + 500 + S1's freight."""
    plan = sel.plan_split(D(10), [so("S1", p1, "5", fixed), so("S2", "100")])
    assert plan is not None
    return plan


@pytest.mark.parametrize(
    ("p1", "saving", "pct", "splits"),
    [
        ("95.98", "20.10", "2.01", True),
        ("96", "20.00", "2.00", True),  # exactly the rule's 2.00% splits
        ("96.01", "19.95", "1.99", False),  # 1.995% is shown as 1.99%, never as reaching 2.00%
        ("96.02", "19.90", "1.99", False),
    ],
)
def test_a_split_happens_only_when_it_saves_at_least_the_rules_percent_of_the_single_award(
    p1: str, saving: str, pct: str, splits: bool
) -> None:
    plan = _split_pair(p1)

    assert [(p.supplier_code, p.qty) for p in plan.parts] == [("S1", D(5)), ("S2", D(5))]
    assert plan.single is not None and plan.single.total == D("1000.00")
    assert (plan.saving, str(plan.saving_pct), plan.worthwhile) == (D(saving), pct, splits)


def test_the_percent_is_the_rules_and_freight_is_inside_the_landed_cost() -> None:
    # a 1% rule splits where 2% does not; S1's freight of 10 takes the saving of 20 down to 10, which is 1%
    offers = [so("S1", "96", "5", "10"), so("S2", "100")]
    one = sel.plan_split(D(10), offers, min_saving_pct=D(1))
    two = sel.plan_split(D(10), offers)
    assert one is not None and two is not None
    assert (one.saving, one.worthwhile, two.worthwhile) == (D("10.00"), True, False)
    # a rule of 0% still never splits for a saving of nothing
    assert sel.plan_split(D(10), [so("S1", "100", "5"), so("S2", "100")], min_saving_pct=D(0)).worthwhile is False  # type: ignore[union-attr]


def test_the_reason_says_in_words_why_the_line_is_or_is_not_shared() -> None:
    names = {"S1": "Pune Copper", "S2": "Shree Wires"}
    # no one covers it: the first can give only part, the other delivers the rest
    forced = sel.plan_split(D(600), [so("S1", "100", "400"), so("S2", "120", "300")])
    assert forced is not None and forced.single is None
    assert forced.reason(names, "kg") == "Pune Copper can give only 400 of 600 kg; Shree Wires delivers the rest"
    # a saving that reaches the rule's percent
    plan = _split_pair("90")
    assert (
        plan.reason(names)
        == "Splitting saves ₹ 50.00 (5.00%), at least the 2% the rule asks: Pune Copper 5 and Shree Wires 5"
    )
    # a saving below it: all to the single supplier, as the owner words it
    below = _split_pair("99.9")
    assert below.reason(names, "kg") == (
        "Splitting saves ₹ 0.50 (0.05%), below the 2% the rule asks: all to Shree Wires"
    )
    assert _split_pair("100").reason(names) == "Splitting saves nothing: all to Shree Wires"


def test_no_split_when_the_cheapest_supplies_everything_and_a_forced_split_when_no_one_does() -> None:
    assert sel.plan_split(D(5), [so("S1", "100"), so("S2", "90", "3")]) is not None  # S2 is cheaper for part
    assert sel.plan_split(D(5), [so("S1", "90"), so("S2", "100")]) is None  # the cheapest covers it all
    forced = sel.plan_split(D(5), [so("S1", "100", "3"), so("S2", "120", "2", fixed="500")])
    assert forced is not None and forced.single is None and forced.worthwhile
    assert sel.plan_split(D(5), [so("S1", "100", "3"), so("S2", "120", "1")]) is None  # 4 of 5: cannot be covered
    # a part below a supplier's minimum order is not offered to it
    assert sel.plan_split(D(5), [so("S1", "100", "4"), so("S2", "120", moq="2")]) is None


def test_an_award_never_uses_more_suppliers_than_the_rule_allows() -> None:
    # nine needed and four suppliers each offering three: three of them can cover it, the plan is never four-way
    offers = [so("S1", "100", "3"), so("S2", "101", "3"), so("S3", "102", "3"), so("S4", "103", "3")]
    plan = sel.plan_split(D(9), offers)
    assert plan is not None and [p.supplier_code for p in plan.parts] == ["S1", "S2", "S3"] and plan.worthwhile
    # twelve needed needs all four, and four is more than the rule allows: nothing is recommended
    assert sel.plan_split(D(12), offers) is None
    assert sel.plan_split(D(12), offers, max_suppliers=4) is not None
    # with a limit of two, nine cannot be covered by two suppliers offering three each
    assert sel.plan_split(D(9), offers, max_suppliers=2) is None


def test_the_supplier_limit_over_all_the_lines_picks_the_cheapest_set_that_covers_them() -> None:
    # four lines, each cheapest at a different supplier; S5 is slightly dearer on all of them
    lines = {
        n: sel.CapLine(
            D(10), [so(f"S{n}", "100"), so("S5", "101")] + [so(f"S{m}", "110") for m in range(1, 5) if m != n]
        )
        for n in range(1, 5)
    }
    covered = sel.cover_within(lines, 3)
    assert covered is not None
    assert len({p.supplier_code for parts in covered.values() for p in parts}) <= 3
    assert all(sum((p.qty for p in parts), D(0)) == D(10) for parts in covered.values())
    # one supplier can cover every line
    assert sel.cover_within(lines, 1) is not None
    # when the lines need four suppliers and only three are allowed, there is no plan
    four = {n: sel.CapLine(D(10), [so(f"S{n}", "100")]) for n in range(1, 5)}
    assert sel.cover_within(four, 3) is None


def test_the_rule_checks_the_percent_and_the_supplier_limit() -> None:
    w = sel.Weights(D(40), D(30), D(20), D(10))
    assert sel.check_rule("total_cost", w, (), D("100"), 1) == []
    assert sel.check_rule("total_cost", w, (), D("100.01"), 3) == [
        "the saving that justifies a split must be between 0 and 100 percent"
    ]
    assert sel.check_rule("total_cost", w, (), D("-0.01"), 0) == [
        "the saving that justifies a split must be between 0 and 100 percent",
        "an award needs at least one supplier",
    ]


# ---- the comparison on stored quotes -------------------------------------------------------------


def _quote_part(db: Session, rfq: str, supplier: str, price: str, offered: str, *, freight: str = "0") -> str:
    return quotes.enter_quote(
        db,
        rfq,
        quotes.QuoteInput(
            supplier_code=supplier,
            valid_until=date(2026, 12, 31),
            freight=D(freight),
            lines=[quotes.QuoteLineInput(1, D(price), D(18), delivery_days=5, qty=D(offered))],
        ),
        sod.user(1),
    )


def _owner_rule(shop: Session) -> None:
    """The owner's 9 Dec numbers as a new version from today (the migration keeps the old versions' meaning: 0%, 8)."""
    selection_rule.save_rule(
        shop, sod.user(1), effective_from=TODAY, split_min_saving_pct=D("2"), max_suppliers=3, note="owner decision"
    )


def _one_line(shop: Session, outbox: Outbox) -> tuple[str, str]:
    """Seal (B) x 5, needed in fourteen days, out to S1, S2 and S3; the store is registered, so GST is claimed back."""
    return _sent_rfq(shop, outbox, lines=[("B", "5", None, "C1")])


def test_failing_quotes_are_dropped_with_reasons_and_the_rest_ranked_on_total_cost(
    shop: Session, outbox: Outbox
) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100", freight="100")  # 500 + 100 = 600 (GST 108 shown, claimed back)
    _quote(shop, rfq, "S2", "110")  # 550
    _quote(shop, rfq, "S3", "90", days=15)  # cheapest, but a day late
    shop.execute(text("update supplier set status = 'blocked' where code = 'S1'"))
    shop.commit()

    (line,) = _comp(shop, rfq).lines

    s2, s3, s1 = line.offers  # the qualifying first, then the dropped by cost
    assert (s2.supplier_code, s2.rank, s2.cost, s2.landed) == ("S2", 1, D("550.00"), D("649.00"))
    assert s1.flags == ["supplier is blocked, not active"] and s1.rank is None and s1.cost == D("600.00")
    assert s3.flags == ["delivers 1 day after it is needed"]
    assert (line.recommended, line.cheapest, line.qualifying) == ("S2", "S2", 1)
    assert line.why.startswith("Lowest total cost among 1 qualifying offer: ₹ 550.00 (price and freight; GST is")


@pytest.mark.parametrize("header_only", [False, True])
def test_saved_need_by_excludes_a_late_quote_until_the_buyer_records_an_override(
    shop: Session, outbox: Outbox, header_only: bool
) -> None:
    # Given an older RFQ with no need-by on its line, and the request's date on the line or header.
    request, rfq = _one_line(shop, outbox)
    shop.execute(text("update rfq_line set need_by = null where rfq_no = :n"), {"n": rfq})
    if header_only:
        shop.execute(text("update request_line set need_by = null where request_no = :n"), {"n": request})
        shop.execute(text("update request set need_by = :d where no = :n"), {"n": request, "d": NEED_BY})
    shop.commit()
    _quote(shop, rfq, "S1", "100", days=14)
    _quote(shop, rfq, "S2", "90", days=15)
    _quote(shop, rfq, "S3", "110", days=13)

    # When comparison is opened the next day, the delivery dates quoted yesterday have not moved.
    (line,) = _comp(shop, rfq, TODAY + timedelta(days=1)).lines
    offers = {o.supplier_code: o for o in line.offers}
    assert line.need_by == NEED_BY
    assert (offers["S1"].delivery_date, offers["S1"].flags) == (NEED_BY, [])
    assert offers["S2"].flags == ["delivers 1 day after it is needed"]
    assert (line.recommended, line.qualifying) == ("S1", 2)

    # Then a blank reason or a service cannot select the late quote, and the buyer's reason is kept.
    with pytest.raises(quotes.QuoteError, match="line 1: .* delivers 1 day late"):
        quotes.award(shop, rfq, {1: "S2"}, BUYER, reason="  ", as_of=TODAY)
    with pytest.raises(quotes.QuoteError, match="required from the buyer"):
        quotes.award(shop, rfq, {1: "S2"}, quotes.SERVICE, reason="Use the cheaper supplier", as_of=TODAY)
    assert shop.execute(text("select count(*) from award")).scalar_one() == 0
    reason = "The store confirmed that existing stock covers the extra day"
    saved = quotes.award(shop, rfq, {1: "S2"}, PROPOSER, reason=reason, as_of=TODAY)
    assert (
        saved.overridden == [1] and saved.proposal_id is not None
    )  # a late quote fails a must-have: the Manager decides
    proposals.approve(shop, saved.proposal_id, _logins(shop)["procurement"])
    assert shop.execute(text("select reason, overridden from award")).one() == (reason, True)


def test_quote_screen_has_the_company_weights_and_the_inputs_for_trials(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100", days=14)
    _quote(shop, rfq, "S2", "110", days=5)
    _quote(shop, rfq, "S3", "90", days=15)

    (line,) = quotes.comparison_as_shown(shop, rfq, TODAY, explain=True).lines

    explanation = line.explanation
    assert isinstance(explanation, dict) and explanation["method"] == "total_cost"
    trial = explanation["trial"]  # type: ignore[typeddict-item]
    assert trial["weights"] == {"price": "40.00", "delivery": "30.00", "quality": "20.00", "payment_terms": "10.00"}
    assert D(trial["offers"][f"{rfq}-S1-R1"]["score_parts"]["price"]) == 1
    late = trial["offers"][f"{rfq}-S3-R1"]
    assert late["late_by"] == 1 and late["score_parts"] == {}
    assert late["delivery_date"] == (NEED_BY + timedelta(days=1)).isoformat()


def test_order_uses_terms_and_freight_from_the_awarded_quote_revision(shop: Session, outbox: Outbox) -> None:
    request, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "110", freight="99")
    awarded = quotes.enter_quote(
        shop,
        rfq,
        quotes.QuoteInput(
            supplier_code="S1",
            payment_terms_code="NET45",
            delivery_terms="for_destination",
            freight=D("48.30"),
            lines=[quotes.QuoteLineInput(1, D("100"), D("18"), delivery_days=14)],
        ),
        BUYER,
    )
    _quote(shop, rfq, "S2", "125", freight="99")

    assert quotes.award(shop, rfq, {1: "S1"}, BUYER, as_of=TODAY).complete
    (po_no,) = service.order_request(shop, shop.info["slug"], request, as_of=TODAY, consolidate=False).pos
    assert shop.execute(
        text("select payment_terms_code, delivery_terms from po where no = :n"), {"n": po_no}
    ).one() == (
        "NET45",
        "for_destination",
    )
    assert shop.execute(text("select source_ref from po_line where po_no = :n"), {"n": po_no}).scalar_one() == awarded
    assert shop.execute(text("select amount from po_charge where po_no = :n"), {"n": po_no}).scalar_one() == D("48.30")


def test_without_a_gst_registration_the_gst_is_part_of_the_cost(shop: Session, outbox: Outbox) -> None:
    shop.execute(text("update location set gstin = null"))
    shop.commit()
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S2", "100")
    _quote(shop, rfq, "S3", "110")  # a composition supplier charges no GST: 550 against 590

    comp = _comp(shop, rfq)

    s3, s2 = comp.lines[0].offers
    assert (s3.supplier_code, s3.tax, s3.cost) == ("S3", D("0.00"), D("550.00"))
    assert (s2.supplier_code, s2.tax, s2.cost) == ("S2", D("90.00"), D("590.00"))
    assert comp.basis == "price, freight and GST" and comp.rule == "supplier_selection v1"


def test_equal_totals_in_the_store_go_to_the_better_vendor_record(shop: Session, outbox: Outbox) -> None:
    _bought(shop, "A", "S1", "10", days_ago=40, on_time=0, late=5)  # S1 delivered late five times; S2 has no record
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100")
    _quote(shop, rfq, "S2", "100")

    (line,) = _comp(shop, rfq).lines

    assert line.recommended == "S2" and line.why.endswith("tied with S1, decided by higher vendor score")
    by = {o.supplier_code: o for o in line.offers}
    assert by["S2"].vendor_score is not None and by["S1"].vendor_score is not None
    assert by["S2"].vendor_score > by["S1"].vendor_score
    # the tie-break's winner counts as the cheapest qualifying offer: selecting it needs no reason
    assert line.cheapest == "S2" and quotes.award(shop, rfq, {1: "S2"}, BUYER, as_of=TODAY).overridden == []


def test_a_quote_expiring_today_is_selected_without_a_reason(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100", valid=TODAY.isoformat())
    _quote(shop, rfq, "S2", "110")

    done = quotes.award(shop, rfq, {1: "S1"}, BUYER, as_of=TODAY)

    assert done.overridden == [] and done.awarded == {1: "S1"}
    with pytest.raises(quotes.QuoteError, match="supplier can only be selected while the RFQ is out"):
        quotes.award(shop, rfq, {1: "S1"}, BUYER, as_of=TODAY)


# ---- the written reasons -------------------------------------------------------------------------


def _failing_award(shop: Session, outbox: Outbox, reason: str) -> tuple[str, int, dict[str, int]]:
    """S1 is cheapest but a day late (fails a must-have); S2 and S3 qualify. The buyer awards S1 with a reason."""
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "90", days=15)
    _quote(shop, rfq, "S2", "100", days=5)
    _quote(shop, rfq, "S3", "110", days=5)
    done = quotes.award(shop, rfq, {1: "S1"}, PROPOSER, reason=reason, as_of=TODAY)
    assert done.proposal_id is not None
    return rfq, done.proposal_id, _logins(shop)


def test_a_quote_that_fails_a_must_have_needs_a_written_reason_and_the_purchase_managers_approval(
    shop: Session, outbox: Outbox
) -> None:
    # given S1 is the cheapest but delivers a day late, so it fails a must-have, and S2 and S3 qualify
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "90", days=15)
    _quote(shop, rfq, "S2", "100", days=5)
    _quote(shop, rfq, "S3", "110", days=5)
    (line,) = _comp(shop, rfq).lines
    failing = next(o for o in line.offers if o.supplier_code == "S1")
    assert not failing.compliant and [c.name for c in failing.checks if not c.passed] == ["Delivers by the due date"]

    # when the buyer awards it without a reason, then it is refused and nothing is saved
    with pytest.raises(quotes.QuoteError, match="a reason is required"):
        quotes.award(shop, rfq, {1: "S1"}, BUYER, as_of=TODAY)
    assert shop.execute(text("select count(*) from award")).scalar_one() == 0

    # when a reason is given, then a proposal waits for the Manager, whatever the value, and no award is made yet
    reason = "Stock covers the extra day and the price is much lower"
    done = quotes.award(shop, rfq, {1: "S1"}, PROPOSER, reason=reason, as_of=TODAY)
    assert done.proposal_id is not None and done.awarded == {}
    assert shop.execute(text("select count(*) from award")).scalar_one() == 0
    row = shop.execute(
        text("select action, status, required_permission, payload->>'reason' from proposal where id = :i"),
        {"i": done.proposal_id},
    ).one()
    assert row == ("rfq.award_short", "pending", "sourcing.route_approve", reason)
    assert shop.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one() == "award_proposed"

    # and a buyer cannot approve it
    with pytest.raises(permissions.PermissionDenied):
        proposals.approve(shop, done.proposal_id, _logins(shop)["buyer"])


def test_the_managers_approval_of_a_must_have_failing_award_makes_the_award_with_the_reason_and_audits_it(
    shop: Session, outbox: Outbox
) -> None:
    reason = "Stock covers the extra day and the price is much lower"
    rfq, pid, people = _failing_award(shop, outbox, reason)

    proposals.approve(shop, pid, people["procurement"])

    assert shop.execute(text("select supplier_code, reason, overridden from award")).one() == ("S1", reason, True)
    assert shop.execute(text("select status from proposal where id = :i"), {"i": pid}).scalar_one() == "approved"
    audited = text("select count(*) from audit_event where action = 'rfq.award' and entity_id = :n")
    assert shop.execute(audited, {"n": rfq}).scalar_one() == 1


def test_rejecting_a_must_have_failing_award_reopens_the_rfq_for_a_new_selection(shop: Session, outbox: Outbox) -> None:
    rfq, pid, people = _failing_award(shop, outbox, "Cheapest, the extra day is fine")

    proposals.reject(shop, pid, people["procurement"], "Not for a late quote")

    assert shop.execute(text("select count(*) from award")).scalar_one() == 0
    assert shop.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one() == "sent"
    done = quotes.award(shop, rfq, {1: "S2"}, BUYER, as_of=TODAY)  # back to award: the recommended one goes straight
    assert done.awarded == {1: "S2"} and done.proposal_id is None


def test_a_qualifying_supplier_that_is_not_the_recommended_one_needs_only_a_written_reason(
    shop: Session, outbox: Outbox
) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "90", days=5)
    _quote(shop, rfq, "S2", "100", days=5)
    _quote(shop, rfq, "S3", "110", days=5)

    done = quotes.award(shop, rfq, {1: "S3"}, BUYER, reason="Closest to the plant", as_of=TODAY)

    assert done.proposal_id is None and done.overridden == [1] and done.awarded == {1: "S3"}
    assert shop.execute(text("select count(*) from proposal where action = 'rfq.award_short'")).scalar_one() == 0


def test_selecting_other_than_the_recommended_quote_needs_a_written_reason(shop: Session, outbox: Outbox) -> None:
    # given the company compares on a weighted score with payment terms only: S1 gives 30 days, S2 none
    selection_rule.save_rule(
        shop,
        sod.user(1),
        effective_from=TODAY,
        method="weighted",
        weights=sel.Weights(D(0), D(0), D(0), D(100)),
        note="credit matters most",
    )
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "110")
    _quote(shop, rfq, "S2", "100")

    (line,) = _comp(shop, rfq).lines

    # then S1 is recommended on its score, though S2 is cheaper
    assert (line.recommended, line.cheapest) == ("S1", "S2")
    assert line.why.startswith("Best score (100.0 of 100) among 2 qualifying offers")
    assert "payment terms 100; weights 0/0/0/100" in line.why
    # the recommendation needs no reason even though it is not the cheapest; the cheaper one is the choice that does
    with pytest.raises(quotes.QuoteError, match="a reason is required: a choice is not the recommended"):
        quotes.award(shop, rfq, {1: "S2"}, BUYER, as_of=TODAY)
    done = quotes.award(shop, rfq, {1: "S1"}, BUYER, as_of=TODAY)
    assert done.overridden == []
    assert shop.execute(text("select overridden, selection_rule from award")).one() == (False, "supplier_selection v2")


def test_a_dropped_quote_with_longer_credit_does_not_set_the_scale_of_the_payment_terms(
    shop: Session, outbox: Outbox
) -> None:
    # given payment terms only: S1 gives 30 days; S3 offers 45 days but delivers late, so it is dropped (found by E49)
    selection_rule.save_rule(
        shop, sod.user(1), effective_from=TODAY, method="weighted", weights=sel.Weights(D(0), D(0), D(0), D(100))
    )
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "110")
    _quote(shop, rfq, "S2", "100")
    _quote(shop, rfq, "S3", "90", days=20)
    shop.execute(text("update quote set payment_terms_code = 'NET45' where supplier_code = 'S3'"))
    shop.commit()

    (line,) = _comp(shop, rfq).lines

    # then the longest credit among the qualifying quotes (30 days) is the full mark, as the lowest cost is for price
    scores = {o.supplier_code: o.score for o in line.offers if o.rank is not None}
    assert scores == {"S1": D("100.0"), "S2": D("0.0")} and line.recommended == "S1"


def test_fewer_qualifying_quotes_than_the_route_asked_for_need_a_reason(shop: Session, outbox: Outbox) -> None:
    # given two quotes came in, as the route wants, but one is late: only one qualifies
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100")
    _quote(shop, rfq, "S2", "90", days=20)

    with pytest.raises(
        quotes.QuoteError, match=r"line 1: only 1 quote came in and 2 are wanted \(1 more did not qualify\)"
    ):
        quotes.award(shop, rfq, {1: "S1"}, BUYER, as_of=TODAY)

    done = quotes.award(shop, rfq, {1: "S1"}, BUYER, reason="S2 cannot deliver in time", as_of=TODAY)
    assert done.overridden == []  # S1 is the recommendation; the reason is for the missing quote
    assert shop.execute(text("select reason from award")).scalar_one() == "S2 cannot deliver in time"


def test_a_supplier_that_offers_only_part_cannot_be_selected_for_the_whole_line(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote_part(shop, rfq, "S1", "100", "3")
    _quote(shop, rfq, "S2", "120")

    with pytest.raises(quotes.QuoteError, match="S1 offers only 3 of 5 on line 1; split the line"):
        quotes.award(shop, rfq, {1: "S1"}, BUYER, reason="x", as_of=TODAY)
    for parts, message in (
        ([("S1", D(3)), ("S2", D(1))], "the split must add up to 5"),
        ([("S1", D(4)), ("S2", D(1))], "S1 cannot take 4"),
        ([("S1", D(5))], "two or more different suppliers"),
        ([("S1", D(3)), ("S4", D(2))], "S4 has not quoted line 1"),
    ):
        with pytest.raises(quotes.QuoteError, match=message):
            quotes.award(shop, rfq, {}, BUYER, reason="x", as_of=TODAY, splits={1: parts})


# ---- a split line and the orders that follow -----------------------------------------------------


def test_a_line_is_split_when_it_saves_and_one_order_goes_to_each_supplier(shop: Session, outbox: Outbox) -> None:
    # given S1 at 100 offers 3 of the 5 seals and S2 at 120 offers all 5, both delivered free
    _owner_rule(shop)
    request, rfq = _one_line(shop, outbox)
    _quote_part(shop, rfq, "S1", "100", "3")
    _quote(shop, rfq, "S2", "120")

    (line,) = _comp(shop, rfq).lines
    assert line.split_recommended and line.recommended is None
    assert line.why == (
        "Splitting saves ₹ 60.00 (10.00%), at least the 2% the rule asks: Alpha Traders 3 NOS and Bravo Supplies 2 NOS"
    )

    # when the buyer selects the split as shown, no reason is needed
    done = quotes.award(shop, rfq, {}, BUYER, as_of=TODAY, splits={1: [("S1", D(3)), ("S2", D(2))]})
    made = service.order_request(shop, shop.info["slug"], request, as_of=TODAY)

    # then each supplier gets an order for its part, at its own price
    assert done.awarded == {1: "S1, S2"} and done.overridden == [] and done.complete
    assert shop.execute(text("select supplier_code, qty, split from award order by supplier_code")).all() == [
        ("S1", D(3), True),
        ("S2", D(2), True),
    ]
    assert len(made.pos) == 2
    rows = shop.execute(
        text(
            "select p.supplier_code, l.qty, l.unit_price, l.taxable from po p join po_line l on l.po_no = p.no order by 1"
        )
    ).all()
    assert rows == [("S1", D(3), D(100), D("300.00")), ("S2", D(2), D(120), D("240.00"))]
    assert shop.execute(text("select status from request_line")).scalar_one() == "ordered"
    # a second ordering run makes nothing more
    assert service.order_request(shop, shop.info["slug"], request, as_of=TODAY).pos == []


def test_a_split_saving_less_than_the_rules_percent_is_not_recommended_and_needs_a_reason(
    shop: Session, outbox: Outbox
) -> None:
    # given S1's part would save 60 on the goods but brings 40 of freight: 20 saved of 600 is 3.33%, so lower the rule
    # to ask for 4%, and the split is below it
    _, rfq = _one_line(shop, outbox)
    selection_rule.save_rule(shop, sod.user(1), effective_from=TODAY, split_min_saving_pct=D(4))
    _quote_part(shop, rfq, "S1", "100", "3", freight="40")
    _quote(shop, rfq, "S2", "120")

    (line,) = _comp(shop, rfq).lines

    assert line.split is not None and not line.split.worthwhile
    assert line.recommended == "S2"
    assert line.why.endswith("Splitting saves ₹ 20.00 (3.33%), below the 4% the rule asks: all to Bravo Supplies")
    parts = [("S1", D(3)), ("S2", D(2))]
    with pytest.raises(quotes.QuoteError, match="a reason is required"):
        quotes.award(shop, rfq, {}, BUYER, as_of=TODAY, splits={1: parts})
    done = quotes.award(shop, rfq, {}, BUYER, reason="Two sources for supply security", as_of=TODAY, splits={1: parts})
    assert done.overridden == [1]


@pytest.mark.parametrize(("freight", "splits"), [("59.99", True), ("60", False), ("60.01", False)])
def test_a_version_made_before_the_percent_rule_keeps_the_old_split_decision(
    freight: str, splits: bool, shop: Session, outbox: Outbox
) -> None:
    # the migration gave the version in force 0 percent and 8 suppliers: split when the saving on the goods is more than
    # the extra freight (S1 saves 60 on the goods; its freight is 59.99, 60 or 60.01)
    rule = selection_rule.rule_for(shop, TODAY)
    assert (rule.version, rule.split_min_saving_pct, rule.max_suppliers) == (1, D("0.00"), 8)
    _, rfq = _one_line(shop, outbox)
    _quote_part(shop, rfq, "S1", "100", "3", freight=freight)
    _quote(shop, rfq, "S2", "120")

    (line,) = _comp(shop, rfq).lines

    assert line.split_recommended is splits and (line.recommended is None) is splits
    # and the same through the formula: a percent of 0 and a limit of 8 is the earlier test
    plan = sel.plan_split(D(5), [so("S1", "100", "3", freight), so("S2", "120")], min_saving_pct=D(0), max_suppliers=8)
    assert plan is not None and plan.worthwhile is splits


def test_a_split_saving_under_the_percent_is_recommended_as_one_supplier_but_never_awarded_by_the_system(
    shop: Session, outbox: Outbox
) -> None:
    # given S1 offers 3 at 117.60 against S2's 120 for all 5: the split saves 7.20 of 600, which is 1.2%
    _owner_rule(shop)
    _, rfq = _one_line(shop, outbox)
    _quote_part(shop, rfq, "S1", "117.60", "3")
    _quote(shop, rfq, "S2", "120")
    shop.execute(text("update rfq_supplier set declined = true where supplier_code = 'S3'"))
    shop.commit()
    autonomy.configure(shop, sod.user(1), "rfq.award", level="auto")

    (line,) = _comp(shop, rfq).lines

    # then a buyer is told to buy from S2 alone, but the system does not select it: it saves something, so a person decides
    assert line.recommended == "S2" and not line.split_recommended and line.split_saves
    assert line.split is not None and str(line.split.saving_pct) == "1.20"
    assert quotes.auto_award(shop, shop.info["slug"], rfq, as_of=TODAY) is None
    assert shop.execute(text("select count(*) from award")).scalar_one() == 0
    # the buyer can still award the recommendation with one click
    assert quotes.award(shop, rfq, {1: "S2"}, BUYER, as_of=TODAY).awarded == {1: "S2"}


def test_every_selection_and_rule_change_is_in_the_audit_log_with_the_ranking(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100")
    _quote(shop, rfq, "S2", "110")
    _quote(shop, rfq, "S3", "90", days=20)
    quotes.award(shop, rfq, {1: "S1"}, BUYER, as_of=TODAY)
    selection_rule.save_rule(shop, sod.user(1), effective_from=TODAY + timedelta(days=1), input_credit=False)

    after, rule = shop.execute(text("select after, rule_version from audit_event where action = 'rfq.award'")).one()
    change = shop.execute(
        text("select before, after from audit_event where action = 'supplier_selection.change'")
    ).one()

    assert rule == "supplier_selection v1"
    assert after["awards"]["1"] == [{"supplier": "S1", "qty": "5", "price": "100.0000", "quote": f"{rfq}-S1-R1"}]
    assert [(r["supplier"], r["rank"]) for r in after["ranking"]["1"]] == [("S1", 1), ("S2", 2), ("S3", None)]
    assert after["ranking"]["1"][2]["dropped"] == ["delivers 6 days after it is needed"]
    assert after["why"]["1"].startswith("Lowest total cost among 2 qualifying offers")
    assert change[0]["input_credit"] is True and change[1]["input_credit"] is False and change[1]["version"] == 2


def test_a_rule_change_applies_from_its_date_and_the_old_version_before_it(shop: Session) -> None:
    v = selection_rule.save_rule(shop, sod.user(1), effective_from=TODAY + timedelta(days=1), method="weighted")

    assert v == 2
    assert selection_rule.rule_for(shop, TODAY).method == "total_cost"
    assert selection_rule.rule_for(shop, TODAY + timedelta(days=1)).label == "supplier_selection v2"
    with pytest.raises(selection_rule.SelectionRuleError, match="a tie is broken"):
        selection_rule.save_rule(shop, sod.user(1), effective_from=TODAY, tie_break=("price",))


# ---- the printable RFQ ---------------------------------------------------------------------------


def test_the_printable_rfq_names_the_rfq_lines_need_by_date_delivery_place_terms_and_deadline(
    shop: Session, outbox: Outbox
) -> None:
    logins = _logins(shop)
    _, rfq = _one_line(shop, outbox)
    h = _headers(shop.info["slug"], logins["buyer"], "Buyer")

    got = client.get(f"/api/rfqs/{rfq}/suppliers/S2/pdf", headers=h)

    assert got.status_code == 200 and got.headers["content-type"] == "application/pdf"
    page = _pdf_text(got.content)
    due = shop.execute(text("select due_date from rfq")).scalar_one()
    for expected in (
        f"REQUEST FOR QUOTATION {rfq}",
        "Bravo Supplies",
        "Seal",  # the PDF names the item first and its code in its own column
        "20 Nov 2026",  # the need-by date
        "Bengaluru store",
        f"Quote by: {due:%d %b %Y}",
        "Delivery terms:",
        "Payment terms:",
        "keep the subject line",  # the how-to-reply step; the subject names the RFQ
    ):
        assert expected in page, expected
    assert client.get(f"/api/rfqs/{rfq}/suppliers/S4/pdf", headers=h).status_code == 404  # S4 was not asked
    assert client.get(f"/api/rfqs/{rfq}/suppliers/S2/pdf").status_code == 401


# ---- the worked example: Apex copper wire --------------------------------------------------------


def test_apex_copper_wire_goes_to_pune_copper_at_rs_36000_for_the_40_kg_shortfall(
    shop: Session, outbox: Outbox
) -> None:
    # given MO-1 needs 90 kg of copper wire and 50 kg are in stock: the request is for the 40 kg short (the route values
    # the 90 kg need at Rs 82,800; the 40 kg line at the standard Rs 920/kg is Rs 36,800, which still needs two quotes)
    _apex(shop)
    shop.execute(text("update supplier set trade_name = 'Pune Copper Co.' where code = 'S2'"))
    shop.execute(text("update supplier set trade_name = 'Shree Wires' where code = 'S3'"))
    shop.commit()
    _auto_send(shop)
    no = _ask(shop, "R-MO1", [("RM-08", "40", None)])
    (decision,) = _source(shop, no).lines
    assert (decision.route, decision.line_value, decision.min_quotes) == ("rfq", D("36800.00"), 2)
    rfq = str(decision.rfq_no)

    # when Pune Copper quotes Rs 900/kg in 8 days and Shree Wires Rs 915/kg in 5, and the third supplier declines
    _quote(shop, rfq, "S2", "900", days=8)
    _quote(shop, rfq, "S3", "915", days=5)
    shop.execute(text("update rfq_supplier set declined = true where supplier_code = 'S1'"))
    shop.commit()
    (line,) = _comp(shop, rfq).lines

    # then Pune Copper is recommended and selected at Rs 36,000, and its order follows with GST
    assert (line.recommended, line.offers[0].supplier_name, line.offers[0].cost) == ("S2", "Pune Copper Co.", D(36000))
    assert line.why.startswith("Lowest total cost among 2 qualifying offers: ₹ 36,000.00")
    quotes.award(shop, rfq, {1: "S2"}, BUYER, as_of=TODAY)
    made = service.order_request(shop, shop.info["slug"], no, as_of=TODAY)
    po = shop.execute(
        text("select supplier_code, taxable, cgst, sgst, total from po where request_no = :n"), {"n": no}
    ).one()
    assert made.pos and tuple(po) == ("S2", D("36000.00"), D("3240.00"), D("3240.00"), D("42480.00"))


# ---- the risks row ---------------------------------------------------------------------------------------


def _risks(**kw: object) -> list[str]:
    base: dict[str, object] = {
        "prices": [(D(100), D(100), D(5))],
        "tolerance_pct": D(2),
        "short_items": [],
        "valid_until": date(2026, 12, 31),
        "due": NEED_BY,
        "deviations": None,
        "on_time_pct": D(95),
    }
    return sel.risk_signals(**{**base, **kw})  # type: ignore[arg-type]


def test_a_quote_with_no_risk_signal_lists_none() -> None:
    assert _risks() == []


@pytest.mark.parametrize(("price", "flagged"), [(D(102), False), (D("102.10"), True), (D(90), False)])
def test_a_price_is_a_risk_only_above_the_last_price_paid_beyond_the_tolerance(price: Decimal, flagged: bool) -> None:
    assert bool(_risks(prices=[(price, D(100), D(5))])) is flagged


def test_the_price_signal_names_the_percentage_and_ignores_items_never_bought() -> None:
    got = _risks(prices=[(D(105), D(100), D(2)), (D(500), None, D(9))])

    assert got == ["price 5% above last paid"]


def test_every_risk_signal_is_listed_in_words() -> None:
    got = _risks(
        prices=[(D("105.9"), D(100), D(1))],
        short_items=["Seal"],
        valid_until=NEED_BY - timedelta(days=1),
        deviations=" 20% advance ",
        on_time_pct=D(79),
    )

    assert got == [
        "price 5.9% above last paid",
        "quantity short on Seal",
        "quote expires before the due date",
        "deviation from our terms: 20% advance",
        "on-time delivery 79%",
    ]


@pytest.mark.parametrize(("valid", "flagged"), [(NEED_BY, False), (NEED_BY - timedelta(days=1), True)])
def test_a_quote_valid_through_the_due_date_is_not_a_risk(valid: date, flagged: bool) -> None:
    assert bool(_risks(valid_until=valid)) is flagged


@pytest.mark.parametrize(("on_time", "flagged"), [(D(80), False), (D("79.9"), True), (None, False)])
def test_on_time_delivery_below_eighty_percent_is_a_risk(on_time: Decimal | None, flagged: bool) -> None:
    assert bool(_risks(on_time_pct=on_time)) is flagged


def test_the_comparison_carries_each_suppliers_risks(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100")
    _quote(shop, rfq, "S2", "110", valid=(NEED_BY - timedelta(days=2)).isoformat())

    comp = _comp(shop, rfq)

    by = {s["supplier_code"]: s["risks"] for s in comp.suppliers}
    assert by["S1"] == [] and by["S2"] == ["quote expires before the due date"]


def test_the_comparison_counts_each_suppliers_deliveries_and_marks_one_with_fewer_than_five_as_new(
    shop: Session, outbox: Outbox
) -> None:
    # given S1 with five deliveries on time and S2 with four, S3 with none, all in the last 12 months
    _bought(shop, "A", "S1", "10", days_ago=40, on_time=5, po="PO-OLD-1")
    _bought(shop, "A", "S2", "10", days_ago=40, on_time=4, po="PO-OLD-2")
    _, rfq = _one_line(shop, outbox)
    for code in ("S1", "S2", "S3"):
        _quote(shop, rfq, code, "100")

    # when the buyer opens the comparison
    comp = _comp(shop, rfq)

    # then each supplier shows the deliveries counted; five is established, fewer is new
    by = {s["supplier_code"]: (s["history_receipts"], s["new_supplier"]) for s in comp.suppliers}
    assert by == {"S1": (5, False), "S2": (4, True), "S3": (0, True)}


def test_a_supplier_with_no_delivery_record_has_no_percentages_and_no_on_time_risk() -> None:
    assert quotes._history_numbers(None) == {"deliveries": "0", "on_time_pct": None, "rejection_pct": None}
    assert _risks(on_time_pct=None) == []
