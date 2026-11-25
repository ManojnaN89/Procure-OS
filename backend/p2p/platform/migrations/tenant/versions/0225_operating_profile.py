"""The company's operating profile (WP2): manufacturing planned in an ERP, manufacturing planned here, or services and
trading. It decides which setup areas a company must finish before go-live (`platform/profiles.py`).

Revision ID: 0225
Revises: 0217
"""

from alembic import op

revision = "0225"
down_revision = "0217"  # chained by the integrator
branch_labels = None
depends_on = None

PROFILES = ("manufacturing_erp", "manufacturing_standalone", "services_trading")


def upgrade() -> None:
    # a company made before profiles existed planned its own production without an ERP: the safest of the three defaults
    op.execute("alter table company add column operating_profile text not null default 'manufacturing_standalone'")
    allowed = ", ".join(f"'{p}'" for p in PROFILES)
    op.execute(f"alter table company add constraint company_operating_profile check (operating_profile in ({allowed}))")


def downgrade() -> None:
    op.execute("alter table company drop constraint company_operating_profile")
    op.execute("alter table company drop column operating_profile")
