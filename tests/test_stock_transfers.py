"""Internal stock transfers: both ledger entries commit together and keep the batch evidence."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_batches import _batch_receive, _lot
from test_orders import _logins, shop  # noqa: F401 - fixture
from test_receiving import _receive, _sent, store  # noqa: F401 - fixture
from test_replenishment import _production_demand
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_stock import _tenant

from p2p.main import app
from p2p.platform import files, proposals, tenants, users
from p2p.platform.tokens import create_access_token
from p2p.receiving import batches, goods, quality, reversal, stock, transfers
from p2p.receiving.goods import Decision

D = Decimal
TODAY = date(2026, 11, 6)
PASSWORD = "correct horse battery"
client = TestClient(app)


@pytest.fixture
def transfer_shop(control_db: str) -> Iterator[tuple[str, Session, int]]:
    slug, session = _tenant()
    try:
        with session:
            uid = users.create_user(slug, f"store@{slug}.example", PASSWORD, "Store keeper", "Store")
            session.execute(text("update item set stocked = true where code = 'A'"))
            _add_destination(session)
            yield slug, session, uid
    finally:
        tenants.drop_tenant(slug)


def _headers(slug: str, uid: int, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


def _balances(session: Session) -> tuple[Decimal, Decimal]:
    return stock.on_hand(session, "A", "WH"), stock.on_hand(session, "A", "COP-TMK")


def test_stock_api_moves_decimal_stock_between_locations_under_one_audit_reference(
    transfer_shop: tuple[str, Session, int],
) -> None:
    slug, session, uid = transfer_shop
    warehouse = _headers(slug, uid, "Store")
    page = client.get("/api/inventory", headers=warehouse)
    assert page.json()["transfer_locations"] == ["COP-TMK", "WH"]
    session.execute(
        text(
            "insert into stock_movement (id, item_code, location_code, date, type, qty, unit_cost) "
            "values ('SOURCE', 'A', 'WH', '2026-01-01', 'receipt', 5, 40)"
        )
    )
    session.commit()

    result = client.post(
        "/api/inventory/transfers",
        json={"item_code": "A", "source": "WH", "destination": "COP-TMK", "qty": "14.2001"},
        headers=warehouse,
    )
    assert result.status_code == 201, result.text
    ref = result.json()["reference"]
    assert _balances(session) == (D("90.7999"), D("14.2001"))
    posted = session.execute(
        text(
            "select type, location_code, qty, unit_cost, quality from stock_movement where ref_doc = :r order by type"
        ),
        {"r": ref},
    ).all()
    assert posted == [
        ("transfer_in", "COP-TMK", D("14.2001"), D("40"), "usable"),
        ("transfer_out", "WH", D("14.2001"), D("40"), "usable"),
    ]
    event = session.execute(
        text("select actor_id, after from audit_event where action = 'stock.transfer' and entity_id = :r"), {"r": ref}
    ).one()
    assert (str(event.actor_id), event.after) == (str(uid), result.json())


def test_a_role_at_only_one_end_cannot_transfer_stock(transfer_shop: tuple[str, Session, int]) -> None:
    slug, session, uid = transfer_shop
    session.execute(text("update user_role set scope_location = 'WH' where user_id = :id"), {"id": uid})
    session.commit()
    requester = users.create_user(slug, f"requester@{slug}.example", PASSWORD, "Requester", "Requester")
    body = {"item_code": "A", "source": "WH", "destination": "COP-TMK", "qty": "2"}

    warehouse = _headers(slug, uid, "Store")
    assert client.get("/api/inventory", headers=warehouse).json()["transfer_locations"] == ["WH"]
    denied = client.post("/api/inventory/transfers", json=body, headers=warehouse)
    assert denied.status_code == 403 and "COP-TMK" in denied.json()["detail"]
    assert (
        client.post("/api/inventory/transfers", json=body, headers=_headers(slug, requester, "Requester")).status_code
        == 403
    )
    assert _balances(session) == (D(100), D(0))


def test_no_invalid_or_unpaired_transfer_changes_the_ledger(
    transfer_shop: tuple[str, Session, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, session, uid = transfer_shop
    for destination, qty, error in (
        ("WH", "1", "two different"),
        ("MISSING", "1", "not a stock location"),
        ("COP-TMK", "0.00001", "four decimal places"),
        ("COP-TMK", "90.0001", "only 90"),
    ):
        with pytest.raises(stock.StockError, match=error):
            transfers.post(session, uid, "A", "WH", destination, D(qty), today=TODAY)

    post = stock.post_movement

    def refuse_inbound(*args, **kwargs):
        if args[1] == "transfer_in":
            raise RuntimeError("inbound write failed")
        return post(*args, **kwargs)

    monkeypatch.setattr(stock, "post_movement", refuse_inbound)
    with pytest.raises(RuntimeError, match="inbound write failed"):
        transfers.post(session, uid, "A", "WH", "COP-TMK", D(2), today=TODAY)
    assert _balances(session) == (D(100), D(0))
    assert session.execute(text("select count(*) from stock_movement")).scalar_one() == 0
    assert session.execute(text("select count(*) from audit_event where action = 'stock.transfer'")).scalar_one() == 0


def _add_destination(session: Session) -> None:
    session.execute(text("insert into location (code, name, is_stock_location) values ('COP-TMK', 'Tumakuru', true)"))
    session.commit()


def test_concurrent_transfers_do_not_each_spend_the_same_free_stock(
    transfer_shop: tuple[str, Session, int],
) -> None:
    _, session, uid = transfer_shop
    engine = session.get_bind()

    def attempt() -> bool:
        with Session(engine) as worker:
            try:
                transfers.post(worker, uid, "A", "WH", "COP-TMK", D(60), today=TODAY)
            except stock.StockError as exc:
                assert "only 30" in str(exc)
                return False
            return True

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.submit(attempt), workers.submit(attempt)
        assert sorted((first.result(), second.result())) == [False, True]
    assert _balances(session) == (D(40), D(60))


@pytest.mark.parametrize("approved_later", [False, True])
def test_nonbatch_reversal_locks_the_order_before_waiting_for_a_transfer(
    store: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,
    approved_later: bool,  # noqa: F811
) -> None:
    slug = store.info["slug"]
    _add_destination(store)
    po, logins = _sent(store, qty="10")
    receipt = _receive(store, po, "10", user=logins["keeper"]).no
    pid = None
    if approved_later:
        asked = reversal.reverse_receipt(
            store, slug, receipt, logins["keeper"], "Wrong receipt", as_of=TODAY + timedelta(days=14)
        )
        pid = asked["proposal_id"]

    engine = store.get_bind()
    posting, reversing = Event(), Event()
    post, lock = stock.post_movement, stock.lock_place

    def pause_transfer(*args, **kwargs):
        if args[1] == "transfer_out":
            posting.set()
            assert reversing.wait(15), "reversal did not request the non-batch stock lock"
        return post(*args, **kwargs)

    def check_order_first(db: Session, item: str, location: str) -> None:
        if db.info.get("reversing"):
            with Session(engine) as other:
                for statement in (
                    "select 1 from po where no = :po for update nowait",
                    "select 1 from po_line where po_no = :po for update nowait",
                ):
                    with pytest.raises(OperationalError) as locked:
                        other.execute(text(statement), {"po": po})
                    assert locked.value.orig.sqlstate == "55P03"
                    other.rollback()
            reversing.set()
        lock(db, item, location)

    def move() -> None:
        with Session(engine) as worker:
            transfers.post(worker, logins["store"], "A", "WH-BLR", "COP-TMK", D(6), today=TODAY)

    monkeypatch.setattr(stock, "post_movement", pause_transfer)
    monkeypatch.setattr(stock, "lock_place", check_order_first)
    with ThreadPoolExecutor(max_workers=1) as workers:
        future = workers.submit(move)
        assert posting.wait(15), "transfer did not reach its ledger write"
        with Session(engine, info={"reversing": True}) as worker:
            if pid is None:
                with pytest.raises(reversal.ReversalError, match="only 4 usable"):
                    reversal.reverse_receipt(worker, slug, receipt, logins["keeper"], "Wrong receipt", as_of=TODAY)
            else:
                proposals.approve(worker, pid, logins["procurement"])
                execution, result = worker.execute(
                    text("select execution, result from proposal where id = :p"), {"p": pid}
                ).one()
                assert execution == "failed" and "only 4 usable" in result["error"]
        future.result()
    assert stock.on_hand(store, "A", "WH-BLR") == D(4)
    assert stock.on_hand(store, "A", "COP-TMK") == D(6)
    assert (
        store.execute(text("select status from goods_receipt where no = :r"), {"r": receipt}).scalar_one() == "posted"
    )


def test_a_transfer_carries_the_lot_inbound_cost_not_a_newer_issue_cost(store: Session, outbox: Outbox) -> None:  # noqa: F811
    _add_destination(store)
    store.execute(text("update item set batch_controlled = true where code = 'A'"))
    store.commit()
    po, logins = _sent(store, price="10")
    receipt = _batch_receive(store, po, "10", "FLOUR", "2027-01-01").no
    store.execute(
        text(
            "insert into stock_movement (id, item_code, location_code, date, type, qty, unit_cost) "
            "values ('RECENT-WAREHOUSE-COST', 'A', 'WH-BLR', '2026-11-07', 'receipt', 5, 30)"
        )
    )
    store.commit()
    next_day = TODAY + timedelta(days=1)
    issue = stock.post_issue(store, logins["store"], "A", "WH-BLR", D(1), today=next_day)
    assert store.execute(text("select lot_id, unit_cost from stock_movement where id = :id"), {"id": issue}).one() == (
        _lot(store, receipt)["id"],
        D(30),
    )

    first = transfers.post(store, logins["store"], "A", "WH-BLR", "COP-TMK", D(6), today=next_day)
    second = transfers.post(store, logins["store"], "A", "COP-TMK", "WH-BLR", D(2), today=next_day)

    costs = (
        store.execute(
            text(
                "select unit_cost from stock_movement where ref_doc in (:first, :second) "
                "and type in ('transfer_in', 'transfer_out')"
            ),
            {"first": first["reference"], "second": second["reference"]},
        )
        .scalars()
        .all()
    )
    assert costs == [D(10)] * 4


def test_reimport_replaces_unused_history_but_keeps_transferred_origins_and_opening(
    transfer_shop: tuple[str, Session, int], tmp_path: Path
) -> None:
    _, session, uid = transfer_shop
    session.execute(text("update item set batch_controlled = true where code = 'A'"))
    session.execute(text("update item set stocked = true where code = 'B'"))
    session.commit()
    history = tmp_path / "history"
    history.mkdir()
    moves = history / "stock_movement.csv"
    lots = history / "stock_lots.csv"
    move_header = "id,item_code,location_code,date,type,qty,unit_cost,cost_centre_code,ref_doc\n"
    lot_header = "id,item_code,location_code,batch_no,mfg_date,expiry_date,qty,state\n"
    moves.write_text(
        move_header + "B-ORIGIN,B,WH,2026-01-01,receipt,8,30,,\nB-OTHER,B,COP-TMK,2026-01-01,receipt,3,40,,\n",
        encoding="utf-8",
    )
    lots.write_text(
        lot_header
        + "A-ORIGIN,A,WH,ORIGINAL,2026-01-01,2026-12-01,10,released\n"
        + "A-OTHER,A,WH,UNUSED,2026-01-01,2027-01-01,4,released\n",
        encoding="utf-8",
    )
    first = stock.import_movements(session, tmp_path)
    assert first.rejected == [] and first.loaded["stock_lots"] == 2
    transfer = transfers.post(session, uid, "A", "WH", "COP-TMK", D(3), today=TODAY)
    transfers.post(session, uid, "B", "WH", "COP-TMK", D(3), today=TODAY)
    pick = transfer["lines"][0]
    opening = session.execute(text("select * from stock_opening")).all()

    moves.write_text(move_header + "B-OTHER,B,COP-TMK,2026-01-01,receipt,4,40,,\n", encoding="utf-8")
    lots.write_text(
        lot_header
        + "A-ORIGIN,A,WH,WRONG,2026-01-01,2026-12-01,1,released\n"
        + "A-OTHER,A,WH,UNUSED,2026-01-01,2027-01-01,6,released\n",
        encoding="utf-8",
    )
    second = stock.import_movements(session, tmp_path)

    assert second.rejected == []
    assert [warning.reason for warning in second.warnings] == [
        "A-ORIGIN-R: kept the original history used by the platform"
    ]
    assert session.execute(text("select * from stock_opening")).all() == opening
    assert session.execute(text("select lot_id, qty from stock_movement where id = 'A-ORIGIN-R'")).one() == (
        pick["source_lot_id"],
        D(10),
    )
    assert session.execute(text("select lot_id, qty from stock_movement where id = 'A-OTHER-R'")).one().qty == D(6)
    (destination,) = batches.lots(session, item="A", location="COP-TMK", open_only=True)
    assert (destination["batch_no"], destination["on_hand"]) == ("ORIGINAL", D(3))
    assert (destination["lot_id"], destination["source_lot_id"], destination["transfer_reference"]) == (
        pick["destination_lot_id"],
        pick["source_lot_id"],
        transfer["reference"],
    )
    assert _balances(session) == (D(113), D(3))
    assert (stock.on_hand(session, "B", "WH"), stock.on_hand(session, "B", "COP-TMK")) == (D(5), D(7))
    assert session.execute(
        text("select after from audit_event where action = 'stock.import' order by id desc limit 1")
    ).scalar_one() == {"rows_loaded": 1, "held_lots": 0, "batches": 1, "rejected": 0}


def test_a_blocked_lot_in_the_stock_history_loads_as_received_with_its_stock_blocked(
    transfer_shop: tuple[str, Session, int], tmp_path: Path
) -> None:
    # given a stock history whose batch failed inspection and is blocked
    _, session, _ = transfer_shop
    session.execute(text("update item set batch_controlled = true where code = 'A'"))
    session.commit()
    history = tmp_path / "history"
    history.mkdir()
    (history / "stock_movement.csv").write_text(
        "id,item_code,location_code,date,type,qty,unit_cost,cost_centre_code,ref_doc\n", encoding="utf-8"
    )
    (history / "stock_lots.csv").write_text(
        "id,item_code,location_code,batch_no,mfg_date,expiry_date,qty,state\n"
        "A-BAD,A,WH,FAILED-01,2026-01-01,,4,blocked\n",
        encoding="utf-8",
    )

    # when it is imported
    report = stock.import_movements(session, tmp_path)

    # then the lot loads (it was never released) and its stock is recorded as blocked, not usable
    assert report.rejected == [] and report.loaded["stock_lots"] == 1
    lot = session.execute(text("select id, status from stock_lot where batch_no = 'FAILED-01'")).one()
    assert lot.status == "received"
    assert session.execute(text("select quality from stock_movement where lot_id = :l"), {"l": lot.id}).scalar_one() == (
        "blocked"
    )


def test_only_unreserved_usable_batches_are_transferred_in_fefo_order(store: Session, outbox: Outbox) -> None:  # noqa: F811
    logins = _logins(store)
    _add_destination(store)
    store.execute(text("update item set batch_controlled = true where code = 'A'"))
    store.commit()
    po_no, _ = _sent(store, qty="40", logins=logins)
    for number, expiry in (("LATE", "2027-07-01"), ("SOON", "2026-11-06"), ("EXPIRED", "2026-11-05")):
        _batch_receive(store, po_no, "10", number, expiry)
    store.execute(text("update item set inspection_required = true where code = 'A'"))
    store.commit()
    _batch_receive(store, po_no, "10", "HELD", "2026-11-10")
    line = _production_demand(store, order="MO-TRANSFER", item="A", need="4")
    store.execute(text("update material_request_line set reserved_qty = 4 where id = :id"), {"id": line})
    store.commit()

    with pytest.raises(stock.StockError, match="only 16"):
        transfers.post(store, logins["store"], "A", "WH-BLR", "COP-TMK", D("16.0001"), today=TODAY)
    result = transfers.post(store, logins["store"], "A", "WH-BLR", "COP-TMK", D(16), today=TODAY)

    assert [(p["batch_no"], p["qty"]) for p in result["lines"]] == [("SOON", "10"), ("LATE", "6")]
    assert stock.on_hand(store, "A", "WH-BLR") == D(14)
    assert stock.reserved(store, "A", "WH-BLR") == D(4)
    assert stock.on_hand(store, "A", "COP-TMK") == D(16)
    held = store.execute(
        text("select qty from stock_quality_level where location_code = 'WH-BLR' and quality = 'quarantine'")
    ).scalar_one()
    assert held == D(10)


def test_a_generic_hold_cannot_hide_a_held_batch_behind_an_unbatched_balance(store: Session, outbox: Outbox) -> None:  # noqa: F811
    logins = _logins(store)
    _add_destination(store)
    store.execute(text("update item set batch_controlled = true where code = 'A'"))
    store.execute(
        text(
            "insert into stock_opening (item_code, location_code, qty, as_of) values ('A', 'WH-BLR', 50, '2026-01-01')"
        )
    )
    store.commit()
    po_no, _ = _sent(store, qty="10", logins=logins)
    _batch_receive(store, po_no, "10", "HOLD-ME", "2027-01-01")
    quality.hold(store, None, logins["store"], "A", "WH-BLR", D(10), "quarantine", "Damaged", today=TODAY)

    assert batches.unbatched(store, "A", "WH-BLR") == D(40)
    with pytest.raises(stock.StockError, match="hold does not identify its batch"):
        transfers.post(store, logins["store"], "A", "WH-BLR", "COP-TMK", D(1), today=TODAY)
    assert stock.on_hand(store, "A", "COP-TMK") == D(0)


def test_transferred_stock_keeps_verified_coa_and_prevents_reversing_the_origin_receipt(
    store: Session, outbox: Outbox
) -> None:  # noqa: F811
    logins = _logins(store)
    _add_destination(store)
    store.execute(text("update item set batch_controlled = true, inspection_required = true where code = 'A'"))
    store.execute(text("update item_category set certificate_required = true where code = 'C1'"))
    store.commit()
    po_no, _ = _sent(store, qty="10", logins=logins)
    gr = _batch_receive(store, po_no, "10", "FLOUR", "2027-03-31", user_id=logins["keeper"]).no
    origin = _lot(store, gr)
    coa = files.save_file(
        store,
        store.info["slug"],
        b"%PDF-1.4 certificate",
        filename="coa.pdf",
        content_type="application/pdf",
        doc_type="lot_certificate",
        uploaded_by=logins["keeper"],
    )
    batches.attach_certificate(store, logins["keeper"], origin["id"], document_id=coa.id, number="COA-FLOUR")
    with pytest.raises(stock.StockError, match="only 0"):
        transfers.post(store, logins["store"], "A", "WH-BLR", "COP-TMK", D(1), today=TODAY)
    batches.verify_certificate(store, logins["director"], origin["id"])
    goods.inspect(store, gr, [Decision(1, D(10), D(0))], logins["director"], as_of=TODAY)

    result = transfers.post(store, logins["store"], "A", "WH-BLR", "COP-TMK", D("2.5"), today=TODAY)

    (moved,) = batches.lots(store, location="COP-TMK", open_only=True)
    assert (moved["source_lot_id"], moved["source_location"], moved["transfer_reference"]) == (
        origin["id"],
        "WH-BLR",
        result["reference"],
    )
    for key in (
        "batch_no",
        "mfg_date",
        "expiry_date",
        "certificate_no",
        "certificate_document_id",
        "certificate_verified_by",
        "certificate_verified_at",
        "released_by",
        "released_at",
    ):
        assert moved[key] == _lot(store, gr)[key]
    assert moved["on_hand"] == D("2.5")
    with pytest.raises(batches.BatchError, match="keeps the certificate"):
        batches.attach_certificate(store, logins["keeper"], moved["lot_id"], document_id=coa.id)
    with pytest.raises(reversal.ReversalError, match="already been transferred"):
        reversal.reverse_receipt(store, store.info["slug"], gr, logins["keeper"], "Wrong receipt", as_of=TODAY)
