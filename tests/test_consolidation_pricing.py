"""Consolidation at sourcing (WP10, A11.3): what buying the lines apart or together costs, the band each way lands in,
and when nothing is worth proposing.

A seeded company is the worked example of the design (§3.6): one item at one store, one supplier with the price ladder
(0 -> 38.00, 200 -> 36.10), a freight lane of 1,200 a delivery, 18 % a year to hold stock, ordering at 500 an order, a
store that takes 400, six working days of lead time, and the order bands split at 10,000 so that the three separate
orders and the one combined order sit in different bands. The tests prove the four totals to the paisa, that the stored
table is exactly what the pure engine worked out, that the band is read on the order total (goods, freight and GST),
and that a group is not held when buying the lines as they are is best or the saving is below the rule's minimum.
"""

import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy
from p2p.formulas import consolidation as fc
from p2p.platform import routing, sod, tenants
from p2p.sourcing import consolidation

D = Decimal
TODAY = date(2026, 11, 25)  # Wednesday: six working days of lead time makes 3 Dec the first day goods can arrive


def _world(db: Session) -> None:
    """The worked example's world: the item, the place, the supplier, its price ladder, and the order bands."""
    db.execute(text("insert into location (code, name, is_stock_location) values ('WH-BLR', 'Bengaluru store', true)"))
    db.execute(text("insert into item_category (code, name) values ('C1', 'Spares')"))
    db.execute(
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price, "
            "gst_rate_before) values ('A', 'Bearing', 'C1', 'NOS', 'NOS', true, true, 38, 18)"
        )
    )
    db.execute(
        text("insert into item_location (item_code, location_code, storage_capacity) values ('A', 'WH-BLR', 400)")
    )
    db.execute(text("insert into supplier (code, legal_name, status) values ('S1', 'Supplier S1', 'active')"))
    db.execute(
        text(
            "insert into supplier_category (supplier_code, category_code, approved_from) "
            "values ('S1', 'C1', '2024-01-01')"
        )
    )
    db.execute(
        text(
            "insert into supplier_document (supplier_code, doc_type, number, issued_on, verified) "
            "values ('S1', 'pan', 'X', '2020-01-01', true)"
        )
    )
    db.execute(
        text(
            "insert into price_record (supplier_code, item_code, uom, price, min_qty, price_basis, freight_included, "
            "valid_from, status, lead_days) values "
            "('S1', 'A', 'NOS', 38.00, 0, 'list', false, '2026-01-01', 'active', 6), "
            "('S1', 'A', 'NOS', 36.10, 200, 'list', false, '2026-01-01', 'active', 6)"
        )
    )
    for code, low, high, role in (  # the bands compare an order's value before GST (owner, 11 Dec)
        ("PO-01", 0, 8500, "purchase_executive"),
        ("PO-02", 8500, 500000, "purchase_manager"),
        ("PO-03", 500000, 1000000000, "director"),
    ):
        db.execute(
            text(
                "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
                "spend_type, approver_chain, version, effective_from) values "
                "(:code, 'po', :low, :high, 'ANY', 'ANY', 'ANY', :role, 1, '2024-11-01')"
            ),
            {"code": code, "low": low, "high": high, "role": role},
        )
    db.execute(
        text(
            "insert into org_setting (key, value) values ('consolidate_before_touchless', 'on') "
            "on conflict (key) do update set value = 'on'"
        )
    )
    autonomy.configure(db, sod.user(1), "po.issue", level="auto")
    db.commit()


@pytest.fixture
def shop(control_db: str) -> Iterator[Session]:
    slug = "cp" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with Session(routing.engine_for(slug)) as session:
            session.info["slug"] = slug
            _world(session)
            yield session
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _freight(db: Session, per_delivery: str) -> None:
    db.execute(
        text(
            "insert into freight_rate (supplier_code, location_code, per_delivery, valid_from) "
            "values ('S1', 'WH-BLR', :p, '2026-01-01')"
        ),
        {"p": per_delivery},
    )
    db.commit()


def _line(
    db: Session,
    no: str,
    *,
    need: str,
    qty: str,
    price: str = "38.00",
    supplier: str = "S1",
    route: str = "reorder",
    method: str = "direct",
    priority: str = "normal",
) -> None:
    """One approved request line, already sourced: its request, its line and the decision the router made."""
    record = db.execute(text("select id from price_record where item_code = 'A' and min_qty = 0")).scalar_one()
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status, priority, total_value) "
            "values (:n, 'WH-BLR', 'goods', 'form', 'approved', :p, :t)"
        ),
        {"n": no, "p": priority, "t": qty},
    )
    db.execute(
        text(
            "insert into request_line (request_no, line_no, item_code, qty, uom, need_by, est_price, category_code, "
            "status) values (:n, 1, 'A', :q, 'NOS', :need, :est, 'C1', 'sourcing')"
        ),
        {"n": no, "q": qty, "need": need, "est": price},
    )
    db.execute(
        text(
            "insert into sourcing_decision (request_no, line_no, method, supplier_code, contract_code, price, uom, "
            "price_record_id, reason, route, route_rule, checks, decided_on, line_value) values "
            "(:n, 1, :m, :s, null, :pr, 'NOS', :rec, 'seeded', :r, 'buying_route v1', '[]'::jsonb, :d, :lv)"
        ),
        {
            "n": no,
            "m": method,
            "s": supplier,
            "pr": price,
            "rec": record,
            "r": route,
            "d": TODAY,
            "lv": D(qty) * D(price),
        },
    )
    db.commit()


def _three(db: Session) -> None:
    """The worked example: 60 on 5 Dec, 50 on 10 Dec and 100 on 15 Dec."""
    for no, need, qty in (("PR-1", "2026-12-05", "60"), ("PR-2", "2026-12-10", "50"), ("PR-3", "2026-12-15", "100")):
        _line(db, no, need=need, qty=qty)


def _stored(db: Session) -> tuple[dict, object]:
    row = db.execute(text("select * from consolidation_proposal")).mappings().one()
    return dict(row), row["options"]


def _held(db: Session) -> list[str]:
    return list(
        db.execute(text("select request_no from consolidation_line where state = 'held' order by request_no")).scalars()
    )


def _audit(db: Session, action: str) -> dict:
    return dict(
        db.execute(text("select * from audit_event where action = :a order by id desc limit 1"), {"a": action})
        .mappings()
        .one()
    )


def test_the_four_totals_are_the_design_s_and_b_is_recommended(shop: Session) -> None:
    _freight(shop, "1200")
    _three(shop)

    assert consolidation.suggest(shop, TODAY).held == 3
    shop.commit()

    row, options = _stored(shop)
    expected = {
        "A": ("7980.00", "3600.00", "1500.00", "0.00", "13080.00", None),
        "B": ("7581.00", "1200.00", "500.00", "22.25", "9303.25", "3776.75"),
        "C": ("7581.00", "3600.00", "500.00", "0.00", "11681.00", "1399.00"),
        "D": ("7581.00", "2400.00", "500.00", "4.45", "10485.45", "2594.55"),
    }
    for code, figures in expected.items():
        got = options[code]
        assert (got["goods"], got["freight"], got["ordering"], got["holding"], got["total"], got["saving"]) == figures
        assert got["feasible"], got["reasons"]
        assert got["order_qty"] == "210"

    assert (row["recommended"], row["saving"]) == ("B", D("3776.75"))
    assert row["explanation_source"] == "template"
    assert "9,303.25" in row["explanation"] and "13,080.00" in row["explanation"]

    # X is shown, always infeasible while the need dates differ, with the reason each late line gives
    assert options["X"]["feasible"] is False
    assert options["X"]["reasons"] == [
        "delivers 10 days after the 5 Dec line is needed",
        "delivers 5 days after the 10 Dec line is needed",
    ]

    # the order the band is read on: goods and freight, taxed, without ordering or holding (design §3.6)
    assert (options["B"]["taxable"], options["B"]["gst"], options["B"]["order_total"]) == (
        "8781.00",
        "1580.58",
        "10361.58",
    )


def test_tax_is_rounded_per_delivery_line_like_the_order_writer(shop: Session) -> None:
    shop.execute(text("update price_record set price = 1.00"))
    shop.commit()
    _freight(shop, "0")
    for no, need in (("PR-1", "2026-12-05"), ("PR-2", "2026-12-10"), ("PR-3", "2026-12-15")):
        _line(shop, no, need=need, qty="0.01", price="1.00")
    consolidation.suggest(shop, TODAY)
    shop.commit()
    _, options = _stored(shop)

    # three taxable paise are three 0.01 lines: each line's 18% rounds to zero, not one paisa on the aggregate
    assert (options["C"]["taxable"], options["C"]["gst"], options["C"]["order_total"]) == ("0.03", "0.00", "0.03")


def test_the_stored_table_is_exactly_what_the_pure_engine_worked_out(shop: Session) -> None:
    _freight(shop, "1200")
    _three(shop)
    consolidation.suggest(shop, TODAY)
    shop.commit()
    _, options = _stored(shop)

    candidates = [
        fc.Candidate("PR-1", 1, D("60"), date(2026, 12, 5), D("38.00")),
        fc.Candidate("PR-2", 1, D("50"), date(2026, 12, 10), D("38.00")),
        fc.Candidate("PR-3", 1, D("100"), date(2026, 12, 15), D("38.00")),
    ]
    basis = fc.PriceBasis(
        breaks=((D("0"), D("38.00")), (D("200"), D("36.10"))),
        freight_per_delivery=D("1200.00"),
        freight_included=False,
        lead_days=6,
        earliest_delivery=date(2026, 12, 3),
    )
    costs = fc.Costs(
        ordering_cost_per_po=D("500.00"),
        holding_pct_pa=D("18.0000"),
        group_days=5,
        storage_capacity=D("400"),
        location="WH-BLR",
    )
    engine = fc.evaluate(candidates, basis, costs)

    for code in fc.CODES:
        option, got = engine.options[code], options[code]
        assert (Decimal(got["goods"]), Decimal(got["freight"]), Decimal(got["ordering"]), Decimal(got["holding"])) == (
            option.goods,
            option.freight,
            option.ordering,
            option.holding,
        )
        assert (Decimal(got["total"]), Decimal(got["order_qty"])) == (option.total, option.order_qty)
        assert (got["feasible"], got["reasons"]) == (option.feasible, list(option.reasons))
        assert [d["date"] for d in got["deliveries"]] == [str(d.date) for d in option.deliveries]
        assert [Decimal(d["qty"]) for d in got["deliveries"]] == [d.qty for d in option.deliveries]
        assert got["saving"] == (None if option.saving is None else str(option.saving))


def test_every_option_shows_the_band_of_the_order_it_makes(shop: Session) -> None:
    _freight(shop, "1200")
    _three(shop)
    consolidation.suggest(shop, TODAY)
    shop.commit()
    row, options = _stored(shop)

    # A makes three orders of about 3,500, 3,100 and 5,000 before GST: all in the first band. B, C and D make one order
    # of more than 8,500 before GST: the next band up, never a lower one (R8).
    assert (options["A"]["band"]["rule"], options["A"]["band"]["approver_role"]) == ("PO-01", "purchase_executive")
    for code in ("B", "C", "D"):
        assert options[code]["band"]["rule"] == "PO-02"
        assert options[code]["band"]["version"] == 1
        assert options[code]["band"]["approver_role"] == "purchase_manager"
    assert row["figures"]["band"]["rule"] == "PO-02"
    assert row["figures"]["order_total"] == "10361.58"


def test_a_merged_order_that_would_fall_in_a_lower_band_is_refused(shop: Session) -> None:
    # a break so deep that one order of 210 costs less than the single order of 100 would, while the freight is large:
    # the arithmetic can make a merged order sit in a lower band than a single line, and that is not allowed (R8)
    _freight(shop, "6000")
    shop.execute(text("update price_record set price = 10.00 where min_qty = 200"))
    shop.commit()
    _three(shop)

    consolidation.suggest(shop, TODAY)
    shop.commit()
    row, options = _stored(shop)

    assert options["A"]["band"]["rule"] == "PO-02"  # its 100-unit order is the dear one
    assert options["B"]["feasible"] is False
    assert any("falls in band PO-01" in why and "below a single line's PO-02" in why for why in options["B"]["reasons"])
    assert row["recommended"] == "D"  # C and D stay feasible, and D's one order is the cheaper of the two


def test_an_unknown_freight_is_marked_and_counted_as_nothing(shop: Session) -> None:
    _three(shop)  # no lane rate on file

    consolidation.suggest(shop, TODAY)
    shop.commit()
    row, options = _stored(shop)

    assert options["B"]["freight_unknown"] is True
    assert options["B"]["freight"] == "0.00"
    assert options["B"]["total"] == "8103.25"  # goods 7,581 + ordering 500 + holding 22.25
    assert row["recommended"] == "C"  # with no freight to save, delivering each line when it is needed carries nothing
    assert options["C"]["total"] == "8081.00"
    assert any("freight" in note and "unknown" in note for note in row["assumptions"])
    assert any("freight is unknown" in risk for risk in row["risks"])
    assert "Freight is unknown" in row["explanation"]


def test_a_saving_below_the_rule_minimum_writes_no_proposal(shop: Session) -> None:
    _freight(shop, "1200")
    shop.execute(
        text(
            "insert into consolidation_rule (version, effective_from, window_days, group_days, ordering_cost_per_po, "
            "holding_cost_pct_pa, min_saving_inr, manager_above_saving, expiry_working_days) "
            "values (2, '2026-11-01', 21, 5, 500.00, 18.0000, 5000.00, null, 2)"
        )
    )
    shop.commit()
    _three(shop)

    got = consolidation.suggest(shop, TODAY)
    shop.commit()

    assert (got.proposals, got.held) == ([], 0)
    assert _held(shop) == []
    assert shop.execute(text("select count(*) from consolidation_proposal")).scalar_one() == 0
    assert shop.execute(text("select count(*) from recommendation where kind = 'consolidation'")).scalar_one() == 0
    assert any("below the rule's minimum" in note and "5,000.00" in note for note in got.skipped)

    kept = _audit(shop, "sourcing.consolidation_kept_apart")
    assert kept["after"]["options"]["B"] == "9303.25"
    assert kept["after"]["recommended"] == "B"
    assert "3,776.75" in kept["reason"]


def test_buying_the_lines_as_they_are_writes_no_proposal(shop: Session) -> None:
    _freight(shop, "1200")
    # this supplier charges more above 200: one order of 210 is dearer than the three orders the lines would make
    shop.execute(text("update price_record set price = 60.00 where min_qty = 200"))
    shop.commit()
    _three(shop)

    got = consolidation.suggest(shop, TODAY)
    shop.commit()

    assert (got.proposals, got.held, _held(shop)) == ([], 0, [])
    assert shop.execute(text("select count(*) from consolidation_proposal")).scalar_one() == 0
    assert any("bought as they are" in note and "no cheaper" in note for note in got.skipped)
    assert _audit(shop, "sourcing.consolidation_kept_apart")["after"]["recommended"] == "A"


def test_the_recommendation_keeps_the_engine_figures_and_waits_for_a_model(shop: Session) -> None:
    _freight(shop, "1200")
    _three(shop)
    consolidation.suggest(shop, TODAY)
    shop.commit()
    row, _ = _stored(shop)

    rec = (
        shop.execute(text("select * from recommendation where id = :i"), {"i": row["recommendation_id"]})
        .mappings()
        .one()
    )
    assert (rec["capability"], rec["kind"], rec["status"]) == ("sourcing", "consolidation", "proposed")
    assert rec["summary"] == row["explanation"]
    assert rec["engine_figures"]["recommended"] == "B"
    assert rec["engine_figures"]["total"] == "9303.25"
    assert rec["engine_figures"]["order_total"] == "10361.58"
    assert rec["rule_versions"] == {"consolidation_rule": "company v1", "approval_rule": "po PO-02 v1"}
    assert rec["evidence"] and rec["evidence"][0]["kind"] == "request"
    assert rec["ai_note"] is None  # the `ai` slot A12 fills; no model touched a figure
