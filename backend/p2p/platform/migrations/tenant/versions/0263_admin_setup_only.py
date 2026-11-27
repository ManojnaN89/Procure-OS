"""Admin holds setup work only: the ERP's demand import, the plan and the ERP link stop being Admin's

Revision ID: 0263
Revises: 0262

0051 already took the demand import off Admin ("Admin does setup only"); 0210, 0214 and 0215 gave Admin business
permissions again, which the roles page refuses (`platform/setup_api._role_permission`: Admin cannot take part in the
purchase flow). The store already has the demand import and the planner already runs MRP, so only the ERP connection is
left: setting the link up is setup work, so it becomes an `admin.` permission that the Admin role alone holds.
"""

from alembic import op

revision = "0263"
down_revision = "0262"
branch_labels = None
depends_on = None

BUSINESS = ("demand.import", "mrp.run", "mrp.release")


def upgrade() -> None:
    op.execute(
        "delete from role_permission where role = 'Admin' and action in ('demand.import', 'mrp.run', 'mrp.release')"
    )
    op.execute("delete from role_permission where action = 'erp.manage'")  # the permission is gone: it is `admin.erp`
    op.execute("insert into role_permission (role, action) values ('Admin', 'admin.erp') on conflict do nothing")


def downgrade() -> None:
    op.execute("delete from role_permission where action = 'admin.erp'")
    for action in BUSINESS:
        op.execute(
            f"insert into role_permission (role, action) values ('Admin', '{action}') on conflict do nothing"  # noqa: S608
        )
    op.execute("insert into role_permission (role, action) values ('Admin', 'erp.manage') on conflict do nothing")
