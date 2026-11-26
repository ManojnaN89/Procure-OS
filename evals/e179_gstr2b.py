"""E179: the month's GSTR-2B is compared document by document, and nothing is held (block 13 G1-G8, D-19).

The eval builds the portal's file from the dataset's own invoices for a month and plants the spec's cases in it: a plain
match, a taxable value 100.00 higher, a CGST 0.50 higher (inside the 1.00 tolerance), an invoice of ours left out, a
document only in 2B, credit not available with reason P, the supplier's other GSTIN, and the same document twice. The
outcome of each is this eval's own rule; no invoice, block, due date or run may change.

Mutations this eval must catch: amounts read as floats (the 0.50 case flips); a mismatch that holds an invoice.
"""

from collections import defaultdict

from decimal import Decimal

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E179"
TITLE = "The GSTR-2B comparison names each difference and holds nothing"
REQUIREMENT = (
    "Block 13 (9b.1, R4, D-19, OP-8 to OP-11): the portal JSON is read with exact decimals; key = supplier GSTIN, type, "
    "normalised number, document FY; matched when taxable and each head are within gstr2b_diff_abs and the date is equal; "
    "differs, only_2b, only_books, gstin_differs, duplicate named; nothing held, one task"
)


def other_state(gstin: str) -> str:
    """The same PAN registered in Gujarat (24): a GSTIN the portal would actually carry, with its own check character."""
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    body = "24" + gstin[2:14]
    total = 0
    for position, character in enumerate(body):
        value = alphabet.index(character)
        if position % 2 == 1:
            value *= 2
        total += value // 36 + value % 36
    return body + alphabet[(36 - total % 36) % 36]


def norm(number: str) -> str:
    out = []
    for token in number.upper().replace("/", " ").replace("-", " ").split():
        out.append((token.lstrip("0") or "0") if token.isdigit() else token)
    return "".join(out)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(out, "POST /api/gst/gstr2b", "GET /api/gst/gstr2b"):
        return out
    out.notes.append("mutation it must catch: the JSON read as floats, so a 0.50 difference becomes a mismatch")
    out.notes.append("mutation it must catch: a difference that holds an invoice")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e179")
    db = world.db
    if not b.table_exists(db, "gstr2b_import"):
        out.find("high", "the gstr2b_import table is missing (migration 0200)")
        return out
    client = TestClient(app)
    from replay import replay

    played = replay(world)
    db.commit()
    out.metrics["history invoices entered"] = len(played.platform_no)
    if played.errors:
        out.notes.append(f"{len(played.errors)} history invoice(s) not entered: {played.errors[:3]}")
    blocked_before = {
        str(r[0])
        for r in b.all_rows(world, "select no from invoice where payment_block <> 'none'")
    }
    invoices = [r for r in b.history("invoice") if r["type"] == "invoice" and r["status"] != "cancelled"]
    month = sorted({r["invoice_date"][:7] for r in invoices})[3]
    mine = [r for r in invoices if r["invoice_date"][:7] == month and r["buyer_gstin"] == b.default_gstin()]
    if len(mine) < 4:
        out.find("medium", f"{month} has only {len(mine)} invoices to compare")
        return out
    a, b_, c, d = mine[0], mine[1], mine[2], mine[3]
    tol = next((D(r["value"]) for r in b.master("tolerance") if r["key"] == "gstr2b_diff_abs"), D("1.00"))
    out.metrics["month / tolerance"] = f"{month} / {tol}"

    def entry(row: dict, *, taxable: Decimal | None = None, cgst: Decimal | None = None, date: str | None = None,
              gstin: str | None = None, reason: str = "", itc: bool = True) -> dict:
        return {
            "ctin": gstin or row["supplier_gstin"],
            "inv": [{
                "inum": row["supplier_invoice_no"],
                "dt": date or row["invoice_date"],
                "val": float(row["total"]),
                "txval": float(taxable if taxable is not None else D(row["taxable"])),
                "igst": float(D(row["igst"])),
                "cgst": float(cgst if cgst is not None else D(row["cgst"])),
                "sgst": float(D(row["sgst"])),
                "cess": float(D(row["cess"])),
                "itcavl": "Y" if itc else "N",
                "rsn": reason,
            }],
        }

    docdata = {"b2b": [entry(a), entry(b_, taxable=D(b_["taxable"]) + D("100.00")),
                       entry(c, cgst=D(c["cgst"]) + D("0.50")),
                       entry(d, gstin=other_state(d["supplier_gstin"]))]}
    # a document only in 2B, and one of ours twice
    docdata["b2b"].append({"ctin": b.supplier("SUP-003")["gstin"], "inv": [{
        "inum": "SWAE/2627/9999", "dt": f"{month}-15", "val": 1000.0, "txval": 1000.0,
        "igst": 0.0, "cgst": 90.0, "sgst": 90.0, "cess": 0.0, "itcavl": "N", "rsn": "P",
    }]})
    docdata["b2b"].append(entry(b_, taxable=D(b_["taxable"]) + D("100.00")))
    portal = {"data": {"gstin": b.default_gstin(), "rtnprd": month[5:7] + month[:4], "gendt": f"{month}-30",
                       "docdata": docdata}}
    payload = __import__("json").dumps(portal)
    try:
        uploaded = client.post(
            "/api/gst/gstr2b",
            files={"file": (f"gstr2b_{month}.json", payload.encode(), "application/json")},
            headers=b.person(world, "AP"),
        )
    except Exception as exc:  # noqa: BLE001 - an unhandled error is a finding
        out.find("high", f"uploading the GSTR-2B file raised {exc!r}")
        return out
    if uploaded.status_code not in (200, 201):
        out.find("high", f"the file was refused: {uploaded.status_code} {uploaded.text[:200]}")
        return out
    body = uploaded.json()
    out.metrics["outcomes"] = body.get("outcomes")
    results = {(r.get("doc_no"), r.get("supplier_gstin")): r for r in body.get("results", [])}
    want = {
        (a["supplier_invoice_no"], a["supplier_gstin"]): "matched",
        (b_["supplier_invoice_no"], b_["supplier_gstin"]): "duplicate",  # it is in twice
        (c["supplier_invoice_no"], c["supplier_gstin"]): "matched",
        (d["supplier_invoice_no"], other_state(d["supplier_gstin"])): "gstin_differs",
        ("SWAE/2627/9999", b.supplier("SUP-003")["gstin"]): "only_2b",
    }
    wrong = [f"{k}: {results.get(k, {}).get('outcome')}, oracle {v}" for k, v in want.items()
             if results.get(k, {}).get("outcome") != v]
    books_only = {r.get("doc_no") for r in body.get("results", []) if r.get("outcome") == "only_books"}
    our_not_in_file = {r["supplier_invoice_no"] for r in mine[4:]}
    if our_not_in_file - books_only:
        wrong.append(f"only_books is {sorted(books_only)}; {sorted(our_not_in_file)} are missing")
    if wrong:
        out.find("high", f"{len(wrong)} document(s) compared differently; first: {wrong[:3]}")

    # a differing taxable value is listed with both numbers
    differs = [r for r in body.get("results", []) if r.get("outcome") == "differs"]
    if not differs:
        out.find("high", "a taxable value 100.00 higher is not reported as differing")
    elif "100" not in str(differs[0].get("differences")):
        out.find("medium", f"the difference does not show the 100.00: {differs[0].get('differences')}")
    credit = [r for r in body.get("results", []) if r.get("doc_no") == "SWAE/2627/9999"]
    if credit and "P" not in str(credit[0].get("reason", "")):
        out.find("medium", f"credit not available with reason P is not flagged: {credit[0].get('reason')}")

    # nothing held and one task
    now_blocked = {
        str(r[0])
        for r in b.all_rows(world, "select no from invoice where payment_block <> 'none'")
    }
    if now_blocked - blocked_before:
        out.find("high", f"{len(now_blocked - blocked_before)} invoice(s) were blocked by the comparison (D-19: no holding)")
    if not b.all_rows(world, "select 1 from task where kind = 'gstr2b_differences'"):
        out.find("high", "no task asked AP to follow the differences up")
    again = client.post(
        "/api/gst/gstr2b", files={"file": (f"gstr2b_{month}.json", payload.encode(), "application/json")},
        headers=b.person(world, "AP"),
    )
    if again.status_code == 200 and not again.json().get("already_imported"):
        out.find("high", "the same file twice was taken as a new comparison")
    _ = defaultdict
    return out
