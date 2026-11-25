"""What an ERP connector is, whatever the system behind it.

A connector reads: `test()` says whether it answers, `pull(entity)` hands back the rows the ERP has, exactly as it sent
them. Deciding whether a row is any good is the sync's job (`erp/sync.py`), so a connector stays a thin reader of one
system's files or API.

A connector that can also take a document back (`post`) answers with the ERP's **own** document number and nothing else
counts as posted: the number the client's system will quote on the receipt and the invoice. A connector that cannot
post says so (`posting_problem`) rather than pretending — a folder drop only carries the ERP's exports out.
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


@dataclass(frozen=True)
class Document:
    """One document to hand to the ERP: what it is, our number and version, and what it says."""

    entity: str  # po
    number: str  # our document number
    version: int
    payload: dict[str, Any]


class PostingUnsupported(Exception):
    """This connector cannot take a document; the reason is written for a person."""


def checked_at() -> str:
    """The moment a connection was tested, as the screen shows it."""
    return datetime.now(UTC).isoformat(timespec="seconds")


class ErpConnector(ABC):
    """One system we pull from: a name a person reads, the system it is, a test, a pull and (maybe) a post."""

    name: str
    system: str
    posting_problem: str | None = None  # why this connector cannot take a document, in words; None when it can

    @abstractmethod
    def test(self) -> dict[str, Any]:
        """{"ok": bool, "message": str, "checked_at": iso} — plain words either way."""

    @abstractmethod
    def pull(self, entity: str) -> PullResult:
        """The rows of one entity, as sent; a missing source is an empty pull with a note."""

    def post(self, document: Document) -> str:
        """Hand one document over; returns the ERP's own document number. Raises `PostingUnsupported` or a ValueError."""
        raise PostingUnsupported(self.posting_problem or f"{self.system} cannot take a document back from us")
