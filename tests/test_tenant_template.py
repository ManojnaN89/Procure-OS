import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from p2p.platform import db_logins, routing, tenants

# the tables the per-company seeds fill (and reference data would): a clone must match a migrated company on each
SEEDED_TABLES = (
    "ref_gst_rate",
    "ref_holiday",
    "ref_tds_section",
    "number_series",
    "number_counter",
    "ai_capability_policy_version",
    "audit_event",
)


def _slug() -> str:
    return "t" + uuid.uuid4().hex[:8]


def _prefix() -> str:
    return os.environ.get("P2P_TENANT_DB_PREFIX", "p2p_t_")


def _count(slug: str, table: str) -> int:
    with Session(routing.engine_for(slug)) as db:
        return int(db.execute(text(f"select count(*) from {table}")).scalar_one())  # noqa: S608 - fixed table names


def _marker(slug: str) -> str | None:
    with Session(routing.engine_for(slug)) as db:
        found = db.execute(text("select value from app_setting where key = 'template_marker'")).scalar()
        return str(found) if found is not None else None


def _end_connections(database: str) -> None:
    """No connection may remain on a template while it is copied: end this test's own, as the build does."""
    engine = create_engine(
        db_logins.owner_url(tenants.control_url().set(database="postgres")), isolation_level="AUTOCOMMIT"
    )
    try:
        with engine.connect() as c:
            c.execute(
                text(
                    "select pg_terminate_backend(pid) from pg_stat_activity "
                    "where datname = :n and pid <> pg_backend_pid()"
                ),
                {"n": database},
            )
    finally:
        engine.dispose()


def test_a_company_cloned_from_a_template_matches_a_migrated_one(
    control_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # given a template of this test's own, carrying a marker row only a copy of it can inherit
    template = tenants.build_tenant_template(f"{_prefix()}tmpl{uuid.uuid4().hex[:8]}")
    try:
        engine = create_engine(db_logins.owner_url(tenants.control_url().set(database=template)))
        try:
            with engine.begin() as c:
                c.execute(text("insert into app_setting (key, value) values ('template_marker', 'yes')"))
        finally:
            engine.dispose()
        _end_connections(template)

        cloned, other_clone, migrated = _slug(), _slug(), _slug()
        monkeypatch.setenv(tenants.TEMPLATE_ENV, template)
        assert tenants.create_tenant(cloned, load_reference=False).ok
        assert tenants.create_tenant(other_clone, load_reference=False).ok
        monkeypatch.delenv(tenants.TEMPLATE_ENV, raising=False)
        assert tenants.create_tenant(migrated, load_reference=False).ok  # migrated afresh, as before

        # then the clones inherited the marker (so they really are copies) and match the migrated company
        # row for row on every seeded table
        assert _marker(cloned) == _marker(other_clone) == "yes"
        assert _marker(migrated) is None
        for table in SEEDED_TABLES:
            assert _count(cloned, table) == _count(migrated, table), table
        with Session(tenants.control_engine()) as control:
            revision = control.execute(
                text(
                    "select td.schema_revision from tenant_database td join tenant t on t.id = td.tenant_id "
                    "where t.slug = :s"
                ),
                {"s": cloned},
            ).scalar_one()
        assert revision == tenants.head_revision()

        # and a clone is its own database: changing one leaves the other as copied
        with Session(routing.engine_for(cloned)) as db:
            db.execute(text("update app_setting set value = 'changed' where key = 'template_marker'"))
            db.commit()
        assert _marker(other_clone) == "yes"
    finally:
        tenants.drop_tenant_template(template)


def test_a_missing_template_falls_back_to_migrating_the_company(
    control_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # given the run's template name points at a database that is not there
    slug = _slug()
    monkeypatch.setenv(tenants.TEMPLATE_ENV, f"{_prefix()}nosuch{uuid.uuid4().hex[:8]}")

    # when a company is made
    result = tenants.create_tenant(slug, load_reference=False)

    # then it is migrated afresh, with its seeds, exactly as without a template
    assert result.ok
    assert result.revision == tenants.head_revision()
    assert _count(slug, "ai_capability_policy_version") > 0
