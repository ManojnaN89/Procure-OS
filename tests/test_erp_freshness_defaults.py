"""ERP freshness limits by kind of feed: the item master and bills a week, the production plan two days, the rest one
nightly sync plus two hours. A company's own saved limit wins; an older company's untouched first default moves."""

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.erp import freshness
from p2p.erp.base import ENTITIES
from p2p.platform import audit, routing, tenants


@pytest.fixture
def db(control_db: str) -> Iterator[Session]:
    slug = "fr" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    with Session(routing.engine_for(slug)) as session:
        yield session
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


def _hours(db: Session, entity: str) -> int:
    return int(freshness.state(db, entity).threshold_hours)


def _actions(db: Session) -> list[str]:
    sql = "select after ->> 'hours' from audit_event where action = 'erp.freshness_defaults' order by id"
    return list(db.execute(text(sql)).scalars())


def test_a_new_company_gets_a_limit_for_each_kind_of_feed(db: Session) -> None:
    # given a company with no policy yet, when the defaults are installed
    freshness.seed(db, audit.SYSTEM)
    db.commit()
    # then the item master and bills have 168 hours, the production plan 48, every other feed 26, and the audit says so
    assert (_hours(db, "item_master"), _hours(db, "bom"), _hours(db, "production_plan")) == (168, 168, 48)
    others = [e for e in ENTITIES if e not in ("item_master", "bom", "production_plan")]
    assert others and {_hours(db, e) for e in others} == {26}
    assert len(_actions(db)) == 1


def test_a_limit_the_company_saved_wins_over_the_default(db: Session) -> None:
    freshness.seed(db, audit.SYSTEM)
    freshness.set_threshold(db, audit.SYSTEM, "stock", 30, reason="the store counts late")
    freshness.seed(db, audit.SYSTEM)  # another seed changes nothing
    assert _hours(db, "stock") == 30
    assert _hours(db, "open_po") == 26


def test_an_older_company_on_the_first_48_hour_default_moves_to_the_new_one_with_an_audit_row(db: Session) -> None:
    # given a company seeded by the older release: 48 hours everywhere, but item master saved by the company at 72
    # and bills explicitly kept at 48 by the migration
    for entity in ENTITIES:
        reason = "Existing explicit threshold" if entity == "bom" else "Initial ERP freshness policy"
        db.execute(
            text(
                "insert into erp_freshness_policy_version (entity, revision, effective_from, threshold_hours, actor, reason) "
                "values (:e, 1, date '0001-01-01', 48, 'system', :r)"
            ),
            {"e": entity, "r": reason},
        )
    db.commit()
    db.execute(
        text(
            "insert into erp_freshness_policy_version (entity, revision, effective_from, threshold_hours, actor, reason) "
            "values ('item_master', 2, date '2026-01-01', 72, 'admin', 'exported twice a week')"
        )
    )
    db.commit()
    before = len(_actions(db))
    listed = [row["entity"] for row in freshness.listing(db)]
    # when the defaults are seeded again by the existing service
    freshness.seed(db, audit.SYSTEM)
    db.commit()
    # then untouched feeds take the new default, saved and migrated limits stay, and the move is audited once
    assert (_hours(db, "stock"), _hours(db, "open_po")) == (26, 26)
    assert _hours(db, "production_plan") == 48
    assert (_hours(db, "item_master"), _hours(db, "bom")) == (72, 48)
    assert len(_actions(db)) == before + 1
    freshness.seed(db, audit.SYSTEM)
    assert len(_actions(db)) == before + 1  # it moves once
    assert [row["entity"] for row in freshness.listing(db)] == listed  # the move adds no feed to the ERP screen
