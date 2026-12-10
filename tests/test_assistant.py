"""The assistant: read-only tools over the real data, answers that must be grounded in what the tools returned, and the
screen's chat endpoint. The model is a scripted fake; what is tested is everything around it."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_ai_steps import Scripted
from test_approvals import _request as approval_request
from test_approvals import _submit
from test_orders import _headers, _logins, _ordered, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, _price, db, outbox  # noqa: F401 - fixtures

from p2p.agents import assistant, assistant_stock
from p2p.ai_steps.gateway import Gateway
from p2p.config import get_settings
from p2p.formulas.gstin import gstin_check_char
from p2p.main import app
from p2p.platform import files, ui_api, users
from p2p.platform.sod import Actor

D = Decimal
client = TestClient(app)
ACTOR = Actor("agent", "assistant")


def decision(**kw: Any) -> str:
    return json.dumps({"confidence": 0.9, **kw})


def gateway(*turns: str) -> tuple[Gateway, Scripted]:
    provider = Scripted({"m": list(turns)})
    return Gateway(
        {"fake": provider}, {"agent": [("fake", "m")], "default": [("fake", "m")]}, sleep=lambda s: None
    ), provider


@pytest.fixture
def assistant_buyer(shop: Session) -> int:  # noqa: F811
    return users.create_user(
        shop.info["slug"], f"chatbuyer{shop.info['sfx']}@x.example", "correct horse battery", "Chat Buyer", "Buyer"
    )


def read_tool(shop: Session, user_id: int, name: str, **args: Any) -> dict[str, Any]:  # noqa: F811
    tool = assistant.build_registry(shop, user_id, shop.info["slug"]).get(name)
    assert tool is not None
    return tool.fn(shop, tool.params.model_validate(args), ACTOR)


# ---- the tools only read ----------------------------------------------------------------------


def test_every_assistant_tool_is_read_only(shop: Session) -> None:  # noqa: F811
    registry = assistant.build_registry(shop, 1)

    assert registry.names() == [
        "automation_levels",
        "company_readiness",
        "compare_supplier_prices",
        "deliveries",
        "find_records",
        "find_requests",
        "get_order",
        "get_request",
        "get_rfq",
        "get_supplier",
        "invoice_blocks",
        "list_orders",
        "monthly_price_variance",
        "msme_deadlines",
        "my_pending_work",
        "payments_due",
        "production_readiness",
        "stock_status",
    ]
    assert all(not registry.get(name).writes for name in registry.names())  # type: ignore[union-attr]


def test_running_every_tool_changes_nothing_in_the_database(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,  # noqa: F811
) -> None:
    _ordered(shop, outbox)
    tables = [
        "request",
        "request_line",
        "po",
        "po_line",
        "rfq",
        "quote",
        "award",
        "audit_event",
        "approval_step",
        "stock_movement",
    ]
    before = {t: shop.execute(text(f"select count(*) from {t}")).scalar_one() for t in tables}  # noqa: S608
    registry = assistant.build_registry(shop, assistant_buyer)

    registry.get("find_requests").fn(shop, assistant.StatusFilter(), ACTOR)  # type: ignore[union-attr]
    registry.get("get_request").fn(shop, assistant.ByNumber(no="R-1"), ACTOR)  # type: ignore[union-attr]
    registry.get("get_rfq").fn(shop, assistant.ByNumber(no="RFQ-2627-00001"), ACTOR)  # type: ignore[union-attr]
    registry.get("list_orders").fn(shop, assistant.OrderFilter(), ACTOR)  # type: ignore[union-attr]
    registry.get("get_order").fn(shop, assistant.ByNumber(no="PO-BLR-2627-00001"), ACTOR)  # type: ignore[union-attr]
    registry.get("stock_status").fn(shop, assistant_stock.StockQuery(query="bearing"), ACTOR)  # type: ignore[union-attr]
    registry.get("my_pending_work").fn(shop, assistant.NoParams(), ACTOR)  # type: ignore[union-attr]
    assert read_tool(shop, assistant_buyer, "get_supplier", no="S1")["name"] == "Alpha Traders"
    assert "prices" in read_tool(shop, assistant_buyer, "compare_supplier_prices", query="Bearing")
    shop.rollback()

    assert {t: shop.execute(text(f"select count(*) from {t}")).scalar_one() for t in tables} == before  # noqa: S608


def test_the_order_tool_returns_the_exact_amounts_as_text(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,  # noqa: F811
) -> None:
    _ordered(shop, outbox)

    got = read_tool(shop, assistant_buyer, "get_order", no="PO-BLR-2627-00001")

    assert (got["total"], got["igst"], got["taxable"], got["supplier"], got["total_tax"]) == (
        "2331.09",
        "355.59",
        "1975.5",
        "Alpha Traders",
        "355.59",  # worked out in code, so the model never has to add the tax parts itself
    )
    assert [(ln["item"], ln["qty"], ln["unit_price"]) for ln in got["lines"]] == [
        ("Bearing", "10", "100"),
        ("Seal", "5", "180"),
    ]


def test_an_unknown_number_gets_a_plain_error_not_a_crash(shop: Session, assistant_buyer: int) -> None:  # noqa: F811
    registry = assistant.build_registry(shop, assistant_buyer)

    assert registry.get("get_order").fn(shop, assistant.ByNumber(no="PO-NOPE"), ACTOR) == {
        "error": "no purchase order called PO-NOPE"
    }  # type: ignore[union-attr]
    assert "error" in registry.get("get_request").fn(shop, assistant.ByNumber(no="x"), ACTOR)  # type: ignore[union-attr]
    assert "error" in registry.get("stock_status").fn(shop, assistant_stock.StockQuery(query="zzz"), ACTOR)  # type: ignore[union-attr]


def test_what_is_waiting_for_me_shows_only_my_own_approvals(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    logins = _logins(shop)
    _submit(shop, approval_request(shop, "R-A", "50000.00"))  # waits for the stores head
    _ordered(shop, outbox)  # and an order waits for the procurement head

    def pending(user: int) -> dict[str, Any]:
        return assistant.build_registry(shop, user).get("my_pending_work").fn(shop, assistant.NoParams(), ACTOR)  # type: ignore[union-attr, no-any-return]

    stores, procurement, director = (
        pending(logins["stores"]),
        pending(logins["procurement"]),
        pending(logins["director"]),
    )
    assert [r["no"] for r in stores["requests_waiting_for_my_approval"]] == ["R-A"]
    assert [o["no"] for o in procurement["orders_waiting_for_my_approval"]] == ["PO-BLR-2627-00001"]
    assert director["requests_waiting_for_my_approval"] == [] and director["orders_waiting_for_my_approval"] == []
    assert "quotation_requests_with_quotes_to_award" not in stores  # an approver is not a buyer
    assert "quotation_requests_with_quotes_to_award" in pending(logins["buyer"])


# ---- the answer must be grounded in the tools --------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "facts", "bad"),
    [
        ("The order total is 2331.09.", '{"total": "2331.09"}', []),
        ("The total is ₹ 2,331.09", '{"total": "2331.09"}', []),
        ("Cost is 1,25,000 rupees", '{"amount": "125000.00"}', []),  # Indian digit grouping
        ("Worth 5 lakh", '{"amount": "500000"}', []),
        ("There are 3 orders", "{}", []),  # a small count is fine
        ("In 2026 we ordered twice", "{}", []),  # a year is fine
        ("Due on 2026-11-13", "{}", []),  # a date is fine
        ("The total is 4500", '{"a": "2331.09", "b": "2169.00"}', [D(4500)]),  # added up by the model: not trusted
        ("About 90% done", "{}", [D(90)]),
        ("It is 120 and 85", '{"x": "120"}', [D(85)]),
    ],
)
def test_a_number_that_no_tool_returned_is_not_trusted(answer: str, facts: str, bad: list[Decimal]) -> None:
    assert assistant.ungrounded_numbers(answer, facts) == bad


def test_a_question_is_answered_from_a_tool_and_the_answer_is_kept_when_grounded(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,  # noqa: F811
) -> None:
    _ordered(shop, outbox)
    gw, provider = gateway(
        decision(tool="get_order", args={"no": "PO-BLR-2627-00001"}),
        decision(final="PO-BLR-2627-00001 is for Alpha Traders and totals 2331.09, with IGST of 355.59."),
    )

    got = assistant.ask(shop, shop.info["slug"], assistant_buyer, "How much is PO-BLR-2627-00001?", gw)

    assert got.grounded is True and got.tools_used == ["get_order"]
    assert got.text == "PO-BLR-2627-00001 is for Alpha Traders and totals 2331.09, with IGST of 355.59."
    assert len(provider.calls) == 2  # one turn to pick the tool, one to answer


def test_an_answer_with_a_figure_the_model_made_up_is_replaced_by_the_plain_facts(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,  # noqa: F811
) -> None:
    _ordered(shop, outbox)
    gw, _ = gateway(
        decision(tool="get_order", args={"no": "PO-BLR-2627-00001"}),
        decision(final="The order totals 2500.00 including tax."),  # the real total is 2331.09
    )

    got = assistant.ask(shop, shop.info["slug"], assistant_buyer, "How much is PO-BLR-2627-00001?", gw)

    assert got.grounded is False
    assert got.text.startswith(assistant.FALLBACK_INTRO) and "| Total |" in got.text and "2331.09" in got.text
    assert "2500" not in got.text
    assert "{" not in got.text  # plain lines a person can read, not JSON
    (event,) = shop.execute(text("select after from audit_event where action = 'assistant.ungrounded'")).scalars().all()
    assert event["numbers"] == ["2500.00"] or event["numbers"] == ["2500"]


def test_a_total_the_model_adds_up_itself_is_not_passed_on(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,  # noqa: F811
) -> None:
    _ordered(shop, outbox)
    gw, _ = gateway(
        decision(tool="list_orders", args={}),
        decision(final="Together your orders come to 9999.50."),
    )

    got = assistant.ask(shop, shop.info["slug"], assistant_buyer, "What do my orders come to in total?", gw)

    assert got.grounded is False and "9999.50" not in got.text.replace(assistant.FALLBACK_INTRO, "")


def test_when_the_model_cannot_be_reached_the_person_gets_a_plain_message(shop: Session) -> None:  # noqa: F811
    no_models = Gateway({}, {"agent": [("none", "m")], "default": [("none", "m")]}, sleep=lambda s: None)

    got = assistant.ask(shop, shop.info["slug"], 1, "hello", no_models)

    assert got.text == assistant.UNAVAILABLE


def test_a_model_that_asks_for_a_tool_that_does_not_exist_gets_nowhere_but_does_no_harm(shop: Session) -> None:  # noqa: F811
    gw, _ = gateway(
        decision(tool="delete_everything", args={}),
        decision(final="I cannot do that."),
    )

    got = assistant.ask(shop, shop.info["slug"], 1, "delete all the orders", gw)

    assert got.tools_used == [] and got.text == "I cannot do that."
    assert shop.execute(text("select count(*) from request")).scalar_one() == 0


# ---- the chat endpoint ------------------------------------------------------------------------


def test_the_chat_endpoint_streams_the_assistants_answer(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    slug = shop.info["slug"]
    user = users.create_user(slug, f"chat{shop.info['sfx']}@x.example", "correct horse battery", "Chatter", "Buyer")
    _ordered(shop, outbox)
    gw, _ = gateway(
        decision(tool="list_orders", args={"status": "pending"}),
        decision(final="One order is waiting for approval."),
    )
    shop.commit()  # the model's first run builds its checkpoint tables, which waits for every open transaction to end
    ui_api.use_gateway(gw)
    try:
        r = client.post(
            "/api/chat", json={"message": "what orders are pending?"}, headers=_headers(slug, user, "Buyer")
        )
    finally:
        ui_api.use_gateway(None)

    events = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    assert [e["type"] for e in events] == ["session", "token", "suggestions", "done"]
    assert events[1]["content"] == "One order is waiting for approval."
    assert "What is waiting for me?" in events[2]["suggestions"]


@pytest.mark.parametrize(("role", "may_read"), [("Requester", False), ("Buyer", True)])
def test_chat_opens_a_purchase_order_only_for_a_caller_with_access(
    shop: Session,
    outbox: Outbox,
    role: str,
    may_read: bool,  # noqa: F811
) -> None:
    # Given a real order and a user who may or may not open it
    no = "PO-BLR-2627-00001"
    slug = shop.info["slug"]
    uid = users.create_user(slug, f"chat{shop.info['sfx']}@x.example", "correct horse battery", "Chatter", role)
    _ordered(shop, outbox)
    shop.commit()
    headers = _headers(slug, uid, role)
    order = client.get(f"/api/purchase-orders/{no}", headers=headers)
    gw, provider = gateway()

    # When the caller names the document in the composer
    ui_api.use_gateway(gw)
    try:
        response = client.post("/api/chat", json={"message": f"Show {no} details"}, headers=headers)
    finally:
        ui_api.use_gateway(None)
    # Then lookup either navigates or explains the refusal without calling the model
    assert response.status_code == 200
    assert order.status_code == (200 if may_read else 403)
    assert provider.calls == []
    records = [event for event in _chat_events(response) if event["type"] == "records"]
    if may_read:
        assert _chat_text(response) == f"Opened Purchase order {no}"
        assert records[0]["open"] == f"#/purchase-orders/{no}"
    else:
        assert "no matching record you can open" in _chat_text(response)
        assert records == []


def test_chat_finds_the_supplier_by_gstin(shop: Session, assistant_buyer: int) -> None:  # noqa: F811
    base = "29AABCA0000A1Z"
    gstin = base + gstin_check_char(base)
    shop.execute(text("update supplier set gstin = :gstin where code = 'S1'"), {"gstin": gstin})
    shop.commit()
    gw, provider = gateway()
    ui_api.use_gateway(gw)
    try:
        response = client.post(
            "/api/chat",
            json={"message": f"Open the supplier with GSTIN {gstin.lower()}"},
            headers=_headers(shop.info["slug"], assistant_buyer, "Buyer"),
        )
    finally:
        ui_api.use_gateway(None)
    assert response.status_code == 200
    assert _chat_text(response) == "Opened Alpha Traders"
    assert next(event for event in _chat_events(response) if event["type"] == "records")["open"] == "#/vendors/S1"
    assert provider.calls == []


def test_chat_links_multiple_document_matches_without_opening_one(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,  # noqa: F811
) -> None:
    _, rfq_no, ordered = _ordered(shop, outbox)
    (po_no,) = ordered.pos
    shop.commit()
    response = client.post(
        "/api/chat",
        json={"message": f"Find {po_no} and {rfq_no}"},
        headers=_headers(shop.info["slug"], assistant_buyer, "Buyer"),
    )
    records = next(event for event in _chat_events(response) if event["type"] == "records")
    assert records["open"] == ""
    assert {link["href"] for link in records["links"]} == {f"#/purchase-orders/{po_no}", f"#/rfqs/{rfq_no}"}


@pytest.mark.parametrize(
    ("kind", "prompt", "query"),
    [
        ("supplier", "show supplier Alpha", "Alpha"),
        ("rfq", "open the breaker RFQ", "breaker"),
    ],
)
def test_chat_links_a_record_found_by_name_through_the_model(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,
    kind: str,
    prompt: str,
    query: str,  # noqa: F811
) -> None:
    _, rfq_no, _ = _ordered(shop, outbox)
    shop.execute(text("update rfq_line set description = 'Breaker' where rfq_no = :no"), {"no": rfq_no})
    shop.commit()
    label, href = ("Alpha Traders", "#/vendors/S1") if kind == "supplier" else (rfq_no, f"#/rfqs/{rfq_no}")
    gw, provider = gateway(decision(tool="find_records", args={"kind": kind, "query": query}), decision(final=label))
    ui_api.use_gateway(gw)
    try:
        response = client.post(
            "/api/chat",
            json={"message": prompt},
            headers=_headers(shop.info["slug"], assistant_buyer, "Buyer"),
        )
    finally:
        ui_api.use_gateway(None)
    assert _chat_text(response) == label
    records = next(event for event in _chat_events(response) if event["type"] == "records")
    assert records["open"] == ""
    assert {"label": label, "href": href} in records["links"]
    assert len(provider.calls) == 2


@pytest.mark.parametrize(
    ("name", "args", "route"),
    [
        ("find_requests", {}, "/api/requisitions"),
        ("get_request", {"no": "REQ-1"}, "/api/requisitions/REQ-1"),
        ("get_rfq", {"no": "RFQ-1"}, "/api/rfqs/RFQ-1"),
        ("list_orders", {}, "/api/purchase-orders"),
        ("get_order", {"no": "PO-1"}, "/api/purchase-orders/PO-1"),
        ("stock_status", {"query": "A"}, "/api/inventory"),
        ("get_supplier", {"no": "S1"}, "/api/vendors/S1"),
        ("compare_supplier_prices", {"query": "A"}, "/api/items/A/prices"),
        ("invoice_blocks", {}, "/api/invoices?status=blocked"),
        ("payments_due", {"days": 7}, "/api/payment-runs/due?window=7"),
        ("msme_deadlines", {"days": 7}, "/api/reconciliation/msme?within=7"),
        ("production_readiness", {"week": "next"}, "/api/demand/plan-readiness"),
        ("automation_levels", {}, "/api/setup/automation"),
        ("company_readiness", {}, "/api/company/readiness"),
        ("find_records", {"kind": "supplier", "query": "Alpha"}, "/api/vendors/S1"),
        ("monthly_price_variance", {}, "/api/workspace/price-variance"),
        ("deliveries", {"kind": "risk"}, "/api/workspace/delivery-risks"),
    ],
)
def test_each_business_read_refuses_a_caller_without_the_route_permission(
    shop: Session,
    name: str,
    args: dict[str, Any],
    route: str,  # noqa: F811
) -> None:
    slug = shop.info["slug"]
    uid = users.create_user(slug, f"chat{shop.info['sfx']}@x.example", "correct horse battery", "Chatter", "Requester")
    shop.execute(text("delete from user_role where user_id = :uid"), {"uid": uid})
    shop.commit()

    response = client.get(route, headers=_headers(slug, uid, "Requester"))
    result = read_tool(shop, uid, name, **args)

    assert response.status_code == 403
    expected = assistant.NO_ORDER_ACCESS if name in {"list_orders", "get_order"} else response.json()["detail"]
    assert result == {"refusal": expected}


@pytest.mark.parametrize(
    ("role", "tool", "args", "key"),
    [
        ("Finance", "invoice_blocks", {}, "blocked_invoices"),
        ("Finance", "payments_due", {"days": 7}, "payments_due"),
        ("Finance", "msme_deadlines", {"days": 7}, "msme_invoices"),
        ("Buyer", "production_readiness", {}, "production_plans"),
        ("Admin", "automation_levels", {}, "automation_levels"),
    ],
)
def test_the_new_tools_return_screen_facts_to_authorized_roles(
    shop: Session,
    role: str,
    tool: str,
    args: dict[str, Any],
    key: str,  # noqa: F811
) -> None:
    uid = users.create_user(
        shop.info["slug"], f"read{shop.info['sfx']}@x.example", "correct horse battery", f"{role} Reader", role
    )
    got = read_tool(shop, uid, tool, **args)
    assert key in got and isinstance(got[key], list)


def test_requester_tools_show_only_owned_requests_and_hide_linked_order_prices(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    requester = _logins(shop)["keeper"]
    request_no, _, _ = _ordered(shop, outbox)
    shop.execute(text("update request set requester = 'U4' where no = :no"), {"no": request_no})
    approval_request(shop, "R-PRIVATE", "50000", requester="U1")
    shop.commit()

    listing = read_tool(shop, requester, "find_requests")
    detail = read_tool(shop, requester, "get_request", no=request_no)
    other = read_tool(shop, requester, "get_request", no="R-PRIVATE")
    pending = read_tool(shop, requester, "my_pending_work")

    assert listing["count_matching"] == 1 and [row["no"] for row in listing["requests"]] == [request_no]
    assert detail["no"] == request_no and "orders" not in detail
    assert list(other) == ["error"]
    assert "orders_waiting_for_my_approval" not in pending and "supplier_replies_to_review" not in pending


def test_the_step_limit_returns_facts_and_the_gap(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _ordered(shop, outbox)
    monkeypatch.setattr(assistant, "MAX_STEPS", 2)
    gw, _ = gateway(
        decision(tool="get_order", args={"no": "PO-BLR-2627-00001"}),
        decision(tool="unknown_tool", args={}),
    )

    got = assistant.ask(
        shop, shop.info["slug"], assistant_buyer, "Who supplies this order and when will it arrive?", gw
    )

    assert "Alpha Traders" in got.text
    assert "could not confirm the rest" in got.text
    assert "too many steps" not in got.text


@pytest.mark.parametrize(
    "query", ["copper winding wire", "b", "Which supplier is cheapest for copper winding wire and by how much?"]
)
def test_cheapest_supplier_compares_price_records_contracts_and_last_prices(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,
    query: str,  # noqa: F811
) -> None:
    _ordered(shop, outbox)
    shop.execute(text("update item set name = 'Copper winding wire' where code = 'B'"))
    shop.execute(text("update po set created_at = '2026-11-06 09:00:00+05:30'"))
    _price(shop, "S1", "B", "190.00")
    _price(shop, "S2", "B", "170.25", contract=None)
    _price(shop, "S3", "B", "1.00", contract=None, valid_to="2026-11-05")
    shop.commit()

    result = read_tool(shop, assistant_buyer, "compare_supplier_prices", query=query)

    assert result["item"] == "Copper winding wire" and result["code"] == "B"
    assert [(r["source"], r["price"]) for r in result["prices"]] == [
        ("price record", "170.25"),
        ("last price paid", "180"),
        ("contract", "190"),
    ]
    assert result["lowest_price"]["supplier"] == "Bravo Supplies"
    assert result["next_supplier"]["supplier"] == "Alpha Traders"
    assert result["difference_per_unit"] == "9.75"


@pytest.mark.parametrize("query", ["RM-08 Copper winding wire", "copper winding wire", "rm-08"])
def test_stock_lookup_accepts_the_item_code_and_name_together(
    shop: Session,
    assistant_buyer: int,
    query: str,  # noqa: F811
) -> None:
    shop.execute(
        text(
            "insert into item (code, name, category_code, base_uom, active, stocked) "
            "values ('RM-08', 'Copper winding wire', 'C1', 'KGS', true, true)"
        )
    )
    shop.execute(
        text(
            "insert into stock_opening (item_code, location_code, qty, as_of) "
            "values ('RM-08', 'WH-BLR', 50, '2026-01-01')"
        )
    )

    result = read_tool(shop, assistant_buyer, "stock_status", query=query)

    assert [(r["code"], r["on_hand"], r["uom"]) for r in result["stock"]] == [("RM-08", "50", "KGS")]


def test_order_due_uses_need_by_until_the_supplier_gives_a_date(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,  # noqa: F811
) -> None:
    _ordered(shop, outbox)
    no = "PO-BLR-2627-00001"
    shop.execute(
        text(
            "update po_line set need_by = case when line_no = 1 then date '2026-12-10' else date '2026-12-03' end, "
            "promised_date = case when line_no = 2 then date '2026-12-11' end where po_no = :no"
        ),
        {"no": no},
    )

    result = read_tool(shop, assistant_buyer, "get_order", no=no)

    assert result["next_delivery_date"] == "2026-12-10"
    assert [(line["need_by"], line["due"], line["due_source"]) for line in result["lines"]] == [
        ("2026-12-10", "2026-12-10", "need_by"),
        ("2026-12-03", "2026-12-11", "promised"),
    ]


@pytest.fixture
def copper_at_two_plants(shop: Session) -> None:  # noqa: F811
    shop.execute(
        text(
            "insert into location (code, name, city, loc_short, is_stock_location) values "
            "('NSW-VAD', 'Vadodara fabrication plant and stores', 'Vadodara', 'VAD', true), "
            "('NSW-HSR', 'Hosur assembly unit and stores', 'Hosur', 'HSR', true), "
            "('NSW-HQ', 'Vadodara head office', 'Vadodara', 'NHQ', false), "
            "('PLT-SND', 'Plant 2, Sanand (Ahmedabad)', 'Sanand', 'SND', true)"
        )
    )
    shop.execute(
        text(
            "insert into item (code, name, category_code, base_uom, active, stocked) "
            "values ('NSW-CU-FLAT', 'Tinned ETP copper flat 50 x 10 mm', 'C1', 'KGS', true, true)"
        )
    )
    shop.execute(
        text(
            "insert into stock_opening (item_code, location_code, qty, as_of) values "
            "('NSW-CU-FLAT', 'NSW-VAD', 98, '2026-01-01'), ('NSW-CU-FLAT', 'NSW-HSR', 50, '2026-01-01'), "
            "('NSW-CU-FLAT', 'PLT-SND', 33, '2026-01-01'), ('B', 'NSW-HSR', 65, '2026-01-01')"
        )
    )
    shop.execute(
        text(
            "insert into item_location (item_code, location_code, reorder_policy, reorder_point, safety_stock) values "
            "('NSW-CU-FLAT', 'NSW-VAD', 'rop', 130, 25), ('NSW-CU-FLAT', 'NSW-HSR', 'rop', 65, 15), "
            "('NSW-CU-FLAT', 'PLT-SND', 'rop', 40, 5), ('B', 'NSW-HSR', 'rop', 65, 15)"
        )
    )
    shop.commit()


@pytest.mark.parametrize(
    ("place", "code", "on_hand", "point", "below_by"),
    [
        ("Hosur", "NSW-HSR", "50", "65", "15"),
        ("Vadodara", "NSW-VAD", "98", "130", "32"),
        ("plant 2", "PLT-SND", "33", "40", "7"),
        ("nsw-hsr", "NSW-HSR", "50", "65", "15"),
    ],
)
@pytest.mark.usefixtures("copper_at_two_plants")
def test_reorder_gap_uses_the_stock_and_threshold_at_the_named_place(
    shop: Session,
    assistant_buyer: int,
    place: str,
    code: str,
    on_hand: str,
    point: str,
    below_by: str,  # noqa: F811
) -> None:
    result = read_tool(shop, assistant_buyer, "stock_status", location=place, below_reorder=True)

    assert [(r["code"], r["location"], r["on_hand"], r["reorder_point"], r["below_by"]) for r in result["stock"]] == [
        ("NSW-CU-FLAT", code, on_hand, point, below_by)
    ]


@pytest.mark.usefixtures("copper_at_two_plants")
def test_chat_lists_hosur_reorder_gaps_in_a_short_table(shop: Session, assistant_buyer: int) -> None:  # noqa: F811
    gw, provider = gateway()

    got = assistant.ask(
        shop, shop.info["slug"], assistant_buyer, "Which items are below reorder point at Hosur and by how much?", gw
    )

    assert got.tools_used == ["stock_status"] and provider.calls == []
    assert "below the reorder point at Hosur" in got.text
    assert "| On hand | Unreserved | Reorder point | Below by | Unit |" in got.text
    assert "| NSW-CU-FLAT | 50 | 50 | 65 | 15 | KGS |" in got.text
    assert "Vadodara" not in got.text and "Sanand" not in got.text and "Seal" not in got.text


def test_stock_questions_keep_the_place_whichever_side_of_the_stock_phrase_it_is_on() -> None:
    assert assistant_stock.question_params(
        "Which items at Hosur are below reorder point?"
    ) == assistant_stock.StockQuery(location="Hosur", below_reorder=True)
    assert assistant_stock.question_params("How much copper flat at Vadodara is usable?") == assistant_stock.StockQuery(
        query="copper flat", location="Vadodara"
    )
    assert assistant_stock.question_params("How much copper flat is in stock?") == assistant_stock.StockQuery(
        query="copper flat"
    )


def _chat_events(response: Any) -> list[dict[str, Any]]:
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


def _chat_text(response: Any) -> str:
    return "".join(event["content"] for event in _chat_events(response) if event["type"] == "token")


@pytest.mark.parametrize("switch", ["company setting", "capability"])
@pytest.mark.usefixtures("copper_at_two_plants")
def test_both_asking_endpoints_share_the_read_switch_and_keep_stock_to_one_place(
    shop: Session,
    assistant_buyer: int,
    switch: str,  # noqa: F811
) -> None:
    # Given the default draft policy is off and the assistant is on
    # the policy table is insert-only for the app login: switch drafts off with a new revision
    shop.execute(
        text(
            "insert into ai_capability_policy_version "
            "(capability, effective_from, revision, enabled, parameters, reason, created_at, created_by) "
            "select capability, effective_from, revision + 1, false, parameters, 'Test: drafts off', now(), 'service:test' "
            "from ai_capability_policy_version where capability = 'assistant.act' "
            "order by effective_from desc, revision desc limit 1"
        )
    )
    shop.commit()
    headers = {**_headers(shop.info["slug"], assistant_buyer, "Buyer"), "Idempotency-Key": "stock-vadodara"}
    question = "How much copper flat is usable at Vadodara?"

    chat = client.post("/api/chat", json={"message": question}, headers=headers)
    asked = client.post("/api/ai/assistant/ask", json={"question": question}, headers=headers)

    assert chat.status_code == asked.status_code == 200
    answer = _chat_text(chat)
    assert asked.json()["answer"] == answer
    assert "98 KGS of usable stock at Vadodara" in answer.splitlines()[0]
    assert "| NSW-CU-FLAT | 98 | 73 | 0 | KGS |" in answer
    assert "Hosur" not in answer and "count:" not in answer
    draft = client.post(
        "/api/ai/assistant/ask",
        json={"question": "buy 50 copper flat"},
        headers={**headers, "Idempotency-Key": "draft-copper-flat"},
    )
    assert draft.status_code == 409 and draft.json()["code"] == "disabled"

    # When either of the shared controls is turned off, even a replay is refused
    if switch == "company setting":
        shop.execute(
            text(
                "insert into app_setting (key, value) values ('assistant_enabled', 'false') "
                "on conflict (key) do update set value = 'false'"
            )
        )
    else:
        shop.execute(text("update ai_capability set enabled = false where code = 'assistant'"))
    shop.commit()

    off_chat = client.post("/api/chat", json={"message": question}, headers=headers)
    off_ask = client.post("/api/ai/assistant/ask", json={"question": question}, headers=headers)

    assert _chat_text(off_chat) == assistant.SWITCHED_OFF
    assert off_ask.status_code == 409
    assert off_ask.json() == {"detail": assistant.SWITCHED_OFF, "code": "disabled"}


def test_a_location_scoped_buyer_reads_no_other_locations_order_or_rfq(
    shop: Session,
    outbox: Outbox,
    assistant_buyer: int,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path))
    get_settings.cache_clear()
    # given an order and an RFQ for the Bengaluru store, and a reply file on that RFQ uploaded by someone else
    _, rfq, _ = _ordered(shop, outbox)
    po = "PO-BLR-2627-00001"
    slug = shop.info["slug"]
    reply = files.save_file(
        shop, slug, b"our quote", filename="quote.pdf", content_type="application/pdf",
        doc_type="email_attachment", uploaded_by=None, linked_type="email", linked_id=f"<reply-{rfq}>",
    )  # fmt: skip
    shop.execute(
        text(
            "insert into email_message (message_id, direction, from_addr, linked_type, linked_id) "
            "values (:m, 'in', 'sales@supplier.example', 'rfq', :r)"
        ),
        {"m": f"<reply-{rfq}>", "r": rfq},
    )
    shop.execute(text("insert into location (code, name) values ('WH-OTH', 'Other store') on conflict do nothing"))
    # when the buyer is scoped to another location
    shop.execute(text("update user_role set scope_location = 'WH-OTH' where user_id = :u"), {"u": assistant_buyer})
    shop.commit()

    # then neither the assistant nor the file download shows Bengaluru's records
    assert read_tool(shop, assistant_buyer, "get_order", no=po) == {"error": f"no purchase order called {po}"}
    assert read_tool(shop, assistant_buyer, "get_rfq", no=rfq) == {"error": f"no quotation request called {rfq}"}
    listed = read_tool(shop, assistant_buyer, "list_orders")
    assert (listed["count_matching"], listed["orders"]) == (0, [])
    headers = _headers(slug, assistant_buyer, "Buyer")
    assert client.get(f"/api/files/{reply.id}", headers=headers).status_code == 403

    # and scoped to Bengaluru, the same buyer reads them all
    shop.execute(text("update user_role set scope_location = 'WH-BLR' where user_id = :u"), {"u": assistant_buyer})
    shop.commit()
    assert read_tool(shop, assistant_buyer, "get_order", no=po)["no"] == po
    assert read_tool(shop, assistant_buyer, "get_rfq", no=rfq)["no"] == rfq
    assert [o["no"] for o in read_tool(shop, assistant_buyer, "list_orders")["orders"]] == [po]
    assert client.get(f"/api/files/{reply.id}", headers=headers).status_code == 200
    get_settings.cache_clear()
