"""`demo populate veridian`: the FMCG cases are made by the real services on a scratch company and can be traced."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import demo, mail, permissions, routing, tenants, users
from p2p.platform.demo_cases_veridian import STAGES, Populated, populate
from p2p.platform.sod import user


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
    try:
        demo.reset_company(demo.company("veridian"), credentials=None, slug=slug)
        result = populate(slug)
        with Session(routing.engine_for(slug)) as session:
            yield Filled(slug, session, result)
    finally:
        mail.send_email = previous
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def one(f: Filled, sql: str, **params: object) -> tuple[object, ...]:
    f.db.rollback()
    row = f.db.execute(text(sql), params).first()
    assert row is not None, sql
    return tuple(row)


def number(stage: str, result: Populated) -> str:
    return result.cases[stage].split(",")[0].strip()


def test_every_stage_has_a_document_and_nothing_stopped(filled: Filled) -> None:
    assert filled.result.stopped is None
    assert set(filled.result.cases) == set(STAGES)
    assert all(filled.result.cases.values())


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


def test_the_sugar_order_is_touchless_sent_and_priced_on_the_contract(filled: Filled) -> None:
    po = number(STAGES[0], filled.result)
    status, touchless, sent, total = one(filled, "select status, touchless, sent_at, total from po where no = :n", n=po)
    assert (status, touchless) == ("closed", True)  # population also receives, invoices and settles the order
    assert sent is not None
    assert one(
        filled,
        "select actor_type, before->>'status', after->>'status' from audit_event "
        "where entity_id = :n and action = 'po.send'",
        n=po,
    ) == ("rule", "approved", "sent")
    assert Decimal(str(total)) == Decimal("48300.00")  # 1,000 KGS at Rs 46 + 5% GST
    item, qty, price, source, ref = one(
        filled,
        "select item_code, qty, unit_price, source, source_ref from po_line where po_no = :n order by line_no limit 1",
        n=po,
    )
    assert (item, source, ref) == ("RM-SUGAR", "contract", "CNT-0001")
    assert (Decimal(str(qty)), Decimal(str(price))) == (Decimal(1000), Decimal("46.00"))


@pytest.mark.parametrize(
    ("stage", "item", "requester", "need", "buy"),
    [(STAGES[0], "RM-SUGAR", "planner", 1700, 1000), (STAGES[1], "PK-LAM-CC", "operator", 300, 200)],
)
def test_stocked_cases_buy_only_the_shortfall_confirmed_by_the_store(
    filled: Filled, stage: str, item: str, requester: str, need: int, buy: int
) -> None:
    po = filled.result.cases[stage].split(",")[-1].strip()
    status, confirmer, requester_email, buyer_qty, uncovered, demand, from_stock = one(
        filled,
        "select c.status, c.confirmed_by, u.email, b.qty, cl.uncovered, cl.need_qty, cl.from_stock "
        "from po_line p join material_request_buy b on b.request_no = p.request_no "
        "and b.request_line_no = p.request_line_no "
        "join stock_check_line cl on cl.mr_line_id = b.mr_line_id join stock_check c on c.id = cl.check_id "
        "join material_request m on m.no = c.mr_no join org_user u on u.code = m.requested_by "
        "where p.po_no = :p and cl.item_code = :i and c.status = 'confirmed'",
        p=po,
        i=item,
    )
    store_id = users.user_id_by_email(filled.slug, "store@veridian.example")
    requester_id = users.user_id_by_email(filled.slug, f"{requester}@veridian.example")
    assert store_id is not None and requester_id is not None and store_id != requester_id
    assert (status, confirmer, requester_email) == (
        "confirmed",
        user(store_id).identity,
        f"{requester}@veridian.example",
    )
    assert Decimal(str(buyer_qty)) == Decimal(str(uncovered)) == Decimal(buy)
    assert Decimal(str(demand)) == Decimal(need)
    assert Decimal(str(from_stock)) == Decimal(need - buy)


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
    sugar_po = number(STAGES[0], filled.result)
    invoice = number(STAGES[4], filled.result)
    filed = number(STAGES[5], filled.result)
    request_no = one(filled, "select request_no from po where no = :n", n=sugar_po)[0]
    assert one(filled, "select status from request where no = :n", n=request_no) == ("closed",)
    assert one(
        filled,
        "select count(*) from audit_event where entity_id = :n and action = 'request.approved'",
        n=request_no,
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
    assert status == "paid" and bank_file is True and pays >= 1  # type: ignore[operator]
    assert one(
        filled, "select count(*) from audit_event where entity_id = :n and action = 'payment_run.file'", n=filed
    ) == (1,)
    assert one(
        filled,
        "select count(*) from payment p join payment_allocation a on a.payment_no = p.no "
        "where p.run_no = :r and a.invoice_no = :i",
        r=filed,
        i=invoice,
    ) == (1,)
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


def test_a_company_that_already_has_requests_is_refused(filled: Filled) -> None:
    with pytest.raises(demo.DemoError, match="already has requests"):
        populate(filled.slug)


def test_a_company_that_does_not_exist_is_refused(control_db: str) -> None:
    with pytest.raises(demo.DemoError, match="no company"):
        populate("nosuchcompany")
