"""Shared pieces of the evals: results, a company built from the generated dataset, a fake mail server, readers for the
raw dataset (so the oracles never touch the platform's own code), and a few small helpers."""

import contextlib
import csv
import json
import os
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar

import env
from p2p.platform import mail, reference, routing, tenants, users
from sqlalchemy import text
from sqlalchemy.orm import Session

ROOT = env.ROOT
DATASET = ROOT / "data" / "datasets" / os.environ.get("P2P_EVAL_DATASET", "apex-v1")  # the main demo company
PASSWORD = "correct horse battery"
TODAY = date(2026, 11, 6)  # a Friday, a working day a week after the datasets' cutoff


# ---- results ----------------------------------------------------------------------------------


@dataclass
class Finding:
    severity: str  # high, medium or low
    text: str


@dataclass
class Outcome:
    """What one eval found. `passed` is decided by the eval from its own thresholds."""

    passed: bool
    metrics: dict[str, Any] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    latest: ClassVar["Outcome | None"] = None  # the newest one made: what an eval that crashes had found by then

    def __post_init__(self) -> None:
        Outcome.latest = self

    def find(self, severity: str, message: str) -> None:
        self.findings.append(Finding(severity, message))
        if severity in ("high", "medium"):
            self.passed = False


@dataclass
class Ctx:
    live: bool = False  # call the real models in the AI evals
    quick: bool = False  # smaller samples
    only: set[str] = field(default_factory=set)
    cache: dict[str, Any] = field(default_factory=dict)  # things several evals share (a built company, a pipeline run)


# ---- the raw dataset (what the oracles read) --------------------------------------------------


def rows(folder: str, name: str, dataset: Path = DATASET) -> list[dict[str, str]]:
    with (dataset / folder / f"{name}.csv").open(encoding="utf-8-sig", newline="") as f:
        found = list(csv.DictReader(f))
    if name == "price_record":  # a draft price version is not in force until a second person activates it (D48)
        found = [r for r in found if r.get("status", "active") != "draft"]
    return found


def location(dataset: Path = DATASET) -> str:
    """The company's first location (the demo companies each have one)."""
    return rows("master", "location", dataset)[0]["code"]


def demo_company(dataset: Path = DATASET) -> Any:
    """The demo company whose profile made the dataset (its chain roles and settings that are not master data)."""
    from p2p.platform import demo

    return demo.company(json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))["profile"])


def department(dataset: Path = DATASET) -> str:
    """The department whose head approves the requests made from stock levels."""
    return str(demo_company(dataset).replenishment_department)


def requester(dataset: Path = DATASET) -> tuple[str, str]:
    """(code, name) of the first person whose only job is to ask for things."""
    roles: dict[str, set[str]] = {}
    for r in rows("master", "user_role", dataset):
        roles.setdefault(r["user_code"], set()).add(r["role"])
    alone = [c for c, held in roles.items() if held == {"requester"}]
    # Apex has no one who only asks: Operations raises the requests
    code = min(alone or [c for c, held in roles.items() if "operations" in held])
    return code, next(u["name"] for u in rows("master", "user", dataset) if u["code"] == code)


def busiest_category(dataset: Path = DATASET) -> str:
    """The category with the most approved suppliers, so that a quotation request can ask several."""
    approved = [r["category_code"] for r in rows("master", "supplier_category", dataset)]
    return max(sorted(set(approved)), key=approved.count)


def D(value: str | float | Decimal | None, default: str = "0") -> Decimal:
    return Decimal(str(value)) if value not in (None, "") else Decimal(default)


# ---- fake mail --------------------------------------------------------------------------------


class Outbox:
    """Stands in for the mail server, so the evals never send anything."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_email(self, to: str, subject: str, body: str, **kw: Any) -> str:
        self.sent.append({"to": to, "subject": subject, "body": body, **kw})
        return str(kw.get("message_id"))


def capture_mail() -> Outbox:
    box = Outbox()
    mail.send_email = box.send_email  # type: ignore[assignment]
    return box


# ---- a company built from the dataset ---------------------------------------------------------

ROLES = ("Admin", "Requester", "Buyer", "Approver", "Store", "Quality", "AP", "Finance")


@dataclass
class World:
    slug: str
    db: Session
    logins: dict[str, int]  # role -> user id
    emails: dict[str, str]  # role -> email
    org_logins: dict[str, int]  # org person code -> user id (every org person with an approver role has a login)
    seconds_to_build: float = 0.0

    def headers(self, role: str) -> dict[str, str]:
        from p2p.platform.tokens import create_access_token

        return {"Authorization": f"Bearer {create_access_token(self.logins[role], self.slug, role)}"}

    def org_headers(self, code: str) -> dict[str, str]:
        from p2p.platform.tokens import create_access_token

        return {"Authorization": f"Bearer {create_access_token(self.org_logins[code], self.slug, 'Approver')}"}

    def org_login(self, code: str) -> int:
        """The login of an organisation person the rules name (the payment approver, Finance): made the first time it
        is asked for, under an address of this company's own, like the approvers above."""
        if code not in self.org_logins:
            person = next((p for p in rows("master", "user") if p["code"] == code), None)
            if person is None:
                return self.logins["Approver"]
            own = f"{code.lower()}.{uuid.uuid4().hex[:5]}@eval.example"
            self.db.execute(text("update org_user set email = :e where code = :c"), {"e": own, "c": code})
            self.db.commit()
            self.org_logins[code] = users.create_user(self.slug, own, PASSWORD, person["name"], "Finance")
        return self.org_logins[code]

    def role_headers(self, role: str) -> dict[str, str]:
        """A token for a role whose work an eval drives but whose login the world above does not make (the Planner):
        made the way the platform makes one, once."""
        from p2p.platform import users

        if role not in self.logins:
            own = f"{role.lower()}.{uuid.uuid4().hex[:6]}@eval.example"
            self.logins[role] = users.create_user(self.slug, own, PASSWORD, f"{role} Tester", role)
        return self.headers(role)


def build_world(prefix: str = "ev", *, with_stock: bool = True, dataset: Path = DATASET) -> World:
    """A company with the dataset's masters and stock history, a login for every role, and a login for every person in
    the organisation who may approve (found by email, so approval chains can be walked by real approvers)."""
    from p2p.masters.importer import import_masters
    from p2p.receiving.stock import import_movements

    started = time.monotonic()
    name = env.slug(prefix)
    assert tenants.create_tenant(name, load_reference=False).ok
    db = Session(routing.engine_for(name))
    reference.load_tds_sections(db)  # the tax-at-source table is data; no code fallback (rule 8)
    report = import_masters(db, dataset)
    assert report.rejected == [], report.rejected[:3]
    if with_stock:
        assert import_movements(db, dataset).rejected == []
    sfx = uuid.uuid4().hex[:5]
    emails = {r: f"{r.lower()}{sfx}@eval.example" for r in ROLES}
    logins = {r: users.create_user(name, emails[r], PASSWORD, f"{r} Tester", r) for r in ROLES}
    # the organisation's own people with the approver role get a login under their own address
    approver_codes = {  # Apex has a Manager where it had approvers: either decides what a chain asks of an approver
        r["user_code"] for r in rows("master", "user_role", dataset) if r["role"] in ("approver", "manager")
    }
    org_logins: dict[str, int] = {}
    for person in rows("master", "user", dataset):
        if person["code"] in approver_codes and person["email"]:
            # a login's email is unique across every company, so each company gets its own address for the same person
            local, _, domain = person["email"].partition("@")
            own = f"{local}.{sfx}@{domain}"
            db.execute(
                text("update org_user set email = :e where code = :c"),
                {"e": own, "c": person["code"]},
            )
            org_logins[person["code"]] = users.create_user(name, own, PASSWORD, person["name"], "Approver")
    from p2p.platform import demo

    demo.configure(db, demo_company(dataset), name)  # who the chain roles are, and who approves planned requests
    return World(name, db, logins, emails, org_logins, round(time.monotonic() - started, 2))


def go_live(world: World) -> World:
    """Demand files load only at cutover or after go-live (D-04): a bare eval company goes live as a demo company does."""
    from p2p.platform import audit, company_state

    company_state.move(
        world.slug, "live", actor=audit.SYSTEM, reason="eval company made from its dataset", path="demo"
    )
    return world


@contextlib.contextmanager
def owner_session(slug: str) -> Iterator[Session]:
    """A session on a company's database as its owner (the app never signs in as the owner): for an eval that does what
    only the owner can, such as back-dating the insert-only setup history, or an oracle that reads."""
    engine = tenants.owner_engine(slug)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def timed(fn: Callable[[], Any]) -> tuple[Any, float]:
    t = time.monotonic()
    out = fn()
    return out, round(time.monotonic() - t, 3)


def pct(part: float, whole: float) -> float:
    return round(100 * part / whole, 2) if whole else 100.0


def _run_code(db: Session, run: str, uid: int) -> str | None:
    """The one-time code a small company's run needs whatever its value (one finance person signs): asked for, and read
    from the mail it sends. None when the run needs none."""
    from p2p.invoices import runs

    if not runs.needs_signoff_code(db, dict(db.execute(text("select * from payment_run where no = :r"), {"r": run}).mappings().one())):
        return None
    box, saved = Outbox(), mail.send_email
    mail.send_email = box.send_email  # type: ignore[assignment]
    try:
        runs.send_code(db, run, uid)
        db.commit()
    finally:
        mail.send_email = saved  # type: ignore[assignment]
    return next((str(m["body"]).split("code is ")[1][:6] for m in reversed(box.sent) if "code is" in str(m.get("body"))), None)


def approve_run(world: World, run: str) -> None:
    """Approve a run at every step by the person its rule names, with the code setting raised (the evals have no mailbox)."""
    from p2p.invoices import runs

    db = world.db
    db.execute(
        text(
            "insert into org_setting (key, value, description) values "
            "('payment_run_otp_above', '999999999.00', 'eval: no mailbox') "
            "on conflict (key) do update set value = '999999999.00'"
        )
    )
    # a company whose one finance person signs a run is always asked for a code (the Apex setting): the eval has no
    # mailbox, so for these approvals the run goes to the person its rule names, who is asked for no code
    single = db.execute(text("select value from org_setting where key = 'payment_run_single_signer'")).scalar()
    db.execute(text("update org_setting set value = 'false' where key = 'payment_run_single_signer'"))
    db.commit()
    try:
        for _ in range(5):
            page = runs.run_page(db, run)
            step = page["current"]
            if step is None:
                break
            uid = world.org_login(str(step["approver"]))
            runs.approve_step(db, run, uid, _run_code(db, run, uid))
            db.commit()
        if db.execute(text("select status from payment_run where no = :r"), {"r": run}).scalar_one() != "approved":
            raise AssertionError(f"{run} was not approved by the people its rule names")
    finally:
        db.execute(text("update org_setting set value = '0.00' where key = 'payment_run_otp_above'"))
        if single is not None:
            db.execute(text("update org_setting set value = :v where key = 'payment_run_single_signer'"), {"v": single})
        db.commit()


def confirm_tds(world: World) -> int:
    """The tax owner confirms every row waiting (the evals are about what comes after TDS, not the section decisions)."""
    from p2p.invoices import tds

    ids = [int(r[0]) for r in world.db.execute(text("select id from tds_entry where status = 'proposed'"))]
    if ids:
        tds.confirm(world.db, ids, world.logins["Finance"])
        world.db.commit()
    return len(ids)


def settle_run(world: World, run: str, on: date) -> list[str]:
    """Record each payment with a reference and settle it from a statement line (block 12: never marked paid).
    Returns the orders closed by this settlement."""
    from p2p.formulas.calendar import business_today, pin_today, today_is_pinned
    from p2p.invoices import bank_statement, settlement

    db, finance = world.db, world.logins["Finance"]
    pinned, before = today_is_pinned(), business_today()
    pin_today(on)  # the eval pays a run dated after the pinned day: the bank's own day for the value date
    try:
        last_audit = int(db.execute(text("select coalesce(max(id), 0) from audit_event")).scalar_one())
        pays = db.execute(text("select no, amount from payment where run_no = :r order by no"), {"r": run}).all()
        rows_ = ["date,utr,narration,debit,credit"]
        for n, (pay_no, amount) in enumerate(pays, start=1):
            utr = f"EVAL{on:%y%m%d}{n:08d}"
            settlement.record(db, str(pay_no), finance, utr=utr, value_date=on, evidence=None, tenant=world.slug)
            rows_.append(f"{on.isoformat()},{utr},NEFT {pay_no} EVAL,{amount},0.00")
        bank_statement.import_statement(db, "\n".join(rows_) + "\n", finance, today=on, tenant=world.slug)
        return [
            str(r[0])
            for r in db.execute(
                text(
                    "select distinct entity_id from audit_event where id > :i and action = 'po.close' order by 1"
                ),
                {"i": last_audit},
            )
        ]
    finally:
        pin_today(before if pinned else None)
