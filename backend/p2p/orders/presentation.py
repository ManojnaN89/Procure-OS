"""Read-only summaries used to label purchase orders."""

from typing import Any

from sqlalchemy.orm import Session

from p2p.platform.rows import rows


def line_titles(db: Session, numbers: list[str]) -> dict[str, str]:
    if not numbers:
        return {}
    lines = rows(
        db,
        """
        select distinct on (l.po_no) l.po_no,
               coalesce(nullif(trim(l.description), ''), i.name, l.item_code, 'Purchase order') as description,
               count(*) over (partition by l.po_no) as line_count
        from po_line l left join item i on i.code = l.item_code
        where l.po_no = any(:numbers)
        order by l.po_no, l.taxable desc, l.line_no
        """,
        numbers=numbers,
    )
    return {
        row["po_no"]: row["description"] + (f" +{row['line_count'] - 1} more" if row["line_count"] > 1 else "")
        for row in lines
    }


def automatic_issue(order: dict[str, Any]) -> str | None:
    """Identify who approved an order that Autopilot has sent."""
    if order["human_approval_role"]:
        return "human"
    if order["touchless"] or order["approved_by"] == "service:autopilot":
        return "autopilot"
    return None
