"""Walk the ERP -> MRP -> RFQ demo end to end in a real browser, one screenshot per step, for each demo company.

The script owns everything it touches: its own control database and company-database prefix, a company rebuilt from
the simulated ERP (`demo reset <company> --mrp`), the API on its own port and the job worker. It drives the same path
as `planning/handoff/erp-mrp-walkthrough.md` (Apex) or `planning/handoff/brightwave-mrp-walkthrough.md` (Brightwave)
as the same people, asserting the figures that document names, and fails loudly on a console error, a page error, an
unexpected failed request, a missing sentence and a blank screenshot.

    python scripts/demo_walk.py --company apex        # Apex alone, its own databases, port 8031
    python scripts/demo_walk.py --all                 # every company, one after the other, each on its own database
    python scripts/demo_walk.py --headed --keep-db    # watch it, then leave the company for inspection
    python scripts/demo_walk.py --url http://127.0.0.1:8000   # walk a company that is already running

The path's screens and figures live in one `WalkProfile` per company, below. A company with a catalog
(`datagen/catalog/<name>/company.yaml`) but no profile is refused by name rather than guessed at.

Exit 0 every step passed; 1 something the demo shows is wrong; 2 the walk could not start (Postgres down, database in
use, no browser, no profile). Logins are read from `.dev-credentials`, which the reset writes; a password is never
printed.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
PY = BACKEND / ".venv" / ("Scripts" if sys.platform == "win32" else "bin") / "python"
DEFAULT_PORT = 8031
API_READY_SECONDS = 180
WORKER_WAIT_SECONDS = 300


# ----------------------------------------------------------------------------------------------------------------
# what went wrong, and what the walk proved
# ----------------------------------------------------------------------------------------------------------------


class StepFailed(AssertionError):
    """A step could not do its action or did not show the sentence the walkthrough promises."""


@dataclass
class Report:
    # what the screen said that the walkthrough promises
    checks: list[str] = field(default_factory=list)
    # everything that makes the walk fail
    problems: list[str] = field(default_factory=list)
    # what the walk saw and leaves for a person to decide
    notes: list[str] = field(default_factory=list)
    shots: list[Path] = field(default_factory=list)

    def proved(self, what: str) -> None:
        self.checks.append(what)
        print(f"    ok  {what}")

    def problem(self, what: str) -> None:
        if (
            what not in self.problems
        ):  # a page that broke once logs it once, not on every reload
            self.problems.append(what)
        print(f"    !!  {what}")

    def note(self, what: str, *, where: str | None = None) -> None:
        if what not in self.notes:
            self.notes.append(what)
        print(f"    --  {what}{f' ({where})' if where else ''}")


# ----------------------------------------------------------------------------------------------------------------
# the run's own databases, secrets and processes
# ----------------------------------------------------------------------------------------------------------------


def base_env_file() -> Path | None:
    """The `.env` whose database server this run borrows: this checkout's, else the repository a worktree belongs to."""
    for folder in (REPO, *REPO.parents):
        candidate = folder / ".env"
        if candidate.is_file() and "CONTROL_DATABASE_URL" in candidate.read_text(
            encoding="utf-8"
        ):
            return candidate
    return None


def owner_server_url(env_file: Path | None) -> str:
    """The Postgres server this run makes its databases on: the `.env` owner login, never the app's."""
    from sqlalchemy.engine import make_url

    if env_file is not None:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, _, value = line.strip().partition("=")
            if key == "CONTROL_DATABASE_URL" and value.strip():
                return value.strip()
    if os.environ.get("CONTROL_DATABASE_URL"):
        return os.environ["CONTROL_DATABASE_URL"]
    from p2p.config import get_settings

    return make_url(get_settings().control_database_url).render_as_string(
        hide_password=False
    )


def default_shots() -> Path:
    """Where the screenshots go: this checkout's planning folder, else the repository a worktree belongs to."""
    for folder in (REPO, *REPO.parents):
        if (folder / "planning" / "agent-logs").is_dir():
            return folder / "planning" / "agent-logs" / "overnight" / "screens"
    return REPO / "planning" / "agent-logs" / "overnight" / "screens"


def dataset_folder(tenant: str) -> Path:
    return REPO / "data" / "datasets" / f"{tenant}-v1"


def planned_totals(tenant: str) -> dict[str, str]:
    """The planned quantity by unit, summed from the dataset's own worked oracle (`erp/mrp_expected.csv`).

    The screen's summary strip must agree with this file line for line, so the walk takes the figures from the file
    rather than from the handoff document: a document can drift, the oracle cannot.
    """
    path = dataset_folder(tenant) / "erp" / "mrp_expected.csv"
    if not path.is_file():
        return {}
    totals: dict[str, Decimal] = {}
    for row in csv.DictReader(path.read_text(encoding="utf-8").splitlines()):
        unit = row["uom"].strip().upper()
        totals[unit] = totals.get(unit, Decimal(0)) + Decimal(row["planned_qty"])
    return {unit: str(total.normalize()) for unit, total in totals.items()}


@dataclass(frozen=True)
class WalkProfile:
    """One company's path: who does each act, and the sentences and figures its screens must show.

    The figures are the ones the company's own walkthrough document names. A second company is a second profile,
    never Apex's figures with another name; a company with no profile is refused by name.
    """

    company: str
    tenant: str
    erp_admin: str  # the administrator who tests and syncs the ERP connection
    planner: str  # who runs MRP and reads the plan tracker
    store: str  # who confirms the stock check
    requester: str  # who submits the draft request
    sync: tuple[str, ...]  # the second sync's sentence, entity by entity
    sync_cards: tuple[str, ...]
    items: tuple[str, ...]
    boms: tuple[str, ...]  # the BOM screen itself
    bom_parent: str | None  # the bill to expand, when the company has one
    bom_lines: tuple[str, ...]  # what the expanded bill shows
    locations: tuple[str, ...]
    mrp_run: tuple[str, ...]  # what the run says once it is done
    mrp_summary: tuple[str, ...]  # the summary strip: items, make, buy, short
    mrp_story: tuple[str, ...]  # the line or two that tell the plan's story
    release_confirm: str
    release: tuple[str, ...]  # what the release answers
    store_list: tuple[str, ...]
    store_open: tuple[str, ...]
    store_confirm: tuple[str, ...]
    shortages: tuple[str, ...]
    request_no: str
    request_total: str
    cost_centre: str
    submit: tuple[str, ...]  # what the request says once submitted
    approvals: tuple[tuple[str, tuple[str, ...]], ...]  # login, what the screen says after their press
    rfqs: tuple[str, ...]  # the Quotations list
    rfq_no: str
    rfq_supplier: str  # the supplier the open RFQ asks
    rfq_open: tuple[str, ...]
    rfq_preview: tuple[str, ...]  # the attachment sizes, when the company's documents are a known size


APEX_WALK = WalkProfile(
    company="apex",
    tenant="apex",
    erp_admin="admin2",
    planner="planner",
    store="store",
    requester="production",
    sync=(
        "Item master 0 loaded, 18 updated",
        "BOMs 0 loaded, 22 updated",
        "Stock on hand 13 loaded",
        "Production plan 0 loaded, 2 updated",
    ),
    sync_cards=("Item master", "BOMs", "Stock on hand", "Open POs", "Production plan"),
    items=("PMP-100", "RM-06", "MAKE", "BUY"),
    boms=("PMP-100", "PMP-200"),
    bom_parent="PMP-100",
    bom_lines=("Quantity per is what one", "RM-06"),
    locations=("PLT-CKN",),
    mrp_run=("MRP-2627-0001", "13 buy items short", "5 planned production orders"),
    mrp_summary=("short 13 to buy", "items 18", "make 5", "buy 13"),
    mrp_story=("352.6", "51.3", "392.6", "131.3"),
    release_confirm="Release the buy items from MRP-2627-0001",
    release=("SC-000001", "MR-CKN-2627-00001"),
    store_list=("SC-000001", "13 short"),
    store_open=("20 in quarantine", "5 blocked", "RM-06"),
    store_confirm=("Confirmed SC-000001", "REQ-CKN-2627-00002"),
    shortages=("13 lines, earliest need-by first", "REQ-CKN-2627-00002"),
    request_no="REQ-CKN-2627-00002",
    request_total="₹4,51,562.80",
    cost_centre="CC-PRD",
    submit=("Waiting for approval by Meera Iyer", "REQ-03 v1"),
    approvals=(("director", ("Approved",)),),
    rfqs=("RFQ-2627-00002", "3 suppliers", "RFQ-2627-00003"),
    rfq_no="RFQ-2627-00002",
    rfq_supplier="Gujarat Bearings and Seals",
    rfq_open=("RFQ-2627-00002", "buying_route v1"),
    rfq_preview=("5 KB", "6 KB"),
)

# Brightwave buys its finished goods complete: two plan lines, one short kit, one draft request, two approvals, and an
# RFQ waiting for the buyer's Send (planning/handoff/brightwave-mrp-walkthrough.md).
BRIGHTWAVE_WALK = WalkProfile(
    company="brightwave",
    tenant="brightwave",
    erp_admin="admin2",
    planner="admin",
    store="facilities",
    # the walkthrough has the CFO submit, but the app's Approver role holds no request.submit (0003 permissions),
    # so the screen offers Submit only to a Requester or a Buyer; the buyer sends the system's planning draft on
    requester="buyer",
    sync=(
        "Item master 0 loaded, 2 updated",
        "BOMs 0 loaded",
        "Stock on hand 1 loaded",
        "Production plan 0 loaded, 2 updated",
    ),
    sync_cards=("Item master", "BOMs", "Stock on hand", "Open POs", "Production plan"),
    items=("LP-01", "KIT-STD", "BUY"),
    boms=("No bills of materials yet.",),
    bom_parent=None,
    bom_lines=(),
    locations=("OFF-BLR",),
    mrp_run=("MRP-2627-0001", "2 items, 1 buy item short"),
    mrp_summary=("short 1 to buy", "items 2", "make 0", "buy 2"),
    mrp_story=("KIT-STD", "LP-01"),
    release_confirm="Release the buy items from MRP-2627-0001",
    release=("SC-000001", "MR-BLR-2627-00001"),
    store_list=("SC-000001", "1 short"),
    store_open=("KIT-STD", "2 SET"),
    store_confirm=("Confirmed SC-000001", "REQ-BLR-2627-00001"),
    shortages=("1 line, earliest need-by first", "REQ-BLR-2627-00001"),
    request_no="REQ-BLR-2627-00001",
    request_total="₹69,800",  # ₹69,800.00 stored; the screen shows whole rupees plain
    cost_centre="CC-ADM",
    submit=("Waiting for approval by Farah Khan", "REQ-05 v1"),
    approvals=(
        ("cfo", ("Waiting for approval by Vivek Menon",)),  # the department head, then the IT head
        ("ithead", ("Approved",)),
    ),
    rfqs=("RFQ-2627-00001", "2 suppliers"),
    rfq_no="RFQ-2627-00001",
    rfq_supplier="Bangalore IT Distributors",
    rfq_open=("RFQ-2627-00001", "Buying route rule, version 1", "KIT-STD"),
    rfq_preview=(),
)

# The companies `--all` walks, in order, and the only ones with a path written for them.
WALK_PROFILES: dict[str, WalkProfile] = {p.company: p for p in (APEX_WALK, BRIGHTWAVE_WALK)}


def catalog_companies() -> list[str]:
    """Every company with a catalog (`datagen/catalog/<name>/company.yaml`), whether or not it has a walk."""
    root = REPO / "datagen" / "catalog"
    return sorted(path.parent.name for path in root.glob("*/company.yaml"))


def missing_profiles() -> list[str]:
    """The catalog companies whose path nobody has written yet: `--all` refuses while one is unaccounted for."""
    return [company for company in catalog_companies() if company not in WALK_PROFILES]


def no_profile(company: str) -> SystemExit:
    """A refusal that names the missing profile instead of inventing a path for the company."""
    catalog = REPO / "datagen" / "catalog" / company / "company.yaml"
    if catalog.is_file():
        message = (
            f"no walk profile for '{company}': its catalog is {catalog}, but scripts/demo_walk.py has no "
            f"WalkProfile for it. Add one (the people, the screens and the figures its walkthrough names)."
        )
    else:
        message = (
            f"no demo company '{company}': there is no catalog at {catalog}; "
            f"there are {', '.join(catalog_companies())}"
        )
    print(message, file=sys.stderr)
    return SystemExit(2)


def profile_for(company: str) -> WalkProfile:
    """This company's path, or a refusal that names the missing profile."""
    profile = WALK_PROFILES.get(company)
    if profile is None:
        raise no_profile(company)
    return profile


@dataclass
class Run:
    """One walk: its own control database, its company, its API port, its worker."""

    control_db: str
    prefix: str
    port: int
    profile: WalkProfile
    shots: Path
    keep_db: bool = False
    headed: bool = False

    url: str = ""
    env: dict[str, str] = field(default_factory=dict)
    db_url: str = ""  # this run's control database
    scratch: Any = None  # p2p.platform.scratch_db.ScratchControlDb, once made
    procs: list[subprocess.Popen] = field(default_factory=list)
    log_dir: Path = field(default_factory=Path)
    report: Report = field(default_factory=Report)
    _logs: list[Any] = field(
        default_factory=list
    )  # the files the API and the worker write to, closed on the way out

    # ---- the databases ----

    def make_databases(self) -> None:
        """A control database of this run's own, migrated, with the app's restricted login."""
        from p2p.platform.scratch_db import ScratchControlDb, ScratchDatabaseInUse
        from sqlalchemy.exc import OperationalError

        self.scratch = ScratchControlDb(self._server_url, self.control_db)
        try:
            self.scratch.create()
        except OperationalError as exc:
            raise SystemExit(
                f"the local Postgres is not reachable ({exc.orig}); start it with `docker compose up -d`"
            )
        except ScratchDatabaseInUse as exc:
            raise SystemExit(str(exc))
        self.db_url = self.scratch.url
        self.env["CONTROL_DATABASE_URL"] = self.db_url
        self.cli("control", "migrate")

    def drop_databases(self) -> None:
        if self.scratch is not None:
            with contextlib.suppress(Exception):
                self.scratch.drop()
            self.scratch = None

    @property
    def _server_url(self) -> str:
        return owner_server_url(base_env_file())

    def cli(self, *args: str) -> None:
        """A p2p command as this run's owner: `control migrate`, `demo reset ...`."""
        self._stream(
            [str(PY), "-m", "p2p.cli", *args], what=f"p2p.cli {' '.join(args)}"
        )

    # ---- the company ----

    def build_company(self) -> None:
        """Rebuild the demo company from the simulated ERP: items, BOMs, stock, open orders and the plan."""
        args = ["demo", "reset", self.profile.tenant, "--mrp"]
        self.cli(*args)
        credentials = REPO / ".dev-credentials"
        if not credentials.is_file():
            raise SystemExit(f"the reset wrote no logins at {credentials}")

    # ---- the API and the worker ----

    def start_api(self) -> None:
        self._kill_port()
        self.procs.append(
            self._spawn(
                [
                    str(PY),
                    "-m",
                    "uvicorn",
                    "p2p.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(self.port),
                ],
                "api",
            )
        )
        deadline = time.monotonic() + API_READY_SECONDS
        while time.monotonic() < deadline:
            if self._http_alive():
                return
            if self.procs[-1].poll() is not None:
                raise SystemExit(
                    f"the API stopped at once; read {self.log_dir / 'api.log'}"
                )
            time.sleep(0.5)
        raise SystemExit(
            f"the API did not answer on port {self.port} in {API_READY_SECONDS} seconds"
        )

    def start_worker(self) -> None:
        self.procs.append(self._spawn([str(PY), "-m", "p2p.cli", "worker"], "worker"))

    def check_sign_in(self) -> None:
        """The app and the logins are the same run: a mismatch here is this script's setup, not the screen's."""
        import json
        import urllib.error
        import urllib.request

        box = credentials(REPO / ".dev-credentials")
        email, password = box.get("admin2", ("", ""))
        body = json.dumps({"email": email, "password": password}).encode()
        request = urllib.request.Request(
            f"{self.url}/api/auth/login",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as res:
                if res.status == 200:
                    return
                raise SystemExit(
                    f"the app on {self.url} answered a sign-in with {res.status}"
                )
        except urllib.error.HTTPError as exc:
            raise SystemExit(
                f"the app on {self.url} refused the login this run wrote ({exc.code}): "
                "the two are not looking at the same company database"
            ) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise SystemExit(
                f"the app on {self.url} did not answer a sign-in: {exc}"
            ) from exc

    def stop_all(self) -> None:
        """Stop this run's own processes: the worker and API it started, and anything left on its port."""
        for proc in reversed(self.procs):
            self._kill_tree(proc.pid)
        self.procs.clear()
        for log in self._logs:
            with contextlib.suppress(Exception):
                log.close()
        self._logs.clear()
        self._kill_port()

    def _http_alive(self) -> bool:
        import urllib.error
        import urllib.request

        try:
            with urllib.request.urlopen(f"{self.url}/api/health", timeout=2) as res:
                return res.status == 200
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            return False

    def _spawn(self, command: list[str], what: str) -> subprocess.Popen:
        log = (self.log_dir / f"{what}.log").open("wb")
        self._logs.append(log)
        return subprocess.Popen(
            command,
            cwd=BACKEND,
            env=self.env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )

    def _log_path(self, what: str) -> Path:
        return self.log_dir / f"{re.sub(r'[^A-Za-z0-9]+', '-', what).strip('-')}.log"

    def _stream(self, command: list[str], what: str) -> None:
        """Run a command to the end; its output goes to the log file and, when it fails, to the screen."""
        log_path = self._log_path(what)
        with log_path.open("wb") as log:
            done = subprocess.run(
                command,
                check=False,
                cwd=BACKEND,
                env=self.env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        if done.returncode != 0:
            text = log_path.read_text(encoding="utf-8", errors="replace")
            tail = "\n".join(text.strip().splitlines()[-25:])
            raise SystemExit(f"{what} failed ({done.returncode}):\n{tail}")

    def _kill_port(self) -> None:
        for pid in self._pids_on_port():
            self._kill_tree(pid)

    def _pids_on_port(self) -> list[int]:
        """Whoever listens on this run's port — a leftover from an earlier walk, never the shared app on 8000."""
        found = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        pids = set()
        for line in found.splitlines():
            parts = line.split()
            if (
                len(parts) >= 5
                and parts[3] == "LISTENING"
                and parts[1].endswith(f":{self.port}")
            ):
                pids.add(int(parts[4]))
        return sorted(pids)

    @staticmethod
    def _kill_tree(pid: int) -> None:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"], check=False, capture_output=True
        )


# ----------------------------------------------------------------------------------------------------------------
# the browser: one person at a time, every step screenshotted, every failure recorded
# ----------------------------------------------------------------------------------------------------------------


def credentials(path: Path) -> dict[str, tuple[str, str]]:
    """The logins by the part of the address before @: `planner` -> (address, password). Passwords are never printed."""
    box: dict[str, tuple[str, str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and "@" in parts[0] and not parts[0].startswith("#"):
            box[parts[0].split("@")[0]] = (parts[0], parts[1])
    return box


class Walk:
    """The demo path, one act at a time. Every action is followed by a screenshot; every promise is checked."""

    def __init__(self, page, run: Run, box: dict[str, tuple[str, str]]) -> None:
        self.page = page
        self.run = run
        self.p = run.profile  # this company's people and figures
        self.box = box
        self.report = run.report
        self.shots = 0
        self.request_url = ""

    # ---- plumbing ----

    def _shot_name(self, name: str) -> Path:
        self.shots += 1
        return self.run.shots / f"{self.shots:02d}-{name}.png"

    def shot(self, name: str, *, full: bool = False, scroll: str | None = None) -> None:
        """Screenshot what the screen shows now; `scroll` brings a part of it to the top of the window first."""
        path = self._shot_name(name)
        if scroll:
            with contextlib.suppress(Exception):
                self.page.locator(scroll).first.evaluate(
                    "el => el.scrollIntoView({block: 'start'})"
                )
                self.page.evaluate(
                    "window.scrollBy(0, -96)"
                )  # clear of the fixed top bar
                self.page.wait_for_timeout(300)
        self.page.screenshot(path=str(path), full_page=full)
        self.report.shots.append(path)
        size = path.stat().st_size
        if size < 20 * 1024:
            self.report.problem(f"{path.name} is {size // 1024} KB: the page is blank")

    def text(self) -> str:
        """Everything the screen says, on one line, so a sentence split over tags still matches."""
        try:
            flat = re.sub(r"\s+", " ", self.page.locator("body").inner_text()).strip()
        except Exception:  # noqa: BLE001 - the page was changing under us: read it again on the next turn
            return ""
        return flat

    def says(self, needle: str) -> bool:
        """A needle is looked for in the screen as read: labels are drawn in capitals by the stylesheet, not by hand."""
        return needle.casefold() in self.text().casefold()

    def wait_text(self, needle: str, *, timeout: int = 15000, where: str = "") -> None:
        """Wait until the screen says it; fail the step with what it said instead."""
        deadline = time.monotonic() + timeout / 1000
        while time.monotonic() < deadline:
            if self.says(needle):
                return
            self.page.wait_for_timeout(150)
        raise StepFailed(
            f"{needle!r} never appeared on {where or self.page.url}"
            f"; the screen says: {self.text()[:400]!r}"
        )

    def must_show(self, *needles: str, where: str = "", timeout: int = 15000) -> None:
        """The sentences and figures this step must prove, one at a time, each recorded."""
        for needle in needles:
            self.wait_text(needle, timeout=timeout, where=where)
            self.report.proved(needle)

    def absent(self, needle: str, *, where: str = "") -> None:
        if self.says(needle):
            raise StepFailed(
                f"{needle!r} is on {where or self.page.url} and should not be"
            )

    def leaked_ids(self, *, where: str) -> None:
        """A person is named by a name, never by the row that holds them: 'user:2' on a screen is a note, not a pass."""
        found = sorted(set(re.findall(r"user:\d+", self.text())))
        if found:
            self.report.note(
                f"A person is named as {', '.join(found)} instead of by name: the chain keeps the user id a record "
                "was confirmed by, and plan_tracker._names_for_people reads org_user codes instead",
                where=where,
            )

    def _app_ready(self, timeout: int = 30000) -> None:
        """Wait until the app is signed in and its shell has drawn. A sign-in reloads the page under the browser, so
        every read here is retried rather than taken from the document that is going away."""
        deadline = time.monotonic() + timeout / 1000
        while time.monotonic() < deadline:
            try:
                ready = self.page.evaluate(
                    "() => {"
                    "  const overlay = document.getElementById('loginOverlay');"
                    "  const content = document.getElementById('appContent');"
                    "  return document.readyState !== 'loading'"
                    "    && !!content && content.children.length > 0"
                    "    && !!overlay && !overlay.classList.contains('open');"
                    "}"
                )
            except Exception:  # noqa: BLE001 - mid-reload: read the next document
                ready = False
            if ready:
                return
            self.page.wait_for_timeout(200)
        raise StepFailed(f"the app never finished loading its shell at {self.page.url}")

    def go(
        self,
        route: str,
        *,
        name: str | None = None,
        expect: str | None = None,
        full: bool = False,
    ) -> None:
        """Open a screen and take the screenshot of what loaded."""
        want = f"#/{route.strip('/')}"
        try:
            if self.page.evaluate("() => location.hash") == want:
                self.page.reload(
                    wait_until="domcontentloaded"
                )  # the same screen again: draw it afresh
            else:
                self.page.evaluate("(h) => { location.hash = h; }", want)
        except Exception as exc:
            raise StepFailed(f"could not open {want}: {type(exc).__name__}") from exc
        self._app_ready()
        if expect:
            self.wait_text(expect, where=f"#{route}")
        self.page.wait_for_timeout(300)
        self.shot(name or route.strip("/").replace("/", "-") or "screen", full=full)

    def press(
        self,
        selector: str,
        *,
        name: str,
        expect: tuple[str, ...] = (),
        timeout: int = 10000,
        settle: int = 400,
        scroll: str | None = None,
    ) -> None:
        """Press a control, wait for what it must make the screen say, then screenshot the result."""
        try:
            self.page.locator(selector).first.click(timeout=timeout)
        except Exception as exc:
            raise StepFailed(
                f"could not press {selector} on {name}: {type(exc).__name__}"
            ) from exc
        self.must_show(*expect, where=name, timeout=max(timeout, 30000))
        self.page.wait_for_timeout(settle)
        self.shot(name, scroll=scroll)

    def press_text(
        self,
        text: str,
        *,
        name: str,
        expect: tuple[str, ...] = (),
        timeout: int = 10000,
    ) -> None:
        """Press a button by its words (Test connection, Sync now) and screenshot what it did."""
        try:
            self.page.get_by_role("button", name=text, exact=True).first.click(
                timeout=timeout
            )
        except Exception as exc:
            raise StepFailed(
                f"could not press the button {text!r} on {name}: {type(exc).__name__}"
            ) from exc
        self.must_show(*expect, where=name, timeout=max(timeout, 30000))
        self.page.wait_for_timeout(400)
        self.shot(name)

    def login(self, who: str) -> None:
        """Sign in as one of the demo's people: a new sign-in starts the app afresh."""
        email, password = self.box[who]
        self.page.goto(f"{self.run.url}/", wait_until="domcontentloaded")
        self.page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
        self.page.goto(f"{self.run.url}/", wait_until="domcontentloaded")
        try:
            self.page.locator("#loginEmail").wait_for(state="visible", timeout=20000)
            self.page.fill("#loginEmail", email)
            self.page.fill("#loginPassword", password)
            with self.page.expect_response(
                lambda r: "/api/auth/login" in r.url, timeout=20000
            ) as answered:
                self.page.locator("#loginButton").click()
            status = answered.value.status
            if status != 200:
                said = ""
                with contextlib.suppress(Exception):
                    said = self.page.locator("#loginError").inner_text()
                raise StepFailed(
                    f"{who} ({email}): the sign-in answered {status} {said}".strip()
                )
            self._app_ready()
        except StepFailed:
            raise
        except Exception as exc:
            raise StepFailed(
                f"{who} ({email}) could not sign in: {type(exc).__name__} {exc}"
            ) from exc
        self.page.wait_for_timeout(500)

    # ---- act 1: the data comes from the ERP (the company's ERP administrator) ----

    def act_erp(self) -> None:
        self.login(self.p.erp_admin)
        self.go("erp", name="erp-connection", expect="ERP connection")
        self.must_show(
            "SAP S/4HANA (simulated)",
            "Simulated",
            "Connected",
            where="the ERP connection",
        )

        self.press("#erpTest", name="erp-tested", expect=("Connection test passed",))

        self.press(
            "#erpSync",
            name="erp-synced",
            expect=(
                # the second sync finds everything it already has: nothing new, and it says so
                *self.p.sync,
            ),
            settle=700,
        )
        self.must_show(*self.p.sync_cards, where="the sync cards")

        self.go("items", name="items", expect="Source: ERP (simulated)")
        self.must_show(*self.p.items, where="Items")

        self.go("boms", name="boms", expect="Every bill of materials the ERP sends")
        self.must_show(*self.p.boms, where="the bills of materials")
        if self.p.bom_parent:
            self.page.locator("button.bom-toggle", has_text=self.p.bom_parent).first.click()
            for sentence in self.p.bom_lines:
                self.wait_text(sentence, where=f"the {self.p.bom_parent} bill of materials")
            self.page.wait_for_timeout(500)
            self.shot("boms-open", scroll=f"tr[data-parent='{self.p.bom_parent}']")

        self.go("locations", name="locations", expect="Locations")
        self.must_show(*self.p.locations, where="Locations")

    # ---- act 2: the planner runs MRP ----

    def act_mrp(self) -> None:
        self.login(self.p.planner)
        self.go("mrp", name="mrp", expect="MRP")
        self.must_show("No MRP run yet", where="MRP before the run")

        self.press(
            "#mrpRunBtn",
            name="mrp-run",
            expect=self.p.mrp_run,
            timeout=20000,
            settle=800,
            scroll="#mrpSummary",
        )
        # the summary strip: the label, the figure and what it counts, then the planned quantity by unit. The
        # planned totals come from the dataset's own worked oracle, not from a document that can drift.
        self.must_show(*self.p.mrp_summary, where="the summary strip")
        for unit, total in planned_totals(self.p.tenant).items():
            self.must_show(f"{total} {unit}", where=f"the planned quantity in {unit}")
        self.must_show(*self.p.mrp_story, where="the plan's story on the netting table")

        self.press(
            "#mrpReleaseBtn",
            name="mrp-release-confirm",
            expect=(self.p.release_confirm,),
        )
        self.press(
            "#mrpReleaseGo",
            name="mrp-released",
            expect=self.p.release,
            timeout=30000,
            settle=800,
            scroll="#mrpRelease",
        )

        self.go("plan-tracker", name="tracker", expect="Plan to RFQ")
        self.must_show("plan line", where="Plan to RFQ")
        self.must_show(self.p.release[0], where="the plan line's store check")
        self.leaked_ids(where="Plan to RFQ")

    # ---- act 3: the store answers ----

    def act_store(self) -> None:
        self.login(self.p.store)
        self.go("store-check", name="store-check", expect="Store check")
        self.must_show(*self.p.store_list, where="the store check list")

        self.page.locator('a[href="#/store-check/SC-000001"]').first.click()
        self.wait_text("Confirm: set this aside", where="the check")
        self.page.wait_for_timeout(900)
        self.shot("store-check-open")
        self.must_show(*self.p.store_open, where="the check's line")

        self.press(
            "#scConfirm",
            name="store-check-confirmed",
            expect=self.p.store_confirm,
            timeout=30000,
            settle=800,
        )

        self.go("shortages", name="shortages", expect="Shortages")
        self.must_show(*self.p.shortages, where="Shortages")

    # ---- act 4: the request and its approval ----

    def act_request(self) -> None:
        self.login(self.p.requester)
        self.go("requisitions", name="requests", expect="Requests")
        self.must_show(self.p.request_no, where="Requests")
        self.must_show(self.p.request_total, where="the request's amount in the list")

        self.page.locator(
            'tr[data-id^="REQ-"]', has_text=self.p.request_no
        ).first.click()
        self.wait_text("Automatic restock", where="the request")
        self.page.wait_for_timeout(900)
        self.request_url = self.page.url
        self.shot("request-open")
        self.must_show(self.p.request_total, where="the request")
        self.must_show(self.p.cost_centre, where="the cost centre")

        self.press(
            "#submitBtn",
            name="request-submitted",
            expect=self.p.submit,
            settle=800,
        )
        self.absent("Submit for approval", where="a submitted request")

    def act_approve(self) -> None:
        """Each approver in the profile's order, on the same request: the screen says who it waits on next."""
        for who, expect in self.p.approvals:
            self.login(who)
            self.page.goto(self.request_url, wait_until="domcontentloaded")
            self._app_ready()
            self.page.wait_for_timeout(700)
            self.shot(f"request-approver-{who}")
            self.must_show("Approve", where=f"{who}'s decision")
            self.press("#approveBtn", name=f"request-approved-{who}", expect=expect, settle=800)

    def wait_for_rfqs(self) -> None:
        """Wait for the worker to turn the approved request into quotation requests (nothing is sent until a buyer).

        An RFQ number on the plan line's RFQ stage is the proof the worker made one. Two things that stage cannot say
        yet are noted rather than failed, because they are the service's shape, not this screen's.
        """
        self.login(self.p.planner)
        deadline = time.monotonic() + WORKER_WAIT_SECONDS
        while time.monotonic() < deadline:
            self.page.evaluate("() => { location.hash = '#/plan-tracker'; }")
            self._app_ready()
            self.page.reload(wait_until="domcontentloaded")
            self._app_ready()
            self.wait_text("plan line", where="Plan to RFQ", timeout=20000)
            found = re.search(r"RFQ-\d{4}-\d{5}", self.text())
            if found:
                self.page.wait_for_timeout(500)
                self.shot("tracker-rfq")
                self.must_show(found.group(0), where="the plan line's RFQ stage")
                named = sorted(set(re.findall(r"RFQ-\d{4}-\d{5}", self.text())))
                if len(named) > 1:
                    self.report.note(
                        "One request answered by more than one RFQ: the Plan to RFQ stage keeps the newest only, so "
                        "it shows " + ", ".join(named) + " together rather than the one carrying most of the lines "
                        "(plan_tracker._rfqs keeps the first row, ordered newest first)",
                        where="Plan to RFQ",
                    )
                if any(
                    note.strip().startswith("Now: RFQ") and "waiting for" not in note
                    for note in self.page.locator("#ptBody .pfs-note").all_inner_texts()
                ):
                    self.report.note(
                        "The RFQ stage says 'Now: RFQ' and names nobody: a draft RFQ made by the worker has no buyer "
                        "on it, so the tracker has nobody to wait on (plan_tracker.stages, the draft branch)",
                        where="Plan to RFQ",
                    )
                self.leaked_ids(where="Plan to RFQ")
                return
            self.page.wait_for_timeout(2000)
        raise StepFailed(
            f"the worker made no RFQ for the request in {WORKER_WAIT_SECONDS} seconds"
        )

    # ---- act 5: the buyer has an RFQ ready ----

    def act_buyer(self) -> None:
        self.login("buyer")
        self.go("rfqs", name="rfqs", expect="Quotations")
        self.must_show(*self.p.rfqs, where="Quotations")

        self.page.locator(f'tr[data-id="{self.p.rfq_no}"]').first.click()
        self.wait_text(self.p.rfq_supplier, where="the RFQ")
        self.page.wait_for_timeout(900)
        self.shot("rfq-open")
        self.must_show(*self.p.rfq_open, where="the RFQ")
        # the plan line the RFQ answers is drawn above it: it must name this RFQ, not a brother made from the same
        # request (a service question, noted rather than failed: see plan_tracker._rfqs)
        strip = self.page.locator("#rfqPlan").inner_text()
        others = [
            no for no in re.findall(r"RFQ-\d{4}-\d{5}", strip) if no != self.p.rfq_no
        ]
        if others:
            self.report.note(
                "The Plan to RFQ strip on an RFQ's own page names "
                + ", ".join(sorted(set(others)))
                + f" instead of the RFQ being looked at ({self.p.rfq_no}): one request answered by two RFQs, and the "
                "tracker keeps the newest only",
                where=self.p.rfq_no,
            )
        self.leaked_ids(where="the RFQ's plan strip")

        preview = self.page.locator(".rfqPreview").first
        addressed = preview.get_attribute("data-name") or ""
        preview.click()
        self.wait_text("will receive", where="the letter's preview", timeout=20000)
        self.page.wait_for_timeout(700)
        self.shot("rfq-preview", scroll="#rfqPreview")
        self.must_show(
            "Subject:", "Attached", "KB", where="the letter and its attachments"
        )
        if self.p.rfq_preview:
            self.must_show(*self.p.rfq_preview, where="the PDF and the Excel quote form")
        self.must_show("Please reply by", where="when the supplier answers")
        if addressed:
            self.must_show(
                f"What {addressed} will receive", where="the letter's addressee"
            )
        self.must_show(self.p.rfq_no, where="the letter's own number")

    # ---- the same screens on the two displays the review names ----

    def act_wide(self) -> None:
        for width in (1280, 1440):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.login(self.p.planner)
            self.go("mrp", name=f"mrp-{width}", expect="MRP-2627-0001")
            self.must_show(*self.p.mrp_summary, where=f"the summary strip at {width} px")
            self.go("plan-tracker", name=f"tracker-{width}", expect="Plan to RFQ")
            self.must_show(self.p.release[0], where=f"the plan line's store check at {width} px")

    # ---- the whole path ----

    def run_all(self) -> None:
        """Every act, and every act must have proved at least one sentence or figure: a profile cannot go quiet."""
        acts = (
            self.act_erp,
            self.act_mrp,
            self.act_store,
            self.act_request,
            self.act_approve,
            self.wait_for_rfqs,
            self.act_buyer,
            self.act_wide,
        )
        for act in acts:
            proved = len(self.report.checks)
            act()
            if len(self.report.checks) == proved:
                raise StepFailed(f"{act.__name__} checked nothing on screen")


# ----------------------------------------------------------------------------------------------------------------
# starting the browser, watching it, and reporting
# ----------------------------------------------------------------------------------------------------------------

# The walk's path has no expected refusal: a 4xx here is a bug on the screen. A refusal this walk learns to expect
# (a rule that should turn a request down, say) is added here, with the step that proves it happened on purpose.
EXPECTED_REFUSALS: tuple[str, ...] = ()


def watch(page, report: Report, url: str) -> None:
    """Every console error, page error and failed request, recorded as it happens."""

    def on_console(message) -> None:
        if message.type == "error":
            report.problem(f"console error: {message.text[:200]}")

    def on_page_error(error) -> None:
        report.problem(f"page error: {str(error)[:200]}")

    def on_response(response) -> None:
        if response.status < 400:
            return
        path = response.url.split(url)[-1] or response.url
        if any(refusal in path for refusal in EXPECTED_REFUSALS):
            return
        report.problem(f"{response.status} {response.request.method} {path}")

    page.on("console", on_console)
    page.on("pageerror", on_page_error)
    page.on("response", on_response)


def build_run(
    profile: WalkProfile,
    args: argparse.Namespace,
    *,
    control_db: str,
    prefix: str,
    port: int,
    shots: Path,
) -> Run:
    """This run's databases, secrets and settings; no `.env` of the demo build is touched."""
    import base64
    import hashlib

    shots.mkdir(parents=True, exist_ok=True)
    for old in shots.glob(
        "[0-9][0-9]-*.png"
    ):  # this walk's own screenshots from an earlier run
        old.unlink()
    log_dir = (
        shots.parent / "logs" / profile.company if args.all else shots.parent / "logs"
    )
    log_dir.mkdir(parents=True, exist_ok=True)

    url = args.url or f"http://127.0.0.1:{port}"
    run = Run(
        control_db=control_db,
        prefix=prefix,
        port=port,
        profile=profile,
        shots=shots,
        keep_db=args.keep_db,
        headed=args.headed,
        url=url,
        log_dir=log_dir,
    )
    stamp = hashlib.sha256(f"{control_db}:{port}".encode()).digest()
    run.env = {
        **{
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("P2P_", "CONTROL_DATABASE", "APP_DATABASE"))
        },
        "P2P_TENANT_DB_PREFIX": prefix,
        "APP_DATABASE_USER": f"{control_db}_app",
        "APP_DATABASE_PASSWORD": f"walk-{stamp.hex()[:20]}",
        "TENANT_SECRET_KEY": base64.urlsafe_b64encode(
            hashlib.sha256(stamp + b"tenant").digest()
        ).decode(),
        "JWT_SECRET": hashlib.sha256(stamp + b"jwt").hexdigest(),
        "PUBLIC_BASE_URL": run.url,
        "SMTP_HOST": os.environ.get("SMTP_HOST", "127.0.0.1"),
        "SMTP_PORT": os.environ.get("SMTP_PORT", "1025"),
        "MAILPIT_URL": os.environ.get("MAILPIT_URL", "http://127.0.0.1:8025"),
        "EXTRA_MODULES": "",
        "DEV_SUPERADMIN": "false",
        "PYTHONIOENCODING": "utf-8",
    }
    return run


def shots_folder(company: str, args: argparse.Namespace) -> Path:
    """`--all` gives each company its own folder under the one `--shots` names; a single walk uses it as given."""
    base = Path(args.shots) if args.shots else default_shots()
    return base / company if args.all else base


def company_settings(
    company: str, args: argparse.Namespace, index: int
) -> tuple[str, str, int]:
    """Each company in `--all` gets its own control database, tenant prefix and port: nothing is shared."""
    if not args.all:
        return args.control_db, args.prefix, args.port
    if index == 0:
        return args.control_db, args.prefix, args.port
    stem = args.control_db.removesuffix("_ctl")
    return f"{stem}_{company}_ctl", f"{args.prefix}{company}_", args.port + index



def walk_browser(run: Run) -> None:
    """Open the browser, walk the path once, and let every problem it found stand."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit(
            "playwright is not in backend/.venv: pip install playwright (then `playwright install chromium`)"
        )

    box = credentials(REPO / ".dev-credentials")
    pages = sync_playwright().start()
    try:
        browser = pages.chromium.launch(headless=not run.headed)
    except Exception as exc:  # noqa: BLE001
        pages.stop()
        raise SystemExit(
            f"chromium did not start ({exc}); run `python -m playwright install chromium`"
        )
    try:
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.set_extra_http_headers({"Cache-Control": "no-cache", "Pragma": "no-cache"})
        watch(page, run.report, run.url)
        walk = Walk(page, run, box)
        walk.run_all()
    finally:
        browser.close()
        pages.stop()


def walk_one(profile: WalkProfile, args: argparse.Namespace, index: int) -> int:
    """Walk one company on its own databases, API and worker. 0 passed, 1 something on screen is wrong, 2 no walk."""
    control_db, prefix, port = company_settings(profile.company, args, index)
    run = build_run(
        profile,
        args,
        control_db=control_db,
        prefix=prefix,
        port=port,
        shots=shots_folder(profile.company, args),
    )
    own_api = args.url is None  # a walk of someone else's app starts and stops nothing
    print(
        f"\n== {profile.company} on {run.url}; databases {control_db} / {prefix}*; "
        f"screenshots to {run.shots}; logs to {run.log_dir}"
    )

    code = 0
    try:
        if own_api:
            # this run's own company, its own API and worker; a walk of an app that is already up touches nothing
            run.make_databases()
            if not args.no_reset:
                print(
                    f"rebuilding {profile.tenant} from the simulated ERP "
                    f"(demo reset {profile.tenant} --mrp)"
                )
                run.build_company()
            run.start_api()
            run.start_worker()
            run.check_sign_in()
        else:
            print("walking the app that is already running; its databases are its own")
        walk_browser(run)
    except StepFailed as exc:
        run.report.problem(f"a step failed: {exc}")
    except SystemExit as exc:
        if exc.code == 0:
            raise
        print(f"\nthe walk could not run: {exc}", file=sys.stderr)
        code = 2
    finally:
        run.stop_all()
        if own_api and not run.keep_db:
            run.drop_databases()

    report = run.report
    print(f"\n{len(report.shots)} screenshots in {run.shots}")
    print(f"{len(report.checks)} sentences and figures on the screen")
    if report.notes:
        print(f"\n{len(report.notes)} notes for the owner:")
        for line in report.notes:
            print("-", line)
    if report.problems:
        print(f"\n{len(report.problems)} problems:")
        for line in report.problems:
            print("-", line)
        return 1
    print("no console error, no page error, no failed request, no blank screenshot")
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Walk the ERP -> MRP -> RFQ demo with a screenshot per step, for one demo company or all."
    )
    parser.add_argument(
        "--url",
        help="the app to walk as it stands (default: this run's own company, API and worker on its own port)",
    )
    parser.add_argument(
        "--shots",
        help="where the screenshots go (default: planning/agent-logs/overnight/screens; "
        "with --all, one folder per company underneath)",
    )
    parser.add_argument(
        "--company",
        help=f"the demo company to walk ({', '.join(WALK_PROFILES)}; default: apex)",
    )
    parser.add_argument(
        "--tenant",
        help="the same as --company, by its older name; kept for scripts that pass it",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="walk every company that has a profile, one after the other, each on its own databases and port",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"the API's port (default: {DEFAULT_PORT}; with --all, each company after the first takes the next one)",
    )
    parser.add_argument(
        "--control-db", default="p2p_on_walk_ctl", help="this run's control database"
    )
    parser.add_argument(
        "--prefix", default="pow_", help="this run's company-database prefix"
    )
    parser.add_argument(
        "--no-reset",
        action="store_true",
        help="walk the company as it is, without a rebuild",
    )
    parser.add_argument(
        "--keep-db",
        action="store_true",
        help="leave this run's databases for inspection",
    )
    parser.add_argument("--headed", action="store_true", help="show the browser")
    args = parser.parse_args(argv)

    if args.all and args.url:
        parser.error("--all builds and rebuilds its own companies; it cannot walk an app that is already running")
    if args.all and (args.company or args.tenant):
        parser.error("--all walks every company; give --company or --tenant instead")
    if args.company and args.tenant and args.company != args.tenant:
        parser.error("--company and --tenant name different companies")
    if args.all:
        # a catalog company nobody has written a path for stops the set, by name, instead of being skipped quietly
        missing = missing_profiles()
        if missing:
            raise no_profile(missing[0])
        companies = list(WALK_PROFILES)
    else:
        companies = [args.company or args.tenant or "apex"]
    # a company with a catalog but no path is refused here, by name, before any database is touched
    profiles = [profile_for(company) for company in companies]

    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    with contextlib.suppress(
        Exception
    ):  # the console on Windows is not UTF-8: the rupee sign in a check must print
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, str(BACKEND))

    results = [walk_one(profile, args, index) for index, profile in enumerate(profiles)]

    print("\n== the walks ==")
    for profile, code in zip(profiles, results, strict=True):
        outcome = {0: "pass", 1: "FAIL: something on screen is wrong", 2: "could not run"}[code]
        print(f"  {profile.company:12} {outcome}")
    missing = missing_profiles()
    print(
        "  catalog companies with no walk profile: "
        + (", ".join(missing) if missing else "none")
    )

    if any(code == 1 for code in results):
        return 1
    if any(code == 2 for code in results):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
