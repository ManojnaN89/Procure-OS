"""E213: a company's own words reach every screen and document, and change no figure or decision.

Independence: the oracle is the company's own record of what it decided to buy and who must approve it, read with plain
SQL before and after the renaming. Given a company that has been through the flow (a request, its approval chain, an
order), when its administrator renames a location, a purchase request and a purchase order -- then:

* the labels API and the label function return the company's words, singular and plural;
* the order document carries the new words in its title;
* every figure is the same as before (the request's value, the order's total, its tax) and the approval chain is the
  same, person for person: a label is presentation and nothing else reads it;
* the stored kind of a place is still the semantic one ('plant'), not the company's word -- so the enum is not
  overloaded as a label.
"""

import org_flow
from lib import D, Outcome
from sqlalchemy import text

ID = "E213"
TITLE = "The company's own words reach the screens and the document, and no figure or approval moves"
REQUIREMENT = (
    "Plan §1.3 row 2: a company-specific display label (Plant / Branch / Office) with one label function for the "
    "screens and the documents; the stored kind stays a semantic enum, and no rule reads a label"
)
PREFIX = "e213"
RENAMES = {
    "location": ("Branch", "Branches"),
    "request": ("Requisition", "Requisitions"),
    "purchase_order": ("Supply order", "Supply orders"),
}


def run(ctx: object) -> Outcome:
    out = Outcome(True)
    why = org_flow.missing_masters()
    if why:
        return org_flow.skip(out, why)
    import pipeline
    from fastapi.testclient import TestClient

    from p2p.main import app
    from p2p.orders import document
    from p2p.platform import labels
    from p2p.platform.tokens import create_access_token

    world = org_flow.build(PREFIX)
    db = world.db
    try:
        pipeline.run_pipeline(world)
        db.commit()
        request_no = db.execute(text("select no from request order by no limit 1")).scalar()
        po_no = db.execute(
            text("select no from po where status not in ('draft', 'cancelled') order by no limit 1")
        ).scalar()
        if request_no is None or po_no is None:
            out.find("high", "the flow left no request or no order to compare")
            return out

        # ---- what the company decided, before any word changes ---------------------------------------
        before = _figures(db, request_no, po_no)
        org_flow.check(out, bool(before["routes"]), "the request took no buying route to compare")

        # ---- the administrator renames three things ---------------------------------------------------
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {create_access_token(world.logins['Admin'], world.slug, 'Admin')}"}
        for term, (singular, plural) in RENAMES.items():
            answer = client.put(
                f"/api/labels/{term}",
                json={"singular": singular, "plural": plural, "reason": "E213: the company's own words"},
                headers=headers,
            )
            org_flow.check(out, answer.status_code == 200, f"renaming {term} was refused: {answer.text}")

        # ---- the words reach every reader ------------------------------------------------------------
        served = client.get("/api/labels", headers=headers).json()["labels"]
        for term, (singular, plural) in RENAMES.items():
            org_flow.check(
                out,
                served.get(term) == {"singular": singular, "plural": plural},
                f"the labels API says {served.get(term)} for {term}",
            )
            org_flow.check(
                out,
                (labels.label(db, term), labels.label(db, term, count=3)) == (singular, plural),
                f"the label function says {labels.label(db, term)} for {term}",
            )

        text_of_document = _pdf_text(document.order_document(db, po_no))
        org_flow.check(
            out,
            f"SUPPLY ORDER {po_no}" in text_of_document,
            f"the order document does not carry the company's word: {text_of_document[:120]!r}",
        )

        # ---- and no figure or decision moved ----------------------------------------------------------
        after = _figures(db, request_no, po_no)
        org_flow.check(out, after == before, f"the renaming moved a figure: {before} became {after}")

        # ---- the kind of a place stays the semantic one -----------------------------------------------
        places = client.get("/api/masters/locations", headers=headers).json()
        kinds = {place["code"]: place["type"] for place in places}
        org_flow.check(
            out,
            all(kind in ("plant", "office", "store") for kind in kinds.values()),
            f"a place's kind is no longer the enum: {kinds}",
        )
        org_flow.check(
            out,
            labels.location_kind_label(db, "plant") == "Plant",  # the kind's own word, not the place's
            "the word for a plant followed the word for a place; the two terms are separate",
        )

        out.metrics["renamed"] = ", ".join(RENAMES)
        out.metrics["request value"] = before["request_value"]
        out.metrics["order total"] = before["order_total"]
        out.metrics["order rule"] = before["rule"]
        out.metrics["routes"] = "; ".join(f"{r[0]} {r[1]} {r[2]}" for r in before["routes"])  # type: ignore[union-attr]
        out.notes.append(
            "The figures compared are the request's lines, value and state, the buying route taken for each of its lines, "
            "and the order's money, supplier, approving rule and state. They are read with SQL, not through the services."
        )
    finally:
        org_flow.close(world)
    return out


def _figures(db: object, request_no: str, po_no: str) -> dict[str, object]:
    """What the company decided: the request's money and state, the route taken, and the order it became."""
    line = db.execute(  # type: ignore[attr-defined]
        text("select count(*), coalesce(sum(qty * coalesce(est_price, 0)), 0) from request_line where request_no = :r"),
        {"r": request_no},
    ).one()
    state = str(
        db.execute(  # type: ignore[attr-defined]
            text("select status from request where no = :r"), {"r": request_no}
        ).scalar_one()
    )
    route = sorted(
        (int(r[0]), str(r[1]), str(r[2] or ""), str(D(r[3])))
        for r in db.execute(  # type: ignore[attr-defined]
            text(
                "select line_no, method, coalesce(supplier_code, ''), coalesce(price, 0) "
                "from sourcing_decision where request_no = :r"
            ),
            {"r": request_no},
        )
    )
    po = db.execute(  # type: ignore[attr-defined]
        text(
            "select taxable, cgst, sgst, igst, total, supplier_code, status, coalesce(rule_code, ''), "
            "coalesce(rule_version, 0), approval_round from po where no = :p"
        ),
        {"p": po_no},
    ).one()
    return {
        "lines": int(line[0]),
        "request_value": str(D(line[1])),
        "request_state": state,
        "routes": route,
        "taxable": str(D(po[0])),
        "cgst": str(D(po[1])),
        "sgst": str(D(po[2])),
        "igst": str(D(po[3])),
        "order_total": str(D(po[4])),
        "supplier": str(po[5]),
        "order_state": str(po[6]),
        "rule": f"{po[7]} v{po[8]}",
        "approval_round": int(po[9]),
    }


def _pdf_text(data: bytes) -> str:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        return "\n".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))
    finally:
        pdf.close()
