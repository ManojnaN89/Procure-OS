"""Selecting a supplier from quotes (plan step 6): the must-haves, the total cost compared, the weighted score, the
tie-break, and when one line is split between suppliers (one supplier is the default; the rule says when to split).

Plain comparisons and arithmetic on the numbers in the quotes and our own records; nothing here is a model's opinion
(CLAUDE.md rule 2). The method, the weights and the tie-break order come from a versioned rule (`SelectionRule`).
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from itertools import combinations

from p2p.formulas.money import format_inr, format_qty, round_money
from p2p.formulas.words import count

D = Decimal
ONE = D(1)
METHODS = ("total_cost", "weighted")
TIE_BREAKS = ("delivery", "vendor_score")  # earlier delivery first; higher vendor score first
REGISTERED = ("regular", "composition")  # a supplier registered for GST must have a GSTIN on file
NO_GST = ("composition", "unregistered")  # these cannot charge GST at all
SPLIT_MIN_SAVING_PCT = D("2.00")  # the rule's starting point: a split must save this percent of the best single award
MAX_SUPPLIERS = 3  # and an award never uses more suppliers than this


@dataclass(frozen=True)
class Weights:
    price: Decimal
    delivery: Decimal
    quality: Decimal
    payment_terms: Decimal

    @property
    def total(self) -> Decimal:
        return self.price + self.delivery + self.quality + self.payment_terms

    def label(self) -> str:
        return "/".join(format_qty(w) for w in (self.price, self.delivery, self.quality, self.payment_terms))


@dataclass(frozen=True)
class SelectionRule:
    version: int
    method: str  # total_cost or weighted
    weights: Weights
    tie_break: tuple[str, ...]  # applied in order when the method's number is equal
    input_credit: bool  # the company claims GST input credit, so GST is not part of the cost compared
    effective_from: date | None = None  # the day this version came into force (for "Rule version N, from ...")
    split_min_saving_pct: Decimal = (
        SPLIT_MIN_SAVING_PCT  # a split must save at least this percent of the best single award
    )
    max_suppliers: int = MAX_SUPPLIERS  # an award never uses more suppliers than this

    @property
    def label(self) -> str:
        return f"supplier_selection v{self.version}"


# Why a buyer chose a supplier other than the recommended one: the pick list, in the order it is offered.
AWARD_REASONS = {
    "earlier_delivery": "Earlier delivery needed",
    "quality_concern": "Quality concern with recommended",
    "cannot_supply_full": "Recommended can't supply full quantity",
    "commercial_terms": "Commercial terms",
    "other": "Other",
}


def award_reason_words(code: str | None, note: str | None) -> str | None:
    """The written reason kept with an award: the pick-list words, then the buyer's note. Raises ValueError for a code
    that is not on the list or an 'Other' without a note."""
    note = (note or "").strip()
    if code is None:
        return note or None
    if code not in AWARD_REASONS:
        raise ValueError("choose a reason from the list")
    if code == "other" and not note:
        raise ValueError("write the reason when you choose Other")
    return f"{AWARD_REASONS[code]}: {note}" if note else AWARD_REASONS[code]


def check_rule(
    method: str,
    weights: Weights,
    tie_break: Sequence[str],
    split_min_saving_pct: Decimal = SPLIT_MIN_SAVING_PCT,
    max_suppliers: int = MAX_SUPPLIERS,
) -> list[str]:
    """What is wrong with a rule, in words (empty when it is fine)."""
    found: list[str] = []
    if not D(0) <= split_min_saving_pct <= D(100):
        found.append("the saving that justifies a split must be between 0 and 100 percent")
    if max_suppliers < 1:
        found.append("an award needs at least one supplier")
    if method not in METHODS:
        found.append("the method must be lowest total cost or weighted score")
    if any(w < 0 for w in (weights.price, weights.delivery, weights.quality, weights.payment_terms)):
        found.append("a weight must not be negative")
    if method == "weighted" and weights.total <= 0:
        found.append("a weighted comparison needs at least one weight above zero")
    unknown = [t for t in tie_break if t not in TIE_BREAKS]
    if unknown or len(set(tie_break)) != len(tie_break):
        found.append("a tie is broken by earlier delivery and higher vendor score, each at most once")
    return found


# ---- must-haves --------------------------------------------------------------------------------


@dataclass(frozen=True)
class OfferFacts:
    """What decides whether a quote may be selected at all."""

    as_of: date
    qty: Decimal  # the quantity asked for
    need_by: date | None
    valid_until: date | None
    delivery_days: int | None
    moq: Decimal | None
    gst_rate: Decimal
    expected_gst_rate: Decimal | None  # the item's rate on the date
    supplier_status: str | None
    approved: bool  # approved for the RFQ's category on the date, at its delivery location (D44)
    gst_reg_type: str | None
    gstin: str | None
    location_name: str | None = None  # where the goods go, for the words


def delivery_date(quoted_on: date, delivery_days: int | None) -> date | None:
    """Restore the promised date from the lead days recorded when the quote arrived."""
    if delivery_days is None or delivery_days > (date.max - quoted_on).days:
        return None
    return quoted_on + timedelta(days=delivery_days)


def days_late(as_of: date, delivery_days: int | None, need_by: date | None) -> int:
    """How many days after the need-by date the goods would arrive (0 when on time or unknown)."""
    if delivery_days is None or need_by is None:
        return 0
    return max(0, delivery_days - (need_by - as_of).days)


@dataclass(frozen=True)
class MustHaveCheck:
    """One must-have of one quote: its name, whether it holds, and the words (why it fails, or what was found)."""

    name: str
    passed: bool
    detail: str
    drops: bool = True  # a failure drops the quote (False: shown for completeness, another check already says why)


def must_have_checks(f: OfferFacts) -> list[MustHaveCheck]:
    """Every must-have of a quote, passed or failed, in the order they are read.

    Arriving on the need-by date is on time; a quote valid until today is still valid."""
    expired = f.valid_until is not None and f.valid_until < f.as_of
    short = f.moq is not None and f.qty < f.moq
    late = days_late(f.as_of, f.delivery_days, f.need_by)
    wrong_rate = f.expected_gst_rate is not None and f.gst_rate != f.expected_gst_rate
    status_ok = f.supplier_status in (
        "active",
        "prospect",
    )  # a prospect may quote (D-03 R1); whether it counts is apart
    gstin_missing = f.gst_reg_type in REGISTERED and not f.gstin
    if f.location_name:
        not_approved = f"not approved for this category at {f.location_name}"
    else:
        not_approved = "supplier is not approved for this category"
    return [
        MustHaveCheck(
            "Quote still valid",
            not expired,
            f"expired on {f.valid_until:%d %b %Y}" if expired and f.valid_until else "valid on the date",
        ),
        MustHaveCheck(
            "Minimum order met",
            not short,
            f"below the supplier's minimum order of {format_qty(f.moq)}"
            if short and f.moq is not None
            else "no minimum order or the minimum is met",
        ),
        MustHaveCheck(
            "Delivers by the due date",
            not late,
            f"delivers {count(late, 'day')} after it is needed" if late else "on time or no date to meet",
        ),
        MustHaveCheck(
            "GST rate as expected",
            not wrong_rate,
            f"GST rate {format_qty(f.gst_rate)}% differs from the expected {format_qty(f.expected_gst_rate)}%"
            if wrong_rate and f.expected_gst_rate is not None
            else "the rate matches the item's rate",
        ),
        MustHaveCheck(
            "Supplier active",
            status_ok,
            "supplier can be bought from"
            if status_ok
            else f"supplier is {f.supplier_status or 'not set up'}, not active",
        ),
        MustHaveCheck(
            "Approved for this category",
            f.approved,
            "approved for the category and place" if f.approved else not_approved,
            drops=status_ok,  # an inactive supplier is already dropped for that
        ),
        MustHaveCheck(
            "GST details on file",
            not gstin_missing,
            "GST details missing: no GSTIN on file for a registered supplier"
            if gstin_missing
            else "GSTIN on file or none needed",
        ),
    ]


def must_haves(f: OfferFacts) -> list[str]:
    """Why a quote is dropped, one reason per must-have it fails. An empty list means it qualifies."""
    return [c.detail for c in must_have_checks(f) if not c.passed and c.drops]


ON_TIME_FLOOR = Decimal(80)  # a supplier delivering on time less often than this is a risk


def risk_signals(
    *,
    prices: Sequence[tuple[Decimal, Decimal | None, Decimal]],
    tolerance_pct: Decimal,
    short_items: Sequence[str],
    valid_until: date | None,
    due: date | None,
    deviations: str | None,
    on_time_pct: Decimal | None,
) -> list[str]:
    """The risks of one supplier's quote in words, for the comparison's Risks row (never a reason to drop a quote).

    `prices` holds (net price, last price paid or None, quantity) per item quoted: the quote as a whole is compared with
    what we last paid for the same quantities, over the items that have a last price, and flagged above the tolerance.
    """
    out: list[str] = []
    paid = [(p, last, q) for p, last, q in prices if last is not None]
    now, before = (
        sum((p * q for p, _, q in paid), Decimal(0)),
        sum((last * q for _, last, q in paid if last), Decimal(0)),
    )
    if before > 0:
        gap = ((now - before) * 100 / before).quantize(Decimal("0.1"), ROUND_HALF_UP)
        if gap > tolerance_pct:
            out.append(f"price {format_qty(gap)}% above last paid")
    if short_items:
        out.append(f"quantity short on {', '.join(short_items)}")
    if valid_until and due and valid_until < due:
        out.append("quote expires before the due date")
    if deviations and deviations.strip():
        out.append(f"deviation from our terms: {deviations.strip()}")
    if on_time_pct is not None and on_time_pct < ON_TIME_FLOOR:
        out.append(f"on-time delivery {format_qty(on_time_pct)}%")
    return out


def best_total(quotes: Sequence[tuple[str, Decimal, int]], lines: int) -> tuple[str, Decimal] | None:
    """The quote with the lowest total compared, as (supplier, total). Quotes that price every line come first: one
    that prices fewer lines is only the best when no quote prices them all."""
    whole = [q for q in quotes if q[2] >= lines]
    pool = whole or list(quotes)
    if not pool:
        return None
    supplier, total, _ = min(pool, key=lambda q: (q[1], q[0]))
    return supplier, total


# ---- what is compared --------------------------------------------------------------------------


def charged_rate(gst_rate: Decimal, gst_reg_type: str | None) -> Decimal:
    """The GST rate the supplier will actually charge: none for a composition or unregistered supplier."""
    return D(0) if gst_reg_type in NO_GST else gst_rate


def total_cost(value: Decimal, charges: Decimal, tax: Decimal, input_credit: bool) -> Decimal:
    """What a quote costs us: price times quantity, plus freight and other charges, plus GST only when the input credit
    cannot be claimed (claimed GST comes back, so it is shown but not counted)."""
    return round_money(value + charges + (D(0) if input_credit else tax))


def terms_score(days: int, longest: int) -> Decimal:
    """Longer credit is better: the payment days over the longest on offer (1 when nobody offers credit)."""
    if longest <= 0:
        return ONE
    return min(ONE, D(max(days, 0)) / D(longest))


def price_score(best: Decimal, cost: Decimal) -> Decimal:
    """1 for the lowest total cost; the lowest divided by this one for anything dearer."""
    if cost <= 0 or best <= 0:
        return D(0)
    return min(ONE, best / cost)


def weighted_score(w: Weights, price: Decimal, delivery: Decimal, quality: Decimal, terms: Decimal) -> Decimal:
    """The weighted average of the four parts (each 0 to 1), as 0 to 100 with one decimal."""
    if w.total <= 0:
        return D(0)
    raw = (w.price * price + w.delivery * delivery + w.quality * quality + w.payment_terms * terms) / w.total * 100
    return raw.quantize(D("0.1"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Candidate:
    supplier_code: str
    cost: Decimal
    delivery_days: int | None
    vendor_score: Decimal
    score: Decimal | None = None  # only in the weighted comparison


def _tie_key(c: Candidate, tie_break: Sequence[str]) -> tuple[Decimal, ...]:
    keys: list[Decimal] = []
    for name in tie_break:
        if name == "delivery":
            keys.append(D(c.delivery_days) if c.delivery_days is not None else D(10**6))
        elif name == "vendor_score":
            keys.append(-c.vendor_score)
    return tuple(keys)


def rank(candidates: Sequence[Candidate], rule: SelectionRule) -> list[Candidate]:
    """Best first: the lowest cost (or the highest score), then the rule's tie-break in order, then the supplier code so
    the order is always the same."""

    def key(c: Candidate) -> tuple[Decimal, tuple[Decimal, ...], str]:
        primary = -(c.score or D(0)) if rule.method == "weighted" else c.cost
        return primary, _tie_key(c, rule.tie_break), c.supplier_code

    return sorted(candidates, key=key)


def tie_reason(ranked: Sequence[Candidate], rule: SelectionRule) -> str | None:
    """When the first two are equal on the method's number, which tie-break separated them, in words."""
    if len(ranked) < 2:
        return None
    a, b = ranked[0], ranked[1]
    if (a.score != b.score) if rule.method == "weighted" else (a.cost != b.cost):
        return None
    for name in rule.tie_break:
        if _tie_key(a, (name,)) != _tie_key(b, (name,)):
            words = "earlier delivery" if name == "delivery" else "higher vendor score"
            return f"tied with {b.supplier_code}, decided by {words}"
    return f"tied with {b.supplier_code}, decided by supplier code"


def delivery_comparison(promised: date, need_by: date, label: str) -> str:
    delta = (promised - need_by).days
    return f"{count(abs(delta), 'day')} {'after' if delta > 0 else 'before'} {label}" if delta else f"on {label}"


def lower_rank_reason(winner: Candidate, other: Candidate, rule: SelectionRule) -> str | None:
    """Explain the first difference in the ranking that already placed the winner ahead."""
    if rule.method == "total_cost" and other.cost > winner.cost:
        return f"{format_inr(other.cost - winner.cost)} dearer than the recommended quote"
    if (
        rule.method == "weighted"
        and winner.score is not None
        and other.score is not None
        and winner.score > other.score
    ):
        return f"Weighted score {other.score}/100 vs {winner.score}/100"
    if tie := tie_reason([winner, other], rule):
        return f"Tied with the recommended quote, decided by {tie.split('decided by ', 1)[1]}"
    return None


# ---- splitting one line between suppliers ------------------------------------------------------


@dataclass(frozen=True)
class SplitOffer:
    supplier_code: str
    net_price: Decimal
    rate_counted: Decimal  # GST percent counted in the cost (0 when the input credit is claimed)
    available: Decimal | None  # the most the supplier offers; None for the whole quantity
    moq: Decimal | None
    fixed: Decimal  # the freight and other charges that come with using this supplier for the line

    def goods(self, qty: Decimal) -> Decimal:
        value = round_money(qty * self.net_price)
        return value + round_money(value * self.rate_counted / 100)

    def covers(self, qty: Decimal) -> bool:
        return (self.available is None or self.available >= qty) and (self.moq is None or qty >= self.moq)

    def as_part(self, qty: Decimal) -> "Part":
        return Part(self.supplier_code, qty, self.goods(qty), self.fixed)


@dataclass(frozen=True)
class Part:
    supplier_code: str
    qty: Decimal
    goods: Decimal
    fixed: Decimal

    @property
    def total(self) -> Decimal:
        return self.goods + self.fixed


@dataclass(frozen=True)
class SplitPlan:
    parts: tuple[Part, ...]
    single: Part | None  # the cheapest single supplier for the whole quantity, if any can supply it
    saving: Decimal  # what the split saves in landed cost against that single supplier (0 when none can supply it)
    worthwhile: bool  # recommended: no one supplier covers the quantity, or the saving reaches the rule's percent
    min_saving_pct: Decimal = SPLIT_MIN_SAVING_PCT  # the rule's percent
    capped: int | None = None  # the supplier limit that made this plan, when the limit decided it
    note: str | None = None  # the whole-RFQ plan's words for this line, when that plan made it

    @property
    def total(self) -> Decimal:
        return sum((p.total for p in self.parts), D(0))

    @property
    def saving_pct(self) -> Decimal:
        """The saving as a percent of the single supplier's total, cut (not rounded) to two places so that a saving
        just under the rule's percent is never shown as reaching it."""
        if self.single is None or self.single.total <= 0:
            return D(0)
        return (self.saving * 100 / self.single.total).quantize(D("0.01"), rounding=ROUND_DOWN)

    def reason(self, names: Mapping[str, str] | None = None, uom: str | None = None, chosen: str | None = None) -> str:
        """Why the line is, or is not, shared between suppliers, from the figures (a template, no model). `chosen` is
        the supplier recommended instead of the split when that is not the cheapest single one (a weighted score)."""

        def who(code: str) -> str:
            return (names or {}).get(code, code)

        unit = f" {uom}" if uom else ""
        total = sum((p.qty for p in self.parts), D(0))
        if self.note:
            return self.note
        if self.capped is not None:
            shares = " and ".join(f"{who(p.supplier_code)} {format_qty(p.qty)}{unit}" for p in self.parts)
            return f"At most {count(self.capped, 'supplier')} are allowed for the award: {shares}"
        if self.single is None:
            *first, last = self.parts
            gives = [
                f"{who(p.supplier_code)} can give only {format_qty(p.qty)} of {format_qty(total)}{unit}"
                for p in first[:1]
            ]
            gives += [f"{who(p.supplier_code)} only {format_qty(p.qty)}" for p in first[1:]]
            return f"{', '.join(gives)}; {who(last.supplier_code)} delivers the rest"
        rule = f"{format_qty(self.min_saving_pct)}% the rule asks"
        if self.worthwhile:
            shares = " and ".join(f"{who(p.supplier_code)} {format_qty(p.qty)}{unit}" for p in self.parts)
            return f"Splitting saves {format_inr(self.saving)} ({self.saving_pct}%), at least the {rule}: {shares}"
        whole = who(chosen or self.single.supplier_code)
        if self.saving <= 0:
            return f"Splitting saves nothing: all to {whole}"
        return f"Splitting saves {format_inr(self.saving)} ({self.saving_pct}%), below the {rule}: all to {whole}"


MAX_SPLIT_OFFERS = 8  # the cheapest offers per unit tried in a split (2^8 groups at most)


def _unit_cost(o: SplitOffer) -> tuple[Decimal, str]:
    return o.net_price * (100 + o.rate_counted), o.supplier_code


def _fill(qty: Decimal, group: Sequence[SplitOffer]) -> list[Part] | None:
    """Cover the quantity from exactly this group, cheapest per unit first, each up to what it offers. None when the
    group cannot cover it, a part is below that supplier's minimum order, or a member would get nothing (a smaller
    group does that)."""
    parts: list[Part] = []
    left = qty
    for o in sorted(group, key=_unit_cost):
        take = left if o.available is None else min(left, o.available)
        if take <= 0 or (o.moq is not None and take < o.moq):
            return None
        parts.append(Part(o.supplier_code, take, o.goods(take), o.fixed))
        left -= take
    return parts if left == 0 else None


def _total(parts: Sequence[Part]) -> Decimal:
    return sum((p.total for p in parts), D(0))


def _order(parts: Sequence[Part]) -> tuple[Decimal, int, list[str]]:
    """Cheapest first, then fewer suppliers, then by code: the same plan every time."""
    return _total(parts), len(parts), [p.supplier_code for p in parts]


def best_single(qty: Decimal, offers: Sequence[SplitOffer]) -> Part | None:
    """The cheapest one supplier that offers the whole quantity."""
    singles = [o.as_part(qty) for o in offers if o.covers(qty)]
    return min(singles, key=lambda p: (p.total, p.supplier_code)) if singles else None


def plan_split(
    qty: Decimal,
    offers: Sequence[SplitOffer],
    *,
    min_saving_pct: Decimal = SPLIT_MIN_SAVING_PCT,
    max_suppliers: int = MAX_SUPPLIERS,
) -> SplitPlan | None:
    """The cheapest way to cover the quantity from two or more suppliers (at most `max_suppliers`), and whether to
    recommend it. One supplier is the default: the split is recommended only when no one supplier offers the whole
    quantity, or when its landed saving against the cheapest single supplier is at least `min_saving_pct` percent of
    that supplier's total (exactly the percent counts). With a percent of 0 and a limit of 8, the rule versions made
    before this one, it is recommended whenever it saves anything: the earlier test of saving against extra freight.
    None when no group of two or more covers the quantity with every member used."""
    single = best_single(qty, offers)
    pool = sorted(offers, key=_unit_cost)[:MAX_SPLIT_OFFERS]
    best: list[Part] | None = None
    for size in range(2, min(len(pool), max_suppliers) + 1):
        for group in combinations(pool, size):
            parts = _fill(qty, group)
            if parts is not None and (best is None or _order(parts) < _order(best)):
                best = parts
    if best is None:
        return None
    if single is None:
        return SplitPlan(tuple(best), None, D(0), True, min_saving_pct)
    saving = single.total - _total(best)
    worthwhile = saving > 0 and saving * 100 >= single.total * min_saving_pct
    return SplitPlan(tuple(best), single, saving, worthwhile, min_saving_pct)


@dataclass(frozen=True)
class CapLine:
    """One open line as the supplier limit sees it."""

    qty: Decimal
    offers: Sequence[SplitOffer]
    keep: tuple[Part, ...] = ()  # the line's own recommendation: kept whenever its suppliers are in the chosen set
    ranked: tuple[str, ...] = ()  # the rule's own order of whole-quantity suppliers (a weighted score), best first


def line_cover(
    line: CapLine, allowed: Collection[str], min_saving_pct: Decimal, max_suppliers: int
) -> list[Part] | None:
    """How the line is covered from these suppliers: its own recommendation when they are all allowed, else the best
    allowed supplier by the rule's order (weighted) or the cheapest, shared only when no one supplier covers it or the
    split saves the rule's percent. None when the allowed suppliers cannot cover it."""
    if line.keep and all(p.supplier_code in allowed for p in line.keep):
        return list(line.keep)
    mine = [o for o in line.offers if o.supplier_code in allowed]
    for code in line.ranked:
        for o in mine:
            if o.supplier_code == code and o.covers(line.qty):
                return [o.as_part(line.qty)]
    plan = plan_split(line.qty, mine, min_saving_pct=min_saving_pct, max_suppliers=max_suppliers)
    if plan is not None and plan.worthwhile:
        return list(plan.parts)
    single = best_single(line.qty, mine)
    return [single] if single else None


def cover_within(
    lines: Mapping[int, CapLine],
    max_suppliers: int,
    *,
    already: Collection[str] = (),
    min_saving_pct: Decimal = SPLIT_MIN_SAVING_PCT,
) -> dict[int, list[Part]] | None:
    """Cover every line using at most `max_suppliers` suppliers in all, those `already` awarded on earlier lines of the
    same RFQ counting among them. Each line is covered by `line_cover`. The set that leaves the most lines with their
    own recommendation wins, then the lowest total landed cost, then the fewest suppliers. None when no such set
    covers every line."""
    fixed = set(already)
    room = max_suppliers - len(fixed)
    codes = sorted({o.supplier_code for line in lines.values() for o in line.offers} - fixed)
    best: tuple[tuple[int, Decimal, int, list[str]], dict[int, list[Part]]] | None = None
    for size in range(0, min(len(codes), room) + 1):
        for extra in combinations(codes, size):
            plan = {
                no: line_cover(line, fixed | set(extra), min_saving_pct, max_suppliers) for no, line in lines.items()
            }
            if any(parts is None for parts in plan.values()):
                continue
            covered = {no: parts for no, parts in plan.items() if parts is not None}
            changed = sum(
                1 for no, parts in covered.items()
                if lines[no].keep and [p.supplier_code for p in parts] != [p.supplier_code for p in lines[no].keep]
            )  # fmt: skip
            key = (changed, _total([p for parts in covered.values() for p in parts]), size, list(extra))
            if best is None or key < best[0]:
                best = key, covered
    return best[1] if best else None


# ---- the award of a whole RFQ (owner, 14 Dec) --------------------------------------------------------------------
# One plan for every open item: freight and the other charges of a quote count once for each supplier used (the order
# is one per supplier), one supplier takes everything unless a mix saves the rule's percent over the best single
# supplier, never more suppliers than the rule allows, and only prices inside an item's walk-away are used.


@dataclass(frozen=True)
class OfferMarks:
    """How the weighted rule marked one offer on its item: its place in the rule's order (0 is best) and the parts of its
    score besides the price, each 0 to 1. An offer the rule did not score (part of the quantity) has none."""

    supplier_code: str
    rank: int
    delivery: Decimal
    quality: Decimal
    terms: Decimal


@dataclass(frozen=True)
class PlanItem:
    """One open item of the RFQ: what is needed, who offered it, and the most we will pay a unit (None: no limit)."""

    key: int  # the RFQ line number
    label: str
    qty: Decimal
    offers: tuple[SplitOffer, ...]  # the offers that count; a SplitOffer's own `fixed` is not used here
    walk_away: Decimal | None = None
    marks: tuple["OfferMarks", ...] = ()  # the weighted rule's marks for the offers it scored (empty: total cost)

    def allowed(self, offer: SplitOffer) -> bool:
        """Inside the walk-away: the quoted price a unit, before freight and GST; exactly at the walk-away is allowed."""
        return self.walk_away is None or offer.net_price <= self.walk_away

    def usable(self) -> tuple[SplitOffer, ...]:
        return tuple(o for o in self.offers if self.allowed(o))


@dataclass(frozen=True)
class SupplierTerms:
    """What a supplier's quote asks of the whole award."""

    code: str
    fixed: Decimal = D(
        0
    )  # freight, packing, insurance and one-off charges (with GST when it is counted): once an order
    min_order_value: Decimal | None = None  # the least goods value, before GST, it will supply
    all_or_none: bool = False  # every item it quoted, or nothing
    name: str = ""


@dataclass(frozen=True)
class PlanPart:
    item: int
    supplier_code: str
    qty: Decimal
    value: Decimal  # before GST
    goods: Decimal  # with the GST that is counted


@dataclass(frozen=True)
class AwardPlan:
    parts: tuple[PlanPart, ...]
    fixed: tuple[tuple[str, Decimal], ...]  # each supplier used, and the charges counted once for its order
    score: Decimal | None = None  # 0 to 100, only for the weighted rule (`plan_score`)

    @property
    def suppliers(self) -> tuple[str, ...]:
        return tuple(code for code, _ in self.fixed)

    @property
    def orders(self) -> int:
        return len(self.fixed)

    @property
    def goods(self) -> Decimal:
        return sum((p.goods for p in self.parts), D(0))

    @property
    def total(self) -> Decimal:
        return self.goods + sum((f for _, f in self.fixed), D(0))

    def of_item(self, key: int) -> list[tuple[str, Decimal]]:
        return [(p.supplier_code, p.qty) for p in self.parts if p.item == key]

    @property
    def assignment(self) -> frozenset[tuple[int, str, Decimal]]:
        """Who gets what, whatever the order of the parts."""
        return frozenset((p.item, p.supplier_code, p.qty) for p in self.parts)

    def of_supplier(self, code: str) -> Decimal:
        """What the order to this supplier comes to: its goods and its charges."""
        return sum((p.goods for p in self.parts if p.supplier_code == code), D(0)) + sum(
            (f for c, f in self.fixed if c == code), D(0)
        )


@dataclass(frozen=True)
class AwardPlans:
    single: AwardPlan | None  # the best plan with one supplier
    mix: AwardPlan | None  # the best plan with two or more suppliers
    cheapest: AwardPlan | None  # every item at its lowest allowed price (any number of suppliers), charges once each
    recommended: AwardPlan | None
    reason: str  # one line, in words
    uncovered: tuple[int, ...] = ()  # items no supplier offers inside the walk-away
    saving: Decimal = D(0)  # what the mix saves against the single plan
    saving_pct: Decimal = D(0)


def condition_breaks(
    terms: SupplierTerms, quoted: Mapping[int, Decimal], taken: Mapping[int, Decimal], value: Decimal
) -> list[str]:
    """How a supplier's conditions are broken, in words (empty when they hold): `quoted` is the quantity it offers on each
    item it quoted, `taken` what it is given, `value` the goods it is given before GST."""
    who = terms.name or terms.code
    found: list[str] = []
    if terms.min_order_value is not None and value < terms.min_order_value:
        found.append(
            f"{who} supplies only orders of {format_inr(terms.min_order_value)} or more; this gives it {format_inr(value)}"
        )
    if terms.all_or_none:
        short = [k for k, q in quoted.items() if taken.get(k, D(0)) < q]
        if short:
            found.append(f"{who} quoted all items or none; this leaves {count(len(short), 'item')} of its quote out")
    return found


def _quoted_by(items: Sequence[PlanItem], code: str) -> dict[int, Decimal]:
    return {
        i.key: min(o.available, i.qty) if o.available is not None else i.qty
        for i in items
        for o in i.offers
        if o.supplier_code == code
    }


def _build(
    items: Sequence[PlanItem], terms: Mapping[str, SupplierTerms], parts: Sequence[PlanPart], already: Collection[str]
) -> AwardPlan | None:
    """The plan from its parts, or None when a used supplier's conditions are broken."""
    used = sorted({p.supplier_code for p in parts})
    for code in used:
        mine = [p for p in parts if p.supplier_code == code]
        taken: dict[int, Decimal] = {}
        for p in mine:
            taken[p.item] = taken.get(p.item, D(0)) + p.qty
        t = terms.get(code, SupplierTerms(code))
        if condition_breaks(t, _quoted_by(items, code), taken, sum((p.value for p in mine), D(0))):
            return None
    fixed = tuple((c, D(0) if c in already else terms.get(c, SupplierTerms(c)).fixed) for c in used)
    return AwardPlan(tuple(parts), fixed)


def _plan_part(item: PlanItem, offer: SplitOffer, qty: Decimal) -> PlanPart:
    return PlanPart(item.key, offer.supplier_code, qty, round_money(qty * offer.net_price), offer.goods(qty))


def _allocate(
    items: Sequence[PlanItem],
    terms: Mapping[str, SupplierTerms],
    members: Collection[str],
    already: Collection[str],
    *,
    by_rule: bool = True,
) -> AwardPlan | None:
    """Every item from these suppliers (an all-or-none supplier first, taking what it offered), each item by the weighted
    rule's order when it has one (`by_rule`) and otherwise at its lowest price a unit, cheapest first up to what each
    offers. None when an item cannot be covered or a condition breaks."""
    parts: list[PlanPart] = []
    for item in items:
        left = item.qty
        mine = [o for o in item.usable() if o.supplier_code in members]
        place = {m.supplier_code: m.rank for m in item.marks} if by_rule else {}
        mine.sort(
            key=lambda o: (
                not terms.get(o.supplier_code, SupplierTerms("")).all_or_none, place.get(o.supplier_code, len(place)),
                *_unit_cost(o),
            )
        )  # fmt: skip
        for o in mine:
            take = left if o.available is None else min(left, o.available)
            if take <= 0 or (o.moq is not None and take < o.moq):
                continue
            parts.append(_plan_part(item, o, take))
            left -= take
        if left > 0:
            return None
    return _build(items, terms, parts, already)


def evaluate(
    items: Sequence[PlanItem],
    terms: Mapping[str, SupplierTerms],
    assignment: Mapping[int, Sequence[tuple[str, Decimal]]],
    *,
    max_suppliers: int = MAX_SUPPLIERS,
    already: Collection[str] = (),
) -> AwardPlan | None:
    """A given assignment (item to [(supplier, quantity)]) as a plan with its charges counted once per supplier, or None
    when it leaves an item out, uses a price above its walk-away, takes more than a supplier offers, uses more suppliers
    than allowed or breaks a condition."""
    parts: list[PlanPart] = []
    for item in items:
        given = assignment.get(item.key)
        if not given or sum((q for _, q in given), D(0)) != item.qty:
            return None
        for code, qty in given:
            offer = next((o for o in item.usable() if o.supplier_code == code), None)
            if offer is None or (offer.available is not None and qty > offer.available):
                return None
            parts.append(_plan_part(item, offer, qty))
    plan = _build(items, terms, parts, already)
    return plan if plan is not None and len(set(plan.suppliers) | set(already)) <= max_suppliers else None


MAX_PLAN_POOL = 8  # the suppliers tried for a whole award (at most 92 sets of three)


def _pool(items: Sequence[PlanItem], terms: Mapping[str, SupplierTerms]) -> list[str]:
    """The suppliers worth trying: those offering most items inside the walk-away, then the cheapest. An all-or-none
    supplier with a price above a walk-away cannot be used at all (it gives everything it quoted or nothing)."""
    reach: dict[str, tuple[int, Decimal]] = {}
    for item in items:
        for o in item.usable():
            n, cost = reach.get(o.supplier_code, (0, D(0)))
            reach[o.supplier_code] = (n + 1, cost + _unit_cost(o)[0])
    blocked = {
        code
        for code, t in terms.items()
        if t.all_or_none and any(not i.allowed(o) for i in items for o in i.offers if o.supplier_code == code)
    }
    return sorted((c for c in reach if c not in blocked), key=lambda c: (-reach[c][0], reach[c][1], c))[:MAX_PLAN_POOL]


def _words(plan: AwardPlan, items: Sequence[PlanItem], names: Mapping[str, str]) -> str:
    """Who gets what, in the order of the items: 'Copper to Shree, Bearing and Gasket to Deccan'."""
    label = {i.key: i.label for i in items}
    given: dict[str, list[str]] = {}
    for p in sorted(plan.parts, key=lambda p: p.item):
        given.setdefault(p.supplier_code, []).append(label[p.item])
    out = []
    for code, got in given.items():
        what = list(dict.fromkeys(got))
        out.append(f"{', '.join(what[:-1])} and {what[-1]}" if len(what) > 1 else what[0])
        out[-1] += f" to {names.get(code, code)}"
    return ", ".join(out)


def plan_score(plan: AwardPlan, items: Sequence[PlanItem], weights: Weights, cheapest_total: Decimal) -> Decimal:
    """The weighted rule's score of a whole plan, 0 to 100: its price part is the cheapest plan's total over this one's
    (freight and the other charges counted once for each supplier), the other parts the averages of the marks of the
    offers it uses, each weighed by the goods it takes from that offer. An offer the rule did not score marks 0."""
    marks = {(i.key, m.supplier_code): m for i in items for m in i.marks}
    value = sum((p.value for p in plan.parts), D(0))

    def mark(part: str) -> Decimal:
        got = [
            (p.value, getattr(marks[(p.item, p.supplier_code)], part) if (p.item, p.supplier_code) in marks else D(0))
            for p in plan.parts
        ]
        if value <= 0:
            return sum((m for _, m in got), D(0)) / len(got) if got else D(0)
        return sum((v * m for v, m in got), D(0)) / value

    return weighted_score(
        weights, price_score(cheapest_total, plan.total), mark("delivery"), mark("quality"), mark("terms")
    )


def plan_award(
    items: Sequence[PlanItem],
    terms: Mapping[str, SupplierTerms],
    *,
    min_saving_pct: Decimal = SPLIT_MIN_SAVING_PCT,
    max_suppliers: int = MAX_SUPPLIERS,
    already: Collection[str] = (),
    names: Mapping[str, str] | None = None,
    weights: Weights | None = None,
) -> AwardPlans:
    """The plan for every open item of an RFQ. The best single supplier and the best mix (two or more, at most
    `max_suppliers`, those `already` awarded counted among them) are found over every set of suppliers; the single one
    is recommended unless the mix saves at least `min_saving_pct` percent of it (exactly the percent counts), or no one
    supplier can supply everything, in which case the mix is. Cheapest first, then fewer suppliers, then by code.

    With `weights` (the weighted rule) each item goes to the offers its rule ranks first, every plan is scored
    (`plan_score`), and the best score wins in place of the lowest cost: the best single plan, the best mix, and of the
    two the one that scores more (a tie goes to the fewer orders, then the lower total). The cost totals are the same."""
    names = names or {}

    def who(code: str) -> str:
        return names.get(code, code)

    unsupplied = tuple(i.key for i in items if not i.usable())
    if not items or unsupplied:
        labels = ", ".join(i.label for i in items if i.key in unsupplied)
        why = f"No plan: {labels} has no price inside its walk-away" if unsupplied else "No open items"
        return AwardPlans(None, None, None, None, why, unsupplied)
    pool = [c for c in _pool(items, terms) if c not in already]
    room = max_suppliers - len(set(already))
    found: list[AwardPlan] = []
    cheapest_total: Decimal | None = None  # by price alone, the reference of the weighted price part
    for size in range(0 if already else 1, min(len(pool), room) + 1):
        for extra in combinations(pool, size):
            members = [*already, *extra]
            if weights is not None and (cost := _allocate(items, terms, members, already, by_rule=False)):
                cheapest_total = cost.total if cheapest_total is None else min(cheapest_total, cost.total)
            plan = _allocate(items, terms, members, already)
            if plan is None or not set(extra) <= set(plan.suppliers):
                continue  # a member given nothing: the smaller set is that plan
            found.append(plan)
    if weights is not None and cheapest_total is not None:
        found = [replace(p, score=plan_score(p, items, weights, cheapest_total)) for p in found]

    def order(p: AwardPlan) -> tuple[Decimal, int, Decimal, tuple[str, ...]]:
        if p.score is not None:
            return -p.score, p.orders, p.total, p.suppliers
        return p.total, p.orders, D(0), p.suppliers

    single = min((p for p in found if p.orders == 1), key=order, default=None)
    mix = min((p for p in found if p.orders > 1), key=order, default=None)
    winners = {min(i.usable(), key=lambda o: (*_unit_cost(o), o.supplier_code)).supplier_code for i in items}
    cheapest = _allocate(items, terms, winners, already, by_rule=False)
    if single is None and mix is None:
        return AwardPlans(None, None, cheapest, None, (
            f"No plan: no set of at most {count(max_suppliers, 'supplier')} covers every item inside its walk-away "
            "and the suppliers' conditions"), ())  # fmt: skip
    saving = single.total - mix.total if single is not None and mix is not None else D(0)
    pct = (saving * 100 / single.total).quantize(D("0.01"), rounding=ROUND_DOWN) if single is not None and single.total > 0 and saving > 0 else D(0)  # fmt: skip
    if weights is not None:
        take_mix = mix is not None and (single is None or order(mix) < order(single))
    else:
        take_mix = mix is not None and (
            single is None or (saving > 0 and saving * 100 >= single.total * min_saving_pct)
        )
    chosen = mix if take_mix else single
    assert chosen is not None
    reason = _plan_reason(chosen, single, mix, items, names, take_mix, saving, pct, min_saving_pct, weights is not None)
    return AwardPlans(single, mix, cheapest, chosen, reason, (), max(saving, D(0)), pct)


def _plan_reason(
    chosen: AwardPlan, single: AwardPlan | None, mix: AwardPlan | None, items: Sequence[PlanItem],
    names: Mapping[str, str], take_mix: bool, saving: Decimal, pct: Decimal, min_saving_pct: Decimal, weighted: bool,
) -> str:  # fmt: skip
    """Why the plan is the one recommended, in one line."""

    def who(code: str) -> str:
        return names.get(code, code)

    if single is None:
        return (
            f"No one supplier can supply every item inside its walk-away and conditions: {_words(chosen, items, names)}"
        )
    if weighted:
        both = f"{format_inr(single.total)} with freight counted once for each supplier"
        if mix is None:
            return f"All to {who(single.suppliers[0])}: score {single.score}, {both}"
        if take_mix:
            return (f"A mix of {count(mix.orders, 'supplier')} ({_words(mix, items, names)}) scores {mix.score} "
                    f"({format_inr(mix.total)}) against {single.score} for all to {who(single.suppliers[0])} ({both})")  # fmt: skip
        return (f"All to {who(single.suppliers[0])} scores {single.score} ({both}) against {mix.score} "
                f"({format_inr(mix.total)}) for a mix of {count(mix.orders, 'supplier')}")  # fmt: skip
    rule = f"{format_qty(min_saving_pct)}% the rule asks"
    if take_mix:
        assert mix is not None
        return (f"A mix of {count(chosen.orders, 'supplier')} ({_words(chosen, items, names)}) saves {format_inr(saving)} "
                f"({pct}%) over all to {who(single.suppliers[0])}, at least the {rule}")  # fmt: skip
    if mix is None or saving <= 0:
        return f"All to {who(single.suppliers[0])}: a mix saves nothing"
    return (f"All to {who(single.suppliers[0])}: a mix of {count(mix.orders, 'supplier')} saves {format_inr(saving)} "
            f"({pct}%), below the {rule}")  # fmt: skip
