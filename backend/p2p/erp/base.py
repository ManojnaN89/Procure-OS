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
from typing import Any, Literal

from p2p.formulas.calendar import business_now

FILES = {
    "plants": "plant.csv",
    "store_locations": "store_location.csv",
    "cost_centres": "cost_centre.csv",
    "gl_accounts": "gl_account.csv",
    "supplier_master": "supplier.csv",
    "item_master": "items.csv",
    "unit_conversions": "item_uom_conversion.csv",
    "contracts": "contract.csv",
    "prices": "price_record.csv",
    "item_supplier_sources": "item_supplier_source.csv",
    "budgets": "budget.csv",
    "bom": "bom.csv",
    "stock": "stock_on_hand.csv",
    "open_po": "open_pos.csv",
    "production_plan": "production_plan.csv",
    "production_order_line": "production_order_line.csv",
    "mrp_results": "mrp_result.csv",
    "planned_orders": "planned_order.csv",
    "erp_purchase_requests": "erp_pr.csv",
    "sales_orders": "sales_order.csv",
    "demand_plan": "demand_plan.csv",
    "goods_receipts": "goods_receipt.csv",
    "invoices": "invoice.csv",
    "payment_status": "payment_status.csv",
}
LEGACY_ENTITIES = ("item_master", "bom", "stock", "open_po", "production_plan")
ENTITIES = tuple(FILES)
ALIASES = {"production_plan": ("production_order.csv",)}
DEMAND_FILE_KINDS = {
    "production_plan": "production_order",
    "production_order_line": "production_order_line",
    "mrp_results": "mrp_result",
    "erp_purchase_requests": "erp_pr",
    "sales_orders": "sales_order",
    "demand_plan": "demand_plan",
}


def filenames(entity: str) -> tuple[str, ...]:
    return (FILES[entity], *ALIASES.get(entity, ()))


def export_timestamp(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("exported_at must include a time-zone offset")
    return stamp


@dataclass
class PullResult:
    entity: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""
    status: Literal["complete", "missing", "failed"] = "complete"
    exported_at: datetime | None = None
    cursor: str | None = None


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
    return business_now().astimezone(UTC).isoformat(timespec="seconds")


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
        """The rows of one entity, as sent; with a status that distinguishes absent and empty exports."""

    incremental: bool = False

    def pull_since(self, entity: str, cursor: str | None) -> PullResult:
        """Incremental drivers override this and opt in with incremental=True."""
        return self.pull(entity)

    def post(self, document: Document) -> str:
        """Hand one document over; returns the ERP's own document number. Raises `PostingUnsupported` or a ValueError."""
        raise PostingUnsupported(self.posting_problem or f"{self.system} cannot take a document back from us")
