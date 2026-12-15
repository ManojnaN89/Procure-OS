"""E227: a field has one owner, and data past its threshold is stale and pauses what would run by itself.

Independence: the oracle is a copy of the dataset's own `master/item.csv` with three cells changed by this eval, and its
own arithmetic over timestamps it sets. Every expected value is a cell or a subtraction the eval did, not a number the
platform returned; the platform's answer is compared with it.

Given a company whose item prices the ERP keeps and whose GST rates the platform keeps, when the ERP sends a new price and
a spreadsheet import brings a new price and a new GST rate, then neither writer touches the other's fields and both say
what they left alone. And given stock that came from the ERP 40 hours ago with a 24-hour threshold, then the shelf is
stale, the pause says so with that age, and a threshold of the company's own making clears it.
"""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import flow_erp_quality as flow
import lib
from lib import Outcome
from sqlalchemy import text

from p2p.formulas.calendar import business_now

ID = "E227"
TITLE = "A field has one owner, and ERP data past its threshold is stale and pauses the automatic steps"
REQUIREMENT = (
    "WP12 12.2/12.3 (G10): the ownership matrix decides which writer wins (ERP sync vs masters import, each saying what "
    "it left alone); freshness per entity with a per-company threshold, and a pause with the age and the threshold"
)
PREFIX = "e227"
THRESHOLD = Decimal(24)


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    world = flow.company(PREFIX)
    try:
        _run(out, world)
    finally:
        world.db.close()
    return out


def _owner(world: lib.World) -> None:
    from p2p.erp import ownership
    from p2p.platform.sod import user

    ownership.set_owner(
        world.db,
        user(world.logins["Admin"]),
        "item",
        "standard_price",
        "platform",
        reason="the buyer negotiates the price on the master screen",
    )


def _run(out: Outcome, world: lib.World) -> None:
    import tempfile
    from pathlib import Path

    folder = Path(tempfile.mkdtemp(prefix="e227-"))
    connection = flow.connected(world, folder)
    _owner(world)

    # ---- the ERP may not overwrite the platform's price -----------------------------------------------------------
    master = flow.dataset_item("RM-06")
    price_here = Decimal(master["standard_price"])
    erp_price = (price_here + Decimal("4.75")).quantize(Decimal("0.01"))
    flow.write(folder, items=[flow.erp_item("RM-06", standard_price=str(erp_price))])
    first = flow.sync(world, connection, ["item_master"])
    row = flow.item_row(world, "RM-06")
    flow.check(
        out,
        Decimal(row["standard_price"]) == price_here,
        f"the ERP wrote the platform's price: {row['standard_price']}",
    )
    note = str(
        world.db.execute(
            text(
                "select reason from erp_sync_record where run_id = :r and entity = 'item_master'"
            ),
            {"r": first["run_id"]},
        ).scalar_one()
    )
    flow.check(
        out,
        note == "kept the platform's own standard_price",
        f"the sync does not say what it kept: {note}",
    )
    # the ERP's own field is still written
    flow.check(
        out,
        flow.item_row(world, "RM-06")["default_lead_days"]
        == int(master["default_lead_days"] or 0),
        "the ERP's own field was not written",
    )

    # ---- a masters import may not overwrite the ERP's fields either -----------------------------------------------
    copy = flow.copy_dataset_masters(Path(tempfile.mkdtemp(prefix="e227-import-")))
    new_rate = "5" if master["gst_rate_before"] != "5" else "12"
    flow.rewrite(
        copy,
        "item",
        "code",
        "RM-06",
        {"gst_rate_before": new_rate, "name": "Bearing 6204 (ERP name)"},
    )
    from p2p.erp import ownership
    from p2p.masters.importer import import_masters
    from p2p.platform.sod import user

    ownership.set_owner(
        world.db,
        user(world.logins["Admin"]),
        "item",
        "name",
        "erp",
        reason="the ERP names the item",
    )
    report = import_masters(world.db, copy, actor=user(world.logins["Admin"]))
    row = flow.item_row(world, "RM-06")
    flow.check(
        out,
        row["gst_rate_before"] == int(new_rate),
        f"the import did not write the platform's rate: {row['gst_rate_before']}",
    )
    flow.check(
        out,
        row["name"] == master["name"],
        f"the import overwrote the ERP's name: {row['name']}",
    )
    kept = [w for w in report.warnings if "name stays" in w.reason.lower()]
    flow.check(
        out,
        bool(kept),
        f"the import does not say it kept the ERP's name: {[w.reason for w in report.warnings][:5]}",
    )

    # ---- freshness: 40 hours old against a 24-hour threshold -----------------------------------------------------
    flow.write(folder, items=[flow.erp_item("RM-06", standard_price=str(erp_price))], stock=[
        {"item_code": "RM-06", "location_code": lib.location(), "qty": "11"}
    ])  # fmt: skip
    flow.sync(world, connection, ["item_master", "stock"])
    now = business_now()  # the clock the freshness reads: the evals pin the business day
    imported = now - timedelta(hours=40)
    world.db.execute(
        text("update erp_sync_observation set last_synced_at = :at where entity = 'stock'"),
        {"at": imported},
    )
    world.db.commit()
    from p2p.erp import freshness

    # the company chooses 24 hours for its stock (the product's own default is now 48), and that choice is audited
    freshness.set_threshold(
        world.db, user(world.logins["Admin"]), "stock", int(THRESHOLD), reason="stock is counted daily"
    )
    state = freshness.state(world.db, "stock")
    age = (now - imported).total_seconds() / 3600
    flow.check(out, state.stale, "40 hours against 24 is not stale")
    flow.check(out, abs(Decimal(str(state.hours_old)) - Decimal(str(age)).quantize(Decimal("0.0001"))) < Decimal("0.01"),
               f"the age is not the eval's own subtraction: {state.hours_old} against {age}")  # fmt: skip
    paused = freshness.paused(world.db, ("stock",))
    flow.check(out, paused is not None and "the ERP data is stale: stock on hand last came from the ERP 4" in paused,
               f"the pause does not name the entity and the age: {paused}")  # fmt: skip
    flow.check(
        out,
        "past the 24 hours this company allows" in str(paused),
        f"the pause does not name the threshold: {paused}",
    )

    # the threshold is the company's own: at 48 hours the same data is current again, and the change is audited
    freshness.set_threshold(
        world.db,
        user(world.logins["Admin"]),
        "stock",
        int(THRESHOLD * 2),
        reason="counted weekly",
    )
    flow.check(
        out,
        freshness.paused(world.db, ("stock",)) is None,
        "a 48-hour threshold still pauses 40-hour data",
    )
    flow.check(
        out,
        not freshness.state(world.db, "stock").stale,
        "the state still says stale under the new threshold",
    )
    flow.check(
        out,
        world.db.execute(
            text("select count(*) from audit_event where action = 'erp.freshness'")
        ).scalar_one()
        == 2,
        "the two threshold changes are not both audited",
    )
    # an entity the ERP never sent is not tracked, so it can never pause anything
    flow.check(
        out,
        not freshness.state(world.db, "open_po").stale,
        "an entity that never synced is called stale",
    )
    flow.check(
        out,
        freshness.paused(world.db, ("open_po",)) is None,
        "an entity that never synced pauses a step",
    )

    out.metrics = {
        "price kept": str(price_here),
        "ERP price refused": str(erp_price),
        "age at the threshold": f"{age:.1f} h against 24 h",
        "import warnings": len(report.warnings),
    }
    out.notes.append(
        "The touchless order and the store check read `freshness.paused(...)` for the entities their figures come from; "
        "the pause itself, and its wording, is what this eval states. The two callers' own behaviour is covered by "
        "tests/test_erp_data_quality.py and tests/test_po_tiers.py."
    )
