"""The words of the Finance invoice queues: which queue an invoice sits in, why a held one is held and who it waits for.

Plain code on codes the match and the diagnosis already produce; no number here decides anything.
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from p2p.formulas import matching as rules
from p2p.formulas.money import format_qty

NEW_STATUSES = frozenset({"received", "matched", "awaiting_authorisation", "awaiting_approval"})

# the diagnosis's cause (agents/invoice_exceptions.py) in the words the Invoices page shows
HOLD_WORDS = {
    "price_mismatch": "Price above the order",
    "qty_mismatch": "Quantity above received",
    "rejected_qty_invoiced": "Rejected goods invoiced",
    "goods_not_received": "Goods not received",
    "wrong_gstin": "GSTIN does not match",
    "composition_tax": "GST charged by a supplier who cannot",
    "e_invoice_missing": "E-invoice missing",
    "arithmetic": "Invoice does not add up",
    "service_not_confirmed": "Service not confirmed",
    "gst_mismatch": "GST does not match the order",
    "duplicate": "Possible duplicate",
}

# the match's own reason codes (match_result.reasons) in the same words
REASON_WORDS = {
    "price_variance": "Price above the order",
    "qty_over_received": "Quantity above received",
    "service_not_confirmed": "Service not confirmed",
    "irn_missing": "E-invoice missing",
    "gstin_mismatch": "GSTIN does not match",
    "gstin_missing": "GSTIN missing",
    "tax_not_allowed": "GST charged by a supplier who cannot",
    "tax_head": "GST split does not match the place of supply",
    "gst_mismatch": "GST does not match the order",
    "arithmetic_mismatch": "Invoice does not add up",
}

# an invoice whose only open issue is that goods it bills have not all been received yet is not a fault of the invoice
WAITING_WORDS = "Waiting for goods"
WAITING_QUEUE = "waiting"

# the diagnosis's fix: who has to act before the invoice can move
WAITING_FOR = {
    "credit_note": "Supplier",
    "corrected_invoice": "Supplier",
    "wait_for_receipt": "Store",
    "wait_for_confirmation": "Requester",
    "request_release": "Manager",
}


def queue_of(status: str, waiting_goods: bool = False, goods_arrived: bool = False) -> str:
    """The queue: new for an invoice nobody has decided on yet, hold for a blocked one, other for the rest. A blocked
    invoice that only waits for its goods is in the queue `waiting`: Finance has nothing to do on it, so it is in no
    Finance count or list of work (it is still found in All, by search and by its own link). When the goods have come
    and the match cleared it, it is new work for Finance (`goods_arrived`) until it is in a payment."""
    if status == "blocked":
        return WAITING_QUEUE if waiting_goods else "hold"
    if status == "approved" and goods_arrived:
        return "new"
    return "new" if status in NEW_STATUSES else "other"


def hold_words(cause: str | None, fallback: str = "") -> str:
    """Why an invoice is held, in words; the stored text when the cause has no wording of its own."""
    return HOLD_WORDS.get(cause or "", fallback)


def waiting_for(fix: str | None, *, release_pending: bool = False, duplicate: bool = False) -> str:
    """Who a held invoice waits for. A release proposal waits for the Manager; a duplicate waits for Finance itself."""
    if release_pending:
        return "Manager"
    if duplicate:
        return "Finance"
    return WAITING_FOR.get(fix or "", "Finance")


def waiting_for_goods(open_reasons: Collection[str], lines: Sequence[Mapping[str, Any]]) -> bool:
    """True when the one thing wrong with an invoice is a quantity above what was received, and every such line still
    bills no more than the order has open (ordered, less what other invoices already took): the goods may simply not
    have come yet. Any other reason, a quantity beyond the order, or a line that has no quantity reason, is not waiting.
    Each line gives `reasons`, `invoice_qty`, `order_qty` and `invoiced_by_others`."""
    if set(open_reasons) != {rules.QTY}:
        return False
    short = [ln for ln in lines if rules.QTY in ln["reasons"]]
    return bool(short) and all(ln["invoice_qty"] <= ln["order_qty"] - ln["invoiced_by_others"] for ln in short)


def order_difference(taxable: Decimal, ordered_taxable: list[Decimal | None]) -> Decimal | None:
    """What the invoice's taxable value is above (or below) the same quantities at the order's price; None when a line
    has no order price to compare with."""
    if not ordered_taxable or any(value is None for value in ordered_taxable):
        return None
    return taxable - sum((v for v in ordered_taxable if v is not None), Decimal(0))


def invoice_flags(
    matches: list[dict[str, Any]],
    *,
    duplicate_of: str | None,
    suspect_of: str | None,
    msme_deadline: date | None,
    status: str,
    today: date,
    warn_days: int,
    waiting_goods: bool = False,
) -> list[dict[str, str]]:
    """What is wrong with an invoice, one short line each (kind, words, tone); nothing for what is fine. The figures
    are the match's own (tolerance used, difference found); a small supplier's deadline is flagged inside the warning days.
    An invoice only waiting for goods says so in a neutral tone, not red."""
    out: list[dict[str, str]] = []
    for m in matches:
        reasons = set(m.get("reasons") or [])
        basis = m.get("basis") or {}
        if "price_variance" in reasons and basis.get("rate_pct") is not None:
            allowed = (
                f" (allowed {format_qty(basis['price_pct_limit'])}%)"
                if basis.get("price_pct_limit") is not None
                else ""
            )
            out.append({"kind": "price", "tone": "red",
                        "text": f"Price above the order by {format_qty(basis['rate_pct'])}%{allowed}"})  # fmt: skip
        if "qty_over_received" in reasons and m.get("qty_var") is not None:
            over = f"quantity above received by {m['qty_var']}"
            out.append({"kind": "quantity", "tone": "neutral", "text": f"{WAITING_WORDS}: {over}"} if waiting_goods
                       else {"kind": "quantity", "tone": "red", "text": over.capitalize()})  # fmt: skip
        if "irn_missing" in reasons and not any(f["kind"] == "einvoice" for f in out):
            out.append({"kind": "einvoice", "tone": "red", "text": "E-invoice missing"})
    original = duplicate_of or suspect_of
    if original:
        out.append({"kind": "duplicate", "tone": "red", "text": f"Possible duplicate of {original}"})
    if msme_deadline is not None and status not in ("paid", "cancelled") and (msme_deadline - today).days <= warn_days:
        tone = "red" if msme_deadline <= today else "amber"
        out.append({"kind": "small_supplier", "tone": tone,
                    "text": f"Small supplier: pay by {msme_deadline.day} {msme_deadline:%b %Y}"})  # fmt: skip
    return out
