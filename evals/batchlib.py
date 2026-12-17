"""Shared steps of the WP15 evals (E241-E245): a company made from the dataset, an order planted and sent, and the small
calls the batch evals make. The oracle of each eval stays in that eval: this module only drives the platform.

Why a planted order: the evals need a receipt of an item the eval controls (its batch, its dates), and walking the whole
request-to-order flow would buy nothing that E06/E33 do not already prove. The order is planted the way the earlier evals
plant the dataset's own orders: the rows of a sent order and the request it came from, nothing else.
"""

from decimal import Decimal
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import block1 as b
import env
import lib
from sqlalchemy import text

ROLES = ("Store", "Quality", "Buyer", "Approver", "Admin", "Requester")


class Shop:
    """A company from the dataset with its masters and stock, a login per role, and the batch evals' calls."""

    def __init__(self, prefix: str, client: Any) -> None:
        self.world = lib.build_world(prefix)
        self.slug = self.world.slug
        self.db = self.world.db
        self.client = client
        self.location = lib.location()
        self.item = lib.rows("master", "item")[0]["code"]
        self.folder = Path(mkdtemp(prefix=f"{prefix}_demand_"))

    # ---- people ----
    def headers(self, role: str) -> dict[str, str]:
        return self.world.headers(role)

    def call(self, role: str, method: str, path: str, body: Any = None) -> Any:
        return self.client.request(method, path, json=body, headers=self.headers(role))

    # ---- reading ----
    def q(self, sql: str, **params: Any) -> list[Any]:
        self.db.expire_all()
        return [tuple(r) for r in self.db.execute(text(sql), params)]

    def one(self, sql: str, **params: Any) -> Any:
        rows = self.q(sql, **params)
        return rows[0][0] if rows else None

    # ---- set-up ----
    def mark_batch(self, item: str, *, certificate: str | None = None, inspection: bool = False) -> None:
        """The per-item flag: this item is kept by batch (and, when named, its category requires a certificate)."""
        self.db.execute(
            text("update item set batch_controlled = true, inspection_required = :i where code = :c"),
            {"i": inspection, "c": item},
        )
        if certificate:
            self.db.execute(
                text("update item_category set certificate_required = true where code = :c"), {"c": certificate}
            )
        self.db.commit()

    def empty_stock(self, item: str, location: str | None = None) -> None:
        """Make the books say nothing is on the shelf (a count), so the eval's own batches are all there is; the
        safety stock is taken away too, as E70's own eval sets it."""
        loc = location or self.location
        self.db.execute(
            text("update item_location set safety_stock = null where item_code = :i and location_code = :l"),
            {"i": item, "l": loc},
        )
        self.db.commit()
        on_hand = b.D(self.one("select on_hand from stock_level where item_code = :i and location_code = :l",
                               i=item, l=loc))  # fmt: skip
        if on_hand:
            r = self.call(
                "Store", "POST", "/api/inventory/count",
                {"item_code": item, "location": loc, "counted": "0", "reason": "eval: the batches are the stock"},
            )  # fmt: skip
            assert r.status_code == 200, r.text

    def plant_order(self, item: str, qty: str, price: str, need_by: str, *, no: str) -> tuple[str, int]:
        """A sent order of one line, with the request line it came from (as the dataset's own orders read)."""
        supplier = lib.rows("master", "supplier")[0]["code"]
        loc = self.location
        self.db.execute(
            text(
                "insert into request (no, ship_to_location, type, channel, status, total_value) "
                "values (:r, :l, 'goods', 'form', 'approved', :t)"
            ),
            {"r": f"REQ-{no}", "l": loc, "t": Decimal(price) * Decimal(qty)},
        )
        self.db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, need_by, status) "
                "values (:r, 1, :i, :q, 'NOS', :n, 'ordered')"
            ),
            {"r": f"REQ-{no}", "i": item, "q": Decimal(qty), "n": need_by},
        )
        self.db.execute(
            text(
                "insert into po (no, supplier_code, ship_to_location, request_no, status, buyer, taxable, total) "
                "values (:p, :s, :l, :r, 'sent', 'EVAL-BUYER', :t, :t)"
            ),
            {"p": no, "s": supplier, "l": loc, "r": f"REQ-{no}", "t": Decimal(price) * Decimal(qty)},
        )
        self.db.execute(
            text(
                "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
                "base_qty, unit_price, gst_rate, taxable, source, source_ref, status, need_by) values "
                "(:p, 1, :r, 1, :i, :d, :q, 'NOS', :q, :u, 18, :t, 'contract', 'CNT-EVAL', 'open', :n)"
            ),
            {
                "p": no,
                "r": f"REQ-{no}",
                "i": item,
                "d": item,
                "q": Decimal(qty),
                "u": Decimal(price),
                "t": Decimal(price) * Decimal(qty),
                "n": need_by,
            },
        )
        self.db.commit()
        return no, 1

    # ---- the calls ----
    def receive(self, po: str, line: int, qty: str, *, batch: str | None = None, mfg: str | None = None,
                expiry: str | None = None, role: str = "Store") -> Any:  # fmt: skip
        body: dict[str, Any] = {"line_no": line, "qty_received": qty}
        if batch:
            body["batch_no"] = batch
        if mfg:
            body["mfg_date"] = mfg
        if expiry:
            body["expiry_date"] = expiry
        return self.call(role, "POST", f"/api/purchase-orders/{po}/receive", {"lines": [body]})

    def lots(self, item: str, role: str = "Store") -> dict[str, dict[str, Any]]:
        r = self.call(role, "GET", f"/api/inventory/batches?item_code={item}")
        assert r.status_code == 200, r.text
        return {str(ln["batch_no"]): ln for ln in b.js(r).get("batches") or []}

    def issue(self, item: str, qty: str, role: str = "Store") -> Any:
        return self.call(role, "POST", "/api/inventory/issue",
                         {"item_code": item, "location": self.location, "qty": qty})  # fmt: skip

    def orders(self, orders: dict[str, tuple[str, list[tuple[str, str]]]]) -> None:
        """The ERP's production orders, imported (a header file and its component lines)."""
        from p2p.requests import demand

        folder = self.folder / str(len(list(self.folder.glob("*"))))
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "production_order.csv").write_text(
            "order_no,product_code,qty,need_by\n"
            + "".join(f"{no},FG-01,1,{need_by}\n" for no, (need_by, _) in orders.items()),
            encoding="utf-8",
        )
        (folder / "production_order_line.csv").write_text(
            "order_no,item_code,qty\n"
            + "".join(f"{no},{item},{qty}\n" for no, (_, lines) in orders.items() for item, qty in lines),
            encoding="utf-8",
        )
        report = demand.import_demand(self.db, folder)
        assert report.rejected == [], report.rejected[:3]

    def store_check(self, role: str = "Store") -> list[dict[str, Any]]:
        r = self.call(role, "POST", "/api/material-requests/check", {})
        assert r.status_code == 200, r.text
        got = self.call(role, "GET", "/api/store-checks")
        assert got.status_code == 200, got.text
        return b.js(got) or []

    def confirm(self, check_no: str, role: str = "Store") -> Any:
        return self.call(role, "POST", f"/api/store-checks/{check_no}/confirm", {})


def cleanup(prefix: str) -> None:
    env.forget_tenants(prefix)
