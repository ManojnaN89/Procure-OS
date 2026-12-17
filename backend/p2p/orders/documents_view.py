"""The documents of an order, grouped as the Documents tab shows them: its versions (each with its PDF), the supplier's
acknowledgements, dispatch notes, goods receipts and invoices; each with a date, who, and a link to open it. Read from the
records that already exist; nothing is made up for a group that has none."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.money import format_qty
from p2p.orders import changes, versions
from p2p.platform.doc_messages import people_names

HOW = {
    "link": "Accepted through the supplier's link",
    "email": "Accepted by email",
    "app": "Confirmation recorded in the app",
}


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


def _versions(db: Session, po_no: str, supplier: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    said = {int(h["version"]): "; ".join(h["said"]) for h in changes.history(db, po_no)}
    sent, acknowledged = [], []
    for v in versions.listing(db, po_no):
        sent.append(
            {
                "version": v["version"],
                "current": v["current"],
                "at": v["sent_at"] or v["made_at"],
                "by": v["made_by_name"],
                "note": said.get(int(v["version"]))
                or (
                    ("As first sent" if v["sent_at"] else "Draft, not sent yet")
                    if int(v["version"]) == 1
                    else v["reason"]
                ),
                "has_file": bool(v["document"])
                or bool(v["current"]),  # the current one is drawn live until it is issued
            }
        )
        if v["acknowledged_at"]:
            by_supplier = v["ack_via"] in ("link", "email")
            acknowledged.append(
                {
                    "version": v["version"],
                    "at": v["acknowledged_at"],
                    "by": supplier if by_supplier else versions.maker_name(db, str(v["acknowledged_by"] or "")),
                    "note": HOW.get(str(v["ack_via"]), "Accepted"),
                }
            )
    return sent, acknowledged


def _dispatches(db: Session, po_no: str, supplier: str) -> list[dict[str, Any]]:
    out = []
    for n in db.execute(
        text(
            "select n.id, n.created_at, n.shipped_on, coalesce(n.source_ref, n.invoice_no, n.lr_no) as ref, n.email_id, "
            "string_agg(l.description || ' · ' || d.qty::text, ', ' order by d.po_line_no) as items "
            "from dispatch_note n join dispatch_note_line d on d.note_id = n.id "
            "join po_line l on l.po_no = n.po_no and l.line_no = d.po_line_no where n.po_no = :n "
            "group by n.id order by n.created_at desc, n.id desc"
        ),
        {"n": po_no},
    ).mappings():
        files = (
            db.execute(text("select attachment_ids from email_message where id = :i"), {"i": n["email_id"]}).scalar()
            if n["email_id"]
            else None
        )
        out.append(
            {
                "ref": n["ref"] or f"#{n['id']}",
                "at": _iso(n["created_at"]),
                "by": supplier,
                "note": n["items"],
                "files": [int(i) for i in files or []],
            }
        )
    return out


def _receipts(db: Session, po_no: str, names: dict[str, str]) -> list[dict[str, Any]]:
    return [
        {
            "no": r["no"],
            "at": _iso(r["created_at"]),
            "by": names.get(str(r["received_by"]).removeprefix("user:"), "Automated action"),
            "note": r["items"],
            "reversed": r["status"] == "reversed",
        }
        for r in db.execute(
            text(
                "select g.no, g.created_at, g.received_by, g.status, string_agg(l.description || ' · ' || x.qty_received::text "
                "|| ' of ' || l.qty::text, ', ' order by x.po_line_no) as items from goods_receipt g "
                "join gr_line x on x.gr_no = g.no join po_line l on l.po_no = x.po_no and l.line_no = x.po_line_no "
                "where g.po_no = :n and g.status in ('posted', 'reversed') group by g.no order by g.created_at desc, g.no desc"
            ),
            {"n": po_no},
        ).mappings()
    ]


def documents(db: Session, po_no: str) -> dict[str, Any]:
    supplier = db.execute(
        text(
            "select coalesce(s.trade_name, s.legal_name, p.supplier_code) from po p "
            "left join supplier s on s.code = p.supplier_code where p.no = :n"
        ),
        {"n": po_no},
    ).scalar_one()
    sent, acknowledged = _versions(db, po_no, str(supplier))
    if not sent:  # an order made before versions were kept still has its document
        row = db.execute(
            text(
                "select p.version, p.created_at, b.name from po p left join org_user b on b.code = p.buyer where p.no = :n"
            ),
            {"n": po_no},
        ).one()
        sent = [{"version": row[0], "current": True, "at": _iso(row[1]), "by": row[2], "note": None, "has_file": True}]
    return {
        "versions": sent,
        "acknowledgements": acknowledged,
        "dispatch_notes": [{**row, "note": _plain(row["note"])} for row in _dispatches(db, po_no, str(supplier))],
        "receipts": [{**row, "note": _plain(row["note"])} for row in _receipts(db, po_no, people_names(db))],
    }


def _plain(items: str) -> str:
    return ", ".join(_trim(part) for part in items.split(", "))


def _trim(part: str) -> str:
    """'Ball bearing · 280.0000 of 300.0000' with the quantities written plainly: '... · 280 of 300'."""
    head, _, tail = part.partition(" · ")
    return f"{head} · " + " of ".join(format_qty(q) for q in tail.split(" of ")) if tail else part
