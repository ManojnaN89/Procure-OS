"""E155: one live invoice per duplicate key, and one per IRN (block 10 D1, D2, D3; D5 is the migration's own recompute).

The key is FR33's: upper case, every non-alphanumeric character dropped, leading zeros dropped from each run of digits.
`SNL/2627/0458` and `snl 2627 458` are the same document, a number dated in another financial year is not, and a credit
note is another type. Two entries of one number at the same moment must leave one live invoice, never two; the same IRN
under another number is a copy too.

Mutations this eval must catch: `INV-001` and `INV-1` treated as different keys; a check without a lock, so two entries at
once are both live.
"""

import re
import threading
from datetime import date

from typing import Any

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E155"
TITLE = "One live invoice per normalised number and per IRN, even when two are entered at once"
REQUIREMENT = (
    "Block 10 (3.3, FR33, 10.6): the key drops separators and leading zeros and keeps letters; a twin is same supplier, "
    "financial year, type, key or the same IRN; a copy is cancelled with its original named; never two live, even racing"
)


def key_of(number: str) -> str:
    """FR33's key: separators dropped, letters kept, leading zeros dropped from each run of digits (a run of zeros keeps 0)."""
    out = []
    for token in re.split(r"[^A-Za-z0-9]+", number.upper()):
        for run in re.findall(r"\d+|[A-Z]+", token):
            out.append((run.lstrip("0") or "0") if run.isdigit() else run)
    return "".join(out)


def run(ctx) -> Outcome:
    out = Outcome(True)
    out.metrics["keys by the spec's rule"] = {
        "PIS/2425/0036": key_of("PIS/2425/0036"),
        "INV-001": key_of("INV-001"),
        "INV-000": key_of("INV-000"),
    }
    if key_of("PIS/2425/0036") != "PIS242536" or key_of("INV-001") != "INV1" or key_of("INV-000") != "INV0":
        out.find("high", "this eval's own normaliser does not give the spec's keys")
        return out
    if not b.interface(out, "POST /api/invoices", "GET /api/invoices"):
        return out
    out.notes.append("mutation it must catch: leading zeros kept, so INV-001 and INV-1 are two documents")
    out.notes.append("mutation it must catch: the twin check and the insert without a lock")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e155")
    db = world.db
    if not b.columns_present(out, db, "invoice", "dedupe_key", "duplicate_of"):
        return out
    if not b.block10_data(out, world):
        return out
    client = TestClient(app)
    copy = b.upload(client, world, "bill.pdf")

    def bill(number: str, *, on: str = "2026-11-23", type_: str = "invoice", irn: str | None = None,
             supplier_code: str = "SUP-010", ref: str | None = None) -> Any:
        b.at(b.day(on))  # an invoice cannot be dated after the business day
        body: dict = {
            "kind": "non_po", "supplier_code": supplier_code, "number": number, "date": on,
            "category_code": "UTL", "cost_centre_code": "CC-ADM", "documents": [{"id": copy, "kind": "copy"}],
            "lines": [{"description": "internet", "qty": "1", "unit_price": "15000.00", "gst_rate": "18"}],
        }
        if type_ != "invoice":
            body["type"] = type_
            # a credit or debit note names the invoice it corrects and carries its own tax, with an empty line list
            body["lines"] = []
            body["taxable"] = "1000.00"
            body["cgst"] = "90.00"
            body["sgst"] = "90.00"
            if ref:
                body["ref_invoice_no"] = ref
        elif irn or b.irn_for(supplier_code, number, on):
            body["irn"] = irn or b.irn_for(supplier_code, number, on)
        return client.post("/api/invoices", json=body, headers=b.person(world, "AP"))

    def number_of(resp: Any) -> str | None:
        body = resp.json() if resp.status_code in (200, 201) else {}
        no = body.get("invoice")
        return no.get("no") if isinstance(no, dict) else no

    first = bill("SNL/2627/0458")
    if first.status_code not in (200, 201):
        out.find("high", f"the first bill was refused: {first.status_code} {first.text[:200]}")
        return out
    original = number_of(first)
    stored = b.one(world, "select dedupe_key from invoice where no = :n", n=original)
    if stored != key_of("SNL/2627/0458"):
        out.find("high", f"the stored key is {stored}; {key_of('SNL/2627/0458')} is due")

    for variant, label in (("SNL/2627/458", "the same number without the leading zero"),
                           ("snl 2627 0458", "the same number written differently")):
        resp = bill(variant)
        if resp.status_code not in (200, 201):
            out.find("high", f"{label} answered {resp.status_code}: {resp.text[:160]}")
            continue
        db.expire_all()
        no = number_of(resp)
        status, twin = b.all_rows(world, "select status, duplicate_of from invoice where no = :n", n=no)[0]
        if (status, twin) != ("cancelled", original):
            out.find("high", f"{label} is {status} and names {twin}; a cancelled copy of {original} is due")

    later = bill("SNL/2627/0458", on="2027-04-05")
    if later.status_code in (200, 201):
        status = b.one(world, "select status from invoice where no = :n", n=number_of(later))
        if status == "cancelled":
            out.find("high", "the same number in another financial year was taken for a copy")
    else:
        out.find("high", f"the same number in another financial year was refused: {later.status_code} {later.text[:160]}")
    note = bill("SNL/2627/0458", type_="credit_note", ref=original)
    if note.status_code in (200, 201):
        if b.one(world, "select status from invoice where no = :n", n=number_of(note)) == "cancelled":
            out.find("high", "a credit note with the same number was taken for a copy of the invoice")
    else:
        out.find("high", f"a credit note with the same number was refused: {note.status_code} {note.text[:160]}")

    # the IRN twin
    irn = "a" * 64
    with_irn = bill("SNL/IRN/1", irn=irn)
    other_irn = bill("SNL/IRN/2", irn=irn.upper())
    if with_irn.status_code in (200, 201) and other_irn.status_code in (200, 201):
        db.expire_all()
        status, twin = b.all_rows(
            world, "select status, duplicate_of from invoice where no = :n", n=number_of(other_irn)
        )[0]
        if (status, twin) != ("cancelled", number_of(with_irn)):
            out.find("high", f"the same IRN under another number is {status} / {twin}; a cancelled copy is due")

    # ---- D2: two entries at once ----
    def race(number: str) -> list[tuple[int, str]]:
        answers: list[tuple[int, str]] = []
        b.at(date(2026, 11, 24))

        def go(tag: str) -> None:
            with TestClient(app) as own:
                resp = own.post(
                    "/api/invoices",
                    json={
                        "kind": "non_po", "supplier_code": "SUP-010", "number": number,
                        "date": "2026-11-24", "category_code": "UTL", "cost_centre_code": "CC-ADM",
                        "documents": [{"id": copy, "kind": "copy"}],
                        "lines": [{"description": "internet", "qty": "1", "unit_price": "1000.00", "gst_rate": "18"}],
                    },
                    headers=b.person(world, "AP"),
                )
                answers.append((resp.status_code, resp.text[:120]))

        threads = [threading.Thread(target=go, args=(str(i),)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return answers

    rounds = 2 if ctx.quick else 4
    for n in range(rounds):
        number = f"SNL/RACE/{n}"
        answers = race(number)
        live = int(
            b.one(
                world,
                "select count(*) from invoice where dedupe_key = :k and status <> 'cancelled'",
                k=key_of(number),
            )
        )
        if live > 1:
            out.find("high", f"two entries of {number} at once left {live} live invoices: {answers}")
            break
        if live == 0 and all(code >= 500 for code, _ in answers):
            out.find("medium", f"every entry of {number} failed ({answers})")
    out.metrics["parallel pairs run"] = rounds
    return out
