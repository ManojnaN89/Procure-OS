"""`demo populate`: the main demo company (Apex Pumps) is filled with cases at every stage, made by the real services, and is safe to run."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today, pin_today, today_is_pinned
from p2p.platform import control_tower, demo, mail, routing, tenants, users
from p2p.platform.demo_cases import EARLY, LATER, REQUESTER, STAGES, STORE, Populated, populate
from p2p.suppliers import scoring


@dataclass
class Filled:
    slug: str
    db: Session
    result: Populated
    as_of: date


@pytest.fixture(scope="module")
def filled(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Filled]:
    folder = tmp_path_factory.mktemp("populate")
    slug = "apexp" + uuid.uuid4().hex[:8]
    as_of = date(2026, 12, 2)
    earlier = business_today() if today_is_pinned() else None
    previous = mail.send_email
    mail.send_email = lambda to, subject, body, **kw: str(kw.get("message_id"))
    try:
        pin_today(as_of)
        try:
            demo.reset_company(demo.company("apex"), folder / "dataset", credentials=None, slug=slug)
            result = populate(slug)
        finally:
            pin_today(earlier)
        with Session(routing.engine_for(slug)) as session:
            yield Filled(slug, session, result, as_of)
    finally:
        mail.send_email = previous
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def one(f: Filled, sql: str, **params: object) -> tuple[object, ...]:
    f.db.rollback()
    row = f.db.execute(text(sql), params).first()
    assert row is not None, sql
    return tuple(row)


def first_number(f: Filled, stage: str) -> str:
    return f.result.cases[stage].split(",")[0].strip()


def test_every_stage_has_a_case_and_nothing_stopped(filled: Filled) -> None:
    assert filled.result.stopped is None, filled.result.stopped
    assert set(filled.result.cases) == set(STAGES)


def pending_approver(f: Filled, no: str) -> tuple[object, ...]:
    return one(
        f,
        "select r.status, s.approver from request r join approval_step s on s.request_no = r.no "
        "where r.no = :n and s.status = 'pending'",
        n=no,
    )


def login_of(f: Filled, designation: str) -> int:
    """The login that acts as this person: what the audit rows name as the actor."""
    email = str(one(f, "select email from org_user where designation = :d", d=designation)[0])
    found = users.user_id_by_email(f.slug, email)
    assert found is not None, f"{designation} has no login"
    return found


def test_the_stock_check_made_a_quotation_request_that_waits_for_a_buyer(filled: Filled) -> None:
    rfq = first_number(filled, EARLY[0])
    status, proposal_status = one(
        filled, "select r.status, p.status from rfq r join proposal p on p.id = r.proposal_id where r.no = :n", n=rfq
    )
    assert (status, proposal_status) == ("draft", "pending")  # nothing is sent until a buyer approves it


def test_the_new_requests_are_a_draft_one_for_the_plant_head_and_one_for_the_director(filled: Filled) -> None:
    assert one(filled, "select status from request where no = :n", n=filled.result.cases[EARLY[1]]) == ("draft",)
    assert pending_approver(filled, filled.result.cases[EARLY[2]]) == ("submitted", "U07")  # the plant head
    assert pending_approver(filled, filled.result.cases[EARLY[3]]) == ("submitted", "U09")  # the director


def test_the_request_for_the_plant_head_is_what_the_store_check_left_short(filled: Filled) -> None:
    """The store is asked for the wire (a material request), a storekeeper confirms the check it proposed, and the draft
    for what is short is the request the production manager submits: none of it is typed or cut by the demo."""
    no = filled.result.cases[EARLY[2]]
    mr_no, source, status, confirmed_by, set_aside, short = one(
        filled,
        "select m.no, r.source_ref, c.status, c.confirmed_by, l.from_stock, l.uncovered "
        "from request r join material_request_buy b on b.request_no = r.no "
        "join material_request_line ml on ml.id = b.mr_line_id join material_request m on m.no = ml.mr_no "
        "join stock_check c on c.mr_no = m.no join stock_check_line l on l.check_id = c.id "
        "where r.no = :n",
        n=no,
    )
    assert (source, status) == (mr_no, "confirmed")  # cut for the material request, from the check it was confirmed on
    assert confirmed_by == f"user:{login_of(filled, STORE)}"
    assert set_aside > 0 and short > 0  # type: ignore[operator]
    assert one(filled, "select qty from request_line where request_no = :n", n=no) == (short,)  # exactly what was short


def test_the_store_proposed_and_confirmed_while_the_requester_submitted(filled: Filled) -> None:
    """Every step is written by the person the walk-through shows doing it: the system proposes the check, the storekeeper
    confirms it and cuts the draft, the production manager submits that draft."""
    no = filled.result.cases[EARLY[2]]
    mr_no = str(one(filled, "select source_ref from request where no = :n", n=no)[0])

    def actor(action: str, entity_id: str) -> tuple[object, ...]:
        return one(
            filled,
            "select actor_type, actor_id from audit_event where action = :a and entity_id = :e order by id desc limit 1",
            a=action,
            e=entity_id,
        )

    assert actor("stock_check.propose", mr_no) == ("service", "system")
    assert actor("stock_check.confirm", mr_no) == ("user", str(login_of(filled, STORE)))
    assert actor("request.create", no) == ("user", str(login_of(filled, STORE)))  # the draft the confirmation cut
    assert actor("request.submit", no) == ("user", str(login_of(filled, REQUESTER)))


def test_one_quotation_request_is_sent_with_quotes_in_and_not_awarded(filled: Filled) -> None:
    rfq = filled.result.cases[EARLY[4]]
    status, quotes, orders = one(
        filled,
        "select r.status, (select count(*) from quote q where q.rfq_no = r.no), "
        "(select count(*) from po_line l where l.request_no = r.request_no) from rfq r where r.no = :n",
        n=rfq,
    )
    assert status == "sent" and quotes >= 2 and orders == 0  # type: ignore[operator]


def test_the_orders_are_at_the_stages_they_are_named_for(filled: Filled) -> None:
    expected = {
        LATER[0]: "submitted",
        LATER[1]: "approved",
        LATER[2]: "acknowledged",
        LATER[3]: "part_received",
        LATER[4]: "received",
    }
    for stage, status in expected.items():
        assert one(filled, "select status from po where no = :n", n=filled.result.cases[stage]) == (status,), stage


def test_invoices_and_payment_runs_are_at_the_stages_they_are_named_for(filled: Filled) -> None:
    today = filled.as_of
    status, due = one(filled, "select status, due_date from invoice where no = :n", n=filled.result.cases[LATER[5]])
    assert status == "approved" and isinstance(due, date) and due > today  # not due yet
    assert one(filled, "select status, payment_block from invoice where no = :n", n=filled.result.cases[LATER[6]]) == (
        "blocked",
        "match",
    )
    assert one(
        filled, "select count(*) from proposal where action = 'invoice.release_block' and status = 'pending'"
    ) == (1,)
    assert one(filled, "select status from payment_run where no = :n", n=filled.result.cases[LATER[7]]) == ("proposed",)
    assert one(filled, "select status from payment_run where no = :n", n=filled.result.cases[LATER[8]]) == (
        "file_generated",
    )
    assert one(filled, "select status from invoice where no = :n", n=filled.result.cases[LATER[9]]) == ("paid",)
    assert one(
        filled,
        "select p.status from po p join invoice_line l on l.po_no = p.no where l.invoice_no = :n",
        n=filled.result.cases[LATER[9]],
    ) == ("closed",)


def test_the_two_spares_used_up_are_left_for_the_stock_check_to_suggest(filled: Filled) -> None:
    assert filled.result.low_items_left == ["SP-02", "SP-03"]


def test_what_was_made_was_made_by_the_people_and_left_audit_rows(filled: Filled) -> None:
    # nothing here was written by the populate code itself: every request, order and invoice has a history
    missing = one(
        filled,
        "select (select count(*) from request t where not exists (select 1 from audit_event a where a.entity_id = t.no)) "
        "+ (select count(*) from po t where not exists (select 1 from audit_event a where a.entity_id = t.no)) "
        "+ (select count(*) from invoice t where not exists (select 1 from audit_event a where a.entity_id = t.no))",
    )
    assert missing == (0,)


def test_a_company_that_already_has_requests_is_refused(filled: Filled) -> None:
    with pytest.raises(demo.DemoError, match="already has requests"):
        populate(filled.slug)


def test_a_company_that_does_not_exist_is_refused(control_db: str) -> None:
    with pytest.raises(demo.DemoError, match="no company"):
        populate("nosuchcompany")


def test_a_period_rfq_award_waits_for_the_director_and_no_order_comes_from_it(filled: Filled) -> None:
    rfq = filled.result.cases[LATER[10]]
    kind, status, approver, value = one(
        filled,
        "select r.kind, r.status, d.approver, d.value_total from rfq r join award_decision d on d.rfq_no = r.no "
        "where r.no = :n and d.status = 'waiting'",
        n=rfq,
    )
    assert (kind, status, approver) == ("period", "award_proposed", "U09") and value > 500000  # type: ignore[operator]
    assert one(filled, "select count(*) from po where rfq_no = :n", n=rfq) == (0,)


def test_closed_history_feeds_monthly_spend_savings_and_vendor_scores(filled: Filled) -> None:
    today = filled.as_of
    start = date(today.year - 1, today.month, 1)
    end = today.replace(day=1) - timedelta(days=1)
    figures = control_tower.purchasing_figures(filled.db, ["PLT-CKN"], start, end)
    assert len(figures["monthly_spend"]) == len(figures["realised"]["month"]) == 12
    assert Decimal(figures["contract_pct"]) > 0
    scores = scoring.histories(filled.db, end, start=start)
    assert scores["SUP-002"].receipts > scores["SUP-002"].on_time > 0
    assert scores["SUP-003"].acks > 0
    assert scores["SUP-004"].receipts > 0
    assert one(
        filled,
        "select min(n), max(n), count(*) from ("
        "select count(distinct q.supplier_code) as n from quote q join po p on p.rfq_no = q.rfq_no "
        "where p.status = 'closed' group by q.rfq_no having count(distinct q.supplier_code) > 1) rfqs",
    ) == (2, 4, 20)
    assert one(filled, "select count(*) from award where negotiation_saving > 0") == (5,)


def test_each_historical_month_has_three_closed_orders_and_three_or_four_paid_invoices(filled: Filled) -> None:
    this_month = filled.as_of.replace(day=1)
    assert one(
        filled,
        "select count(*), min(orders), max(orders), min(invoices), max(invoices) from ("
        "select date_trunc('month', i.received_on) as month, count(distinct p.no) as orders, "
        "count(distinct i.no) as invoices from invoice i "
        "left join invoice_line l on l.invoice_no = i.no left join po p on p.no = l.po_no and p.status = 'closed' "
        "where i.status = 'paid' and i.received_on < :m group by 1) monthly",
        m=this_month,
    ) == (12, 3, 3, 3, 4)
    assert one(
        filled,
        "select count(*) from po p join po_line l on l.po_no = p.no join invoice_line il on il.po_no = p.no "
        "join invoice i on i.no = il.invoice_no "
        "where l.item_code = 'SP-02' and l.source = 'award' and p.supplier_code = 'SUP-006' "
        "and p.status = 'closed' and i.status = 'paid' and i.received_on >= date '2026-09-01' "
        "and i.received_on < date '2026-10-01'",
    ) == (1,)


def test_closed_history_feeds_receiving_payment_and_forward_buy_records(filled: Filled) -> None:
    this_month = filled.as_of.replace(day=1)
    assert one(
        filled,
        "select count(*) from payment_run where run_date < :m and status = 'paid' and file_hash is not null",
        m=this_month,
    ) == (12,)
    assert one(
        filled,
        "select count(*) >= 1 from tds_entry t join invoice i on i.no = t.invoice_no "
        "where t.status = 'confirmed' and t.amount > 0 and i.status = 'paid'",
    ) == (True,)
    assert one(
        filled,
        "select count(*) from proposal where action = 'invoice.release_block' and status = 'approved' and execution = 'ok'",
    ) == (1,)
    assert one(
        filled,
        "select count(*) >= 4 from goods_receipt where inspection_status = 'passed' and accepted_on < :m",
        m=this_month,
    ) == (True,)
    assert one(filled, "select count(*) from supplier_return where source = 'gate' and status = 'dispatched'") == (1,)
    assert one(
        filled,
        "select count(distinct item_code) from forward_buy where location_code = 'PLT-CKN' "
        "and status = 'open' and item_code in ('RM-06', 'RM-08')",
    ) == (2,)
