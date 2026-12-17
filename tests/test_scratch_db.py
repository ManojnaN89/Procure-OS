import os
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url

from p2p.config import get_settings
from p2p.platform.scratch_db import MARK_ENV, ScratchControlDb, mark_database


def _prefix() -> str:
    return os.environ.get("P2P_TENANT_DB_PREFIX", "p2p_t_")


def _control_name() -> str:
    return f"{os.environ.get('P2P_TEST_CONTROL_DB', 'p2p_control_test')}_s{uuid.uuid4().hex[:6]}"


_made: list[str] = []  # every database these tests make, dropped after each test whatever it left


@pytest.fixture
def admin(control_db: str) -> Iterator[Engine]:
    engine = create_engine(make_url(control_db).set(database="postgres"), isolation_level="AUTOCOMMIT")
    yield engine
    with engine.connect() as c:
        for name in _made:
            c.execute(text(f'drop database if exists "{name}" with (force)'))
    _made.clear()
    engine.dispose()


def _make(admin: Engine, mark: str | None) -> str:
    """A company-like database, carrying a run's mark or none."""
    name = f"{_prefix()}sx{uuid.uuid4().hex[:8]}"
    _made.append(name)
    with admin.connect() as c:
        c.execute(text(f'create database "{name}"'))
        if mark:
            previous = os.environ.get(MARK_ENV)
            os.environ[MARK_ENV] = mark
            try:
                mark_database(c, name)
            finally:
                if previous is None:
                    os.environ.pop(MARK_ENV, None)
                else:
                    os.environ[MARK_ENV] = previous
    return name


def _exists(admin: Engine, name: str) -> bool:
    with admin.connect() as c:
        return c.execute(text("select 1 from pg_database where datname = :n"), {"n": name}).first() is not None


def _scratch(admin: Engine) -> ScratchControlDb:
    scratch = ScratchControlDb(get_settings().control_database_url, _control_name())
    _made.append(scratch.name)
    scratch.create()
    return scratch


def test_the_end_of_a_run_drops_every_database_it_marked_even_one_no_registry_lists(admin: Engine) -> None:
    # given a run whose company database lost its registry row (a test removed it, or the run failed)
    run = _scratch(admin)
    company = _make(admin, run.mark)

    # when the run ends
    run.drop()

    # then the company went with the control database
    assert not _exists(admin, company)
    assert not _exists(admin, run.name)


def test_a_new_run_on_the_same_name_drops_what_a_killed_run_marked(admin: Engine) -> None:
    # given a run that was killed: its control database and a marked company are still there
    killed = _scratch(admin)
    company = _make(admin, killed.mark)

    # when the next run starts under the same name
    again = ScratchControlDb(get_settings().control_database_url, killed.name)
    again.create()

    # then the killed run's company is gone, and the new run has its control database
    assert not _exists(admin, company)
    assert _exists(admin, again.name)
    again.drop()


def test_an_unmarked_database_with_the_test_prefix_survives(admin: Engine) -> None:
    # given a database named like a test company that no run marked (a developer's own company looks like this)
    run = _scratch(admin)
    kept = _make(admin, None)

    # when the run ends
    run.drop()

    # then the unmarked database is still there
    assert _exists(admin, kept)


def test_a_parallel_runs_databases_survive_the_end_of_another_run(admin: Engine) -> None:
    # given two runs at once, each with a company
    mine, theirs = _scratch(admin), _scratch(admin)
    my_company, their_company = _make(admin, mine.mark), _make(admin, theirs.mark)

    # when one run ends
    mine.drop()

    # then only its own databases are gone; the other run's are dropped when it ends
    assert not _exists(admin, my_company)
    assert _exists(admin, their_company) and _exists(admin, theirs.name)
    theirs.drop()
    assert not _exists(admin, their_company)


def test_a_company_the_test_run_makes_carries_the_runs_mark(admin: Engine) -> None:
    # given the test run's mark (set by the control_db fixture), when a company is made, then it carries the mark
    from p2p.platform import tenants

    slug = "t" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with admin.connect() as c:
            comment = c.execute(
                text("select shobj_description(oid, 'pg_database') from pg_database where datname = :n"),
                {"n": tenants.tenant_db_name(slug)},
            ).scalar()
        assert comment == os.environ[MARK_ENV]
    finally:
        tenants.drop_tenant(slug)
