"""The simulated ERP: the synthetic dataset's `erp/` folder read as if it were SAP.

The demo has no client system to talk to, so the connector reads five CSV files the generator writes (see
`planning/handoff/erp-mrp-contracts.md` §2). It reads them as sent: a row with a missing column or a bad number is
returned like any other, and the sync refuses it with a reason a person can read.

It also takes a document back, the way a real system would: the order is kept in `posted.json` beside the exports and
answered with the ERP's own number (`4500000001`, `4500000002`, …). Posting the same number and version again answers
with the number it already has instead of taking a second copy.

Nothing here names a company: the demo's own name for its ERP comes from its profile and is passed in.
"""

import csv
import json
from pathlib import Path
from typing import Any

from p2p.erp.base import ENTITIES, Document, ErpConnector, PullResult, checked_at

SYSTEM = "ERP (simulated)"
NAME = "ERP"  # a company that names no ERP gets its system's own word, never a demo company's
FILES = {
    "item_master": "items.csv",
    "bom": "bom.csv",
    "stock": "stock_on_hand.csv",
    "open_po": "open_pos.csv",
    "production_plan": "production_plan.csv",
}
POSTED = "posted.json"


def read_rows(path: Path) -> list[dict[str, Any]]:
    """One export file as rows, every value left the text it arrived as (the sync decides what it means)."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def files_held(folder: Path) -> list[str]:
    """Of the five files the ERP export has, the ones this folder holds."""
    return [FILES[e] for e in ENTITIES if (folder / FILES[e]).is_file()]


class SimulatedErp(ErpConnector):
    """The five files of one dataset's `erp/` folder, and the documents it has taken."""

    system = SYSTEM
    posting_problem = None

    def __init__(self, folder: Path, name: str = NAME) -> None:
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

    # ---- taking a document back ------------------------------------------------------------------------------------

    def _posted(self) -> list[dict[str, Any]]:
        path = self.folder / POSTED
        if not path.is_file():
            return []
        try:
            kept = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        return [r for r in kept if isinstance(r, dict)] if isinstance(kept, list) else []

    def post(self, document: Document) -> str:
        """Keep the document and answer with the ERP's own number; the same number and version twice is one document."""
        if not self.folder.is_dir():
            raise ValueError(f"{self.system} cannot be reached: there is no folder {self.folder}")
        posted = self._posted()
        for row in posted:
            if row.get("number") == document.number and int(row.get("version") or 0) == document.version:
                return str(row["erp_number"])
        number = f"45{len(posted) + 1:08d}"
        posted.append(
            {
                "number": document.number,
                "version": document.version,
                "erp_number": number,
                "entity": document.entity,
                "posted_at": checked_at(),
            }
        )
        (self.folder / POSTED).write_text(json.dumps(posted, indent=2), encoding="utf-8")
        return number
