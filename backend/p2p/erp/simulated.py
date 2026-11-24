"""The simulated ERP: the synthetic dataset's `erp/` folder read as if it were SAP.

The demo has no client system to talk to, so the connector reads five CSV files the generator writes (see
`planning/handoff/erp-mrp-contracts.md` §2). It reads them as sent: a row with a missing column or a bad number is
returned like any other, and the sync refuses it with a reason a person can read.
"""

import csv
from pathlib import Path
from typing import Any

from p2p.erp.base import ENTITIES, ErpConnector, PullResult, checked_at

SYSTEM = "SAP S/4HANA (simulated)"
FILES = {
    "item_master": "items.csv",
    "bom": "bom.csv",
    "stock": "stock_on_hand.csv",
    "open_po": "open_pos.csv",
    "production_plan": "production_plan.csv",
}


def read_rows(path: Path) -> list[dict[str, Any]]:
    """One export file as rows, every value left the text it arrived as (the sync decides what it means)."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def files_held(folder: Path) -> list[str]:
    """Of the five files the ERP export has, the ones this folder holds."""
    return [FILES[e] for e in ENTITIES if (folder / FILES[e]).is_file()]


class SimulatedErp(ErpConnector):
    """The five files of one dataset's `erp/` folder."""

    system = SYSTEM

    def __init__(self, folder: Path, name: str = "Apex Pumps ERP") -> None:
        self.folder = Path(folder)
        self.name = name

    def _readable(self) -> list[str]:
        return files_held(self.folder)

    def test(self) -> dict[str, Any]:
        if not self.folder.is_dir():
            return {
                "ok": False,
                "message": f"{self.system} cannot be reached: there is no folder {self.folder}",
                "checked_at": checked_at(),
            }
        files = self._readable()
        if not files:
            return {
                "ok": False,
                "message": f"{self.folder} holds none of the five files the ERP sends",
                "checked_at": checked_at(),
            }
        return {
            "ok": True,
            "message": f"{self.system} answers: it can read {', '.join(files)}.",
            "checked_at": checked_at(),
        }

    def pull(self, entity: str) -> PullResult:
        if entity not in ENTITIES:
            raise ValueError(f"there is no entity {entity}; the ERP sends {', '.join(ENTITIES)}")
        path = self.folder / FILES[entity]
        if not path.is_file():
            return PullResult(entity, [], f"missing: {FILES[entity]} is not in {self.folder.name}")
        rows = read_rows(path)
        return PullResult(entity, rows, f"{len(rows)} rows from {FILES[entity]}")
