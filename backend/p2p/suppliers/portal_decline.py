"""A supplier says it will not quote a request: one audited write, and the buyer sees the refusal with its reason."""

from datetime import datetime
from typing import Any

from sqlalchemy import text

from p2p.platform import audit
from p2p.platform.supplier_portal_auth import PortalContext, PortalError
from p2p.suppliers import portal


def decline_rfq(ctx: PortalContext, no: str, *, reason: str, revision: int, key: str, now: datetime) -> dict[str, Any]:
    """Mark the request declined for this supplier. Refused once a quote is in, or when the request is no longer open;
    sending the same key again returns the first answer."""
    reason = reason.strip()
    if not reason:
        raise portal.invalid("Give the buyer a reason.")

    def write() -> dict[str, Any]:
        row = portal.rfq_row(ctx, no, for_write=True)
        portal.require_open(row, revision, now)
        quoted = ctx.db.execute(
            text("select 1 from quote where rfq_no = :n and supplier_code = :s limit 1"), {"n": no, "s": ctx.supplier}
        ).scalar()
        if quoted:
            raise PortalError(409, "quote_sent", "A quote has already been sent for this request")
        ctx.db.execute(
            text(
                "update rfq_supplier set declined = true, decline_reason = :r, responded_at = :now "
                "where rfq_no = :n and supplier_code = :s"
            ),
            {"r": reason, "now": now, "n": no, "s": ctx.supplier},
        )
        audit.record(
            ctx.db, ctx.actor, "rfq.supplier_declined", "rfq", no, after={"supplier": ctx.supplier}, reason=reason
        )
        return {"rfq_no": no, "status": "declined"}

    return portal.replay(
        ctx.db, ctx.actor, f"decline-rfq/{no}", key, {"reason": reason, "revision": revision}, write,
        policy_revision=ctx.policy_version.revision,
    )  # fmt: skip
