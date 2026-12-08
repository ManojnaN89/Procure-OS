"""Supplier bank-detail changes waiting for Finance: one read of every pending change with the account in force, who
asked, and whether the call-back to the number on file has been recorded. Read only; verifying and rejecting are in
`masters/suppliers.py`."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.masters.suppliers import mask


def pending(db: Session) -> list[dict[str, Any]]:
    """Pending changes, oldest first. The old account is the one in force now (None for a supplier with none)."""
    out: list[dict[str, Any]] = []
    for r in db.execute(
        text(
            """
            select c.id, c.supplier_code, coalesce(s.trade_name, s.legal_name) as supplier, c.account_no, c.ifsc,
                   c.channel, c.submitted_by, c.submitted_at, c.evidence_document_id,
                   (select a.account_no from supplier_bank_account a where a.supplier_code = c.supplier_code
                      and a.verified order by a.verified_on desc nulls last, a.id desc limit 1) as old_account,
                   (select e.at from audit_event e where e.entity = 'supplier_bank_candidate'
                      and e.entity_id = c.id::text and e.action = 'supplier.bank_callback'
                      order by e.id desc limit 1) as callback_at,
                   case when c.channel = 'portal' then null else
                     (select u.display_name from user_profile u where u.user_id::text = c.submitted_by) end as person
            from supplier_bank_candidate c join supplier s on s.code = c.supplier_code
            where c.status = 'pending' order by c.submitted_at, c.id
            """
        )
    ).mappings():
        out.append(
            {
                "key": f"{r['supplier_code']}:{r['id']}", "candidate_id": int(r["id"]),
                "supplier_code": r["supplier_code"], "supplier": r["supplier"],
                "old_account": mask(r["old_account"]) if r["old_account"] else None,
                "new_account": mask(r["account_no"]), "ifsc": r["ifsc"],
                "requested_by": r["person"] or ("The supplier" if r["channel"] == "portal" else "Staff"),
                "channel": r["channel"], "submitted_at": r["submitted_at"], "evidence_id": r["evidence_document_id"],
                "callback_at": r["callback_at"],
            }
        )  # fmt: skip
    return out
