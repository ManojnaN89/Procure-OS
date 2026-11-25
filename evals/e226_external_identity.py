"""E226: the ERP's own key names one row, for ever, and a key that turns up twice is a person's case.

Independence: the oracle is the five files this eval writes itself (`items.csv` with a client key column) and the
company's own tables read with SQL. Every expected value is a cell the eval wrote; every expected count is the eval's own
count of what it sent. Nothing here asks the platform what the answer should be.

Given a company with the dataset's master data, when the ERP sends an item under its own key (the client's item number),
twice with a new name, then our row is the same row both times, the platform's key table holds exactly one row for it, and
the row's name is the last one sent. A key that names one row while its data belongs to another is refused, naming both;
a new key whose name is an item we already have is taken in and the row says it may be the same thing; and the company's
item count is exactly what the eval sent on top of its master data.
"""

from typing import Any

import flow_erp_quality as flow
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E226"
TITLE = (
    "The ERP's own key names one item, and a key used twice is refused with both named"
)
REQUIREMENT = (
    "WP12 12.1 (G10): `external_ref` maps the ERP's key to our row; the same key resolves to the same row on every sync; "
    "a key claiming a second row is refused with both; a new key with an existing name is reported as a likely duplicate"
)
PREFIX = "e226"


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    world = flow.company(PREFIX)
    try:
        _run(out, world)
    finally:
        world.db.close()
    return out


def _count(db: Any) -> int:
    return int(db.execute(text("select count(*) from item")).scalar_one())


def _refs(db: Any, internal_id: str) -> list[tuple[str, str]]:
    return [
        (str(r[0]), str(r[1]))
        for r in db.execute(
            text(
                "select system, external_key from external_ref where entity = 'item' and internal_id = :i order by system"
            ),
            {"i": internal_id},
        )
    ]


def _run(out: Outcome, world: lib.World) -> None:
    import tempfile
    from pathlib import Path

    from p2p.erp import external_ref

    folder = Path(tempfile.mkdtemp(prefix="e226-"))
    connection = flow.connected(world, folder)
    masters = _count(world.db)
    first = flow.erp_item(
        "RM-06", external_key="CL-100"
    )  # the client's own item number
    other = flow.erp_item("RM-07", external_key="CL-101")

    # ---- given: the ERP sends two items under its own keys ---------------------------------------------------------
    flow.write(folder, items=[first, other])
    loaded = flow.sync(world, connection, ["item_master"])
    flow.check(
        out,
        loaded["counts"]["item_master"]["rejected"] == 0,
        f"the first sync refused a row: {loaded['counts']}",
    )
    flow.check(
        out,
        _count(world.db) == masters,
        f"the company should still have its {masters} items, it has {_count(world.db)}",
    )
    flow.check(
        out,
        _refs(world.db, "RM-06") == [("erp:simulated", "CL-100")],
        f"RM-06's keys: {_refs(world.db, 'RM-06')}",
    )
    flow.check(
        out,
        external_ref.resolve(world.db, "item", "erp:simulated", "CL-100") == "RM-06",
        "the ERP's key CL-100 should resolve to RM-06",
    )

    # ---- when: the same key with a new name -----------------------------------------------------------------------
    renamed = "Bearing 6206, sealed"
    flow.write(folder, items=[{**first, "name": renamed}, other])
    again = flow.sync(world, connection, ["item_master"])
    flow.check(
        out,
        again["counts"]["item_master"] == {"loaded": 0, "updated": 2, "rejected": 0},
        f"second sync: {again['counts']}",
    )
    flow.check(out, _count(world.db) == masters, "a second sync made a second item")
    flow.check(
        out,
        flow.item_row(world, "RM-06")["name"] == renamed,
        "the renamed item is not the ERP's new name",
    )
    flow.check(
        out,
        len(_refs(world.db, "RM-06")) == 1,
        f"one key per row: RM-06 has {_refs(world.db, 'RM-06')}",
    )

    # ---- a code the ERP has never sent, under a key we know, is that row --------------------------------------------
    flow.write(folder, items=[{**first, "code": "CLIENT-9999", "name": renamed}, other])
    moved = flow.sync(world, connection, ["item_master"])
    flow.check(
        out,
        moved["counts"]["item_master"] == {"loaded": 0, "updated": 2, "rejected": 0},
        f"key under a new code: {moved['counts']}",
    )
    flow.check(
        out, _count(world.db) == masters, "an item under a known key was made twice"
    )

    # ---- and a key that claims a second row is refused, naming both -------------------------------------------------
    flow.write(folder, items=[{**other, "external_key": "CL-100"}])
    clash = flow.sync(world, connection, ["item_master"])
    flow.check(
        out,
        clash["counts"]["item_master"] == {"loaded": 0, "updated": 0, "rejected": 1},
        f"the clash was taken in: {clash['counts']}",
    )
    reason = str(
        world.db.execute(
            text(
                "select reason from erp_sync_record where run_id = :r and outcome = 'rejected'"
            ),
            {"r": clash["run_id"]},
        ).scalar_one()
    )
    flow.check(
        out,
        "the ERP's item key CL-100 is RM-06 here" in reason
        and "this row calls it RM-07" in reason,
        f"the refusal does not name both sides: {reason}",
    )
    flow.check(
        out, _count(world.db) == masters, "the refused row changed the item count"
    )
    flow.check(
        out,
        world.db.execute(
            text("select name from item where code = 'RM-07'")
        ).scalar_one()
        == flow.dataset_item("RM-07")["name"],
        "the refused row changed the other item",
    )

    # ---- a new key with a name we already have is taken in, and says so ---------------------------------------------
    flow.write(
        folder,
        items=[
            {
                **flow.erp_item("RM-06", name=renamed),
                "code": "RM-06-B",
                "external_key": "CL-200",
            }
        ],
    )
    looks_new = flow.sync(world, connection, ["item_master"])
    flow.check(
        out,
        looks_new["counts"]["item_master"]["loaded"] == 1,
        f"the new key was not loaded: {looks_new['counts']}",
    )
    note = str(
        world.db.execute(
            text(
                "select reason from erp_sync_record where run_id = :r and outcome = 'loaded'"
            ),
            {"r": looks_new["run_id"]},
        ).scalar_one()
    )
    flow.check(
        out,
        "the name matches RM-06" in note,
        f"the likely duplicate is not reported: {note}",
    )
    flow.check(
        out,
        _count(world.db) == masters + 1,
        f"one new item was expected: {_count(world.db)} items",
    )

    out.metrics = {
        "items in master data": masters,
        "items after the eval's rows": _count(world.db),
        "keys for RM-06": _refs(world.db, "RM-06"),
        "refusals": 1,
    }
    out.notes.append(
        "The eval sends an item under the client's own item number (CL-100) beside our code (RM-06), so identity is the "
        "key and not the code: the same key lands on the same row when the code changes, and a key used for a second "
        "item is refused with both named."
    )
