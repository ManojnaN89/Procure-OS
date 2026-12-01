"""Track, reports and the supporting read-only views."""

from alembic import op

revision = "0284"
down_revision = "0283"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        insert into role_permission (role, action)
        select role, 'track.view' from (
            select role from role_permission union select role from user_role union
            select role from (values ('Requester'), ('Planner'), ('Store'), ('Quality'), ('Buyer'),
                                     ('Approver'), ('AP'), ('Finance'), ('Admin')) defaults(role)
        ) roles
        on conflict do nothing
    """)
    op.execute("""
        insert into role_permission (role, action)
        select distinct role, 'decision_records.view' from role_permission
        where action in ('request.approve', 'po.approve', 'invoice.approve', 'payment.approve')
        on conflict do nothing
    """)
    # Approval tiers share the Approver login role. The read service checks the person's tier and locations.
    op.execute("""
        insert into role_permission (role, action) values
        ('Approver', 'reports.view'), ('Approver', 'plant_operations.view'), ('Finance', 'commitments.view')
        on conflict do nothing
    """)


def downgrade() -> None:
    op.execute(
        "delete from role_permission where action in "
        "('track.view', 'reports.view', 'decision_records.view', 'plant_operations.view', 'commitments.view')"
    )
