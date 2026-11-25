"""E212: a store stands inside every place that holds stock, and nowhere else.

Independence: the expected set comes from `master/location.csv` (`is_stock_location`). Given a company built from those
masters, then:

* each place with `is_stock_location = true` has exactly one store, and it is the default one for that place;
* a place without the flag has no store;
* no store points at a place that does not hold stock;
* the flag still decides where stock lives: every stock level of the company is at a place that has a store, and the
  platform's issue and count services still post by the place (the store does not take over) -- proved by a real issue
  to a stock place that lands in `stock_level` for that place.
"""

from decimal import Decimal

import lib
import org_flow
from lib import Outcome
from sqlalchemy import text

ID = "E212"
TITLE = "One default store inside each stock location and none elsewhere; stock still moves by the place"
REQUIREMENT = (
    "Plan §1.2 row 5: warehouses/stores inside plants; `location.is_stock_location` keeps working (bins are Phase 2)"
)
PREFIX = "e212"


def run(ctx: object) -> Outcome:
    out = Outcome(True)
    why = org_flow.missing_masters()
    if why:
        return org_flow.skip(out, why)

    places = lib.rows("master", "location")
    stock_places = {p["code"] for p in places if p["is_stock_location"].lower() == "true"}
    other_places = {p["code"] for p in places} - stock_places

    world = org_flow.build(PREFIX)
    db = world.db
    try:
        stores = [
            {"code": str(r[0]), "place": str(r[1]), "default": bool(r[2])}
            for r in db.execute(text("select code, location_code, is_default from store order by code"))
        ]
        by_place: dict[str, list[dict[str, object]]] = {}
        for store in stores:
            by_place.setdefault(store["place"], []).append(store)

        missing = sorted(stock_places - set(by_place))
        org_flow.check(out, not missing, f"{len(missing)} stock place(s) have no store: {missing}")
        extra = sorted(other_places & set(by_place))
        org_flow.check(out, not extra, f"{len(extra)} place(s) that hold no stock have a store: {extra}")
        doubled = {place: len(found) for place, found in by_place.items() if len(found) != 1}
        org_flow.check(out, not doubled, f"a place has more or fewer than one store: {doubled}")
        not_default = [s["code"] for s in stores if not s["default"]]
        org_flow.check(out, not not_default, f"the store of a place is not its default one: {not_default}")

        # ---- stock still lives by the place -----------------------------------------------------------
        stray = db.execute(
            text(
                "select count(*) from stock_level s join location l on l.code = s.location_code "
                "where not l.is_stock_location"
            )
        ).scalar_one()
        org_flow.check(out, int(stray) == 0, f"{stray} stock level(s) sit at a place that holds no stock")

        item, place, _ = _a_stock_line(db, stock_places)
        if item is None or place is None:
            out.find("high", "no stock to move: the history loaded nothing at a stock place")
        else:
            from p2p.receiving import stock

            before = _on_hand(db, item, place)
            stock.post_issue(
                db,
                world.logins["Store"],
                item,
                place,
                Decimal("1"),
                reference="E212: the place still decides where stock lives",
            )
            db.commit()
            after = _on_hand(db, item, place)
            org_flow.check(
                out,
                after == before - Decimal("1"),
                f"an issue of 1 at {place} moved the place's stock from {before} to {after}",
            )

        out.metrics["stock places"] = len(stock_places)
        out.metrics["other places"] = len(other_places)
        out.metrics["stores"] = len(stores)
        out.metrics["store codes"] = [str(s["code"]) for s in stores]
        out.notes.append(
            f"the dataset's stock places are {sorted(stock_places) or 'none'}; the other places are "
            f"{sorted(other_places) or 'none'}. A store is ST-<place>, and it is that place's default store."
        )
    finally:
        org_flow.close(world)
    return out


def _a_stock_line(db: object, stock_places: set[str]) -> tuple[str | None, str | None, Decimal]:
    """An item and place with at least two on hand, so an issue of one is possible."""
    row = db.execute(  # type: ignore[attr-defined]
        text(
            "select item_code, location_code, on_hand from stock_level "
            "where location_code = any(:places) and on_hand >= 2 order by item_code, location_code limit 1"
        ),
        {"places": sorted(stock_places)},
    ).first()
    if row is None:
        return None, None, Decimal(0)
    return str(row[0]), str(row[1]), Decimal(str(row[2]))


def _on_hand(db: object, item: str, place: str) -> Decimal:
    found = db.execute(  # type: ignore[attr-defined]
        text("select on_hand from stock_level where item_code = :i and location_code = :l"),
        {"i": item, "l": place},
    ).scalar_one()
    return Decimal(str(found))
