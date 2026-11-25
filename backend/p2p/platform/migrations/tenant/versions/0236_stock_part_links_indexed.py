"""The links the stock-part arithmetic joins on are indexed (DF-25, Q17)

Revision ID: 0236
Revises: 0235

Replenishment decides what is on the way for stock from the part of a request or order line that is not bought for a
material request (`requests/replenishment.py`, `STOCK_PART`), and the store check's cover view sums those links the same
way. Both join `material_request_buy` and `po_line` on the request line, which had no index of its own.
"""

from alembic import op

revision = "0236"
down_revision = "0235"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("create index material_request_buy_request on material_request_buy (request_no, request_line_no)")
    op.execute("create index po_line_request on po_line (request_no, request_line_no) where request_no is not null")


def downgrade() -> None:
    op.execute("drop index po_line_request")
    op.execute("drop index material_request_buy_request")
