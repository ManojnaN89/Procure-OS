"""The Manager's approval inbox and decision page: one table for every decision, one count, and a header that reads in words."""

import json
from datetime import UTC
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approval_inbox import _big
from test_approvals import Logins, db, logins  # noqa: F401 - fixtures
from test_sourcing import _headers

from p2p.main import app

D = Decimal
client = TestClient(app)


def _inbox(db: Session, logins: Logins) -> tuple[dict, dict]:  # type: ignore[type-arg]
    h = _headers(db.info["slug"], logins.stores, "Approver")
    return client.get("/api/approvals", headers=h).json(), h


def test_a_request_waiting_for_the_approver_is_one_row_and_the_count_equals_the_rows(
    db: Session, logins: Logins
) -> None:  # noqa: F811
    # Given one request waiting for the stores head
    no = _big(db, "R-M1")

    # When the head reads the inbox and the count the badge and the bell use
    data, h = _inbox(db, logins)
    count = client.get("/api/approvals/count", headers=h).json()["count"]

    # Then the request is one row of the Requisition type and every count is the same number
    (row,) = [r for r in data["rows"] if r["ref"] == no]
    assert row["type"] == "requisition" and row["doc_no"] == no and row["href"] == f"#/decision/requisition/{no}"
    assert D(row["value"]) == D("20000.00")
    assert data["total"] == len(data["rows"]) == count
    assert data["tabs"][-1] == {"key": "all", "label": "All", "count": data["total"]}  # All is last
    assert sum(t["count"] for t in data["tabs"][:-1]) == data["total"]


def test_the_decision_header_says_why_in_words_without_a_rule_code_and_shows_at_most_four_facts(
    db: Session, logins: Logins
) -> None:  # noqa: F811
    no = _big(db, "R-M2")
    _, h = _inbox(db, logins)

    page = client.get(f"/api/approvals/decision/requisition/{no}", headers=h)

    assert page.status_code == 200, page.text
    head = page.json()
    # the rule in plain words (owner, 11 Dec), its code apart for the hover
    assert head["why"].startswith("Above ₹") and "REQ-" not in head["why"] and " v1" not in head["why"]
    assert head["rule"].startswith("REQ-")
    assert 1 <= len(head["facts"]) <= 4
    assert head["can"] == {"approve": True, "return": True, "reject": True}
    assert 1 <= head["position"] <= head["of"]


def test_a_decision_that_is_not_waiting_for_this_person_is_not_found(db: Session, logins: Logins) -> None:  # noqa: F811
    no = _big(db, "R-M3")
    other = _headers(db.info["slug"], logins.director, "Approver")  # not the director's turn

    refused = client.get(f"/api/approvals/decision/requisition/{no}", headers=other)

    assert refused.status_code == 404
    assert no not in [r["ref"] for r in client.get("/api/approvals", headers=other).json()["rows"]]


def test_a_decided_request_leaves_the_inbox(db: Session, logins: Logins) -> None:  # noqa: F811
    no = _big(db, "R-M4")
    data, h = _inbox(db, logins)
    before = data["total"]

    done = client.post(f"/api/requisitions/{no}/approve", json={"comment": "ok"}, headers=h)

    assert done.status_code == 200
    after = client.get("/api/approvals", headers=h).json()
    assert after["total"] == before - 1 and no not in [r["ref"] for r in after["rows"]]


def test_savings_this_year_counts_received_contract_and_last_paid_lines_net_of_a_rise_and_leaves_the_rest_out(
    db: Session,  # noqa: F811
) -> None:
    from datetime import date, datetime

    from p2p.orders import savings

    # Given four received lines: a contract price beaten, a price that rose over the last paid, a line estimated at the
    # standard price, and a cancelled line
    db.execute(
        text(
            "insert into location (code, name, is_stock_location) values ('WH-BLR', 'Store', true) on conflict do nothing"
        )
    )
    lines = [  # (est price, source, order price, qty, line status)
        ("450", "contract CNT-1", "440", "10", "received"),
        ("100", "last price paid on PO-0", "110", "5", "received"),
        ("100", "standard price", "50", "10", "received"),
        ("100", "contract CNT-1", "10", "10", "cancelled"),
    ]
    db.execute(
        text("insert into supplier (code, legal_name, trade_name, status) values ('S-SV', 'Saver Co', null, 'active')")
    )
    db.execute(
        text(
            "insert into item (code, name, base_uom, purchase_uom, active, stocked) "
            "values ('I-SV', 'Saver item', 'NOS', 'NOS', true, true)"
        )
    )
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status, total_value) values ('R-SV', 'WH-BLR', 'goods', 'planning', 'approved', 1)"
        )
    )
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status) values ('PO-SV', 'S-SV', 'WH-BLR', 'received')"
        )
    )
    db.execute(
        text(
            "insert into goods_receipt (no, po_no, location_code, gate_entry_at, received_by, posted_by) values ('G-SV', 'PO-SV', 'WH-BLR', :at, 'U1', 'x')"
        ),
        {"at": datetime(2026, 11, 6, 6, 30, tzinfo=UTC)},
    )
    for n, (est, source, price, qty, status) in enumerate(lines, start=1):
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, est_price, est_source) "
                "values ('R-SV', :n, 'I-SV', :q, 'NOS', :e, :s)"
            ),
            {"n": n, "q": qty, "e": est, "s": source},
        )
        db.execute(
            text(
                "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, qty, uom, unit_price, gst_rate, taxable, "
                "received_qty, source, status) values ('PO-SV', :n, 'R-SV', :n, 'I-SV', :q, 'NOS', :p, 18, 1, :q, 'award', :st)"
            ),
            {"n": n, "q": qty, "p": price, "st": status},
        )
        db.execute(
            text(
                "insert into gr_line (gr_no, po_no, po_line_no, qty_received, qty_accepted, qty_rejected) values ('G-SV', 'PO-SV', :n, :q, :q, 0)"
            ),
            {"n": n, "q": qty},
        )
    db.commit()

    # When the year's savings are worked out
    net = savings.net_this_year(db, date(2026, 11, 6))

    # Then only the contract saving (+100.00) and the price rise (-50.00) count
    assert net == D("50.00")
    assert savings.net_this_year(db, date(2025, 3, 31)) == D("0.00")  # the year before has nothing received


def test_budget_left_after_takes_what_is_spent_off_once_and_agrees_with_the_share_used(
    db: Session, logins: Logins
) -> None:  # noqa: F811
    # Given a Rs 20,000 request waiting on a budget of Rs 10,00,000 with 7,00,000 spent and 30,000 held by others
    # (the check stores committed as spent plus held, and the share used counts the request too: 75%)
    no = _big(db, "R-M5")
    check = {
        "gl_code": "1410", "cost_centres": [], "level": "location", "status": "ok", "budget": "1000000.00",
        "held_by_requests": "30000.00", "held_by_orders": "0.00", "spent": "700000.00", "committed": "730000.00",
        "requested": "20000.00", "over_by": "0.00", "used_pct": "75.00", "warn_pct": "90", "block_pct": "100",
    }  # fmt: skip
    db.execute(
        text("update request set budget_check = cast(:c as jsonb) where no = :n"), {"c": json.dumps([check]), "n": no}
    )
    db.commit()
    _, h = _inbox(db, logins)

    # When the approver opens the decision page
    head = client.get(f"/api/approvals/decision/requisition/{no}", headers=h).json()

    # Then what is left is budget - spent - held - requested (not spent twice), so it agrees with 75% used
    (left,) = [f for f in head["facts"] if f["label"] == "Budget left after"]
    assert D(left["money"]) == D("250000.00") and left["sub"] == "75.00% used" and left["tone"] == ""
    assert not [f for f in head["flags"] if f["tone"] == "red"]
