"""Creating users: the login row in the control database, the profile in the tenant database."""

import contextlib
import csv
import hashlib
import io
import json
import re
import secrets
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from argon2 import PasswordHasher
from fastapi import HTTPException, UploadFile
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from p2p.formulas import column_match
from p2p.platform import audit, routing, tenants
from p2p.platform.control_models import AppUser, Tenant
from p2p.platform.sod import Actor, user

hasher = PasswordHasher()
MIN_PASSWORD_LENGTH = 10
PAYMENT_PREPARER = "Payment Preparer"
ROLES = (
    "Requester",
    "Approver",
    "Buyer",
    "Store",
    "Quality",
    "AP",
    "Finance",
    "Admin",
    "Planner",
    PAYMENT_PREPARER,
    "Manager",
    "Operations",
    "Top approver",  # an add-on next to Approver: the one who reviews the monthly list where there is no Manager
)


ADMIN_BY_SYSTEM_ONLY = "add the person with another role, then give the Admin role: another administrator approves it"
REPAIR_AFTER = timedelta(minutes=10)  # a login without a profile younger than this may still be being made
_EMAIL_LOCAL = re.compile(r"[a-z0-9!#$%&'*+/=?^_`{|}~.-]+")
_EMAIL_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def normalise_email(value: str) -> str:
    email = value.strip().lower()
    local, _, domain = email.partition("@")
    if (
        len(email) > 254
        or len(local) > 64
        or not _EMAIL_LOCAL.fullmatch(local)
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or "." not in domain
        or not all(_EMAIL_LABEL.fullmatch(label) for label in domain.split("."))
    ):
        raise ValueError("Enter a valid email address.")
    return email


def create_user(
    tenant_slug: str,
    email: str,
    password: str,
    display_name: str,
    role: str = "Requester",
    *,
    actor: Actor = audit.SYSTEM,
) -> int:
    return _create_user(tenant_slug, email, password_hash(password), display_name, role, actor)


def password_hash(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must have at least {MIN_PASSWORD_LENGTH} characters")
    return hasher.hash(password)


def create_invited_user(
    tenant_slug: str,
    email: str,
    display_name: str,
    role: str,
    *,
    actor: Actor,
    location: str | None = None,
    department: str | None = None,
) -> int:
    return _create_user(
        tenant_slug,
        email,
        hasher.hash(secrets.token_urlsafe(32)),
        display_name,
        role,
        actor,
        invited=True,
        location=location,
        department=department,
    )


def _create_user(
    tenant_slug: str,
    email: str,
    hashed: str,
    display_name: str,
    role: str,
    actor: Actor,
    *,
    invited: bool = False,
    location: str | None = None,
    department: str | None = None,
) -> int:
    """A login (control database) and its profile (the company's), written so that a failure never leaves a usable login
    without a profile (DF-36): the login is claimed unusable, the profile written, then the login made usable. If the
    profile cannot be written the login is removed again; if the process dies in between, `repair` finishes the job."""
    email = email.strip().lower()
    if "@" not in email:
        raise ValueError("not an email address")
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    if role == "Admin" and actor != audit.SYSTEM:
        raise ValueError(ADMIN_BY_SYSTEM_ONLY)
    with Session(tenants.control_engine()) as s:
        tenant = s.scalar(select(Tenant).where(Tenant.slug == tenant_slug, Tenant.active))
        if tenant is None:
            raise ValueError(f"unknown tenant '{tenant_slug}'")
        if s.scalar(select(AppUser.id).where(AppUser.email == email)):
            raise ValueError("a user with this email already exists")
        account = AppUser(tenant_id=tenant.id, email=email, password_hash=hashed, provisioned_at=None)
        s.add(account)
        try:
            s.flush()
        except IntegrityError:
            raise ValueError("a user with this email already exists") from None
        user_id = account.id
        if invited:
            s.execute(text("insert into user_invite (user_id) values (:u)"), {"u": user_id})
            audit.record(s, actor, "user.reserve_invited", "user", user_id, after={"tenant": tenant_slug})
        s.commit()
    try:
        with Session(routing.engine_for(tenant_slug)) as ts:
            ts.execute(
                text("insert into user_profile (user_id, display_name, role) values (:i, :n, :r)"),
                {"i": user_id, "n": display_name, "r": role},
            )
            _insert_role(ts, user_id, role, location, department)
            audit.record(
                ts,
                actor,
                "user.create",
                "user",
                user_id,
                after={
                    "email": email,
                    "display_name": display_name,
                    "role": role,
                    **({"location": location, "department": department} if invited else {}),
                },
            )
            ts.commit()
    except BaseException:
        with (
            contextlib.suppress(Exception),
            Session(tenants.control_engine()) as s,
        ):  # best effort: repair does the rest
            s.execute(delete(AppUser).where(AppUser.id == user_id))
            if invited:
                audit.record(s, actor, "user.release_invited", "user", user_id, after={"tenant": tenant_slug})
            s.commit()
        raise
    with Session(tenants.control_engine()) as s:
        s.execute(update(AppUser).where(AppUser.id == user_id).values(provisioned_at=func.now()))
        if invited:
            audit.record(s, actor, "user.provision_invited", "user", user_id, after={"tenant": tenant_slug})
        s.commit()
    return user_id


@dataclass(frozen=True)
class Fix:
    user_id: int
    email: str
    fixed: str  # provisioned, login_removed, or profile_without_login (reported, never deleted)


def repair(tenant_slug: str, *, now: datetime | None = None) -> list[Fix]:
    """Finish what a user creation that stopped half way left (DF-36): a login with a profile becomes usable; a login
    without a profile older than ten minutes is removed; a profile without a login is reported (the audit log points at
    it, so it stays). Each fix is a `user.repair` audit row."""
    now = now or datetime.now(UTC)
    with Session(tenants.control_engine()) as s:
        logins = {
            int(r[0]): (str(r[1]), r[2], r[3])
            for r in s.execute(
                select(AppUser.id, AppUser.email, AppUser.provisioned_at, AppUser.created_at)
                .join(Tenant, Tenant.id == AppUser.tenant_id)
                .where(Tenant.slug == tenant_slug)
            )
        }
    fixes: list[Fix] = []
    with Session(routing.engine_for(tenant_slug)) as ts:
        profiles = {int(r[0]) for r in ts.execute(text("select user_id from user_profile"))}
        for uid, (email, provisioned, created) in sorted(logins.items()):
            if provisioned is not None:
                continue
            if uid in profiles:
                fixes.append(Fix(uid, email, "provisioned"))
            elif created < now - REPAIR_AFTER:
                fixes.append(Fix(uid, email, "login_removed"))
        fixes += [Fix(uid, "", "profile_without_login") for uid in sorted(profiles - set(logins))]
        with Session(tenants.control_engine()) as s:
            for f in fixes:
                if f.fixed == "provisioned":
                    s.execute(update(AppUser).where(AppUser.id == f.user_id).values(provisioned_at=func.now()))
                elif f.fixed == "login_removed":
                    s.execute(text("delete from refresh_token where user_id = :u"), {"u": f.user_id})
                    s.execute(delete(AppUser).where(AppUser.id == f.user_id))
            s.commit()
        for f in fixes:
            if f.fixed != "profile_without_login":
                audit.record(
                    ts, audit.SYSTEM, "user.repair", "user", f.user_id, after={"fixed": f.fixed, "email": f.email}
                )
        ts.commit()
    return fixes


def user_id_by_email(tenant_slug: str, email: str, *, active_only: bool = False) -> int | None:
    """The login of a company's user with this email, if there is one (used to link people in the organisation to logins).
    `active_only` leaves out a deactivated login: anything that acts or is asked to act uses it."""
    query = (
        select(AppUser.id)
        .join(Tenant, Tenant.id == AppUser.tenant_id)
        .where(Tenant.slug == tenant_slug, AppUser.email == email.strip().lower())
    )
    with Session(tenants.control_engine()) as s:
        return s.scalar(query.where(AppUser.active) if active_only else query)


def is_active(user_id: int) -> bool:
    """Whether the login still works: a deactivated one decides nothing, whatever link or email it comes from."""
    with Session(tenants.control_engine()) as s:
        return bool(s.scalar(select(AppUser.active).where(AppUser.id == user_id)))


def finish_first_admin(slug: str, uid: int, name: str, actor: Actor) -> None:
    """Resume an interrupted provision of the account reserved by the platform client job."""
    with tenants.control_session() as control:
        row = control.execute(
            text(
                "select u.provisioned_at, u.email from user_invite i join app_user u on u.id = i.user_id "
                "join tenant t on t.id = u.tenant_id where t.slug = :s and u.id = :u for update of u"
            ),
            {"s": slug, "u": uid},
        ).first()
        if row is None:
            raise ValueError("The account has no invitation")
        if row.provisioned_at is not None:
            return
        with Session(routing.engine_for(slug)) as db:
            role = db.execute(text("select role from user_profile where user_id = :u"), {"u": uid}).scalar_one_or_none()
            if role is None:
                db.execute(
                    text("insert into user_profile (user_id, display_name, role) values (:u, :name, 'Admin')"),
                    {"u": uid, "name": name},
                )
                _insert_role(db, uid, "Admin", None, None)
                audit.record(db, actor, "user.create", "user", uid, after={"email": row.email, "role": "Admin"})
                db.commit()
            elif role != "Admin":
                raise ValueError("The reserved first administrator has a different role")
        control.execute(update(AppUser).where(AppUser.id == uid).values(provisioned_at=func.now()))
        audit.record(control, actor, "user.provision_invited", "user", uid, after={"tenant": slug})
        control.commit()


def add_invited_person(
    db: Session,
    ctx: routing.TenantContext,
    email: str,
    name: str,
    role: str,
    reason: str,
    *,
    location: str | None = None,
    department: str | None = None,
) -> int:
    from p2p.platform import company_state, setting_changes

    if company_state.is_closed(ctx.slug):
        raise HTTPException(403, company_state.NOT_TAKING_ACTIONS)
    if role == "Admin":
        raise HTTPException(403, ADMIN_BY_SYSTEM_ONLY)
    actor = user(ctx.user_id)
    try:
        email = normalise_email(email)
        uid = create_invited_user(ctx.slug, email, name, role, actor=actor, location=location, department=department)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    change_id = setting_changes.record_applied(
        db,
        actor,
        tenant=ctx.slug,
        area="person",
        key=str(uid),
        old=None,
        new={"email": email, "role": role},
        reason=reason,
    )
    db.commit()
    setting_changes.outbox_send(db, ctx.slug, [change_id])
    return uid


def role_locations(db: Session, user_id: int) -> dict[str, set[str | None]]:
    """The person's login roles and their location grants. A null scope covers all locations for that role."""
    scopes: dict[str, set[str | None]] = {}
    for role, location in db.execute(
        text("select role, scope_location from user_role where user_id = :u order by role"), {"u": user_id}
    ):
        scopes.setdefault(role, set()).add(location)
    return scopes


def role_headcount(db: Session, roles: Iterable[str]) -> dict[str, int]:
    """For each role, how many working logins hold it (a deactivated login is not counted).
    The screens show a "Mine" switch only when a role has more than one person."""
    held: dict[str, set[int]] = defaultdict(set)
    for role, user_id in db.execute(
        text("select role, user_id from user_role where role = any(:roles)"), {"roles": list(roles)}
    ):
        held[role].add(user_id)
    everyone = {uid for ids in held.values() for uid in ids}
    with Session(tenants.control_engine()) as s:
        working = (
            set(s.scalars(select(AppUser.id).where(AppUser.id.in_(everyone), AppUser.active))) if everyone else set()
        )
    return {role: len(held[role] & working) for role in roles}


def grant_role(
    tenant_slug: str,
    user_id: int,
    role: str,
    *,
    location: str | None = None,
    department: str | None = None,
    actor: Actor = audit.SYSTEM,
) -> None:
    """Give a user another role, optionally limited to one location and department."""
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    with Session(routing.engine_for(tenant_slug)) as ts:
        _grant_role(ts, user_id, role, location, department, actor)
        ts.commit()


def _grant_role(
    db: Session, user_id: int, role: str, location: str | None, department: str | None, actor: Actor
) -> None:
    _insert_role(db, user_id, role, location, department)
    audit.record(
        db,
        actor,
        "role.grant",
        "user",
        user_id,
        after={"role": role, "location": location, "department": department},
    )


def _insert_role(db: Session, user_id: int, role: str, location: str | None, department: str | None) -> None:
    db.execute(
        text("insert into user_role (user_id, role, scope_location, scope_department) values (:i, :r, :l, :d)"),
        {"i": user_id, "r": role, "l": location, "d": department},
    )


def set_limit(
    tenant_slug: str,
    user_id: int,
    document: str,
    max_value: Decimal,
    *,
    category: str | None = None,
    location: str | None = None,
    actor: Actor = audit.SYSTEM,
) -> None:
    """Set an approval limit for a user (FR42). Without a limit row the user cannot approve."""
    with Session(routing.engine_for(tenant_slug)) as ts:
        ts.execute(
            text(
                "insert into user_limit (user_id, document, category_code, location_code, max_value) "
                "values (:i, :d, :c, :l, :m)"
            ),
            {"i": user_id, "d": document, "c": category, "l": location, "m": max_value},
        )
        audit.record(
            ts,
            actor,
            "limit.set",
            "user",
            user_id,
            after={"document": document, "max_value": max_value, "category": category, "location": location},
        )
        ts.commit()


def first_with_role(db: Session, *roles: str) -> int:
    """The first person holding one of the roles, tried in order (else the first person of the company): who gets a
    task that belongs to a role rather than to someone named."""
    for role in roles:
        found = db.execute(
            text("select user_id from user_profile where role = :r order by user_id limit 1"), {"r": role}
        ).scalar()
        if found:
            return int(found)
    return int(db.execute(text("select user_id from user_profile order by user_id limit 1")).scalar() or 0)


# ---- people uploads ---------------------------------------------------------------------------

_MAX_UPLOAD = 2 * 1024 * 1024
_MAX_ROWS = 500
_MAX_COLUMNS = 64
_PERSON_HEADERS = {
    "code": ("Person code", ("user_code",)),
    "name": ("Full name", ("name", "display_name", "employee name")),
    "email": ("Work email", ("email address", "employee email")),
    "roles": ("Roles", ("role", "role(s)", "login roles")),
    "department_code": ("Department", ("department name", "dept", "dept code")),
    "designation": ("Designation", ("job title", "position")),
    "location_code": ("Location", ("location name", "site", "site code")),
    "manager_email": ("Manager email", ("reports to email",)),
    "manager_code": ("Manager code", ("reports to code",)),
    "approval_limit": ("Approval limit", ("approval limit inr",)),
    "active": ("Active", ("enabled",)),
}
_ROLE_HEADERS = {
    "user_code": ("User code", ("person code", "code")),
    "role": ("Role", ("login role",)),
    "scope_location": ("Scope location", ("location",)),
    "scope_department": ("Scope department", ("department",)),
}
_DUTY_ACTIONS = {
    "requester": {"request.create"},
    "approver": {"request.approve", "po.approve"},
    "receiver": {"grn.create"},
    "invoice approver": {"invoice.approve"},
    "payer": {"payment.propose", "payment.approve", "payment.record"},
}


def _spreadsheet(upload: UploadFile) -> dict[str, list[list[str]]]:
    suffix = Path(upload.filename or "").suffix.lower()
    data = upload.file.read(_MAX_UPLOAD + 1)
    if len(data) > _MAX_UPLOAD:
        raise ValueError("Choose a people file no larger than 2 MB.")
    try:
        if suffix == ".csv":
            return {"": _sheet_rows(csv.reader(io.StringIO(data.decode("utf-8-sig")), strict=True))}
        if suffix == ".xlsx":
            buffer = io.BytesIO(data)
            with ZipFile(buffer) as archive:
                if sum(f.file_size for f in archive.infolist()) > 20 * _MAX_UPLOAD:
                    raise ValueError("This Excel workbook is too large.")
            book = load_workbook(buffer, data_only=True, read_only=True, keep_links=False)
            try:
                sheets = {sheet.title.strip().lower(): sheet for sheet in book.worksheets}
                people = sheets.get("user") or sheets.get("people") or book.worksheets[0]
                selected = {people.title.strip().lower(): people}
                if "user_role" in sheets:
                    selected["user_role"] = sheets["user_role"]
                for sheet in selected.values():
                    if (sheet.max_column or 0) > _MAX_COLUMNS:
                        raise ValueError("Use at most 64 columns in a people sheet.")
                return {
                    name: _sheet_rows(sheet.iter_rows(max_col=_MAX_COLUMNS + 1, values_only=True))
                    for name, sheet in selected.items()
                }
            finally:
                book.close()
    except (UnicodeError, csv.Error, BadZipFile, InvalidFileException, ParseError, IndexError, KeyError) as exc:
        raise ValueError("Could not read the people file. Choose a valid CSV or Excel workbook.") from exc
    raise ValueError("Choose a CSV or Excel (.xlsx) file.")


def _sheet_rows(source: Iterable[Iterable[object]]) -> list[list[str]]:
    result = []
    for i, record in enumerate(source):
        if i > _MAX_ROWS:
            raise ValueError(f"Use at most {_MAX_ROWS} data rows per sheet.")
        cells = ["" if value is None else str(value).strip() for value in record]
        while cells and not cells[-1]:
            cells.pop()
        if len(cells) > _MAX_COLUMNS or any(len(cell) > 1000 for cell in cells):
            raise ValueError("Use at most 64 columns and 1,000 characters per cell.")
        result.append(cells)
    return result


def _mapped_rows(
    sheet: list[list[str]], columns: dict[str, tuple[str, tuple[str, ...]]], required: set[str]
) -> list[tuple[int, dict[str, str]]]:
    if not sheet or not sheet[0]:
        raise ValueError("Put the column names on the first row.")
    headers = sheet[0]
    if len(set(filter(None, headers))) != len(list(filter(None, headers))):
        raise ValueError("Each column header must be unique.")
    matches = column_match.propose(
        [
            column_match.Column(name, label, "numeric" if name == "approval_limit" else "text", name in required)
            for name, (label, _) in columns.items()
        ],
        headers,
        {header: [row[i] for row in sheet[1:11] if i < len(row)] for i, header in enumerate(headers)},
        {name: aliases for name, (_, aliases) in columns.items()},
    )
    positions = {
        match.column.name: headers.index(match.header)
        for match in matches
        if match.header is not None and match.confidence == "High"
    }
    if missing := required - positions.keys():
        raise ValueError("Could not match these columns: " + ", ".join(columns[key][0] for key in sorted(missing)))
    return [
        (line, {column: values[i] if i < len(values) else "" for column, i in positions.items()})
        for line, values in enumerate(sheet[1:], start=2)
        if values
    ]


@dataclass(frozen=True)
class RoleScope:
    role: str
    location: str | None = None
    department: str | None = None


@dataclass
class PeopleRow:
    line: int
    source: str
    name: str
    email: str
    user_id: int | None = None
    code: str = ""
    location: str | None = None
    department: str | None = None
    designation: str | None = None
    manager: str = ""
    limit: Decimal | None = None
    grants: list[RoleScope] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    result: str = ""

    def view(self) -> dict[str, Any]:
        return {
            "line": self.line,
            "source": self.source,
            "name": self.name,
            "email": self.email,
            "action": "problem" if self.issues else "update" if self.user_id else "new",
            "roles": [asdict(grant) for grant in self.grants],
            "department": self.department,
            "designation": self.designation,
            "location": self.location,
            "manager_email": self.manager,
            "approval_limit": str(self.limit) if self.limit is not None else None,
            "reasons": self.issues,
            "warnings": self.warnings,
            "result": self.result,
        }


def _lookup_codes(db: Session) -> dict[str, dict[str, str]]:
    return {
        "Department": _codes(db.execute(text("select code, name from department")).all()),
        "Location": _codes(db.execute(text("select code, name from location")).all()),
    }


def _codes(rows: Any) -> dict[str, str]:
    result = {str(code).casefold(): str(code) for code, _ in rows}
    counts = Counter(str(name).casefold() for _, name in rows if name)
    for code, name in rows:
        label = str(name).casefold()
        if name and counts[label] == 1:
            result.setdefault(label, str(code))
    return result


def _resolve(
    plan: PeopleRow, value: str, kind: str, codes: dict[str, dict[str, str]], *, scope: bool = False
) -> str | None:
    if not value or (scope and value.upper() == "ANY"):
        return None
    if code := codes[kind].get(value.casefold()):
        return code
    plan.issues.append(f"Unknown {kind.lower()}: {value}")
    return None


def _get_limit(row: PeopleRow, value: str) -> Decimal | None:
    if not value:
        return None
    try:
        amount = Decimal(value)
        if not amount.is_finite() or not 0 <= amount < Decimal("100000000000000"):
            raise InvalidOperation
        rounded = amount.quantize(Decimal("0.01"))
        if amount != rounded:
            raise InvalidOperation
        return rounded
    except InvalidOperation:
        row.issues.append("Enter a non-negative approval limit in rupees with up to two decimal places.")
        return None


def _account_ids(slug: str) -> dict[str, int]:
    with tenants.control_session() as control:
        return dict(
            control.execute(
                select(AppUser.email, AppUser.id)
                .join(Tenant, Tenant.id == AppUser.tenant_id)
                .where(Tenant.slug == slug, AppUser.provisioned_at.is_not(None))
            )
            .tuples()
            .all()
        )


def _read_people(
    file: UploadFile, role_file: UploadFile | None
) -> tuple[list[tuple[int, dict[str, str]]], list[tuple[int, dict[str, str]]]]:
    sheets = _spreadsheet(file)
    people = next(iter(sheets.values()))
    roles = next(iter(_spreadsheet(role_file).values())) if role_file is not None else sheets.get("user_role")
    people_rows = _mapped_rows(people, _PERSON_HEADERS, {"email", "name"} | ({"code"} if roles is not None else set()))
    role_rows = _mapped_rows(roles, _ROLE_HEADERS, {"user_code", "role"}) if roles is not None else []
    return people_rows, role_rows


def plan_people(
    db: Session, ctx: routing.TenantContext, file: UploadFile, role_file: UploadFile | None
) -> list[PeopleRow]:
    source, role_rows = _read_people(file, role_file)
    if not source:
        raise ValueError("The people file has no data rows.")
    own_accounts = _account_ids(ctx.slug)
    held: dict[int, set[RoleScope]] = defaultdict(set)
    for uid, role, location, department in db.execute(
        text("select user_id, role, scope_location, scope_department from user_role")
    ):
        held[uid].add(RoleScope(role, location, department))
    actions: dict[str, set[str]] = defaultdict(set)
    for role, action in db.execute(text("select role, action from role_permission")):
        actions[role].add(action)
    org_rows = db.execute(text("select code, lower(email), manager_code from org_user")).all()
    existing_org = {email: code for code, email, _ in sorted(org_rows, key=lambda row: row[0], reverse=True) if email}
    manager_of = {code: manager for code, _, manager in org_rows if manager}
    org_codes = {code: email for code, email, _ in org_rows}
    codes = _lookup_codes(db)
    emails = Counter(data["email"].lower() for _, data in source)
    file_codes = Counter(data["code"] for _, data in source if data.get("code"))
    email_by_code = org_codes | {data["code"]: data["email"].lower() for _, data in source if data.get("code")}
    role_index: dict[str, list[dict[str, str]]] = defaultdict(list)
    for _, data in role_rows:
        role_index[data["user_code"]].append(data)
    known_roles = {role.casefold().replace(" ", "_"): role for role in ROLES}
    plan = []
    for line, data in source:
        email = data["email"].lower()
        row = PeopleRow(line, "People", data["name"], email, own_accounts.get(email), data.get("code", ""))
        plan.append(row)
        try:
            row.email = normalise_email(email)
        except ValueError:
            row.issues.append("Invalid email.")
        if emails[email] > 1:
            row.issues.append("Duplicate email in this file.")
        if not row.name or len(row.name) > 200:
            row.issues.append("Enter a name of up to 200 characters.")
        if row.user_id == ctx.user_id:
            row.issues.append("Another administrator must update your own people record.")
        if data.get("active", "").lower() in {"false", "no", "0", "inactive"}:
            row.issues.append("The person is marked inactive in the file.")
        if row.code and (file_codes[row.code] > 1 or row.code in org_codes and org_codes[row.code] != email):
            row.issues.append("That person code is used on another row.")
        row.code = existing_org.get(email, row.code)
        row.department = _resolve(row, data.get("department_code", ""), "Department", codes)
        row.location = _resolve(row, data.get("location_code", ""), "Location", codes)
        row.designation = data.get("designation") or None
        row.limit = _get_limit(row, data.get("approval_limit", ""))
        row.manager = data.get("manager_email", "").lower()
        if not row.manager and (manager_code := data.get("manager_code")):
            row.manager = email_by_code.get(manager_code) or ""
            if not row.manager:
                row.issues.append(f"Unknown manager code: {manager_code}")
        requested = role_index.get(data.get("code", ""), []) + [
            {"role": role.strip()} for role in re.split(r"[,;|]", data.get("roles", "")) if role.strip()
        ]
        if not requested and row.user_id is None:
            requested = [{"role": "Requester"}]
        current = held.get(row.user_id or 0, set())
        for grant in requested:
            role = known_roles.get(grant["role"].lower().replace(" ", "_"))
            if role is None:
                row.issues.append(f"Unknown role: {grant['role'] or '(blank)'}")
                continue
            scope = RoleScope(
                role,
                _resolve(row, grant.get("scope_location", ""), "Location", codes, scope=True),
                _resolve(row, grant.get("scope_department", ""), "Department", codes, scope=True),
            )
            if role == "Admin" and scope not in current:
                row.warnings.append("Grant the Admin role separately using Users and roles.")
            elif scope not in row.grants:
                row.grants.append(scope)
        if row.user_id is None and not row.grants and not row.issues:
            row.issues.append("Choose a login role other than Admin for the new person.")
        prospective = set(row.grants) | current
        capabilities = set().union(*(actions[grant.role] for grant in prospective))
        duties = [duty for duty, needed in _DUTY_ACTIONS.items() if capabilities & needed]
        if len(duties) > 1:
            row.warnings.append(
                "Segregation of duties: " + ", ".join(duties) + ". A case needs a different person for each duty."
            )
    _check_managers(plan, existing_org, manager_of)
    for line, data in role_rows:
        code = data["user_code"]
        if code not in file_codes:
            plan.append(PeopleRow(line, "Roles", "", "", issues=[f"No people row for user code: {code or '(blank)'}"]))
    return plan


def _check_managers(rows: list[PeopleRow], existing: dict[str, str], graph: dict[str, str]) -> None:
    candidates = {row.email: row.code or f"upload:{row.email}" for row in rows if not row.issues}
    lookup = existing | candidates
    for row in rows:
        if row.issues or not row.manager:
            continue
        if manager := lookup.get(row.manager):
            graph[lookup[row.email]] = manager
        else:
            row.issues.append(f"Unknown manager: {row.manager}")
    for row in rows:
        if row.issues or not row.manager:
            continue
        code = lookup[row.email]
        seen = {code}
        while manager := graph.get(code):
            if manager in seen:
                row.issues.append("The manager assignment creates a reporting cycle.")
                break
            seen.add(manager)
            code = manager


def people_plan_digest(ctx: routing.TenantContext, rows: list[PeopleRow]) -> str:
    payload = json.dumps([ctx.slug, ctx.user_id, [asdict(row) for row in rows]], default=str, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _upload_profile(db: Session, row: PeopleRow, uid: int, actor: Actor) -> None:
    db.execute(text("update user_profile set display_name = :n where user_id = :u"), {"n": row.name, "u": uid})
    code = row.code or f"PERSON-{uid}"
    result = db.execute(
        text("""
        insert into org_user (code, email, name, designation, department_code, location_code, approval_limit, active)
        values (:c, :e, :n, :title, :dept, :loc, :lim, true)
        on conflict (code) do update set name = excluded.name,
            designation = coalesce(excluded.designation, org_user.designation),
            department_code = coalesce(excluded.department_code, org_user.department_code),
            location_code = coalesce(excluded.location_code, org_user.location_code),
            approval_limit = coalesce(excluded.approval_limit, org_user.approval_limit)
        where lower(org_user.email) = excluded.email
        returning code
        """),
        {
            "c": code,
            "e": row.email,
            "n": row.name,
            "title": row.designation,
            "dept": row.department,
            "loc": row.location,
            "lim": row.limit,
        },
    ).scalar_one_or_none()
    if result is None:
        raise ValueError("That person code is used on another row.")
    audit.record(
        db,
        actor,
        "user.upload_profile",
        "user",
        uid,
        after={
            "code": code,
            "name": row.name,
            "department": row.department,
            "location": row.location,
            "designation": row.designation,
            "approval_limit": row.limit,
        },
    )
    db.commit()


def _upload_rights(db: Session, ctx: routing.TenantContext, row: PeopleRow, uid: int, roles: list[RoleScope]) -> None:
    from p2p.platform import setting_changes

    actor = user(ctx.user_id)
    current = {
        RoleScope(role, loc, dept)
        for role, loc, dept in db.execute(
            text("select role, scope_location, scope_department from user_role where user_id = :u"), {"u": uid}
        )
    }
    for grant in roles:
        if grant not in current and grant.role != "Admin":
            setting_changes.submit(
                db, actor, "role_grant", {"user_id": uid, **asdict(grant)}, "Bulk people upload", tenant=ctx.slug
            )
    if row.limit is not None:
        setting_changes.submit(
            db,
            actor,
            "limit_set",
            {"user_id": uid, "document": "request", "max_value": str(row.limit), "location": row.location},
            "Bulk people upload",
            tenant=ctx.slug,
        )


def _upload_manager(db: Session, ctx: routing.TenantContext, row: PeopleRow, uid: int) -> None:
    from p2p.platform import setting_changes

    manager = db.execute(
        text("select code from org_user where lower(email) = :e and active order by code limit 1"), {"e": row.manager}
    ).scalar_one_or_none()
    if manager is None:
        raise ValueError("The manager's people record was not saved.")
    setting_changes.submit(
        db,
        user(ctx.user_id),
        "manager",
        {"user_id": uid, "manager_code": manager},
        "Bulk people upload",
        tenant=ctx.slug,
    )


def apply_people(
    db: Session,
    ctx: routing.TenantContext,
    rows: list[PeopleRow],
    invite: Callable[[int], str],
) -> None:
    from p2p.platform import company_state, invites

    if company_state.is_closed(ctx.slug):
        raise HTTPException(403, company_state.NOT_TAKING_ACTIONS)
    statuses = invites.statuses(ctx.slug)
    saved = []
    for row in rows:
        if row.issues:
            continue
        uid = row.user_id
        roles = row.grants
        try:
            if uid is None:
                first = next((grant for grant in roles if grant.role != "Requester"), roles[0])
                roles = [grant for grant in roles if grant != first]
                uid = add_invited_person(
                    db,
                    ctx,
                    row.email,
                    row.name,
                    first.role,
                    "Bulk people upload",
                    location=first.location,
                    department=first.department,
                )
            _upload_profile(db, row, uid, user(ctx.user_id))
            _upload_rights(db, ctx, row, uid, roles)
            row.result = "Updated" if row.user_id else "Created"
            saved.append((row, uid))
        except (HTTPException, ValueError, IntegrityError) as exc:
            db.rollback()
            detail = exc.detail if isinstance(exc, HTTPException) else "This row could not be saved."
            row.issues.append(str(detail))
    for row, uid in saved:
        try:
            if row.manager:
                _upload_manager(db, ctx, row, uid)
            if statuses.get(uid) in {None, "Expired"}:
                status = invite(uid)
                if status == "Invited":
                    row.result += " and invited"
        except (HTTPException, ValueError, IntegrityError) as exc:
            db.rollback()
            detail = (
                exc.detail
                if isinstance(exc, HTTPException)
                else str(exc)
                if isinstance(exc, ValueError)
                else "This row could not be fully saved."
            )
            row.issues.append(str(detail))
