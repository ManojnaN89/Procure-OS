"""Consolidate the need-check receiving buffer into the company setting."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.platform import audit, settings

revision = "0282"
down_revision = "0280"
branch_labels = None
depends_on = None

KEY = "receiving_buffer_days"
ACTION = "setup.receiving_buffer_migrated"
REASON = "Use the company receiving buffer for all need checks"


def upgrade() -> None:
    with Session(bind=op.get_bind()) as db:
        versions = [
            dict(row)
            for row in db.execute(
                sa.text(
                    "select revision, effective_from, created_at, receiving_buffer_days as days "
                    "from need_check_policy_version order by effective_from, revision"
                )
            ).mappings()
        ]
        today = business_today()
        old = settings.value(db, KEY, "0")
        value = old
        last_setting_change = db.execute(
            sa.text("select max(at) from setup_change where area = 'policy' and key = :key"), {"key": KEY}
        ).scalar()
        for previous, current in zip(versions, versions[1:], strict=False):
            if current["effective_from"] > today:
                break
            if current["days"] != previous["days"] and (
                last_setting_change is None or current["created_at"] > last_setting_change
            ):
                value = str(current["days"])
        legacy = db.execute(sa.text("delete from org_setting where key = :key returning value"), {"key": KEY}).first()
        if legacy or value != old:
            db.execute(
                sa.text(
                    "insert into app_setting (key, value) values (:key, :value) "
                    "on conflict (key) do update set value = excluded.value, updated_at = now()"
                ),
                {"key": KEY, "value": value},
            )
        if value != old:
            db.execute(
                sa.text(
                    "insert into setup_change (by_user, area, key, old_value, new_value, reason) "
                    "values ('system', 'policy', :key, jsonb_build_object('value', cast(:old as text)), "
                    "jsonb_build_object('value', cast(:value as text)), :reason)"
                ),
                {"key": KEY, "old": old, "value": value, "reason": REASON},
            )
        if legacy or len(versions) > 1:
            audit.record(
                db, audit.SYSTEM, ACTION, "policy", KEY,
                before={"value": old, "need_check_versions": versions}, after={"value": value},
                reason=REASON,
            )  # fmt: skip
    op.drop_column("need_check_policy_version", KEY)


def downgrade() -> None:
    op.add_column("need_check_policy_version", sa.Column(KEY, sa.Integer(), nullable=True))
    op.execute(
        """
        update need_check_policy_version
        set receiving_buffer_days = coalesce((select value::integer from app_setting
                                               where key = 'receiving_buffer_days'), 0)
        """
    )
    op.execute(
        """
        update need_check_policy_version as policy
        set receiving_buffer_days = (legacy->>'days')::integer
        from (select before from audit_event where action = 'setup.receiving_buffer_migrated'
              order by id desc limit 1) as migration
        cross join lateral jsonb_array_elements(migration.before->'need_check_versions') as legacy
        where policy.revision = (legacy->>'revision')::integer
        """
    )
    op.alter_column("need_check_policy_version", KEY, nullable=False)
    op.create_check_constraint(
        "need_check_policy_version_receiving_buffer_days_check", "need_check_policy_version", f"{KEY} >= 0"
    )
