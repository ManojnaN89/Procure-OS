"""A consolidated order's receipts, budget, cancelled sources and pegging (WP10, A11.5).

The worked order of A11.4 is one 210-unit line at 36.10 with three request sources (60 on 5 Dec at CC-PRD, 50 on 10 Dec
at CC-MNT, 100 on 15 Dec at CC-PRD). 110 received fills earliest need first (60/50/0) and charges CC-PRD 60 and CC-MNT
50; 100 more brings all three in (160 at CC-PRD and 50 at CC-MNT). A rejection is taken off the least urgent need first.
A source whose request line is cancelled changes nothing on the order until its proposal is approved; then the line is
revised and re-approved in its band. MRP counts a consolidated line one source at a time.
"""

from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_consolidation_confirm import PASSWORD, shop  # noqa: F401 - the fixture this file builds on
from test_consolidation_pricing import TODAY, _freight, _line

from p2p.approvals import budget_ledger
from p2p.formulas.calendar import business_today
from p2p.mrp import service as mrp
from p2p.orders import dispatch, workflow
from p2p.orders import sources as po_sources
from p2p.platform import audit, proposals, sod, users
from p2p.receiving import goods
from p2p.receiving.goods import Decision, Header, LineIn
from p2p.requests import combining, demand_changes, reservation
from p2p.sourcing import consolidation

D = Decimal


@pytest.fixture
def store(shop: Session) -> Session:  # noqa: F811 - the worked example's world, with what a receipt needs
    """The worked example's world with its receipt series, a supplier contact and a storekeeper and an inspector."""
    slug = str(shop.info["slug"])
    shop.execute(
        text(
            "insert into number_series (document_type, prefix, scope, format, reset) "
            "values ('goods_receipt', 'GRN', 'location', '{prefix}-{loc}-{fy4}-{seq:05d}', 'fy'), "
            "('supplier_return', 'RTN', 'location', '{prefix}-{loc}-{fy4}-{seq:05d}', 'fy'), "
            "('recovery_claim', 'RCL', 'location', '{prefix}-{loc}-{fy4}-{seq:05d}', 'fy')"
        )
    )
    shop.execute(
        text(
            "insert into supplier_contact (supplier_code, name, email, is_primary) "
            "values ('S1', 'Sales Desk', 'orders@s1.example', true)"
        )
    )
    shop.execute(
        text(
            "insert into org_user (code, name, designation, email, active) values "
            "('U-STORE', 'Sam Store', 'Storekeeper', :store, true), "
            "('U-QC', 'Quinn Check', 'Inspector', :qc, true)"
        ),
        {"store": f"store-{slug}@x.example", "qc": f"qc-{slug}@x.example"},
    )
    shop.commit()
    shop.info["logins"] = {
        **shop.info["logins"],
        "store": users.create_user(slug, f"store-{slug}@x.example", PASSWORD, "Sam Store", "Store"),
        "qc": users.create_user(slug, f"qc-{slug}@x.example", PASSWORD, "Quinn Check", "Quality"),
    }
    return shop


def _cost_centres(db: Session, *, split_first: bool = False) -> None:
    """E248's charge: 60 on 5 Dec to production, 50 on 10 Dec to maintenance, 100 on 15 Dec to production. With
    `split_first` the first request line is split 30/30 between the two cost centres (A9's own split)."""
    rows = (
        [("PR-1", 1, "CC-PRD", "30", "1140.00"), ("PR-1", 2, "CC-MNT", "30", "1140.00")]
        if split_first
        else [("PR-1", 1, "CC-PRD", "60", "2280.00")]
    ) + [("PR-2", 1, "CC-MNT", "50", "1900.00"), ("PR-3", 1, "CC-PRD", "100", "3800.00")]
    for request_no, seq, cost_centre, qty, amount in rows:
        db.execute(
            text(
                "insert into pr_line_allocation (request_no, line_no, seq, cost_centre_code, gl_code, qty, amount) "
                "values (:r, 1, :s, :cc, '5000', :q, :a)"
            ),
            {"r": request_no, "s": seq, "cc": cost_centre, "q": qty, "a": amount},
        )
    db.commit()


def _confirmed(db: Session, *, option: str = "B", send: bool = True, split_first: bool = False) -> str:
    """The worked group confirmed into one order, approved in its band and sent."""
    _freight(db, "1200")
    for no, need, qty in (("PR-1", "2026-12-05", "60"), ("PR-2", "2026-12-10", "50"), ("PR-3", "2026-12-15", "100")):
        _line(db, no, need=need, qty=qty)
    _cost_centres(db, split_first=split_first)
    assert consolidation.suggest(db, TODAY).held == 3
    db.commit()
    pid = int(db.execute(text("select id from consolidation_proposal")).scalar_one())
    buyer = db.info["logins"]["buyer"]
    consolidation.confirm(db, _actor(db, buyer), pid, option, None)
    po_no = str(db.execute(text("select no from po")).scalar_one())
    workflow.approve(db, db.info["slug"], po_no, db.info["logins"]["manager"])
    if send:
        dispatch.send_po(db, po_no)
    return po_no


def _actor(db: Session, user_id: int) -> sod.Actor:
    return sod.user(user_id)


def _receive(
    db: Session, po_no: str, qty: str, *, rejected: str | None = None, reason: str | None = None
) -> goods.Posted:
    return goods.post_receipt(
        db,
        po_no,
        [LineIn(1, D(qty), None if rejected is None else D(rejected), reason)],
        Header(challan="DC/1"),
        db.info["logins"]["store"],
        as_of=TODAY,
    )


def _sources(db: Session, po_no: str) -> list[tuple[str, Decimal, Decimal, str]]:
    db.expire_all()
    return [
        (str(r[0]), D(r[1]), D(r[2]), str(r[3]))
        for r in db.execute(
            text(
                "select request_no, qty, received_qty, status from po_line_source "
                "where po_no = :p order by need_by, request_no"
            ),
            {"p": po_no},
        ).all()
    ]


def _budget(db: Session) -> list[tuple[str, str, Decimal]]:
    db.expire_all()
    return [
        (str(r[0]), str(r[1]), D(r[2]))
        for r in db.execute(
            text(
                "select cost_centre_code, request_no, sum(amount) from budget_actual where source = 'receipt' "
                "group by 1, 2 order by 1, 2"
            )
        ).all()
    ]


def _budget_total(db: Session) -> Decimal:
    db.expire_all()
    return D(
        db.execute(text("select coalesce(sum(amount), 0) from budget_actual where source = 'receipt'")).scalar_one()
    )


def _stock(db: Session, gr_no: str) -> tuple[int, Decimal]:
    db.expire_all()
    row = db.execute(
        text("select count(*), coalesce(sum(qty), 0) from stock_movement where ref_doc = :g and type = 'receipt'"),
        {"g": gr_no},
    ).one()
    return int(row[0]), D(row[1])


# ---- 6.2: a receipt, its sources and its budget ------------------------------------------------


def test_110_of_210_fills_earliest_need_first_and_the_budget_follows_each_source(store: Session) -> None:
    po_no = _confirmed(store)

    first = _receive(store, po_no, "110")

    assert _sources(store, po_no) == [
        ("PR-1", D("60"), D("60"), "received"),
        ("PR-2", D("50"), D("50"), "received"),
        ("PR-3", D("100"), D("0"), "open"),
    ]
    assert _budget(store) == [
        ("CC-MNT", "PR-2", D("1805.00")),  # 50 x 36.10
        ("CC-PRD", "PR-1", D("2166.00")),  # 60 x 36.10
    ]
    # the stock is the item at the place, posted once, whatever the line serves
    assert _stock(store, first.no) == (1, D("110"))
    assert store.execute(text("select received_qty, status from po_line where line_no = 1")).one() == (
        D("110"),
        "part_received",
    )

    second = _receive(store, po_no, "100")

    assert _sources(store, po_no) == [
        ("PR-1", D("60"), D("60"), "received"),
        ("PR-2", D("50"), D("50"), "received"),
        ("PR-3", D("100"), D("100"), "received"),
    ]
    assert _budget(store) == [
        ("CC-MNT", "PR-2", D("1805.00")),
        ("CC-PRD", "PR-1", D("2166.00")),
        ("CC-PRD", "PR-3", D("3610.00")),  # 70 + 30 x 36.10 on the second receipt: 160 units at CC-PRD in all
    ]
    assert _stock(store, second.no) == (1, D("100"))
    assert store.execute(text("select sum(amount) from budget_actual where source = 'receipt'")).scalar_one() == D(
        "7581.00"
    )  # the accepted value, to the paisa
    assert store.execute(
        text("select sum(received_qty), sum(qty) from po_line_source where po_no = :p"), {"p": po_no}
    ).one() == (D("210"), D("210"))


def test_a_source_split_between_cost_centres_is_charged_by_its_own_parts(store: Session) -> None:
    """A9's split on one request line: 60 units of PR-1 carried as 30 + 30. The receipt gives that source only its own
    parts, and the other sources their own cost centres — never one part's centre for everybody."""
    po_no = _confirmed(store, split_first=True)

    _receive(store, po_no, "110")

    assert _sources(store, po_no) == [
        ("PR-1", D("60"), D("60"), "received"),
        ("PR-2", D("50"), D("50"), "received"),
        ("PR-3", D("100"), D("0"), "open"),
    ]
    assert _budget(store) == [
        ("CC-MNT", "PR-1", D("1083.00")),  # 30 x 36.10
        ("CC-MNT", "PR-2", D("1805.00")),  # 50 x 36.10
        ("CC-PRD", "PR-1", D("1083.00")),  # the other 30
    ]
    assert _budget_total(store) == D("3971.00")  # 110 x 36.10


def test_a_rejection_at_inspection_comes_off_the_latest_need_first(store: Session) -> None:
    store.execute(text("update item set inspection_required = true where code = 'A'"))
    store.commit()
    po_no = _confirmed(store)

    posted = _receive(store, po_no, "210")
    assert posted.pending_inspection == [1]
    assert _sources(store, po_no) == [
        ("PR-1", D("60"), D("0"), "open"),
        ("PR-2", D("50"), D("0"), "open"),
        ("PR-3", D("100"), D("0"), "open"),
    ]

    goods.inspect(
        store,
        posted.no,
        [Decision(1, D("190"), D("20"), "twenty cracked")],
        store.info["logins"]["qc"],
        as_of=TODAY,
    )

    # accepted fills earliest need first, so the rejection is the least urgent request's
    assert _sources(store, po_no) == [
        ("PR-1", D("60"), D("60"), "received"),
        ("PR-2", D("50"), D("50"), "received"),
        ("PR-3", D("100"), D("80"), "part_received"),
    ]
    assert _budget(store) == [
        ("CC-MNT", "PR-2", D("1805.00")),
        ("CC-PRD", "PR-1", D("2166.00")),
        ("CC-PRD", "PR-3", D("2888.00")),  # 80 x 36.10
    ]
    assert store.execute(text("select sum(amount) from budget_actual where source = 'receipt'")).scalar_one() == D(
        "6859.00"
    )  # 190 x 36.10


def test_a_counted_return_is_taken_back_latest_need_first(store: Session) -> None:
    po_no = _confirmed(store)
    _receive(store, po_no, "210")
    line = dict(store.execute(text("select * from po_line where line_no = 1")).mappings().one())
    po = dict(store.execute(text("select * from po where no = :n"), {"n": po_no}).mappings().one())

    goods.uncount(store, po, line, D("20"), TODAY, source="return", gr_no=None, actor=audit.SYSTEM)

    assert _sources(store, po_no) == [
        ("PR-1", D("60"), D("60"), "received"),
        ("PR-2", D("50"), D("50"), "received"),
        ("PR-3", D("100"), D("80"), "part_received"),
    ]
    back = [
        (str(r[0]), D(r[1]))
        for r in store.execute(
            text("select request_no, sum(amount) from budget_actual where source = 'return' group by 1 order by 1")
        ).all()
    ]
    assert back == [("PR-3", D("-722.00"))]  # 20 x 36.10, off the latest need's cost centre


def test_a_payment_splits_a_not_stocked_line_by_its_sources(store: Session) -> None:
    po_no = _confirmed(store, send=False)
    store.execute(text("update item set stocked = false where code = 'A'"))
    store.execute(
        text(
            "insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, received_on, "
            "taxable, total, kind) values ('INV-1', 'S1', 'SI-1', 'K1', :d, '2026-27', :d, 7581.00, 8781.00, 'po')"
        ),
        {"d": TODAY},
    )
    store.execute(
        text(
            "insert into invoice_line (invoice_no, line_no, po_no, po_line_no, qty, unit_price, taxable, gst_rate) "
            "values ('INV-1', 1, :p, 1, 210, 36.10, 7581.00, 18)"
        ),
        {"p": po_no},
    )
    store.commit()

    rows = budget_ledger.post_payment(store, "INV-1", audit.SYSTEM, TODAY)

    assert [(r["request_no"], r["cost_centre_code"], D(r["amount"])) for r in rows] == [
        ("PR-1", "CC-PRD", D("2166.00")),
        ("PR-2", "CC-MNT", D("1805.00")),
        ("PR-3", "CC-PRD", D("3610.00")),
    ]
    assert sum((D(r["amount"]) for r in rows), D(0)) == D("7581.00")


# ---- 6.4: a cancelled source waits for its revision ---------------------------------------------


def test_a_cancelled_source_changes_nothing_until_the_proposal_is_approved(store: Session) -> None:
    po_no = _confirmed(store)
    before = dict(store.execute(text("select * from po where no = :n"), {"n": po_no}).mappings().one())

    # the ERP's demand change cuts PR-3 to nothing: its request shows the cut, the order does not move yet
    combining.reduce(store, audit.SYSTEM, "PR-3", 1, "the production order was cancelled")
    store.commit()
    applier = demand_changes.Applier(store, store.info["slug"], audit.SYSTEM, import_id=0)
    applier.cuts = [reservation.Cut("PR-3", 1, "MR-9", "A", D("100"), D("100"), D("0"))]
    applier.finish()

    after = dict(store.execute(text("select * from po where no = :n"), {"n": po_no}).mappings().one())
    assert (after["version"], after["total"]) == (before["version"], before["total"])  # the order has not moved
    assert store.execute(text("select qty from po_line where line_no = 1")).scalar_one() == D("210")
    assert store.execute(text("select status from request_line where request_no = 'PR-3'")).scalar_one() == "cancelled"
    assert _sources(store, po_no) == [
        ("PR-1", D("60"), D("0"), "open"),
        ("PR-2", D("50"), D("0"), "open"),
        ("PR-3", D("100"), D("0"), "cancelled"),
    ]
    pid, action, payload = store.execute(
        text("select id, action, payload from proposal where status = 'pending'")
    ).one()
    assert action == "po.reduce_source" and D(payload["qty"]) == D("100")

    # the band approves the reduction: the line is revised through the one revision path; a cut is not a material
    # change (Q19), so the approval the band gave through the proposal carries and the supplier answers the new version
    proposals.approve(store, int(pid), store.info["logins"]["manager"])

    revised = dict(store.execute(text("select * from po where no = :n"), {"n": po_no}).mappings().one())
    assert (revised["version"], revised["status"]) == (int(before["version"]) + 1, "sent")
    assert revised["total"] < before["total"]
    assert store.execute(text("select qty from po_line where line_no = 1")).scalar_one() == D("110")
    assert store.execute(
        text("select request_no, received_qty, status from po_line_source where request_no = 'PR-3'")
    ).one() == (
        "PR-3",
        D("0"),
        "cancelled",
    )
    revision = store.execute(text("select changes, reapproval from po_revision order by version desc limit 1")).one()
    assert revision[1] is False and revision[0][0]["qty"] == {"from": "210.0000", "to": "110.0000"}
    assert (
        store.execute(text("select max(version) from po_version where po_no = :n"), {"n": po_no}).scalar_one()
        == int(before["version"]) + 1
    )


def test_a_source_that_has_all_arrived_closes_instead_of_a_revision(store: Session) -> None:
    po_no = _confirmed(store)
    _receive(store, po_no, "60")  # PR-1 is in full

    assert po_sources.request_line_cancelled(store, "PR-1", 1, "the store covered it") == [
        {"po_no": po_no, "line": 1, "action": "closed"}
    ]
    store.commit()

    assert store.execute(text("select status from po_line_source where request_no = 'PR-1'")).scalar_one() == "closed"
    assert store.execute(text("select count(*) from proposal where action = 'po.reduce_source'")).scalar_one() == 0
    assert store.execute(text("select qty from po_line where line_no = 1")).scalar_one() == D("210")


# ---- 6.3: pegging is per source -----------------------------------------------------------------


def test_mrp_counts_only_the_source_no_material_request_relies_on(store: Session) -> None:
    """One consolidated line, one source bought for an MRP material request and one bought by hand: the MRP run counts
    the manual source alone, and never the pegged one twice."""
    _freight(store, "1200")
    _line(store, "PR-M", need="2026-12-15", qty="60")  # pegged to the material request
    _line(store, "PR-X", need="2026-12-15", qty="50")  # bought by hand
    mr_line = store.execute(
        text(
            "insert into material_request (no, order_no, product_code, location_code, need_by, status, source_kind) "
            "values ('MR-1', 'MO-1', 'PUMP', 'WH-BLR', :d, 'open', 'mrp') returning no"
        ),
        {"d": TODAY},
    ).scalar_one()
    imp = store.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected) values ('t', '{}', 1, 0, 0) "
            "returning id"
        )
    ).scalar_one()
    requirement = store.execute(
        text(
            "insert into material_requirement (source_kind, source_doc_no, line_key, item_code, qty, unit, base_qty, "
            "need_by, location_code, import_id) values ('production_order', 'MO-1', 'A', 'A', 60, 'NOS', 60, :d, "
            "'WH-BLR', :i) returning id"
        ),
        {"d": TODAY, "i": imp},
    ).scalar_one()
    line_id = store.execute(
        text(
            "insert into material_request_line (mr_no, line_no, requirement_id, item_code, location_code, uom, "
            "need_qty, need_by) values (:m, 1, :q, 'A', 'WH-BLR', 'NOS', 60, :d) returning id"
        ),
        {"m": mr_line, "q": requirement, "d": TODAY},
    ).scalar_one()
    store.execute(
        text(
            "insert into material_request_buy (mr_line_id, request_no, request_line_no, qty) values (:l, 'PR-M', 1, 60)"
        ),
        {"l": line_id},
    )
    store.commit()
    assert consolidation.suggest(store, TODAY).held == 2
    store.commit()
    pid = int(store.execute(text("select id from consolidation_proposal")).scalar_one())
    consolidation.confirm(store, _actor(store, store.info["logins"]["buyer"]), pid, "B", None)
    po_no = str(store.execute(text("select no from po")).scalar_one())
    assert store.execute(text("select count(*) from po_line")).scalar_one() == 1
    assert [
        (str(r[0]), D(r[1])) for r in store.execute(text("select request_no, qty from po_line_source order by 1")).all()
    ] == [("PR-M", D("60")), ("PR-X", D("50"))]

    # the supplier has promised it: the order is incoming supply
    store.execute(text("update po set status = 'acknowledged' where no = :n"), {"n": po_no})
    store.execute(text("update po_line set promised_date = :d where po_no = :n"), {"d": business_today(), "n": po_no})
    store.commit()

    incoming = [part for part in mrp._supply(store, "WH-BLR", business_today()) if part.item == "A"]  # noqa: SLF001

    # the manual source counts; the pegged one is spoken for by MR-1 and is not counted a second time
    assert [(part.qty, part.ref) for part in incoming] == [(D("50.0000"), "order A")]
