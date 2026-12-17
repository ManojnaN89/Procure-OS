"""Small helpers for the words people read: a count with its noun in the right number."""

import re


def count(n: int, noun: str, plural: str | None = None) -> str:
    """'1 line', '3 lines'; give the plural when adding an s is wrong ('1 person', '2 people')."""
    return f"{n} {noun if n == 1 else plural or noun + 's'}"


def working_days_words(n: int) -> str:
    """How long something has waited: 'today' for none, else '1 working day', '3 working days'."""
    return "today" if n == 0 else count(n, "working day")


def place_words(name: str) -> str:
    """Read a place named 'Plant, Chakan (Pune)' as 'Chakan plant' in a sentence."""
    plant = re.fullmatch(r"Plant, (.+?)(?: \([^()]+\))?", name, flags=re.IGNORECASE)
    return f"{plant[1]} plant" if plant else name


_UNIT_WORDS = {
    "NOS": "pcs",
    "PCS": "pcs",
    "OTH": "other",
    "OTHER": "other",
    "KGS": "kg",
    "KG": "kg",
    "LTR": "litre",
    "LITRE": "litre",
    "MTR": "m",
    "M": "m",
}


def unit_words(code: str | None) -> str:
    """A unit's display label, preserving units specific to the company."""
    raw = (code or "").strip()
    return _UNIT_WORDS.get(raw.upper(), raw)


JOB_NAMES = {
    "ai_daily_digest": "AI daily digest",
    "ai_digest_dispatch": "Send the AI daily digest",
    "ai_feed_project": "Update the AI activity feed",
    "ai_monitor_stuck": "Check for stalled cases",
    "alerts": "Raise alerts",
    "approval_remind": "Approval chasing",
    "approval_reply": "Read approval replies",
    "autonomy_finish_stop": "Finish an autopilot stop",
    "autopilot_po_release": "Release orders automatically",
    "autopilot_rfq_close": "Close RFQs after their deadline",
    "award_note": "Write award notes",
    "case_sweep": "Close cases that are resolved",
    "consolidation_expire_daily": "Expire combined-order options",
    "delivery_reminders": "Delivery reminders",
    "email": "Send email",
    "email_sweep": "Retry unsent email",
    "erp_post": "Post to the ERP",
    "erp_sync": "Sync with the ERP",
    "event_route": "Route business events to people",
    "forward_buy_daily": "Look for forward buys",
    "forward_buy_explain": "Explain forward-buy proposals",
    "forward_buy_item": "Check an item for a forward buy",
    "intake_email": "Read request emails",
    "mailbox_poll": "Mailbox reading",
    "order_closure": "Close finished orders",
    "order_request": "Make orders for approved requests",
    "payment_run_lapse": "Lapse payment runs nobody approved",
    "payment_run_propose": "Propose payment runs",
    "planning_explain": "Write planning notes",
    "planning_triggers": "Check planning triggers",
    "price_measures": "Measure price changes",
    "price_review_daily": "Daily price review",
    "price_review_item": "Review an item's price",
    "prospect_lapse_daily": "Lapse prospect suppliers",
    "read_counter_offer_reply": "Read counter-offer replies",
    "read_invoice_email": "Read invoice emails",
    "read_supplier_reply": "Read supplier replies",
    "replenishment": "Replenishment",
    "rfq_reminders": "Quote reminders",
    "send_email": "Send email",
    "send_po": "Send purchase order",
    "setup_change_expire": "Expire setup changes nobody decided",
    "source_request": "Sourcing",
    "sourcing_note": "Write sourcing notes",
    "stale_tasks": "Chase stale tasks",
    "store_check": "Store check",
    "supplier_chase": "Chase suppliers",
    "supplier_message": "Read supplier messages",
    "task_escalate": "Escalate overdue tasks",
}


def job_name(kind: str | None) -> str:
    """A background job's kind in words ('event_route' reads 'Route business events to people')."""
    raw = (kind or "").strip()
    return JOB_NAMES.get(raw) or raw.replace("_", " ").capitalize() or "Background job"


_BASELINE = {
    "invoice_date": "invoice",
    "receipt_date": "goods receipt",
    "acceptance_date": "acceptance",
    "R": "goods receipt",
    "A": "acceptance",
}
_DELIVERY = {
    "for_destination": "Delivered to our location",
    "ex_works": "Collected from your works",
    "door_delivery": "Delivered to the door",
}


def payment_terms_words(
    code: str | None, name: str | None = None, days: int | None = None, baseline: str | None = None
) -> str:
    """A stored payment-terms code in words ('30 days from invoice', never 'NET30'). From the terms table's days and
    baseline when given, else the code when it has the NET form, else the table's name."""
    raw = (code or "").strip()
    if days is not None:
        start = _BASELINE.get(baseline or "invoice_date", "invoice")
        if days == 0:
            return "Immediate on receipt of invoice" if start == "invoice" else f"Payment on {start}"
        return f"{days} days from {start}"
    upper = raw.upper()
    if upper.startswith("NET") and upper[3:].rstrip("RA").isdigit():
        number = upper[3:].rstrip("RA")
        if not number.strip("0"):
            return payment_terms_words(None, days=0, baseline=upper[-1])
        return f"{number} days from {_BASELINE.get(upper[-1], 'invoice')}"
    if name and name.strip():
        said = name.strip()
        said = said[4:] if said.lower().startswith("net ") else said
        return said[:1].upper() + said[1:]
    if not raw:
        return "As agreed"
    return "Immediate on receipt of invoice" if upper == "IMM" else raw.replace("_", " ")


_CHARGES = {
    "freight": "Freight",
    "packing_forwarding": "Packing and forwarding",
    "insurance": "Insurance",
    "one_off": "One-off charge",
    "installation": "Installation",
}


def charge_words(code: str) -> str:
    """The name of an order's extra charge ('Packing and forwarding', never 'packing_forwarding')."""
    return _CHARGES.get(code) or code.replace("_", " ").capitalize()


def delivery_terms_words(code: str | None) -> str:
    """A stored delivery-terms code in words ('Delivered to our location', never 'for_destination')."""
    raw = (code or "").strip()
    if not raw:
        return "As agreed"
    return _DELIVERY.get(raw.lower()) or raw.replace("_", " ").capitalize()
