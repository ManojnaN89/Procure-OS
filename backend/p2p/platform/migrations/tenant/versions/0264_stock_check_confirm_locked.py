"""Confirming a stock check is one of the decisions a person always makes (G12, Phase 1)

Revision ID: 0264
Revises: 0263

0244 put `stock_check.confirm` in the autonomy gate at `propose` and said an administrator could switch it later; CP1's
E22 holds the other rule (5/8): a decision a person always makes cannot be opened from the screen, by proposing a change
or by editing the table. It joins `autonomy.LOCKED`, so the row goes back to `propose` and stays there.
"""

from alembic import op

revision = "0264"
down_revision = "0263"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("update autonomy_setting set level = 'propose' where decision_type = 'stock_check.confirm'")


def downgrade() -> None:
    pass  # nothing to undo: the level it had before is not a rule the platform keeps
