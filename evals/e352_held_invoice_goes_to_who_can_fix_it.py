"""E352: a held invoice is one task for the person who can fix it (owner, 9 December 2026).

The decision: a held invoice goes to whoever can fix it, as one task.
- price above the order: the purchase order's buyer;
- service not confirmed: the requester who asked for the service;
- goods late (the delivery date has passed): the buyer;
- goods shipped (the supplier's dispatch note) but not received: Operations, the people who receive.

Oracle: for each cause the eval makes a real order and a real invoice for it through the public API (the price case after
the goods are in, the service case on a contract service, the late case on a business day after the delivery date, the
shipped case after the supplier accepted the order and recorded its dispatch from its link). The right person is worked
out here from the company's own files and the order's own record (the order's buyer, the person who typed the request,
the people whose role is operations in `master/user_role.csv`), never from the platform. Every task still open that names
the invoice is read: there must be exactly one, given to that person and to nobody else (Finance included), and looking
at the invoice again (matching it again) must not make a second.
"""

from datetime import timedelta
from typing import Any

import g9
from g9 import Apex
from lib import Outcome
from sqlalchemy import text

ID = "E352"
TITLE = "A held invoice is one task for whoever can fix it: the buyer, the requester or Operations"
REQUIREMENT = (
    "Owner, 9 Dec 2026: a held invoice goes to whoever can fix it, as one task: price above the order to the PO's "
    "buyer; service not confirmed to the requester; goods late to the buyer; goods shipped (dispatch note) but not "
    "received to Operations"
)
PREFIX = "e352"


def run(ctx: Any) -> Outcome:
    return g9.run_in_company(PREFIX, _run)


def plant_service(co: Apex) -> None:
    """A service the company buys on its rate contract (planted as the owner: the dataset has no contract service)."""
    with g9.lib.owner_session(co.slug) as s:
        s.execute(
            text(
                "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price, "
                "gst_rate_before, gst_rate_after, default_gl, kind) values "
                "('E352-SV', 'E352 calibration visit', 'SRV', 'OTH', 'OTH', true, false, 9000, 18, 18, '5240', 'service')"
            )
        )
        s.execute(
            text(
                "insert into price_record (supplier_code, item_code, contract_code, uom, price, min_qty, valid_from, "
                "valid_to, lead_days) values ('SUP-001', 'E352-SV', 'CNT-0001', 'OTH', 9000, 1, '2026-04-01', "
                "'2027-03-31', 5)"
            )
        )
        s.commit()


def service_order(co: Apex) -> tuple[str, str]:
    """Operations asks for the service, the buyer finds the supplier: the contract order. Returns (order, request)."""
    ops, buyer = co.who("Operations"), co.who("Buyer")
    r = co.call(ops, "POST", "/api/requisitions", {
        "lines": [{"item_code": "E352-SV", "qty": "1"}], "need_by": "2026-12-15", "location": "PLT-CKN",
        "reason": "E352 service"})  # fmt: skip
    request = str(r.json()["id"])
    co.call(ops, "POST", f"/api/requisitions/{request}/submit", {})
    co.work()
    co.call(buyer, "POST", f"/api/requisitions/{request}/source", {})
    co.work()
    orders = co.q("select no from po where request_no = :r", r=request)
    assert orders, f"no order for the service request {request}"
    return str(orders[0][0]), request


def judge(
    co: Apex,
    check: g9.Check,
    out: Outcome,
    label: str,
    invoice: str,
    want: set[str],
    reason_words: str,
) -> None:
    """One task, open, for one of the people in `want` and nobody else."""
    row = co.invoice_row(invoice)
    check(
        row.get("status") == "blocked",
        f"{label}: {invoice} is '{row.get('status')}', a held invoice was wanted",
    )
    tasks = co.open_tasks_for(invoice)
    who = [t["person"] for t in tasks]
    check(
        len(tasks) == 1,
        f"{label}: {len(tasks)} open tasks name {invoice} ({[t['title'] for t in tasks]}); exactly one is wanted",
    )
    check(
        bool(tasks) and all(p in want for p in who),
        f"{label}: the task is given to {[co.name_of(p) if p else None for p in who]}; it belongs to "
        f"{sorted(co.name_of(c) for c in want)}",
    )
    check(
        co.who("Finance") not in who,
        f"{label}: the task is given to Finance, who cannot fix it",
    )
    again = co.call(co.who("Finance"), "POST", f"/api/invoices/{invoice}/rematch", {})
    check(
        again.status_code == 200,
        f"{label}: matching {invoice} again answered {again.status_code}",
    )
    co.work()
    after = co.open_tasks_for(invoice)
    check(
        [t["id"] for t in after] == [t["id"] for t in tasks],
        f"{label}: looking at {invoice} again changed its tasks: {[t['title'] for t in after]}",
    )
    out.metrics[label] = (
        f"{reason_words}: {[co.name_of(p) if p else None for p in who]}"
    )


def _run(co: Apex, out: Outcome, check: g9.Check, box: Any) -> None:
    co.autopilot_off()
    ops, buyer = co.who("Operations"), co.who("Buyer")
    operations_people = {
        r["user_code"]
        for r in co.rows("master", "user_role")
        if r["role"] == "operations"
    }
    check(
        bool(operations_people) and ops in operations_people,
        f"the company's files do not make {ops} an operations person",
    )

    # ---- four orders, all made on the pinned day ----------------------------------------------------------------------
    po_price = co.reorder_po("RM-01", 20)
    po_late = co.reorder_po("RM-02", 20)
    po_ship = co.reorder_po("RM-03", 20)
    plant_service(co)
    po_service, request = service_order(co)
    check(
        co.one("select buyer from po where no = :p", p=po_price) == buyer,
        "the order's buyer is not the Buyer; the eval cannot tell who is right",
    )
    asker = co.one("select requester from request where no = :r", r=request)

    # ---- price above the order (goods all in, so the price is the only fault) -------------------------------------------
    line = co.po_line(po_price)
    got = co.receive(po_price, line["qty"], by=ops)
    check(
        got.status_code == 200,
        f"receiving {po_price} answered {got.status_code} {got.text[:160]}",
    )
    price = (line["unit_price"] * 11 / 10).quantize(g9.CENT)
    inv_price = co.invoice(po_price, line["qty"], price, "E352-PRICE")["invoice"]
    judge(
        co,
        check,
        out,
        "price above the order",
        inv_price,
        {co.one("select buyer from po where no = :p", p=po_price)},
        "the PO's buyer",
    )

    # ---- service not confirmed --------------------------------------------------------------------------------------------
    sline = co.po_line(po_service)
    inv_service = co.invoice(
        po_service, sline["qty"], sline["unit_price"], "E352-SERVICE"
    )["invoice"]
    judge(
        co,
        check,
        out,
        "service not confirmed",
        inv_service,
        {asker or ops},
        "the requester",
    )

    # ---- goods shipped, not received -------------------------------------------------------------------------------------
    sl = co.po_line(po_ship)
    accepted = co.supplier_accept(po_ship)
    check(
        accepted.status_code == 200,
        f"the supplier's acceptance of {po_ship} answered {accepted.status_code}",
    )
    shipped = co.supplier_dispatch(po_ship, sl["qty"], g9.TODAY - timedelta(days=1))
    check(
        shipped.status_code == 200,
        f"the supplier's dispatch note for {po_ship} answered {shipped.status_code}",
    )
    check(
        co.one("select count(*) from dispatch_note where po_no = :p", p=po_ship) == 1,
        f"no dispatch note was recorded for {po_ship}",
    )
    inv_ship = co.invoice(po_ship, sl["qty"], sl["unit_price"], "E352-SHIPPED")[
        "invoice"
    ]
    judge(
        co,
        check,
        out,
        "goods shipped, not received",
        inv_ship,
        operations_people,
        "Operations",
    )
    got = co.receive(po_ship, sl["qty"], by=ops)
    check(got.status_code == 200, f"receiving {po_ship} answered {got.status_code}")
    co.work()
    check(
        not co.open_tasks_for(inv_ship),
        f"{inv_ship}: the task stays open after the goods were received",
        "medium",
    )

    # ---- goods late: the delivery date has passed, nothing shipped -----------------------------------------------------
    ll = co.po_line(po_late)
    late_day = ll["need_by"] + timedelta(days=2)
    with g9.pinned(late_day):
        inv_late = co.invoice(po_late, ll["qty"], ll["unit_price"], "E352-LATE")[
            "invoice"
        ]
        judge(
            co,
            check,
            out,
            "goods late",
            inv_late,
            {co.one("select buyer from po where no = :p", p=po_late)},
            "the buyer",
        )
    out.metrics["checks"] = check.done
    out.notes.append(
        "Orders are bought through the stock-level run with the Autopilot off; the service and its contract price are "
        "planted as the owner. The supplier answers through the link in its order mail (a code mailed to it, then the "
        "acceptance and the dispatch). The tasks are read from the task table (kind-agnostic: any open task naming the invoice)."
    )
