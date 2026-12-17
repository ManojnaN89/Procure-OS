"""Short, grounded replies for stock questions and when chat falls back to the facts."""

from typing import Any

from p2p.formulas.words import count

MAX_TABLE_ROWS = 8
Columns = tuple[tuple[str, str], ...]


def _cell(value: Any) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return " ".join(str(value).split()).replace("|", " / ") if value is not None else "—"


def _status(value: Any) -> str:
    return {"submitted": "waiting for approval", "part_received": "partly received"}.get(
        value, _cell(value).replace("_", " ")
    )


def _table(columns: Columns, records: list[dict[str, Any]]) -> str:
    if not records:
        return ""
    lines = [
        "| " + " | ".join(label for _, label in columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    for row in records[:MAX_TABLE_ROWS]:
        cells = [_status(row.get(key)) if key == "status" else _cell(row.get(key)) for key, _ in columns]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def stock_reply(result: dict[str, Any]) -> str:
    if message := result.get("refusal") or result.get("error"):
        return _cell(message)
    stock = result["stock"]
    place = result.get("place")
    where = f" at {_cell(place)}" if place else ""
    below = result["below_reorder"]
    if not stock:
        return f"No stocked items are below their reorder points{where}." if below else f"I found no stock{where}."

    total = result["count"]
    quantities: Columns
    if below:
        intro = (
            f"{count(total, 'item' if place else 'stock line')} "
            f"{'is' if total == 1 else 'are'} below the reorder point{where}."
        )
        quantities = (
            ("on_hand", "On hand"),
            ("unreserved", "Unreserved"),
            ("reorder_point", "Reorder point"),
            ("below_by", "Below by"),
        )
    else:
        if total == 1 and place:
            line = stock[0]
            usable = f"{line['on_hand']} {line['uom'] or ''}".strip()
            intro = f"{_cell(line['item'])} has {usable} of usable stock{where}."
        else:
            intro = f"I found usable stock records for {count(total, 'item' if place else 'stock line')}{where}."
        quantities = (("on_hand", "Usable"), ("available", "Free to use"), ("on_order", "On order"))
    columns: Columns = (("item", "Item"), ("code", "Code"))
    if not place:
        columns += (("place", "Location"),)
    if total > MAX_TABLE_ROWS:
        intro += f" Showing the first {MAX_TABLE_ROWS}."
    return intro + "\n\n" + _table((*columns, *quantities, ("uom", "Unit")), stock)


def document_reply(ref: str, values: dict[str, Any]) -> str:
    status = _status(values["status"])
    details = (("due_date", "Quotes due"), ("next_delivery_date", "Next delivery"), ("sent_at", "Sent"))
    table = _table(tuple((key, label) for key, label in details if values.get(key)), [values])
    return f"{ref} is {status}." + (f"\n\n{table}" if any(values.get(k) for k, _ in details) else "")


_ORDERS = (("no", "Order"), ("supplier", "Supplier"), ("status", "Status"), ("total", "Total"))
_REQUESTS = (("no", "Request"), ("status", "Status"), ("title", "Title"), ("amount", "Amount"))
_LINES = (("item", "Item"), ("qty", "Quantity"), ("uom", "Unit"))

_READ_TABLES: dict[str, tuple[str, str, Columns]] = {
    "invoice_blocks": (
        "blocked_invoices",
        "blocked invoices",
        (
            ("id", "Invoice"),
            ("supplier", "Supplier"),
            ("cause", "Cause"),
            ("reason", "Detail"),
            ("next_action", "Next action"),
        ),
    ),
    "payments_due": (
        "payments_due",
        "payments due",
        (
            ("invoice", "Invoice"),
            ("po_no", "Order"),
            ("supplier", "Supplier"),
            ("pay_by", "Pay by"),
            ("net", "Net payable"),
        ),
    ),
    "msme_deadlines": (
        "msme_invoices",
        "invoices near or past their MSME deadline",
        (
            ("invoice", "Invoice"),
            ("supplier", "Supplier"),
            ("deadline", "Deadline"),
            ("days_late", "Days late"),
        ),
    ),
    "production_readiness": (
        "production_plans",
        "production plans",
        (
            ("plan_no", "Plan"),
            ("material_request", "Material request"),
            ("need_by", "Need by"),
            ("ready", "Ready"),
            ("on_order", "On order"),
            ("short", "Short"),
        ),
    ),
    "automation_levels": (
        "automation_levels",
        "automation settings",
        (
            ("label", "Action"),
            ("level", "Level"),
            ("value_cap", "Value cap"),
        ),
    ),
}


def _reply(name: str, result: dict[str, Any]) -> str:
    if name == "stock_status":
        return stock_reply(result)
    if message := result.get("error"):
        return _cell(message).rstrip(".") + "."
    if name in _READ_TABLES:
        key, label, columns = _READ_TABLES[name]
        table = _table(columns, result[key])
        if name == "payments_due":
            held = _table((("item", "Held item"), ("reason", "Reason")), result["held"])
            if held:
                table = "\n\n".join(filter(None, (table, "Held back", held)))
        if name == "automation_levels" and result["emergency_stop"]:
            table = f"The emergency stop is on.\n\n{table}"
        return table or f"I found no {label}."
    if name == "find_records":
        if "matching_suppliers" in result:
            return (
                _table((("code", "Code"), ("supplier", "Supplier")), result["matching_suppliers"])
                or "No matching suppliers."
            )
        return (
            _table((("no", "RFQ"), ("item", "Item"), ("status", "Status")), result["matching_rfqs"])
            or "No matching RFQs."
        )
    if name == "deliveries":
        if "delivery_risks" in result:
            return (
                _table((("no", "Order"), ("supplier", "Supplier"), ("reason", "Reason")), result["delivery_risks"])
                or "No deliveries at risk."
            )
        return (
            _table((("no", "Order"), ("supplier", "Supplier"), ("item", "Item"), ("due", "Due")), result["arrivals"])
            or "No goods due this week."
        )
    if name in {"company_readiness", "monthly_price_variance"}:
        return _table(
            (("fact", "Fact"), ("value", "Value")),
            [
                {"fact": key.replace("_", " ").capitalize(), "value": value}
                for key, value in result.items()
                if isinstance(value, (str, bool, int))
            ],
        )
    if name == "get_order":
        return "\n\n".join(
            filter(
                None,
                (
                    f"Order {result['no']} is with {result['supplier']}.",
                    _table((*_ORDERS[2:], ("total_tax", "Tax"), ("next_delivery_date", "Next delivery")), [result]),
                    _table(
                        (*_LINES, ("unit_price", "Unit price"), ("need_by", "Need by"), ("due", "Delivery date")),
                        result["lines"],
                    ),
                ),
            )
        )
    if name == "get_request":
        return "\n\n".join(
            filter(
                None,
                (
                    f"Request {result['no']} is {_status(result['status'])}.",
                    _table(
                        (("item", "Item"), ("qty", "Quantity"), ("uom", "Unit"), ("est_price", "Estimated price")),
                        result["lines"],
                    ),
                    _table(_ORDERS, result.get("orders", [])),
                ),
            )
        )
    if name == "get_rfq":
        return "\n\n".join(
            filter(
                None,
                (
                    f"Quotation request {result['no']} is {_status(result['status'])}.",
                    _table((("name", "Supplier"), ("invited", "Invited"), ("replied", "Replied")), result["suppliers"]),
                    _table(
                        (("item", "Item"), ("supplier_code", "Supplier"), ("unit_price", "Unit price")),
                        result["quotes"],
                    ),
                ),
            )
        )
    if name == "get_supplier":
        return f"{result['name']} is {_cell(result['status'])}.\n\n" + _table(
            (("id", "Code"), ("category", "Category"), ("email", "Email"), ("total_spend", "Total ordered")), [result]
        )
    if name == "compare_supplier_prices":
        cheapest = result["lowest_price"]
        unit = _cell(result["unit"])
        summary = f"{cheapest['supplier']} has the lowest price on file for {result['item']} at {cheapest['price']} per {unit}."
        if next_supplier := result.get("next_supplier"):
            summary += (
                f" The next supplier is {next_supplier['supplier']}, {result['difference_per_unit']} more per {unit}."
            )
        return (
            summary
            + "\n\n"
            + _table(
                (
                    ("supplier", "Supplier"),
                    ("price", "Unit price"),
                    ("source", "Source"),
                    ("min_qty", "Minimum quantity"),
                ),
                result["prices"],
            )
        )
    if name == "my_pending_work":
        tables = [
            _table(_REQUESTS, result.get("requests_waiting_for_my_approval", [])),
            _table(_ORDERS, result.get("orders_waiting_for_my_approval", [])),
            _table(
                (("no", "Quotation request"), ("quotes", "Quotes")),
                result.get("quotation_requests_with_quotes_to_award", []),
            ),
        ]
        if replies := result.get("supplier_replies_to_review"):
            tables.append(f"{count(replies, 'supplier reply', 'supplier replies')} to review.")
        return "\n\n".join(filter(None, tables)) or "I found no work waiting for you."
    key, columns = ("requests", _REQUESTS) if name == "find_requests" else ("orders", _ORDERS)
    if key == "orders":
        columns = (("no", "Order"), ("supplier_code", "Supplier code"), *_ORDERS[2:])
    total = result.get("count_matching", 0)
    table = _table(columns, result.get(key, []))
    if not table:
        return f"I found no matching {key}."
    shown = min(total, MAX_TABLE_ROWS)
    intro = f"I found {count(total, key.removesuffix('s'))}."
    if total > shown:
        intro += f" Showing the first {shown}."
    return f"{intro}\n\n{table}"


def facts_reply(steps: list[tuple[str, Any]]) -> str:
    replies = (_reply(name, r) for name, r in steps if isinstance(r, dict) and r and "refusal" not in r)
    return "\n\n".join(dict.fromkeys(replies))
