"""Round 2, wave 2 rules (owner, 11 Dec): a new supplier reaches the activator only once its checks pass and the person
who checked its identity never activates it; approval limits on the value before GST; plain rule words; budget periods
by quarter; the Manager's "award to recommended instead"; and "Coming up" on the dashboards."""

from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_supplier_controls import People, client, people  # noqa: F401 - fixture
from test_orders import _headers, _logins, shop  # noqa: F401 - fixtures
from test_po_tiers import _gate, _order, _po, tiers  # noqa: F401 - fixtures
from test_prospects import _proof, _quote, _rfq, world  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.approvals import rules as approval_rules
from p2p.formulas.calendar import business_today
from p2p.formulas.fy import budget_period_label, quarter_end
from p2p.formulas.money import format_short_inr
from p2p.masters import supplier_status
from p2p.orders import award_switch, quotes
from p2p.platform.sod import user


def _unchecked(p: People) -> int:
    """S6 back to a draft whose identity nobody has checked yet, registered by the buyer; returns a proof file."""
    p.db.execute(
        text("update supplier set identity_checked_at = null, identity_checked_by = null, registered_by = :b "
             "where code = 'S6'"),
        {"b": user(p.buyer).identity},
    )  # fmt: skip
    proof = _proof(p.db, "S6")
    p.db.commit()
    return proof


def _check(p: People, who: int, proof: int) -> int:
    body = {
        "method": "pan_and_gstin_online",
        "document_ids": [proof],
        "note": "PAN and GSTIN checked online",
    }
    return client.post("/api/vendors/S6/identity-check", json=body, headers=p.h(who, "Approver")).status_code


# ---- a new supplier and its checks --------------------------------------------------------------------------------


def test_given_the_activator_checked_the_identity_when_they_activate_then_it_is_refused(
    people: People,
) -> None:  # noqa: F811
    p = people
    proof = _unchecked(p)
    assert _check(p, p.pm, proof) == 200  # the purchase manager may check (the Approver role verifies)

    refused = client.post(
        "/api/suppliers/S6/activate",
        json={"reason": "Ready"},
        headers=p.h(p.pm, "Approver"),
    )

    assert refused.status_code == 403 and "segregation of duties" in refused.json()["detail"]
    p.db.expire_all()
    assert p.db.execute(text("select status from supplier where code = 'S6'")).scalar_one() == "draft"
    queue = supplier_status.onboarding_queue(p.db, p.pm, date_today())
    s6 = next(r for r in queue["to_activate"] if r["id"] == "S6")
    assert s6["ready_to_activate"] is False and supplier_status.CHECKER_ACTIVATES in s6["reasons"]
    many = supplier_status.activate_many(p.db, p.slug, ["S6"], user(p.pm), "Ready", today=date_today())
    assert many == [{"supplier_code": "S6", "status": "refused", "reason": many[0]["reason"]}]
    assert "segregation of duties" in many[0]["reason"]


def test_given_another_person_checked_the_identity_when_the_activator_activates_then_it_goes_live(
    people: People,  # noqa: F811
) -> None:
    p = people
    proof = _unchecked(p)
    assert _check(p, p.plant, proof) == 200

    done = client.post(
        "/api/suppliers/S6/activate",
        json={"reason": "Ready"},
        headers=p.h(p.pm, "Approver"),
    )

    assert done.status_code == 200 and done.json()["status"] == "active"


def test_given_unchecked_supplier_when_the_activator_reads_the_lists_then_it_waits_with_the_other_checker(
    people: People,  # noqa: F811
) -> None:
    p = people
    _unchecked(p)
    today = date_today()

    activator = supplier_status.onboarding_queue(p.db, p.pm, today)
    checker = supplier_status.onboarding_queue(p.db, p.plant, today)

    assert "S6" not in {r["id"] for r in activator["to_verify"]}  # the checks are not the Manager's
    assert "S6" in {r["id"] for r in checker["to_verify"]}  # they wait with whoever does the checks
    s6 = next(r for r in activator["to_activate"] if r["id"] == "S6")
    assert s6["ready_to_activate"] is False  # nor is the activation offered before the checks pass
    inbox = client.get("/api/approvals", headers=p.h(p.pm, "Approver"))
    assert inbox.status_code == 200, inbox.text
    assert "S6" not in {r["ref"] for r in inbox.json()["rows"] if r["type"] == "supplier"}


def date_today() -> date:
    return business_today()


# ---- approval limits on the value before GST ------------------------------------------------------------------------


def _taxed_item(db: Session) -> None:
    """An item at 18% GST, so an order of Rs 90,000 before GST is Rs 1,06,200 with it."""
    db.execute(
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price, "
            "gst_rate_before, gst_rate_after) values ('G18', 'Taxed part', 'C1', 'NOS', 'NOS', true, true, 1, 18, 18)"
        )
    )
    db.commit()


def test_given_an_order_under_the_buyers_limit_before_gst_but_above_it_with_gst_then_it_is_in_the_buyers_tier(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _gate(tiers)  # touchless orders go out by themselves
    _taxed_item(tiers)

    po = _order(tiers, "R-GST1", "G18", "1", "90000")

    row = _po(tiers, po)
    assert row["taxable"] == Decimal("90000.00") and row["total"] > Decimal("100000.00")
    assert row["rule_code"] == "PO-01" and row["approval_tier"] == "buyer" and row["touchless"] is True


def test_given_orders_at_the_buyers_limit_before_gst_then_the_paisa_above_it_goes_to_the_approver(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _gate(tiers)
    tiers.execute(  # a second zero-rated part, so each order has its own contract price
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price, "
            "gst_rate_before, gst_rate_after) values ('Z2', 'Zero-rated part 2', 'C1', 'NOS', 'NOS', true, true, 1, 0, 0)"
        )
    )
    tiers.commit()

    at_limit = _po(tiers, _order(tiers, "R-GST2", "Z", "1", "100000.00"))
    above = _po(tiers, _order(tiers, "R-GST3", "Z2", "1", "100000.01"))

    assert (at_limit["rule_code"], at_limit["touchless"]) == ("PO-01", True)
    assert above["taxable"] == Decimal("100000.01")
    assert (above["rule_code"], above["status"]) == ("PO-02", "submitted")


def test_given_an_order_waiting_for_the_approver_then_the_inbox_and_its_page_show_the_value_before_gst(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    logins = _logins(tiers)
    _gate(tiers, "propose")  # not touchless: a person approves it
    _taxed_item(tiers)
    po = _order(tiers, "R-GST4", "G18", "1", "90000")
    headers = _headers(tiers.info["slug"], logins["procurement"], "Approver")

    rows = client.get("/api/approvals", headers=headers).json()["rows"]
    page = client.get(f"/api/approvals/decision/purchase_order/{po}", headers=headers).json()
    listed = next(r for r in client.get("/api/purchase-orders", headers=headers).json() if r["id"] == po)

    assert next(r for r in rows if r["ref"] == po)["value"] == "90000.00"
    assert page["value"] == "90000.00" and page["facts"][1]["money"] == "90000.00"
    assert "buyer's limit" in page["why"]  # within the buyer's tier before GST, sent up because it is not touchless
    assert listed["taxable"] == "90000.00" and listed["amount"] == "106200.00"


# ---- plain rule words ----------------------------------------------------------------------------------------------


def test_rule_amounts_are_in_full_below_a_lakh_and_in_lakh_or_crore_from_there() -> None:
    assert format_short_inr(Decimal("50000.00")) == "₹50,000"
    assert format_short_inr(Decimal("99999.99")) == "₹99,999.99"
    assert format_short_inr(Decimal("100000.00")) == "₹1 L"
    assert format_short_inr(Decimal("250000.00")) == "₹2.5 L"
    assert format_short_inr(Decimal("500000.00")) == "₹5 L"
    assert format_short_inr(Decimal("10000000.00")) == "₹1 Cr"
    top = Decimal("999999999.00")
    assert approval_rules.short_band(Decimal("100000.01"), top) == "Above ₹1 L"
    assert approval_rules.short_band(Decimal("50000.01"), Decimal("100000.00")) == "Above ₹50,000 up to ₹1 L"
    assert approval_rules.short_band(Decimal(0), Decimal("50000.00")) == "Up to ₹50,000"
    assert approval_rules.short_band(Decimal(0), top) == "Any amount"


def test_given_the_rule_rows_then_each_reads_as_a_plain_sentence_with_its_code_apart(
    tiers: Session,  # noqa: F811
) -> None:
    tiers.execute(
        text(
            "insert into approver_role (role, source, value) values ('w2_manager', 'designation', 'Manager'), "
            "('w2_finance', 'designation', 'Finance') on conflict (role) do nothing"
        )
    )
    for code, chain in (("W2-A", "w2_manager"), ("W2-B", "w2_finance>w2_manager"), ("W2-C", "auto")):
        tiers.execute(
            text(
                "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
                "spend_type, approver_chain, version, effective_from) values (:c, 'payment_run', 100000.01, "
                "999999999, 'ANY', 'ANY', 'ANY', :ch, 1, '2024-11-01')"
            ),
            {"c": code, "ch": chain},
        )
    tiers.commit()

    words = {c: approval_rules.rule_words(tiers, "payment_run", c, 1) for c in ("W2-A", "W2-B", "W2-C")}

    assert words["W2-A"] == {"rule_words": "Above ₹1 L needs the Manager", "rule_band": "Above ₹1 L",
                             "rule_label": "W2-A v1"}  # fmt: skip
    assert words["W2-B"]["rule_words"] == "Above ₹1 L needs Finance, then the Manager"
    assert words["W2-C"]["rule_words"] == "Above ₹1 L approves itself"
    assert approval_rules.rule_words(tiers, "payment_run", "W2-A", 9) == dict.fromkeys(
        ("rule_words", "rule_band", "rule_label")
    )
    assert approval_rules.rule_words(tiers, "po", "PO-01", 1)["rule_words"] == "Up to ₹1 L approves itself"


def test_given_an_order_waiting_above_the_buyers_tier_then_the_page_and_the_inbox_say_the_rule_in_words(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    logins = _logins(tiers)
    _gate(tiers, "propose")
    po = _order(tiers, "R-W2W", "Z", "1", "126555")
    headers = _headers(tiers.info["slug"], logins["procurement"], "Approver")

    page = client.get(f"/api/approvals/decision/purchase_order/{po}", headers=headers).json()
    row = next(r for r in client.get("/api/approvals", headers=headers).json()["rows"] if r["ref"] == po)
    order = client.get(f"/api/purchase-orders/{po}", headers=headers).json()["approval"]

    assert page["why"].startswith("Above ₹1 L up to ₹5 L needs ") and "PO-02" not in page["why"]
    assert page["rule"] == "PO-02 v1"
    assert (row["why"], row["rule"]) == ("Above ₹1 L up to ₹5 L", "PO-02 v1")
    assert order["rule_words"] == page["why"] and order["rule_band"] == row["why"] and order["rule_label"] == "PO-02 v1"


# ---- budget periods by quarter -------------------------------------------------------------------------------------


def test_a_budget_period_that_ends_a_quarter_is_named_by_its_quarter() -> None:
    # a check counts 1 April to the end of this month: in the last month of a quarter that is the year to its end
    assert budget_period_label(date(2026, 6, 30)) == "FY 2026-27 Q1"
    assert budget_period_label(date(2026, 7, 1)) == "FY 2026-27 to Jul 2026"
    assert budget_period_label(date(2026, 11, 30)) == "FY 2026-27 to Nov 2026"
    assert budget_period_label(date(2026, 12, 1)) == "FY 2026-27 Q3"
    assert budget_period_label(date(2026, 12, 31)) == "FY 2026-27 Q3"
    assert budget_period_label(date(2027, 1, 1)) == "FY 2026-27 to Jan 2027"
    assert budget_period_label(date(2027, 3, 31)) == "FY 2026-27 Q4"
    assert budget_period_label(date(2027, 4, 1)) == "FY 2027-28 to Apr 2027"


# ---- award to recommended instead ----------------------------------------------------------------------------------


def _two_quotes(db: Session, outbox: Outbox) -> str:  # noqa: F811
    """Two quotes of the three wanted, above the route's agreement limit: an award waits for the Manager. S2 is cheaper,
    so it is recommended."""
    db.execute(text("update buying_route_rule set agree_above = 1000"))
    db.commit()
    rfq = _rfq(db, outbox)
    db.execute(text("update rfq set min_quotes = 3 where no = :n"), {"n": rfq})
    db.execute(
        text("insert into rfq_supplier (rfq_no, supplier_code) values (:n, 'S2') on conflict do nothing"), {"n": rfq}
    )
    db.commit()
    _quote(db, rfq, "S1", "100")
    _quote(db, rfq, "S2", "90")
    return rfq


def test_given_the_buyer_chose_another_supplier_when_the_manager_awards_the_recommended_one_then_the_buyer_is_told(
    world: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _two_quotes(world, outbox)
    buyer, manager, slug = world.info["buyer"], world.info["director"], world.info["slug"]
    asked = quotes.award(world, rfq, {1: "S1"}, user(buyer), reason="S1 delivers sooner", as_of=date_today())
    assert asked.proposal_id is not None
    path = f"/api/rfqs/{rfq}/award/recommended-instead"

    no_reason = client.post(path, json={"reason": " "}, headers=_headers(slug, manager, "Approver"))
    by_buyer = client.post(path, json={"reason": "x"}, headers=_headers(slug, buyer, "Buyer"))
    done = client.post(path, json={"reason": "S2 is cheaper and on time"}, headers=_headers(slug, manager, "Approver"))

    assert no_reason.status_code == 422 and by_buyer.status_code == 403
    assert done.status_code == 200, done.text
    assert done.json()["awarded"] == {"1": "S2"} and done.json()["rejected_proposal"] == asked.proposal_id
    world.expire_all()
    assert world.execute(
        text("select supplier_code, by_user, reason from award where rfq_no = :n"), {"n": rfq}
    ).one() == ("S2", str(manager), "S2 is cheaper and on time")  # fmt: skip
    assert world.execute(
        text("select status from proposal where id = :i"), {"i": asked.proposal_id}
    ).scalar_one() == "rejected"  # fmt: skip
    assert world.execute(
        text("select count(*) from audit_event where action = 'award.recommended_instead' and entity_id = :n"), {"n": rfq}
    ).scalar_one() == 1  # fmt: skip
    told = world.execute(
        text("select title, body from notification where user_id = :u and kind = 'award'"), {"u": buyer}
    ).all()
    assert (
        f"{rfq} was awarded to the recommended supplier instead of your choice",
        "S2 is cheaper and on time",
    ) in told


def test_given_the_buyer_already_chose_the_recommended_supplier_then_the_switch_is_refused_and_nothing_changes(
    world: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _two_quotes(world, outbox)
    asked = quotes.award(world, rfq, {1: "S2"}, user(world.info["buyer"]), reason="too few", as_of=date_today())

    try:
        award_switch.award_recommended(world, world.info["slug"], rfq, world.info["director"], "x", as_of=date_today())
    except award_switch.SwitchError as exc:
        assert exc.status == 409 and "approve the award instead" in str(exc)
    else:
        raise AssertionError("the switch must be refused")
    assert world.execute(
        text("select status from proposal where id = :i"), {"i": asked.proposal_id}
    ).scalar_one() == "pending"  # fmt: skip


def test_a_quarter_ends_on_30_jun_30_sep_31_dec_and_31_mar() -> None:
    assert quarter_end(date(2026, 4, 1)) == quarter_end(date(2026, 6, 30)) == date(2026, 6, 30)
    assert quarter_end(date(2026, 7, 1)) == date(2026, 9, 30)
    assert quarter_end(date(2026, 12, 4)) == date(2026, 12, 31)
    assert quarter_end(date(2027, 1, 1)) == quarter_end(date(2027, 3, 31)) == date(2027, 3, 31)


# ---- "Coming up" on the dashboards ---------------------------------------------------------------------------------


def _org_code(db: Session, uid: int, code: str) -> str:
    from p2p.approvals.workflow import org_code_of  # noqa: PLC0415
    from p2p.platform import notifications  # noqa: PLC0415

    found = org_code_of(db, uid)
    if found:
        return found
    db.execute(
        text(
            "insert into org_user (code, name, designation, email, active) values (:c, 'W2 Buyer', 'Buyer', :e, true)"
        ),
        {"c": code, "e": notifications.email_of(uid)},
    )
    db.commit()
    return code


def test_given_rfqs_closing_when_the_buyer_reads_coming_up_then_only_their_own_future_ones_are_there(
    world: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    from p2p.platform import reference, routing  # noqa: PLC0415
    from p2p.platform.boards import coming  # noqa: PLC0415
    from p2p.platform.boards.common import Env  # noqa: PLC0415

    today = date(2026, 12, 4)  # a Friday
    buyer = world.info["buyer"]
    me = _org_code(world, buyer, "UW2")
    template = _rfq(world, outbox)
    mine, theirs, closed, queued = (f"RFQ-W2-{n}" for n in range(1, 5))
    for no, who, due in ((mine, me, "2026-12-09"), (theirs, "U-OTHER", "2026-12-09"), (closed, me, "2026-12-04"),
                         (queued, me, "2026-12-08")):  # fmt: skip
        world.execute(
            text("insert into rfq (no, buyer, due_date, type, status, kind) "
                 "select :n, :b, :d, type, 'sent', kind from rfq where no = :t"),
            {"n": no, "b": who, "d": due, "t": template},
        )  # fmt: skip
    world.execute(text("update rfq set due_date = '2026-11-01' where no = :t"), {"t": template})
    world.commit()
    env = Env(
        world, routing.TenantContext(world.info["slug"], buyer, "Buyer"), today, reference.company_calendar(world)
    )

    rows = coming.coming_up(env, "buyer", [{"record": queued}])
    assert coming.coming_up(env, "finance", []) == []  # another board never shows the buyer's work

    assert [(r["record"], r["date"]) for r in rows] == [(mine, "2026-12-09")]
    assert rows[0]["href"] == f"#/rfqs/{mine}" and "select the supplier" in rows[0]["what"]
    first, last = coming.window(env)
    assert first == date(2026, 12, 5) and last == env.calendar.add_working_days(today, 7)
