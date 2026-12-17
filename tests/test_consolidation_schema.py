"""Consolidation at sourcing (WP10, A11.1): the schema a later step builds on, and the history it keeps.

The tables are 0257-0259: the versioned rule and the freight lane, the proposal and the lines it holds, and
`po_line_source` — one row per request line an order line serves — which the existing order lines are backfilled from.
Migration 0260 makes A9's derived request stage read those sources, including a consolidated line with no request of its
own. The tests here prove the migration goes down and up again, that the backfill gives every historical order line exactly
one source and adds nothing when it runs a second time, that a request line cannot be ordered twice (the guarantee the
dropped `po_line` index carried), and that `po_request` shows every request a purchase order serves.
"""

import importlib
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from p2p.platform import routing, tenants

HEAD = "0260"
BEFORE = "0254"
BACKFILL = importlib.import_module("p2p.platform.migrations.tenant.versions.0259_po_line_sources").BACKFILL


@pytest.fixture
def company(control_db: str) -> Iterator[str]:
    """A company database at the head of the migrations, dropped afterwards."""
    slug = "cs" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        yield slug
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


@contextmanager
def _db(slug: str) -> Iterator[Session]:
    """A session as the app's own login: a plain reader must be able to see what these migrations make."""
    with Session(routing.engine_for(slug)) as session:
        yield session


def _migrate(slug: str, revision: str) -> None:
    engine = tenants.owner_engine(slug)
    try:
        config = tenants._config("tenant", engine.url.render_as_string(hide_password=False))
        command.downgrade(config, revision)
    finally:
        engine.dispose()


def _upgrade(slug: str) -> None:
    assert tenants.migrate_tenant(slug).ok


def _historic(db: Session, *, split: bool = False) -> None:
    """One order of one request line as an earlier revision left it: the masters, the request, the order and its line."""
    db.execute(text("insert into location (code, name) values ('L1', 'Chakan')"))
    db.execute(text("insert into supplier (code, legal_name) values ('SUP-1', 'One Ltd')"))
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status) values ('PR-1', 'L1', 'goods', 'form', 'approved')"
        )
    )
    db.execute(
        text(
            "insert into request_line (request_no, line_no, free_text, qty, need_by, cost_centre_code, gl_code, status) "
            "values ('PR-1', 1, 'casting', 10, :nb, 'CC-PRD', '5100', 'ordered')"
        ),
        {"nb": date(2026, 12, 5)},
    )
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status) values ('PO-1', 'SUP-1', 'L1', 'part_received')"
        )
    )
    parts = [(10, 4, "price_list"), (2, 1, "QT-9")] if split else [(10, 4, "price_list")]
    for line_no, (qty, received, ref) in enumerate(parts, start=1):
        db.execute(
            text(
                "insert into po_line (po_no, line_no, request_no, request_line_no, description, qty, unit_price, "
                "gst_rate, taxable, need_by, received_qty, invoiced_qty, gl_code, source, source_ref, status) values "
                "('PO-1', :l, 'PR-1', 1, 'casting', :q, '100.00', 18, :tx, :nb, :rq, 0, '5100', 'direct', :ref, "
                "'part_received')"
            ),
            {
                "l": line_no,
                "q": qty,
                "tx": qty * 100,
                "nb": date(2026, 12, 5),
                "rq": received,
                "ref": ref,
            },
        )
    db.commit()


# ---- the rule, the lane and the two physical facts ---------------------------------------------


def test_the_company_rule_is_one_row_of_the_designs_defaults(company: str) -> None:
    with _db(company) as db:
        rows = db.execute(
            text(
                "select version, window_days, group_days, ordering_cost_per_po, holding_cost_pct_pa, min_saving_inr, "
                "manager_above_saving, expiry_working_days, effective_from from consolidation_rule"
            )
        ).all()
    assert len(rows) == 1
    version, window, group, ordering, holding, saving, manager, expiry, since = rows[0]
    assert (version, window, group, expiry) == (1, 21, 5, 2)
    assert (Decimal(ordering), Decimal(holding), Decimal(saving)) == (
        Decimal("500.00"),
        Decimal("18.0000"),
        Decimal("0.00"),
    )
    assert manager is None  # NULL: the buyer confirms alone (Q-a), switched on by data, not code
    assert since == date(2000, 1, 1)


def test_a_freight_lane_can_say_the_freight_is_unknown(company: str) -> None:
    with _db(company) as db:
        db.execute(text("insert into supplier (code, legal_name) values ('SUP-1', 'One Ltd')"))
        db.execute(text("insert into location (code, name) values ('L1', 'Chakan')"))
        db.execute(text("insert into region (code, name) values ('WEST', 'West')"))
        # NULL per delivery is a row too: the freight is known to be unknown, which is not the same as no row
        db.execute(
            text(
                "insert into freight_rate (supplier_code, location_code, per_delivery, valid_from) "
                "values ('SUP-1', 'L1', null, :d)"
            ),
            {"d": date(2026, 1, 1)},
        )
        assert db.scalar(text("select count(*) from freight_rate where per_delivery is null")) == 1
        with pytest.raises(IntegrityError, match="freight_rate_check"):
            db.execute(
                text(
                    "insert into freight_rate (supplier_code, location_code, region_code, per_delivery, valid_from) "
                    "values ('SUP-1', 'L1', 'WEST', 1200.00, :d)"
                ),
                {"d": date(2026, 1, 1)},
            )
        db.rollback()


def test_an_item_keeps_for_a_time_and_a_place_holds_so_much(company: str) -> None:
    with _db(company) as db:
        db.execute(text("insert into item (code, name) values ('IT-1', 'Bearing'), ('IT-2', 'Grease')"))
        db.execute(text("insert into location (code, name) values ('L1', 'Chakan')"))
        db.execute(text("update item set shelf_life_days = 180 where code = 'IT-2'"))
        db.execute(
            text("insert into item_location (item_code, location_code, storage_capacity) values ('IT-1', 'L1', 400)")
        )
        db.commit()  # the negative checks below roll back, and must not take the rows with them
        assert db.execute(
            text("select shelf_life_days from item where code in ('IT-1', 'IT-2') order by code")
        ).scalars().all() == [None, 180]
        assert Decimal(db.scalar(text("select storage_capacity from item_location"))) == Decimal(400)
        with pytest.raises(IntegrityError, match="shelf_life_days_check"):
            db.execute(text("update item set shelf_life_days = -1 where code = 'IT-2'"))
        db.rollback()
        with pytest.raises(IntegrityError, match="storage_capacity_check"):
            db.execute(text("update item_location set storage_capacity = -1"))
        db.rollback()


# ---- what a proposal may hold ------------------------------------------------------------------


def _request_line(db: Session) -> None:
    db.execute(
        text("insert into location (code, name) values ('L1', 'Chakan'), ('L2', 'Sanand') on conflict do nothing")
    )
    db.execute(
        text(
            "insert into supplier (code, legal_name) values ('SUP-1', 'One Ltd'), ('SUP-2', 'Two Ltd') on conflict do nothing"
        )
    )
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status) "
            "values ('PR-1', 'L1', 'goods', 'form', 'approved')"
        )
    )
    db.execute(
        text(
            "insert into request_line (request_no, line_no, free_text, qty, need_by, status) "
            "values ('PR-1', 1, 'casting', 10, :nb, 'sourcing')"
        ),
        {"nb": date(2026, 12, 5)},
    )
    db.commit()


def _proposal(db: Session, supplier: str) -> int:
    found = db.execute(
        text(
            "insert into consolidation_proposal (item_code, location_code, supplier_code, price_basis, "
            "rule_version, settings, options, created_by) values ('IT-1', 'L1', :s, 'price_list', 1, "
            "'{}'::jsonb, '{}'::jsonb, 'U-BUYER') returning id"
        ),
        {"s": supplier},
    ).scalar_one()
    db.commit()
    return int(found)


def test_a_request_line_is_held_by_one_proposal_at_a_time(company: str) -> None:
    with _db(company) as db:
        _request_line(db)
        first, second = _proposal(db, "SUP-1"), _proposal(db, "SUP-2")
        hold = text(
            "insert into consolidation_line (proposal_id, request_no, request_line_no, qty, need_by, state) "
            "values (:p, 'PR-1', 1, 10, :nb, :s)"
        )
        db.execute(hold, {"p": first, "nb": date(2026, 12, 5), "s": "held"})
        with pytest.raises(IntegrityError, match="consolidation_line_one_hold"):
            db.execute(hold, {"p": second, "nb": date(2026, 12, 5), "s": "held"})
        db.rollback()
        db.execute(hold, {"p": first, "nb": date(2026, 12, 5), "s": "released"})
        db.execute(hold, {"p": second, "nb": date(2026, 12, 5), "s": "held"})
        db.commit()


def test_a_lane_has_one_live_proposal(company: str) -> None:
    with _db(company) as db:
        _proposal(db, "SUP-1")
        with pytest.raises(IntegrityError, match="consolidation_one_live"):
            _proposal(db, "SUP-1")
        db.rollback()


# ---- the link from an order line back to every request it serves --------------------------------


def _ordered(
    db: Session,
    request: str,
    line_no: int,
    *,
    qty: str,
    ref: str | None,
    status: str = "open",
) -> None:
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location) values ('PO-2', 'SUP-1', 'L1') on conflict do nothing"
        )
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, description, qty, unit_price, gst_rate, "
            "taxable, source, source_ref, status) values ('PO-2', :l, :r, :rl, 'casting', :q, '100.00', 18, 500, "
            "'direct', :ref, 'open')"
        ),
        {"l": line_no, "r": request, "rl": 1, "q": qty, "ref": ref},
    )
    db.execute(
        text(
            "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, need_by, source_ref, "
            "status) values ('PO-2', :l, :r, 1, :q, :nb, :ref, :s)"
        ),
        {
            "l": line_no,
            "r": request,
            "q": qty,
            "nb": date(2026, 12, 5),
            "ref": ref,
            "s": status,
        },
    )


def test_a_request_line_cannot_be_ordered_twice_on_one_source(company: str) -> None:
    with _db(company) as db:
        _request_line(db)
        _ordered(db, "PR-1", 1, qty="6", ref="price_list")
        with pytest.raises(IntegrityError, match="po_line_source_one_order"):
            _ordered(db, "PR-1", 2, qty="4", ref="price_list")
        db.rollback()
        # a line split between two suppliers is one order line per quote, and still one order per request line
        _ordered(db, "PR-1", 1, qty="6", ref="price_list")
        _ordered(db, "PR-1", 2, qty="4", ref="QT-9")
        db.commit()
        assert db.scalar(text("select count(*) from po_line_source")) == 2


def test_a_cancelled_order_line_frees_the_request_line_to_be_ordered_again(
    company: str,
) -> None:
    with _db(company) as db:
        _request_line(db)
        _ordered(db, "PR-1", 1, qty="10", ref="price_list", status="cancelled")
        _ordered(db, "PR-1", 2, qty="10", ref="price_list")
        db.commit()
        assert db.execute(text("select status from po_line_source order by po_line_no")).scalars().all() == [
            "cancelled",
            "open",
        ]


def test_a_consolidated_source_orders_the_request_and_cancelling_it_frees_the_line(
    company: str,
) -> None:
    with _db(company) as db:
        _request_line(db)
        db.execute(text("insert into po (no, supplier_code, ship_to_location) values ('PO-3', 'SUP-1', 'L1')"))
        db.execute(
            text(
                "insert into po_line (po_no, line_no, request_no, request_line_no, description, qty, unit_price, gst_rate, "
                "taxable, source, status) values ('PO-3', 1, null, null, 'casting', 10, '100.00', 18, 1000, 'direct', 'open')"
            )
        )
        db.execute(
            text(
                "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, source_ref, status) "
                "values ('PO-3', 1, 'PR-1', 1, 10, 'reorder', 'open')"
            )
        )
        db.commit()
        assert db.execute(text("select status from request_line where request_no = 'PR-1'")).scalar_one() == "ordered"
        assert db.execute(text("select status from request where no = 'PR-1'")).scalar_one() == "closed"

        db.execute(text("update po_line_source set status = 'cancelled' where po_no = 'PO-3'"))
        db.commit()
        assert db.execute(text("select status from request_line where request_no = 'PR-1'")).scalar_one() == "sourcing"
        assert db.execute(text("select status from request where no = 'PR-1'")).scalar_one() == "approved"


def test_the_po_request_view_names_every_request_an_order_serves(company: str) -> None:
    with _db(company) as db:
        _request_line(db)
        db.execute(
            text(
                "insert into request (no, ship_to_location, type, channel, status) values ('PR-2', 'L1', 'goods', 'form', 'approved')"
            )
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, free_text, qty, need_by, status) "
                "values ('PR-2', 1, 'casting', 4, :nb, 'sourcing')"
            ),
            {"nb": date(2026, 12, 10)},
        )
        # one consolidated line serving two requests, and a third request whose line was cancelled
        _ordered(db, "PR-1", 1, qty="6", ref="price_list")
        _ordered(db, "PR-2", 2, qty="4", ref="price_list")
        _ordered(db, "PR-2", 3, qty="9", ref="QT-9", status="cancelled")
        db.commit()
        served = db.execute(
            text("select request_no, qty from po_request where po_no = 'PO-2' order by request_no")
        ).all()
    assert [(r, Decimal(q)) for r, q in served] == [
        ("PR-1", Decimal(6)),
        ("PR-2", Decimal(4)),
    ]


# ---- the history the migration carries over ----------------------------------------------------


def test_every_order_line_before_the_migration_gains_one_source(company: str) -> None:
    _migrate(company, BEFORE)
    with _db(company) as db:
        _historic(db)
    _upgrade(company)

    with _db(company) as db:
        sources = db.execute(
            text(
                "select po_no, po_line_no, request_no, request_line_no, qty, received_qty, invoiced_qty, need_by, "
                "cost_centre_code, gl_code, source_ref, status from po_line_source"
            )
        ).all()
        assert db.scalar(text("select count(*) from po_line")) == 1
        assert db.scalar(text("select request_no from po_request")) == "PR-1"
    assert len(sources) == 1
    (
        po,
        line,
        request,
        request_line,
        qty,
        received,
        invoiced,
        need_by,
        cc,
        gl,
        ref,
        status,
    ) = sources[0]
    assert (po, line, request, request_line, status, ref) == (
        "PO-1",
        1,
        "PR-1",
        1,
        "part_received",
        "price_list",
    )
    assert (Decimal(qty), Decimal(received), Decimal(invoiced)) == (
        Decimal(10),
        Decimal(4),
        Decimal(0),
    )
    assert (need_by, cc, gl) == (date(2026, 12, 5), "CC-PRD", "5100")


def test_a_split_order_keeps_both_of_its_sources(company: str) -> None:
    _migrate(company, BEFORE)
    with _db(company) as db:
        _historic(db, split=True)
    _upgrade(company)
    with _db(company) as db:
        sources = db.execute(text("select po_line_no, qty, source_ref from po_line_source order by po_line_no")).all()
    assert [(int(n), Decimal(q), r) for n, q, r in sources] == [
        (1, Decimal(10), "price_list"),
        (2, Decimal(2), "QT-9"),
    ]


def test_the_backfill_runs_again_without_adding_anything(company: str) -> None:
    _migrate(company, BEFORE)
    with _db(company) as db:
        _historic(db)
    _upgrade(company)

    with _db(company) as db:
        assert db.execute(text(BACKFILL)).rowcount == 0  # nothing to do: the line already has its source
        db.execute(text("delete from po_line_source"))
        db.execute(text(BACKFILL))
        db.commit()
        assert db.scalar(text("select count(*) from po_line_source")) == 1


def test_the_revision_goes_down_and_up_again(company: str) -> None:
    with _db(company) as db:
        assert db.scalar(text("select count(*) from consolidation_rule")) == 1
        assert db.scalar(text("select count(*) from po_request")) == 0  # the view is readable by the app's login

    _migrate(company, BEFORE)
    with _db(company) as db:
        tables = set(db.execute(text("select tablename from pg_tables where schemaname = 'public'")).scalars())
        assert not {"consolidation_rule", "consolidation_line", "po_line_source"} & tables
        assert (
            db.execute(text("select 1 from information_schema.views where table_name = 'po_request'")).first() is None
        )
        assert (
            db.scalar(
                text(
                    "select is_nullable from information_schema.columns where table_name = 'po_line' and column_name = 'request_no'"
                )
            )
            == "NO"
        )
        assert db.execute(text("select 1 from pg_indexes where indexname = 'po_line_request_line'")).first() is not None

    _upgrade(company)
    with _db(company) as db:
        tables = set(db.execute(text("select tablename from pg_tables where schemaname = 'public'")).scalars())
        assert {
            "consolidation_rule",
            "freight_rate",
            "consolidation_proposal",
            "consolidation_line",
        } <= tables
        assert db.scalar(text("select count(*) from consolidation_rule")) == 1
        assert (
            db.scalar(
                text(
                    "select is_nullable from information_schema.columns where table_name = 'po_line' and column_name = 'request_line_no'"
                )
            )
            == "YES"
        )
        assert db.execute(text("select 1 from pg_indexes where indexname = 'po_line_request_line'")).first() is None
        assert (
            db.execute(text("select 1 from pg_indexes where indexname = 'po_line_source_one_order'")).first()
            is not None
        )
