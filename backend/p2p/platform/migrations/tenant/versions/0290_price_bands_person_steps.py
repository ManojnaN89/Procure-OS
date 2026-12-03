"""Price variance bands by percentage, and Autopilot steps a company keeps with a person.

`approval_rule.max_pct`: a band may also cap the variance as a percentage of the order value (null: no cap). Above the
cap the band does not decide it: the variance cannot be accepted on the invoice (amend the order or ask the supplier).
`autopilot_policy_version.person_actions`: steps in a local stage that the published policy keeps with a person.
"""

from alembic import op

revision = "0290"
down_revision = "0289"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "alter table approval_rule add column max_pct numeric(7,4) "
        "check (max_pct is null or (max_pct > 0 and max_pct <= 100))"
    )
    op.execute("alter table autopilot_policy_version add column person_actions text[] not null default '{}'")


def downgrade() -> None:
    op.execute("alter table autopilot_policy_version drop column person_actions")
    op.execute("alter table approval_rule drop column max_pct")
