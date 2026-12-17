"""The RFQ quote comparison: delivered cost with every charge, terms worth, price basis, supplier history, why
recommended, and the coded reason of an award against the recommendation.

Given quotes on one line, when they are compared, then the delivered cost carries freight, packing, insurance and the
one-off charge in full; the payment credit is valued apart from the cost; a price is firm unless linked to a metal; and
an award against the recommendation keeps its pick-list reason and note, audited. An award to a supplier that fails a
must-have is still a proposal for the Purchase Manager."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import TODAY, _headers, _logins, _quote, _sent_rfq, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_supplier_selection import PROPOSER, _one_line, client

from p2p.formulas import selection as sel
from p2p.orders import quotes, service
from p2p.platform import proposals, sod

D = Decimal
BUYER = sod.user(7)


def _enter(db: Session, rfq: str, supplier: str, price: str, **terms: object) -> str:
    """A quote with terms _quote does not know (insurance, one-off charge, price basis, who pays freight)."""
    line = quotes.QuoteLineInput(1, D(price), D(18), delivery_days=5)
    return quotes.enter_quote(
        db,
        rfq,
        quotes.QuoteInput(supplier, [line], valid_until=date(2026, 12, 31), **terms),
        sod.user(1),  # type: ignore[arg-type]
    )


def _supplier(comp: quotes.Comparison, code: str) -> dict:  # type: ignore[type-arg]
    return next(s for s in comp.suppliers if s["supplier_code"] == code)


def test_the_delivered_cost_carries_freight_packing_insurance_and_the_one_off_charge_in_full(
    shop: Session, outbox: Outbox
) -> None:
    _, rfq = _one_line(shop, outbox)
    _enter(
        shop, rfq, "S1", "100", freight=D("200"), packing_forwarding=D("50"), insurance=D("30"),
        one_off_charge=D("600"), one_off_label="Tooling",
    )  # fmt: skip
    _quote(shop, rfq, "S2", "110")  # 550, no charges

    comp = quotes.comparison(shop, rfq, TODAY)

    s1 = _supplier(comp, "S1")
    assert s1["goods_value"] == D("500.00") and s1["total_compared"] == D("1380.00")  # GST is claimed back
    assert (s1["one_off_per_unit"], s1["one_off_qty"], s1["one_off_label"]) == (D("120.00"), D("5"), "Tooling")
    (line,) = comp.lines
    s1_offer = next(o for o in line.offers if o.supplier_code == "S1")
    assert s1_offer.charges == D("880.00") and s1_offer.cost == D("1380.00")
    assert line.recommended == "S2"  # the one-off charge made S1 the dearer quote


def test_with_no_new_charges_the_total_is_what_it_was(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100", freight="100")

    s1 = _supplier(quotes.comparison(shop, rfq, TODAY), "S1")

    assert s1["total_compared"] == D("600.00")
    assert (s1["insurance"], s1["one_off_charge"], s1["one_off_per_unit"], s1["price_basis"]) == (
        D("0.00"), D("0.00"), None, "firm",
    )  # fmt: skip


def test_terms_worth_is_valued_against_the_shortest_credit_and_is_not_part_of_the_total(
    shop: Session, outbox: Outbox
) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100")  # the supplier's own terms: Net 30
    shop.execute(text("update supplier set payment_terms_code = 'NET45' where code = 'S2'"))
    _quote(shop, rfq, "S2", "100")
    shop.commit()

    comp = quotes.comparison(shop, rfq, TODAY)

    assert comp.shortest_credit_days == 30 and comp.cost_of_money_pct == D(12)
    assert _supplier(comp, "S1")["terms_worth"] == D("0.00")
    # 500 x 15 / 365 x 12% = 2.4658
    assert _supplier(comp, "S2")["terms_worth"] == D("2.47")
    assert _supplier(comp, "S1")["total_compared"] == _supplier(comp, "S2")["total_compared"] == D("500.00")


def test_the_cost_of_money_is_a_company_setting(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100")
    shop.execute(text("update supplier set payment_terms_code = 'NET45' where code = 'S2'"))
    _quote(shop, rfq, "S2", "100")
    shop.execute(text("insert into org_setting (key, value) values ('cost_of_money_pct', '24')"))
    shop.commit()

    comp = quotes.comparison(shop, rfq, TODAY)

    assert comp.cost_of_money_pct == D(24) and _supplier(comp, "S2")["terms_worth"] == D("4.93")


def test_a_quote_that_states_no_credit_has_no_terms_worth(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    shop.execute(text("update supplier set payment_terms_code = null where code = 'S3'"))
    _quote(shop, rfq, "S1", "100")
    _quote(shop, rfq, "S3", "100")
    shop.commit()

    comp = quotes.comparison(shop, rfq, TODAY)

    assert _supplier(comp, "S3")["terms_worth"] is None and comp.shortest_credit_days == 30


def test_a_price_is_firm_unless_it_is_linked_to_a_named_metal(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    _enter(
        shop,
        rfq,
        "S1",
        "100",
        price_basis="linked",
        price_metal="Copper",
        price_base_rate=D("780"),
        price_base_uom="kg",
    )
    _quote(shop, rfq, "S2", "100")

    comp = quotes.comparison(shop, rfq, TODAY)

    s1, s2 = _supplier(comp, "S1"), _supplier(comp, "S2")
    assert (s1["price_basis"], s1["price_metal"], s1["price_base_rate"], s1["price_base_uom"]) == (
        "linked", "copper", D("780.00"), "kg",
    )  # fmt: skip
    assert (s2["price_basis"], s2["price_metal"]) == ("firm", None)


@pytest.mark.parametrize(
    ("terms", "message"),
    [
        ({"price_basis": "linked"}, "Name the metal"),
        ({"price_basis": "firm", "price_metal": "copper"}, "A firm price has no metal"),
        ({"price_basis": "indexed"}, "firm price or a price linked to a metal"),
        ({"insurance": D("-1")}, "must be zero or more"),
        ({"one_off_charge": D("-5")}, "must be zero or more"),
        (
            {"price_basis": "linked", "price_metal": "steel", "price_base_rate": D("-1")},
            "base rate must be zero or more",
        ),
    ],
)
def test_a_quote_with_a_bad_price_basis_or_charge_is_refused(
    shop: Session, outbox: Outbox, terms: dict[str, object], message: str
) -> None:
    _, rfq = _one_line(shop, outbox)

    with pytest.raises(quotes.QuoteInputError, match=message):
        _enter(shop, rfq, "S1", "100", **terms)

    assert shop.execute(text("select count(*) from quote")).scalar_one() == 0


def test_freight_included_is_kept_on_the_quote(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    _enter(shop, rfq, "S1", "100", freight_included=True)
    _quote(shop, rfq, "S2", "100")

    comp = quotes.comparison(shop, rfq, TODAY)

    assert _supplier(comp, "S1")["freight_included"] is True and _supplier(comp, "S2")["freight_included"] is None


def test_the_order_carries_insurance_and_the_one_off_charge_as_its_own_charges(shop: Session, outbox: Outbox) -> None:
    request, rfq = _one_line(shop, outbox)
    _enter(
        shop, rfq, "S1", "100", freight=D("48.30"), insurance=D("30"), one_off_charge=D("600"), one_off_label="Tooling"
    )
    _quote(shop, rfq, "S2", "260")  # 1,300 against S1's 1,178.30 delivered

    quotes.award(shop, rfq, {1: "S1"}, BUYER, as_of=TODAY)
    (po_no,) = service.order_request(shop, shop.info["slug"], request, as_of=TODAY, consolidate=False).pos

    charges = shop.execute(text("select type, amount from po_charge where po_no = :n order by id"), {"n": po_no}).all()
    assert charges == [("freight", D("48.30")), ("insurance", D("30.00")), ("one_off", D("600.00"))]


# ---- the screen's data: history of a new supplier, why recommended, the rule version -----------------


def test_the_api_carries_history_counts_the_new_supplier_mark_and_the_recommendation_facts(
    shop: Session, outbox: Outbox
) -> None:
    slug, people = shop.info["slug"], _logins(shop)
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100")
    _quote(shop, rfq, "S2", "110")

    got = client.get(f"/api/rfqs/{rfq}", headers=_headers(slug, people["buyer"], "Buyer"))

    assert got.status_code == 200, got.text
    c = got.json()["comparison"]
    s1 = next(s for s in c["suppliers"] if s["code"] == "S1")
    assert (s1["history_receipts"], s1["new_supplier"]) == (0, True)  # no receipts yet: a new supplier
    assert c["neutral_mark"] == "0.7" and c["cost_of_money_pct"] == "12"
    assert c["recommended_supplier"] == "S1" and c["rule_version"] == 1 and c["rule_from"]
    assert c["why_recommended"][0].startswith("Lowest delivered cost: ")
    assert [r["code"] for r in c["award_reasons"]] == [
        "earlier_delivery", "quality_concern", "cannot_supply_full", "commercial_terms", "other",
    ]  # fmt: skip
    assert [r["label"] for r in c["award_reasons"]][2] == "Recommended can't supply full quantity"


def _typed(supplier: str, price: str, **terms: object) -> quotes.QuoteInput:
    """A quote as a buyer types it: line 1 at the price with 10% off, GST 18%."""
    qty = terms.pop("qty", None)
    line = quotes.QuoteLineInput(1, D(price), D(18), D(10), qty=D(str(qty)) if qty is not None else None)
    return quotes.QuoteInput(supplier, [line], **terms)  # type: ignore[arg-type]


def test_the_live_totals_of_a_quote_being_typed_are_what_the_comparison_works_out_and_nothing_is_saved(
    shop: Session, outbox: Outbox
) -> None:
    _, rfq = _one_line(shop, outbox)
    charges = {"freight": D("200"), "packing_forwarding": D("50"), "insurance": D("30")}
    quotes.enter_quote(shop, rfq, _typed("S1", "100", valid_until=date(2026, 12, 31), **charges), sod.user(1))  # type: ignore[arg-type]
    saved = shop.execute(text("select count(*) from quote")).scalar_one()

    got = quotes.preview(shop, rfq, _typed("S1", "100", **charges))

    s1 = _supplier(quotes.comparison(shop, rfq, TODAY), "S1")
    assert got["lines"] == [{"rfq_line_no": 1, "net_price": "90.0000", "value": "450.00"}]  # 5 x 90
    assert (D(got["goods"]), D(got["charges"]), D(got["gst"])) == (s1["goods_value"], D("280.00"), s1["total_gst"])
    assert D(got["total"]) == s1["total_with_gst"]
    assert shop.execute(text("select count(*) from quote")).scalar_one() == saved


def test_the_live_totals_take_a_smaller_quantity_offered_but_never_more_than_asked(
    shop: Session, outbox: Outbox
) -> None:
    _, rfq = _one_line(shop, outbox)  # 5 asked

    assert quotes.preview(shop, rfq, _typed("S1", "100", qty=3))["goods"] == "270.00"
    assert quotes.preview(shop, rfq, _typed("S1", "100", qty=5))["goods"] == "450.00"
    assert quotes.preview(shop, rfq, _typed("S1", "100", qty=9))["goods"] == "450.00"
    full_off = quotes.QuoteInput("S1", [quotes.QuoteLineInput(1, D("100"), D(18), D(100))])
    assert (quotes.preview(shop, rfq, full_off)["goods"], quotes.preview(shop, rfq, full_off)["gst"]) == (
        "0.00",
        "0.00",
    )


def test_a_composition_supplier_charges_no_gst_in_the_live_totals(shop: Session, outbox: Outbox) -> None:
    _, rfq = _one_line(shop, outbox)
    shop.execute(text("update supplier set gst_reg_type = 'composition' where code = 'S2'"))

    assert quotes.preview(shop, rfq, _typed("S1", "100"))["gst"] == "81.00"  # 18% of 450
    assert quotes.preview(shop, rfq, _typed("S2", "100"))["gst"] == "0.00"


def test_the_preview_endpoint_answers_without_saving_and_refuses_a_discount_over_100(
    shop: Session, outbox: Outbox
) -> None:
    slug, people = shop.info["slug"], _logins(shop)
    _, rfq = _one_line(shop, outbox)
    headers = _headers(slug, people["buyer"], "Buyer")
    body = {
        "supplier_code": "S1",
        "freight": "100",
        "lines": [{"rfq_line_no": 1, "unit_price": "100", "discount_pct": "10", "gst_rate": "18"}],
    }

    got = client.post(f"/api/rfqs/{rfq}/quote-preview", json=body, headers=headers)

    assert got.status_code == 200, got.text
    assert got.json() == {"lines": [{"rfq_line_no": 1, "net_price": "90.0000", "value": "450.00"}], "goods": "450.00",
                          "charges": "100.00", "gst": "99.00", "total": "649.00"}  # fmt: skip
    body["lines"][0]["discount_pct"] = "101"
    assert client.post(f"/api/rfqs/{rfq}/quote-preview", json=body, headers=headers).status_code == 422
    assert shop.execute(text("select count(*) from quote")).scalar_one() == 0


def test_the_rfq_page_has_the_lists_value_who_opened_the_portal_link_and_who_can_be_added(
    shop: Session, outbox: Outbox
) -> None:
    slug, people = shop.info["slug"], _logins(shop)
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "100")
    _quote(shop, rfq, "S2", "110")
    shop.execute(
        text("update rfq_supplier set viewed_at = now() where rfq_no = :n and supplier_code = 'S2'"), {"n": rfq}
    )
    shop.commit()

    page = client.get(f"/api/rfqs/{rfq}", headers=_headers(slug, people["buyer"], "Buyer")).json()
    listed = next(
        r for r in client.get("/api/rfqs", headers=_headers(slug, people["buyer"], "Buyer")).json() if r["id"] == rfq
    )

    assert page["best_quote"] == listed["best_quote"] == {"supplier": page["best_quote"]["supplier"], "total": "500.00"}
    assert page["estimate"] == listed["estimate"]
    viewed = {s["code"]: s["viewed_at"] for s in page["suppliers"]}
    assert viewed["S2"] and viewed["S1"] is None
    assert all("history" in s for s in page["addable_suppliers"])
    assert isinstance(page["left_out_suppliers"], list) and isinstance(page["supplier_scores"], dict)


def test_a_weighted_rule_gives_each_supplier_marks_and_points_that_add_up_to_its_score(
    shop: Session, outbox: Outbox
) -> None:
    _, rfq = _one_line(shop, outbox)
    shop.execute(text("update supplier_selection_rule set method = 'weighted' where effective_to is null"))
    shop.commit()
    _quote(shop, rfq, "S1", "100")
    _quote(shop, rfq, "S2", "110")

    comp = quotes.comparison(shop, rfq, TODAY)

    assert comp.method == "weighted" and comp.rule_version == 1
    for code in ("S1", "S2"):
        table = _supplier(comp, code)["score_table"]
        assert sum(D(p) for p in table["points"].values()) == D(table["score"])
        assert set(table["marks"]) == {"price", "delivery", "quality", "payment_terms"}
    (line,) = comp.lines
    assert _supplier(comp, line.recommended or "")["score_table"]["score"] == str(line.offers[0].score)


# ---- the award against the recommendation -----------------------------------------------------------


def test_an_award_against_the_recommendation_keeps_the_pick_list_reason_and_note_and_audits_them(
    shop: Session, outbox: Outbox
) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "90")
    _quote(shop, rfq, "S2", "100")

    done = quotes.award(
        shop, rfq, {1: "S2"}, BUYER, reason="Line 3 stops on 14 Dec", reason_code="earlier_delivery", as_of=TODAY
    )

    assert done.proposal_id is None and done.overridden == [1] and done.awarded == {1: "S2"}
    code, reason, overridden = shop.execute(text("select reason_code, reason, overridden from award")).one()
    assert (code, reason, overridden) == ("earlier_delivery", "Earlier delivery needed: Line 3 stops on 14 Dec", True)
    after = shop.execute(
        text("select after from audit_event where action = 'rfq.award' and entity_id = :n"), {"n": rfq}
    ).scalar_one()
    assert after["reason_code"] == "earlier_delivery" and after["reason_note"] == "Line 3 stops on 14 Dec"
    (line,) = quotes.comparison_as_shown(shop, rfq, TODAY).lines
    assert (line.award_reason_code, line.award_reason) == ("earlier_delivery", reason)


def test_the_page_data_names_the_reason_in_words_and_the_timeline_reads_it(shop: Session, outbox: Outbox) -> None:
    slug, people = shop.info["slug"], _logins(shop)
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "90")
    _quote(shop, rfq, "S2", "100")
    buyer = _headers(slug, people["buyer"], "Buyer")

    sent = client.post(
        f"/api/rfqs/{rfq}/award",
        json={"choices": {"1": "S2"}, "reason_code": "commercial_terms", "reason": ""}, headers=buyer,
    )  # fmt: skip

    assert sent.status_code == 200, sent.text
    page = client.get(f"/api/rfqs/{rfq}", headers=buyer).json()
    (line,) = page["comparison"]["lines"]
    assert (line["award_reason_code"], line["award_reason"]) == ("commercial_terms", "Commercial terms")
    events = client.get(f"/api/rfqs/{rfq}/timeline", headers=buyer).json()
    text_of = " ".join(str(e["what"]) for group in events.values() for e in group)
    assert "instead of recommended" in text_of and "reason: Commercial terms" in text_of
    assert "commercial_terms" not in text_of


@pytest.mark.parametrize(
    ("code", "note", "message"),
    [
        ("other", "", "write the reason when you choose Other"),
        ("other", "   ", "write the reason when you choose Other"),
        ("because", "x", "choose a reason from the list"),
    ],
)
def test_an_award_reason_must_be_on_the_list_and_other_needs_a_note(
    shop: Session, outbox: Outbox, code: str, note: str, message: str
) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "90")
    _quote(shop, rfq, "S2", "100")

    with pytest.raises(quotes.QuoteError, match=message):
        quotes.award(shop, rfq, {1: "S2"}, BUYER, reason=note, reason_code=code, as_of=TODAY)

    assert shop.execute(text("select count(*) from award")).scalar_one() == 0


def test_awarding_the_recommended_supplier_needs_no_reason_even_when_it_is_not_the_cheapest(
    shop: Session, outbox: Outbox
) -> None:
    # given the company ranks on payment terms alone: S2 (Net 45) is recommended although S1 costs less
    _, rfq = _one_line(shop, outbox)
    shop.execute(text("update supplier set payment_terms_code = 'NET45' where code = 'S2'"))
    shop.execute(
        text(
            "update supplier_selection_rule set method = 'weighted', weight_price = 0, weight_delivery = 0, "
            "weight_quality = 0, weight_payment_terms = 1 where effective_to is null"
        )
    )
    shop.commit()
    _quote(shop, rfq, "S1", "90")
    _quote(shop, rfq, "S2", "100")
    (line,) = quotes.comparison(shop, rfq, TODAY).lines
    assert (line.recommended, line.cheapest) == ("S2", "S1")

    done = quotes.award(shop, rfq, {1: "S2"}, BUYER, as_of=TODAY)

    assert done.overridden == [] and done.awarded == {1: "S2"}


def test_an_award_to_a_supplier_failing_a_must_have_is_still_a_proposal_that_keeps_the_reason_code(
    shop: Session, outbox: Outbox
) -> None:
    _, rfq = _one_line(shop, outbox)
    _quote(shop, rfq, "S1", "90", days=15)  # a day late: fails the delivery must-have
    _quote(shop, rfq, "S2", "100", days=5)
    _quote(shop, rfq, "S3", "110", days=5)

    done = quotes.award(
        shop, rfq, {1: "S1"}, PROPOSER, reason="Stock covers the extra day", reason_code="commercial_terms", as_of=TODAY
    )

    assert done.proposal_id is not None and done.awarded == {}
    assert shop.execute(text("select count(*) from award")).scalar_one() == 0
    payload = shop.execute(text("select payload from proposal where id = :i"), {"i": done.proposal_id}).scalar_one()
    assert (payload["reason_code"], payload["reason"]) == ("commercial_terms", "Stock covers the extra day")

    proposals.approve(shop, done.proposal_id, _logins(shop)["procurement"])

    assert shop.execute(text("select supplier_code, reason_code, reason from award")).one() == (
        "S1", "commercial_terms", "Commercial terms: Stock covers the extra day",
    )  # fmt: skip


def test_the_reason_words_are_one_list() -> None:
    assert sel.award_reason_words(None, "  a note ") == "a note"
    assert sel.award_reason_words("quality_concern", None) == "Quality concern with recommended"
    assert sel.award_reason_words("cannot_supply_full", "only 40 of 50") == (
        "Recommended can't supply full quantity: only 40 of 50"
    )
