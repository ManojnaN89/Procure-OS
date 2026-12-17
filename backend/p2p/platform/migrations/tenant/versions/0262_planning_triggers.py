"""Planning triggers and the monitoring items (WP11, tasks 11.2 and 11.3)

The four planning signals start automatic (they only tell a person; nothing is bought or reserved by them) and an
administrator can set `planning.trigger` to off, or the kill switch stops them. The thresholds are company settings: how
long a stock check may wait for the store, a draft for its owner, how far back a plan change is still news, and how long
a plan signal may wait for the planner before its task escalates.

Revision ID: 0262
Revises: 0217
"""

from alembic import op

revision = "0262"
down_revision = "0260"  # chained after WP10's po_source_stage
branch_labels = None
depends_on = None

DECISION = "planning.trigger"
SETTINGS = [
    ("stock_check_due_days", "1"),
    ("draft_age_days", "2"),
    ("plan_change_days", "2"),
    ("planning_signal_days", "1"),
]


def upgrade() -> None:
    op.execute(
        f"insert into autonomy_setting (decision_type, level) values ('{DECISION}', 'auto') "  # noqa: S608 - fixed values
        "on conflict (decision_type) do nothing"
    )
    for key, value in SETTINGS:
        op.execute(f"insert into app_setting (key, value) values ('{key}', '{value}') on conflict do nothing")  # noqa: S608


def downgrade() -> None:
    for key, _ in SETTINGS:
        op.execute(f"delete from app_setting where key = '{key}'")  # noqa: S608
    op.execute(f"delete from autonomy_setting where decision_type = '{DECISION}'")  # noqa: S608
