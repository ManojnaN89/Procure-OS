"""A suggested target price from a cost recipe (owner, 14 Dec).

An item's price is built from a few cost drivers (bearing steel, copper, memory chips, labour) and a fixed rest that
does not move. Each driver has a share of the price. When the last price paid is old, the drivers' market moves since
then adjust it:

    move = sum(share x driver change)            a driver with no data counts as no change, and is named
    adjusted = last paid x (1 + move)
    target = adjusted x (1 + tolerance)          the walk-away uses the walk-away percent in the same way

Everything is in percent here and rounded to the paisa once, at the end (half up). A model finds the driver changes
(ai_steps/driver_move.py); it never computes anything on them.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from p2p.formulas.money import round_money

HUNDRED = Decimal(100)
MIN_DRIVERS, MAX_DRIVERS = 1, 4
MIN_SHARE, MAX_SHARE = Decimal(1), Decimal(95)
ONE_PLACE = Decimal("0.1")
NAME_MAX = 60


@dataclass(frozen=True)
class Driver:
    name: str
    share: Decimal  # percent of the price, whole or one decimal


@dataclass(frozen=True)
class Suggestion:
    move_pct: Decimal  # exact, in percent
    adjusted: Decimal  # the last price paid moved by the drivers, exact (shown to the paisa)
    target: Decimal
    walk_away: Decimal
    no_data: tuple[str, ...]  # the drivers counted as no change for want of data
    working: str  # the arithmetic in one line

    @property
    def adjusted_shown(self) -> Decimal:
        return round_money(self.adjusted)


def clean_name(name: str) -> str:
    return " ".join(name.split())


def driver_key(name: str) -> str:
    """The name a driver is looked up by: case and spacing do not matter."""
    return clean_name(name).casefold()


def problems(drivers: Sequence[Driver], fixed_share: Decimal) -> list[str]:
    """Why a recipe cannot stand (empty when it can): 1 to 4 drivers, each share 1 to 95 with at most one decimal, no
    driver twice, and the shares plus the fixed share making 100."""
    out: list[str] = []
    if not MIN_DRIVERS <= len(drivers) <= MAX_DRIVERS:
        out.append(f"a recipe has {MIN_DRIVERS} to {MAX_DRIVERS} cost drivers, not {len(drivers)}")
    names = [driver_key(d.name) for d in drivers]
    if any(not n or len(n) > NAME_MAX for n in names):
        out.append(f"every driver needs a name of up to {NAME_MAX} characters")
    if len(set(names)) != len(names):
        out.append("a driver is named twice")
    for d in drivers:
        if d.share != d.share.quantize(ONE_PLACE):
            out.append(f"{d.name}: the share has at most one decimal")
        elif not MIN_SHARE <= d.share <= MAX_SHARE:
            out.append(f"{d.name}: the share must be between {MIN_SHARE} and {MAX_SHARE}")
    if fixed_share != fixed_share.quantize(ONE_PLACE) or not 0 <= fixed_share < HUNDRED:
        out.append("the fixed share is from 0 to under 100, with at most one decimal")
    elif sum((d.share for d in drivers), fixed_share) != HUNDRED:
        out.append("the driver shares and the fixed share must add up to 100")
    return out


def _words(value: Decimal, places: int, *, signed: bool) -> str:
    """12.50 as '12.5' (a least `places` decimals, at most two), with a sign when asked."""
    shown = value.quantize(Decimal("0.01"))
    text = f"{abs(shown):f}".rstrip("0").rstrip(".")
    whole, _, frac = text.partition(".")
    text = whole + ("." + frac.ljust(places, "0") if frac or places else "")
    return (("-" if shown < 0 else "+") if signed else "") + text + "%"


def suggest(
    last_paid: Decimal,
    drivers: Sequence[Driver],
    fixed_share: Decimal,
    changes: Mapping[str, Decimal | None],
    tolerance_pct: Decimal,
    walk_away_pct: Decimal,
) -> Suggestion:
    """`changes` maps a driver's key (`driver_key`) to its change in percent, or None when there is no data."""
    if last_paid <= 0:
        raise ValueError("the last price paid must be above zero")
    parts, no_data, move = [], [], Decimal(0)
    for d in drivers:
        change = changes.get(driver_key(d.name))
        if change is None:
            no_data.append(d.name)
            parts.append(f"{d.name} no data, counted as no change")
            continue
        part = d.share * change / HUNDRED
        move += part
        parts.append(
            f"{d.name} {_words(change, 1, signed=True)} × {_words(d.share, 0, signed=False)} = {_words(part, 1, signed=True)}"
        )
    parts.append(f"Fixed {_words(fixed_share, 0, signed=False)}")
    parts.append(f"Move {_words(move, 1, signed=True)}")
    adjusted = last_paid * (1 + move / HUNDRED)
    return Suggestion(
        move,
        adjusted,
        round_money(adjusted * (1 + tolerance_pct / HUNDRED)),
        round_money(adjusted * (1 + walk_away_pct / HUNDRED)),
        tuple(no_data),
        " · ".join(parts),
    )
