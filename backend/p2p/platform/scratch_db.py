"""A throw-away control database for one test or eval run: made at the start, dropped at the end by the run that made it.

Two runs on one Postgres must use different names (`P2P_TEST_CONTROL_DB`, `P2P_EVAL_CONTROL_DB`). A run that starts on a
name another run is still connected to stops with a message instead of dropping that database under it, and a run drops
at the end only the database it made itself (marked with a comment), never one a later run made again under that name.
The run's own app login (`<name>_app`, made by `tenants.migrate_control`) goes with it.

Every database the run makes (control, template, companies, setup archives) carries the run's mark as its comment
(`mark_database`, while `MARK_ENV` is set: only the tests and evals set it). At the end the run drops every database
with its mark, even one no registry lists any more; `scripts/clean_disk.py` finds what a killed run left by the mark.
"""

import contextlib
import os
import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import make_url

MARK_ENV = "P2P_SCRATCH_MARK"  # set by tests/conftest.py and evals/env.py only: a real company never carries a mark
MARK = re.compile(r"p2p test run (?P<run>[0-9a-f-]+) at (?P<at>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)")
OLD_MARK = re.compile(r"p2p scratch run [0-9a-f-]+")  # a control database made before the mark carried a time


class ScratchDatabaseInUse(RuntimeError):
    pass


def new_mark() -> str:
    return f"p2p test run {os.getpid()}-{uuid.uuid4().hex[:12]} at {datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"


def marked_at(comment: str | None) -> datetime | None:
    """When the run that made a database started, if its comment is a run's mark."""
    found = MARK.fullmatch(comment or "")
    return datetime.strptime(found["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) if found else None


def mark_database(c: Connection, name: str) -> None:
    """Mark a database the current test or eval run just made as the run's own; outside a run, nothing."""
    mark = os.environ.get(MARK_ENV, "")
    if MARK.fullmatch(mark):  # our own text, checked: no quotes in it
        c.execute(text(f"comment on database \"{name}\" is '{mark}'"))


class ScratchControlDb:
    def __init__(self, server_url: str, name: str) -> None:
        self.name = name
        self.url = make_url(server_url).set(database=name).render_as_string(hide_password=False)
        self._admin = create_engine(make_url(server_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
        self.mark = new_mark()  # the caller puts it in MARK_ENV for the run, so everything the run makes carries it

    def create(self) -> None:
        """Drop what a killed run left under this name (its companies too), then make the database afresh."""
        with self._admin.connect() as c:
            if self._exists(c):
                others = c.execute(
                    text("select count(*) from pg_stat_activity where datname = :n and pid <> pg_backend_pid()"),
                    {"n": self.name},
                ).scalar_one()
                if others:
                    raise ScratchDatabaseInUse(
                        f"database {self.name} is in use by another run ({others} connections). Give this run its own "
                        "names: P2P_TEST_CONTROL_DB (or P2P_EVAL_CONTROL_DB) and P2P_TENANT_DB_PREFIX."
                    )
                left = self._mark_of(c)
                self._drop_all(c)
                if left and MARK.fullmatch(left):  # the killed run's own databases, listed or not
                    self._drop_marked(c, left)
                self._drop_login(c)
            c.execute(text(f'create database "{self.name}"'))
            c.execute(text(f"comment on database \"{self.name}\" is '{self.mark}'"))  # our own text, no quotes in it

    def exists(self) -> bool:
        with self._admin.connect() as c:
            return self._exists(c)

    def drop(self) -> None:
        """Drop the database and its companies, if it is still the one this run made, and every database this run
        marked, even when its registry row or the control database itself is gone."""
        with self._admin.connect() as c:
            own = self._mark_of(c) == self.mark
            if own:
                self._drop_all(c)
            self._drop_marked(c, self.mark)
            if own:
                self._drop_login(c)
        self._admin.dispose()

    def _exists(self, c: Connection) -> bool:
        return c.execute(text("select 1 from pg_database where datname = :n"), {"n": self.name}).first() is not None

    def _mark_of(self, c: Connection) -> str | None:
        return c.execute(
            text("select shobj_description(oid, 'pg_database') from pg_database where datname = :n"), {"n": self.name}
        ).scalar()

    @staticmethod
    def _drop_marked(c: Connection, mark: str) -> None:
        names = c.execute(
            text("select datname from pg_database where shobj_description(oid, 'pg_database') = :m"), {"m": mark}
        ).scalars()
        for n in list(names):
            c.execute(text(f'drop database if exists "{n}" with (force)'))

    def _drop_all(self, c: Connection) -> None:
        engine = create_engine(self.url)
        try:
            with engine.connect() as own:
                names = [r[0] for r in own.execute(text("select database_name from tenant_database"))]
                with contextlib.suppress(Exception):  # the setup archives a cutover kept (control 0005)
                    names += [r[0] for r in own.execute(text("select database_name from tenant_archive"))]
        except Exception:  # noqa: BLE001 - never migrated: it lists no companies
            names = []
        finally:
            engine.dispose()
        for n in names:
            c.execute(text(f'drop database if exists "{n}" with (force)'))
        c.execute(text(f'drop database if exists "{self.name}" with (force)'))

    def _drop_login(self, c: Connection) -> None:
        with contextlib.suppress(Exception):  # a company database nobody listed still holds its grants: the login stays
            c.execute(text(f'drop role if exists "{self.name}_app"'))
