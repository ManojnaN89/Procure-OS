from datetime import date, datetime
from typing import Any
from unittest.mock import patch

from sqlalchemy.orm import Session

from p2p.formulas import matching
from p2p.formulas.calendar import IST, BusinessCalendar
from p2p.platform import exceptions, permissions, reference, workspace_api
from p2p.platform.routing import TenantContext


def test_given_open_cases_when_the_list_is_read_then_presentation_fields_follow_existing_scope() -> None:
    today = date(2026, 12, 4)
    calendar = BusinessCalendar.of([date(2026, 12, 2)])
    cases = [
        exceptions.Stuck("late_supply", "PO-2", "#/purchase-orders/PO-2", "Promised after the need date",
                         "Buyer", "Ask the supplier to deliver sooner", date(2026, 11, 30), see=("po.create",)),
        exceptions.Stuck("payment_failed", "PAY-1", "#/payments", "Bank returned payment", "Finance", "Pay again",
                         today, act="payment.record", see=("po.create", "payment.record")),
        exceptions.Stuck("approval", "REQ-1", "#/requisitions/REQ-1", "Waiting for approval", "Approver: Guest",
                         "Approve", today, people=frozenset({"U1"}), see=("request.approve",)),
    ]  # fmt: skip
    with (
        Session() as db,
        patch.object(exceptions, "collect", return_value=cases),
        patch.object(exceptions, "org_code_of", return_value="U1"),
        patch.object(permissions, "granted", return_value={"po.create"}),
        patch.object(
            exceptions, "_case_fields", return_value={"assignee_name": "Asha Shah", "assignee_role": "Approver"}
        ),
        patch.object(workspace_api, "business_today", return_value=today),
        patch.object(reference, "calendar_for", return_value=calendar),
    ):
        ctx = TenantContext("test", 1, "buyer")
        all_cases = workspace_api.exception_list(db, ctx)
        mine = workspace_api.exception_list(db, ctx, mine=True)
        filtered = workspace_api.exception_list(db, ctx, kind="late_supply")

    assert set(exceptions.KINDS) == set(exceptions.AREA_BY_KIND)
    assert [item["title"] for item in all_cases["areas"]] == [
        "Planning", "Buying", "Suppliers", "Receiving", "Invoices", "Payments",
    ]  # fmt: skip
    late, approval, payment = all_cases["rows"]
    assert (late["area"], late["party"], late["age_days"], late["action_label"]) == (
        "suppliers", "supplier", 3, "Ask to expedite",
    )  # fmt: skip
    assert (approval["party"], approval["owner_name"], approval["owner_role"]) == ("internal", "Asha Shah", "Manager")
    assert payment["party"] == "bank"
    assert mine["rows"] == [approval]
    assert filtered["rows"] == [late]


def test_given_invoice_holds_when_exceptions_are_read_then_only_price_and_quantity_mismatches_are_supplier_caused() -> (
    None
):
    row: dict[str, Any] = {
        "supplier_invoice_no": "TEST/123",
        "supplier": "Example Supplies",
        "total": "120.50",
        "received_on": date(2026, 12, 2),
        "block_reason": "Needs review",
        "release": None,
    }
    with (
        Session() as db,
        patch.object(
            exceptions,
            "_rows",
            return_value=[
                {**row, "no": "INV-1", "reasons": [matching.PRICE]},
                {**row, "no": "INV-2", "reasons": [matching.QTY]},
                {**row, "no": "INV-3", "reasons": [matching.TAX]},
            ],
        ),
        patch.object(
            exceptions, "_goods_wait", return_value=None
        ),  # not waiting for goods: a quantity the supplier got wrong
    ):
        price, quantity, tax = list(exceptions._invoices(db))

    assert (price.party, quantity.party, tax.party) == ("supplier", "supplier", "internal")
    assert (price.record_no, price.short_title, price.link) == ("TEST/123", "Example Supplies", "#/invoices/INV-1")
    assert quantity.action_label == "Ask for a credit note"


def test_given_an_inspection_rejection_and_a_wrong_ifsc_when_listed_then_actions_link_to_the_records() -> None:
    opened = datetime(2026, 12, 2, tzinfo=IST)
    hold = {
        "id": 14,
        "gr_no": "GRN-1",
        "quality": "blocked",
        "rejected": True,
        "left_qty": 6,
        "item": "Impeller",
        "place": "Stores",
        "held_at": opened,
        "reason": "Blow holes",
    }
    payment = {
        "id": 31,
        "kind": "payment_failed",
        "title": "Pay the supplier again",
        "assignee": 1,
        "payload": {"payment": "PAY-1", "supplier": "SUP/1", "reason": "Wrong IFSC"},
        "run_no": "RUN-1",
        "supplier_name": "Example Supplies",
        "created_at": opened,
    }
    with (
        Session() as db,
        patch.object(exceptions, "_rows", side_effect=[[hold], [payment], [], [], []]),
        patch.object(exceptions, "org_code_of", return_value=None),
    ):
        (rejected,) = exceptions._held_stock(db)
        (returned,) = exceptions._payments(db, opened.date(), BusinessCalendar.of())

    assert (rejected.party, rejected.record_no, rejected.record_link) == ("supplier", "GRN-1", "#/receiving/GRN-1")
    assert (rejected.action_label, rejected.action_link) == ("Raise return", "#/returns?view=holds&hold=14")
    assert (returned.action_label, returned.action_link) == ("Fix bank details", "#/vendors/SUP%2F1")
    assert returned.record_link == "#/payments/runs/RUN-1?payment=PAY-1"
    assert returned.owner == "Unassigned"
