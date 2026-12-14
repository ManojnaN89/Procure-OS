"""What a negotiation message to a supplier must not give away (owner, 12 Dec): the walk-away always, the target of an item
unless the message asks for it (the final round, or an item's best-and-final ask), other suppliers' prices and totals,
the gaps and shares that would give a figure away, and other suppliers' names. A message may hold several items: the
secrets are those of the whole RFQ less what this message itself asks. See formulas/message_leaks.py for how a message
is read."""

from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import message_leaks as leaks
from p2p.formulas.money import round_money
from p2p.formulas.orders import net_unit_price
from p2p.sourcing import negotiation_map
from p2p.sourcing.negotiation_picks import Pick


def _numbers_in(value: Any) -> list[Decimal]:
    """Every price-like number in a stored reading of a supplier's reply (keys holding price, amount, total, rate)."""
    out: list[Decimal] = []
    if isinstance(value, dict):
        for key, inner in value.items():
            if isinstance(inner, (int, float, str)) and any(
                w in str(key) for w in ("price", "amount", "total", "rate")
            ):
                try:
                    got = Decimal(str(inner))
                except ArithmeticError:
                    continue
                if got.is_finite() and got > 0:
                    out.append(got)
            else:
                out += _numbers_in(inner)
    elif isinstance(value, list):
        for inner in value:
            out += _numbers_in(inner)
    return out


def _with_totals(prices: set[Decimal], qty: Decimal) -> set[Decimal]:
    return {round_money(p) for p in prices} | {round_money(p * qty) for p in prices}


def other_quotes(db: Session, no: str, supplier: str) -> set[Decimal]:
    """Every other supplier's quoted figures on every line, every revision: price, net price, line value, quote total,
    and the prices in replies still to check."""
    found: set[Decimal] = set()
    totals: dict[str, Decimal] = {}
    for quote_no, price, discount, qty, charges in db.execute(
        text(
            "select q.no, ql.unit_price, ql.discount_pct, coalesce(ql.qty, rl.qty), "
            "q.freight + q.packing_forwarding + q.insurance + q.one_off_charge "
            "from quote_line ql join quote q on q.no = ql.quote_no "
            "join rfq_line rl on rl.rfq_no = q.rfq_no and rl.line_no = ql.rfq_line_no "
            "where q.rfq_no = :n and q.supplier_code <> :s"
        ),
        {"n": no, "s": supplier},
    ):
        net = round_money(net_unit_price(price, discount))
        found |= {round_money(Decimal(price)), net, round_money(net * Decimal(qty))}
        totals[quote_no] = totals.get(quote_no, Decimal(charges or 0)) + round_money(net * Decimal(qty))
        found.add(round_money(totals[quote_no] - Decimal(charges or 0)))
    found |= {round_money(t) for t in totals.values()}
    for reading, proposal in db.execute(
        text(
            "select reading, proposal from quote_draft where rfq_no = :n and supplier_code is distinct from :s "
            "and status = any(:st)"
        ),
        {"n": no, "s": supplier, "st": list(negotiation_map.ASKING)},
    ):
        found |= {round_money(x) for x in _numbers_in(reading) + _numbers_in(proposal)}
    return found


def _amounts(db: Session, no: str, supplier: str, items: list[dict[str, Any]], revealed: set[int]) -> set[Decimal]:
    amounts: set[Decimal] = set()
    for each in items:
        qty = Decimal(each["qty"])
        if each["plan"]:
            secret = {Decimal(each["plan"]["walk_away"])}
            if each["line"] not in revealed:
                secret.add(Decimal(each["plan"]["target"]))
            amounts |= _with_totals(secret, qty)
        prices = {Decimal(lane[k]) for lane in each["lanes"] if lane["supplier"] != supplier for k in ("now", "first")
                  if lane.get(k)}  # fmt: skip
        amounts |= _with_totals(prices, qty)
        if each["plan"] and each["plan"]["target_basis"] == "market":  # the index behind a target gives it away
            amounts |= _with_totals({Decimal(each["plan"]["basis_ref"]["price"])}, qty)
    return amounts | other_quotes(db, no, supplier)


def _marks(pick: Pick, supplier: str) -> tuple[set[Decimal], set[Decimal], set[Decimal]]:
    """Differences, percents and the shares the message may state, that give a mark of one item away."""
    item, plan, price = pick.item, pick.item["plan"], pick.price
    qty = Decimal(item["qty"])
    mine = Decimal(pick.lane["now"])
    others = [Decimal(lane["now"]) for lane in item["lanes"] if lane["supplier"] != supplier and lane.get("now")]
    if plan is None:
        return set(), set(), set()
    target, walk = Decimal(plan["target"]), Decimal(plan["walk_away"])
    last = Decimal(plan["ask"] or plan["target"])  # no last price paid: the target stands in for it
    marks = [target, walk, *others]
    asks = [a for a in (last, price, mine) if a is not None]
    derived = _with_totals({abs(a - b) for a in asks for b in marks} - {Decimal(0)}, qty)
    percents: set[Decimal] = set()
    pairs = [(target, last), (walk, target), (walk, last), *((m, price) for m in marks if price is not None),
             *((mine, m) for m in marks)]  # fmt: skip
    for a, b in pairs:
        for base in (a, b):
            got = leaks.percent_of(abs(a - b), base)
            if got:
                percents.add(got)
    allowed = set()
    if price is not None:
        allowed = {p for p in (leaks.percent_of(mine - price, mine), leaks.percent_of(mine - price, price))
                   if p is not None}  # fmt: skip
    return derived, percents, allowed


def _names(db: Session, no: str, supplier: str) -> tuple[list[str], list[str]]:
    names: list[str] = []
    own: list[str] = []
    for code, legal, trade in db.execute(
        text(
            "select s.code, s.legal_name, s.trade_name from supplier s where s.code in "
            "(select supplier_code from rfq_supplier where rfq_no = :n union select supplier_code from quote where rfq_no = :n "
            "union select supplier_code from quote_draft where rfq_no = :n and supplier_code is not null)"
        ),
        {"n": no},
    ):
        values = [str(v) for v in (legal, trade) if v and str(v).strip()]
        if code == supplier:
            own += values
        else:
            names += values + ([str(code)] if len(str(code)) >= 4 else [])
    return names, own


def message_secrets(
    db: Session, no: str, supplier: str, picks: list[Pick], items: list[dict[str, Any]]
) -> leaks.Secrets:
    """What a message to `supplier` about these items must not give away. `items` is every item of the RFQ: the
    figures of the ones the message leaves out stay secret too (Deccan, asked about two of three items, is not told the
    target of the third)."""
    revealed = {int(p.item["line"]) for p in picks if p.ask.reveals_target}
    derived: set[Decimal] = set()
    percents: set[Decimal] = set()
    allowed_percents: set[Decimal] = set()
    for pick in picks:
        d, p, a = _marks(pick, supplier)
        derived |= d
        percents |= p
        allowed_percents |= a
    names, own = _names(db, no, supplier)
    return leaks.Secrets(
        amounts=_amounts(db, no, supplier, items, revealed), derived=derived, percents=percents, names=names,
        allowed_percents=allowed_percents, allowed_text=own,
    )  # fmt: skip
