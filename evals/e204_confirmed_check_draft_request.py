"""E204: a confirmed store check raises the draft purchase request at the right figure.

Independence: the quantity of every line is `erp/mrp_expected.csv`'s planned quantity (the generator's hand-worked
answer); the unit price is the design's three-step choice, worked out here from raw records only:

1. the contract price in force for the item, quantity and delivery place on the eval day (`master/price_record.csv` +
   `master/contract.csv`, scoped by `master/location.csv`'s region: PLT-CKN is MH);
2. else the last price paid, read straight from the company's own order rows (latest order not draft or cancelled);
3. else the item's standard price (`erp/items.csv`).

The arithmetic is printed in the notes and checked line by line:

    FA-01  100.0000 x  46.00 =   4,600.00      RM-08  281.3600 x 920.00 = 258,851.20
    RM-01   51.3000 x 650.00 =  33,345.00      RM-09   50.0000 x  85.00 =   4,250.00
    RM-06  352.6000 x  38.00 =  13,398.80      RM-10   80.0000 x  60.00 =   4,800.00
    CA-01  148.9000 x  82.00 =  12,209.80      RM-03   71.9500 x 220.00 =  15,829.00
    RM-05  110.0000 x 180.00 =  19,800.00      RM-07  130.0000 x  95.00 =  12,350.00
    RM-11   35.0000 x 350.00 =  12,250.00      RM-12  107.6000 x 540.00 =  58,104.00
    PK-01   50.0000 x  45.00 =   2,250.00
    total                                                 = 452,037.80 (GST excluded)

Given the plan, its release and the storekeeper's confirmation, the draft purchase request has exactly one line per short
bought item, needs exactly what the plan planned, is priced as above per item and totals 452,037.80.
"""

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import flow_mrp
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E204"
TITLE = "A confirmed store check raises the draft request at the oracle's price (about 452,000 before rounding up to whole pieces)"
REQUIREMENT = (
    "ERP -> MRP -> store check -> draft purchase request: one line per short bought item at the planned quantity, "
    "estimated contract price / last price paid / standard price, GST excluded; total equals the oracle"
)
PREFIX = "e204"
PAISA = Decimal("0.01")


def _money(value: Decimal) -> Decimal:
    return value.quantize(PAISA, rounding=ROUND_HALF_UP)


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    why = flow_mrp.missing_erp()
    if why:
        return flow_mrp.skip(out, why)
    company = flow_mrp.make(PREFIX, with_mrp=True)
    try:
        _run(out, company)
    finally:
        company.close()
    return out


def _contract_prices(company: flow_mrp.Company) -> dict[str, tuple[Decimal, str]]:
    """The contract price in force on the eval day for each item, scoped to the plant's region."""
    location = next(r for r in lib.rows("master", "location") if r["code"] == flow_mrp.PLANT)
    region, state = location.get("region_code", ""), location.get("state_code", "")
    contracts = {r["code"]: r for r in lib.rows("master", "contract") if r.get("status", "active") == "active"}
    today = lib.TODAY.isoformat()
    prices: dict[str, tuple[Decimal, str]] = {}
    for row in lib.rows("master", "price_record"):
        code = row.get("contract_code") or ""
        if not code or code not in contracts:
            continue
        if not (row["valid_from"] <= today and (not row.get("valid_to") or row["valid_to"] >= today)):
            continue
        here = row.get("location_code") or ""
        scope = row.get("region_code") or ""
        if here and here != flow_mrp.PLANT:
            continue
        if scope and scope not in (region, state):
            continue
        price = lib.D(row["price"])
        if row["item_code"] not in prices or price < prices[row["item_code"]][0]:
            prices[row["item_code"]] = (price, code)
    return prices


def _last_paid(company: flow_mrp.Company) -> dict[str, Decimal]:
    """What the company last paid per unit: its latest order line, never a draft or cancelled order."""
    return {
        str(r[0]): Decimal(r[1])
        for r in company.db.execute(
            text(
                "select distinct on (pl.item_code) pl.item_code, pl.unit_price from po_line pl join po p on p.no = pl.po_no "
                "where p.status not in ('draft', 'cancelled') and pl.status <> 'cancelled' "
                "order by pl.item_code, p.created_at desc, p.no desc"
            )
        )
    }


def _run(out: Outcome, company: flow_mrp.Company) -> None:
    db = company.db
    keyed = [
        r
        for r in flow_mrp.erp_rows("mrp_expected")
        if r["make_or_buy"] == "buy" and lib.D(r["net"]) > 0 and lib.D(r["planned_qty"]) > 0
    ]
    expected = {r["item_code"]: lib.D(r["planned_qty"]) for r in keyed}
    units = {r["item_code"]: r["uom"] for r in keyed}
    standard = {r["code"]: lib.D(r["standard_price"]) for r in flow_mrp.erp_rows("items")}
    contracts, paid = _contract_prices(company), _last_paid(company)

    # ---- the oracle's price per item, before the platform is asked anything -----------------------------------
    oracle: dict[str, tuple[Decimal, str]] = {}
    for item in expected:
        if item in contracts:
            oracle[item] = (contracts[item][0], f"contract {contracts[item][1]}")
        elif item in paid:
            oracle[item] = (paid[item], "last price paid")
        elif item in standard:
            oracle[item] = (standard[item], "standard price")
    flow_mrp.check(out, set(oracle) == set(expected), f"the oracle has no price for {sorted(set(expected) - set(oracle))}")

    # ---- the flow: run, release, the storekeeper confirms ------------------------------------------------------
    run = flow_mrp.run_mrp(company)
    released = flow_mrp.release(company, str(run["no"]))
    check = flow_mrp.proposed_check(company)
    confirmed = flow_mrp.confirm(company, int(check["id"]))
    flow_mrp.check(out, confirmed["status"] == "confirmed", f"the store check came back {confirmed['status']}")
    flow_mrp.check(out, len(confirmed["requests"]) == 1, f"confirming raised {confirmed['requests']}, the design one")
    if not confirmed["requests"]:
        return
    request_no = str(confirmed["requests"][0])
    flow_mrp.check(
        out,
        released["checks"] == [check["no"]],
        f"the release's check {released['checks']} is not the one confirmed ({check['no']})",
    )

    head = (
        db.execute(text("select status, total_value, source_ref from request where no = :n"), {"n": request_no})
        .mappings()
        .one()
    )
    flow_mrp.check(out, str(head["status"]) == "draft", f"the request is {head['status']}, not a draft")
    flow_mrp.check(out, str(head["source_ref"]) == str(released["material_requests"][0]),
                   f"the request names {head['source_ref']}, the material request is {released['material_requests'][0]}")  # fmt: skip

    lines = (
        db.execute(
            text("select item_code, qty, est_price from request_line where request_no = :n order by item_code"),
            {"n": request_no},
        )
        .mappings()
        .all()
    )
    got_items = {str(line["item_code"]) for line in lines}
    flow_mrp.check(out, got_items == set(expected), f"the request's items {sorted(got_items)} are not the answer key's {sorted(expected)}")
    # one line per production order that needs the item (its own need-by day), and whole pieces rounded up on each
    for item in expected:
        asked = [Decimal(line["qty"]) for line in lines if str(line["item_code"]) == item]
        flow_mrp.check(
            out,
            flow_mrp.key_quantity_ok(expected[item], units[item], asked),
            f"{item}: the request lines ask {[str(q) for q in asked]}, the answer key planned {expected[item]}",
        )

    total = Decimal(0)
    arithmetic: list[str] = []
    for line in lines:
        item = str(line["item_code"])
        price, source = oracle[item]
        qty = Decimal(line["qty"])
        value = _money(qty * price)
        total += value
        arithmetic.append(f"{item} {qty} x {price} = {value} ({source})")
        flow_mrp.check(
            out,
            Decimal(line["est_price"]) == price,
            f"{item}: the request is estimated at {line['est_price']}, the oracle's {source} is {price}",
        )
    flow_mrp.check(out, _money(total) == _money(Decimal(head["total_value"])),
                   f"the request totals {head['total_value']}, the oracle {_money(total)}")  # fmt: skip

    out.metrics = {
        "short bought items": len(expected),
        "request": request_no,
        "total": str(_money(total)),
        "contract lines": sum(1 for _, source in oracle.values() if source.startswith("contract")),
        "last-paid lines": sum(1 for _, source in oracle.values() if source == "last price paid"),
        "standard-price lines": sum(1 for _, source in oracle.values() if source == "standard price"),
    }
    out.notes.append("Oracle arithmetic (quantity x GST-free unit price): " + "; ".join(arithmetic) + f"; total {_money(total)}.")
    out.notes.append(
        "RM-01, RM-03 and RM-05 are on CNT-0001 (650.00, 220.00 and 180.00); RM-06's last price paid is 38.00 "
        "(PO-CKN-2627-00052) and RM-07's 95.00 (the demo order); the rest have no contract and no earlier order here, so "
        "their standard price is used."
    )
