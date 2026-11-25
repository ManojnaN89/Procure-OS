"""The company's own word for each thing the platform names (WP1).

One row per canonical term in `display_label`: a singular and a plural. Screens and documents read a label here; a rule,
formula or decision never does, so the word a company uses cannot change what the platform does (asserted by
`tests/test_org_labels_lint.py` and eval E213).

    label(db, "location")                 -> "Location"
    label(db, "location", count=2)        -> "Locations"
    all_labels(db)["store"]["singular"]   -> the word this company uses for a store

A term with no row falls back to the seed, so a company that changes nothing still gets plain names everywhere.
"""

from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit, routing
from p2p.platform.permissions import require
from p2p.platform.sod import Actor

router = APIRouter(prefix="/api/labels", tags=["labels"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
SettingsAdmin = Annotated[routing.TenantContext, Depends(require("admin.settings"))]


@dataclass(frozen=True)
class Term:
    singular: str
    plural: str


# The canonical terms and the plain name each one has until the company says otherwise (migration 0223 seeds these).
SEED: dict[str, Term] = {
    "legal_entity": Term("Legal entity", "Legal entities"),
    "org_unit": Term("Organisation unit", "Organisation units"),
    "location": Term("Location", "Locations"),
    "plant": Term("Plant", "Plants"),
    "office": Term("Office", "Offices"),
    "store": Term("Store", "Stores"),
    "department": Term("Department", "Departments"),
    "cost_centre": Term("Cost centre", "Cost centres"),
    "supplier": Term("Supplier", "Suppliers"),
    "item": Term("Item", "Items"),
    "request": Term("Purchase request", "Purchase requests"),
    "rfq": Term("Request for quotation", "Requests for quotation"),
    "purchase_order": Term("Purchase order", "Purchase orders"),
    "invoice": Term("Invoice", "Invoices"),
    "payment": Term("Payment", "Payments"),
}

# The kinds a place has. A screen shows the company's word for the kind, never the stored value.
LOCATION_KINDS = ("plant", "office", "store", "location")


def all_labels(db: Session) -> dict[str, Term]:
    """Every term with the company's word for it; a term the table does not hold keeps its plain name."""
    found = {
        str(r[0]): Term(str(r[1]), str(r[2]))
        for r in db.execute(text("select term, singular, plural from display_label"))
    }
    return {**SEED, **found}


def label(db: Session, term: str, *, count: int | None = None) -> str:
    """The company's word for one thing, in the singular or (with a count of anything but one) the plural."""
    found = all_labels(db).get(term) or SEED.get(term)
    if found is None:
        raise KeyError(f"there is no term '{term}' to label")
    return found.plural if count is not None and count != 1 else found.singular


def location_kind_label(db: Session, kind: str | None) -> str:
    """The company's word for a place's kind. An untyped place reads as this company's word for a place."""
    return label(db, kind if kind in LOCATION_KINDS else "location")


class LabelChange(BaseModel):
    singular: str
    plural: str
    reason: str | None = None


@router.get("")
def read_labels(db: Db, ctx: Ctx) -> dict[str, Any]:
    """Every term in the company's words, for the screens and the documents to share."""
    return {
        "labels": {
            term: {"singular": item.singular, "plural": item.plural} for term, item in sorted(all_labels(db).items())
        },
        "location_kinds": list(LOCATION_KINDS),
    }


@router.put("/{term}")
def change_label(term: str, body: LabelChange, db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    """Rename one thing for this company. A label is presentation only: no rule reads it."""
    if term not in SEED:
        raise HTTPException(404, f"There is no term '{term}' to label.")
    singular, plural = body.singular.strip(), body.plural.strip()
    if not singular or not plural:
        raise HTTPException(422, "A label needs both its singular and its plural.")
    before = db.execute(text("select singular, plural from display_label where term = :t"), {"t": term}).first()
    db.execute(
        text(
            "insert into display_label (term, singular, plural, updated_by, updated_at) "
            "values (:t, :s, :p, :by, now()) "
            "on conflict (term) do update set singular = excluded.singular, plural = excluded.plural, "
            "updated_by = excluded.updated_by, updated_at = now()"
        ),
        {"t": term, "s": singular, "p": plural, "by": ctx.user_id},
    )
    audit.record(
        db,
        Actor("user", str(ctx.user_id)),
        "label.change",
        "display_label",
        term,
        before=dict(before._mapping) if before else None,
        after={"singular": singular, "plural": plural},
        reason=body.reason,
    )
    db.commit()
    return {"term": term, "singular": singular, "plural": plural}
