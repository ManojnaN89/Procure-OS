"""The permission to move purchase work between buyers.

`team.reassign` lets the Purchase Manager give a purchase order or quotation request to another buyer, and give a
savings opportunity to a buyer as a task. It is for the Manager role only: an approval tier that shares the Approver
login role (a department head, a plant head) does not get it. A company whose purchase manager holds another role gives
the permission to that role in Roles and permissions.
"""

from alembic import op

revision = "0296"
down_revision = "0295"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("insert into role_permission (role, action) values ('Manager', 'team.reassign') on conflict do nothing")


def downgrade() -> None:
    op.execute("delete from role_permission where action = 'team.reassign'")
