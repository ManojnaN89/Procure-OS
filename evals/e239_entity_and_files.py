"""E239: a request names the company's legal entity, and the files that come with it belong to the request.

Independence: the oracle is `master/company.csv` (the code, legal name and PAN the company must be) and the
`document` rows read with plain SQL. The eval names no entity when it writes the request, so an entity on it came from
the database (WP1's trigger). A file is attached through the platform's own service and is then expected to be
`linked_type = 'request'` with the request's number, and to be listed with the request; another company's file is
refused.
"""

from __future__ import annotations

import csv
import json

import lib
import org_flow
from lib import World
from sqlalchemy import text

ID = "E239"
TITLE = "Every request names the company's legal entity, and a request holds the files that belong to it"
REQUIREMENT = "Plan §1.9 row 1: a request carries its legal entity and its attachments (WP1's entity, the document service)"
PREFIX = "e239"


def _csv(name: str) -> list[dict[str, str]]:
    with (lib.DATASET / "master" / f"{name}.csv").open(
        encoding="utf-8", newline=""
    ) as fh:
        return list(csv.DictReader(fh))


def run(ctx: object) -> lib.Outcome:
    out = lib.Outcome(True)
    why = org_flow.missing_masters()
    if why:
        return org_flow.skip(out, why)
    from p2p.platform import files, sod
    from p2p.requests import structure, versions

    world: World = lib.build_world(PREFIX, with_stock=False)
    try:
        db = world.db
        company = _csv("company")[0]
        location = next(
            r for r in _csv("location") if r["is_stock_location"].lower() == "true"
        )["code"]
        db.execute(
            text(
                "insert into request (no, requester, department_code, ship_to_location, type, channel, status, "
                "total_value) values ('E239-1', null, :d, :l, 'goods', 'form', 'draft', 500.00)"
            ),
            {"d": _csv("cost_centre")[0]["department_code"], "l": location},
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, est_price, need_by) "
                "values ('E239-1', 1, :i, 5, 'NOS', 100, '2026-12-01')"
            ),
            {"i": _csv("item")[0]["code"]},
        )
        db.commit()

        entity = db.execute(
            text("select legal_entity_code from request where no = 'E239-1'")
        ).scalar_one()
        org_flow.check(out, entity is not None, "the request names no legal entity")
        org_flow.check(
            out,
            str(entity) == company["code"],
            f"the request names entity {entity}, the company is {company['code']}",
        )
        own = db.execute(
            text("select legal_name, pan from legal_entity where code = :c"),
            {"c": entity},
        ).first()
        org_flow.check(
            out,
            own is not None
            and (str(own[0]), str(own[1])) == (company["legal_name"], company["pan"]),
            f"the entity is not the company's own: {own}",
        )
        entity_holders = db.execute(
            text(
                "select count(*) from request where legal_entity_code is distinct from :e"
            ),
            {"e": entity},
        ).scalar_one()
        org_flow.check(
            out,
            int(entity_holders) == 0,
            f"{entity_holders} requests name another entity or none",
        )

        # ---- a version keeps the entity the request had ------------------------------------------------------
        version = versions.record(
            db, "E239-1", sod.user(world.logins["Requester"]), reason="eval"
        )
        db.commit()
        snapshot = db.execute(
            text(
                "select snapshot from request_version where request_no = 'E239-1' and version = :v"
            ),
            {"v": version},
        ).scalar_one()
        snapshot = json.loads(snapshot) if isinstance(snapshot, str) else snapshot
        org_flow.check(
            out,
            snapshot["header"].get("legal_entity_code") == company["code"],
            f"the version does not name the company's entity: {snapshot['header'].get('legal_entity_code')}",
        )

        # ---- a file of the request --------------------------------------------------------------------------
        uploaded = files.save_file(
            db,
            world.slug,
            b"a drawing that belongs to the request",
            filename="drawing.pdf",
            content_type="application/pdf",
            doc_type="attachment",
            uploaded_by=None,
            commit=True,
        )
        structure.attach(db, "E239-1", uploaded.id, sod.user(world.logins["Requester"]))
        linked = db.execute(
            text("select linked_type, linked_id from document where id = :i"),
            {"i": uploaded.id},
        ).one()
        org_flow.check(
            out,
            tuple(linked) == ("request", "E239-1"),
            f"the file is attached to {tuple(linked)}",
        )
        listed = [row["filename"] for row in structure.attachments(db, "E239-1")]
        org_flow.check(
            out,
            listed == ["drawing.pdf"],
            f"the request lists {listed}, not its own file",
        )
        org_flow.check(
            out,
            db.execute(
                text(
                    "select count(*) from audit_event where action = 'request.attach' and entity_id = 'E239-1'"
                )
            ).scalar_one()
            == 1,
            "attaching a file to a request is not audited",
        )

        # ---- a file that belongs to something else is not taken ----------------------------------------------
        other = files.save_file(
            db,
            world.slug,
            b"somebody else's invoice",
            filename="invoice.pdf",
            content_type="application/pdf",
            doc_type="invoice_document",
            uploaded_by=None,
            linked_type="invoice",
            linked_id="INV-ELSEWHERE",
            commit=True,
        )
        refused = False
        try:
            structure.attach(
                db, "E239-1", other.id, sod.user(world.logins["Requester"])
            )
        except Exception as exc:  # noqa: BLE001 - a refusal is what we want
            refused = "already belongs" in str(exc)
            db.rollback()
        org_flow.check(
            out, refused, "a file of another document was attached to the request"
        )

        out.metrics["entity"] = str(entity)
        out.metrics["documents"] = str(
            db.execute(
                text("select count(*) from document where linked_type = 'request'")
            ).scalar_one()
        )
        out.notes.append(
            "No writer names the entity: the request gets it from the database, as WP1 promised. Attachments go "
            "through the existing document service at `linked_type = 'request'`."
        )
        return out
    finally:
        org_flow.close(world)
