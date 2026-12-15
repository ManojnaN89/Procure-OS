"""E202: quarantine and blocked stock never cover a need, even when they sit on the same item.

Independence: the demand is worked out from `erp/production_plan.csv` and `erp/bom.csv` (the pumps' quantities down the
bills of materials); the stock and the safety stock are the demo's own figures after `demo reset apex --mrp`
(`company.yaml`: 85 bearings on hand, 20 in quarantine, 5 blocked, safety 20). The arithmetic is written out in the eval:

    RM-06 is under both pumps' motor and impeller assemblies.
      PMP-100 50 -> SMA-MOT 50 -> 50 x 2 x 1.01 = 101.0 bearings
                 + SMA-IMP 50 -> 50 x 1 x 1.00 =  50.0
      PMP-200 80 -> SMA-MOT 80 -> 80 x 2 x 1.01 = 161.6
                 + SMA-IMP 80 -> 80 x 1 x 1.00 =  80.0
      gross = 392.6, usable 60, safety 20 -> net = 392.6 + 20 - 60 = 352.6, planned 352.6.
    Counting the 20 quarantined and 5 blocked (85 on hand) would plan 327.6; ignoring safety would plan 332.6.

When MRP runs on the company the demo reset made, then RM-06's line carries exactly those figures, and only the usable 60
sits in `stock_level` while the other 25 are in `stock_quality_level`.
"""

from decimal import ROUND_CEILING, Decimal
from typing import Any

import flow_mrp
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E202"
TITLE = "Quarantine and blocked bearings never cover a need: RM-06 needs 352.6 net (353 pieces), not 327.6"
REQUIREMENT = (
    "ERP -> MRP netting (task 6.4, block 1 spec): usable stock only (quarantine and blocked never cover a need), "
    "safety stock added; RM-06 gross 392.6, usable 60, safety 20 -> planned 352.6"
)
PREFIX = "e202"
BEARING = "RM-06"
QUARANTINE = Decimal("20")
BLOCKED = Decimal("5")
SAFETY = Decimal("20")
GROSS = Decimal("392.6")
USABLE = Decimal("60")
PLANNED = Decimal("352.6")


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


def _run(out: Outcome, company: flow_mrp.Company) -> None:
    db = company.db

    # ---- the arithmetic from the raw files: the pumps down the bills of materials to RM-06 ---------------------
    plan = {r["product_code"]: lib.D(r["qty"]) for r in flow_mrp.erp_rows("production_plan")}
    bom = {(r["parent_item_code"], r["component_item_code"]): (lib.D(r["qty_per"]), lib.D(r["scrap_pct"]))
           for r in flow_mrp.erp_rows("bom")}  # fmt: skip
    pump_100, pump_200 = plan["PMP-100"], plan["PMP-200"]
    motor_100 = pump_100 * bom[("PMP-100", "SMA-MOT")][0] * (1 + bom[("PMP-100", "SMA-MOT")][1] / 100)
    motor_200 = pump_200 * bom[("PMP-200", "SMA-MOT")][0] * (1 + bom[("PMP-200", "SMA-MOT")][1] / 100)
    impeller_100 = pump_100 * bom[("PMP-100", "SMA-IMP")][0] * (1 + bom[("PMP-100", "SMA-IMP")][1] / 100)
    impeller_200 = pump_200 * bom[("PMP-200", "SMA-IMP")][0] * (1 + bom[("PMP-200", "SMA-IMP")][1] / 100)
    bearing_motor, bearing_impeller = bom[("SMA-MOT", BEARING)], bom[("SMA-IMP", BEARING)]
    gross = (
        motor_100 * bearing_motor[0] * (1 + bearing_motor[1] / 100)
        + impeller_100 * bearing_impeller[0] * (1 + bearing_impeller[1] / 100)
        + motor_200 * bearing_motor[0] * (1 + bearing_motor[1] / 100)
        + impeller_200 * bearing_impeller[0] * (1 + bearing_impeller[1] / 100)
    ).quantize(Decimal("0.0001"))
    flow_mrp.check(out, gross == GROSS, f"the raw files give RM-06 a gross of {gross}, the eval's hand work {GROSS}")

    # ---- the stock the demo reset left ------------------------------------------------------------------------
    quality = {
        str(r[0]): Decimal(r[1])
        for r in db.execute(
            text(
                "select quality, qty from stock_quality_level where item_code = :i and location_code = :l "
                "and quality in ('usable', 'quarantine', 'blocked')"
            ),
            {"i": BEARING, "l": flow_mrp.PLANT},
        )
    }
    flow_mrp.check(out, quality.get("usable") == USABLE, f"usable RM-06 is {quality.get('usable')}, the brief has 60")
    flow_mrp.check(
        out,
        quality.get("quarantine") == QUARANTINE and quality.get("blocked") == BLOCKED,
        f"RM-06's held stock is {quality.get('quarantine')} quarantine and {quality.get('blocked')} blocked, "
        "the brief has 20 and 5",
    )
    flow_mrp.check(
        out,
        sum(quality.values()) == USABLE + QUARANTINE + BLOCKED,
        f"the three qualities should add to 85 bearings, they add to {sum(quality.values())}",
    )

    # ---- when the planner runs MRP ----------------------------------------------------------------------------
    run = flow_mrp.run_mrp(company)
    line = next((ln for ln in run["lines"] if ln["item_code"] == BEARING), None)
    if not flow_mrp.check(out, line is not None, f"the run planned no line for {BEARING}"):
        return
    assert line is not None
    got = {key: lib.D(line[key]) for key in ("gross", "on_hand", "safety", "net", "planned_qty")}
    flow_mrp.check(out, got["gross"] == GROSS, f"{BEARING} gross: platform {line['gross']}, oracle {GROSS}")
    flow_mrp.check(out, got["on_hand"] == USABLE, f"{BEARING} on hand: platform {line['on_hand']}, usable {USABLE}")
    flow_mrp.check(out, got["safety"] == SAFETY, f"{BEARING} safety: platform {line['safety']}, brief {SAFETY}")
    # bearings are counted in NOS, a whole-piece unit: a planned order is rounded up to whole pieces (8 Dec), the net is not
    pieces = PLANNED.to_integral_value(rounding=ROUND_CEILING)
    flow_mrp.check(
        out,
        got["net"] == PLANNED and got["planned_qty"] == pieces,
        f"{BEARING} net/planned: platform {line['net']}/{line['planned_qty']}, oracle {PLANNED}/{pieces}",
    )
    # the two wrong figures the held stock would produce, stated so a future reader sees what was ruled out
    flow_mrp.check(
        out,
        got["planned_qty"] not in (gross + SAFETY - (USABLE + QUARANTINE + BLOCKED), gross - USABLE),
        f"{BEARING} planned the held stock as cover ({line['planned_qty']})",
    )

    out.metrics = {
        "gross": str(gross),
        "usable": str(quality.get("usable")),
        "quarantine": str(quality.get("quarantine")),
        "blocked": str(quality.get("blocked")),
        "safety": str(got["safety"]),
        "planned": str(got["planned_qty"]),
        "if held counted": str(gross + SAFETY - (USABLE + QUARANTINE + BLOCKED)),
        "if safety ignored": str(gross - USABLE),
    }
    out.notes.append(
        "Arithmetic: gross 392.6 = 50 x 2 x 1.01 (SMA-MOT under PMP-100) + 50 x 1 (SMA-IMP) + 80 x 2 x 1.01 "
        "+ 80 x 1; net = 392.6 + 20 safety - 60 usable = 352.6."
    )
