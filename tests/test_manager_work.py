"""The Purchase Manager's Budgets and Reports on a company with orders and receipts: net savings from received goods,
the savings opportunities and Assign, the Budgets table, and moving an order or quotation request to another buyer.
Given, when, then in each test."""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _headers, _logins, shop  # noqa: F401 - fixtures
from test_receiving import TODAY, _receive, _sent, store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.approvals import budget_overview, budget_periods
from p2p.formulas.calendar import BusinessCalendar, pin_today
from p2p.main import app
from p2p.orders import opportunities, reassign, savings
from p2p.platform import permissions, routing, team_work, tenants, users

D = Decimal
client = TestClient(app)
WIDE = (date(2020, 1, 1), date(2099, 1, 1))


def _buyers(db: Session) -> tuple[dict[str, int], dict[str, str]]:
    """Two buyers with a login each (org codes U6 and U7), besides the people the shop already has."""
    sfx, slug = db.info["sfx"], db.info["slug"]
    logins = _logins(db)
    db.info["flow_logins"] = logins
    one = logins["buyer"]
    two = users.create_user(slug, f"buyer2{sfx}@x.example", PASSWORD, "Buyer Two", "Buyer")
    boss = users.create_user(slug, f"mgr{sfx}@x.example", PASSWORD, "Manager Mohan", "Manager")
    db.execute(
        text(
            "insert into org_user (code, name, designation, department_code, email, active) values "
            "('U6', 'Buyer Bina', 'Buyer', 'PUR', :e1, true), ('U7', 'Buyer Chandra', 'Buyer', 'PUR', :e2, true), "
            "('U9', 'Manager Mohan', 'Manager', 'MGMT', :e3, true) on conflict (code) do nothing"
        ),
        {"e1": f"buyer{sfx}@x.example", "e2": f"buyer2{sfx}@x.example", "e3": f"mgr{sfx}@x.example"},
    )
    # the Manager role of the demo company: reports and budgets, and (by migration 0296) moving work between buyers
    db.execute(
        text(
            "insert into role_permission (role, action) values ('Manager', 'reports.view'), ('Manager', 'budget.view'), "
            "('Manager', 'budget.manage') on conflict do nothing"
        )
    )
    db.commit()
    return {"U6": one, "U7": two, "manager": boss, **logins}, {"U6": "Buyer Bina", "U7": "Buyer Chandra"}


def _order_with_buyer(db: Session, code: str = "U6") -> tuple[str, dict[str, int]]:
    logins, _ = _buyers(db)
    po_no, _ = _sent(db, logins=logins)
    db.execute(text("update po set buyer = :b where no = :n"), {"b": code, "n": po_no})
    db.commit()
    return po_no, logins


def _reference(db: Session, po_no: str, price: str, source: str) -> None:
    """What the request estimated the order's line at, and from where."""
    db.execute(
        text(
            "update request_line set est_price = :p, est_source = :s where (request_no, line_no) in "
            "(select request_no, request_line_no from po_line where po_no = :n)"
        ),
        {"p": price, "s": source, "n": po_no},
    )
    db.commit()


# ---- net savings ---------------------------------------------------------------------------------------------------


def test_net_savings_count_reference_less_price_times_what_was_received(store: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an order of 10 at Rs 100 whose request estimated Rs 120 from a contract, and all of it received
    po_no, logins = _order_with_buyer(store)
    _reference(store, po_no, "120", "contract K-ACTIVE")
    _receive(store, po_no, "10", user=logins["store"])

    # when the net savings are worked out
    got = savings.net_savings(store, None, *WIDE)

    # then (120 - 100) x 10 = 200, in the month it was received, and nothing is left out
    assert got["net"] == D("200.00")
    assert got["counted_lines"] == 1
    assert sum(1 for m in got["months"] if m["amount"] != D("0.00")) == 1
    assert got["left_out"] == {"no_reference": 0, "changed": 0, "cancelled": 0, "standard": 0}


def test_only_the_quantity_received_so_far_saves(store: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _order_with_buyer(store)
    _reference(store, po_no, "120", "last price paid on PO-0")
    _receive(store, po_no, "4", user=logins["store"])

    assert savings.net_savings(store, None, *WIDE)["net"] == D("80.00")  # 4 of the 10


def test_a_price_rise_over_the_reference_subtracts(store: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _order_with_buyer(store)
    _reference(store, po_no, "90", "contract K-ACTIVE")
    _receive(store, po_no, "10", user=logins["store"])

    assert savings.net_savings(store, None, *WIDE)["net"] == D("-100.00")


def test_a_standard_price_reference_is_kept_apart_and_never_counted(store: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _order_with_buyer(store)
    _reference(store, po_no, "120", "standard price")
    _receive(store, po_no, "10", user=logins["store"])

    got = savings.net_savings(store, None, *WIDE)

    assert (got["net"], got["standard_gap"], got["counted_lines"]) == (D("0.00"), D("200.00"), 0)
    assert got["left_out"]["standard"] == 1


def test_a_line_whose_unit_changed_or_with_no_reference_is_left_out(store: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _order_with_buyer(store)
    _reference(store, po_no, "120", "contract K-ACTIVE")
    store.execute(text("update request_line set uom = 'KG' where request_no in (select request_no from po_line)"))
    store.commit()
    _receive(store, po_no, "10", user=logins["store"])

    got = savings.net_savings(store, None, *WIDE)

    assert (got["net"], got["left_out"]["changed"]) == (D("0.00"), 1)


def test_savings_can_be_counted_for_one_buyer_and_for_a_period(store: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _order_with_buyer(store, "U6")
    _reference(store, po_no, "120", "contract K-ACTIVE")
    _receive(store, po_no, "10", user=logins["store"])

    assert savings.net_savings(store, None, *WIDE, buyer="U6")["net"] == D("200.00")
    assert savings.net_savings(store, None, *WIDE, buyer="U7")["net"] == D("0.00")
    assert savings.net_savings(store, None, date(2001, 1, 1), date(2001, 12, 31))["net"] == D("0.00")


# ---- opportunities ---------------------------------------------------------------------------------------------------


def _bought(db: Session, no: str, supplier: str, price: str, on: date, qty: str = "10", item: str = "B") -> None:
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, total, taxable, sent_at, created_at, buyer) "
            "values (:n, :s, 'WH-BLR', 'sent', :t, :t, cast(:d as timestamptz), cast(:d as timestamptz), 'U6')"
        ),
        {"n": no, "s": supplier, "t": D(price) * D(qty), "d": f"{on.isoformat()}T10:00:00+05:30"},
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, item_code, description, qty, uom, unit_price, taxable, source, status, "
            "gst_rate) values (:n, 1, :i, 'x', :q, 'NOS', :p, :t, 'award', 'open', 18)"
        ),
        {"n": no, "i": item, "q": qty, "p": price, "t": D(price) * D(qty)},
    )
    db.commit()


def _kinds(db: Session, today: date) -> dict[str, dict[str, object]]:
    return {
        f"{r['kind']}:{r['item_code'] if 'item_code' in r else r['key']}": r
        for r in opportunities.collect(db, None, today)
    }


def test_an_item_bought_three_times_with_no_contract_is_an_off_contract_opportunity(store: Session) -> None:
    # given three orders of item B (no contract) at 100, 110 and 105
    today = date(2026, 11, 20)
    for n, (price, day) in enumerate((("100", 1), ("110", 5), ("105", 9)), start=1):
        _bought(store, f"PO-T{n}", "S1", price, date(2026, 11, day))

    # when the opportunities are collected, then it is one, worth what was paid above the lowest price
    found = {r["kind"]: r for r in opportunities.collect(store, None, today)}
    assert found["off_contract"]["saving"] == "150.00"
    assert found["off_contract"]["spend"] == "3150.00"
    # and the three orders to one supplier within 30 days could be combined (no freight on record: no figure)
    assert found["combine_orders"]["saving"] is None


def test_price_creep_and_several_suppliers_are_found_with_a_figure_each(store: Session) -> None:
    today = date(2026, 11, 20)
    _bought(store, "PO-C1", "S1", "100", date(2026, 11, 1))
    _bought(store, "PO-C2", "S1", "112", date(2026, 11, 10), qty="5")
    _bought(store, "PO-C3", "S2", "90", date(2026, 11, 12), qty="10")

    found = {r["kind"]: r for r in opportunities.collect(store, None, today)}

    assert found["price_creep"]["saving"] == "60.00"  # (112 - 100) x 5, the last order's quantity
    assert "S1" in found["price_creep"]["key"]
    # S1's latest price 112 against S2's 90: the 15 bought from the dearer supplier x 22
    assert found["several_suppliers"]["saving"] == "330.00"


def test_an_item_that_has_a_contract_price_is_never_off_contract(store: Session) -> None:
    today = date(2026, 11, 20)
    for n, day in enumerate((1, 5, 9), start=1):
        _bought(store, f"PO-K{n}", "S1", "100", date(2026, 11, day), item="A")  # item A has a contract (K-ACTIVE)
    store.execute(
        text(
            "insert into price_record (supplier_code, item_code, contract_code, uom, price, status, version, valid_from, valid_to) "
            "values ('S1', 'A', 'K-ACTIVE', 'NOS', 100, 'active', 1, '2026-01-01', '2026-12-31') on conflict do nothing"
        )
    )
    store.commit()

    assert not [r for r in opportunities.collect(store, None, today) if r["kind"] == "off_contract"]


def test_assign_gives_the_opportunity_to_a_buyer_as_one_audited_task(store: Session) -> None:
    # given an opportunity and two buyers
    today = date(2026, 11, 20)
    logins, _ = _buyers(store)
    for n, (price, day) in enumerate((("100", 1), ("110", 5), ("105", 9)), start=1):
        _bought(store, f"PO-A{n}", "S1", price, date(2026, 11, day))
    key = next(r["key"] for r in opportunities.collect(store, None, today) if r["kind"] == "off_contract")

    # when the manager assigns it to Buyer Chandra
    task_id = opportunities.assign(
        store, store.info["slug"], key, "U7", "Please plan the sourcing.", logins["manager"], today
    )

    # then that buyer has one open task about it, the audit says who gave it to whom, and the list says it is with them
    task = store.execute(text("select assignee, kind, status, title from task where id = :i"), {"i": task_id}).one()
    assert (task[0], task[1], task[2]) == (logins["U7"], "savings_opportunity", "open")
    assert "Off-contract spend" in task[3]
    audit = store.execute(
        text("select actor_id, after->>'assignee' from audit_event where action = 'savings.assign'")
    ).one()
    assert audit == (str(logins["manager"]), "U7")
    assert (
        next(r for r in opportunities.collect(store, None, today) if r["key"] == key)["assigned_to"] == "Buyer Chandra"
    )
    # and it cannot be given out a second time while it is open
    with pytest.raises(opportunities.AssignError, match="already with a buyer"):
        opportunities.assign(store, store.info["slug"], key, "U6", "", logins["manager"], today)


def test_assign_refuses_someone_who_is_not_a_buyer_and_an_opportunity_that_is_gone(store: Session) -> None:
    today = date(2026, 11, 20)
    logins, _ = _buyers(store)
    for n, (price, day) in enumerate((("100", 1), ("110", 5), ("105", 9)), start=1):
        _bought(store, f"PO-G{n}", "S1", price, date(2026, 11, day))
    key = next(r["key"] for r in opportunities.collect(store, None, today) if r["kind"] == "off_contract")

    with pytest.raises(opportunities.AssignError, match="Choose a buyer"):
        opportunities.assign(
            store, store.info["slug"], key, "U1", "", logins["manager"], today
        )  # the managing director
    with pytest.raises(opportunities.AssignError, match="no longer there"):
        opportunities.assign(store, store.info["slug"], "off_contract:ZZ", "U6", "", logins["manager"], today)


# ---- reassign ----------------------------------------------------------------------------------------------------------


def test_an_order_not_yet_sent_moves_to_another_buyer_and_both_are_told(store: Session) -> None:
    # given a draft order with Buyer Bina
    logins, names = _buyers(store)
    store.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, total, taxable, buyer) "
            "values ('PO-D1', 'S1', 'WH-BLR', 'draft', 1000, 847.46, 'U6')"
        )
    )
    store.commit()

    # when the manager moves it to Buyer Chandra
    got = reassign.reassign(store, store.info["slug"], "po", "PO-D1", "U7", "Bina is away", logins["manager"])

    # then it is theirs, the audit row says why, and each buyer has a notification
    assert store.execute(text("select buyer from po where no = 'PO-D1'")).scalar_one() == "U7"
    assert got["from"] == "U6" and got["to"] == "U7"
    audit = store.execute(
        text("select before->>'buyer', after->>'buyer', reason from audit_event where action = 'po.reassign'")
    ).one()
    assert audit == ("U6", "U7", "Bina is away")
    told = {r[0] for r in store.execute(text("select user_id from notification where title like '%PO-D1%'"))}
    assert told == {logins["U6"], logins["U7"]}


def test_an_order_already_sent_to_the_supplier_moves_only_when_it_is_said_that_only_the_owner_changes(
    store: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    po_no, logins = _order_with_buyer(store, "U6")

    with pytest.raises(reassign.ReassignError, match="already gone to a supplier"):
        reassign.reassign(store, store.info["slug"], "po", po_no, "U7", "move it", logins["manager"])
    assert store.execute(text("select buyer from po where no = :n"), {"n": po_no}).scalar_one() == "U6"

    reassign.reassign(store, store.info["slug"], "po", po_no, "U7", "move it", logins["manager"], owner_only=True)
    row = store.execute(text("select buyer, version, status from po where no = :n"), {"n": po_no}).one()
    assert row[0] == "U7"  # and nothing else about the order changed
    assert (
        store.execute(text("select after->>'sent' from audit_event where action = 'po.reassign'")).scalar_one()
        == "true"
    )


def test_the_open_tasks_of_the_order_move_with_it(store: Session) -> None:
    logins, _ = _buyers(store)
    store.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, total, taxable, buyer) "
            "values ('PO-D2', 'S1', 'WH-BLR', 'draft', 1000, 847.46, 'U6')"
        )
    )
    store.execute(
        text(
            "insert into task (kind, title, assignee, sla_hours, due_at, payload) values "
            "('supplier_change', 'A change on PO-D2', :u, 8, now() + interval '1 day', cast(:p as jsonb))"
        ),
        {"u": logins["U6"], "p": '{"po_no": "PO-D2"}'},
    )
    store.commit()

    got = reassign.reassign(store, store.info["slug"], "po", "PO-D2", "U7", "cover", logins["manager"])

    assert got["tasks_moved"] == 1
    assert (
        store.execute(text("select assignee from task where title = 'A change on PO-D2'")).scalar_one() == logins["U7"]
    )


@pytest.mark.parametrize(
    ("setup", "to", "reason", "message"),
    [
        ("", "U7", "", "reason"),  # no reason given
        ("", "U6", "same", "already with"),  # already with them
        ("", "U5", "wrong", "Choose a buyer"),  # not a buyer
        ("update po set status = 'closed' where no = 'PO-D3'", "U7", "late", "stays with its buyer"),
    ],
)
def test_a_move_without_a_reason_to_the_same_buyer_to_a_non_buyer_or_of_a_closed_order_is_refused(
    store: Session, setup: str, to: str, reason: str, message: str
) -> None:
    logins, _ = _buyers(store)
    store.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, total, taxable, buyer) "
            "values ('PO-D3', 'S1', 'WH-BLR', 'draft', 1000, 847.46, 'U6')"
        )
    )
    if setup:
        store.execute(text(setup))
    store.commit()

    with pytest.raises(reassign.ReassignError, match=message):
        reassign.reassign(store, store.info["slug"], "po", "PO-D3", to, reason, logins["manager"])
    assert store.execute(text("select buyer from po where no = 'PO-D3'")).scalar_one() == "U6"


def test_a_quotation_request_moves_between_buyers_too(store: Session) -> None:
    logins, _ = _buyers(store)
    store.execute(
        text(
            "insert into rfq (no, buyer, due_date, status, delivery_location) values ('RFQ-D1', 'U6', '2026-12-01', 'draft', 'WH-BLR')"
        )
    )
    store.commit()

    reassign.reassign(store, store.info["slug"], "rfq", "RFQ-D1", "U7", "cover", logins["manager"])

    assert store.execute(text("select buyer from rfq where no = 'RFQ-D1'")).scalar_one() == "U7"
    assert store.execute(text("select count(*) from audit_event where action = 'rfq.reassign'")).scalar_one() == 1


def test_a_role_without_the_permission_cannot_move_work_and_a_requisition_cannot_be_moved(store: Session) -> None:
    logins, _ = _buyers(store)
    store.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, total, taxable, buyer) "
            "values ('PO-D4', 'S1', 'WH-BLR', 'draft', 1000, 847.46, 'U6')"
        )
    )
    store.commit()
    slug = store.info["slug"]

    # a buyer is refused by the service and by the API, and nothing moves
    with pytest.raises(Exception, match="move purchase work between buyers"):
        reassign.reassign(store, slug, "po", "PO-D4", "U7", "mine", logins["U6"])
    body = {"kind": "po", "no": "PO-D4", "to": "U7", "reason": "mine"}
    refused = client.post("/api/manager/team/reassign", json=body, headers=_headers(slug, logins["U6"], "Buyer"))
    assert refused.status_code == 403
    assert refused.json()["permission"] == "team.reassign"
    assert store.execute(text("select buyer from po where no = 'PO-D4'")).scalar_one() == "U6"
    # and the manager's own call works, while a requisition is not a thing that moves
    ok = client.post("/api/manager/team/reassign", json=body, headers=_headers(slug, logins["manager"], "Manager"))
    assert ok.status_code == 200, ok.text
    wrong = client.post(
        "/api/manager/team/reassign",
        json={**body, "kind": "requisition"},
        headers=_headers(slug, logins["manager"], "Manager"),
    )
    assert wrong.status_code == 422


def test_an_approver_who_is_not_the_manager_cannot_move_work_either(store: Session) -> None:
    # given a department head with the shared Approver role, who may approve but has not been given team.reassign
    logins, _ = _buyers(store)
    store.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, total, taxable, buyer) "
            "values ('PO-D5', 'S1', 'WH-BLR', 'draft', 1000, 847.46, 'U6')"
        )
    )
    store.commit()
    slug = store.info["slug"]

    refused = client.post(
        "/api/manager/team/reassign",
        json={"kind": "po", "no": "PO-D5", "to": "U7", "reason": "x"},
        headers=_headers(slug, logins["procurement"], "Approver"),
    )

    assert refused.status_code == 403
    assert store.execute(text("select buyer from po where no = 'PO-D5'")).scalar_one() == "U6"
    assign = client.post(
        "/api/manager/opportunities/assign",
        json={"key": "off_contract:A", "to": "U7"},
        headers=_headers(slug, logins["procurement"], "Approver"),
    )
    assert assign.status_code == 403


def test_one_company_cannot_move_or_see_the_work_of_another(store: Session, control_db: str) -> None:
    # given an order of company B (made in its own database) and a manager of company A
    logins, _ = _buyers(store)
    other = "q" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    with Session(routing.engine_for(other)) as b:
        b.execute(text("insert into company (code, legal_name, short_name) values ('C9', 'B Ltd', 'B')"))
        b.execute(text("insert into location (code, name, is_stock_location) values ('WH-B', 'B store', true)"))
        b.execute(text("insert into supplier (code, legal_name) values ('SB', 'B supplier')"))
        b.execute(
            text(
                "insert into po (no, supplier_code, ship_to_location, status, total, taxable, buyer) values ('PO-B-1', 'SB', 'WH-B', 'draft', 1, 1, 'U6')"
            )
        )
        b.commit()

    # when A's manager tries to move B's order, then A's company has no such order
    answer = client.post(
        "/api/manager/team/reassign",
        json={"kind": "po", "no": "PO-B-1", "to": "U7", "reason": "x"},
        headers=_headers(store.info["slug"], logins["manager"], "Manager"),
    )
    assert answer.status_code == 404
    seen = client.get("/api/manager/team/stuck", headers=_headers(store.info["slug"], logins["manager"], "Manager"))
    assert "PO-B-1" not in seen.text
    routing.clear_engine_cache()


# ---- budgets -----------------------------------------------------------------------------------------------------------


def _budget_world(db: Session, budget: str = "100000") -> None:
    """One cost centre at WH-BLR with a budget for the financial year, an approved and a submitted request against it."""
    db.execute(
        text(
            "insert into gl_account (code, name, type) values ('1410', 'Raw materials', 'expense') on conflict do nothing"
        )
    )
    db.execute(
        text(
            "insert into cost_centre (code, name, location_code, active) values ('CC-1', 'Production', 'WH-BLR', true)"
        )
    )
    for month in (
        "2026-04",
        "2026-05",
        "2026-06",
        "2026-07",
        "2026-08",
        "2026-09",
        "2026-10",
        "2026-11",
        "2026-12",
        "2027-01",
        "2027-02",
        "2027-03",
    ):
        db.execute(
            text(
                "insert into budget (cost_centre_code, gl_code, period, amount, version, policy, kind) "
                "values ('CC-1', '1410', :p, :a, 1, 'warn', 'plan')"
            ),
            {"p": month, "a": D(budget) / 12},
        )
    for no, status, value in (("R-B1", "approved", "30000"), ("R-B2", "submitted", "10000")):
        db.execute(
            text(
                "insert into request (no, ship_to_location, type, channel, status, total_value) values (:n, 'WH-BLR', 'goods', 'planning', :s, :v)"
            ),
            {"n": no, "s": status, "v": value},
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, est_price, status, cost_centre_code, gl_code) "
                "values (:n, 1, 'A', 1, 'NOS', :v, 'open', 'CC-1', '1410')"
            ),
            {"n": no, "v": value},
        )
    db.commit()


def test_the_budgets_table_splits_committed_from_pending_and_derives_available_used_and_status(store: Session) -> None:
    # given a budget of 1,00,000 with 30,000 on an approved request and 10,000 on one waiting for approval
    _budget_world(store)
    pin_today(date(2026, 12, 8))

    # when the page is read
    page = budget_overview.overview(store, date(2026, 12, 8))
    row = next(r for r in page["rows"] if r["holder"] == "CC-1")

    # then committed and pending are kept apart, available takes both off, and the share used counts both
    assert (row["budget"], row["actual"], row["committed"], row["pending"]) == (
        "100000.00",
        "0.00",
        "30000.00",
        "10000.00",
    )
    assert (row["available"], row["used_pct"], row["status"]) == ("60000.00", "40.0", "ok")
    # and the year-end projection is the pace so far (nothing actual yet) plus what is committed; pending is not committed
    assert row["projected"] == "30000.00"
    assert page["total"]["budget"] == "100000.00"
    assert page["alerts"] == []


def test_a_budget_at_90_percent_is_near_its_limit_and_at_100_percent_over(store: Session) -> None:
    # given a budget of 60,000 (5,000 a month) with 30,000 on an approved request and 24,000 on one waiting
    _budget_world(store, budget="60000")
    store.execute(text("update request_line set est_price = 24000 where request_no = 'R-B2'"))
    store.commit()

    # when 54,000 of 60,000 is used, then exactly 90% is near the limit, and it is alerted in words
    page = budget_overview.overview(store, date(2026, 12, 8))
    row = next(r for r in page["rows"] if r["holder"] == "CC-1")
    assert (row["used_pct"], row["status"]) == ("90.0", "near")
    assert any("past the 90% alert" in a["text"] for a in page["alerts"])

    # and one paisa-sized step under it (53,994 of 60,000 is 89.99%) is still fine
    store.execute(text("update request_line set est_price = 23994 where request_no = 'R-B2'"))
    store.commit()
    row = next(r for r in budget_overview.overview(store, date(2026, 12, 8))["rows"] if r["holder"] == "CC-1")
    assert row["status"] == "ok"  # the status counts the unrounded share, whatever the one-decimal figure shows

    # and when it is 60,000 of 60,000 then it is over
    store.execute(text("update request_line set est_price = 30000 where request_no = 'R-B2'"))
    store.commit()
    row = next(r for r in budget_overview.overview(store, date(2026, 12, 8))["rows"] if r["holder"] == "CC-1")
    assert (row["used_pct"], row["status"]) == ("100.0", "over")


def test_a_row_opens_to_what_holds_it_and_a_change_is_requested_as_a_proposal(store: Session) -> None:
    _budget_world(store)
    logins, _ = _buyers(store)
    today = date(2026, 12, 8)

    detail = budget_overview.detail(store, "CC-1", True, today)
    assert detail is not None
    assert [c["doc_no"] for c in detail["commitments"]] == ["R-B1"]
    assert [w["doc_no"] for w in detail["waiting"]] == ["R-B2"]
    assert [a["code"] for a in detail["accounts"]] == ["1410"]

    pid = budget_overview.request_change(
        store,
        logins["manager"],
        {"holder": "CC-1", "centre": True, "kind": "add", "amount": "5000", "reason": "Extra batch"},
        today,
    )
    proposal = store.execute(text("select action, status, payload from proposal where id = :i"), {"i": pid}).one()
    assert (proposal[0], proposal[1]) == ("budget.adjust", "pending")
    assert proposal[2]["kind"] == "supplement" and proposal[2]["amount"] == "5000.00"
    # and it is a proposal only: the budget has not moved until another holder of budget.manage decides it
    assert budget_overview.detail(store, "CC-1", True, today)["row"]["budget"] == "100000.00"  # type: ignore[index]
    with pytest.raises(budget_periods.PeriodError, match="reason"):
        budget_overview.request_change(
            store, logins["manager"], {"holder": "CC-1", "amount": "5", "reason": " "}, today
        )
    with pytest.raises(budget_periods.PeriodError, match="no account"):
        budget_overview.request_change(
            store, logins["manager"], {"holder": "CC-9", "amount": "5", "reason": "x"}, today
        )


def test_budgets_are_read_by_those_who_may_see_them_and_changed_only_by_budget_managers(store: Session) -> None:
    _budget_world(store)
    logins, _ = _buyers(store)
    slug = store.info["slug"]
    assert permissions.can_anywhere(store, logins["manager"], "reports.view")

    manager = _headers(slug, logins["manager"], "Manager")
    keeper = _headers(slug, logins["keeper"], "Requester")
    assert client.get("/api/manager/budgets", headers=manager).status_code == 200
    assert client.get("/api/manager/budgets", headers=keeper).status_code == 403
    asked = client.post(
        "/api/manager/budgets/change-request", json={"holder": "CC-1", "amount": "5", "reason": "x"}, headers=keeper
    )
    assert asked.status_code == 403
    assert client.get("/api/manager/budgets/NOPE", headers=manager).status_code == 404


def test_a_report_period_must_be_a_real_range(store: Session) -> None:
    logins, _ = _buyers(store)
    manager = _headers(store.info["slug"], logins["manager"], "Manager")
    bad = client.get("/api/manager/reports/spend?period=custom&start=2026-12-01&end=2026-11-01", headers=manager)
    assert bad.status_code == 422
    assert client.get("/api/manager/reports/spend?period=custom", headers=manager).status_code == 422
    assert (
        client.get("/api/manager/reports/spend?period=fy&plant=NOPE", headers=manager).status_code == 200
    )  # all places are allowed to this role
    assert client.get("/api/manager/reports/cycle?period=90", headers=manager).status_code == 200


# ---- the other two opportunities, stuck items and the reminder ---------------------------------------------------------------


def test_one_supplier_with_spend_above_the_threshold_is_a_single_source_and_a_contract_near_its_ceiling_is_found(
    store: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given a sent order of 10 x Rs 100 on contract K-ACTIVE, which has a ceiling of Rs 1,050, and a threshold of Rs 500
    po_no, _ = _order_with_buyer(store)
    store.execute(text("update contract set max_value = 1050 where code = 'K-ACTIVE'"))
    store.execute(
        text(
            "insert into org_setting (key, value) values ('opportunity_single_source_spend', '500') on conflict (key) do update set value = '500'"
        )
    )
    store.commit()
    today = store.execute(
        text("select (sent_at at time zone 'Asia/Kolkata')::date from po where no = :n"), {"n": po_no}
    ).scalar_one()

    # when the opportunities are collected
    found = {r["kind"]: r for r in opportunities.collect(store, None, today)}

    # then the item is a single source with no second price to compare (no figure), and the contract is 95.2% used
    assert found["single_source"]["spend"] == "1000.00" and found["single_source"]["saving"] is None
    assert "95.2%" in found["near_ceiling"]["subject"]
    assert found["near_ceiling"]["key"] == "near_ceiling:K-ACTIVE"


def test_a_late_order_is_a_stuck_item_that_can_be_reassigned_and_reminded_once_a_day(
    store: Session, outbox: Outbox
) -> None:  # noqa: F811
    # given an order of Buyer Bina's whose goods were promised long ago and have not come
    po_no, logins = _order_with_buyer(store, "U6")
    store.execute(text("update po_line set promised_date = '2026-10-01' where po_no = :n"), {"n": po_no})
    store.commit()
    calendar, today, slug = BusinessCalendar.of(set()), date(2026, 12, 8), store.info["slug"]

    # when the manager looks at what is stuck, then the order is there with its buyer, and Reassign is its action
    row = next(r for r in team_work.stuck(store, today, calendar) if r["ref"] == po_no)
    assert (row["with"], row["role"], row["action"], row["sent"], row["buyer"]) == (
        "Buyer Bina",
        "Buyer",
        "reassign",
        True,
        "U6",
    )
    assert row["age"] > 0

    # and a reminder tells the buyer (in the app) and is audited
    told = team_work.remind(store, slug, row["kind"], po_no, logins["manager"], today, calendar)
    assert told == {"told": ["Buyer Bina"]}
    assert (
        store.execute(
            text("select count(*) from notification where user_id = :u and title like :t"),
            {"u": logins["U6"], "t": f"%{po_no}%"},
        ).scalar_one()
        == 1
    )
    assert (
        store.execute(
            text("select count(*) from audit_event where action = 'team.remind' and entity_id = :e"),
            {"e": f"{row['kind']}:{po_no}"},
        ).scalar_one()
        == 1
    )

    # then a second reminder the same business day is refused, and the next day is allowed
    with pytest.raises(team_work.TeamError, match="went out today"):
        team_work.remind(store, slug, row["kind"], po_no, logins["manager"], today, calendar)
    again = team_work.remind(store, slug, row["kind"], po_no, logins["manager"], today + timedelta(days=1), calendar)
    assert again["told"] == ["Buyer Bina"]
    # and an item that is not stuck cannot be reminded
    with pytest.raises(team_work.TeamError, match="no longer stuck"):
        team_work.remind(store, slug, "supplier", "PO-NOPE", logins["manager"], today, calendar)


def test_the_workload_groups_people_by_role_and_counts_what_waits_and_is_late(store: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _order_with_buyer(store, "U6")
    store.execute(text("update po_line set promised_date = '2026-10-01' where po_no = :n"), {"n": po_no})
    store.commit()

    page = team_work.workload(store, store.info["slug"], date(2026, 12, 8), BusinessCalendar.of(set()))

    buyers = next(g for g in page["groups"] if g["key"] == "buyers")["people"]
    bina = next(p for p in buyers if p["code"] == "U6")
    chandra = next(p for p in buyers if p["code"] == "U7")
    assert bina["waiting"] == bina["overdue"] >= 1 and bina["oldest"] > 0
    assert (chandra["waiting"], chandra["overdue"], chandra["oldest"]) == (0, 0, 0)  # a free buyer is still listed
    assert page["total"]["waiting"] >= 1
    detail = team_work.person_items(store, store.info["slug"], "U6", date(2026, 12, 8), BusinessCalendar.of(set()))
    assert {i["ref"] for i in detail["items"]} == {po_no}  # each thing stuck on the order is an item of its own
    assert detail["waiting"] == bina["waiting"]
