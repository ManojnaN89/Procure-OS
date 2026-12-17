"""The RFQ lines each invited supplier is asked for (`rfq_supplier.line_nos`; empty means every line).

A supplier is asked only for the items it can supply: it has a price record, an order line or an approved ERP source
for the item. Once enough suppliers have an active price for a line, those without one are not asked for it. Who is
asked for what is decided by `formulas.sourcing.line_scope`; this module reads the records and
gives every reader (mail, PDF, Excel form, portal, reply reading, RFQ page) the same filter.
"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.words import count


def can_supply(db: Session, codes: Sequence[str], lines: Sequence[tuple[int, str | None]]) -> dict[str, frozenset[int]]:
    """The lines (by number) each supplier has a record for: a price record, an order line or an approved source."""
    items = {item: no for no, item in lines if item}
    found: dict[str, set[int]] = {code: set() for code in codes}
    if not codes or not items:
        return {code: frozenset() for code in codes}
    rows = db.execute(
        text(
            "select supplier_code, item_code from price_record where status <> 'draft' "
            "and supplier_code = any(:s) and item_code = any(:i) "
            "union select p.supplier_code, l.item_code from po_line l join po p on p.no = l.po_no "
            "where p.status <> 'cancelled' and p.supplier_code = any(:s) and l.item_code = any(:i) "
            "union select supplier_code, item_code from erp_item_supplier_source where status = 'active' "
            "and supplier_code = any(:s) and item_code = any(:i)"
        ),
        {"s": list(codes), "i": list(items)},
    )
    by_item: dict[str, list[int]] = {}
    for no, item in lines:
        if item:
            by_item.setdefault(item, []).append(no)
    for code, item in rows:
        found[str(code)].update(by_item.get(str(item), []))
    return {code: frozenset(nos) for code, nos in found.items()}


def priced(db: Session, codes: Sequence[str], lines: Sequence[tuple[int, str | None]]) -> dict[str, frozenset[int]]:
    """The lines (by number) each supplier has an active price record for: a price on file."""
    by_item: dict[str, list[int]] = {}
    for no, item in lines:
        if item:
            by_item.setdefault(item, []).append(no)
    found: dict[str, set[int]] = {code: set() for code in codes}
    if codes and by_item:
        rows = db.execute(
            text(
                "select distinct supplier_code, item_code from price_record where status = 'active' "
                "and supplier_code = any(:s) and item_code = any(:i)"
            ),
            {"s": list(codes), "i": list(by_item)},
        )
        for code, item in rows:
            found[str(code)].update(by_item.get(str(item), []))
    return {code: frozenset(nos) for code, nos in found.items()}


def asked(db: Session, rfq_no: str, supplier_code: str) -> frozenset[int] | None:
    """The line numbers the supplier is asked for on the RFQ; None means every line (and RFQs made before the scope)."""
    nos = db.execute(
        text("select line_nos from rfq_supplier where rfq_no = :n and supplier_code = :s"),
        {"n": rfq_no, "s": supplier_code},
    ).scalar()
    return frozenset(int(n) for n in nos) if nos else None


def only_asked(lines: list[dict[str, Any]], scope: frozenset[int] | None) -> list[dict[str, Any]]:
    """The lines a supplier is asked for, in order."""
    return lines if scope is None else [line for line in lines if int(line["line_no"]) in scope]


def for_supplier(db: Session, rfq_no: str, supplier_code: str, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The RFQ lines one supplier sees and answers."""
    return only_asked(lines, asked(db, rfq_no, supplier_code))


def words(line_nos: Sequence[int] | None, lines: Sequence[dict[str, Any]]) -> str | None:
    """'Asked for 1 of 4 lines (bolt kit)' for a supplier asked for some lines only; None when asked for every line."""
    if not line_nos:
        return None
    names = [str(line.get("name") or line.get("description") or line["line_no"]) for line in lines]
    chosen = [name for line, name in zip(lines, names, strict=True) if int(line["line_no"]) in set(line_nos)]
    if len(chosen) >= len(lines):
        return None
    return f"Asked for {len(chosen)} of {count(len(lines), 'line')}" + (f" ({', '.join(chosen)})" if chosen else "")
