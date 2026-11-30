import uuid
from decimal import Decimal
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import demo, routing, tenants
from p2p.receiving import stock


def test_veridian_reset_counts_the_cocoa_lot_once_in_quarantine(control_db: str, tmp_path: Path) -> None:
    slug = "vhold" + uuid.uuid4().hex[:8]
    try:
        # Given the demo catalogue, when the reset imports the stock history
        demo.reset_company(demo.company("veridian"), tmp_path / "dataset", credentials=None, slug=slug)

        # Then the batch and its QA hold describe the same 30 kg, and usable stock stays at zero.
        with Session(routing.engine_for(slug)) as db:
            (cocoa,) = stock.stock_levels(db, item="RM-COCOA", location="PLT-BLR")
            assert (cocoa.on_hand, cocoa.quarantine, cocoa.blocked, cocoa.holds) == (
                Decimal("0"), Decimal("30"), Decimal("0"), 1,
            )  # fmt: skip
            assert db.execute(
                text(
                    "select h.import_id, h.left_qty, l.batch_no from stock_hold h "
                    "join stock_movement m on m.id = h.import_id || '-R' join stock_lot l on l.id = m.lot_id "
                    "where h.item_code = 'RM-COCOA' and h.closed_at is null"
                )
            ).one() == ("H-VRD-01", Decimal("30"), "COC-2609-A")
    finally:
        tenants.drop_tenant(slug)
