"""Negotiation rounds: the age after which the last price paid is flagged, and a supplier's change of terms in a revise

A revise that changes delivery or payment days is held on its counter-offer (`proposed_terms`: the prices and terms) until
the buyer decides (`terms_decision` accepted or rejected, who, when, why); nothing enters the comparison before that.

Revision ID: 0309
Revises: 0307
"""

from alembic import op

revision = "0309"
down_revision = "0307"  # 0308 is another lane's: at the merge this is rechained to it
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table rfq_counter_offer
            add column proposed_terms jsonb,
            add column terms_decision text check (terms_decision in ('accepted', 'rejected')),
            add column terms_decided_by text,
            add column terms_decided_at timestamptz,
            add column terms_decision_note text
        """
    )
    op.execute(
        "insert into org_setting (key, value) values ('negotiation_last_paid_max_days', '90') on conflict do nothing"
    )


def downgrade() -> None:
    op.execute(
        """
        alter table rfq_counter_offer drop column terms_decision_note, drop column terms_decided_at,
            drop column terms_decided_by, drop column terms_decision, drop column proposed_terms
        """
    )
    op.execute("delete from org_setting where key = 'negotiation_last_paid_max_days'")
