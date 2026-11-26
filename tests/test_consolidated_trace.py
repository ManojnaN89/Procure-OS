"""A consolidated order traced both ways, and every reader that used to assume one request per order line (WP10, A11.6).

The worked three-line group (60 by 5 Dec, 50 by 10 Dec, 100 by 15 Dec) is confirmed as option B: one 210-unit order line
at 36.10 serving PR-1, PR-2 and PR-3. The tests prove the order trace names all three sources with what each has received
and been invoiced for, the trace from any one request finds the same order and its own source, the control tower, the
assistant, the budget check and the exceptions screen count every request the order serves, and a single-source order
(option C, one line per delivery date) reads exactly as it did before.

The receipt's per-source figures (`po_line_source.received_qty`) are posted by A11.5's receipt service. Until that lands
here, the test applies the engine's own rule (`formulas.sources.spread`) to get them: the trace then reads what the
sources carry.
"""

from datetime import date
from decimal import Decimal

from p2p.agents import assistant
from p2p.agents.assistant import ByNumber
from p2p.approvals import budget
from p2p.formulas import sources as fs
from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.kpis import working_days_between
from p2p.invoices import trace
from p2p.orders import dispatch, workflow
from p2p.platform import control_tower, exceptions, reference, sod, workspace_api
from p2p.receiving import goods
from p2p.sourcing import consolidation
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_consolidation_confirm import (  # noqa: F401 - the same three-line world
    _buyer,
    _proposal,
    shop,
)
from test_sourcing import outbox  # noqa: F401 - the mail server, stood in

D = Decimal
TODAY = date(2026, 11, 25)
NEEDS = {
    "PR-1": date(2026, 12, 5),
    "PR-2": date(2026, 12, 10),
    "PR-3": date(2026, 12, 15),
}
QTY = {"PR-1": D("60"), "PR-2": D("50"), "PR-3": D("100")}


def _confirmed(db: Session) -> dict:
    """The group confirmed as option B: one order, one 210-unit line, three sources."""
    proposal_id = _proposal(db)
    consolidation.confirm(db, _buyer(db), proposal_id, "B", None)
    return dict(db.execute(text("select * from po")).mappings().one())


def _stages(db: Session, no: str) -> dict[str, list[dict]]:
    found = trace.chain(db, no)
    assert found is not None
    return {s["stage"]: s["items"] for s in found["stages"]}


def _rows(db: Session, kind: str) -> list:
    return [
        s
        for s in exceptions.collect(db, TODAY, reference.calendar_for(db))
        if s.kind == kind
    ]


def test_the_order_trace_names_every_source_and_each_request_trace_finds_the_order(
    shop: Session,  # noqa: F811
) -> None:
    po = _confirmed(shop)

    stages = _stages(shop, po["no"])
    assert [i["no"] for i in stages["request"]] == ["PR-1", "PR-2", "PR-3"]
    order = stages["po"][0]
    assert [(s["request_no"], s["line_no"], s["qty"], s["received"], s["invoiced"], s["need_by"], s["status"])
            for s in order["sources"]] == [
        ("PR-1", 1, QTY["PR-1"], D("0"), D("0"), NEEDS["PR-1"], "open"),
        ("PR-2", 1, QTY["PR-2"], D("0"), D("0"), NEEDS["PR-2"], "open"),
        ("PR-3", 1, QTY["PR-3"], D("0"), D("0"), NEEDS["PR-3"], "open"),
    ]  # fmt: skip
    assert all(
        s["line_qty"] == D("210") and s["po_line_no"] == 1 for s in order["sources"]
    )
    assert "3 requests, 1 delivery" in order["detail"]

    for no in ("PR-1", "PR-2", "PR-3"):
        one = _stages(shop, no)
        assert [i["no"] for i in one["request"]] == [no]
        assert [i["no"] for i in one["po"]] == [po["no"]]
        (own,) = one["po"][0]["sources"]
        assert (own["request_no"], own["qty"], own["line_qty"]) == (
            no,
            QTY[no],
            D("210"),
        )
        assert "1 request, 1 delivery" in one["po"][0]["detail"]

    assert shop.execute(
        text(
            "select request_no, qty from po_request where po_no = :p order by request_no"
        ),
        {"p": po["no"]},
    ).all() == [("PR-1", QTY["PR-1"]), ("PR-2", QTY["PR-2"]), ("PR-3", QTY["PR-3"])]


def test_the_readers_count_every_request_the_order_serves(shop: Session) -> None:  # noqa: F811
    po = _confirmed(shop)
    shop.execute(text("update request_line set gl_code = '5000'"))
    shop.commit()
    calendar = reference.calendar_for(shop)

    # the budget again at the order's final prices, over all three requests: 210 x 36.10, not PR-1's 60 alone
    checks = budget.check_order(shop, po["no"], TODAY)
    assert sum((c.check.requested for c in checks), D("0")) == D("7581.00")

    # the touchless KPI counts each request that reached an order, not only the order's leading request
    assert control_tower.kpis(shop, calendar)["touchless"]["requests"] == 3

    # the assistant finds the order from any request, and names all its sources from the order
    registry = assistant.build_registry(shop, shop.info["logins"]["buyer"])
    get_request, get_order = registry.get("get_request"), registry.get("get_order")
    assert get_request is not None and get_order is not None
    seen = get_request.fn(
        shop, ByNumber(no="PR-2"), sod.user(shop.info["logins"]["buyer"])
    )
    assert [(o["no"], o["status"]) for o in seen["orders"]] == [(po["no"], "submitted")]
    order = get_order.fn(
        shop, ByNumber(no=po["no"]), sod.user(shop.info["logins"]["buyer"])
    )
    assert [(r["request_no"], r["qty"]) for r in order["requests"]] == [
        ("PR-1", "60"), ("PR-2", "50"), ("PR-3", "100"),
    ]  # fmt: skip

    # one exceptions row per source while the order waits for approval, never two for the same source
    rows = _rows(shop, "consolidated_source")
    assert [s.ref for s in rows] == ["PR-1/1", "PR-2/1", "PR-3/1"]
    assert len({s.ref for s in rows}) == len(rows) == 3
    first = rows[0]
    assert first.owner == "Approver: Priya Manager" and first.act == "po.approve"
    assert "waits for approval" in first.reason and po["no"] in first.reason
    assert first.next_step.startswith("Approve the order")
    assert first.amount == D("2166.00")  # 60 x 36.10
    manager = exceptions.for_user(
        shop, shop.info["logins"]["manager"], TODAY, calendar, kind="consolidated_source"
    )  # fmt: skip
    assert [r["ref"] for r in manager] == ["PR-1/1", "PR-2/1", "PR-3/1"]
    for r in manager:
        assert r["mine"] is True and r["owner"] == "Approver: Priya Manager"
        assert r["age_days"] == working_days_between(
            date.fromisoformat(r["since"]), TODAY, calendar
        )

    # the buyer's home shows the order waiting, with its sources, beside the other work to do
    sections = {s["key"]: s for s in workspace_api._buyer(shop)}
    assert sections["consolidated_waiting"]["count"] == 1
    assert sections["consolidated_waiting"]["rows"] == [
        {
            "id": po["no"],
            "label": po["no"],
            "sub": "3 sources · Priya Manager",
            "link": f"#/purchase-orders/{po['no']}",
        }
    ]


def test_a_receipt_is_attributed_to_each_source_it_fills(
    shop: Session,  # noqa: F811
    outbox: object,  # noqa: F811
) -> None:
    po = _confirmed(shop)
    shop.execute(
        text(
            "insert into number_series (document_type, prefix, scope, format, reset) "
            "values ('goods_receipt', 'GRN', 'location', '{prefix}-{loc}-{fy4}-{seq:05d}', 'fy')"
        )
    )
    shop.execute(
        text(
            "insert into supplier_contact (supplier_code, name, email, is_primary) "
            "values ('S1', 'S1 Sales', 'sales@s1.example', true)"
        )
    )
    shop.commit()
    workflow.approve(shop, shop.info["slug"], po["no"], shop.info["logins"]["manager"])
    dispatch.send_po(shop, po["no"])

    posted = goods.post_receipt(
        shop,
        po["no"],
        [goods.LineIn(1, D("110"))],
        goods.Header(challan="DC-1"),
        shop.info["logins"]["director"],
        as_of=date(2026, 11, 26),
    )
    assert posted.po_status == "part_received"

    # what A11.5's receipt service posts per source: 110 of 210 fills PR-1 (60) and PR-2 (50), none of PR-3
    allocations = fs.spread(
        D("110"),
        [
            fs.Source(no, 1, QTY[no], D("0"), NEEDS[no])
            for no in ("PR-1", "PR-2", "PR-3")
        ],
    )
    assert allocations == [("PR-1", 1, D("60")), ("PR-2", 1, D("50"))]
    for no, line, qty in allocations:
        shop.execute(
            text(
                "update po_line_source set received_qty = :q, "
                "status = case when qty <= :q then 'received' else 'part_received' end "
                "where request_no = :n and request_line_no = :l"
            ),
            {"q": qty, "n": no, "l": line},
        )
    shop.commit()

    stages = _stages(shop, po["no"])
    order, (receipt,) = stages["po"][0], stages["goods_receipt"]
    assert [
        (s["request_no"], s["received"], s["invoiced"], s["status"])
        for s in order["sources"]
    ] == [
        ("PR-1", D("60"), D("0"), "received"),
        ("PR-2", D("50"), D("0"), "received"),
        ("PR-3", D("0"), D("0"), "open"),
    ]
    assert receipt["qty"] == D("110")
    assert [(s["request_no"], s["line_no"]) for s in receipt["sources"]] == [
        ("PR-1", 1),
        ("PR-2", 1),
        ("PR-3", 1),
    ]

    # tracing PR-2: the same order and receipt, its own source row carrying the 50 it received
    own = _stages(shop, "PR-2")
    (source,) = own["po"][0]["sources"]
    assert (source["request_no"], source["qty"], source["line_qty"], source["received"]) == (
        "PR-2", D("50"), D("210"), D("50"),
    )  # fmt: skip
    assert [s["request_no"] for s in own["goods_receipt"][0]["sources"]] == [
        "PR-1",
        "PR-2",
        "PR-3",
    ]

    # once the order is out the rows are gone, and the buyer's home has nothing waiting
    assert _rows(shop, "consolidated_source") == []
    sections = {s["key"]: s for s in workspace_api._buyer(shop)}
    assert sections["consolidated_waiting"]["rows"] == []
    assert (
        control_tower.tower(shop, TODAY, BusinessCalendar(frozenset()))["stages"][6][
            "count"
        ]
        == 1
    )  # part received


def test_a_single_source_order_reads_exactly_as_before(shop: Session) -> None:  # noqa: F811
    proposal_id = _proposal(shop)
    consolidation.confirm(
        shop, _buyer(shop), proposal_id, "C", "keep each delivery date"
    )
    po = dict(shop.execute(text("select * from po")).mappings().one())

    lines = shop.execute(
        text(
            "select line_no, request_no, request_line_no, qty from po_line where po_no = :p order by line_no"
        ),
        {"p": po["no"]},
    ).all()
    assert [tuple(r) for r in lines] == [
        (1, "PR-1", 1, QTY["PR-1"]),
        (2, "PR-2", 1, QTY["PR-2"]),
        (3, "PR-3", 1, QTY["PR-3"]),
    ]  # the old shape: one line, one request

    order = _stages(shop, po["no"])["po"][0]
    assert [
        (s["request_no"], s["po_line_no"], s["qty"], s["line_qty"])
        for s in order["sources"]
    ] == [
        ("PR-1", 1, QTY["PR-1"], QTY["PR-1"]),
        ("PR-2", 2, QTY["PR-2"], QTY["PR-2"]),
        ("PR-3", 3, QTY["PR-3"], QTY["PR-3"]),
    ]
    assert "3 requests, 3 deliveries" in order["detail"]
    own = _stages(shop, "PR-2")["po"][0]["sources"]
    assert [(s["request_no"], s["po_line_no"], s["qty"]) for s in own] == [
        ("PR-2", 2, QTY["PR-2"])
    ]
    assert (
        control_tower.kpis(shop, reference.calendar_for(shop))["touchless"]["requests"]
        == 3
    )


def test_the_cost_centre_charge_is_still_read_from_the_request_line_a_single_order_carries(
    shop: Session,  # noqa: F811
) -> None:
    proposal_id = _proposal(shop)  # the three request lines exist from here
    shop.execute(
        text("update request_line set gl_code = '5000', cost_centre_code = 'CC-MNT'")
    )
    shop.commit()
    consolidation.confirm(shop, _buyer(shop), proposal_id, "B", None)
    po = dict(shop.execute(text("select * from po")).mappings().one())
    (check,) = budget.check_order(shop, po["no"], TODAY)
    assert (check.gl_code, check.cost_centres, check.check.requested) == (
        "5000",
        ("CC-MNT",),
        D("7581.00"),
    )
