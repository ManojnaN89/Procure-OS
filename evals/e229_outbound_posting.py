"""E229: a document is posted to the ERP once, and only the ERP's own number counts.

Independence: the oracle is the ERP's own folder (`erp/posted.json`), which this eval reads itself, and the eval's own
arithmetic over the waiting times it reads from the platform's rows. No expected number comes from the platform's code.

Given an acknowledged order in the company, when the same order and version is posted twice, then the ERP's folder holds
one document, both answers carry the same ERP number, the posting is `posted` once, and that number is kept as an
external key of the order. A second version is a second document. A posting that cannot go waits one minute more each
time, and after five attempts it is `failed` with one case for the administrator — and the table itself refuses a
`posted` row without the ERP's number.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import flow_erp_quality as flow
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E229"
TITLE = "An order is posted once with the ERP's own number; a posting that cannot go backs off, then leaves a case"
REQUIREMENT = (
    "WP12 12.5: outbound posting idempotent by document number and version; success only with the ERP's own document "
    "number; a failure waits longer each attempt and ends as a case for a person"
)
PREFIX = "e229"


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    world = flow.company(PREFIX)
    try:
        _run(out, world)
    finally:
        world.db.close()
    return out


def _posted_in_the_erp(folder: Any) -> list[dict[str, Any]]:
    path = folder / "erp" / "posted.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def _waiting(db: Any, posting_id: int) -> tuple[str, int, datetime | None, str | None]:
    row = (
        db.execute(
            text(
                "select status, attempts, next_attempt_at, erp_document_no from erp_posting where id = :i"
            ),
            {"i": posting_id},
        )
        .mappings()
        .one()
    )
    return (
        str(row["status"]),
        int(row["attempts"]),
        row["next_attempt_at"],
        row["erp_document_no"],
    )


def _run(out: Outcome, world: lib.World) -> None:
    import tempfile
    from pathlib import Path

    from p2p.erp import outbound, sync
    from p2p.platform.sod import user

    folder = Path(tempfile.mkdtemp(prefix="e229-"))
    connection = flow.connected(world, folder)
    plant = lib.location()
    supplier = lib.rows("master", "supplier")[0]["code"]
    price = lib.D("38.00")
    for order in ("EV-PO-A", "EV-PO-B"):
        flow.write(folder, pos=[
            {"po_no": order, "supplier_code": supplier, "location_code": plant, "item_code": "RM-06",
             "qty": "10", "uom": "NOS", "price": str(price), "promised_date": "2026-12-01", "status": "acknowledged"},
        ])  # fmt: skip
        flow.sync(world, connection, ["open_po"])

    # ---- one document, posted twice -------------------------------------------------------------------------------
    first = outbound.submit(
        world.db, user(world.logins["Admin"]), "EV-PO-A", tenant=world.slug
    )
    flow.check(out, first["status"] == "posted", f"the order was not posted: {first}")
    flow.check(
        out,
        first["erp_document_no"] == "4500000001",
        f"the ERP's first number is not 4500000001: {first['erp_document_no']}",
    )
    again = outbound.submit(
        world.db, user(world.logins["Admin"]), "EV-PO-A", tenant=world.slug
    )
    flow.check(
        out,
        again["id"] == first["id"],
        "posting the same version again made a second posting",
    )
    flow.check(
        out,
        again["erp_document_no"] == first["erp_document_no"],
        "the second answer carries another number",
    )
    held = _posted_in_the_erp(folder)
    flow.check(
        out,
        len(held) == 1,
        f"the ERP holds {len(held)} documents for one order, version and posting",
    )
    flow.check(
        out,
        world.db.execute(
            text("select count(*) from erp_posting where document_no = 'EV-PO-A'")
        ).scalar_one()
        == 1,
        "the company has more than one row for one document and version",
    )
    number = str(first["erp_document_no"])
    key = world.db.execute(
        text(
            "select internal_id from external_ref where entity = 'po' and system = 'erp:simulated' and external_key = :k"
        ),
        {"k": number},
    ).scalar()
    flow.check(
        out,
        key == "EV-PO-A",
        f"the ERP's number {number} is not kept as a key of the order: {key}",
    )

    # ---- a second version is a second document --------------------------------------------------------------------
    world.db.execute(text("update po set version = 2 where no = 'EV-PO-A'"))
    world.db.commit()
    from p2p.orders import versions

    versions.record(world.db, "EV-PO-A", made_by="user:eval", reason="a revision")
    world.db.commit()
    second = outbound.submit(
        world.db, user(world.logins["Admin"]), "EV-PO-A", version=2, tenant=world.slug
    )
    flow.check(
        out,
        second["status"] == "posted" and second["id"] != first["id"],
        f"version 2: {second}",
    )
    flow.check(
        out,
        second["erp_document_no"] == "4500000002",
        f"version 2's number: {second['erp_document_no']}",
    )
    flow.check(
        out,
        len(_posted_in_the_erp(folder)) == 2,
        "version 2 is not a second document in the ERP",
    )

    # ---- the table refuses success without the ERP's number --------------------------------------------------------
    refused = False
    try:
        world.db.execute(
            text("update erp_posting set erp_document_no = null where id = :i"),
            {"i": first["id"]},
        )
        world.db.commit()
    except Exception:  # noqa: BLE001 - the database's refusal is what is being checked
        refused = True
        world.db.rollback()
    flow.check(out, refused, "a posted row without the ERP's own number was allowed")

    # ---- a posting that cannot go: a folder drop takes no documents back -------------------------------------------
    sync.set_connection(
        world.db,
        user(world.logins["Admin"]),
        tenant=world.slug,
        kind="sftp",
        config={"folder": str(folder)},
    )
    try:
        outbound.submit(
            world.db, user(world.logins["Admin"]), "EV-PO-B", tenant=world.slug
        )
    except Exception as exc:  # noqa: BLE001 - the first attempt is recorded, the service may still raise
        out.notes.append(f"the first attempt on a folder connection said: {exc}")
    row = (
        world.db.execute(
            text(
                "select id, status, attempts from erp_posting where document_no = 'EV-PO-B'"
            )
        )
        .mappings()
        .one()
    )
    posting_id = int(row["id"])
    flow.check(
        out,
        str(row["status"]) == "pending" and int(row["attempts"]) == 1,
        f"first failed attempt: {dict(row)}",
    )
    waits: list[timedelta] = []
    for _ in range(4):
        status, _, when, _ = _waiting(world.db, posting_id)
        flow.check(
            out,
            status == "pending",
            f"the posting became {status} after far fewer than five attempts",
        )
        flow.check(out, when is not None, "a waiting posting has no next attempt time")
        if when is None:
            break
        waits.append(when - datetime.now(UTC))
        # the eval moves the clock past the wait, then tries again
        world.db.execute(
            text("update erp_posting set next_attempt_at = now() where id = :i"),
            {"i": posting_id},
        )
        world.db.commit()
        try:
            outbound.attempt(
                world.db, user(world.logins["Admin"]), posting_id, tenant=world.slug
            )
        except Exception as exc:  # noqa: BLE001 - a failure is recorded on the row; the eval reads the row
            out.notes.append(f"a retry raised {exc}")
    minutes = [round(w.total_seconds() / 60) for w in waits]
    flow.check(
        out,
        minutes == sorted(minutes) and len(set(minutes)) == len(minutes),
        f"the waits do not grow: {minutes}",
    )
    flow.check(
        out, minutes[:3] == [1, 2, 4], f"the back-off is not 1, 2, 4 minutes: {minutes}"
    )
    status, attempts, when, number = _waiting(world.db, posting_id)
    flow.check(
        out,
        status == "failed" and when is None,
        f"after five attempts the posting is {status}, {attempts} attempts",
    )
    flow.check(
        out, attempts == 5, f"the fifth attempt did not give up: {attempts} attempts"
    )
    flow.check(
        out,
        world.db.execute(
            text("select count(*) from task where kind = 'erp_posting'")
        ).scalar_one()
        == 1,
        "giving up left no case (or more than one) for the administrator",
    )
    flow.check(out, number is None, "a failed posting carries an ERP number")

    out.metrics = {
        "ERP documents": len(_posted_in_the_erp(folder)),
        "first number": "4500000001",
        "version 2 number": "4500000002",
        "waits (minutes)": minutes,
        "attempts before the case": attempts,
    }
    out.notes.append(
        "The ERP in the eval is the simulated connector: it keeps what it took in its own `posted.json` beside the five "
        "exports, and answers with its own number, which is why posting twice is one document on both sides."
    )
