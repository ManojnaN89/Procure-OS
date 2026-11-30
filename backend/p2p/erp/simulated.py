"""The simulated ERP: the synthetic dataset's `erp/` folder read as if it were SAP.

The demo has no client system to talk to, so the connector reads CSV files the generator writes (see
`planning/handoff/erp-mrp-contracts.md` §2). It reads them as sent: a row with a missing column or a bad number is
returned like any other, and the sync refuses it with a reason a person can read.

It also takes a document back, the way a real system would: the order is kept in `posted.json` beside the exports and
answered with the ERP's own number (`4500000001`, `4500000002`, …). Posting the same number and version again answers
with the number it already has instead of taking a second copy.

Nothing here names a company: the demo's own name for its ERP comes from its profile and is passed in.
"""

import csv
import hashlib
import io
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from p2p.erp.base import (
    ENTITIES,
    LEGACY_ENTITIES,
    Document,
    ErpConnector,
    PullResult,
    checked_at,
    export_timestamp,
    filenames,
)
from p2p.erp.base import FILES as FILES

SYSTEM = "ERP (simulated)"
NAME = "ERP"  # a company that names no ERP gets its system's own word, never a demo company's
POSTED = "posted.json"
MANIFEST = "manifest.json"


def _read(data: bytes, *, entity: str | None = None) -> list[dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    headers = reader.fieldnames
    if not headers or any(not header.strip() for header in headers) or len(set(headers)) != len(headers):
        raise ValueError("CSV must have a header with unique column names")
    if entity is not None:
        from p2p.erp.entity_import import required

        missing = [name for name in required(entity) if name not in headers]
        if missing:
            raise ValueError(f"CSV header is missing {', '.join(missing)}")
    rows = list(reader)
    if any(None in row or any(value is None for value in row.values()) for row in rows):
        raise ValueError("CSV data row does not match the header")
    return rows


def read_rows(path: Path) -> list[dict[str, Any]]:
    return _read(path.read_bytes())


def files_held(folder: Path) -> list[str]:
    return [name for entity in ENTITIES for name in filenames(entity) if (folder / name).is_file()]


def enabled_entities(folder: Path) -> list[str]:
    if (folder / MANIFEST).exists():
        return list(ENTITIES)
    offered = set(files_held(folder))
    return [e for e in ENTITIES if e in LEGACY_ENTITIES or offered.intersection(filenames(e))]


def pull_file(folder: Path, entity: str, *, pinned_at: datetime | None = None) -> PullResult:
    if entity not in ENTITIES:
        raise ValueError(f"there is no entity {entity}; the ERP sends {', '.join(ENTITIES)}")
    manifest_path = folder / MANIFEST
    try:
        try:
            manifest_raw = manifest_path.read_bytes()
        except FileNotFoundError:
            manifest_raw = None
        if manifest_raw is not None:
            manifest = json.loads(manifest_raw)
            exported_at = export_timestamp(manifest["exported_at"])
            cursor = manifest["snapshot_id"]
            if not isinstance(cursor, str) or not cursor:
                raise ValueError("manifest snapshot_id is required")
            entries = {row["name"]: row["sha256"] for row in manifest["files"]}
            if len(entries) != len(manifest["files"]):
                raise ValueError("duplicate export in manifest")
            name = next((name for name in filenames(entity) if name in entries), None)
            if name is None:
                return PullResult(entity, note=f"missing: {FILES[entity]} is not in the manifest", status="missing")
            data = (folder / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != entries[name] or manifest_path.read_bytes() != manifest_raw:
                raise ValueError("export changed or does not match the manifest hash")
        else:
            name = next((name for name in filenames(entity) if (folder / name).exists()), None)
            if name is None:
                return PullResult(entity, note=f"missing: {FILES[entity]} is not in {folder.name}", status="missing")
            path = folder / name
            with path.open("rb") as stream:
                before = os.fstat(stream.fileno())
                data = stream.read()
                after = path.stat()
            if (before.st_mtime_ns, before.st_size, before.st_ino) != (
                after.st_mtime_ns,
                after.st_size,
                after.st_ino,
            ) or manifest_path.exists():
                raise ValueError("the export changed while it was being read")
            exported_at = pinned_at or datetime.fromtimestamp(before.st_mtime, UTC)
            cursor = None
        rows = _read(data, entity=entity)
        return PullResult(entity, rows, f"{len(rows)} rows from {name}", exported_at=exported_at, cursor=cursor)
    except (OSError, ValueError, TypeError, KeyError, csv.Error) as exc:
        return PullResult(entity, note=str(exc), status="failed")


class SimulatedErp(ErpConnector):
    """The files of one dataset's `erp/` folder, and the documents it has taken."""

    system = SYSTEM
    posting_problem = None

    def __init__(self, folder: Path, name: str = NAME, *, pinned_at: datetime | None = None) -> None:
        self.folder = Path(folder)
        self.name = name
        self.pinned_at = pinned_at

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
                "message": f"{self.folder} holds none of the files the ERP sends",
                "checked_at": checked_at(),
            }
        return {
            "ok": True,
            "message": f"{self.system} answers: it can read {', '.join(files)}.",
            "checked_at": checked_at(),
        }

    def pull(self, entity: str) -> PullResult:
        return pull_file(self.folder, entity, pinned_at=self.pinned_at)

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
