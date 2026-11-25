"""Batch (lot) control, FEFO and quality release (WP15): an item flag, the batch a receipt makes with its dates, a need
covered by the first batch to expire, the store check leaving out batches that cannot serve its need, and a release by a
person other than the receiver, with the certificate its category requires.

The arithmetic is pure (`formulas.stock`); the rest is the receipt and inspection (block 9's rules unchanged), the issue,
and the store check on the main demo company.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_material_requests import Apex, _orders, _set_stock, apex, company  # noqa: F401 - fixtures
from test_orders import _logins, shop  # noqa: F401 - fixtures
from test_receiving import _sent, store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import stock as rules
from p2p.formulas.stock import Lot
from p2p.platform import files
from p2p.platform.sod import user
from p2p.receiving import batches, goods
from p2p.receiving.goods import Decision, Header, LineIn, ReceiptError
from p2p.receiving.stock import StockError, post_issue
from p2p.requests import material, stock_check

D = Decimal
TODAY = date(2026, 11, 6)  # a Friday


# ---- the arithmetic: which batch a need may take -------------------------------------------------


def test_a_need_is_covered_by_the_batch_that_expires_first_then_by_the_one_that_came_first() -> None:
    lots = [Lot(1, D(5), date(2027, 6, 1), date(2026, 1, 1)), Lot(2, D(5), date(2027, 1, 1), date(2026, 5, 1))]

    picks, short = rules.fefo(lots, D("7"), need_by=TODAY, today=TODAY)

    assert [(p.lot_id, p.qty) for p in picks] == [(2, D(5)), (1, D(2))]
    assert short == 0


def test_a_batch_with_no_expiry_is_used_last_because_it_can_be_used_at_any_time() -> None:
    lots = [Lot(None, D(4), None), Lot(3, D(4), date(2027, 3, 1))]

    picks, _ = rules.fefo(lots, D("6"), need_by=TODAY, today=TODAY)

    assert [(p.lot_id, p.qty) for p in picks] == [(3, D(4)), (None, D(2))]


def test_the_batches_that_are_too_old_or_too_short_lived_are_named_and_left_out() -> None:
    lots = [
        Lot(1, D(6), date(2026, 11, 1)),  # expired before today
        Lot(2, D(4), date(2026, 11, 20)),  # good today, but not on 5 December
        Lot(3, D(3), date(2026, 12, 5)),  # good on the need's last day
        Lot(4, D(2), date(2027, 1, 1)),
    ]

    assert rules.excluded(lots, need_by=date(2026, 12, 5), today=TODAY) == {
        rules.EXPIRED: D(6),
        rules.SHORT_SHELF_LIFE: D(4),
    }
    picks, short = rules.fefo(lots, D("9"), need_by=date(2026, 12, 5), today=TODAY)
    assert [(p.lot_id, p.qty) for p in picks] == [(3, D(3)), (4, D(2))]
    assert short == D(4)


def test_a_batch_is_good_on_its_expiry_day_and_out_the_day_after() -> None:
    lot = Lot(1, D(1), date(2026, 11, 6))

    assert rules.lot_fit(lot, need_by=TODAY, today=TODAY) is None
    assert rules.lot_fit(lot, need_by=date(2026, 11, 7), today=TODAY) == rules.SHORT_SHELF_LIFE
    assert rules.lot_fit(lot, need_by=TODAY, today=date(2026, 11, 7)) == rules.EXPIRED


# ---- the receipt makes the batch, the inspection releases it -------------------------------------


def _batch_receive(
    shop: Session,
    po_no: str,
    qty: str,
    batch: str | None,
    expiry: str | None,
    mfg: str | None = "2026-01-01",
    user_id: int = 1,
) -> goods.Posted:
    return goods.post_receipt(
        shop,
        po_no,
        [
            LineIn(
                1,
                D(qty),
                batch_no=batch,
                mfg_date=date.fromisoformat(mfg) if mfg else None,
                expiry_date=date.fromisoformat(expiry) if expiry else None,
            )
        ],
        Header(challan="DC/1"),
        user_id,
        as_of=TODAY,
    )


def _lot(shop: Session, gr_no: str) -> dict:  # type: ignore[type-arg]
    shop.expire_all()
    return dict(shop.execute(text("select * from stock_lot where gr_no = :g"), {"g": gr_no}).mappings().one())


def test_an_item_kept_by_batch_needs_its_batch_and_its_expiry_and_an_item_that_is_not_may_not_carry_one(
    store: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _sent(store)
    store.execute(text("update item set batch_controlled = true where code = 'A'"))
    store.commit()

    with pytest.raises(ReceiptError, match="kept by batch"):
        _batch_receive(store, po_no, "5", batch=None, expiry="2027-01-31")
    with pytest.raises(ReceiptError, match="needs its expiry date"):
        _batch_receive(store, po_no, "5", batch="B-1", expiry=None)
    with pytest.raises(ReceiptError, match="expires before it was made"):
        _batch_receive(store, po_no, "5", batch="B-1", expiry="2026-01-01", mfg="2026-02-01")
    assert store.execute(text("select count(*) from goods_receipt")).scalar_one() == 0
    assert store.execute(text("select count(*) from stock_lot")).scalar_one() == 0

    store.execute(text("update item set batch_controlled = false where code = 'A'"))
    store.commit()
    with pytest.raises(ReceiptError, match="not kept by batch"):
        _batch_receive(store, po_no, "5", batch="B-1", expiry="2027-01-31")
    assert store.execute(text("select count(*) from goods_receipt")).scalar_one() == 0


def test_the_receipt_makes_the_batch_with_its_dates_and_the_goods_are_usable_at_once_when_no_inspection_is_needed(
    store: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _sent(store)
    store.execute(text("update item set batch_controlled = true where code = 'A'"))
    store.commit()

    done = _batch_receive(store, po_no, "5", "B-1", "2027-01-31", mfg="2026-02-01")

    lot = _lot(store, done.no)
    assert (lot["batch_no"], lot["mfg_date"], lot["expiry_date"], lot["status"]) == (
        "B-1",
        date(2026, 2, 1),
        date(2027, 1, 31),
        "received",
    )
    line = store.execute(text("select batch_no, expiry_date, lot_id from gr_line")).one()
    assert (line[0], line[1], line[2]) == ("B-1", date(2027, 1, 31), lot["id"])
    assert store.execute(text("select lot_id from stock_movement where type = 'receipt'")).scalar_one() == lot["id"]
    assert store.execute(text("select on_hand from stock_batch_level")).scalar_one() == D(5)


def test_the_inspection_releases_the_batch_and_the_person_who_received_it_cannot(
    store: Session, outbox: Outbox
) -> None:  # noqa: F811
    logins = _logins(store)
    store.execute(text("update item set batch_controlled = true, inspection_required = true where code = 'A'"))
    store.commit()
    po_no, _ = _sent(store, logins=logins)

    done = _batch_receive(store, po_no, "10", "B-7", "2027-03-31", user_id=logins["keeper"])
    lot = _lot(store, done.no)
    assert lot["status"] == "quarantine" and lot["released_by"] is None
    with pytest.raises(ReceiptError, match="cannot also inspect"):
        goods.inspect(store, done.no, [Decision(1, D("10"), D("0"))], logins["keeper"], as_of=TODAY)

    goods.inspect(store, done.no, [Decision(1, D("10"), D("0"))], logins["director"], as_of=TODAY)

    lot = _lot(store, done.no)
    assert (lot["status"], lot["released_by"]) == ("released", "U1")
    assert lot["released_at"] is not None
    # the units that were accepted carry the batch into usable stock, and the batch's own count agrees
    assert store.execute(
        text("select on_hand from stock_batch_level where lot_id = :l"), {"l": lot["id"]}
    ).scalar_one() == D(10)
    assert store.execute(text("select count(*) from audit_event where action = 'stock.lot_release'")).scalar_one() == 1


def test_a_category_that_requires_a_certificate_is_released_only_once_a_second_person_has_verified_it(
    store: Session, outbox: Outbox
) -> None:  # noqa: F811
    logins = _logins(store)
    store.execute(text("update item set batch_controlled = true, inspection_required = true where code = 'A'"))
    store.execute(text("update item_category set certificate_required = true where code = 'C1'"))
    store.commit()
    po_no, _ = _sent(store, logins=logins)
    done = _batch_receive(store, po_no, "10", "B-9", "2027-03-31", user_id=logins["keeper"])
    lot = _lot(store, done.no)

    with pytest.raises(ReceiptError, match="certificate"):
        goods.inspect(store, done.no, [Decision(1, D("10"), D("0"))], logins["director"], as_of=TODAY)
    assert _lot(store, done.no)["status"] == "quarantine"

    stored = files.save_file(
        store,
        store.info["slug"],
        b"%PDF-1.4 certificate",
        filename="coa.pdf",
        content_type="application/pdf",
        doc_type="lot_certificate",
        uploaded_by=logins["keeper"],
    )
    batches.attach_certificate(store, logins["keeper"], int(lot["id"]), document_id=stored.id, number="COA-9")
    with pytest.raises(batches.BatchError, match="cannot verify"):
        batches.verify_certificate(store, logins["keeper"], int(lot["id"]))
    batches.verify_certificate(store, logins["director"], int(lot["id"]))

    goods.inspect(store, done.no, [Decision(1, D("10"), D("0"))], logins["director"], as_of=TODAY)
    released = _lot(store, done.no)
    assert (released["status"], released["certificate_no"], released["certificate_verified_by"]) == (
        "released",
        "COA-9",
        "U1",
    )


def test_an_issue_takes_the_earliest_expiry_first_and_never_a_batch_that_has_expired(
    store: Session, outbox: Outbox
) -> None:  # noqa: F811
    logins = _logins(store)
    store.execute(text("update item set batch_controlled = true where code = 'A'"))
    store.commit()
    po_no, _ = _sent(store, qty="30", logins=logins)
    soon = _batch_receive(store, po_no, "10", "SOON", "2027-01-31", user_id=1)
    late = _batch_receive(store, po_no, "10", "LATE", "2027-12-31", user_id=1)
    old = _batch_receive(store, po_no, "10", "OLD", "2026-10-31", user_id=1)

    post_issue(store, 1, "A", "WH-BLR", D(12), today=TODAY)

    store.expire_all()
    used = {
        (r[0], D(r[1]))
        for r in store.execute(text("select lot_id, sum(qty) from stock_movement where type = 'issue' group by lot_id"))
    }
    assert used == {(int(_lot(store, soon.no)["id"]), D(10)), (int(_lot(store, late.no)["id"]), D(2))}
    # what is left of the expired batch is on the shelf but is not good for anything: an issue cannot reach it
    with pytest.raises(StockError, match="expired"):
        post_issue(store, 1, "A", "WH-BLR", D(16), today=TODAY)
    assert store.execute(
        text("select on_hand from stock_batch_level where lot_id = :l"), {"l": int(_lot(store, old.no)["id"])}
    ).scalar_one() == D(10)


# ---- the store check leaves out what cannot serve the need ---------------------------------------


def _lots(apex: Apex, item: str, lots: list[tuple[str, str, str]]) -> None:
    """Stock of one item at the plant as these batches, each a receipt of its own: (batch, qty, expiry)."""
    for batch, qty, expiry in lots:
        lot_id = apex.db.execute(
            text(
                "insert into stock_lot (item_code, location_code, batch_no, mfg_date, expiry_date, status) "
                "values (:i, 'PLT-CKN', :b, '2026-01-01', :e, 'received') returning id"
            ),
            {"i": item, "b": batch, "e": expiry},
        ).scalar_one()
        apex.db.execute(
            text(
                "insert into stock_movement (id, item_code, location_code, date, type, qty, unit_cost, ref_doc, source, "
                "quality, lot_id) values (:id, :i, 'PLT-CKN', :d, 'receipt', :q, 10, :b, 'platform', 'usable', :lot)"
            ),
            {"id": f"SM-{batch}", "i": item, "d": "2026-11-01", "q": D(qty), "b": batch, "lot": lot_id},
        )
    apex.db.commit()


def test_the_store_check_leaves_out_the_batches_that_cannot_serve_the_need_and_says_why_on_the_line(
    apex: Apex,
) -> None:  # noqa: F811
    _set_stock(apex, "RM-03", "0")
    _lots(
        apex, "RM-03", [("B-SOON", "20", "2026-11-15"), ("B-LONG", "30", "2027-06-30"), ("B-OLD", "10", "2026-11-01")]
    )
    apex.db.execute(text("update item set batch_controlled = true where code = 'RM-03'"))
    apex.db.commit()
    _orders(apex, {"MO-1": ("2026-12-05", [("RM-03", "50")])})

    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    (check,) = stock_check.pending(apex.db)
    line = next(ln for ln in check["lines"] if ln["item_code"] == "RM-03")

    # only the batch that lasts to 5 December may be set aside; the arithmetic beside it is the same as before
    assert D(line["from_stock"]) == D(30)
    assert D(line["uncovered"]) == D(20)
    assert D(line["usable"]) == D(60)
    assert D(line["excluded_qty"]) == D(30)
    assert line["excluded_reason"] == "10 expired, 20 with too short a shelf life"
    assert apex.db.execute(text("select sum(reserved_qty) from material_request_line")).scalar() == 0

    done = stock_check.confirm(apex.db, user(apex.uid("store")), _check_id(apex, str(check["no"])), tenant=apex.slug)
    assert D(done["set_aside"]["RM-03"]) == D(30)
    assert D(apex.db.execute(text("select reserved_qty from material_request_line")).scalar_one()) == D(30)
    bought = apex.db.execute(text("select qty from request_line where item_code = 'RM-03'")).scalar()
    assert D(bought) == D(20)


def _check_id(apex: Apex, no: str) -> int:
    return int(apex.db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())


def test_stock_that_expires_before_a_line_is_needed_is_not_set_aside_for_it_although_a_later_line_takes_it(
    apex: Apex,
) -> None:  # noqa: F811
    _set_stock(apex, "RM-03", "0")
    _lots(apex, "RM-03", [("B-NOV", "40", "2026-11-20")])
    apex.db.execute(text("update item set batch_controlled = true where code = 'RM-03'"))
    apex.db.commit()
    _orders(
        apex,
        {
            "MO-1": ("2026-11-15", [("RM-03", "25")]),  # before the batch expires: it may take it
            "MO-2": ("2027-03-01", [("RM-03", "25")]),  # after: it may not
        },
    )

    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    checks = stock_check.pending(apex.db)
    lines = {check["order_no"]: {ln["item_code"]: ln for ln in check["lines"]} for check in checks}

    first = lines["MO-1"]["RM-03"]
    second = lines["MO-2"]["RM-03"]
    assert D(first["from_stock"]) == D(25)
    assert D(second["from_stock"]) == D(0)
    assert D(second["excluded_qty"]) == D(40)
    assert second["excluded_reason"] == "40 with too short a shelf life"
