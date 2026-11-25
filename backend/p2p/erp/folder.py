"""A client ERP's own export, dropped in a folder (an SFTP drop mounted on this machine).

The client's system writes the same five files every night (`simulated.FILES`) and we read them where they land. The
rows go through `erp/sync.py` unchanged, so a folder drop has the same run log, the same per-row reasons and the same
Retry as the simulated ERP: only the place the bytes come from is different.
"""

import os
from pathlib import Path
from typing import Any

from p2p.erp.base import ENTITIES, ErpConnector, PullResult, checked_at
from p2p.erp.simulated import FILES, files_held, read_rows

SYSTEM = "Client ERP export (folder drop)"


class FolderErp(ErpConnector):
    """The five export files as they are left in one folder."""

    system = SYSTEM
    posting_problem = "a folder drop only carries the ERP's exports out; a document goes back through an API connection"

    def __init__(self, folder: Path, name: str = "Client ERP", system: str | None = None) -> None:
        self.folder = Path(folder)
        self.name = name
        if system:
            self.system = system

    def test(self) -> dict[str, Any]:
        if not self.folder.is_dir():
            return {
                "ok": False,
                "message": f"{self.system} cannot be reached: there is no folder {self.folder}",
                "checked_at": checked_at(),
            }
        if not os.access(self.folder, os.R_OK):
            return {
                "ok": False,
                "message": f"{self.folder} is there but this login may not read it",
                "checked_at": checked_at(),
            }
        files = files_held(self.folder)
        if not files:
            return {
                "ok": False,
                "message": f"{self.folder} holds none of the five files the ERP sends",
                "checked_at": checked_at(),
            }
        return {
            "ok": True,
            "message": f"{self.system} is readable: {self.folder} holds {', '.join(files)}.",
            "checked_at": checked_at(),
        }

    def pull(self, entity: str) -> PullResult:
        if entity not in ENTITIES:
            raise ValueError(f"there is no entity {entity}; the ERP sends {', '.join(ENTITIES)}")
        path = self.folder / FILES[entity]
        if not path.is_file():
            return PullResult(entity, [], f"missing: {FILES[entity]} is not in {self.folder}")
        rows = read_rows(path)
        return PullResult(entity, rows, f"{len(rows)} rows from {FILES[entity]}")
