"""Matching a held invoice again, by itself, when what held it may have been put right (block 11, 3.5).

Every path that raises an order line's accepted quantity calls `after_accepted` after its own commit: a receipt and
an inspection (`receiving/goods.py`, which an ERP receipt import goes through), a service confirmation and an accepted
excess (H-1). A price hold is matched again when the order's price changes through an approved version
(`after_price_change`) and when a credit note against the invoice is approved (`after_credit_note`), and every night
for whatever was missed (`sweep`). The waiting invoices are taken oldest received first, then by number (OP-6), each
in its own transaction.

Only a hold the match itself can clear is matched again: never a manual block, a duplicate, or an invoice a person is
being asked to release (releasing a block is a proposal, CLAUDE.md rule 5). An arrival never clears a price block: a
price hold is matched again by its own events. Each invoice that clears gets an audit row with the reason.
"""

import logging
from collections.abc import Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import matching as rules
from p2p.formulas.invoice_holds import REASON_WORDS
from p2p.invoices import hold_tasks
from p2p.invoices import service as invoices
from p2p.platform import audit
from p2p.platform.sod import Actor

log = logging.getLogger(__name__)

REMATCH = Actor("service", "rematch")
NIGHTLY = Actor("service", "rematch-nightly")


def held(
    db: Session,
    reasons: Iterable[str],
    *,
    po_no: str | None = None,
    line_nos: Iterable[int] = (),
    invoice_no: str | None = None,
) -> list[str]:
    """The blocked order invoices with an open reason among `reasons` (on one of these order lines, or this invoice,
    when given), oldest received first. Left out: a manual block, a duplicate and an invoice with a release asked for;
    and an invoice on an order whose new version is not approved yet."""
    where = [
        "i.status = 'blocked' and i.type = 'invoice' and i.kind = 'po' and i.payment_block not in ('manual', 'duplicate')",
        "exists (select 1 from match_result m where m.invoice_no = i.no and m.resolved_at is null "
        "and exists (select 1 from unnest(coalesce(m.reasons, array[m.reason_codes])) r where r = any(:reasons)))",
        "not exists (select 1 from proposal p where p.action = 'invoice.release_block' and p.status = 'pending' "
        "and p.payload->>'invoice' = i.no)",
    ]
    wanted = list(reasons)
    params: dict[str, object] = {"reasons": wanted}
    if po_no is not None:
        lines = sorted({int(n) for n in line_nos})
        if not lines:
            return []
        where.append(
            "exists (select 1 from invoice_line l where l.invoice_no = i.no and l.po_no = :p and l.po_line_no = any(:ls))"
        )
        params |= {"p": po_no, "ls": lines}
    if invoice_no is not None:
        where.append("i.no = :n")
        params["n"] = invoice_no
    # an order being approved again has a price nobody approved yet, and every match judges the price again
    where.append(
        "not exists (select 1 from invoice_line l join po on po.no = l.po_no "
        "where l.invoice_no = i.no and po.status in ('draft', 'submitted'))"
    )
    sql = "select i.no from invoice i where " + " and ".join(where) + " order by i.received_on, i.no"  # noqa: S608 - fixed fragments
    return [str(r[0]) for r in db.execute(text(sql), params)]


def waiting(db: Session, po_no: str, line_nos: Iterable[int]) -> list[str]:
    """The blocked invoices with an open quantity or service reason on one of these order lines, oldest first."""
    return held(db, (rules.QTY, rules.SERVICE), po_no=po_no, line_nos=line_nos)


def _again(db: Session, no: str, actor: Actor, cause: str, *, keep_blocked: bool) -> bool:
    """Match one held invoice again. True when it cleared: approved for payment, with an audit row that says why.

    A hold that stays (`keep_blocked` false) leaves nothing behind, no new match rows and no audit, so the same check
    run again changes nothing. With `keep_blocked` the new match is kept, as an arrival of goods does."""
    before = hold_tasks.open_reasons(db, no)
    step = db.begin_nested()
    done = invoices.match_invoice(db, no, actor, commit=False, reason=cause)
    cleared = done.status == "approved"
    if cleared:
        words = ", ".join(REASON_WORDS.get(r, r) for r in before)
        audit.record(
            db, actor, "invoice.auto_cleared", "invoice", no,
            before={"status": "blocked", "reasons": before}, after={"status": "approved"},
            reason=f"{cause}; the hold ({words}) no longer applies",
        )  # fmt: skip
    if cleared or keep_blocked:
        step.commit()
        db.commit()
        hold_tasks.after_match(db, invoices.tenant_of(db), no)
    else:
        step.rollback()
    return cleared


def _clear(db: Session, numbers: Iterable[str], actor: Actor, cause: str, *, keep_blocked: bool = True) -> list[str]:
    """Match each again, one at a time; the numbers that cleared. One that fails is left as it was and logged."""
    cleared: list[str] = []
    for no in numbers:
        try:
            if _again(db, no, actor, cause, keep_blocked=keep_blocked):
                cleared.append(no)
        except Exception:  # noqa: BLE001 - one invoice that cannot be matched must not stop the others
            db.rollback()
            log.warning("invoice %s could not be matched again (%s)", no, cause, exc_info=True)
    return cleared


def after_accepted(
    db: Session, po_no: str, line_nos: Iterable[int], actor: Actor = REMATCH, *, grn: str | None = None
) -> list[str]:
    """Match again every invoice whose quantity or service hold one of these lines had; return the numbers approved."""
    approved: list[str] = []
    reason = f"goods accepted on {grn}" if grn else "accepted quantity rose"
    for no in waiting(db, po_no, line_nos):
        done = invoices.match_invoice(db, no, actor, reason=reason)
        hold_tasks.after_match(db, invoices.tenant_of(db), no)
        if done.status == "approved":
            approved.append(no)
    return approved


def after_price_change(
    db: Session, po_no: str, line_nos: Iterable[int], version: int, actor: Actor = REMATCH
) -> list[str]:
    """The price of these order lines changed in an approved version: match again the invoices held for their price."""
    cause = f"the price on {po_no} changed in version {version}"
    return _clear(db, held(db, (rules.PRICE,), po_no=po_no, line_nos=line_nos), actor, cause)


def after_credit_note(db: Session, note_no: str, actor: Actor = REMATCH) -> list[str]:
    """A credit note was approved: match again the invoice it names, if that is held for its price or for a quantity
    the note pays back (goods billed and not accepted)."""
    ref = db.execute(
        text("select ref_invoice_no from invoice where no = :n and type = 'credit_note' and status = 'approved'"),
        {"n": note_no},
    ).scalar()
    if ref is None:
        return []
    return _clear(db, held(db, (rules.PRICE, rules.QTY), invoice_no=str(ref)), actor, f"credit note {note_no} approved")


def sweep(db: Session, actor: Actor = NIGHTLY) -> list[str]:
    """The nightly check: match again every invoice held for quantity, service or price, and clear the ones whose hold
    no longer applies (goods received, a price corrected or credited, a tolerance widened since). Returns the numbers
    cleared, oldest received first."""
    reasons = (rules.QTY, rules.SERVICE, rules.PRICE)
    cleared = _clear(db, held(db, reasons), actor, "matched again in the nightly check", keep_blocked=False)
    hold_tasks.sync_all(db, invoices.tenant_of(db))  # a delivery date has passed, a dispatch note has come
    return cleared
