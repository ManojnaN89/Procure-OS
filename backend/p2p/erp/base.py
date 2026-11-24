"""What an ERP connector is, whatever the system behind it.

A connector only reads: `test()` says whether it answers, `pull(entity)` hands back the rows the ERP has, exactly as it
sent them. Deciding whether a row is any good is the sync's job (`erp/sync.py`), so a connector stays a thin reader of
one system's files or API.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

ENTITIES = ("item_master", "bom", "stock", "open_po", "production_plan")


@dataclass
class PullResult:
    entity: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""


def checked_at() -> str:
    """The moment a connection was tested, as the screen shows it."""
    return datetime.now(UTC).isoformat(timespec="seconds")


class ErpConnector(ABC):
    """One system we pull from: a name a person reads, the system it is, a test and a pull."""

    name: str
    system: str

    @abstractmethod
    def test(self) -> dict[str, Any]:
        """{"ok": bool, "message": str, "checked_at": iso} — plain words either way."""

    @abstractmethod
    def pull(self, entity: str) -> PullResult:
        """The rows of one entity, as sent; a missing source is an empty pull with a note."""
