"""Keep the new-Act reference and the charge basis of each tax-at-source row as data (rule 8).

`new_act_ref` is the Income-tax Act 2025 reference of the row's section, as the reference file `tds_sections.csv` holds
it (empty when the file has none: the label then says so). `charge_basis` says whether the tax is on the whole amount
once a threshold is passed, or only on the part above it (what the code used to decide from the section's name).
"""

import csv
from datetime import date
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0268"
down_revision = "0267"
branch_labels = None
depends_on = None

CSV = Path(__file__).resolve().parents[6] / "data" / "reference" / "tds_sections.csv"


def upgrade() -> None:
    op.execute("alter table ref_tds_section add column new_act_ref text, add column charge_basis text")
    op.execute(
        "update ref_tds_section set charge_basis = case when section = '194Q' then 'excess over threshold' "
        "else 'entire amount' end"
    )
    if not CSV.exists():
        return
    db = op.get_bind()
    with CSV.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            ref = (r.get("new_act_ref") or "").strip()
            if not ref:
                continue
            db.execute(
                sa.text(
                    "update ref_tds_section set new_act_ref = :ref where act = :act and section = :sec "
                    "and coalesce(payee_type, '') = :pt and effective_from = :d"
                ),
                {
                    "ref": ref,
                    "act": r["act"],
                    "sec": r["section"],
                    "pt": r["payee_type"] or "",
                    "d": date.fromisoformat(r["effective_from"]),
                },
            )


def downgrade() -> None:
    op.execute("alter table ref_tds_section drop column charge_basis, drop column new_act_ref")
