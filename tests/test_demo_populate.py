"""The five Apex review boards have live records created by reset and populate."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today, pin_today, today_is_pinned
from p2p.main import app
from p2p.orders.selection_rule import rule_for
from p2p.platform import demo, demo_cases, emails, mail, plan_progress, routing, tenants
from p2p.requests import jobs as request_jobs

pytestmark = pytest.mark.shipped_demo  # the company as `demo reset` leaves it

REVIEW_DAY = date(2026, 12, 4)
BOARDS = {
    "admin": "admin",
    "manager": "manager",
    "buyer": "buyer",
    "finance": "finance",
    "operations": "operations",
}


@dataclass
class Review:
    slug: str
    db: Session
    result: demo_cases.Populated


@pytest.fixture(scope="module")
def review(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Review]:
    folder = tmp_path_factory.mktemp("apex-review")
    slug = "apexp" + uuid.uuid4().hex[:8]
    previous_day = business_today() if today_is_pinned() else None
    previous_send = mail.send_email
    mail.send_email = lambda to, subject, body, **kw: str(kw.get("message_id"))
    try:
        pin_today(REVIEW_DAY)
        demo.reset_company(demo.company("apex"), folder / "dataset", credentials=None, slug=slug)
        result = demo_cases.populate(slug)
        with tenants.control_session() as control:
            assert (
                control.scalar(
                    text("select count(*) from job where tenant_slug = :t and kind = :k and status = 'queued'"),
                    {"t": slug, "k": request_jobs.CHECK_JOB},
                )
                == 1
            )
        with Session(routing.engine_for(slug)) as db:
            yield Review(slug, db, result)
    finally:
        mail.send_email = previous_send
        pin_today(previous_day)
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


@pytest.mark.scenario
def test_after_apex_reset_and_population_each_review_role_has_live_board_cases(review: Review) -> None:
    # Given the review date and an Apex reset followed by populate
    assert review.result.stopped is None, review.result.stopped
    shortage = review.result.cases["Shortage with no price"]
    assert review.db.execute(
        text("""
            select o.designation, c.status, c.confirmed_by
            from stock_check c join material_request m on m.no = c.mr_no
            join org_user o on o.code = m.requested_by
            where m.no = :m and c.status in ('confirmed', 'corrected') order by c.id desc limit 1
        """),
        {"m": shortage},
    ).one() == ("Operations", "confirmed", "service:autopilot")
    assert review.db.scalar(text("select count(*) from autopilot_policy_version")) == 2
    # When each of the five people opens their own dashboard
    previous_day = business_today() if today_is_pinned() else None
    pin_today(REVIEW_DAY)
    try:
        with TestClient(app) as client:
            for login, board in BOARDS.items():
                signed = client.post(
                    "/api/auth/login",
                    json={
                        "email": f"{login}@apexpumps.example",
                        "password": demo.DEV_PASSWORD,
                    },
                )
                assert signed.status_code == 200, signed.text
                headers = {"Authorization": "Bearer " + signed.json()["access_token"]}
                response = client.get(f"/api/workspace/board/{board}", headers=headers)
                assert response.status_code == 200, response.text
                tiles = response.json()["kpis"]
                # Then all four tiles are present, and only the two allowed Admin tiles and Finance's held invoices may be zero
                assert len(tiles) == 4
                counts = {tile["key"]: tile["value"].split()[0] for tile in tiles}
                if board == "buyer":
                    # the two approved requests of the older cases, the ERP requisition, the maintenance requisition
                    # of four lines, the four requisitions of the combine cases and the two store-check shortfalls
                    # (made by the system, so approved at once), not yet sourced: counted as requisitions, not as lines
                    assert counts["requests-to-buy"] == "10"
                    cards = {
                        c["links"][0]["no"]: c for c in response.json()["recommendations"] if c.get("kind") == "combine"
                    }
                    # two approved requisitions for the same item each: one RFQ for the seals, one order for the castings
                    assert {c["how"] for c in cards.values()} == {"rfq", "po"}
                    assert all(c["area"] == "Combine 2 requisitions" for c in cards.values())
                    assert counts["quotes-to-award"] == "4"
                    # the packaging order nobody answered and the shafts the foundry asks a higher price on
                    assert counts["orders-not-confirmed"] == "2"
                elif board == "operations":
                    assert counts["production-risk"] == "2"
                    delivery = next(tile for tile in tiles if tile["key"] == "deliveries")
                    assert delivery["href"] == "#/goods-receipt/inbound?bucket=overdue"
                    waiting = client.get("/api/receiving/waiting", headers=headers)
                    assert waiting.status_code == 200, waiting.text
                    overdue = [
                        line
                        for order in waiting.json()
                        for line in order["lines"]
                        if Decimal(line["still_due"]) > 0 and line["due"] and line["due"] < REVIEW_DAY.isoformat()
                    ]
                    assert overdue and int(counts["deliveries"]) == len(overdue)
                elif board == "manager":
                    budgets = client.get("/api/workspace/budget-use?watch=true", headers=headers)
                    assert budgets.status_code == 200, budgets.text
                    [trial] = [row for row in budgets.json()["rows"] if row["holder"] == "CC-TRY"]
                    assert Decimal("91") < Decimal(trial["percent"]) < Decimal("93")
                for tile in tiles:
                    if board == "admin" and tile["key"] in {"jobs", "logins"}:
                        assert tile["value"] == "0", tile
                    elif board == "finance" and tile["key"] == "blocked":
                        assert tile["value"] == "0", tile  # the demo's held invoice is a price hold: the buyer's
                    else:
                        assert tile["value"] != "0", (board, tile)
    finally:
        pin_today(previous_day)


@pytest.mark.scenario
def test_apex_starts_with_only_the_five_review_logins_and_weighted_selection(review: Review) -> None:
    expected = {f"{login}@apexpumps.example" for login in BOARDS}
    assert set(review.db.scalars(text("select email from org_user"))) == expected
    assert set(review.db.scalars(text("select role from user_role"))) == {login.title() for login in BOARDS}
    with tenants.control_session() as control:
        found = control.scalars(
            text("select u.email from app_user u join tenant t on t.id = u.tenant_id where t.slug = :s"),
            {"s": review.slug},
        )
        assert set(found) == expected
    selection = rule_for(review.db, REVIEW_DAY)
    assert selection.method == "weighted"
    assert (
        selection.weights.price,
        selection.weights.delivery,
        selection.weights.quality,
        selection.weights.payment_terms,
    ) == (Decimal(50), Decimal(30), Decimal(15), Decimal(5))


@pytest.mark.scenario
def test_apex_issues_new_numbers_and_keeps_its_erp_production_order_numbers(review: Review) -> None:
    request = review.result.cases["Request waiting over seven working days"]
    assert request.startswith("PR-CKN-2627-")
    assert review.result.cases["Payment run"].startswith("PYR-2627-")
    assert set(review.db.scalars(text("select order_no from production_order"))) == {
        "PRO-CKN-2627-00001",
        "PRO-CKN-2627-00002",
    }
    assert (
        review.db.scalar(
            text("select status from payment where no = :no"),
            {
                "no": review.result.cases["Bank returned the transfer"],
            },
        )
        == "failed"
    )


def test_populate_refuses_to_layer_a_second_review_on_top(review: Review) -> None:
    with pytest.raises(demo.DemoError, match="already has requests"):
        demo_cases.populate(review.slug)


@pytest.mark.scenario
def test_imported_apex_requirements_plan_orders_without_creating_mrp_runs(review: Review) -> None:
    assert review.db.scalar(text("select count(*) from mrp_run")) == 0
    rows = plan_progress.orders(review.db, today=REVIEW_DAY)
    assert rows
    assert plan_progress.cards(rows)["not_planned"] == {"value": 0, "sub": "all open orders are planned"}
    (row,) = plan_progress.orders(review.db, plan_no=rows[0]["plan_no"], today=REVIEW_DAY)
    step = next(step for step in row["trail"] if step["key"] == "mrp")
    assert step["done"] and step["name"] == "ERP components"
    assert any(step["done"] and step["name"] == "ERP components" for step in row["detail"]["trail"])


@pytest.mark.scenario
def test_backdated_apex_order_records_match_the_award_approval_and_dispatch_sequence(review: Review) -> None:
    po = review.result.cases["Packaging supplier has not answered"]
    result = review.db.execute(
        text("""
            select a.at, p.created_at, p.approved_at, p.sent_at,
                   v.made_at, av.approved_at as version_approved, v.sent_at as version_sent
            from po p
            join award a on a.rfq_no = p.rfq_no and a.supplier_code = p.supplier_code
            join po_version v on v.po_no = p.no and v.version = p.version
            join po_approved_version av on av.po_no = p.no and av.version = p.approved_version
            where p.no = :po
        """),
        {"po": po},
    ).one()
    assert result.at < result.created_at < result.approved_at < result.sent_at
    assert result.sent_at.date() < REVIEW_DAY
    assert (result.made_at, result.version_approved, result.version_sent) == (
        result.created_at,
        result.approved_at,
        result.sent_at,
    )


@pytest.mark.scenario
def test_apex_v_belt_rfq_has_a_second_supplier_quote_to_compare(review: Review) -> None:
    rfq = review.result.cases["V-belts for the standby test rig. The suppliers have responded to the enquiry."]
    offered = review.db.scalars(text("select supplier_code from quote where rfq_no = :rfq"), {"rfq": rfq})
    assert set(offered) == {"SUP-002", "SUP-006"}


def test_request_and_payment_tags_recognise_new_and_legacy_document_numbers() -> None:
    for number, kind in (
        ("PR-CKN-2627-00005", "request"),
        ("REQ-CKN-2627-00005", "request"),
        ("PYR-2627-0001", "payment_run"),
        ("PR-2627-0001", "payment_run"),
    ):
        tag = emails.parse_plus_tag(f"{kind}+{number}@apexpumps.example")
        assert tag == number
        assert emails._link_from_tag(tag) == (kind, number)


@pytest.mark.scenario
def test_every_apex_order_was_awarded_approved_sent_and_accepted_in_that_order_on_its_own_days(review: Review) -> None:
    rows = review.db.execute(
        text("""
            select p.no, a.at as awarded, p.approved_at, p.sent_at, p.acknowledged_at,
                   (select min(g.created_at) from goods_receipt g where g.po_no = p.no) as received,
                   (select max(g.inspected_at) from goods_receipt g where g.po_no = p.no) as inspected
            from po p left join award a on a.rfq_no = p.rfq_no and a.supplier_code = p.supplier_code
            where p.sent_at is not null
        """)
    ).all()
    assert rows
    for po in rows:
        steps = [
            t for t in (po.awarded, po.approved_at, po.sent_at, po.acknowledged_at, po.received, po.inspected) if t
        ]
        assert steps == sorted(steps), (po.no, steps)


@pytest.mark.scenario
def test_backdated_apex_activity_and_receipts_carry_the_day_of_their_story(review: Review) -> None:
    po = review.result.cases["Foundry missed dispatch"]
    sent_at, acknowledged_at = review.db.execute(
        text("select sent_at, acknowledged_at from po where no = :po"), {"po": po}
    ).one()
    activity = dict(
        review.db.execute(
            text(
                "select action, at from audit_event where entity = 'po' and entity_id = :po and action in ('po.send', 'po.acknowledge')"
            ),
            {"po": po},
        ).all()
    )
    assert activity["po.send"].date() == sent_at.date() < REVIEW_DAY
    assert activity["po.acknowledge"].date() == acknowledged_at.date() < REVIEW_DAY
    stale = review.db.scalar(
        text("select count(*) from goods_receipt where created_at <> gate_entry_at")  # booked the day the goods came
    )
    assert stale == 0


@pytest.mark.scenario
def test_goods_are_received_by_the_store_never_by_the_finance_person_who_pays(review: Review) -> None:
    designations = set(
        review.db.scalars(text("select u.designation from goods_receipt g join org_user u on u.code = g.received_by"))
    )
    assert designations == {"Operations"}


@pytest.mark.scenario
def test_no_approval_email_waits_for_a_decision_that_was_already_made(review: Review) -> None:
    stale = review.db.execute(
        text("""
            select m.linked_id from email_message m
            where m.linked_type = 'approval' and m.status in ('queued', 'sent')
              and not exists (
                  select 1 from approval_step s where m.linked_id = 'request.' || s.request_no || '.' || s.round || '.'
                      || s.step and s.status = 'pending')
              and not exists (
                  select 1 from po_approval_step s where m.linked_id like 'po.' || s.po_no || '.' || s.round || '.'
                      || s.step || '.%' and s.status = 'pending')
        """)
    ).all()
    assert not stale


@pytest.mark.scenario
def test_quotes_waiting_to_be_awarded_have_reply_dates_in_the_past(review: Review) -> None:
    for case in (
        "Capacitors for a December pump lot. Suppliers have quoted and the buyer must compare them.",
        "Terminal boxes for a replacement motor batch. Suppliers have replied with prices.",
        "V-belts for the standby test rig. The suppliers have responded to the enquiry.",
    ):
        due = review.db.scalar(text("select due_date from rfq where no = :n"), {"n": review.result.cases[case]})
        assert due <= REVIEW_DAY, (case, due)


@pytest.mark.scenario
def test_the_micro_supplier_invoice_is_due_on_the_day_it_is_to_be_paid_by(review: Review) -> None:
    invoice = review.result.cases["Micro supplier invoice nearing its payment deadline"]
    due, pay_by = review.db.execute(text("select due_date, pay_by from invoice where no = :n"), {"n": invoice}).one()
    assert pay_by in (None, due)
    assert due.weekday() < 5


@pytest.mark.scenario
def test_parts_whose_store_check_is_unconfirmed_are_not_called_short(review: Review) -> None:
    (row,) = plan_progress.orders(review.db, plan_no="PRO-CKN-2627-00001", today=REVIEW_DAY)
    parts = row["detail"]["parts"]
    assert parts and all(part["status"] != "Short" for part in parts if part["status"] != "In stock")
    assert any(part["status"] == "Stock check to confirm" for part in parts)


def _as(client: TestClient, login: str) -> dict[str, str]:
    signed = client.post("/api/auth/login", json={"email": f"{login}@apexpumps.example", "password": demo.DEV_PASSWORD})
    assert signed.status_code == 200, signed.text
    return {"Authorization": "Bearer " + signed.json()["access_token"]}


@pytest.mark.scenario
def test_every_buyer_situation_of_the_new_screens_has_a_case_in_apex(review: Review) -> None:
    # Given the populated Apex company and the Buyer and the Manager signed in
    cases = review.result.cases
    previous_day = business_today() if today_is_pinned() else None
    pin_today(REVIEW_DAY)
    try:
        with TestClient(app) as client:
            buyer, manager = _as(client, "buyer"), _as(client, "manager")

            def comparison(rfq: str) -> dict:  # type: ignore[type-arg]
                got = client.get(f"/api/rfqs/{rfq}", headers=buyer)
                assert got.status_code == 200, got.text
                return got.json()["comparison"]  # type: ignore[no-any-return]

            # then an RFQ was awarded to an eligible supplier the rule did not recommend, with its coded reason
            elsewhere = cases["RFQ awarded to a supplier other than the recommended one"]
            (line,) = comparison(elsewhere)["lines"]
            assert line["award_reason_code"] == "earlier_delivery" and line["awarded"] != line["recommended"]
            timeline = client.get(f"/api/rfqs/{elsewhere}/timeline", headers=buyer).json()
            assert "instead of recommended" in " ".join(str(e["what"]) for group in timeline.values() for e in group)

            # and an award to a quote more than seven days late, with stock cover, waits for Operations, not the Manager
            waiting = cases["RFQ award waiting for Operations (a late quote, stock covers the wait)"]
            status = review.db.scalar(text("select status from rfq where no = :n"), {"n": waiting})
            assert status == "award_proposed"
            pending = review.db.scalars(
                text(
                    "select id from proposal where action = 'rfq.award_short' and status = 'pending' "
                    "and payload->>'rfq' = :n"
                ),
                {"n": waiting},
            ).all()
            assert len(pending) == 1
            inbox = client.get("/api/decisions", headers=_as(client, "operations")).json()
            assert waiting in [item["record"] for item in inbox["items"]]
            theirs = client.get("/api/decisions", headers=manager).json()
            assert waiting not in [item["record"] for item in theirs["items"]]

            # and one requisition is split between a contract order and an RFQ, one line shared by two suppliers
            request = cases["Requisition split between an RFQ and a contract order"]
            page = client.get(f"/api/requisitions/{request}", headers=buyer).json()["page"]
            contract, shared, single = page["sourcing"]
            assert contract["rfq"] is None and len(contract["orders"]) == 1
            assert shared["rfq"]["no"] == single["rfq"]["no"] == cases["Capacitor line shared between two suppliers"]
            assert len(shared["orders"]) == 2 and len(single["orders"]) == 1
            assert len({o["supplier"] for o in shared["orders"]}) == 2

            # and a quote read from an email waits for the Buyer, beside a typed quote linked to copper with charges
            mixed = cases["Quote with a price linked to copper and extra charges"]
            draft = review.db.scalar(text("select status from quote_draft where rfq_no = :n"), {"n": mixed})
            assert draft == "pending"
            copper = next(s for s in comparison(mixed)["suppliers"] if s["price_basis"] == "linked")
            assert copper["price_metal"] == "copper" and Decimal(copper["one_off_charge"]) > 0
            assert Decimal(copper["insurance"]) > 0 and Decimal(copper["packing_forwarding"]) > 0

            # and one comparison holds a supplier with a long history beside new ones
            history = {
                s["code"]: (s["history_receipts"], s["new_supplier"]) for s in comparison(elsewhere)["suppliers"]
            }
            assert history["SUP-001"][0] >= 5 and not history["SUP-001"][1]
            assert any(new for _, new in history.values())

            # and a supplier asks for a price change on an order whose thread holds our follow-up and its reply
            order = cases["Supplier asks for a price change on an order"]
            changes = review.db.scalars(text("select status from po_change where po_no = :n"), {"n": order}).all()
            assert changes == ["proposed"]
            board = client.get("/api/workspace/board/buyer", headers=buyer).json()
            assert next(r for r in board["queue"] if r["record"] == order)["action"] == "Review"
            thread = client.get(f"/api/purchase-orders/{order}/messages", headers=buyer).json()["suppliers"][0]
            assert [m["direction"] for m in thread["messages"]][-2:] == ["out", "in"] and thread["unanswered"] == 1
    finally:
        pin_today(previous_day)


@pytest.mark.scenario
def test_the_approval_rule_follows_where_a_request_came_from(review: Review) -> None:
    cases = review.result.cases

    def decision(no: str) -> tuple[str, str]:
        row = review.db.execute(
            text("select status, coalesce(decision_reason, '') from request where no = :n"), {"n": no}
        ).one()
        return str(row[0]), str(row[1])

    # what the system made approved itself at a value above the Manager's band (Rs 50,000), with the system's reason
    status, why = decision(cases["ERP purchase requisition approved by the system"])
    assert status == "approved" and why.startswith(
        "No approval needed: made by the system from an ERP purchase requisition"
    )
    status, why = decision(cases["Store-check shortfall request approved by the system"])
    assert status == "approved" and why.startswith("No approval needed: made by the system from a stock check")
    # a typed request of about the same value waits for the Manager
    status, why = decision(cases["Typed request waiting for the Manager"])
    assert status == "submitted" and "Waiting for approval by" in why
    # and the dashboard names the next step of the approved, unsourced lines as the requisition page does:
    # a contract line is Create PO, no contract is Create RFQ, a single-source item is Ask Manager
    previous_day = business_today() if today_is_pinned() else None
    pin_today(REVIEW_DAY)
    try:
        with TestClient(app) as client:
            board = client.get("/api/workspace/board/buyer", headers=_as(client, "buyer")).json()
    finally:
        pin_today(previous_day)
    actions = {r["record"]: r["action"] for r in board["queue"] if r["reason"] == "To source"}
    assert actions[cases["ERP purchase requisition approved by the system"]] == "Create PO"
    assert set(actions.values()) == {"Create PO", "Create RFQ", "Ask Manager"}


@pytest.mark.scenario
def test_the_buyer_sees_multi_line_requisitions_at_every_stage_each_as_one_row(review: Review) -> None:
    # Given the populated Apex company: requisitions of several lines waiting for sourcing, approval, quotes and orders
    cases = review.result.cases
    maintenance = cases["Maintenance requisition with four spares on three routes"]
    shortfall = cases["Production shortfall requisition with four short components"]
    split = cases["Requisition split between an RFQ and a contract order"]
    stuck = cases["Request waiting over seven working days"]
    erp = cases["ERP purchase requisition approved by the system"]
    consumables = review.db.scalar(
        text("select request_no from rfq_line where rfq_no = :n limit 1"),
        {"n": cases["Two consumables in one quotation request"]},
    )
    lines = {
        no: review.db.scalar(text("select count(*) from request_line where request_no = :n"), {"n": no})
        for no in (maintenance, shortfall, split, stuck, erp, consumables)
    }
    assert lines == {maintenance: 4, shortfall: 4, split: 3, stuck: 2, erp: 2, consumables: 2}
    previous_day = business_today() if today_is_pinned() else None
    pin_today(REVIEW_DAY)
    try:
        with TestClient(app) as client:
            buyer = _as(client, "buyer")
            # When the Buyer opens the list of purchase requisitions
            rows = {r["id"]: r for r in client.get("/api/requisitions?buying=true", headers=buyer).json()}
            # Then each is one row naming its items, at the stage its lines have reached
            assert [len(rows[no]["item_names"]) for no in lines] == [4, 4, 3, 2, 2, 2]
            assert rows[maintenance]["stage"] == "sourcing" and rows[maintenance]["status"] == "approved"
            assert rows[shortfall]["workflow_status"] == "approved"  # the system made it: no approval
            assert rows[consumables]["stage"] == "quotation" and rows[split]["stage"] == "order"
            # and the maintenance spares go three ways, so its one step is the first of them
            words = rows[maintenance]["route_words"]
            assert "contract" in words and "single source" in words and "by RFQ" in words
            assert rows[maintenance]["action"] == "source" and rows[maintenance]["buy_step"] == "Create RFQ"
            assert rows[erp]["buy_step"] == "Create PO"  # both lines on the rate contract
            # and the quantity is the total of the unit most lines use, the others listed after it, the due date the earliest line's
            assert len(rows[maintenance]["unit_totals"]) == 2  # pieces and litres
            assert len(rows[consumables]["unit_totals"]) == 2  # pieces and litres
            assert rows[split]["unit_totals"] == [{"uom": "NOS", "qty": "280"}]  # all pieces: 60 + 100 + 120
            assert rows[maintenance]["earliest_need_by"] <= rows[maintenance]["need_by"]
            # and the list to buy, the dashboard card and the menu badge all count the same requisitions
            to_buy = client.get("/api/workspace/requests-to-buy", headers=buyer).json()
            board = client.get("/api/workspace/board/buyer", headers=buyer).json()
            card = next(k for k in board["kpis"] if k["key"] == "requests-to-buy")
            menu = client.get("/api/buyer-menu-counts", headers=buyer).json()
            assert maintenance in {r["record"] for r in to_buy}
            assert len({r["record"] for r in to_buy}) == len(to_buy) == int(card["value"]) == menu["to_source"]
    finally:
        pin_today(previous_day)


def test_a_requisition_has_one_status_word_in_the_list_its_header_and_the_tracker_in_every_state(
    review: Review,
) -> None:
    # Given the populated Apex company, whose requisitions stand in every state from waiting for approval to closed
    previous_day = business_today() if today_is_pinned() else None
    pin_today(REVIEW_DAY)
    try:
        with TestClient(app) as client:
            buyer = _as(client, "buyer")
            rows = client.get("/api/requisitions", headers=buyer).json()

            # When each is read in the list, on its own page (the header) and as the root of its Tracker tab
            said = {}
            for row in rows:
                page = client.get(f"/api/requisitions/{row['id']}", headers=buyer).json()
                tree = client.get(f"/api/trace/tree/{row['id']}", headers=buyer).json()
                root = next(node for node in tree["roots"] if node["no"] == row["id"])
                said[row["id"]] = (row["status_word"], page["status_word"], root["status"])

            # Then the three say the same word, and the states the review shows are all there
            assert len(said) > 20 and all(len(set(words)) == 1 for words in said.values()), {
                no: words for no, words in said.items() if len(set(words)) > 1
            }
            seen = {words[0] for words in said.values()}
            assert {"Waiting for approval", "Being bought", "Approved", "Closed"} <= seen, seen
    finally:
        pin_today(previous_day)


@pytest.mark.scenario
def test_one_requisition_makes_two_quotation_requests_and_a_contract_order_carried_to_payment(review: Review) -> None:
    # Given the year's one requisition of a contract line, copper and cable, and the tool room's spares
    cases = review.result.cases
    request = cases["Requisition with two quotation requests and a contract order"]
    # then it made two quotation requests (production's and Maintenance's lines are quoted apart) and four orders
    assert len(review.db.scalars(text("select no from rfq where request_no = :r"), {"r": request}).all()) == 2
    orders = review.db.execute(
        text("select no, contract_code, status from po where request_no = :r order by no"), {"r": request}
    ).all()
    assert len(orders) == 4 and sum(order.contract_code is not None for order in orders) == 1
    # and the copper of one quotation request was awarded to two suppliers, an order each
    shared = cases["Copper line shared between two suppliers"]
    copper = review.db.scalars(
        text(
            "select distinct p.supplier_code from po p join po_line l on l.po_no = p.no "
            "where p.rfq_no = :r and l.item_code = 'RM-08'"
        ),
        {"r": shared},
    ).all()
    assert len(copper) == 2
    # and every order was received, and at least one was invoiced and paid
    assert {order.status for order in orders} <= {"received", "closed"}
    nos = [order.no for order in orders]
    assert (
        review.db.scalar(
            text(
                "select count(distinct i.no) from invoice i join invoice_line l on l.invoice_no = i.no "
                "where l.po_no = any(:p) and i.status = 'paid'"
            ),
            {"p": nos},
        )
        >= 1
    )


@pytest.mark.scenario
def test_the_year_so_far_gives_a_positive_saving_budgets_in_use_and_suppliers_that_score_differently(
    review: Review,
) -> None:
    from p2p.orders import savings  # noqa: PLC0415 - only these figures need it
    from p2p.suppliers import scoring  # noqa: PLC0415

    # Given the purchases received since June at prices that moved from cycle to cycle
    net = savings.net_this_year(review.db, REVIEW_DAY)
    # then the year's net saving is a clear positive figure of a few lakh at most
    assert Decimal(150000) < net < Decimal(500000)
    # and the cost centres that spend are well inside their year's budget, one is past the alert and none is absurd
    previous_day = business_today() if today_is_pinned() else None
    pin_today(REVIEW_DAY)
    try:
        with TestClient(app) as client:
            rows = client.get("/api/workspace/budget-use", headers=_as(client, "manager")).json()["rows"]
    finally:
        pin_today(previous_day)
    percent = {row["holder"]: Decimal(row["percent"]) for row in rows}
    assert all(Decimal(30) < percent[holder] < Decimal(75) for holder in ("CC-PRD", "CC-MNT", "PLT-CKN"))
    assert Decimal(91) < percent["CC-TRY"] < Decimal(93)
    assert max(percent.values()) < Decimal(100)
    # and each supplier in use has received lots behind its score, the scores differ, and the smallest firm is new
    totals = {}
    for code in ("SUP-001", "SUP-002", "SUP-003", "SUP-004", "SUP-005", "SUP-006"):
        score = scoring.score_supplier(review.db, code, REVIEW_DAY)
        assert score.numbers()["receipts_judged"] >= 4, code
        totals[code] = score.total
    assert len(set(totals.values())) >= 5
    assert scoring.score_supplier(review.db, "SUP-002", REVIEW_DAY).numbers()["receipts_judged"] < 5


@pytest.mark.scenario
def test_finance_and_the_manager_open_on_the_figures_of_a_working_week(review: Review) -> None:
    # Given the populated Apex company on the review day
    previous_day = business_today() if today_is_pinned() else None
    pin_today(REVIEW_DAY)
    try:
        with TestClient(app) as client:
            finance = {
                tile["key"]: tile["value"].split()[0]
                for tile in client.get("/api/workspace/board/finance", headers=_as(client, "finance")).json()["kpis"]
            }
            manager = {
                tile["key"]: tile["value"].split()[0]
                for tile in client.get("/api/workspace/board/manager", headers=_as(client, "manager")).json()["kpis"]
            }
    finally:
        pin_today(previous_day)
    # then Finance has a few invoices to pay this week, a new one to check and runs to deal with; the demo's held invoice
    # is a price hold, which sits with the buyer and is not in Finance's held invoices (owner 9 Dec, w4 leftovers)
    assert 3 <= int(finance["to-pay"]) <= 6
    assert int(finance["blocked"]) == 0
    assert 1 <= int(finance["to-check"]) <= 3
    assert int(finance["runs"]) >= 2
    # and the Manager has eight to fifteen approvals waiting, one to three escalated deliveries and one budget past 80%
    assert 8 <= int(manager["decisions"]) <= 15
    assert 1 <= int(manager["escalated"]) <= 3
    assert manager["budgets"] == "1"
    # and a payment run waits for sign-off, a supplier's statement is on file and two bank lines wait to be matched
    assert review.result.cases["Payment run waiting for sign-off"].startswith("PYR-2627-")
    assert review.db.scalar(text("select count(*) from vendor_statement")) == 1
    assert review.db.scalar(text("select count(*) from bank_statement_line where status = 'open'")) == 2
