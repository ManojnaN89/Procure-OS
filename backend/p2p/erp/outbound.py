"""Posting a document out to the ERP, once (WP12 12.5).

An approved order can be handed to the client's ERP. The unit of idempotency is the document and its version: the same
number and version posted twice is one posting, and a posting that succeeded answers with the ERP's own document number
for ever after, because that number is what the receipt and the invoice will quote.

Success is only the ERP's own number: a connector's answer without one is a failure, and the table itself refuses a
`posted` row without it. A failure counts an attempt and waits longer each time (1, 2, 4, 8 minutes); after the fifth it
is `failed` and the person who keeps the connection is given the case by `erp/jobs.py` — never a silent drop.

Nothing here posts by itself: an order is submitted by a person (`POST /api/erp/postings`) or by the job that retries a
posting which is due.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents.autopilot_policy import business_date, policy_in_force
from p2p.erp import dynamics365, external_ref
from p2p.erp.base import Document, ErpConnector, PostingUnsupported
from p2p.erp.sap import SapErp
from p2p.erp.sap_posting import PostingReview, VerifiedOrder
from p2p.orders import autopilot_release, versions
from p2p.platform import audit
from p2p.platform.outbox import tenant_of
from p2p.platform.sod import Actor

ENTITY = "po"
MAX_ATTEMPTS = 5
POSTABLE = ("approved", "sent", "acknowledged", "part_received", "received", "closed")
SAP_CREATE_INTENT = "SAP order creation started. Check the SAP reference before another attempt."


class PostingError(Exception):
    """The order cannot be posted now: it is not approved, or its posting is waiting its turn."""


@dataclass(frozen=True)
class Posting:
    id: int
    connection_id: int
    entity: str
    document_no: str
    version: int
    status: str
    attempts: int
    next_attempt_at: datetime | None
    erp_document_no: str | None
    last_error: str | None
    system: str = "erp"
    task_id: int | None = None


def backoff(attempts: int) -> timedelta:
    """How long the next attempt waits: one minute, doubling, no longer than sixteen."""
    return timedelta(minutes=min(2 ** max(attempts - 1, 0), 16))


def _as_posting(row: dict[str, Any]) -> Posting:
    return Posting(
        int(row["id"]),
        int(row["connection_id"]),
        str(row["entity"]),
        str(row["document_no"]),
        int(row["version"]),
        str(row["status"]),
        int(row["attempts"]),
        row["next_attempt_at"],
        row["erp_document_no"],
        row["last_error"],
        str(row["system"]),
        int(row["task_id"]) if row["task_id"] is not None else None,
    )


def key_of(document_no: str, version: int, entity: str = ENTITY) -> str:
    return f"{entity}:{document_no}:v{version}"


def _connection(db: Session) -> dict[str, Any]:
    found = (
        db.execute(text("select id, name, system, kind, config from erp_connection order by id limit 1"))
        .mappings()
        .first()
    )
    if found is None:
        raise PostingError("the company has no ERP connection, so there is nothing to post an order to")
    return dict(found)


def external_system(connection: dict[str, Any]) -> str:
    """The name a key from this system is kept under: the connection's own when it gives one, else its connector."""
    from p2p.erp.sync import external_system as source

    return source(connection)


def _current_version(db: Session, po_no: str) -> int:
    found = db.execute(text("select max(version) from po_version where po_no = :p"), {"p": po_no}).scalar()
    if found is None:
        raise PostingError(f"{po_no} has no version to post")
    return int(found)


def _local_stage(db: Session, now: datetime) -> None:
    if policy_in_force(db, business_date(now)).po_mode != "local":
        raise PostingError("The purchase order stage is not owned locally")


def _locked_head(db: Session, po_no: str) -> dict[str, Any] | None:
    head = (
        db.execute(text("select status, version, approved_version from po where no = :n for update"), {"n": po_no})
        .mappings()
        .first()
    )
    return dict(head) if head else None


def _postable(db: Session, po_no: str, head: dict[str, Any] | None, version: int | None) -> tuple[int, bool]:
    if head is None:
        raise PostingError(f"there is no order {po_no}")
    if head["status"] not in POSTABLE:
        raise PostingError(f"{po_no} is {head['status']}: only an approved order is posted to the ERP")
    current = _current_version(db, po_no)
    number = version if version is not None else current
    if number != current or number != head["version"]:
        raise PostingError("Only the current PO version can be posted")
    release = autopilot_release.find(db, po_no, number)
    if release and release["state"] not in {"awaiting_approval", "releasing", "sent"}:
        raise PostingError("The Autopilot release does not permit posting")
    return number, release is not None


def _mirror_approval(head: dict[str, Any] | None, number: int, system: str) -> None:
    if head is None or head["approved_version"] != number:
        raise PostingError(f"Only the current approved platform order version can be mirrored to {system}.")


def _mirror_system(source: str) -> str | None:
    if source.startswith("erp:odoo:"):
        return "Odoo"
    if source.startswith(dynamics365.SOURCE_PREFIX):
        return "Dynamics"
    return None


def _associate(
    db: Session, posting_id: int, cases: list[str], po_no: str, number: int, has_release: bool
) -> dict[str, Any] | None:
    ref = str(posting_id)
    entry = autopilot_release.intent(db, "erp", ref)
    needs_link = entry is None and (cases or has_release)
    needs_release = has_release and entry is not None and entry["po_no"] is None and entry["claimed_at"] is None
    if needs_link or needs_release:
        autopilot_release.associate(
            db, "erp", ref, cases, po_no=po_no if has_release else None, version=number if has_release else None
        )
        entry = autopilot_release.intent(db, "erp", ref)
    return entry


def submit(
    db: Session,
    actor: Actor,
    po_no: str,
    *,
    version: int | None = None,
    tenant: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Post one version of one order, or hand back the posting that already is it. Commits."""
    now = now or datetime.now(UTC)
    cases = autopilot_release.po_cases(db, po_no)
    autopilot_release.lock_cases(db, cases)
    _local_stage(db, now)
    head = _locked_head(db, po_no)
    number, has_release = _postable(db, po_no, head, version)
    connection = _connection(db)
    source = external_system(connection)
    if system := _mirror_system(source):
        _mirror_approval(head, number, system)
    versions.snapshot_of(db, po_no, number)
    params = {"c": connection["id"], "e": ENTITY, "d": po_no, "v": number, "k": key_of(po_no, number)}

    def existing_posting() -> Posting | None:
        existing = (
            db.execute(
                text(
                    "select * from erp_posting where idempotency_key = :k or "
                    "(connection_id = :c and entity = :e and document_no = :d and version = :v) "
                    "order by (idempotency_key = :k) desc limit 1"
                ),
                params,
            )
            .mappings()
            .one_or_none()
        )
        return _as_posting(dict(existing)) if existing is not None else None

    posting = existing_posting()
    if posting is None:
        made = db.execute(
            text(
                "insert into erp_posting (connection_id, entity, document_no, version, idempotency_key, status, system) "
                "values (:c, :e, :d, :v, :k, 'pending', :s) on conflict do nothing returning id"
            ),
            {**params, "s": source},
        ).scalar_one_or_none()
        if made is None:
            posting = existing_posting()
    else:
        made = None
    if posting is not None:
        _associate(db, posting.id, cases, po_no, number, has_release)
        db.commit()
        return _shown(posting)
    if made is None:
        raise PostingError("The posting conflicted with a row that could not be found")
    _associate(db, int(made), cases, po_no, number, has_release)
    audit.record(
        db, actor, "erp.posting", ENTITY, po_no,
        after={"version": number, "connection": connection["id"], "key": key_of(po_no, number)},
        reason=f"post {po_no} version {number} to the ERP",
    )  # fmt: skip
    db.commit()
    return attempt(db, actor, int(made), tenant=tenant, now=now)


def attempt(
    db: Session, actor: Actor, posting_id: int, *, tenant: str | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """Make one attempt: the ERP's own number on success, else a counted failure and a later try. Commits."""
    source = db.execute(
        text("select system, connection_id, document_no from erp_posting where id = :id"), {"id": posting_id}
    ).first()
    if source is None:
        raise PostingError("there is no such posting")
    if not source.system.startswith("sap:"):
        return _attempt(db, actor, posting_id, source.document_no, tenant=tenant, now=now)
    # A dedicated lock survives the commit that journals the create intent, and serializes different PO versions.
    with db.get_bind().engine.begin() as lock:
        lock.execute(
            text("select pg_advisory_xact_lock(hashtext(:key))"), {"key": f"erp-connection:{source.connection_id}"}
        )
        return _attempt(db, actor, posting_id, source.document_no, tenant=tenant, now=now)


def _attempt(
    db: Session, actor: Actor, posting_id: int, po_no: str, *, tenant: str | None, now: datetime | None
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    cases = autopilot_release.po_cases(db, po_no)
    intent = autopilot_release.intent(db, "erp", str(posting_id))
    lock_keys = sorted(set(cases) | set(intent["case_keys"])) if intent else cases
    autopilot_release.lock_cases(db, lock_keys)
    _local_stage(db, now)
    head = _locked_head(db, po_no)
    posting = _again(db, posting_id, lock=True)
    if posting.status == "posted":
        return _shown(posting)  # the number it already has is the answer; the ERP is not asked twice
    if posting.status == "failed":
        raise PostingError(
            f"{posting.document_no} v{posting.version} gave up after {posting.attempts} attempts: {posting.last_error}"
        )
    if posting.next_attempt_at is not None and posting.next_attempt_at > now:
        raise PostingError(
            f"posting {posting.document_no} v{posting.version} waits until "
            f"{posting.next_attempt_at.isoformat(timespec='minutes')} after {posting.attempts} failed attempts"
        )
    number, has_release = _postable(db, po_no, head, posting.version)
    mirror_system = _mirror_system(posting.system)
    if mirror_system:
        _mirror_approval(head, number, mirror_system)
    entry = _associate(db, posting.id, cases, po_no, number, has_release)

    def claim_handoff() -> bool:
        if entry is None or entry["po_no"] is None or entry["claimed_at"] is not None:
            return False
        if not autopilot_release.claim(db, tenant or tenant_of(db), entry, now):
            db.commit()
            raise autopilot_release.ReleaseError("Autopilot refused this ERP handoff")
        return True

    try:
        from p2p.erp.sync import ErpError

        try:
            connector = _connector(db, posting.connection_id, posting.system)
        except PostingError:
            if posting.system.startswith("sap:"):
                raise PostingReview(
                    "The SAP source changed. Reconcile the posting with the source that accepted it."
                ) from None
            raise
        except ErpError as exc:
            if posting.system.startswith("sap:"):
                raise PostingReview(str(exc)) from None
            raise
        if isinstance(connector, SapErp):
            verified = _post_sap(db, actor, posting, connector, claim_handoff=claim_handoff)
            try:
                with db.begin_nested():
                    _posted(db, actor, posting, verified.number, tenant=tenant)
                    for native, local in verified.lines.items():
                        external_ref.remember(
                            db,
                            actor,
                            entity="po_line",
                            system=posting.system,
                            external_key=external_ref.po_line_key(verified.number, int(native)),
                            internal_id=external_ref.po_line_key(posting.document_no, int(local)),
                        )
            except external_ref.ExternalRefError:
                raise PostingReview(
                    "The native SAP order is already linked to another order. Review the link."
                ) from None
        elif posting.system.startswith("sap:"):
            raise PostingReview("The SAP source changed. Reconcile the posting with the source that accepted it.")
        else:
            document = Document(
                ENTITY,
                posting.document_no,
                posting.version,
                _payload(
                    db,
                    posting.document_no,
                    posting.version,
                    odoo=posting.system.startswith("erp:odoo:"),
                    approved=posting.system.startswith(dynamics365.SOURCE_PREFIX),
                ),
            )
            if claim_handoff():
                db.commit()
                # Keep the claim durable, then recheck the order and serialize the transport on its posting row.
                autopilot_release.lock_cases(db, lock_keys)
                current_head = _locked_head(db, po_no)
                if (latest := _again(db, posting.id, lock=True)) != posting:
                    db.commit()
                    return _shown(latest)
                _local_stage(db, now)
                _postable(db, po_no, current_head, number)
                if mirror_system:
                    _mirror_approval(current_head, number, mirror_system)
            erp_number = connector.post(document)
            _posted(db, actor, posting, erp_number, tenant=tenant)
        db.commit()
        return _shown(_again(db, posting.id))
    except autopilot_release.ReleaseError as exc:
        raise PostingError(str(exc)) from exc
    except PostingReview as exc:
        _failed(db, actor, posting, str(exc), tenant=tenant, now=now, review=True)
        db.commit()
        return _shown(_again(db, posting.id))
    except (PostingError, PostingUnsupported, ValueError) as exc:
        _failed(
            db,
            actor,
            posting,
            str(exc),
            tenant=tenant,
            now=now,
            review=posting.last_error == SAP_CREATE_INTENT,
        )
        db.commit()
        return _shown(_again(db, posting.id))


def _approved_snapshot(db: Session, po_no: str, version: int) -> dict[str, Any]:
    snapshot = db.execute(
        text("select snapshot from po_approved_version where po_no = :no and version = :version"),
        {"no": po_no, "version": version},
    ).scalar()
    if not isinstance(snapshot, dict) or not snapshot:
        raise PostingReview("Post an immutable purchase order version that was explicitly approved.")
    return snapshot


def _post_sap(
    db: Session, actor: Actor, posting: Posting, connector: SapErp, *, claim_handoff: Callable[[], bool]
) -> VerifiedOrder:
    if connector.posting_problem:
        raise PostingUnsupported(connector.posting_problem)
    if posting.system != connector.source:
        raise PostingReview("The SAP source changed. Reconcile the posting with the source that accepted it.")
    params = {"no": posting.document_no, "version": posting.version, "source": posting.system}
    approval = _approved_snapshot(db, posting.document_no, posting.version)
    if db.execute(
        text(
            "select 1 from erp_posting where document_no = :no and system = :source and version <> :version "
            "and (status = 'posted' or last_error = :intent or exists ("
            "select 1 from audit_event a where a.entity = 'erp_posting' and a.entity_id = erp_posting.id::text "
            "and a.action in ('erp.sap_create_intent', 'erp.sap_posting_review'))) limit 1"
        ),
        {**params, "intent": SAP_CREATE_INTENT},
    ).scalar():
        raise PostingReview("A different PO version was sent to SAP. Agree the amendment before posting.")

    def before_create() -> None:
        claim_handoff()
        db.execute(
            text("update erp_posting set last_error = :e where id = :id"), {"e": SAP_CREATE_INTENT, "id": posting.id}
        )
        audit.record(
            db,
            actor,
            "erp.sap_create_intent",
            "erp_posting",
            posting.id,
            after={"document_no": posting.document_no, "version": posting.version},
        )
        db.commit()

    approved = Document(ENTITY, posting.document_no, posting.version, {"document": approval})
    return connector.verify_posting(
        approved, reconcile_only=posting.last_error == SAP_CREATE_INTENT, before_create=before_create
    )


def run_due(
    db: Session, actor: Actor, *, tenant: str | None = None, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Every posting whose next attempt is due, tried once. The worker's morning sweep and a person's nudge."""
    now = now or datetime.now(UTC)
    due = [
        int(r[0])
        for r in db.execute(
            text(
                "select id from erp_posting where status = 'pending' "
                "and (next_attempt_at is null or next_attempt_at <= :now) order by id"
            ),
            {"now": now},
        )
    ]
    out = []
    for posting_id in due:
        try:
            out.append(attempt(db, actor, posting_id, tenant=tenant, now=now))
        except PostingError:
            continue
    return out


def _connector(db: Session, connection_id: int, expected_system: str) -> ErpConnector:
    from p2p.erp import sync as syncing  # noqa: PLC0415 - the sync owns how a connection becomes a reader

    connection = syncing._connection(db, connection_id)  # noqa: SLF001 - the one reader of a connection row
    if external_system(connection) != expected_system:
        raise PostingError("the ERP source changed after this purchase order was queued; review the posting")
    return syncing._connector(db, connection)  # noqa: SLF001


def _payload(db: Session, po_no: str, version: int, *, odoo: bool = False, approved: bool = False) -> dict[str, Any]:
    """What the ERP is given: the order as that version says it, from the version's own snapshot."""
    if approved:
        return {"document": _approved_snapshot(db, po_no, version)}
    snapshot = versions.snapshot_of(db, po_no, version)
    document = snapshot.as_json()
    if odoo:
        ordered = db.execute(
            text(
                "select (made_at at time zone 'Asia/Kolkata')::date from po_version where po_no = :p and version = :v"
            ),
            {"p": po_no, "v": version},
        ).scalar_one()
        document.update(currency="INR", ordered_on=ordered.isoformat())
    return {"document": document}


def _posted(db: Session, actor: Actor, posting: Posting, erp_number: str, *, tenant: str | None) -> None:
    number = str(erp_number or "").strip()
    if not number:
        _failed(db, actor, posting, "the ERP answered without its own document number", tenant=tenant, now=None)
        return
    db.execute(
        text(
            "update erp_posting set status = 'posted', attempts = attempts + 1, posted_at = now(), "
            "erp_document_no = :n, last_error = null, next_attempt_at = null where id = :i"
        ),
        {"n": number, "i": posting.id},
    )
    external_ref.remember(
        db,
        actor,
        entity=ENTITY,
        system=posting.system,
        external_key=number,
        internal_id=posting.document_no,
        label=posting.document_no,
    )
    audit.record(
        db, actor, "erp.posted", ENTITY, posting.document_no,
        after={"version": posting.version, "erp_document_no": number, "system": posting.system},
        reason=f"the ERP took {posting.document_no} v{posting.version} as {number}",
    )  # fmt: skip


def _failed(
    db: Session,
    actor: Actor,
    posting: Posting,
    error: str,
    *,
    tenant: str | None,
    now: datetime | None,
    review: bool = False,
) -> None:
    attempts = posting.attempts + 1
    gave_up = review or attempts >= MAX_ATTEMPTS
    when = None if gave_up else (now or datetime.now(UTC)) + backoff(attempts)
    db.execute(
        text("update erp_posting set status = :s, attempts = :a, next_attempt_at = :w, last_error = :e where id = :i"),
        {"s": "failed" if gave_up else "pending", "a": attempts, "w": when, "e": error, "i": posting.id},
    )
    audit.record(
        db, actor, "erp.post_failed", ENTITY, posting.document_no,
        after={"version": posting.version, "attempt": attempts, "gave_up": gave_up, "next_attempt_at": str(when)},
        reason=error,
    )  # fmt: skip
    if review and posting.system.startswith("sap:"):
        audit.record(db, actor, "erp.sap_posting_review", "erp_posting", posting.id, reason=error)
    if gave_up and tenant:
        _case(db, posting, error, tenant)
    elif when is not None and tenant:
        from p2p.erp import jobs  # noqa: PLC0415 - only a retry needs the worker

        jobs.queue_attempt(tenant, posting.id, when)


def _case(db: Session, posting: Posting, error: str, tenant: str) -> None:
    """After the last attempt, a case for the person who keeps the connection: the order is approved and not in the ERP."""
    from p2p.platform import tasks  # noqa: PLC0415 - only giving up opens a task

    if posting.task_id is not None:
        return  # the case is already with a person
    owner = db.execute(text("select user_id from user_role where role = 'Admin' order by user_id limit 1")).scalar()
    if owner is None:
        return  # nobody to give it to: the audit row above is the record
    made = tasks.create_task(
        db,
        tenant,
        kind="erp_posting",
        title=f"{posting.document_no} v{posting.version} could not be posted to the ERP",
        assignee=int(owner),
        sla_hours=8,
        payload={"posting_id": posting.id, "document_no": posting.document_no, "error": error},
        actor=audit.SYSTEM,
    )
    db.execute(text("update erp_posting set task_id = :t where id = :i"), {"t": made, "i": posting.id})
    audit.record(
        db, audit.SYSTEM, "erp.posting_case", ENTITY, posting.document_no,
        after={"task_id": made}, reason=error,
    )  # fmt: skip


def _again(db: Session, posting_id: int, *, lock: bool = False) -> Posting:
    sql = "select * from erp_posting where id = :i for update" if lock else "select * from erp_posting where id = :i"
    row = db.execute(text(sql), {"i": posting_id}).mappings().one()
    return _as_posting(dict(row))


def _shown(posting: Posting) -> dict[str, Any]:
    return {
        "id": posting.id,
        "connection_id": posting.connection_id,
        "entity": posting.entity,
        "document_no": posting.document_no,
        "version": posting.version,
        "status": posting.status,
        "attempts": posting.attempts,
        "next_attempt_at": posting.next_attempt_at.isoformat() if posting.next_attempt_at else None,
        "erp_document_no": posting.erp_document_no,
        "last_error": posting.last_error,
        "system": posting.system,
        "task_id": posting.task_id,
    }


def listing(db: Session, *, status: str | None = None, document_no: str | None = None) -> list[dict[str, Any]]:
    sql = "select * from erp_posting"
    where, params = [], {}
    if status is not None:
        where.append("status = :s")
        params["s"] = status
    if document_no is not None:
        where.append("document_no = :d")
        params["d"] = document_no
    if where:
        sql += " where " + " and ".join(where)
    return [_shown(_as_posting(dict(r))) for r in db.execute(text(sql + " order by id desc"), params).mappings()]


def detail(db: Session, posting_id: int) -> dict[str, Any]:
    row = db.execute(text("select * from erp_posting where id = :i"), {"i": posting_id}).mappings().first()
    if row is None:
        raise PostingError("there is no such posting")
    posting = _as_posting(dict(row))
    payload = _payload(db, posting.document_no, posting.version) if posting.status != "posted" else None
    return {**_shown(posting), "payload": payload}
