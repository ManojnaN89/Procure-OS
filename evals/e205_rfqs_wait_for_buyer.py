"""E205: an approved request leaves quotation requests waiting for the buyer, with every field the supplier must see.

Independence: the RFQ's own contents are expected from the company's records (which request lines are not on a contract),
not from the document code. The PDF bytes are rendered for each supplier and their text is read with `pypdfium2`; the
eval looks for the five things a supplier must be able to see: the RFQ number, the supplier's own name, the supplier's
GSTIN, every item code the RFQ asks for, and the reply-by date. The supplier's name and GSTIN come from
`master/supplier.csv`, the item codes from the RFQ's lines, the date from `rfq.due_date`.

Given the MRP plan released, its shortage confirmed and the request approved, when the buyer runs sourcing, then two
RFQs wait in `draft` (RAW from 9 lines, PKG from 1), the three contract lines are not asked for a quote, and every
supplier's copy carries the five fields.
"""

from typing import Any

import block7
import flow_mrp
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E205"
TITLE = "An approved request's RFQs wait for the buyer, and each supplier's PDF names the request, the supplier and the lines"
REQUIREMENT = (
    "ERP -> MRP -> request -> approval -> sourcing (D37, D42): RFQs in draft waiting for the buyer; each supplier's "
    "document carries the RFQ number, the supplier's name and GSTIN, every item code and the reply-by date"
)
PREFIX = "e205"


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
    from p2p.sourcing import rfq_document

    db = company.db
    expected = {
        r["item_code"]
        for r in flow_mrp.erp_rows("mrp_expected")
        if r["make_or_buy"] == "buy" and lib.D(r["net"]) > 0 and lib.D(r["planned_qty"]) > 0
    }
    # the lines with a contract price in force are bought on the contract, never asked for a quote
    contracts = {
        r["item_code"]
        for r in lib.rows("master", "price_record")
        if r.get("contract_code") and r["valid_from"] <= lib.TODAY.isoformat() <= (r.get("valid_to") or "9999-12-31")
        and (not r.get("region_code") or r["region_code"] == "MH")
    }
    categories = {r["code"]: r["category_code"] for r in lib.rows("master", "item")}

    # ---- the flow to an approved request ----------------------------------------------------------------------
    run = flow_mrp.run_mrp(company)
    released = flow_mrp.release(company, str(run["no"]))
    check = flow_mrp.proposed_check(company)
    confirmed = flow_mrp.confirm(company, int(check["id"]))
    request_no = str(confirmed["requests"][0])
    status = flow_mrp.submit_and_approve(company, request_no)
    flow_mrp.check(out, status == "approved", f"{request_no} is {status}, not approved")
    if status != "approved":
        return

    result = flow_mrp.source(company, request_no)

    # ---- the RFQs wait in draft -------------------------------------------------------------------------------
    rfqs = (
        db.execute(
            text("select no, status, category_code, due_date, request_no from rfq where request_no = :n order by no"),
            {"n": request_no},
        )
        .mappings()
        .all()
    )
    # each line takes its buying route (D37): only a line routed to quotation is asked for a quote (a contract line is
    # bought on the contract, a safe reorder from the supplier it came from); the route itself is E36's to check
    decisions = (
        db.execute(
            text(
                "select l.item_code, d.route, d.rfq_no from sourcing_decision d join request_line l "
                "on l.request_no = d.request_no and l.line_no = d.line_no where d.request_no = :n"
            ),
            {"n": request_no},
        )
        .mappings()
        .all()
    )
    expected_quotes = {str(d["item_code"]) for d in decisions if d["route"] == "rfq"}
    flow_mrp.check(out, expected <= {str(d["item_code"]) for d in decisions},
                   f"no route for {sorted(expected - {str(d['item_code']) for d in decisions})}")  # fmt: skip
    flow_mrp.check(out, bool(expected_quotes), "no line went to quotation, the RFQ cannot be looked at")
    groups = {categories[code] for code in expected_quotes}
    flow_mrp.check(out, len(rfqs) == len(groups),
                   f"sourcing made {len(rfqs)} RFQs for {request_no}, one per category of the quoted items ({sorted(groups)})")  # fmt: skip
    flow_mrp.check(
        out,
        {str(r["no"]) for r in rfqs} == {str(no) for no in result.rfqs},
        f"the service reports {result.rfqs}, the request's RFQs are {[r['no'] for r in rfqs]}",
    )
    asked: set[str] = set()
    for rfq in rfqs:
        no = str(rfq["no"])
        flow_mrp.check(out, str(rfq["status"]) == "draft", f"{no} is {rfq['status']}, not waiting in draft")
        suppliers = (
            db.execute(
                text("select supplier_code from rfq_supplier where rfq_no = :n order by supplier_code"), {"n": no}
            )
            .scalars()
            .all()
        )
        flow_mrp.check(out, len(suppliers) >= 1, f"{no} asks nobody")
        pending = int(
            db.execute(
                text(
                    "select count(*) from proposal where action = 'rfq.send' and status = 'pending' "
                    "and payload->>'rfq_no' = :n"
                ),
                {"n": no},
            ).scalar_one()
        )
        flow_mrp.check(out, pending == 1, f"{no} has {pending} waiting send proposals, the buyer must confirm one")

        item_by_line = {
            int(r[0]): str(r[1])
            for r in db.execute(text("select line_no, item_code from rfq_line where rfq_no = :n"), {"n": no})
        }
        item_codes = [item_by_line[n] for n in sorted(item_by_line)]
        asked |= set(item_codes)
        # a supplier's copy carries the lines it was asked for (rfq_supplier.line_nos), all of them when none is named
        own_lines = {
            str(r[0]): [int(n) for n in r[1]] if r[1] else sorted(item_by_line)
            for r in db.execute(text("select supplier_code, line_nos from rfq_supplier where rfq_no = :n"), {"n": no})
        }
        due = rfq["due_date"]
        people = {
            str(r[0]): (str(r[1]), str(r[2] or ""))
            for r in db.execute(
                text("select code, coalesce(trade_name, legal_name), gstin from supplier where code = any(:codes)"),
                {"codes": [str(s) for s in suppliers]},
            )
        }
        for supplier in suppliers:
            name, gstin = people[str(supplier)]
            data = rfq_document.rfq_document(db, no, str(supplier))
            text_ = block7.pdf_text(data)
            flow_mrp.check(out, data[:5] == b"%PDF-", f"{no} {supplier}: the copy is not a PDF")
            missing = [
                what
                for what, ok in (
                    ("RFQ number", no in text_),
                    ("supplier name", name in text_),
                    ("GSTIN", bool(gstin) and gstin in text_),
                    ("reply-by date", f"{due:%d %b %Y}" in text_),
                    *[(f"item {item_by_line[n]}", item_by_line[n] in text_) for n in own_lines[str(supplier)]],
                )
                if not ok
            ]
            flow_mrp.check(out, not missing, f"{no} {supplier}'s document is missing: {', '.join(missing)}")

    flow_mrp.check(
        out,
        asked == expected_quotes,
        f"the RFQs ask for {sorted(asked)}, the lines routed to quotation are {sorted(expected_quotes)}",
    )
    flow_mrp.check(
        out,
        not (asked & contracts),
        f"the contract items {sorted(asked & contracts)} were asked for a quote",
    )

    out.metrics = {
        "request": request_no,
        "rfqs": len(rfqs),
        "suppliers asked": sum(
            int(db.execute(text("select count(*) from rfq_supplier where rfq_no = :n"), {"n": str(r["no"])}).scalar_one())
            for r in rfqs
        ),
        "items quoted": len(asked),
        "contract items not quoted": sorted(contracts & expected),
    }
    out.notes.append(
        "The two RFQs are the RAW and PKG categories: the two groups the short lines fall into. RM-01, RM-03 and RM-05 "
        "are on CNT-0001 and are therefore not in either RFQ."
    )
