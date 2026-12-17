"""Is the company ready to cut over and to go live (task 7.3)? Read only.

Each check names what it needs and every problem it finds. A failed blocker stops the cutover (setup group) or the
go-live (both groups); a warning is shown and accepted. People are counted only when they could act today: an active
login whose profile was written, holding a role that grants the permission. Separation coverage asks, for every control
that needs a second person, whether each person who may start it has someone else who may finish it.

This is the one answer to "is the company set up": the setup checklist (`platform/checklist.py`) shows these same checks
and never decides anything of its own. The company's operating profile (`platform/profiles.py`) narrows them: an area its
profile says is optional is a warning, and one it says is hidden is not checked at all.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from p2p.approvals.rules import ApprovalRuleError, chain_roles, resolve_chain
from p2p.formulas.calendar import business_today
from p2p.formulas.words import count
from p2p.masters import suppliers
from p2p.platform import numbering, profiles, setting_changes, settings, tenants
from p2p.platform.control_models import AppUser, Tenant

GROUPS = ("all", "setup", "cutover")

# every document_type the platform numbers (a test reads every next_number call in backend/p2p and compares)
DOCUMENT_TYPES = (
    "budget_change",
    "goods_receipt",
    "invoice_booking",
    "material_request",
    "payment",
    "payment_run",
    "po",
    "production_order",
    "recovery_claim",
    "request",
    "rfq",
    "service_receipt",
    "supplier_return",
    "unordered_receipt",
)
# who may approve each kind of document the approval rules cover
APPROVE = {
    "request": "request.approve",
    "po": "po.approve",
    "po_amendment": "po.approve",
    "price_variance": "po.approve",
    "payment_run": "payment.approve",
    "payment_run_cosign": "payment.approve",  # who also signs a run when no signer is free of an item (owner, 12 Dec)
    "advance": "advance.approve",
    "supplier_activation": "supplier.activate",
    "forward_buy": "sourcing.route_approve",  # block 3: requests/forward_buy.py checks this permission
    "non_po_invoice": "invoice.approve",  # block 10: a bill without an order
    "short_close": "po.approve",  # block 13: orders/short_close.py checks this permission
}
ADMIN = ("admin.users", "admin.rules", "admin.settings")
# the five duties of one case, each by a different person (FR32, sod.DUTIES)
DUTIES = (
    ("requester", "request.create"),
    ("approver", "request.approve"),
    ("receiver", "grn.create"),
    ("invoice approver", "invoice.approve"),
    ("payer", "payment.approve"),
)


@dataclass(frozen=True)
class Separation:
    """A control that needs a second person: who may start it, who may finish it, and where the code enforces it."""

    code: str
    what: str  # what gets done, as in "<maker> could not get <what> done"
    makers: str  # a permission, or chain:<document> (the people the rules in force name for it)
    checkers: str
    enforced_in: tuple[str, ...]  # modules under backend/p2p


SEPARATION = (
    Separation("SEP-04", "a purchase order approved", "po.create", "chain:po", ("orders/workflow.py",)),
    Separation("SEP-05", "a supplier blocked or unblocked", "supplier.propose", "supplier.activate", ("masters/supplier_status.py", "platform/proposals.py")),
    Separation("SEP-06", "a supplier's bank account verified", "supplier.propose", "supplier.verify_bank", ("masters/suppliers.py",)),
    Separation("SEP-07", "a supplier's documents verified", "supplier.documents", "supplier.verify_docs", ("masters/documents_and_contracts.py", "sourcing/documents.py")),
    Separation("SEP-08", "a prospect's identity checked", "supplier.propose", "supplier.verify_docs", ("masters/prospects.py",)),
    Separation("SEP-09", "a contract or price version activated", "contract.manage", "contract.activate", ("masters/documents_and_contracts.py",)),
    Separation("SEP-10", "a market benchmark verified", "benchmark.enter", "benchmark.verify", ("sourcing/benchmarks.py",)),
    Separation("SEP-11", "a direct buy or a looser buying route agreed", "rfq.create", "sourcing.route_approve", ("sourcing/service.py",)),
    Separation("SEP-12", "goods received without an order approved", "grn.create", "grn.unordered_approve", ("receiving/unordered.py",)),
    Separation("SEP-13", "an invoice block released", "invoice.book", "invoice.approve", ("invoices/release.py", "invoices/non_po.py", "invoices/notes.py")),
    Separation("SEP-14", "a payment run approved", "payment.propose", "chain:payment_run", ("invoices/runs.py",)),
    Separation("SEP-15", "a bank match confirmed", "chain:payment_run", "payment.propose", ("invoices/bank_statement.py", "invoices/settlement.py")),
    Separation("SEP-16", "an inspection decided", "grn.create", "grn.inspect", ("receiving/goods.py",)),
    Separation("SEP-17", "an invoice price variance accepted", "invoice.book", "chain:price_variance", ("invoices/release.py",)),
    Separation("SEP-18", "a payment recorded by the person who approved its run", "payment.record", "chain:payment_run", ("invoices/settlement.py",)),
    Separation("SEP-19", "a payment settled by the person who approved its run", "chain:payment_run", "payment.record", ("invoices/settlement.py", "invoices/bank_statement.py")),
    Separation("SEP-20", "a changed bank account checked with the supplier", "supplier.propose", "payment.propose", ("invoices/bank_cooling.py",)),
)  # fmt: skip
# modules with a segregation-of-duties refusal that another check covers
COVERED_ELSEWHERE = {
    "approvals/workflow.py": "approvers (a requester never approves their own request)",
    "receiving/goods.py": "duties (requester, receiver and invoice approver differ)",
    "receiving/services.py": "duties (requester, receiver and invoice approver differ)",
    "receiving/reversal.py": "duties (neither the buyer, an approver nor the requester reverses a receipt)",
    "receiving/batches.py": "duties (the receiver never releases a batch, and a certificate is verified by someone who did not upload it)",
    "invoices/service.py": "duties (the one who asked, confirmed, received or inspected cannot approve the invoice, or withdraw its approval)",
}


@dataclass(frozen=True)
class Check:
    code: str
    group: str
    title: str
    severity: str  # blocker or warning
    ok: bool
    problems: list[str] = field(default_factory=list)
    link: str = ""
    applicability: str = profiles.MANDATORY  # what the company's operating profile says about this area

    def view(self) -> dict[str, Any]:
        return {
            "code": self.code, "group": self.group, "title": self.title, "severity": self.severity, "ok": self.ok,
            "problems": list(self.problems), "link": self.link, "applicability": self.applicability,
        }  # fmt: skip


@dataclass(frozen=True)
class Readiness:
    state: str
    checked_at: datetime
    checks: list[Check]
    ready: bool
    profile: str = profiles.DEFAULT

    @property
    def blockers(self) -> list[str]:
        return [c.code for c in self.checks if not c.ok and c.severity == "blocker"]

    def view(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "checked_at": self.checked_at.isoformat(),
            "ready": self.ready,
            "profile": self.profile,
            "blockers": sum(1 for c in self.checks if not c.ok and c.severity == "blocker"),
            "warnings": sum(1 for c in self.checks if not c.ok and c.severity == "warning"),
            "checks": [c.view() for c in self.checks],
        }


class People:
    """Who could act in the company today: logins (active, made completely) with a profile, their permissions, and the
    person in the organisation each one is (same email)."""

    def __init__(self, db: Session, slug: str) -> None:
        with tenants.control_session() as s:
            logins = {
                int(uid): str(email)
                for uid, email in s.execute(
                    select(AppUser.id, AppUser.email)
                    .join(Tenant, Tenant.id == AppUser.tenant_id)
                    .where(Tenant.slug == slug, AppUser.active, AppUser.provisioned_at.is_not(None))
                )
            }
        profiles = {int(r[0]): str(r[1]) for r in db.execute(text("select user_id, display_name from user_profile"))}
        self.names = {uid: profiles[uid] for uid in logins if uid in profiles}
        self.perms: dict[str, set[int]] = {}
        for uid, action in db.execute(
            text("select distinct ur.user_id, rp.action from user_role ur join role_permission rp on rp.role = ur.role")
        ):
            if int(uid) in self.names:
                self.perms.setdefault(str(action), set()).add(int(uid))
        self.org: dict[str, dict[str, Any]] = {
            str(r["code"]): dict(r)
            for r in db.execute(
                text(
                    "select code, name, email, designation, department_code, location_code, manager_code, active from org_user"
                )
            ).mappings()
        }
        by_email = {email: uid for uid, email in logins.items() if uid in self.names}
        self.login_of = {
            code: by_email[str(p["email"]).strip().lower()]
            for code, p in self.org.items()
            if p["active"] is not False and p["email"] and str(p["email"]).strip().lower() in by_email
        }

    def holding(self, action: str) -> set[int]:
        return set(self.perms.get(action, set()))

    def name(self, uid: int) -> str:
        return self.names.get(uid, str(uid))

    def names_of(self, uids: set[int]) -> str:
        return ", ".join(sorted(self.name(u) for u in uids))

    def person_name(self, code: str | None) -> str:
        return str(self.org[code]["name"]) if code and code in self.org else (code or "nobody")


def _rules(db: Session, on: date) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in db.execute(
            text(
                "select rule_code, document, approver_chain, department_code, coalesce(location_code, 'ANY') as location_code "
                "from approval_rule where effective_from <= :o and (effective_to is null or effective_to >= :o) "
                "order by document, min_value, rule_code"
            ),
            {"o": on},
        ).mappings()
    ]


def _one(db: Session, sql: str, **params: Any) -> str | None:
    row = db.execute(text(sql), params).first()
    return str(row[0]) if row and row[0] is not None else None


def _fixed_people(db: Session, role: str, location: str) -> list[tuple[str, str | None]]:
    """(where, person code) for a chain role whose person does not depend on who asks: by designation, the head of a named
    department, or the head of the rule's location (every location for a rule of any location). Empty for the others."""
    row = db.execute(text("select source, value from approver_role where role = :r"), {"r": role}).first()
    if row is None:
        return []
    source, value = row
    if source == "designation":
        return [
            (
                str(value),
                _one(db, "select code from org_user where designation = :d and active order by code limit 1", d=value),
            )
        ]
    if source == "department_head_of":
        return [(f"head of {value}", _one(db, "select head_user from department where code = :c", c=value))]
    if source == "location_head":
        locations = (
            [location]
            if location != "ANY"
            else [str(r[0]) for r in db.execute(text("select code from location order by code"))]
        )
        return [
            (f"head of {loc}", _one(db, "select head_user from location where code = :c", c=loc)) for loc in locations
        ]
    return []


def chain_people(db: Session, people: People, document: str, on: date) -> set[int]:
    """The logins the rules in force for a document name (fixed sources only) who may approve it."""
    may = people.holding(APPROVE.get(document, f"{document}.approve"))
    found: set[int] = set()
    for r in _rules(db, on):
        if r["document"] != document:
            continue
        if document == "price_variance" and str(r["approver_chain"]).strip() == "buyer":
            # the buyer band (owner decision 3 Dec): the order's buyer accepts a small variance
            buyers = people.holding("po.create")
            found |= {uid for _, code in _fixed_people(db, "buyer", r["location_code"])
                      if (uid := people.login_of.get(code or "")) in buyers}  # fmt: skip
            continue
        for role in chain_roles(str(r["approver_chain"]))[1]:
            for _, code in _fixed_people(db, role, r["location_code"]):
                uid = people.login_of.get(code or "")
                if uid in may:
                    found.add(uid)
    return found


def _holders(db: Session, people: People, who: str, on: date) -> set[int]:
    return chain_people(db, people, who.split(":", 1)[1], on) if who.startswith("chain:") else people.holding(who)


# ---- the checks ----------------------------------------------------------------------------------------------------


def _masters(db: Session, *, keeps_stock: bool) -> list[str]:
    problems = []
    n = int(db.execute(text("select count(*) from company")).scalar_one())
    if n != 1:
        problems.append(f"the company record is missing ({n} company rows; one is needed)")
    # a company whose profile keeps no stock (services and trading) is not asked for a place that holds it
    if keeps_stock and not db.execute(text("select 1 from location where is_stock_location limit 1")).first():
        problems.append("no location holds stock")
    if not db.execute(text("select 1 from item limit 1")).first():
        problems.append("no items")
    if not db.execute(text("select 1 from supplier where status = 'active' limit 1")).first():
        problems.append("no active supplier")
    series = {str(r[0]) for r in db.execute(text("select document_type from number_series"))} | set(
        numbering.DEFAULT_SERIES
    )
    problems += [f"no number series for {t.replace('_', ' ')}" for t in DOCUMENT_TYPES if t not in series]
    return problems


def _admins(db: Session, people: People) -> list[str]:
    """Someone may make each kind of control change (one administrator is enough since D60), and a director receives
    the email about every change."""
    problems = [f"{action}: nobody may make these changes" for action in ADMIN if not people.holding(action)]
    if setting_changes.director(db) is None:
        problems.append("No active contact with an email address for setting change notices")
    return problems


def _bands(db: Session, on: date) -> list[str]:
    from p2p.platform.setup_api import coverage_problems  # noqa: PLC0415 - the setup screens build on this module

    documents = sorted({str(r["document"]) for r in _rules(db, on)})
    return [p for d in documents for p in coverage_problems(db, d, on)]


def _approvers(db: Session, people: People, on: date) -> list[str]:
    """Every role of a rule in force is defined and names someone who may approve the document."""
    problems: list[str] = []
    defined = {str(r[0]): str(r[1]) for r in db.execute(text("select role, source from approver_role"))}
    for r in _rules(db, on):
        may = people.holding(APPROVE.get(r["document"], f"{r['document']}.approve"))
        for role in chain_roles(str(r["approver_chain"]))[1]:
            if role not in defined:
                problems.append(f"{r['rule_code']}: the role {role} is not defined in who approves")
                continue
            if defined[role] == "department_head":
                for code, head in db.execute(text("select code, head_user from department order by code")):
                    if people.login_of.get(str(head or "")) not in may:
                        problems.append(
                            f"{r['rule_code']}: {role} of {code} is {people.person_name(head)}, who may not approve it"
                        )
                continue
            for where, code in _fixed_people(db, role, r["location_code"]):
                if people.login_of.get(code or "") not in may:
                    problems.append(
                        f"{r['rule_code']}: {role} ({where}) is {people.person_name(code)}, who may not approve it"
                    )
    return list(dict.fromkeys(problems))


def _requesters(db: Session, people: People, on: date) -> list[str]:
    """Requesters for whom a request rule in force leaves nobody else to approve, or whose manager may not approve."""
    problems: list[str] = []
    may_ask = people.holding("request.create")
    may_approve = people.holding("request.approve")
    rules = [r for r in _rules(db, on) if r["document"] == "request" and not str(r["approver_chain"]).startswith("+")]
    managed = {str(r[0]) for r in db.execute(text("select role from approver_role where source = 'requester_manager'"))}
    for code, p in sorted(people.org.items()):
        if people.login_of.get(code) not in may_ask:
            continue
        for r in rules:
            roles = chain_roles(str(r["approver_chain"]))[1]
            if not roles or r["department_code"] not in ("ANY", p["department_code"]):
                continue
            if r["location_code"] not in ("ANY", p["location_code"]):
                continue
            try:
                resolve_chain(
                    db, roles, requester=code, department=p["department_code"], on_date=on, location=p["location_code"]
                )
            except ApprovalRuleError:
                problems.append(f"{p['name']}: a request in {r['rule_code']} has no one else to approve it")
                continue
            manager = p["manager_code"]
            if set(roles) & managed and manager and people.login_of.get(str(manager)) not in may_approve:
                problems.append(
                    f"{p['name']}: their manager {people.person_name(manager)} may not approve requests ({r['rule_code']})"
                )
    return list(dict.fromkeys(problems))


def _non_po_enabled(db: Session, on: date) -> bool:
    """Whether any category may be billed without an order on the date."""
    enabled = db.execute(
        text(
            "select count(*) from non_po_rule where enabled and effective_from <= :d "
            "and (effective_to is null or effective_to >= :d)"
        ),
        {"d": on},
    ).scalar_one()
    return bool(int(enabled))


def _non_po_rules(db: Session, people: People, on: date) -> list[str]:
    """A category that may be billed without an order needs a `non_po_invoice` approval row: otherwise its bills wait
    for a rule that does not exist (block 10, 10.3.2)."""
    if not _non_po_enabled(db, on):
        return []
    rows = db.execute(
        text(
            "select count(*) from approval_rule where document = 'non_po_invoice' and effective_from <= :d "
            "and (effective_to is null or effective_to >= :d)"
        ),
        {"d": on},
    ).scalar_one()
    if int(rows):
        return _non_po_owners(db, people, on)
    return ["a category may be billed without an order but no non_po_invoice approval rule is in force"]


def _non_po_owners(db: Session, people: People, on: date) -> list[str]:
    """A cost centre whose owner would authorise a bill and be the only person its approval rule names leaves that bill
    with no approver (one person never does both). Checked the way the bill is: the owner authorises, then the chain is
    resolved without them."""
    problems = []
    rows = db.execute(
        text(
            "select rule_code, approver_chain, department_code, coalesce(location_code, 'ANY') as location_code "
            "from approval_rule where document = 'non_po_invoice' and effective_from <= :d "
            "and (effective_to is null or effective_to >= :d) order by min_value, rule_code"
        ),
        {"d": on},
    ).mappings()
    chains = [(r, chain_roles(str(r["approver_chain"]))) for r in rows]
    for cc in db.execute(
        text(
            "select c.code, c.name, c.department_code, c.location_code, c.owner_user, d.head_user, "
            "(select u.manager_code from org_user u where u.code = c.owner_user) as owner_manager "
            "from cost_centre c left join department d on d.code = c.department_code "
            "where c.active order by c.code"
        )
    ).mappings():
        owners = [str(x) for x in (cc["owner_user"], cc["head_user"], cc["owner_manager"]) if x]
        where = f"cost centre {cc['code']} ({cc['name']})"
        if not owners:
            problems.append(f"{where} has no owner, so a bill on it has no one to authorise it")
            continue
        for rule, (adds, roles) in chains:
            if adds or not roles or rule["department_code"] not in ("ANY", cc["department_code"]):
                continue
            if rule["location_code"] not in ("ANY", cc["location_code"]):
                continue
            try:
                resolve_chain(
                    db, roles, requester=None, department=cc["department_code"], on_date=on,
                    location=cc["location_code"], exclude=frozenset({owners[0]}),
                )  # fmt: skip
            except ApprovalRuleError:
                problems.append(
                    f"{where}: its owner {people.person_name(owners[0])} would authorise a bill and is also the only "
                    f"approver {rule['rule_code']} names, so that bill has no approver: name another owner"
                )
    return problems


def _payment_coverage(db: Session, people: People, on: date) -> list[str]:
    """A warning when the people who approve runs also approve the price variances or non-PO bills: those invoices
    would be left out of every run by the payer check (12.1.4)."""
    payers = chain_people(db, people, "payment_run", on)
    if not payers:
        return []
    notice = [
        f"{people.name(code)} proposes, signs and records payment runs (allowed for a small team)"
        for code in sorted(payers & people.holding("payment.propose"), key=people.name)
        if _single_signer(db)
    ]
    others = chain_people(db, people, "price_variance", on)
    if _non_po_enabled(db, on):  # bills without an order exist only where a category may be billed so
        others |= chain_people(db, people, "non_po_invoice", on)
    shared = sorted(payers & others)
    cosign = db.execute(
        text(
            "select 1 from approval_rule where document = 'payment_run_cosign' and effective_from <= :d "
            "and (effective_to is null or effective_to >= :d) limit 1"
        ),
        {"d": on},
    ).first()
    # owner, 12 Dec: approving an order is a payer duty; with no co-signer rule such an item is never paid
    order_signers = [] if cosign else sorted(payers & chain_people(db, people, "po", on), key=people.name)
    return (
        [
            f"{people.name(code)} approves both a payment run and a price variance or non-PO bill: "
            "their invoices are left out of every run"
            for code in shared
        ]
        + [
            f"{people.name(code)} signs payment runs and also approves orders: the invoices of the orders they approved "
            "are left out of every run they sign alone; add a payment_run_cosign rule so another person signs too"
            for code in order_signers
        ]
        + notice
    )


# the run controls a small team's one finance person may hold together (setting payment_run_single_signer)
SINGLE_SIGNER_RULES = {"SEP-14", "SEP-15", "SEP-18", "SEP-19"}
# the inspection a store may do on what it received (setting receiver_may_inspect; the audit row says so, goods.inspect)
RECEIVER_INSPECTS_RULES = {"SEP-16"}


def _single_signer(db: Session) -> bool:
    from p2p.invoices import settlement  # noqa: PLC0415 - the setting's one reader

    return settlement.single_signer(db)


def _separation(db: Session, people: People, on: date) -> list[str]:
    problems: list[str] = []
    single = _single_signer(db)
    receiver_inspects = settings.value(db, "receiver_may_inspect", "false").strip().lower() == "true"
    for rule in SEPARATION:
        if single and rule.code in SINGLE_SIGNER_RULES:
            continue
        if receiver_inspects and rule.code in RECEIVER_INSPECTS_RULES:
            continue
        makers = _holders(db, people, rule.makers, on)
        if not makers:
            continue  # not in use
        checkers = _holders(db, people, rule.checkers, on)
        if not checkers:
            problems.append(f"nobody may check {rule.what} ({rule.code})")
            continue
        for maker in sorted(makers, key=people.name):
            if not checkers - {maker}:
                problems.append(
                    f"{people.name(maker)} could not get {rule.what} done ({rule.code}): the only people who may check "
                    f"it are {people.names_of(checkers)}"
                )
    return problems


def _matched(sets: list[set[int]]) -> bool:
    """Whether each set can be given a different person of its own (augmenting paths)."""
    owner: dict[int, int] = {}

    def place(i: int, seen: set[int]) -> bool:
        for uid in sorted(sets[i]):
            if uid in seen:
                continue
            seen.add(uid)
            if uid not in owner or place(owner[uid], seen):
                owner[uid] = i
                return True
        return False

    return all(place(i, set()) for i in range(len(sets)))


def _duties(people: People, *, match_rule_approves: bool = False) -> list[str]:
    """Five different people for the five duties of one case: a matching, not five counts. When the company lets the
    match rule approve a clean invoice (setting clean_match_approver = rule), the rule holds the invoice approver duty,
    so four people are enough; a blocked invoice is still released by a second person (SEP-13)."""
    duties = [(duty, action) for duty, action in DUTIES if not (match_rule_approves and duty == "invoice approver")]
    sets = [people.holding(action) for _, action in duties]
    if _matched(sets):
        return []
    held = "; ".join(f"{duty}: {people.names_of(s) or 'nobody'}" for (duty, _), s in zip(duties, sets, strict=True))
    names = ", ".join(d for d, _ in duties[:-1]) + " and " + duties[-1][0]
    count_words = {5: "five", 4: "four"}[len(duties)]
    return [f"no {count_words} different people for {names} ({held})"]


def _rule_approves_invoices(db: Session) -> bool:
    from p2p.invoices.service import CLEAN_MATCH_APPROVER  # noqa: PLC0415 - one setting name

    return settings.value(db, CLEAN_MATCH_APPROVER, "entered_by") == "rule"


def _pending(db: Session) -> list[str]:
    rows = db.execute(
        text(
            "select id, payload->>'area' as area, payload->>'key' as key from proposal where action = :a "
            "and status = 'pending' and (expires_at is null or expires_at > now()) "
            "and coalesce(payload->>'area', '') <> 'company' order by id"  # the go-live itself
        ),
        {"a": setting_changes.ACTION},
    ).all()
    return [
        f"a change to {str(area or '').replace('_', ' ')} {key or ''} waits for approval (proposal {pid})".replace(
            "  ", " "
        )
        for pid, area, key in rows
    ]


def _company_bank(db: Session) -> list[str]:
    found = db.execute(text("select 1 from company_bank_account limit 1")).first()
    return [] if found else ["the company has no bank account to pay from"]


def _supplier_bank(db: Session) -> list[str]:
    problems = [
        f"{code} cannot be paid: no verified bank account"
        for (code,) in db.execute(
            text(
                "select s.code from supplier s where s.status = 'active' and not exists (select 1 from supplier_bank_account b "
                "where b.supplier_code = s.code and b.verified) order by s.code"
            )
        )
    ]
    problems += [
        f"{name} ****{str(account)[-4:]} verified by a file, not by a person"
        for name, account in db.execute(
            text(
                "select coalesce(s.trade_name, s.legal_name, b.supplier_code), b.account_no from supplier_bank_account b "
                "left join supplier s on s.code = b.supplier_code where b.verified and b.verified_by is null "
                "order by b.supplier_code, b.account_no"
            )
        )
    ]
    if pending := suppliers.bank_verification_count(db):
        problems.insert(0, f"{count(pending, 'supplier bank account')} to verify")
    return problems


def _holidays(db: Session, on: date) -> list[str]:
    start = date(on.year if on.month >= 4 else on.year - 1, 4, 1)
    end = date(start.year + 1, 3, 31)
    found = db.execute(
        text("select 1 from ref_holiday where holiday_date between :a and :b limit 1"), {"a": start, "b": end}
    ).first()
    return [] if found else [f"no holidays for the financial year {start.year}-{(start.year + 1) % 100:02d}"]


def _cutover_import(db: Session) -> list[str]:
    row = db.execute(
        text("select id, rejected, control_ok from cutover_import where not dry_run order by id desc limit 1")
    ).first()
    if row is None:
        return ["the open documents have not been loaded yet"]
    problems = []
    if int(row[1]):
        problems.append(f"the last load left out {count(int(row[1]), 'row')}: correct them and load the files again")
    if not row[2]:
        problems.append("the last load does not match the old system's control totals")
    return problems


def _stock_position(db: Session) -> list[str]:
    opening = db.execute(text("select 1 from stock_opening limit 1")).first()
    imported = db.execute(text("select 1 from audit_event where action = 'stock.import' limit 1")).first()
    return [] if opening or imported else ["no opening stock and no stock history loaded"]


def _close_ready(db: Session) -> list[str]:
    """The rows month-end close and the export need (block 13, 3.2): the risk bands, 2B tolerance and ledger map."""
    problems = []
    if not db.execute(text("select 1 from approval_rule where document = 'short_close' limit 1")).first():
        problems.append("no short_close approval bands: every short close will need a person")
    if not db.execute(text("select 1 from tolerance where key = 'gstr2b_diff_abs' limit 1")).first():
        problems.append("no gstr2b_diff_abs tolerance: the comparison uses 1.00")
    if not db.execute(text("select 1 from ledger_map limit 1")).first():
        problems.append("no ledger map: the accounting export cannot be made")
    if not db.execute(text("select 1 from item_standard_price limit 1")).first():
        problems.append("no standard price versions: PPV cannot be measured")
    return problems


def _profile(db: Session) -> str:
    """The company's operating profile (a company made before profiles existed has none: the default answers for it)."""
    return _one(db, "select operating_profile from company limit 1") or profiles.DEFAULT


Runner = Callable[[Session, "People", str, date], list[str]]


@dataclass(frozen=True)
class Planned:
    """One check as the plan declares it: what it is called, and the function that finds its problems."""

    code: str
    group: str
    title: str
    severity: str
    link: str
    run: Runner


# Every check, in the order they run. `CODES` is read off this table, so a check added here is in the checklist too, and
# `platform/profiles.py` must answer for it (a test reads both catalogues).
def _draft_contracts(db: Session) -> list[str]:
    drafts = int(_one(db, "select count(*) from contract where status = 'draft'") or 0)
    return [f"{drafts} draft {'contract' if drafts == 1 else 'contracts'} loaded, not active yet."] if drafts else []


PLAN: tuple[Planned, ...] = (
    Planned("masters", "setup", "Master data loaded", "blocker", "#/integrations/erp?tab=master-data",
            lambda db, people, profile, on: _masters(db, keeps_stock=profiles.keeps_stock(profile))),
    Planned("masters", "setup", "Draft contracts", "warning", "#/contracts?tab=draft",
            lambda db, people, profile, on: _draft_contracts(db)),
    Planned("admins", "setup", "Administrator and contact for setting change notices", "blocker",
            "#/configuration/people-roles", lambda db, people, profile, on: _admins(db, people)),
    Planned("approval_bands", "setup", "Approval bands cover every value", "blocker", "#/configuration/approvals",
            lambda db, people, profile, on: _bands(db, on)),
    Planned("approvers", "setup", "Every approval role names someone who may approve", "blocker",
            "#/configuration/approvals", lambda db, people, profile, on: _approvers(db, people, on)),
    Planned("approvers", "setup", "Every requester has someone else to approve their requests", "warning",
            "#/configuration/approvals", lambda db, people, profile, on: _requesters(db, people, on)),
    Planned("non_po_rules", "setup", "Bills without an order have an approver", "warning",
            "#/configuration/buying-rules?tab=non-po-rules", lambda db, people, profile, on: _non_po_rules(db, people, on)),
    Planned("separation", "setup", "Every two-person control has a second person", "blocker",
            "#/configuration/people-roles?tab=roles", lambda db, people, profile, on: _separation(db, people, on)),
    Planned("duties", "setup", "Five different people for the five duties of a case", "blocker",
            "#/configuration/people-roles?tab=roles", lambda db, people, profile, on: _duties(people, match_rule_approves=_rule_approves_invoices(db))),
    Planned("pending_changes", "setup", "No control change waiting for approval", "blocker", "",
            lambda db, people, profile, on: _pending(db)),
    Planned("company_bank", "setup", "The company's bank account", "blocker", "#/integrations/erp?tab=master-data",
            lambda db, people, profile, on: _company_bank(db)),
    Planned("supplier_bank", "setup", "Suppliers can be paid", "warning", "",
            lambda db, people, profile, on: _supplier_bank(db)),
    Planned("payment_payers", "setup", "The people who pay are not the only approvers of what they pay", "warning",
            "#/configuration/approvals", lambda db, people, profile, on: _payment_coverage(db, people, on)),
    Planned("holidays", "setup", "Holidays of this financial year", "warning", "",
            lambda db, people, profile, on: _holidays(db, on)),
    Planned("close_ready", "setup", "Month-end close and the export have their rows", "warning",
            "#/budgets-period-close/period-close", lambda db, people, profile, on: _close_ready(db)),
    Planned("cutover_import", "cutover", "Open documents loaded and matching the control totals", "blocker",
            "", lambda db, people, profile, on: _cutover_import(db)),
    # a manufacturing company's store check starts from what is on its shelves: that is a blocker; a services and trading
    # company only trades stock where it keeps it, so its profile makes this a warning
    Planned("stock_position", "cutover", "Stock position loaded", "blocker", "",
            lambda db, people, profile, on: _stock_position(db)),
)  # fmt: skip
CODES = tuple(dict.fromkeys(p.code for p in PLAN))


def check(
    db: Session, slug: str, *, group: str = "all", on: date | None = None, profile: str | None = None
) -> Readiness:
    """Every check of the groups asked (all, setup or cutover), as the company's operating profile needs them."""
    if group not in GROUPS:
        raise ValueError(f"group must be one of {', '.join(GROUPS)}")
    from p2p.platform import company_state  # noqa: PLC0415 - company_state builds on what this module builds on

    on = on or business_today()
    profile = profile or _profile(db)
    people = People(db, slug)
    checks = []
    no_cutover = _one(db, "select value from app_setting where key = 'cutover_not_applicable'") == "true"
    for planned in PLAN:
        if group not in ("all", planned.group):
            continue
        if no_cutover and planned.code == "cutover_import":
            continue  # a company that began on the platform has no old system to load
        applicability = profiles.applies(profile, planned.code)
        if applicability == profiles.HIDDEN:
            continue
        severity = "warning" if applicability == profiles.OPTIONAL else planned.severity
        problems = planned.run(db, people, profile, on)
        checks.append(
            Check(
                planned.code,
                planned.group,
                planned.title,
                severity,
                not problems,
                problems,
                planned.link,
                applicability,
            )
        )
    ready = not any(not c.ok and c.severity == "blocker" for c in checks)
    return Readiness(company_state.state_of(slug), datetime.now(UTC), checks, ready, profiles.of(profile).code)
