"""E240: an order line carries the split of the request line it comes from, and what is received is booked per part.

Independence: the eval shares the request line and the order line itself in exact Decimal (a quantity split, then that
split's share of what was accepted at the order price), and compares every stored paisa with its own figures. It reads
only `pr_line_allocation`, `po_line_allocation` and `budget_actual`, and drives the carry and the receipt through the
platform's own services.

Two properties the plan needs (WP9 9.1, D-10): the parts always add up to the line, and a receipt of a split order line
puts the money on the cost centres that pay it, never on one guessed holder.
"""

from __future__ import annotations

import csv
from decimal import ROUND_HALF_UP, Decimal

import lib
import org_flow
from lib import World
from sqlalchemy import text

ID = "E240"
TITLE = "An order line carries the request line's split, and a receipt is booked against each part"
REQUIREMENT = "Plan §1.9 / G7 and D-10: the split is carried onto the order and the budget ledger counts it per cost centre"
PREFIX = "e240"
PAISE = Decimal("0.01")


def _csv(name: str) -> list[dict[str, str]]:
    with (lib.DATASET / "master" / f"{name}.csv").open(
        encoding="utf-8", newline=""
    ) as fh:
        return list(csv.DictReader(fh))


def _share(parts: list[Decimal], value: Decimal) -> list[Decimal]:
    whole = sum(parts, Decimal(0))
    got = [
        ((value * p / whole).quantize(PAISE, rounding=ROUND_HALF_UP))
        for p in parts[:-1]
    ]
    return [*got, value - sum(got, Decimal("0.00"))]


def run(ctx: object) -> lib.Outcome:
    out = lib.Outcome(True)
    why = org_flow.missing_masters()
    if why:
        return org_flow.skip(out, why)
    from p2p.approvals import budget_ledger
    from p2p.platform import sod
    from p2p.requests import structure

    world: World = lib.build_world(PREFIX, with_stock=False)
    try:
        db = world.db
        location = next(
            r for r in _csv("location") if r["is_stock_location"].lower() == "true"
        )["code"]
        item = next(r for r in _csv("item") if r["stocked"].lower() == "true")["code"]
        supplier = next(r for r in _csv("supplier") if r["status"].lower() == "active")[
            "code"
        ]
        centres = [r for r in _csv("cost_centre") if r["active"].lower() == "true"][:2]
        org_flow.check(
            out, len(centres) == 2, "the dataset has fewer than two active cost centres"
        )
        if len(centres) < 2:
            return out
        gl = _csv("gl_account")[0]["code"]
        qty, price = Decimal(100), Decimal("100.0000")

        db.execute(
            text(
                "insert into request (no, requester, department_code, ship_to_location, type, channel, status, "
                "total_value) values ('E240-1', null, :d, :l, 'goods', 'form', 'draft', 10000.00)"
            ),
            {"d": centres[0]["department_code"], "l": location},
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, est_price, gl_code, need_by) "
                "values ('E240-1', 1, :i, :q, 'NOS', :p, :g, '2026-12-01')"
            ),
            {"i": item, "q": qty, "p": price, "g": gl},
        )
        db.commit()
        # 3:1 by quantity, the shape an order split between two departments takes
        structure.set_line(
            db,
            world.slug,
            "E240-1",
            1,
            [
                structure.Split(
                    cost_centre_code=centres[0]["code"], gl_code=gl, qty=Decimal(75)
                ),
                structure.Split(
                    cost_centre_code=centres[1]["code"], gl_code=gl, qty=Decimal(25)
                ),
            ],
            sod.user(world.logins["Requester"]),
        )
        request_parts = [Decimal(str(r[0])) for r in db.execute(text("select amount from pr_line_allocation where request_no = 'E240-1' order by seq"))]  # fmt: skip
        org_flow.check(
            out,
            request_parts == _share([Decimal(75), Decimal(25)], qty * price),
            f"the request's parts are {request_parts}, the eval's own sharing gives {_share([Decimal(75), Decimal(25)], qty * price)}",
        )

        # ---- an order for 60 of the 100 at 105.00: the split follows the smaller quantity and the order price ---
        ordered, unit_price = Decimal(60), Decimal("105.0000")
        db.execute(
            text(
                "insert into po (no, po_type, supplier_code, ship_to_location, status) "
                "values ('E240-PO', 'standard', :s, :l, 'approved')"
            ),
            {"s": supplier, "l": location},
        )
        db.execute(
            text(
                "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, qty, uom, unit_price, "
                "gst_rate, taxable, status, gl_code, source) values "
                "('E240-PO', 1, 'E240-1', 1, :i, :q, 'NOS', :p, 18, 0, 'open', :g, 'award')"
            ),
            {"i": item, "q": ordered, "p": unit_price, "g": gl},
        )
        db.commit()
        structure.carry_to_po(db, "E240-PO", 1, "E240-1", 1, ordered, unit_price)
        db.commit()
        carried = [
            (str(r[0]), Decimal(str(r[1])))
            for r in db.execute(
                text(
                    "select cost_centre_code, amount from po_line_allocation where po_no = 'E240-PO' order by seq"
                )
            )
        ]
        expected = _share([Decimal(75), Decimal(25)], ordered * unit_price)
        org_flow.check(
            out,
            [a for _, a in carried] == expected,
            f"the order's parts are {[str(a) for _, a in carried]}, the eval's own sharing gives {[str(e) for e in expected]}",
        )
        org_flow.check(
            out,
            [cc for cc, _ in carried] == [centres[0]["code"], centres[1]["code"]],
            f"the order's parts are charged to {[cc for cc, _ in carried]}",
        )
        org_flow.check(
            out,
            sum((a for _, a in carried), Decimal("0.00")) == ordered * unit_price,
            "the order's parts do not add up to the order line",
        )

        # ---- 40 of the 60 received: one row for each part, adding up to what was accepted ---------------------
        accepted = Decimal(40)
        budget_ledger.post_receipt(
            db,
            "E240-GR",
            "E240-PO",
            1,
            accepted,
            lib.TODAY,
            sod.user(world.logins["Store"]),
        )
        db.commit()
        booked = [
            (str(r[0]), str(r[1]), int(r[2]), Decimal(str(r[3])))
            for r in db.execute(
                text(
                    "select cost_centre_code, gl_code, allocation_seq, amount from budget_actual "
                    "where po_no = 'E240-PO' order by allocation_seq"
                )
            )
        ]
        org_flow.check(
            out,
            len(booked) == 2,
            f"{len(booked)} rows were booked for a split order line, not one per part",
        )
        expected_spend = _share(expected, accepted * unit_price)
        org_flow.check(
            out,
            [b[3] for b in booked] == expected_spend,
            f"the receipt booked {[str(b[3]) for b in booked]}, the eval's own sharing gives {[str(e) for e in expected_spend]}",
        )
        org_flow.check(
            out,
            sum((b[3] for b in booked), Decimal("0.00")) == accepted * unit_price,
            "what was booked does not add up to what was accepted, at the order price",
        )
        org_flow.check(
            out,
            [b[0] for b in booked] == [centres[0]["code"], centres[1]["code"]],
            f"the receipt was booked to {[b[0] for b in booked]}",
        )
        org_flow.check(
            out,
            all(b[1] == gl for b in booked),
            "the receipt was booked to another GL account",
        )

        # ---- and the ledger counts it where it was booked -----------------------------------------------------
        held = db.execute(
            text(
                "select coalesce(sum(amount), 0) from budget_use where part = 'spent' and po_no = 'E240-PO'"
            )
        ).scalar_one()
        org_flow.check(
            out,
            Decimal(str(held)) == accepted * unit_price,
            f"the ledger holds {held} of spend for the order, the accepted goods are worth {accepted * unit_price}",
        )

        out.metrics["order line"] = str(ordered * unit_price)
        out.metrics["accepted value"] = str(accepted * unit_price)
        out.metrics["parts"] = ", ".join(cc for cc, _ in carried)
        out.notes.append(
            "Every figure is the eval's own Decimal arithmetic on the quantities it chose; the platform is asked only "
            "what it stored, and the parts are checked against the line to the paisa."
        )
        return out
    finally:
        org_flow.close(world)
