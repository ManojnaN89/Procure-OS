"""Which approval rule applies to a request, and who the people in its chain are.

The rules are data (the approval_rule table, loaded from the company's master data): a value band, a document type, and
optionally a category, department, location and spend type, each with a version and the dates it is in force. Looking a
rule up is a plain query, so a decision can always be repeated: the request keeps the rule code and version it was decided
under, and each approval step keeps the rule row that put it there.

How rows combine (D36):
1. Only rows in force on the date, whose band holds the value (both ends included), and whose category, department,
   location and spend type are ANY or the request's own, are looked at.
2. A row whose chain does not start with '+' replaces: the most specific of them gives the chain. Specificity follows the
   setting `approval_precedence` (default category > department > location > spend type): a row naming a dimension earlier
   in that order beats any row that names only later ones. Two different rules that fit equally well are refused.
3. A row whose chain starts with '+' adds: its roles join the end of the chain (every such row that fits, most specific
   first). Added to an automatic band, the chain becomes just the added roles.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.money import PAISE, format_inr, format_short_inr
from p2p.platform import settings

# dimension -> column of approval_rule
DIMENSIONS = {
    "category": "category_code",
    "department": "department_code",
    "location": "location_code",
    "spend_type": "spend_type",
}
DEFAULT_PRECEDENCE = "category>department>location>spend_type"
BUYER_BAND_ERROR = "a buyer-only chain is allowed only in the lowest purchase order band, or in a price variance band"
# A price variance band whose chain is 'amend' is not accepted on the invoice: the order is amended or the supplier
# corrects the invoice (owner decision 3 Dec).
AMEND = "amend"


def buyer_band(document: str, min_value: Decimal) -> bool:
    """The first purchase order band (it covers zero or starts at the smallest positive amount), or any price variance
    band: there the buyer accepts a small variance on the invoice (owner decision 3 Dec)."""
    return document == "price_variance" or (document == "po" and Decimal(0) <= min_value <= Decimal("0.01"))


class ApprovalRuleError(Exception):
    """No rule fits, or the rule cannot be turned into people. The request stays where it is until someone fixes the data."""


@dataclass(frozen=True)
class Source:
    """The rule row a role of the chain comes from, and in plain words why it applies."""

    rule_id: int
    code: str
    version: int
    why: str
    adds: bool = False  # from a '+' row that adds the role to the chain


@dataclass(frozen=True)
class ApprovalRule:
    code: str
    version: int
    roles: tuple[str, ...]  # empty: approved automatically
    min_value: Decimal
    max_value: Decimal
    sources: tuple[Source, ...] = ()  # one per role, in the same order
    chain: str = ""  # as stored: 'auto', 'buyer', 'amend' or roles
    max_pct: Decimal | None = None  # an optional percentage cap alongside the value band
    spend_type: str = "ANY"  # the spend type the chosen row names ('ANY': it applies whatever the spend)

    @property
    def is_automatic(self) -> bool:
        return not self.roles


@dataclass(frozen=True)
class Step:
    role: str
    approver: str  # code of a person in the organisation
    delegate: str | None = None  # who stands in while the approver is away
    source: Source | None = None


def precedence(db: Session) -> tuple[str, ...]:
    """The order in which a named dimension makes a row more specific (the setting approval_precedence)."""
    order = tuple(p.strip() for p in settings.value(db, "approval_precedence", DEFAULT_PRECEDENCE).split(">"))
    if sorted(order) != sorted(DIMENSIONS):
        raise ApprovalRuleError(
            "the approval precedence setting must list category, department, location and spend type once each, "
            "with '>' between them"
        )
    return order


def specificity(row: dict[str, Any], order: tuple[str, ...]) -> int:
    """Each named dimension weighs more than all the later ones together, so the order decides."""
    return sum(2 ** (len(order) - 1 - i) for i, dim in enumerate(order) if row[DIMENSIONS[dim]] not in (None, "ANY"))


def chain_roles(chain: str) -> tuple[bool, tuple[str, ...]]:
    """(adds, roles) of an approver_chain: '+role>role' adds, 'auto' is no roles. 'buyer' alone (the lowest order band
    since Autopilot step 3) is the buyer's tier: no other approver, as 'auto' was, until step 7 gives it its own steps."""
    raw = chain.strip()
    adds = raw.startswith("+")
    roles = tuple(p.strip() for p in raw.lstrip("+").split(">") if p.strip())
    return adds, () if roles in (("auto",), ("buyer",), (AMEND,)) else roles


def band_words(minimum: Decimal, maximum: Decimal) -> str:
    """Say the band in words. The lower bound is inclusive to the paisa."""
    upper = (
        "" if maximum == Decimal("999999999.00") else f"up to ₹{format_inr(maximum, symbol=False).removesuffix('.00')}"
    )
    if not minimum:
        return upper.capitalize() if upper else "Any amount"
    lower = format_inr(minimum - PAISE, symbol=False).removesuffix(".00")
    return f"Above ₹{lower}" + (f" {upper}" if upper else "")


# ---- the rule in plain words (owner, 11 Dec): "Above ₹1 L needs the Manager", the code shown apart, on hover -------

TOP = Decimal("999999999.00")
# a designation that names a team reads without "the": "Finance, then the Manager"
TEAMS = frozenset(
    {"finance", "operations", "admin", "administration", "procurement", "purchasing", "accounts", "store"}
)


def short_band(minimum: Decimal, maximum: Decimal) -> str:
    """'Above ₹1 L', 'Up to ₹50,000', 'Above ₹50,000 up to ₹1 L' or 'Any amount', in the short amounts."""
    upper = "" if maximum >= TOP else f"up to {format_short_inr(maximum)}"
    if not minimum:
        return upper[:1].upper() + upper[1:] if upper else "Any amount"
    return f"Above {format_short_inr(minimum - PAISE)}" + (f" {upper}" if upper else "")


def role_words(db: Session, role: str) -> str:
    """Who a chain role is, in words: 'the Manager', 'Finance', 'the department head'."""
    row = db.execute(text("select source, value from approver_role where role = :r"), {"r": role}).first()
    source, value = (str(row[0]), str(row[1] or "")) if row else ("", "")
    if source == "designation" and value:
        return value if value.lower() in TEAMS else f"the {value}"
    if source == "department_head_of" and value:
        name = _one(db, "select name from department where code = :c", c=value)
        return f"the head of {name or value}"
    return {
        "department_head": "the department head",
        "location_head": "the plant head",
        "requester_manager": "the requester's manager",
    }.get(source, "the " + role.replace("_", " "))


def rule_sentence(db: Session, document: str, minimum: Decimal, maximum: Decimal, chain: str) -> str:
    """The band and who decides it: 'Above ₹1 L needs the Manager', 'Up to ₹50,000 approves itself'."""
    band, raw = short_band(minimum, maximum), chain.strip()
    if raw == "auto":
        return f"{band} approves itself"
    if raw == AMEND:
        return f"{band} is settled by amending the order"
    if raw == "buyer" and document == "po":
        return f"{band} is approved by the buyer's own issue"
    adds, roles = chain_roles(raw)
    people = ", then ".join(role_words(db, r) for r in (roles or (raw,)))
    return f"{band} {'also needs' if adds else 'needs'} {people}"


def rule_words(db: Session, document: str, code: str | None, version: int | None) -> dict[str, str | None]:
    """A stored rule version in words, with its code apart for the hover: {'rule_words': 'Above ₹1 L needs the
    Manager', 'rule_band': 'Above ₹1 L', 'rule_label': 'PO-02 v1'}; all None when there is no such rule."""
    row = (
        db.execute(
            text(
                "select min_value, max_value, approver_chain from approval_rule "
                "where document = :doc and rule_code = :code and version = :version"
            ),
            {"doc": document, "code": code, "version": version},
        ).first()
        if code and version is not None
        else None
    )
    if row is None:
        return {"rule_words": None, "rule_band": None, "rule_label": None}
    return {
        "rule_words": rule_sentence(db, document, row[0], row[1], str(row[2])),
        "rule_band": short_band(row[0], row[1]),  # 'Above ₹1 L': the inbox's "Why with you"
        "rule_label": f"{code} v{version}",
    }


def _why(r: dict[str, Any], value: Decimal, adds: bool) -> str:
    scope = ", ".join(
        f"{dim.replace('_', ' ')} {r[col]}" for dim, col in DIMENSIONS.items() if r[col] not in (None, "ANY")
    )
    band = band_words(r["min_value"], r["max_value"])
    action = "adds an approval step" if adds else "sets this approval step"
    document = {"request": "purchase request", "po": "purchase order"}.get(
        r["document"], r["document"].replace("_", " ")
    )
    return (
        f"company approval rule {r['rule_code']} v{r['version']} {action} for this {document} of {format_inr(value)} "
        f"({band})" + (f" for {scope}" if scope else "")
    )


def band_label(db: Session, document: str, code: str | None, version: int | None) -> str | None:
    """Show the band of the stored rule version, including for historical approvals."""
    if not code or version is None:
        return None
    band = db.execute(
        text(
            "select min_value, max_value from approval_rule "
            "where document = :doc and rule_code = :code and version = :version"
        ),
        {"doc": document, "code": code, "version": version},
    ).first()
    return band_words(*band) if band else None


def band_covers(db: Session, document: str, code: str | None, version: int | None, value: Decimal) -> bool:
    """Whether the stored rule version's band holds this value (false when the document moved up to a higher band)."""
    if not code or version is None:
        return False
    band = db.execute(
        text(
            "select min_value, max_value from approval_rule "
            "where document = :doc and rule_code = :code and version = :version"
        ),
        {"doc": document, "code": code, "version": version},
    ).first()
    return band is not None and band[0] <= value <= band[1]


def find_rule(
    db: Session,
    document: str,
    value: Decimal,
    on_date: date,
    *,
    spend_type: str = "ANY",
    category: str | None = None,
    department: str | None = None,
    location: str | None = None,
    categories: tuple[str | None, ...] = (),
) -> ApprovalRule:
    """The chain for a document of this value on the date, from the rows that fit (see the module's note for the order).
    `categories` (a request with lines of several categories): the chain is looked up for each, and the strictest one
    is used, with every role a '+' row adds for any of them."""
    if len(set(categories)) > 1:
        each = sorted(set(categories), key=str)
        return _strictest(
            [
                find_rule(
                    db,
                    document,
                    value,
                    on_date,
                    spend_type=spend_type,
                    category=c,
                    department=department,
                    location=location,
                )  # fmt: skip
                for c in each
            ]
        )
    if categories:
        category = categories[0]
    rows = [
        dict(r)
        for r in db.execute(
            text(
                "select id, document, rule_code, version, approver_chain, min_value, max_value, max_pct, category_code, "
                "department_code, "
                "coalesce(location_code, 'ANY') as location_code, spend_type from approval_rule "
                "where document = :doc and :v between min_value and max_value "
                "and effective_from <= :d and (effective_to is null or effective_to >= :d) "
                "and category_code in ('ANY', coalesce(:cat, 'ANY')) "
                "and department_code in ('ANY', coalesce(:dep, 'ANY')) "
                "and coalesce(location_code, 'ANY') in ('ANY', coalesce(:loc, 'ANY')) "
                "and spend_type in ('ANY', :spend) "
                "order by version desc, id"
            ),
            {
                "doc": document,
                "v": value,
                "d": on_date,
                "cat": category,
                "dep": department,
                "loc": location,
                "spend": spend_type,
            },
        ).mappings()
    ]
    order = precedence(db)
    replacing = [r for r in rows if not chain_roles(str(r["approver_chain"]))[0]]
    if not replacing:
        raise ApprovalRuleError(f"no approval rule for a {document} of {format_inr(value)} on {on_date:%d %b %Y}")
    top = max(specificity(r, order) for r in replacing)
    best = [r for r in replacing if specificity(r, order) == top]
    if len({r["rule_code"] for r in best}) > 1:
        codes = ", ".join(sorted({r["rule_code"] for r in best}))
        raise ApprovalRuleError(f"rules {codes} all fit a {document} of {value}; the rule table is ambiguous")
    base = best[0]  # the highest version of the one rule
    chain = str(base["approver_chain"])
    roles = list(chain_roles(chain)[1])
    if (
        not roles
        and chain.strip() != "auto"
        and not (chain.strip() == "buyer" and buyer_band(document, base["min_value"]))
        and not (chain.strip() == AMEND and document == "price_variance")
    ):
        raise ApprovalRuleError(f"{base['rule_code']}: {BUYER_BAND_ERROR}")
    sources = [Source(int(base["id"]), base["rule_code"], int(base["version"]), _why(base, value, False))] * len(roles)
    seen: set[str] = set()
    for r in sorted(
        (r for r in rows if r not in replacing), key=lambda r: (-specificity(r, order), r["rule_code"], -r["version"])
    ):
        if r["rule_code"] in seen:
            continue  # one version of each adding rule
        seen.add(r["rule_code"])
        added_roles = chain_roles(str(r["approver_chain"]))[1]
        if not added_roles:
            raise ApprovalRuleError(f"{r['rule_code']}: an adding chain needs at least one approver")
        for role in added_roles:
            if role not in roles:
                roles.append(role)
                sources.append(Source(int(r["id"]), r["rule_code"], int(r["version"]), _why(r, value, True), adds=True))
    return ApprovalRule(
        base["rule_code"], int(base["version"]), tuple(roles), base["min_value"], base["max_value"], tuple(sources),
        chain.strip(), base["max_pct"], base["spend_type"],
    )  # fmt: skip


def _strictest(found: list[ApprovalRule]) -> ApprovalRule:
    """Of the chains for each category, the one that needs a person and has the most roles of its own (the first such
    in category order), plus every role a '+' row adds for the other categories, each role once and in order."""
    base = max(found, key=lambda r: (not r.is_automatic, sum(not s.adds for s in r.sources)))
    roles, sources = list(base.roles), list(base.sources)
    for rule in found:
        for role, source in zip(rule.roles, rule.sources, strict=True):
            if source.adds and role not in roles:
                roles.append(role)
                sources.append(source)
    # all automatic: the next band up is where the first of them ends
    top = min(r.max_value for r in found) if not roles else base.max_value
    return ApprovalRule(
        base.code, base.version, tuple(roles), base.min_value, top, tuple(sources), base.chain, base.max_pct,
        base.spend_type,
    )  # fmt: skip


def request_categories(db: Session, no: str) -> tuple[str | None, ...]:
    """The categories of a request's live lines, for the rule lookup."""
    return tuple(
        db.execute(
            text(
                "select distinct category_code from request_line where request_no = :n and status <> 'cancelled' "
                "order by category_code"
            ),
            {"n": no},
        ).scalars()
    )


def _one(db: Session, sql: str, **params: Any) -> str | None:
    row = db.execute(text(sql), params).first()
    return str(row[0]) if row and row[0] is not None else None


def human_rule(db: Session, document: str, value: Decimal, on_date: date, **scope: Any) -> ApprovalRule:
    """Find the applicable human band, moving above an automatic band if necessary."""
    rule = find_rule(db, document, value, on_date, **scope)
    while rule.is_automatic:
        rule = find_rule(db, document, rule.max_value + Decimal("0.01"), on_date, **scope)
    return rule


def automatic_limit(db: Session, document: str, value: Decimal, on_date: date, **scope: Any) -> Decimal:
    """For a document whose rule needs a person: where automatic approval ends, the top of the lowest band that
    approves itself, always below `value` (zero when there is no such band). For one that approves itself, the top of
    its own band is `ApprovalRule.max_value`. The one limit a request has: the Autopilot reads it from here."""
    try:
        lowest = find_rule(db, document, PAISE, on_date, **scope)
    except ApprovalRuleError:
        return Decimal(0)
    return min(lowest.max_value, value - PAISE) if lowest.is_automatic else Decimal(0)


def amendment_rule(
    db: Session,
    document: str,
    increase: Decimal,
    base: Decimal,
    on: date,
    *,
    require_person: bool = False,
) -> ApprovalRule:
    """An automatic amendment must meet both caps. Otherwise use the next band that names a person."""
    rule = find_rule(db, document, increase, on)
    if not rule.is_automatic or document != "po_amendment":
        return rule
    if not require_person and rule.max_pct is not None and base > 0 and increase * 100 <= base * rule.max_pct:
        return rule
    return human_rule(db, document, rule.max_value + PAISE, on)


def automatic_amendment_reason(rule: ApprovalRule, increase: Decimal, base: Decimal) -> str:
    pct = (increase * 100 / base).quantize(PAISE)
    return (
        f"Amendment +{format_inr(increase)} ({pct.normalize():f}%) is within "
        f"{rule.max_pct.normalize():f}% and {format_inr(rule.max_value)}. "
        f"Approved automatically (rule {rule.code} v{rule.version})."
        if rule.max_pct is not None
        else f"Amendment approved automatically (rule {rule.code} v{rule.version})."
    )


def role_configured(db: Session, role: str) -> bool:
    return db.execute(text("select 1 from approver_role where role = :r"), {"r": role}).first() is not None


def roles_for_person(db: Session, person: str) -> list[str]:
    """The configured chain roles this person can stand behind across requests and locations."""
    rows = db.execute(
        text("""
            select r.role
            from approver_role r cross join org_user p
            where p.code = :person and p.active and (
                (r.source = 'designation' and r.value = p.designation) or
                (r.source = 'location_head' and exists (select 1 from location l where l.head_user = p.code)) or
                (r.source in ('department_head', 'department_head_of', 'requester_manager') and exists (
                    select 1 from department d where d.head_user = p.code
                    and (r.source <> 'department_head_of' or r.value = d.code)
                )) or
                (r.source = 'requester_manager' and exists (
                    select 1 from org_user reports where reports.manager_code = p.code and reports.active
                ))
            )
            order by r.role
            """),
        {"person": person},
    ).scalars()
    return [str(role) for role in rows]


def resolve_role(
    db: Session,
    role: str,
    *,
    requester: str | None = None,
    department: str | None = None,
    location: str | None = None,
    eligible: Callable[[str], bool] | None = None,
    default_source: str | None = None,
) -> str:
    row = db.execute(text("select source, value from approver_role where role = :r"), {"r": role}).first()
    if row is None and default_source is None:
        raise ApprovalRuleError(f"the role '{role}' used by the approval rule is not defined in approver_role")
    source, value = row if row is not None else (default_source, None)
    person: str | None = None
    if source == "requester_manager":
        if requester:
            person = _one(db, "select manager_code from org_user where code = :c", c=requester)
        elif department:  # nobody raised it (a planning request): the department's head is the nearest manager
            person = _one(db, "select head_user from department where code = :c", c=department)
    elif source == "department_head":
        person = _one(db, "select head_user from department where code = :c", c=department) if department else None
    elif source == "department_head_of":
        person = _one(db, "select head_user from department where code = :c", c=value)
    elif source == "location_head":
        person = _one(db, "select head_user from location where code = :c", c=location) if location else None
    elif source == "designation":
        people = db.execute(
            text("select code from org_user where designation = :d and active order by code"), {"d": value}
        ).scalars()
        person = next((str(code) for code in people if eligible is None or eligible(str(code))), None)
    if source != "designation":
        person = active_or_manager(db, person)
    if person is None or (eligible is not None and not eligible(person)):
        raise ApprovalRuleError(f"cannot find who '{role}' is for this request ({source}); check the organisation data")
    return person


def active_or_manager(db: Session, person: str | None) -> str | None:
    """The person, or when they have left (inactive), their nearest manager who has not; None if nobody up the line is
    active. Only a record marked inactive counts as left."""
    seen: set[str] = set()
    while person and person not in seen:
        seen.add(person)
        row = db.execute(
            text("select active is not false, manager_code from org_user where code = :c"), {"c": person}
        ).first()
        if row is None or row[0]:
            return person
        person = row[1]
    return None


def deputy_on(db: Session, person: str, on_date: date, *, cover: str | None = None) -> str | None:
    """Who stands in for a person on a date (a delegation in force), if anyone."""
    return _one(
        db,
        "select to_user from delegation where from_user = :p and start_date <= :d "
        "and (end_date is null or end_date >= :d) and (cast(:cover as text) is null or :cover = any(covers)) "
        "and not exists (select 1 from org_user u where u.code = to_user and u.active is false) "
        "order by start_date desc, id desc limit 1",
        p=person,
        d=on_date,
        cover=cover,
    )


def resolve_chain(
    db: Session,
    roles: tuple[str, ...],
    *,
    requester: str | None,
    department: str | None,
    on_date: date,
    location: str | None = None,
    sources: tuple[Source, ...] = (),
    exclude: frozenset[str] = frozenset(),
    eligible: Callable[[str], bool] | None = None,
) -> list[Step]:
    """Turn the roles of a chain into people, in order.

    The same person twice in a row is one step. The requester never approves their own request, nor does anyone in
    `exclude` (the people who made a purchase order). A person on leave on the date (a delegation) is stood in for by
    their delegate, unless the delegate is one of them or approves another step of the chain.
    """
    never = exclude | ({requester} if requester else set())
    steps: list[Step] = []
    for n, role in enumerate(roles):
        person = resolve_role(
            db,
            role,
            requester=requester,
            department=department,
            location=location,
            eligible=eligible,
        )
        if person in never or (steps and steps[-1].approver == person):
            continue
        delegate = deputy_on(db, person, on_date)
        source = sources[n] if n < len(sources) else None
        steps.append(Step(role, person, delegate if delegate not in never else None, source))
    if roles and not steps:
        raise ApprovalRuleError("the only approver in the chain is the requester; someone else has to approve")
    # a deputy who approves another step of the chain stands in for nobody: one person never decides two steps
    approvers = {s.approver for s in steps}
    return [replace(s, delegate=None) if s.delegate in approvers else s for s in steps]
