"""Shared rules for quantities, input numbers and document dates."""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_FLOOR, Decimal, InvalidOperation

from p2p.formulas.money import format_inr, format_qty, round_money

WHOLE_UNITS = frozenset({"NOS", "EA", "EACH", "SET", "PCS", "PC", "PRS", "PAIR", "UNT", "UNIT"})
QTY = Decimal("0.0001")
STORAGE_MAX = Decimal("99999999999999.9999")


def whole_numbers_only(unit: str | None, attributes: str | None = None) -> bool:
    """Find the item-level whole-number flag or use the default for the unit."""
    if attributes:
        try:
            values = json.loads(attributes)
        except ValueError:
            values = None
        if isinstance(values, dict) and isinstance(flag := values.get("whole_numbers_only"), bool):
            return flag
    return (unit or "").strip().upper() in WHOLE_UNITS


def unit_totals(lines: Iterable[tuple[str | None, Decimal]]) -> list[dict[str, str | None]]:
    """What a document asks for, one total per unit as text: the unit most lines use first, and when units tie the one
    that appears first. A screen shows the first and marks the rest."""
    lines_in: dict[str | None, int] = {}
    totals: dict[str | None, Decimal] = {}
    for unit, qty in lines:
        lines_in[unit] = lines_in.get(unit, 0) + 1
        totals[unit] = totals.get(unit, Decimal(0)) + qty
    # the sort is stable, so a tie keeps the order the units first appeared in
    return [{"uom": unit, "qty": format_qty(totals[unit])} for unit in sorted(totals, key=lambda u: -lines_in[u])]


def number(raw: object, field: str, *, places: int = 4, maximum: Decimal = STORAGE_MAX) -> Decimal:
    if raw is None or raw == "":
        raise ValueError(f"{field} is required.")
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        raise ValueError(f"{field} must be a number.") from None
    if not value.is_finite():
        raise ValueError(f"{field} must be a number.")
    if value.copy_abs() > maximum:
        raise ValueError(f"{field} can be at most {format_qty(maximum)}.")
    if value != value.quantize(Decimal(1).scaleb(-places)):
        raise ValueError(f"{field} may have at most {places} decimal places.")
    return value


def integer(raw: object, field: str, *, minimum: int = 0, maximum: int = 2_147_483_647) -> int:
    value = number(raw, field, maximum=Decimal(maximum))
    if value != value.to_integral_value():
        raise ValueError(f"{field} must be a whole number.")
    if value < minimum:
        raise ValueError(f"{field} must be at least {minimum}.")
    return int(value)


def gst_rate(value: Decimal, allowed: list[Decimal], field: str = "GST rate") -> None:
    if value not in allowed:
        choices = ", ".join(f"{format_qty(rate)}%" for rate in allowed)
        raise ValueError(f"{field} must be one of {choices}.")


def day(raw: object, field: str) -> date:
    try:
        return date.fromisoformat(str(raw))
    except ValueError:
        raise ValueError(f"{field} must be a date like 2026-11-20.") from None


@dataclass(frozen=True)
class Policy:
    max_qty: Decimal
    max_line_value: Decimal
    need_by_days: int
    invoice_age_days: int
    release_reason_min: int
    counted_units: frozenset[str] = WHOLE_UNITS

    def whole(self, unit: str | None, attributes: str | None = None) -> bool:
        return (unit or "").strip().upper() in self.counted_units or whole_numbers_only(None, attributes)

    def quantity(
        self,
        raw: object,
        unit: str | None,
        field: str = "Quantity",
        *,
        attributes: str | None = None,
        zero: bool = False,
        whole: bool | None = None,
    ) -> Decimal:
        value = number(raw, field, maximum=self.max_qty)
        if value < 0 or (not zero and value == 0):
            limit = "zero or more" if zero else "more than zero"
            raise ValueError(f"{field} must be {limit}.")
        counted = self.whole(unit, attributes) if whole is None else whole
        if counted and value != value.to_integral_value():
            suffix = f" in {unit}" if unit else ""
            raise ValueError(f"{field} must be a whole number{suffix}.")
        return value

    def stock_quantity(self, value: Decimal, unit: str | None, field: str, attributes: str | None) -> Decimal:
        if not self.whole(unit, attributes):
            value = value.quantize(QTY)
        return self.quantity(value, unit, field, attributes=attributes)

    def line_value(self, value: Decimal, field: str = "Line value") -> None:
        if round_money(value) > self.max_line_value:
            raise ValueError(f"{field} can be at most {format_inr(self.max_line_value)}.")

    def latest_need(self, today: date) -> date:
        return today + timedelta(days=self.need_by_days)

    def need_by(self, value: date, today: date) -> None:
        if value < today or value > self.latest_need(today):
            raise ValueError(f"Needed by must be between {today:%d %b %Y} and {self.latest_need(today):%d %b %Y}.")

    def earliest_invoice(self, today: date) -> date:
        return today - timedelta(days=self.invoice_age_days)

    def invoice_date(self, value: date, today: date) -> None:
        earliest = self.earliest_invoice(today)
        if value > today:
            raise ValueError(f"Invoice date cannot be after {today:%d %b %Y}.")
        if value < earliest:
            raise ValueError(f"Invoice date cannot be before {earliest:%d %b %Y} ({self.invoice_age_days} days ago).")

    def release_reason(self, reason: str) -> None:
        letters = [char.casefold() for char in reason if char.isalpha()]
        if len(letters) < self.release_reason_min or len(set(letters)) < 2:
            raise ValueError(f"Give a reason with at least {self.release_reason_min} letters.")


@dataclass(frozen=True)
class ReceiptLimit:
    ordered: Decimal
    received: Decimal
    tolerance: Decimal
    unit: str | None
    whole: bool

    @property
    def due(self) -> Decimal:
        return max(Decimal(0), self.ordered - self.received)

    @property
    def maximum(self) -> Decimal:
        room = self.ordered * (1 + self.tolerance / 100) - self.received
        return max(Decimal(0), room.quantize(Decimal(1) if self.whole else QTY, rounding=ROUND_FLOOR))

    @property
    def words(self) -> str:
        unit = f" {self.unit}" if self.unit else ""
        return (
            f"At most {format_qty(self.maximum)}{unit} can be received. "
            f"{format_qty(self.ordered)} ordered plus {format_qty(self.tolerance)}% tolerance, "
            f"{format_qty(self.received)} received so far."
        )
