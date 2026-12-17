"""The supplier's links to answer an order in the portal or record a dispatch.

A link names one order, one supplier and one purpose ('respond': accept, decline or ask for a change; 'dispatch': record
what was shipped). It is signed (platform/signing.py, its own key), expires, and works once: the row in supplier_link is
marked used by the first answer, and a link for a version of the order that has since changed, for an order no longer in
the right state, or for an order of another supplier is refused. A respond link is for one version: every mailing of a
version issues its own, and an older version's link is refused as changed before anything else is said about the order
(DF-07). A dispatch link stays good across versions (OP-14). Opening the page changes nothing.

Answering from a respond link also needs a one-time code (D53): it is emailed only to the address the link was mailed to
(`sent_to`), while that address is still a registered contact of the order's supplier and the supplier is active
(OP-1, OP-19), and it works only on the link it was asked from. A forwarded link alone decides nothing. A link of an
older version can ask for the current version to be emailed to the supplier's contact, never shown on the page (OP-9).
The dispatch link needs no code (OP-3).
"""

import hmac
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_now
from p2p.masters import suppliers as supplier_records
from p2p.platform import audit, company_state, otp, public_url, ratelimit
from p2p.platform.signing import SignatureError, Signer
from p2p.platform.sod import Actor

EXPIRES_DAYS = {"respond": 14, "dispatch": 60}
OPEN_FOR = {"respond": ("sent",), "dispatch": ("sent", "acknowledged", "part_received")}
SIGNER = Signer("supplier-link")
CODES = otp.OneTimeCodes("po_answer")
NO_CODE = "We cannot send a code for this link: please ask the buyer to send the order again"
RESEND_GAP = 600  # seconds: the current version is emailed at most once per stale link in this time
_CHECK = (
    "select l.id, l.po_no, l.supplier_code, l.purpose, l.po_version, l.used_at, l.used_for, l.sent_to, "
    "l.issued_at, l.expires_at, p.status, p.version, "
    "p.supplier_code as po_supplier from supplier_link l join po p on p.no = l.po_no where l.id = :i"
)
ANSWER_EVENTS = """
            select a.result ->> 'kind' as kind, cast(a.result ->> 'answered_at' as timestamptz) as answered_at,
                   a.result ->> 'reason' as reason, null::text as change_status, null::text as new_value,
                   null::timestamptz as decided_at, null::text as change_kind, null::integer as line_no, 2 as priority
            from autopilot_supplier_answer a where a.po_no = v.po_no and a.po_version = v.version
              and a.result ? 'answered_at'
            union all
            select case when c.kind = 'decline' then 'decline' else 'change' end, c.created_at, c.reason,
                   c.status, c.new_value, c.decided_at, c.kind, c.po_line_no, 3
            from po_change c where c.po_no = v.po_no and c.po_version = v.version
            union all
            select 'accept', v.acknowledged_at, v.ack_note, null, null, null, null, null, 1
            where v.acknowledged_at is not null
"""
ANSWER_JOIN = f"""
    left join lateral (
        select kind, answered_at, reason, change_status, new_value, decided_at, change_kind, line_no
        from ({ANSWER_EVENTS}) answers
        order by case when change_status in ('proposed', 'waiting_approval') then 0 else 1 end,
                 answered_at desc, priority desc
        limit 1
    ) response on true
"""  # noqa: S608 - fixed query fragment


class LinkError(Exception):
    """The link cannot be used: altered, expired, used, or the order is no longer waiting for this answer."""


class StaleLink(LinkError):
    """A respond link of a version the order has moved on from (block 7 R23): the page says which version is current."""

    def __init__(self, message: str, link_version: int) -> None:
        super().__init__(message)
        self.link_version = link_version


class AnsweredLink(LinkError):
    def __init__(self, kind: str, at: datetime, *, superseded: bool) -> None:
        super().__init__("this link has already been used: it works once")
        self.kind, self.at, self.superseded = kind, at, superseded


@dataclass(frozen=True)
class Link:
    tenant: str
    id: int
    po_no: str
    supplier_code: str
    purpose: str
    expires: int
    token: str = field(default="", repr=False, compare=False)


def issue(
    db: Session, tenant: str, po_no: str, purpose: str, *, sent_to: str | None = None, now: datetime | None = None
) -> str:
    """Make a link for the order's supplier and return its token. `sent_to` is the address its mail goes to (for a
    respond link, the only address its code goes to). The caller commits."""
    now = now or datetime.now(UTC)
    po = db.execute(text("select supplier_code, version from po where no = :n"), {"n": po_no}).one()
    expires = now + timedelta(days=EXPIRES_DAYS[purpose])
    link_id = db.execute(
        text(
            "insert into supplier_link (po_no, supplier_code, purpose, po_version, issued_at, expires_at, sent_to) "
            "values (:p, :s, :k, :v, :n, :e, :t) returning id"
        ),
        {"p": po_no, "s": po[0], "k": purpose, "v": po[1], "n": now, "e": expires, "t": sent_to},
    ).scalar_one()
    audit.record(
        db, audit.SYSTEM, "supplier_link.issue", "po", po_no,
        after={"link": int(link_id), "purpose": purpose, "version": int(po[1]), "to": sent_to},
    )  # fmt: skip
    return SIGNER.sign([tenant, int(link_id), po_no, str(po[0]), purpose, int(expires.timestamp())])


def url(token: str) -> str:
    return f"{public_url.base()}/supplier/{token}"


def read(token: str, *, now: float | None = None) -> Link:
    """The link a token stands for. Raises LinkError for anything altered, malformed or expired."""
    try:
        tenant, link_id, po_no, supplier, purpose, expires = SIGNER.read(token)
    except SignatureError as exc:
        raise LinkError(str(exc)) from None
    except ValueError:
        raise LinkError("this link is not valid") from None
    if (time.time() if now is None else now) > int(expires):
        raise LinkError("this link has expired: please reply to the order email instead")
    return Link(str(tenant), int(link_id), str(po_no), str(supplier), str(purpose), int(expires), token)


def check(
    db: Session,
    link: Link,
    *,
    lock: bool = False,
    allow_recorded: bool = False,
    require_open: bool = True,
) -> dict[str, Any]:
    """The order, if the link may still be used for it. With `lock` the link row is held until the caller commits."""
    row = (
        db.execute(
            text(_CHECK + " for update of l" if lock else _CHECK),
            {"i": link.id},
        )
        .mappings()
        .first()
    )
    if row is None or (row["po_no"], row["supplier_code"], row["purpose"]) != (
        link.po_no,
        link.supplier_code,
        link.purpose,
    ):
        raise LinkError("this link is not valid")
    if row["po_supplier"] != link.supplier_code:
        raise LinkError(f"order {link.po_no} is not placed with you")
    if row["expires_at"] <= datetime.now(UTC):
        raise LinkError("this link has expired: please reply to the order email instead")
    if not require_open:
        return dict(row)
    if allow_recorded and row["used_at"] is not None:
        return dict(row)
    if link.purpose == "respond" and row["used_at"] is not None:
        raise AnsweredLink(row["used_for"], row["used_at"], superseded=row["po_version"] != row["version"])
    # the version first: after a revision an older version's link always says the order changed (R23), never the state
    # the order is in for us now; a link of that version already used says so too
    if row["po_version"] != row["version"]:
        used = " (this link has also been used already: it works once)" if row["used_at"] is not None else ""
        raise StaleLink(
            f"order {link.po_no} has changed since this link was sent{used}: please use the latest email",
            int(row["po_version"]),
        )
    if row["used_at"] is not None:
        raise LinkError("this link has already been used: it works once")
    if link.purpose == "respond" and (answered := answer_for_version(db, link.po_no, row["po_version"])):
        fresh_after_rejection = (
            answered["change_status"] == "rejected"
            and answered["decided_at"]
            and row["issued_at"] >= answered["decided_at"]
        )
        if not fresh_after_rejection:
            raise AnsweredLink(answered["kind"], answered["answered_at"], superseded=False)
    if row["status"] not in OPEN_FOR[link.purpose]:
        raise LinkError(f"order {link.po_no} is {str(row['status']).replace('_', ' ')}: nothing more can be done here")
    return dict(row)


def answer_for_version(db: Session, po_no: str, version: int) -> dict[str, Any] | None:
    row = (
        db.execute(
            text(f"""
            select response.* from po_version v {ANSWER_JOIN}
            where v.po_no = :n and v.version = :v and response.answered_at is not null
        """),  # noqa: S608 - fixed query fragment
            {"n": po_no, "v": version},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def stages(db: Session, orders: list[str] | None = None) -> dict[str, Any]:
    rows = db.execute(
        text(f"""
            select p.no, p.status, v.version, coalesce(v.sent_at, p.sent_at) as sent_at,
                   response.kind, response.answered_at, response.reason, response.change_status, response.new_value,
                   response.change_kind, response.line_no,
                   (select max(l.promised_date) from po_line l where l.po_no = p.no
                    and l.status <> 'cancelled') as promised_date,
                   (p.status in ('sent', 'acknowledged') and p.hold_reason is null and response.kind is not null
                    and not exists (select 1 from dispatch_note d where d.po_no = p.no)
                    and not exists (select 1 from invoice_line il join invoice i on i.no = il.invoice_no
                                    where il.po_no = p.no and i.status <> 'cancelled')
                    and not exists (select 1 from po_line l where l.po_no = p.no and l.received_qty > 0)) as can_reopen
            from po p join po_version v on v.po_no = p.no and v.version = p.version
            {ANSWER_JOIN}
            where (cast(:orders as text[]) is null or p.no = any(:orders))
              and (v.sent_at is not null or p.sent_at is not null)
            order by p.created_at desc, p.no desc limit 500
        """),  # noqa: S608 - fixed query fragment
        {"orders": orders},
    ).mappings()
    return {row["no"]: dict(row) for row in rows}


def use(db: Session, link: Link, what: str) -> None:
    """Mark the link used (the caller commits with the answer it carried)."""
    db.execute(
        text("update supplier_link set used_at = :at, used_for = :w where id = :i"),
        {"at": business_now(), "w": what, "i": link.id},
    )


# ---- the one-time code on the supplier's answer (D53) -----------------------------------------------------------------


def mask(address: str | None) -> str:
    """An address as the page shows it: first letter, ****, @domain (s****@deccancastings.example)."""
    local, at, domain = str(address or "").partition("@")
    return f"{local[:1]}****@{domain}" if at and local else "****"


def code_ref(link: Link, *, view: bool = False) -> str:
    """A code works only on the link it was asked from."""
    return f"{link.po_no}:{link.id}" + (":view" if view else "")


def code_address(db: Session, link: Link, row: dict[str, Any]) -> str:
    """The address a code for this link goes to: the one its mail went to, while that is still a registered contact of
    the order's supplier and the supplier is active (OP-1, OP-19)."""
    address = row.get("sent_to")
    status = db.execute(text("select status from supplier where code = :c"), {"c": link.supplier_code}).scalar()
    if not address or status != "active" or not supplier_records.is_contact(db, link.supplier_code, str(address)):
        raise LinkError(NO_CODE)
    return str(address)


def check_for_view(db: Session, link: Link, *, lock: bool = False) -> dict[str, Any]:
    """A used response link can authenticate a read of the same issued version."""
    try:
        check(db, link, lock=lock)
    except AnsweredLink:
        return check(db, link, require_open=False, lock=lock)
    raise LinkError("Use the answer link in your order email.")


def send_code(
    db: Session,
    link: Link,
    *,
    codes: otp.OneTimeCodes = CODES,
    rule_version: str | None = None,
    view: bool = False,
) -> str:
    """Email a one-time code for this link to the address it was mailed to and return that address. Nothing on the
    order changes."""
    if link.purpose != "respond":
        raise LinkError("this link needs no code")
    check_link = check_for_view if view else check
    address = code_address(db, link, check_link(db, link, lock=True))
    try:
        return codes.issue_to(
            db, code_ref(link, view=view), address,
            subject=f"Your code to {'view' if view else 'answer'} purchase order {link.po_no}",
            supplier_code=link.supplier_code, rule_version=rule_version,
        )  # fmt: skip
    except otp.CodeError as exc:
        raise LinkError(str(exc)) from None


def _require_respond_link(db: Session, link: Link) -> None:
    if link.purpose != "respond" or link != read(link.token) or link.tenant != company_state.slug_of_session(db):
        raise LinkError("this link is not valid")


def verify(
    db: Session,
    link: Link,
    code: str | None,
    *,
    codes: otp.OneTimeCodes = CODES,
    rule_version: str | None = None,
    view: bool = False,
) -> dict[str, Any]:
    """Let an answer through with the right code. A wrong, expired or locked code is refused (otp commits that and
    nothing else). The link is locked and checked again once the code is accepted; the code is used in the caller's
    transaction, so it commits with the answer. Returns the link's row with `code_id` and `address`."""
    _require_respond_link(db, link)
    check_link = check_for_view if view else check
    row = check_link(db, link, lock=True)
    address = code_address(db, link, row)
    try:
        codes.verify_address(db, code_ref(link, view=view), address, code, rule_version=rule_version)
    except otp.CodeError as exc:
        db.rollback()
        raise LinkError(str(exc)) from None
    row = check_link(db, link, lock=True)
    row["code_id"] = db.execute(
        text(
            "select id from one_time_code where purpose = :p and ref = :r and status = 'used' order by id desc limit 1"
        ),
        {"p": CODES.purpose, "r": code_ref(link, view=view)},
    ).scalar()
    row["address"] = address
    return row


def verify_answer(db: Session, link: Link, code: str | None, *, version: int | None = None) -> dict[str, Any]:
    """Authenticate a new answer or a read of the already recorded result of this link."""
    _require_respond_link(db, link)
    row = check(db, link, lock=True, allow_recorded=True)
    if version is not None and row["po_version"] != version:
        raise LinkError("this link does not answer that order version")
    if row["used_at"] is None:
        return verify(db, link, code)
    address = code_address(db, link, row)
    limit_key = f"supplier-answer-retry:{link.tenant}:{link.id}"
    window = CODES.ttl.total_seconds()
    if ratelimit.count(limit_key, window) >= CODES.max_attempts:
        raise LinkError("this link has already been used: it works once")
    used = db.execute(
        text("""
        select id, code_hash from one_time_code
        where purpose = :p and ref = :r and lower(address) = :a and status = 'used'
        order by id desc limit 1
    """),
        {"p": CODES.purpose, "r": code_ref(link), "a": address.lower()},
    ).first()
    if (
        used is None
        or not code
        or not hmac.compare_digest(
            used.code_hash,
            CODES._hash(code_ref(link), address.lower(), code),
        )
    ):
        if code:
            ratelimit.add(limit_key)
        raise LinkError("this link has already been used: it works once")
    return {**row, "address": address, "code_id": used.id}


# ---- a link of an older version (OP-9) --------------------------------------------------------------------------------


def stale_facts(db: Session, link: Link, link_version: int) -> dict[str, Any]:
    """What the page of an older version's link says: the version now, when it was made and emailed, to whom (masked),
    what changed, and whether the current version can be emailed again."""
    from p2p.orders import versions  # noqa: PLC0415 - versions renders documents, which a link check need not load

    po = db.execute(text("select version, status from po where no = :n"), {"n": link.po_no}).one()
    current = db.execute(
        text("select made_at, sent_at, sent_to from po_version where po_no = :p and version = :v"),
        {"p": link.po_no, "v": po[0]},
    ).first()
    try:
        changed: dict[str, Any] | None = versions.compare(db, link.po_no, link_version, int(po[0]))
    except versions.VersionError:
        changed = None
    return {
        "po_no": link.po_no,
        "version": int(po[0]),
        "link_version": link_version,
        "revised_on": current[0] if current else None,
        "sent_on": current[1] if current else None,
        "sent_to": mask(current[2]) if current and current[2] else None,
        "changed": changed,
        "can_resend": po[1] == "sent",
    }


def resend_current(db: Session, tenant: str, link: Link) -> tuple[str, int]:
    """From a stale link: email a new respond link for the current version to the order's contact (never shown on the
    page), at most once per link in ten minutes. Returns the masked address and the version."""
    try:
        check(db, link)
    except StaleLink:
        pass
    else:
        raise LinkError("this link is for the current version of the order: use it to answer")
    status = db.execute(text("select status from po where no = :n"), {"n": link.po_no}).scalar()
    db.rollback()
    if status != "sent":
        raise LinkError(f"order {link.po_no} is {str(status).replace('_', ' ')}: nothing more can be done here")
    key = f"po-current:{tenant}:{link.id}"
    if ratelimit.count(key, RESEND_GAP) >= 1:
        raise LinkError("We emailed the current version a moment ago; please check your mail before asking again.")
    ratelimit.add(key)
    to, version = mail_current(
        db, tenant, link.po_no, why="asked for from a link of an older version", from_link=link.id
    )
    return mask(to), version


def mail_current(
    db: Session, tenant: str, po_no: str, *, why: str, actor: Actor = audit.SYSTEM, from_link: int | None = None
) -> tuple[str, int]:
    """A new respond link for the order's current version, mailed with that version's stored document to the order's
    contact; audit po.link_resend. Returns the address and the version. Commits and sends."""
    from p2p.orders import changes, versions  # noqa: PLC0415 - both build on this module

    po = dict(db.execute(text("select * from po where no = :n"), {"n": po_no}).mappings().one())
    contact = supplier_records.order_contact(db, po["supplier_code"])
    if contact is None:
        raise LinkError(f"the supplier {po['supplier_code']} has no email address on file")
    version = int(po["version"])
    issued = versions.issue_document(db, tenant, po_no)
    token = issue(db, tenant, po_no, "respond", sent_to=contact[0])
    audit.record(
        db, actor, "po.link_resend", "po", po_no,
        after={"version": version, "to": contact[0], "from_link": from_link}, reason=why,
    )  # fmt: skip
    db.commit()
    label = f" (version {version})" if version > 1 else ""
    changes.tell_supplier(
        db, po, f"Purchase order {po_no}{label}",
        f"Here is purchase order {po_no}{label} as it stands (attached). Please accept it, or tell us what you can do, "
        f"in the supplier portal. We email you a code to sign in:\n{url(token)}",
        document_ids=[issued.document_id] if issued else None, po_version=version,
    )  # fmt: skip
    return contact[0], version
