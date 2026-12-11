"""What the Users and roles screen shows while jobs are ticked (owner, 12 Dec): the duties each job holds and what the rule in
force says of each pair, in words, from `sod_rule` as of the day; and the tax-at-source panel's choices and figures.

Given, when and then in each test.
"""

# ruff: noqa: F811 - pytest injects the imported fixtures by name

from datetime import date
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import db  # noqa: F401 - the fixture
from test_company_setup import Setup, s  # noqa: F401 - fixtures

from p2p.invoices import tds
from p2p.main import app
from p2p.platform import duty_rules, sod_rules
from p2p.platform.sod import user

client = TestClient(app)
TODAY = date(2026, 12, 4)


def _pair(listing: dict[str, Any], a: str, b: str) -> dict[str, Any]:
    return next(p for p in listing["pairs"] if (p["a"], p["b"]) == (a, b))


def test_the_duty_rules_are_for_an_administrator_only(s: Setup) -> None:
    # given the setup screens' door, when the duty rules are read, then only an administrator gets them
    assert client.get("/api/setup/duty-rules").status_code == 401
    assert client.get("/api/setup/duty-rules", headers=s.h(s.buyer, "Buyer")).status_code == 403
    assert client.get("/api/setup/duty-rules", headers=s.a).status_code == 200


def test_each_job_holds_the_duties_its_permissions_give_it(db: Session) -> None:
    # given the platform's jobs, when the duties are listed, then Finance approves invoices and signs payments
    listing = duty_rules.listing(db, TODAY)
    assert {"invoice_approver", "payer"} <= set(listing["duties"]["Finance"])
    assert "receiver" in listing["duties"]["Store"]
    assert "payer" not in listing["duties"]["Requester"]


def test_a_pair_reads_in_the_words_of_the_rule_in_force(db: Session) -> None:
    # given a company whose rules block an invoice approver from signing payments, and allow a requester to receive with a reason
    sod_rules.replace_all(
        db, user(1),
        [
            {"code": "T-1", "version": 1, "duty_a": "invoice_approver", "duty_b": "payer", "mode": "block", "effective_from": date(2026, 1, 1)},
            {"code": "T-2", "version": 1, "duty_a": "requester", "duty_b": "receiver", "mode": "allowed_logged", "effective_from": date(2026, 1, 1)},
        ],
    )  # fmt: skip
    db.commit()
    # when the pairs are listed
    listing = duty_rules.listing(db, TODAY)
    # then a block says never, an allowed pair says its condition, and the rule's code rides along for the hover
    blocked = _pair(listing, "invoice_approver", "payer")
    assert (
        blocked["mode"] == "block"
        and "never allowed for one person" in blocked["words"]
        and blocked["rule"] == "T-1 v1"
    )
    allowed = _pair(listing, "requester", "receiver")
    assert "reason logged" in allowed["words"] and "monthly review" in allowed["words"]
    # and a pair with no row in force is blocked: a missing rule never opens a door
    assert _pair(listing, "po_maker", "payer")["mode"] == "block"
    assert _pair(listing, "po_maker", "payer")["rule"] == "no rule in force (blocked)"


def test_a_rule_that_starts_later_is_not_in_force_today(db: Session) -> None:
    # given a rule that starts after the day asked about, when the pairs are listed for that day, then the pair is blocked
    sod_rules.replace_all(
        db, user(1),
        [{"code": "T-3", "version": 1, "duty_a": "requester", "duty_b": "receiver", "mode": "allowed_logged", "effective_from": date(2026, 12, 9)}],
    )  # fmt: skip
    db.commit()
    assert _pair(duty_rules.listing(db, TODAY), "requester", "receiver")["mode"] == "block"
    assert _pair(duty_rules.listing(db, date(2026, 12, 9)), "requester", "receiver")["mode"] == "allowed_logged"


def test_the_tax_table_sections_are_the_choices_when_a_section_is_changed(db: Session) -> None:
    # given a tax table with two versions of one section, one without a rate, and a section that ended
    for code, nature, rate, start, end in (
        ("194C", "Work contract (old)", "1", date(2025, 4, 1), date(2026, 3, 31)),
        ("194C", "Work contract", "2", date(2026, 4, 1), None),
        ("194Q", "Purchase of goods", "0.1", date(2026, 4, 1), None),
        ("194X", "Not in the table yet", None, date(2026, 4, 1), None),
        ("194Z", "Ended", "1", date(2020, 4, 1), date(2021, 3, 31)),
    ):
        db.execute(
            text(
                "insert into ref_tds_section (act, section, nature, rate_pct, effective_from, effective_to) "
                "values ('IT Act 1961', :s, :n, :r, :f, :t)"
            ),
            {"s": code, "n": nature, "r": rate, "f": start, "t": end},
        )
    db.commit()
    # when the sections in force are listed, then each appears once with its newest nature, and none without a rate or past its end
    assert tds.sections(db, TODAY) == [
        {"code": "194C", "nature": "Work contract"},
        {"code": "194Q", "nature": "Purchase of goods"},
    ]
