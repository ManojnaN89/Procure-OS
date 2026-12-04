from datetime import date
from decimal import Decimal
from typing import Any
from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from p2p.invoices import price_measures
from p2p.platform import alerts, observation, plan_progress, reference, workspace_api
from p2p.platform.boards import operations
from p2p.requests import supply_cases


def test_a_planned_production_order_needs_no_more_planning_even_without_a_run_number() -> None:
    # Given production coverage from imported requirements.
    row = {"plant": "Chakan", "status": "on_track"}

    # When the tracker builds its summary, it describes coverage without asserting an MRP run.
    assert plan_progress.cards([row])["not_planned"] == {"value": 0, "sub": "all open orders are planned"}
    assert plan_progress.cards([])["not_planned"] == {"value": 0, "sub": "no open orders"}


def test_operations_deliveries_tile_excludes_today_and_opens_the_overdue_bucket() -> None:
    today = date(2026, 12, 4)
    env = Mock(today=today)
    lines: list[dict[str, Any]] = [
        {"due": date(2026, 12, 3), "supplier": "Supplier A", "feeds_build": True},
        {"due": today, "supplier": "Supplier B", "feeds_build": False},
        {"due": None, "supplier": "Supplier C", "feeds_build": False},
    ]

    tile = operations.deliveries_figure(env, lines)

    assert tile["value"] == "1"
    assert tile["href"] == "#/goods-receipt/inbound?bucket=overdue"


def test_decisions_use_the_linked_invoice_amount_and_keep_the_rfq_proposal_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given one linked invoice, one older release with no invoice and an RFQ proposal.
    items = [
        {
            "kind": "invoice.release_block",
            "kind_label": "Blocked invoice",
            "proposal_id": 1,
            "value": "0.00",
            "link": "#/decisions",
        },
        {
            "kind": "invoice.release_block",
            "kind_label": "Blocked invoice",
            "proposal_id": 2,
            "value": None,
            "link": "#/decisions",
        },
        {"kind": "rfq.send", "kind_label": "RFQ to send", "proposal_id": 3, "link": "#/rfqs"},
    ]
    read = Mock(
        return_value=[
            {
                "id": 1,
                "action": "invoice.release_block",
                "payload": {"invoice": "PI-TEST-1"},
                "invoice": "PI-TEST-1",
                "total": Decimal("1234.56"),
                "document": None,
            },
            {
                "id": 2,
                "action": "invoice.release_block",
                "payload": {},
                "invoice": None,
                "total": None,
                "document": None,
            },
            {
                "id": 3,
                "action": "rfq.send",
                "payload": {"rfq": "RFQ-TEST-3"},
                "invoice": None,
                "total": None,
                "document": None,
            },
        ]
    )
    db = Mock(spec=Session)
    monkeypatch.setattr(workspace_api, "_rows", read)
    reader = Mock()
    monkeypatch.setattr(workspace_api, "Reader", Mock(return_value=reader))

    # When the inbox adds the document references.
    workspace_api._decision_documents(db, 17, items)

    # Then only known amounts appear, and the RFQ keeps its proposal reference for the confirmation.
    assert read.call_args.kwargs["ids"] == [1, 2, 3]
    assert [item.get("value") for item in items] == ["1234.56", None, None]
    reader.can_read.assert_called_once_with("invoice", "PI-TEST-1")
    reader.has.assert_called_once_with("rfq", "RFQ-TEST-3", "rfq.send")
    assert items[2]["record"] == "RFQ-TEST-3" and items[2]["proposal_id"] == 3
    assert items[0]["record"] == "PI-TEST-1" and items[1]["link"] == "#/decisions?proposal=2"
    assert items[2]["link"] == "#/rfqs/RFQ-TEST-3"


def test_delivery_risks_count_each_order_once_and_use_the_managers_places(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given overlapping delivery problems and a reporting manager assigned to one plant.
    db = Mock(spec=Session)
    ctx = Mock(user_id=17)
    today = date(2026, 12, 3)
    monkeypatch.setattr(workspace_api, "business_today", lambda: today)
    monkeypatch.setattr(workspace_api, "can_anywhere", Mock(return_value=True))
    monkeypatch.setattr(observation, "manager_locations", Mock(return_value=["PLANT-A"]))
    monkeypatch.setattr(reference, "calendar_for", Mock())
    overdue = Mock(return_value=[Mock(subject_id="PO-A", title="Goods are overdue")])
    monkeypatch.setattr(alerts, "late_deliveries", overdue)
    monkeypatch.setattr(
        supply_cases,
        "listing",
        Mock(
            return_value=[
                {"po_no": "PO-A", "location_code": "PLANT-A", "title": "Supply is late for production"},
                {"po_no": "PO-B", "location_code": "PLANT-B", "title": "Supply is late for production"},
                {"po_no": "PO-C", "location_code": "PLANT-A", "title": "Supply is needed earlier"},
            ]
        ),
    )
    read = Mock(return_value=[{"no": "PO-A", "supplier": "Supplier A"}, {"no": "PO-C", "supplier": "Supplier C"}])
    monkeypatch.setattr(workspace_api, "_rows", read)

    # When the dashboard reads the delivery risks.
    result = workspace_api.workspace_delivery_risks(db, ctx)

    # Then the order lookup uses the place scope and each order is counted only once.
    assert overdue.call_args.args[0].today == today
    assert read.call_args.kwargs == {"numbers": ["PO-A", "PO-C"], "places": ["PLANT-A"]}
    assert result == [
        {"no": "PO-A", "supplier": "Supplier A", "reason": "Supply is late for production"},
        {"no": "PO-C", "supplier": "Supplier C", "reason": "Supply is needed earlier"},
    ]


def test_zero_ppv_is_data_when_a_measure_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a real PPV entry that nets to zero.
    today = date(2026, 12, 3)
    db = Mock(spec=Session)
    monkeypatch.setattr(price_measures, "monthly_ppv", Mock(return_value={"amount": "0.00", "above": 0}))
    db.execute.return_value.scalar_one.return_value = True

    # When the dashboard reads the month.
    result = workspace_api._monthly_ppv(db, today)

    # Then zero stays available as a measured figure.
    assert result == {"amount": "0.00", "above": 0, "has_data": True}
