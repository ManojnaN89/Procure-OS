"""E210: one legal entity per company, and every document it issues or receives carries it.

Independence: the oracle is the dataset's `master/company.csv` (the company's legal name, PAN, currency and year start)
and the platform's own document rows, read with plain SQL. Given two companies built from the same dataset --

* **the flow company**: a purchase request, its approval and a quotation request made by the platform's services, then
  the order made from the awarded quotes;
* **the history company**: the dataset's own orders, receipts and invoices replayed in the order they happened, then a
  payment run over what is due --

then each company has exactly one legal entity, it is the company's own name and PAN, and every row of `request`,
`rfq`, `po`, `invoice` and `payment` in it carries that entity's code. Neither path names the entity, so a document that
carries it got it from the database. A second legal entity is refused (Phase 1 has one, Q1).

Two companies rather than one because the platform numbers this year's orders from 00001, the same series the replayed
history uses; the point of the eval is the entity key, not the numbering.
"""

from datetime import timedelta

import lib
import org_flow
from lib import D, Outcome
from sqlalchemy import text

ID = "E210"
TITLE = "One legal entity per company, and every request, RFQ, order, invoice and payment names it"
REQUIREMENT = (
    "Plan §1.2 row 3 / Q1: one legal entity per company in Phase 1, the key every document carries "
    "(request, RFQ, purchase order, invoice, payment)"
)
PREFIX = "e210"
FLOW_TABLES = ("request", "rfq", "po")
HISTORY_TABLES = ("po", "invoice", "payment")


def run(ctx: object) -> Outcome:
    out = Outcome(True)
    why = org_flow.missing_masters()
    if why:
        return org_flow.skip(out, why)
    import pipeline
    from replay import replay

    from p2p.invoices import payment
    from p2p.platform import proposals

    (company,) = lib.rows("master", "company")
    flow = org_flow.build(PREFIX + "f")
    history = org_flow.build(PREFIX + "h")
    try:
        # ---- the platform's own flow: a request, its approval, a quotation request, an order ----------
        pipeline.run_pipeline(flow)
        flow.db.commit()
        flow_counts = _check_documents(out, flow.db, FLOW_TABLES, company)

        # ---- the client's history: orders, receipts, invoices, and a payment run ---------------------
        replay(history, release_blocked=True, goods_only=True)
        history.db.commit()
        last_due = history.db.execute(text("select max(due_date) from invoice where status = 'approved'")).scalar()
        run_no = payment.propose_run(history.db, last_due + timedelta(days=1), history.logins["Finance"], window_days=0)
        proposal_id = history.db.execute(
            text("select proposal_id from payment_run where no = :n"), {"n": run_no}
        ).scalar_one()
        proposals.approve(history.db, int(proposal_id), history.logins["Approver"])
        history.db.commit()
        history_counts = _check_documents(out, history.db, HISTORY_TABLES, company)

        # ---- a second entity is refused ----------------------------------------------------------------
        refused = False
        try:
            flow.db.execute(text("insert into legal_entity (code, legal_name) values ('SECOND', 'A Second Company')"))
            flow.db.commit()
        except Exception as exc:  # noqa: BLE001 - a refusal is the expected answer
            refused = "unique" in str(exc).lower() or "duplicate" in str(exc).lower()
            flow.db.rollback()
        org_flow.check(out, refused, "a second legal entity was accepted; Phase 1 has one per company")

        ordered = D(history.db.execute(text("select coalesce(sum(total), 0) from po")).scalar_one())
        org_flow.check(out, ordered > 0, "no order of the replayed history carries a value")

        out.metrics["company"] = company["code"]
        out.metrics["flow documents"] = flow_counts
        out.metrics["history documents"] = history_counts
        out.metrics["replayed orders value"] = str(ordered)
        out.notes.append(
            "The flow company's documents come from the platform's own services (`pipeline.run_pipeline`); the history "
            "company's from replaying the dataset's orders, receipts and invoices the way the invoice evals do, plus the "
            "platform's own payment run. No writer names the legal entity, so a document that carries it got it from the "
            "database. Two companies because both paths number orders from 00001 of this year."
        )
    finally:
        org_flow.close(flow)
        org_flow.close(history)
    return out


def _check_documents(out: Outcome, db: object, tables: tuple[str, ...], company: dict[str, str]) -> dict[str, int]:
    """Exactly one entity, the company's own, and every row of these tables carrying it."""
    entities = db.execute(  # type: ignore[attr-defined]
        text("select code, legal_name, pan, currency, fy_start_month from legal_entity")
    ).all()
    org_flow.check(out, len(entities) == 1, f"there are {len(entities)} legal entities, Phase 1 has one")
    if not entities:
        out.find("high", "the company has no legal entity at all")
        return {}
    code, legal_name, pan, currency, fy_start_month = entities[0]
    org_flow.check(out, str(code) == company["code"], f"the entity is {code}, the company is {company['code']}")
    org_flow.check(
        out,
        (str(legal_name), str(pan)) == (company["legal_name"], company["pan"]),
        f"the entity is '{legal_name}' PAN {pan}, the dataset's company is "
        f"'{company['legal_name']}' PAN {company['pan']}",
    )
    org_flow.check(
        out,
        (str(currency), int(fy_start_month)) == (company["currency"], int(company["fy_start_month"])),
        f"the entity's money is {currency} and its year starts in {fy_start_month}",
    )
    counts, missing = {}, {}
    for table in tables:
        total = int(db.execute(text(f"select count(*) from {table}")).scalar_one())  # noqa: S608 - fixed names
        wrong = [
            str(r[0])
            for r in db.execute(
                text(f"select no from {table} where legal_entity_code is distinct from :e"),  # noqa: S608
                {"e": code},
            )
        ]
        counts[table] = total
        if wrong:
            missing[table] = wrong[:5]
        org_flow.check(out, total > 0, f"the flow made no {table} to check")
    org_flow.check(out, not missing, f"documents without the company's entity: {missing}")
    return counts
