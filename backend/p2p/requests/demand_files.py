"""The ERP input files, one class per kind: our template's columns, the checks a row must pass, the row's key in the ERP and
the record it becomes. The loading itself (mapping, duplicates, changes, writing) is the same for all kinds and lives in
`requests/demand.py`.

Every record says what kind of requirement it is (`requirement_kind`: stock, so the store is asked for it) and the key that
identifies it across every source (`demand_key`), and whether the ERP had already netted stock off it (`netted_by_erp`).
"""

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.quantities import Policy, number
from p2p.masters.schema import Table, label
from p2p.mrp import quantities
from p2p.platform import input_policy, settings

QTY_PLACES = Decimal("0.0001")  # quantities are kept to four decimals
_PERIOD = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
STATUSES = ("open", "cancelled")  # a row's `status`: blank is open
BASES = ("gross", "net")  # an MRP row's `basis`: blank is gross


@dataclass
class OrderHead:
    """A production order the lines of this import can hang on (already loaded, or accepted earlier in this import)."""

    id: int | None
    need_by: date
    location_code: str
    status: str = "open"


@dataclass
class Reference:
    """What the rows are checked against: the company's masters and the production orders already known."""

    items: dict[str, tuple[bool, str]]  # code -> (active, base unit)
    factors: dict[tuple[str, str], Decimal]  # (item, unit) -> how many base units one of that unit is
    locations: set[str]
    default_location: str | None  # the company's main stock location, used when a file names none
    orders: dict[str, OrderHead] = field(default_factory=dict)
    departments: set[str] = field(default_factory=set)
    kits: dict[str, list[tuple[str, Decimal]]] = field(default_factory=dict)  # kit -> (item, base quantity per joiner)
    projects: set[str] = field(default_factory=set)
    item_attributes: dict[str, str | None] = field(default_factory=dict)
    make_items: set[str] = field(default_factory=set)
    policy: Policy | None = None
    today: date = field(default_factory=business_today)
    late_warning_days: int = 0
    stock_locations: set[str] = field(default_factory=set)  # the places that hold stock (a sales order ships from one)

    @classmethod
    def load(cls, db: Session) -> "Reference":
        catalogue = db.execute(text("select code, active, base_uom, attributes, make_or_buy from item")).all()
        items = {r[0]: (bool(r[1]), r[2]) for r in catalogue}
        attributes = {r[0]: r[3] for r in catalogue if r[3]}
        factors = {
            (r[0], r[1]): Decimal(r[3])
            for r in db.execute(text("select item_code, from_uom, to_uom, factor from uom_conversion"))
            if r[0] in items and r[2] == items[r[0]][1] and r[3]
        }
        locations = {
            r[0]: bool(r[1]) for r in db.execute(text("select code, is_stock_location from location order by code"))
        }
        stock = [c for c, is_stock in locations.items() if is_stock] or list(locations)
        orders = {
            r[0]: OrderHead(r[1], r[2], r[3], r[4])
            for r in db.execute(text("select order_no, id, need_by, location_code, status from production_order"))
        }
        departments = {r[0] for r in db.execute(text("select code from department"))}
        kits: dict[str, list[tuple[str, Decimal]]] = {}
        for kit, item, base in db.execute(text("select kit, item_code, base_qty from joiner_kit order by kit, id")):
            kits.setdefault(kit, []).append((item, Decimal(base)))
        # a row that names no location goes to the main one: the first stock location
        projects = set(db.scalars(text("select code from project where lower(status) = 'active'")))
        return cls(
            items,
            factors,
            set(locations),
            stock[0] if stock else None,
            orders,
            departments,
            kits,
            projects,
            attributes,
            {r[0] for r in catalogue if r[4] == "make"},
            input_policy.load(db),
            late_warning_days=int(settings.number(db, "import_need_by_warning_days", "7")),
            stock_locations={c for c, is_stock in locations.items() if is_stock},
        )

    def location(self, row: dict[str, Any]) -> str | None:
        """The row's location: the one it names, or the company's main stock location."""
        return row.get("location_code") or self.default_location

    def check_location(self, row: dict[str, Any]) -> str | None:
        code = row.get("location_code")
        if code and code not in self.locations:
            return f"Location code '{code}' is not a location of the company."
        if not code and self.default_location is None:
            return "Location code is required. Add a location to the company first."
        return None

    def check_material(self, row: dict[str, Any]) -> str | None:
        """An item line: a known, active item in its own unit or one with a conversion."""
        code = row["item_code"]
        if code not in self.items:
            return f"Item code '{code}' is not in the item master."
        active, base = self.items[code]
        if not active:
            return f"item {code} is inactive"
        unit = row.get("unit") or base
        if unit != base and (code, unit) not in self.factors:
            return f"unit '{unit}' is not {code}'s unit ({base}) and no conversion from it is set"
        return None

    def check_quantity(self, row: dict[str, Any], qty_column: str) -> None:
        """Check the entered quantity and its equivalent in the stock unit."""
        assert self.policy is not None
        code = str(row.get("product_code") or row.get("item_code") or "")
        item = self.items.get(code)
        base = item[1] if item else None
        unit = str(row["unit"]) if row.get("unit") else base
        qty = self.policy.quantity(
            row[qty_column],
            unit,
            label(qty_column),
            attributes=self.item_attributes.get(code) if unit == base else None,
        )
        if base and unit and unit != base and (code, unit) in self.factors:
            self.policy.stock_quantity(
                qty * self.factors[code, unit], base, "Quantity in the stock unit", self.item_attributes.get(code)
            )

    def check_need_date(self, row: dict[str, Any]) -> str | None:
        """Allow recently overdue demand with a warning."""
        assert self.policy is not None
        if status_of(row) == "cancelled":
            return None
        needed = row.get("need_by") or row.get("need_date") or row.get("start_date")
        if needed is None and (head := self.orders.get(str(row.get("order_no") or ""))) is not None:
            needed = head.need_by
        if needed is None:
            return None
        if self.today - timedelta(days=self.late_warning_days) <= needed < self.today:
            return f"Needed by {needed:%d %b %Y} has passed. Confirm the date before loading."
        self.policy.need_by(needed, self.today)
        return None

    def base_qty(self, item: str, unit: str, qty: Decimal) -> Decimal:
        base = self.items[item][1]
        whole = quantities.whole_numbers_only(base, self.item_attributes.get(item))
        converted = qty if unit == base else qty * self.factors[(item, unit)]
        return quantities.round_up(converted, whole).quantize(QTY_PLACES)


def status_of(row: dict[str, Any]) -> str:
    return str(row.get("status") or "open")


def check_status(row: dict[str, Any]) -> str | None:
    """A row's optional `status` (and an MRP row's `basis`) must be one we know."""
    if status_of(row) not in STATUSES:
        return f"status '{row['status']}' must be open or cancelled"
    if row.get("basis") and row["basis"] not in BASES:
        return f"basis '{row['basis']}' must be gross or net"
    return None


def check_qty(qty: Decimal, column: str = "qty") -> str | None:
    """Check a stored ERP observation before it can be matched to a demand row."""
    field = label(column)
    try:
        number(qty, field, maximum=quantities.STORED_QTY_LIMIT - QTY_PLACES)
    except ValueError as exc:
        return str(exc)
    return f"{field} must be more than zero." if qty <= 0 else None


class DemandFile:
    """One kind of ERP input file. A subclass names its columns and says how a row is checked and stored."""

    kind: ClassVar[str]  # the file's name (kind.csv or kind.xlsx) and the template's
    title: ClassVar[str]
    table: ClassVar[str]  # where the rows are kept
    columns: ClassVar[tuple[tuple[str, str], ...]]  # our template: (column, sql type)
    required: ClassVar[tuple[str, ...]]
    optional: ClassVar[frozenset[str]] = frozenset()  # columns the file may leave out altogether
    key: ClassVar[tuple[str, ...]]  # columns of `table` that identify the row in the ERP
    qty_column: ClassVar[str] = "qty"  # the quantity every row must have above zero
    compared: ClassVar[tuple[str, ...]]  # columns of `table` whose change on a second import is a change
    fixed: ClassVar[tuple[str, ...]] = ()  # of those, the ones a change may not touch (the row is left out)
    changeable: ClassVar[bool] = True  # False: a changed row is left out, as "already loaded; changed"
    example: ClassVar[tuple[str, ...]]  # an example row for the template

    @classmethod
    def spec(cls) -> Table:
        return Table(cls.kind, cls.kind, cls.columns, None, ())  # named after the file, as problems are reported

    def check(self, row: dict[str, Any], ref: Reference) -> str | None:
        """A reason to leave the row out, or None. Required columns and the quantity are checked before this."""
        return None

    def record(self, row: dict[str, Any], ref: Reference) -> dict[str, Any]:
        """The row as it is stored (without the import it came with)."""
        raise NotImplementedError

    def records(self, row: dict[str, Any], ref: Reference) -> list[dict[str, Any]]:
        """What the row becomes: one record, unless the kind spreads a row over several (a joiner plan over its kit)."""
        return [self.record(row, ref)]

    def accepted(self, rec: dict[str, Any], ref: Reference) -> None:
        """Remember an accepted record for the kinds read after this one."""

    def doc(self, row: dict[str, Any]) -> tuple[str, str | None]:
        """The ERP document a row belongs to and its line there (None for a document's header)."""
        raise NotImplementedError

    def label(self, row: dict[str, Any]) -> str:
        """The row in words, for a reason: "MO-1", "MO-1 RM-08", "MRP-2027-01 line 3"."""
        doc, line = self.doc(row)
        return doc if line is None else f"{doc} {line}"

    def fixed_reason(self, row: dict[str, Any], changed: list[str]) -> str:
        return f"{', '.join(changed)} cannot change: cancel {self.label(row)} and send a new line"

    def reopen_reason(self, row: dict[str, Any]) -> str:
        return f"{self.label(row)} is cancelled and is not reopened; send a new line number"


class ProductionOrders(DemandFile):
    kind = "production_order"
    title = "Production orders (one row per order)"
    table = "production_order"
    columns = (
        ("order_no", "text"),
        ("product_code", "text"),
        ("qty", "numeric"),
        ("need_by", "date"),
        ("reason", "text"),
        ("location_code", "text"),
        ("status", "text"),
        ("project_code", "text"),
    )
    required = ("order_no", "product_code", "qty", "need_by")
    optional = frozenset({"reason", "location_code", "status", "project_code"})
    key = ("order_no",)
    compared = ("product_code", "qty", "need_by", "location_code", "status", "project_code")
    fixed = ("product_code", "location_code")
    example = ("MO-1", "FG-01", "50", "2026-12-05", "SO-1001", "", "", "")

    def check(self, row: dict[str, Any], ref: Reference) -> str | None:
        project = (row.get("project_code") or "").strip()
        if project and project not in ref.projects:
            return f"There is no active project {project}."
        if status_of(row) != "cancelled":
            if reason := ref.check_material({"item_code": row["product_code"]}):
                return reason
            if row["product_code"] not in ref.make_items:
                return f"Production orders need an item marked Make. {row['product_code']} is marked Buy."
        return check_status(row) or ref.check_location(row)

    def doc(self, row: dict[str, Any]) -> tuple[str, str | None]:
        return row["order_no"], None

    def fixed_reason(self, row: dict[str, Any], changed: list[str]) -> str:
        return f"{', '.join(changed)} cannot change: cancel {row['order_no']} and send a new order"

    def reopen_reason(self, row: dict[str, Any]) -> str:
        return "a cancelled order is not reopened; send a new order number"

    def record(self, row: dict[str, Any], ref: Reference) -> dict[str, Any]:
        return {
            "order_no": row["order_no"],
            "product_code": row["product_code"],
            "qty": row["qty"],
            "need_by": row["need_by"],
            "reason": row.get("reason"),
            "location_code": ref.location(row),
            "status": status_of(row),
            "project_code": (row.get("project_code") or "").strip() or None,
        }

    def accepted(self, rec: dict[str, Any], ref: Reference) -> None:
        ref.orders[rec["order_no"]] = OrderHead(rec.get("id"), rec["need_by"], rec["location_code"], rec["status"])


class ProductionOrderLines(DemandFile):
    """The materials of each production order (the ERP has exploded the bill of materials). One line per item and order."""

    kind = "production_order_line"
    title = "Production order components (one row per material of an order)"
    table = "material_requirement"
    columns = (
        ("order_no", "text"),
        ("item_code", "text"),
        ("qty", "numeric"),
        ("unit", "text"),
        ("need_by", "date"),
        ("status", "text"),
    )
    required = ("order_no", "item_code", "qty")
    optional = frozenset({"unit", "need_by", "status"})
    key = ("source_kind", "source_doc_no", "line_key")
    compared = ("item_code", "qty", "unit", "need_by", "status")
    example = ("MO-1", "RM-08", "90", "KGS", "2026-12-05", "")

    def check(self, row: dict[str, Any], ref: Reference) -> str | None:
        head = ref.orders.get(row["order_no"])
        if head is None:
            return f"production order {row['order_no']} has no header: it is not loaded and not in production_order"
        if head.status == "cancelled":
            return f"{row['order_no']} is cancelled"
        return check_status(row) or ref.check_material(row)

    def doc(self, row: dict[str, Any]) -> tuple[str, str | None]:
        return row["order_no"], row["item_code"]

    def record(self, row: dict[str, Any], ref: Reference) -> dict[str, Any]:
        head = ref.orders[row["order_no"]]
        unit = row.get("unit") or ref.items[row["item_code"]][1]
        return {
            "source_kind": "production_order",
            "source_doc_no": row["order_no"],
            "line_key": row["item_code"],
            "demand_key": f"production_order:{row['order_no']}:{row['item_code']}",
            "requirement_kind": "stock",
            "production_order_id": head.id,
            "item_code": row["item_code"],
            "qty": row["qty"],
            "unit": unit,
            "base_qty": ref.base_qty(row["item_code"], unit, row["qty"]),
            "need_by": row.get("need_by") or head.need_by,
            "location_code": head.location_code,
            "status": status_of(row),
        }


class MrpResults(DemandFile):
    """What the ERP's material planning run says to buy: an item, a quantity and a date, per plan line."""

    kind = "mrp_result"
    title = "MRP results (one row per planned material line)"
    table = "material_requirement"
    columns = (
        ("plan_no", "text"),
        ("line_no", "text"),
        ("item_code", "text"),
        ("qty", "numeric"),
        ("unit", "text"),
        ("need_by", "date"),
        ("location_code", "text"),
        ("basis", "text"),
        ("status", "text"),
    )
    required = ("plan_no", "line_no", "item_code", "qty", "need_by")
    optional = frozenset({"unit", "location_code", "basis", "status"})
    key = ("source_kind", "source_doc_no", "line_key")
    compared = ("item_code", "qty", "unit", "need_by", "location_code", "basis", "status")
    fixed = ("item_code", "location_code")
    example = ("MRP-2026-12", "1", "RM-06", "200", "NOS", "2026-12-10", "", "gross", "")

    def check(self, row: dict[str, Any], ref: Reference) -> str | None:
        return check_status(row) or ref.check_location(row) or ref.check_material(row)

    def doc(self, row: dict[str, Any]) -> tuple[str, str | None]:
        return row["plan_no"], row["line_no"]

    def label(self, row: dict[str, Any]) -> str:
        return f"{row['plan_no']} line {row['line_no']}"

    def fixed_reason(self, row: dict[str, Any], changed: list[str]) -> str:
        return f"{', '.join(changed)} cannot change: cancel the line and send a new line number"

    def record(self, row: dict[str, Any], ref: Reference) -> dict[str, Any]:
        unit = row.get("unit") or ref.items[row["item_code"]][1]
        return {
            "source_kind": "mrp",
            "source_doc_no": row["plan_no"],
            "line_key": row["line_no"],
            "demand_key": f"mrp:{row['plan_no']}:{row['line_no']}",
            "requirement_kind": "stock",
            "netted_by_erp": (row.get("basis") or "gross") == "net",
            "production_order_id": None,
            "item_code": row["item_code"],
            "qty": row["qty"],
            "unit": unit,
            "base_qty": ref.base_qty(row["item_code"], unit, row["qty"]),
            "need_by": row["need_by"],
            "location_code": ref.location(row),
            "basis": row.get("basis") or "gross",
            "status": status_of(row),
        }


class ErpPurchaseRequests(DemandFile):
    """The ERP's own purchase requisitions: what a buyer in the ERP already asked to buy, one row per requisition line.

    A row is demand like any other: it becomes a material requirement at the document and line the ERP gave it, and the
    store is asked for it like an order's component. Its policy is the one every ERP row follows (rule Q21): sent again
    with the same values it is skipped; with other values the change is applied (a smaller quantity cuts the requests not
    yet with the buyer and releases the stock, a later or earlier date moves them, a cancelled row does the same as a
    cancellation); `basis` net means the ERP's planning already took stock off the quantity, so the store does not count
    the shelf again and `netted_by_erp` is set.
    """

    kind = "erp_pr"
    title = "ERP purchase requisitions (one row per requisition line)"
    table = "material_requirement"
    columns = (
        ("pr_no", "text"),
        ("line_no", "text"),
        ("item_code", "text"),
        ("qty", "numeric"),
        ("unit", "text"),
        ("need_by", "date"),
        ("location_code", "text"),
        ("department_code", "text"),
        ("basis", "text"),
        ("status", "text"),
    )
    required = ("pr_no", "line_no", "item_code", "qty", "need_by")
    optional = frozenset({"unit", "location_code", "department_code", "basis", "status"})
    key = ("source_kind", "source_doc_no", "line_key")
    compared = ("item_code", "qty", "unit", "need_by", "location_code", "basis", "status")
    fixed = ("item_code", "location_code")
    example = ("PR-4711", "10", "RM-01", "150", "NOS", "2026-12-12", "", "PRD", "gross", "")

    def check(self, row: dict[str, Any], ref: Reference) -> str | None:
        department = row.get("department_code")
        if department and department not in ref.departments:
            return f"department_code '{department}' is not a department of the company"
        return check_status(row) or ref.check_location(row) or ref.check_material(row)

    def doc(self, row: dict[str, Any]) -> tuple[str, str | None]:
        return row["pr_no"], row["line_no"]

    def label(self, row: dict[str, Any]) -> str:
        return f"{row['pr_no']} line {row['line_no']}"

    def fixed_reason(self, row: dict[str, Any], changed: list[str]) -> str:
        return f"{', '.join(changed)} cannot change: cancel the requisition line and send a new line number"

    def record(self, row: dict[str, Any], ref: Reference) -> dict[str, Any]:
        unit = row.get("unit") or ref.items[row["item_code"]][1]
        basis = row.get("basis") or "gross"
        return {
            "source_kind": "erp_pr",
            "source_doc_no": row["pr_no"],
            "line_key": row["line_no"],
            "demand_key": f"erp_pr:{row['pr_no']}:{row['line_no']}",
            "requirement_kind": "stock",
            "netted_by_erp": basis == "net",
            "production_order_id": None,
            "item_code": row["item_code"],
            "qty": row["qty"],
            "unit": unit,
            "base_qty": ref.base_qty(row["item_code"], unit, row["qty"]),
            "need_by": row["need_by"],
            "location_code": ref.location(row),
            "department_code": row.get("department_code"),
            "basis": basis,
            "status": status_of(row),
        }


class SalesOrders(DemandFile):
    """Customer orders for finished products, the main demand: each line is routed by how its product is fulfilled
    (`item.make_or_buy`, requests/sales_orders.py) into a production order, a purchase or a subcontract order."""

    kind = "sales_order"
    title = "Sales orders (one row per product of an order: made, bought or subcontracted)"
    table = "product_demand"
    columns = (
        ("order_no", "text"),
        ("customer", "text"),
        ("product_code", "text"),
        ("qty", "numeric"),
        ("need_date", "date"),
        ("location_code", "text"),
        ("status", "text"),
    )
    required = ("order_no", "product_code", "qty", "need_date", "location_code")
    optional = frozenset({"customer", "status"})
    key = ("kind", "doc_no", "product_code")
    compared = ("customer", "qty", "need_by", "location_code", "status")
    fixed = ("location_code",)
    example = ("SO-1001", "Sahyadri Pump Distributors", "FG-01", "60", "2026-12-10", "PLT-CKN", "")

    def check(self, row: dict[str, Any], ref: Reference) -> str | None:
        place = row["location_code"]
        if place not in ref.locations:
            return f"Location code '{place}' is not a location of the company."
        if place not in ref.stock_locations:
            return f"Location {place} does not hold stock: a sales order ships from a stock location."
        if status_of(row) != "cancelled" and (reason := ref.check_material({"item_code": row["product_code"]})):
            return reason.replace("Item code", "Product code")
        return check_status(row)

    def doc(self, row: dict[str, Any]) -> tuple[str, str | None]:
        return row["order_no"], row["product_code"]

    def fixed_reason(self, row: dict[str, Any], changed: list[str]) -> str:
        return f"{', '.join(changed)} cannot change: cancel {self.label(row)} and send a new order line"

    def reopen_reason(self, row: dict[str, Any]) -> str:
        return f"{self.label(row)} is cancelled and is not reopened; send a new order number"

    def record(self, row: dict[str, Any], ref: Reference) -> dict[str, Any]:
        return {
            "kind": "sales_order",
            "doc_no": row["order_no"],
            "product_code": row["product_code"],
            "customer": row.get("customer"),
            "qty": row["qty"],
            "need_by": row["need_date"],
            "period": None,
            "location_code": row["location_code"],
            "status": row.get("status"),
        }


class DemandPlans(DemandFile):
    """The demand plan: how many of a product a month is expected to need."""

    kind = "demand_plan"
    title = "Demand plan (one row per product and month)"
    table = "product_demand"
    columns = (
        ("plan_no", "text"),
        ("product_code", "text"),
        ("qty", "numeric"),
        ("period", "text"),
        ("status", "text"),
    )
    required = ("plan_no", "product_code", "qty", "period")
    optional = frozenset({"status"})
    key = ("kind", "doc_no", "product_code")
    compared = ("qty", "period", "status")
    example = ("DP-2026-12", "FG-02", "100", "2026-12", "approved")

    def doc(self, row: dict[str, Any]) -> tuple[str, str | None]:
        return row["plan_no"], row["product_code"]

    def check(self, row: dict[str, Any], ref: Reference) -> str | None:
        if not _PERIOD.fullmatch(row["period"]):
            return f"period '{row['period']}' is not a month like 2026-12"
        return None

    def record(self, row: dict[str, Any], ref: Reference) -> dict[str, Any]:
        return {
            "kind": "demand_plan",
            "doc_no": row["plan_no"],
            "product_code": row["product_code"],
            "customer": None,
            "qty": row["qty"],
            "need_by": None,
            "period": row["period"],
            "status": row.get("status"),
        }


class JoinerKits(DemandFile):
    """An office's "materials per joiner": what each kind of new joiner gets (a laptop, a monitor, a licence)."""

    kind = "joiner_kit"
    title = "Joiner kits (one row per item of a kit)"
    table = "joiner_kit"
    columns = (("kit", "text"), ("item_code", "text"), ("qty", "numeric"), ("unit", "text"))
    required = ("kit", "item_code", "qty")
    optional = frozenset({"unit"})
    key = ("kit", "item_code")
    compared = ("qty", "unit")
    changeable = False  # a kit already used by joiner plans is not changed under them
    example = ("machinist", "SP-02", "10", "")

    def doc(self, row: dict[str, Any]) -> tuple[str, str | None]:
        return row["kit"], row["item_code"]

    def check(self, row: dict[str, Any], ref: Reference) -> str | None:
        return ref.check_material(row)

    def record(self, row: dict[str, Any], ref: Reference) -> dict[str, Any]:
        unit = row.get("unit") or ref.items[row["item_code"]][1]
        return {
            "kit": row["kit"],
            "item_code": row["item_code"],
            "qty": row["qty"],
            "unit": unit,
            "base_qty": ref.base_qty(row["item_code"], unit, row["qty"]),
        }

    def accepted(self, rec: dict[str, Any], ref: Reference) -> None:
        ref.kits.setdefault(rec["kit"], []).append((rec["item_code"], rec["base_qty"]))


class JoinerPlans(DemandFile):
    """New joiners: how many join a department with which kit from when. Each row becomes the items (and licences) of its
    kit times the number of joiners, needed by the start date and charged to the joiner's department; a plan's rows for
    one department become one material request."""

    kind = "joiner_plan"
    title = "Joiner plan (one row per department, kit and start date)"
    table = "material_requirement"
    columns = (
        ("plan_no", "text"),
        ("department", "text"),
        ("kit", "text"),
        ("count", "numeric"),
        ("start_date", "date"),
        ("location_code", "text"),
        ("status", "text"),
    )
    required = ("plan_no", "department", "kit", "count", "start_date")
    optional = frozenset({"location_code", "status"})
    key = ("source_kind", "source_doc_no", "line_key")
    compared = ("item_code", "qty", "need_by", "location_code", "department_code", "status")
    fixed = ("location_code",)
    qty_column = "count"
    example = ("JP-2026-12", "PRD", "machinist", "2", "2026-12-01", "", "")

    def doc(self, row: dict[str, Any]) -> tuple[str, str | None]:
        return f"{row['plan_no']}/{row['department']}", f"{row['kit']}/{row['start_date'].isoformat()}"

    def label(self, row: dict[str, Any]) -> str:
        return f"{row['plan_no']} {row['department']} {row['kit']} from {row['start_date'].isoformat()}"

    def fixed_reason(self, row: dict[str, Any], changed: list[str]) -> str:
        return f"{', '.join(changed)} cannot change: cancel the row and send a new one"

    def reopen_reason(self, row: dict[str, Any]) -> str:
        return f"{self.label(row)} is cancelled and is not reopened; send a new row"

    def check(self, row: dict[str, Any], ref: Reference) -> str | None:
        if row["count"] != row["count"].to_integral_value():
            return f"count {row['count']} must be a whole number of people"
        if row["department"] not in ref.departments:
            return f"department '{row['department']}' is not a department of the company"
        if row["kit"] not in ref.kits:
            return f"kit '{row['kit']}' is not in joiner_kit: load the kits first"
        return check_status(row) or ref.check_location(row)

    def records(self, row: dict[str, Any], ref: Reference) -> list[dict[str, Any]]:
        return [
            {
                "source_kind": "joiner",
                "source_doc_no": f"{row['plan_no']}/{row['department']}",
                "line_key": f"{row['kit']}/{row['start_date'].isoformat()}/{item}",
                "demand_key": f"joiner:{row['plan_no']}/{row['department']}:"
                f"{row['kit']}/{row['start_date'].isoformat()}/{item}",
                "requirement_kind": "stock",
                "production_order_id": None,
                "item_code": item,
                "qty": per_joiner * row["count"],
                "unit": ref.items[item][1],
                "base_qty": ref.base_qty(item, ref.items[item][1], per_joiner * row["count"]),
                "need_by": row["start_date"],
                "location_code": ref.location(row),
                "department_code": row["department"],
                "status": status_of(row),
            }
            for item, per_joiner in ref.kits[row["kit"]]
        ]


# in the order they are read: production order headers before their lines, kits before the joiners who get them
KINDS: dict[str, DemandFile] = {
    k.kind: k
    for k in (
        ProductionOrders(), ProductionOrderLines(), MrpResults(), ErpPurchaseRequests(), SalesOrders(), DemandPlans(),
        JoinerKits(), JoinerPlans(),
    )
}  # fmt: skip


class ErpGoodsReceipts(DemandFile):
    """A client ERP's receipts (block 9, D-20): our template's columns, listed with the demand templates. Its loading is
    `receiving/erp_receipts.py`, not the demand import (a receipt is a goods receipt, not demand)."""

    kind = "goods_receipt"
    title = "Goods receipts from the ERP (one row per receipt line)"
    table = "goods_receipt"
    columns = (
        ("erp_receipt_no", "text"),
        ("erp_line", "text"),
        ("po_no", "text"),
        ("po_line_no", "integer"),
        ("received_on", "date"),
        ("qty_received", "numeric"),
        ("qty_rejected", "numeric"),
        ("reject_reason", "text"),
        ("challan", "text"),
        ("received_by", "text"),
        ("serials", "text"),
        ("reverses", "text"),
    )
    required = ("erp_receipt_no", "erp_line")
    receipt_columns: ClassVar[tuple[str, ...]] = (*required, "po_no", "po_line_no", "received_on", "qty_received")
    key = ("external_ref", "external_line")
    compared = ("qty_received", "qty_rejected")
    example = ("ERP-GR-7001", "1", "PO-CKN-2627-00001", "1", "2026-12-07", "60", "", "", "DC/7001", "erp.user", "", "")

    def doc(self, row: dict[str, Any]) -> tuple[str, str | None]:
        return str(row["erp_receipt_no"]), str(row["erp_line"])


ERP_RECEIPT = ErpGoodsReceipts()
# every kind of file we give a template for: the demand files and the ERP's receipts
TEMPLATES: dict[str, DemandFile] = {**KINDS, ERP_RECEIPT.kind: ERP_RECEIPT}
