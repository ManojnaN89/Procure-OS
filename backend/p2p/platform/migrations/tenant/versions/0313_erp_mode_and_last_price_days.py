"""One switch for how the company runs (an ERP or standalone), and one setting for how long a last price paid counts

1. The operating profile gets a fourth value: `manufacturing_erp_orders`, an ERP that sends production orders which this
   platform nets through the bills (MRP runs here). `manufacturing_erp` stays the ERP that plans MRP itself.
2. `cost_recipe_aged_days` and `negotiation_last_paid_max_days` were the same question twice (how many days a last price
   paid counts). They become `last_price_paid_days`: the value of the negotiation setting when the two differ.
3. `master.edit` (the Planner): add and change items and bills of material where no ERP owns them.

Revision ID: 0313
Revises: 0312

# chained by the integrator
"""

from alembic import op

revision = "0313"
down_revision = "0312"
branch_labels = None
depends_on = None

OLD = ("manufacturing_erp", "manufacturing_standalone", "services_trading")
NEW = ("manufacturing_erp_orders", *OLD)


def _allow(profiles: tuple[str, ...]) -> None:
    op.execute("alter table company drop constraint company_operating_profile")
    allowed = ", ".join(f"'{p}'" for p in profiles)
    op.execute(f"alter table company add constraint company_operating_profile check (operating_profile in ({allowed}))")


def upgrade() -> None:
    _allow(NEW)
    # the Planner of a company with no ERP adds and changes items and bills of materials (by file)
    op.execute("insert into role_permission (role, action) values ('Planner', 'master.edit') on conflict do nothing")
    op.execute(
        """
        insert into org_setting (key, value)
        select 'last_price_paid_days', coalesce(
            (select value from org_setting where key = 'negotiation_last_paid_max_days'),
            (select value from org_setting where key = 'cost_recipe_aged_days'),
            '90')
        on conflict (key) do nothing
        """
    )
    op.execute("delete from org_setting where key in ('negotiation_last_paid_max_days', 'cost_recipe_aged_days')")


def downgrade() -> None:
    op.execute(
        "update company set operating_profile = 'manufacturing_erp' where operating_profile = 'manufacturing_erp_orders'"
    )
    _allow(OLD)
    op.execute("delete from role_permission where action = 'master.edit'")
    for key in ("negotiation_last_paid_max_days", "cost_recipe_aged_days"):
        op.execute(
            f"insert into org_setting (key, value) select '{key}', value from org_setting "  # noqa: S608 - fixed names
            "where key = 'last_price_paid_days' on conflict (key) do nothing"
        )
    op.execute("delete from org_setting where key = 'last_price_paid_days'")
