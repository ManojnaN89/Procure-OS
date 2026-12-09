"""`demo populate veridian`: one story from the ERP to the bank on a scratch company, made by the real services, with
the invariants that make it read as one company (dates in order, totals that add up, nothing short that was received,
no award of a dropped offer, work waiting for the roles, the recipes there)."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import calendar
from p2p.formulas.calendar import business_today, pin_today, today_is_pinned
from p2p.orders import quotes
from p2p.platform import demo, mail, permissions, routing, tenants, users
from p2p.platform.demo_cases_veridian import (
    ERP_SUGAR_STAGE,
    OPEN_STAGES,
    PLAN_STAGE,
    STAGES,
    Populated,
    _Run,
    populate,
    settle,
)

IST = ZoneInfo("Asia/Kolkata")


class November30(datetime):
    """30 November in India, as the clock of the story: populate lifts the suite's pin and reads the real clock, and the
    dataset's days are November's, so on a later real day the quotation requests would be left as drafts."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:
        instant = datetime(2026, 11, 30, 9, tzinfo=calendar.IST)
        return instant.astimezone(tz) if tz is not None else instant.replace(tzinfo=None)


@dataclass
class Filled:
    slug: str
    db: Session
    result: Populated


@pytest.fixture(scope="module")
def filled(control_db: str) -> Iterator[Filled]:
    slug = "vpop" + uuid.uuid4().hex[:8]
    previous = mail.send_email
    mail.send_email = lambda to, subject, body, **kw: str(kw.get("message_id"))
    was_pinned, pinned = today_is_pinned(), business_today()
    pin_today(
        date(2026, 11, 30)
    )  # the company is made on the story's day, as the settle test does (populate lifts the pin itself)
    clock = pytest.MonkeyPatch()
    clock.setattr(calendar, "datetime", November30)
    try:
        demo.reset_company(demo.company("veridian"), credentials=None, slug=slug, with_mrp=True)
        result = populate(slug)
        with Session(routing.engine_for(slug)) as session:
            pin_today(pinned if was_pinned else None)
            yield Filled(slug, session, result)
    finally:
        clock.undo()
        pin_today(pinned if was_pinned else None)
        mail.send_email = previous
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def one(f: Filled, sql: str, **params: object) -> tuple[object, ...]:
    f.db.rollback()
    row = f.db.execute(text(sql), params).first()
    assert row is not None, sql
    return tuple(row)


def rows(f: Filled, sql: str, **params: object) -> list[tuple[object, ...]]:
    f.db.rollback()
    return [tuple(r) for r in f.db.execute(text(sql), params).all()]


def number(stage: str, result: Populated) -> str:
    return result.cases[stage].split(",")[0].strip()


def ist(moment: datetime) -> date:
    return moment.astimezone(IST).date()


def settled(f: Filled) -> None:
    """A run built on a weekend is dated the next working day and waits; settle it on that day, as `demo settle` does."""
    if STAGES[6] in f.result.cases:
        return
    run_date = one(f, "select run_date from payment_run where no = :r", r=number(STAGES[5], f.result))[0]
    assert isinstance(run_date, date) and run_date > f.result.day  # type: ignore[operator]
    was_pinned, earlier = today_is_pinned(), business_today()
    pin_today(run_date)
    try:
        assert settle(f.slug) == [number(STAGES[5], f.result)]
    finally:
        pin_today(earlier if was_pinned else None)
    f.result.cases[STAGES[6]] = number(STAGES[5], f.result)


# ---- the chain ----------------------------------------------------------------------------------------


def test_every_stage_has_a_document_and_nothing_stopped(filled: Filled) -> None:
    assert filled.result.stopped is None, filled.result.stopped
    wanted = {PLAN_STAGE, ERP_SUGAR_STAGE, *STAGES[:6], *OPEN_STAGES}
    assert wanted <= set(filled.result.cases) <= wanted | {STAGES[6]}
    assert all(filled.result.cases.values())
    # the last step is left for a later day only when the run's day has not come
    assert (STAGES[6] in filled.result.cases) == (filled.result.note is None)


@pytest.mark.parametrize(
    ("login", "may_request", "may_plan", "may_buy"),
    [("planner", True, True, False), ("operator", True, False, False), ("pmbuyer", False, False, True)],
)
def test_veridian_logins_keep_their_distinct_duties(
    filled: Filled, login: str, may_request: bool, may_plan: bool, may_buy: bool
) -> None:
    user_id = users.user_id_by_email(filled.slug, f"{login}@veridian.example")
    assert user_id is not None
    assert permissions.can(filled.db, user_id, "request.create") == may_request
    assert permissions.can(filled.db, user_id, "mrp.run") == may_plan
    assert permissions.can(filled.db, user_id, "po.create") == may_buy


def test_the_plan_reaches_a_cfo_approved_requisition_and_three_touchless_contract_orders(filled: Filled) -> None:
    mrp, check, request_no = (part.strip() for part in filled.result.cases[PLAN_STAGE].split(","))
    assert one(filled, "select status from request where no = :n", n=request_no) == ("approved",)
    assert one(
        filled,
        "select count(*) from approval_step s join org_user u on u.code = s.acted_by "
        "where s.request_no = :n and s.status = 'approved' and u.designation = 'Chief Financial Officer'",
        n=request_no,
    ) == (1,)
    assert one(filled, "select status, count(*) from stock_check where no = :c group by 1", c=check) == ("confirmed", 1)
    assert one(filled, "select count(*) from mrp_run where no = :m", m=mrp) == (1,)
    orders = rows(
        filled,
        "select p.no, l.item_code, l.qty, l.unit_price, p.total, p.touchless, p.contract_code, p.status "
        "from po p join po_line l on l.po_no = p.no where p.request_no = :r and p.contract_code is not null order by 2",
        r=request_no,
    )
    assert [(o[1], o[2], o[3], o[4], o[5], o[6]) for o in orders] == [
        ("RM-MAIDA", Decimal(1000), Decimal("38.50"), Decimal("40425.00"), True, "CNT-0003"),
        ("RM-PALM", Decimal(500), Decimal("112.00"), Decimal("58800.00"), True, "CNT-0002"),
        ("RM-SUGAR", Decimal(1000), Decimal("46.00"), Decimal("48300.00"), True, "CNT-0001"),
    ]
    assert one(
        filled,
        "select actor_type, before->>'status', after->>'status' from audit_event "
        "where entity_id = :n and action = 'po.send'",
        n=number(STAGES[0], filled.result),
    ) == ("rule", "approved", "sent")


def test_the_coas_batch_is_verified_by_a_second_person_and_released(filled: Filled) -> None:
    batch = filled.result.cases[STAGES[2]].split(",")[-1].strip()
    batch_no, lot_status, certificate, verified_by, uploader, doc = one(
        filled,
        "select l.batch_no, l.status, l.certificate_no, l.certificate_verified_by, d.uploaded_by, "
        "l.certificate_document_id from stock_lot l join document d on d.id = l.certificate_document_id "
        "where l.item_code = 'RM-SUGAR' and l.batch_no = :b",
        b=batch,
    )
    assert (batch_no, lot_status, certificate) == (batch, "released", f"COA-{batch}")
    assert verified_by != uploader  # the uploader may not verify their own certificate
    assert one(filled, "select designation from org_user where code = :c", c=verified_by) == (  # type: ignore[arg-type]
        "Quality Assurance Manager",
    )
    assert doc is not None


def test_the_co_pack_service_is_confirmed_by_the_planner_who_asked(filled: Filled) -> None:
    entry = filled.result.cases[STAGES[3]].split(",")[-1].strip()
    accepted_by, requester, place, qty = one(
        filled,
        "select e.accepted_by, r.requester, p.ship_to_location, e.qty_accepted from service_entry e "
        "join po p on p.no = e.po_no join request r on r.no = p.request_no where e.no = :n",
        n=entry,
    )
    assert accepted_by == requester
    assert one(filled, "select designation from org_user where code = :c", c=accepted_by) == (  # type: ignore[arg-type]
        "Demand and Production Planner",
    )
    assert place == "COP-TMK"
    assert Decimal(str(qty)) == Decimal(800)


def test_the_documents_trace_from_request_through_receipt_invoice_and_payment(filled: Filled) -> None:
    settled(filled)
    sugar_po = number(STAGES[0], filled.result)
    invoice = number(STAGES[4], filled.result)
    filed = number(STAGES[5], filled.result)
    request_no = one(filled, "select request_no from po where no = :n", n=sugar_po)[0]
    assert one(filled, "select status from po where no = :n", n=sugar_po) == ("closed",)
    assert one(
        filled, "select count(*) from audit_event where entity_id = :n and action = 'request.approved'", n=request_no
    ) == (1,)
    assert one(filled, "select count(*) from goods_receipt where po_no = :n and status = 'posted'", n=sugar_po) == (1,)
    assert one(
        filled, "select count(*) from invoice_line where invoice_no = :i and po_no = :p", i=invoice, p=sugar_po
    ) == (1,)
    status, bank_file, pays = one(
        filled,
        "select r.status, (r.file_text is not null), (select count(*) from payment p where p.run_no = r.no) "
        "from payment_run r where r.no = :n",
        n=filed,
    )
    assert status == "paid" and bank_file is True and pays == 1
    assert one(
        filled,
        "select count(*) from payment p join payment_allocation a on a.payment_no = p.no "
        "join invoice i on i.no = a.invoice_no join bank_statement_line b on b.id = p.settled_line_id "
        "where p.run_no = :r and a.invoice_no = :i and p.status = 'settled' and i.status = 'paid' "
        "and b.status = 'matched' and b.payment_no = p.no and b.direction = 'debit'",
        r=filed,
        i=invoice,
    ) == (1,)


def test_what_was_made_was_made_by_the_people_and_left_audit_rows(filled: Filled) -> None:
    missing = one(
        filled,
        "select (select count(*) from request t where not exists "
        "(select 1 from audit_event a where a.entity_id = t.no)) "
        "+ (select count(*) from po t where not exists (select 1 from audit_event a where a.entity_id = t.no)) "
        "+ (select count(*) from invoice t where not exists (select 1 from audit_event a where a.entity_id = t.no))",
    )
    assert missing == (0,)


def test_a_company_that_is_already_populated_is_refused(filled: Filled) -> None:
    with pytest.raises(demo.DemoError, match="already populated"):
        populate(filled.slug)


def test_a_company_that_does_not_exist_is_refused(control_db: str) -> None:
    with pytest.raises(demo.DemoError, match="no company"):
        populate("nosuchcompany")


# ---- the invariants -----------------------------------------------------------------------------------


def test_dates_are_in_order_along_the_chain_and_none_is_later_than_the_day_it_was_made(filled: Filled) -> None:
    day = filled.result.day
    assert day is not None
    sugar_po, invoice, filed = (number(s, filled.result) for s in (STAGES[0], STAGES[4], STAGES[5]))
    request_no = one(filled, "select request_no from po where no = :n", n=sugar_po)[0]
    approved = one(filled, "select decided_at from request where no = :n", n=request_no)[0]
    created, sent = one(filled, "select created_at, sent_at from po where no = :n", n=sugar_po)
    received = one(filled, "select created_at from goods_receipt where po_no = :n", n=sugar_po)[0]
    billed, run_date = one(
        filled,
        "select i.invoice_date, r.run_date from invoice i join payment_run r on r.no = :r where i.no = :i",
        i=invoice,
        r=filed,
    )
    chain = [ist(approved), ist(created), ist(sent), ist(received), billed, run_date]  # type: ignore[arg-type]
    assert chain == sorted(chain), chain
    assert all(d <= day for d in chain[:-1])  # only a run on the next working day may be dated after the day
    # the other documents: nothing is stamped on a day that has not come
    for table, column in (("request", "created_at"), ("po", "created_at"), ("goods_receipt", "created_at"),
                          ("invoice", "created_at"), ("rfq", "created_at"), ("proposal", "created_at")):  # fmt: skip
        later = one(filled, f"select count(*) from {table} where {column} is not null and {column} > :t",  # noqa: S608
                    t=datetime.combine(day, datetime.max.time(), tzinfo=IST))  # fmt: skip
        assert later == (0,), table
    # a quotation request closes after it is sent, and an award is dated on or after the quotes it chose
    for sent_on, closes_on in rows(filled, "select sent_at, due_date from rfq where sent_at is not null"):
        assert closes_on is None or ist(sent_on) <= closes_on  # type: ignore[arg-type]
    for awarded_on, entered in rows(
        filled, "select a.awarded_on, q.received_at from award a join quote q on q.no = a.quote_no"
    ):
        assert awarded_on >= ist(entered)  # type: ignore[operator, arg-type]


def test_every_document_total_is_the_sum_of_its_lines_and_agrees_with_its_source(filled: Filled) -> None:
    for no, taxable, cgst, sgst, igst, total, lines, ltaxable, lcgst, lsgst, ligst in rows(
        filled,
        "select p.no, p.taxable, p.cgst, p.sgst, p.igst, p.total, count(l.line_no), sum(l.taxable), sum(l.cgst), "
        "sum(l.sgst), sum(l.igst) from po p join po_line l on l.po_no = p.no group by p.no",
    ):
        assert lines and (taxable, cgst, sgst, igst) == (ltaxable, lcgst, lsgst, ligst), no
        assert total == taxable + cgst + sgst + igst, no  # type: ignore[operator]
    for no, qty, price, taxable in rows(filled, "select po_no, qty, unit_price, taxable from po_line"):
        assert abs(Decimal(str(qty)) * Decimal(str(price)) - Decimal(str(taxable))) <= Decimal("0.01"), no
    for no, total, lines in rows(
        filled,
        "select i.no, i.total, sum(l.taxable + l.cgst + l.sgst + l.igst) from invoice i "
        "join invoice_line l on l.invoice_no = i.no group by i.no, i.total",
    ):
        assert abs(Decimal(str(total)) - Decimal(str(lines))) <= Decimal("0.01"), no  # a rounding line is at most paise
    # the invoice carries the order's price and quantity; the run carries the invoice's total
    invoice, sugar_po, filed = (number(s, filled.result) for s in (STAGES[4], STAGES[0], STAGES[5]))
    assert rows(
        filled,
        "select il.qty, il.unit_price, i.total from invoice i join invoice_line il on il.invoice_no = i.no "
        "join po_line pl on pl.po_no = il.po_no and pl.line_no = il.po_line_no "
        "where i.no = :i and il.qty = pl.qty and il.unit_price = pl.unit_price",
        i=invoice,
    ) == [(Decimal(1000), Decimal("46.0000"), Decimal("48300.00"))]
    assert one(filled, "select total from payment_run where no = :r", r=filed) == (Decimal("48300.00"),)
    assert one(filled, "select total from po where no = :p", p=sugar_po) == (Decimal("48300.00"),)
    # the requisition is the sum of its lines at the estimate (the contracts price the commodities at the same rate)
    request_no = filled.result.cases[PLAN_STAGE].split(",")[-1].strip()
    value = one(filled, "select total_value from request where no = :r", r=request_no)[0]
    line_sum = one(filled, "select sum(qty * est_price) from request_line where request_no = :r", r=request_no)[0]
    assert abs(Decimal(str(value)) - Decimal(str(line_sum))) <= Decimal("0.05")


def test_no_material_request_is_still_short_after_its_order_is_received_and_covered(filled: Filled) -> None:
    """Sugar and palm oil were received and released and the store confirmed the follow-up check: nothing is short on
    their material lines. Maida was received but is in quarantine, so its line may still be short."""
    covered = rows(
        filled,
        "select l.mr_no, l.item_code, l.need_qty, l.reserved_qty, l.issued_qty from material_request_line l "
        "where l.item_code in ('RM-SUGAR', 'RM-PALM') and exists (select 1 from material_request_buy b "
        "join po_line p on p.request_no = b.request_no and p.request_line_no = b.request_line_no "
        "where b.mr_line_id = l.id and p.received_qty >= p.qty)",
    )
    assert {row[1] for row in covered} == {"RM-SUGAR", "RM-PALM"}
    for mr_no, item, need, reserved, issued in covered:
        assert Decimal(str(need)) - Decimal(str(reserved)) - Decimal(str(issued)) <= 0, (mr_no, item)
    assert rows(filled, "select no from stock_check where status = 'proposed'") == []


def test_no_award_goes_to_an_offer_that_failed_a_must_have_without_a_written_reason(filled: Filled) -> None:
    awards = rows(filled, "select rfq_no, rfq_line_no, supplier_code, reason, overridden from award")
    assert awards
    day = filled.result.day
    assert day is not None
    for rfq, line_no, supplier, reason, overridden in awards:
        shown = quotes.comparison_as_shown(filled.db, str(rfq), day)
        line = next(x for x in shown.lines if x.rfq_line_no == line_no)
        offer = next(o for o in line.offers if o.supplier_code == supplier)
        assert offer.compliant and offer.why_not is None, (rfq, supplier, offer.flags)
        assert line.recommended == supplier and line.awarded == supplier
        assert not overridden or (reason and str(reason).strip())
        assert not line.award_overridden or line.award_reason


def test_decisions_waits_for_the_approvers_and_the_finance_people(filled: Filled) -> None:
    run = _Run(filled.slug)
    try:
        kinds = {
            role: {i["kind"] for i in run.call(role, "GET", "/api/decisions")["items"]}
            for role in ("Plant Head", "Purchase Head", "Chief Financial Officer", "Finance Controller")
        }
    finally:
        run.db.close()
    assert "request_approval" in kinds["Plant Head"]
    assert "payment_run.approve" in kinds["Chief Financial Officer"]
    assert "contract.price_version" in kinds["Purchase Head"]
    # whoever decides has something to decide; the Finance Controller prepares and files the runs, so a run waits for
    # the CFO and never for the person who made it
    assert all(kinds[role] for role in ("Plant Head", "Purchase Head", "Chief Financial Officer")), kinds
    assert "payment_run.approve" not in kinds["Finance Controller"]


def test_the_recipes_are_there_and_the_erp_page_has_every_entity(filled: Filled) -> None:
    assert one(filled, "select count(*) > 0 and bool_and(batch_qty > 0) from bom where bom_type = 'formula'") == (True,)
    assert one(
        filled, "select count(distinct entity) from erp_sync_record where outcome in ('loaded', 'updated', 'unchanged')"
    ) == (5,)
    run = _Run(filled.slug)
    try:
        boms = run.call("Demand and Production Planner", "GET", "/api/mrp/boms")
    finally:
        run.db.close()
    assert len(boms) >= 8
