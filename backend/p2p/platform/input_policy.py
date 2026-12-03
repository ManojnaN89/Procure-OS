"""Read the company policy shared by document entry services and forms."""

from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.quantities import WHOLE_UNITS, Policy
from p2p.platform import reference

PAYMENT_WINDOW_MAX = 60  # a payment run, as the setting payment_run_window_days allows
DUE_VIEW_WINDOW_MAX = 366  # reading what falls due (the finance dashboard looks 120 days ahead)

DEFAULTS = {
    "max_input_quantity": "100000",
    "max_input_line_value": "100000000",
    "max_need_by_days": "730",
    "max_invoice_age_days": "365",
    "invoice_release_reason_min": "10",
    "whole_number_units": ",".join(sorted(unit.lower() for unit in WHOLE_UNITS)),
}


def load(db: Session) -> Policy:
    values = DEFAULTS | dict(
        db.execute(text("select key, value from org_setting where key = any(:keys)"), {"keys": list(DEFAULTS)})
        .tuples()
        .all()
    )
    return Policy(
        Decimal(values["max_input_quantity"]),
        Decimal(values["max_input_line_value"]),
        int(values["max_need_by_days"]),
        int(values["max_invoice_age_days"]),
        int(values["invoice_release_reason_min"]),
        frozenset(unit.strip().upper() for unit in values["whole_number_units"].split(",")),
    )


def gst_rates(db: Session, on: date) -> list[Decimal]:
    """The reference GST slabs, including rates used by quotes for older orders."""
    rows = list(
        db.execute(
            text("select distinct igst from ref_gst_rate where effective_from <= :on order by igst"), {"on": on}
        ).scalars()
    )
    return rows or sorted(
        {row["igst"] for row in reference.gst_rate_rows(reference.reference_dir()) if row["effective_from"] <= on}
    )
