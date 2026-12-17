"""Display labels: the company's own word for each thing the platform names

Revision ID: 0223
Revises: 0222
# chained by the integrator

A canonical term (supplier, purchase request, request for quotation, location, department, cost centre, store, ...) gets
a singular and a plural in the company's own words. One row per term, seeded with plain names, so every term resolves
even when a company changes none of them.

Screens and documents read a label through `platform/labels.py`; no rule, formula or decision ever reads one (the word
a company uses must not change what the platform does). The places a label may be read are asserted by a test.
"""

from alembic import op
from sqlalchemy import text

revision = "0223"
down_revision = "0222"
branch_labels = None
depends_on = None

# term, singular, plural, what it names
SEED = (
    ("legal_entity", "Legal entity", "Legal entities", "The company that issues and receives the documents"),
    ("org_unit", "Organisation unit", "Organisation units", "A node of the reporting tree"),
    ("location", "Location", "Locations", "A place: a plant, an office or a store"),
    ("plant", "Plant", "Plants", "A place that makes things"),
    ("office", "Office", "Offices", "A place that does not hold stock as its job"),
    ("store", "Store", "Stores", "A place, or part of one, that holds stock"),
    ("department", "Department", "Departments", "A set of people"),
    ("cost_centre", "Cost centre", "Cost centres", "A place x department that holds budget"),
    ("supplier", "Supplier", "Suppliers", "Who we buy from"),
    ("item", "Item", "Items", "What we buy"),
    ("request", "Purchase request", "Purchase requests", "What someone asks to buy"),
    ("rfq", "Request for quotation", "Requests for quotation", "Prices asked of suppliers"),
    ("purchase_order", "Purchase order", "Purchase orders", "What we committed to buy"),
    ("invoice", "Invoice", "Invoices", "What the supplier bills"),
    ("payment", "Payment", "Payments", "What we pay"),
)


def upgrade() -> None:
    op.execute(
        """
        create table display_label (
            term text primary key,
            singular text not null,
            plural text not null,
            note text,
            updated_by text,
            updated_at timestamptz,
            check (btrim(singular) <> '' and btrim(plural) <> '')
        )
        """
    )
    for term, singular, plural, note in SEED:
        op.get_bind().execute(
            text("insert into display_label (term, singular, plural, note) values (:t, :s, :p, :n)"),
            {"t": term, "s": singular, "p": plural, "n": note},
        )


def downgrade() -> None:
    op.execute("drop table display_label")
