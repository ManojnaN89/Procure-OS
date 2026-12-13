import atexit
import contextlib
import os
import runpy
import secrets
import shutil
import tempfile
import warnings
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import legacy_roster
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.platform import tenants
from p2p.platform.routing import clear_engine_cache
from p2p.platform.scratch_db import MARK_ENV, ScratchControlDb, ScratchDatabaseInUse

legacy_roster.install()  # the Apex company every test builds also has the people a scenario's other duties need
TEST_CONTROL_DB = os.environ.get("P2P_TEST_CONTROL_DB", "p2p_control_test")  # a parallel run sets its own

# The pytest cache (`cache_dir` in backend/pyproject.toml) goes to the shared tool-cache folder when there is one, else to
# backend/ as before.
_REPO = Path(__file__).resolve().parents[1]
os.environ.setdefault(
    "P2P_PYTEST_CACHE_DIR",
    runpy.run_path(str(_REPO / "scripts" / "tool_caches.py"))["cache_env"]().get(
        "P2P_PYTEST_CACHE_DIR", str(_REPO / "backend" / ".pytest_cache")
    ),
)
# Tests run with their own secrets so they work on a machine without a .env file.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
# The document models are already on disk. Without this the model library asks its server whether they are up to date,
# and a connection that stalls half-open hangs the whole test run (it has, twice).
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "10")
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "30")
os.environ.setdefault("JWT_SECRET", "test-secret-for-unit-tests-only-0123456789")
os.environ.setdefault("TENANT_SECRET_KEY", Fernet.generate_key().decode())
# The run's own app login, named after its control database: a .env value never makes a test run change the dev login.
os.environ["APP_DATABASE_USER"] = f"{TEST_CONTROL_DB}_app"
os.environ.setdefault("APP_DATABASE_PASSWORD", secrets.token_urlsafe(24))
# Files the tests store go to a folder of the run's own, never storage/ in the repository (a test may still set its own).
if "STORAGE_DIR" not in os.environ:
    os.environ["STORAGE_DIR"] = tempfile.mkdtemp(prefix="p2p-test-storage-")
    atexit.register(shutil.rmtree, os.environ["STORAGE_DIR"], ignore_errors=True)
get_settings.cache_clear()  # a module imported above may already have read the settings


_scratch: ScratchControlDb | None = None


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Before any fixture of the test is made: does it want Apex as `demo reset` leaves it?"""
    legacy_roster.shipped_demo(item.get_closest_marker("shipped_demo") is not None)


@pytest.fixture(scope="session")
def control_db() -> Iterator[str]:
    """A throw-away control database on the local Postgres; tenant databases made by tests are dropped too."""
    global _scratch
    scratch = ScratchControlDb(get_settings().control_database_url, TEST_CONTROL_DB)
    os.environ[MARK_ENV] = scratch.mark  # every database the run makes carries it, so the end of the run finds them all
    try:
        scratch.create()
    except OperationalError:
        pytest.skip("local Postgres is not running (docker compose up -d)")
    except ScratchDatabaseInUse as exc:
        pytest.exit(str(exc), returncode=3)
    _scratch = scratch
    previous = os.environ.get("CONTROL_DATABASE_URL")
    os.environ["CONTROL_DATABASE_URL"] = scratch.url
    get_settings.cache_clear()
    tenants.migrate_control()
    # One migrated template database for the whole run, built fresh now (so new migrations are always in it) and named
    # with this run's own prefix: each company is then a fast copy of it instead of every migration again
    # (`tenants.create_tenant`); the per-company seeds still run in each copy. No template is slower, never wronger.
    template = ""
    previous_template = os.environ.get(tenants.TEMPLATE_ENV)
    try:
        template = tenants.build_tenant_template()
        os.environ[tenants.TEMPLATE_ENV] = template
    except Exception as exc:  # noqa: BLE001 - without a template each company is migrated afresh, as before
        os.environ.pop(tenants.TEMPLATE_ENV, None)
        warnings.warn(
            f"could not build the tenant template database ({exc}); companies will be migrated one by one",
            stacklevel=2,
        )
    try:
        yield scratch.url
    finally:
        if template:
            with contextlib.suppress(Exception):  # a leftover is dropped by the next run's build
                tenants.drop_tenant_template(template)
        if previous_template is None:
            os.environ.pop(tenants.TEMPLATE_ENV, None)
        else:
            os.environ[tenants.TEMPLATE_ENV] = previous_template
        clear_engine_cache()
        tenants.reset_control_engines()  # the shared pool points at a database that is about to be dropped
        scratch.drop()
        os.environ.pop(MARK_ENV, None)
        _scratch = None
        if previous is None:
            os.environ.pop("CONTROL_DATABASE_URL", None)
        else:
            os.environ["CONTROL_DATABASE_URL"] = previous
        get_settings.cache_clear()


@contextmanager
def _owner_session(slug: str) -> Iterator[Session]:
    engine = tenants.owner_engine(slug)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


@pytest.fixture
def owner_session(control_db: str) -> Callable[[str], AbstractContextManager[Session]]:
    """A session on a company's database as its owner: for the few tests that do what only the owner can (switch the
    insert-only triggers off, create a table). The app itself never signs in as the owner."""
    return _owner_session


@pytest.fixture(autouse=True)
def _empty_job_queue(request: pytest.FixtureRequest) -> None:
    """Nothing runs the jobs that a test queues, so they would pile up and crowd the next test's worker run."""
    if "control_db" not in request.fixturenames:
        return
    request.getfixturevalue("control_db")
    try:
        with tenants.control_engine().begin() as c:
            c.execute(text("delete from job"))
    except OperationalError:
        if _scratch is not None and not _scratch.exists():  # stop once, not with an error in every test that follows
            pytest.exit(
                f"the test database {TEST_CONTROL_DB} was dropped by another process during the run", returncode=3
            )
        raise


@pytest.fixture(autouse=True)
def _fresh_rate_limits() -> None:
    """Every test starts with no failed logins or uploads counted against it."""
    from p2p.platform import ratelimit

    ratelimit.reset()


@pytest.fixture(autouse=True)
def _fixed_business_day() -> Iterator[None]:
    """The tests are written around Friday 6 November 2026. Pinning the business date keeps them from depending on the day
    they are run (a quote that was 6 days late yesterday must not be 7 days late today)."""
    from datetime import date

    from p2p.formulas.calendar import pin_today

    pin_today(date(2026, 11, 6))
    yield
    pin_today(None)
