"""The control screens read company facts and preserve the existing permission boundaries."""

from datetime import date, datetime
from typing import Any

import pytest
from sqlalchemy import text
from test_approvals import db  # noqa: F401 - setup fixture dependency
from test_company_setup import Setup, client, s  # noqa: F401 - setup fixture

from p2p.agents import advice_cards, recommendations
from p2p.formulas.calendar import IST
from p2p.platform import admin_api, audit, mail, setup_api, tenants
from p2p.platform.sod import user

DAY = date(2026, 12, 2)


def test_quote_advice_names_the_supplier_and_uses_the_recorded_unit_prices() -> None:
    summary = "The quote for brass washers is 10% above the last price paid."
    facts = [
        {"label": "Supplier", "value": "Example Fasteners"},
        {"label": "Net quote price per unit", "value": "₹11.00"},
        {"label": "Last price paid per unit", "value": "₹10.00"},
        {"label": "Price difference", "value": "10%"},
    ]
    words = advice_cards._specific_line("Quote above last price", summary, facts)
    assert all(expected in words for expected in ("brass washers", "Example Fasteners", "10%", "₹11.00", "₹10.00"))


def test_place_calendars_list_only_current_year_closures_for_company_locations(
    s: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_api, "business_today", lambda: DAY)
    s.db.execute(
        text(
            "insert into location (code, name, state_code, address) values "
            "('PLT-A', 'Plant A', 'MH', 'Gate 2'), ('PLT-B', 'Plant B', 'GJ', 'Gate 3')"
        )
    )
    s.db.execute(
        text("""
        insert into ref_holiday (holiday_date, name, kind, scope) values
        ('2026-12-25', 'National holiday', 'closed', 'central'), ('2027-03-01', 'State holiday', 'closed', 'MH'),
        ('2026-12-25', 'Other name for the national holiday', 'closed', 'MH'),
        ('2027-03-01', 'Another state holiday', 'closed', 'GJ'),
        ('2027-03-01', 'Earlier alphabetically', 'closed', 'KA'),
        ('2027-03-02', 'Other state', 'closed', 'KA'), ('2027-03-03', 'Optional day', 'optional', 'MH'),
        ('2027-04-02', 'Next year', 'closed', 'central')
    """)
    )
    s.db.commit()

    response = client.get("/api/setup/place-calendars", headers=s.a)
    assert response.status_code == 200
    calendar = response.json()
    assert [row["name"] for row in calendar["holidays"]] == ["National holiday", "Another state holiday"]
    places = {row["code"]: row for row in calendar["places"]}
    assert places["PLT-A"]["address"] == "Gate 2"
    assert [row["name"] for row in places["PLT-A"]["holidays"]] == ["National holiday", "State holiday"]
    assert [row["name"] for row in places["PLT-B"]["holidays"]] == ["National holiday", "Another state holiday"]


def test_buying_route_usage_counts_recorded_decisions_inside_the_90_day_window(
    s: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_api, "business_today", lambda: DAY)
    s.db.execute(text("insert into location (code, name) values ('PLT-A', 'Plant A')"))
    s.db.execute(text("insert into item (code, name, category_code) values ('IT-1', 'Washer', 'C1')"))
    s.db.execute(
        text("insert into request (no, ship_to_location, type, channel) values ('REQ-1', 'PLT-A', 'goods', 'form')")
    )
    s.db.execute(
        text(
            "insert into request_line (request_no, line_no, qty, item_code) select 'REQ-1', n, 1, 'IT-1' from generate_series(1, 3) n"
        )
    )
    s.db.execute(
        text("""
        insert into sourcing_decision (request_no, line_no, method, reason, route, decided_on) values
        ('REQ-1', 1, 'contract', 'Covered', 'contract', '2026-09-04'),
        ('REQ-1', 2, 'rfq', 'Ask for quotes', 'rfq', '2026-09-03'),
        ('REQ-1', 3, 'rfq', 'Ask for quotes', 'rfq', '2026-12-03')
    """)
    )
    s.db.commit()

    response = client.get("/api/setup/buying-route-usage", headers=s.a)
    assert response.status_code == 200
    assert response.json() == [{"route": "contract", "category": "C1", "items": 1}]


def test_provider_connection_history_keeps_the_latest_test_and_omits_error_text(s: Setup) -> None:
    s.db.execute(
        text("""
        insert into model_call (at, step, provider, outcome, error) values
        ('2026-12-01 07:00+05:30', 'connection_test', 'groq', 'ok', null),
        ('2026-12-02 07:00+05:30', 'connection_test', 'groq', 'error', 'provider error'),
        ('2026-12-02 08:00+05:30', 'recommendation', 'groq', 'ok', null)
    """)
    )
    s.db.commit()

    response = client.get("/api/setup/model-connection-checks", headers=s.a)
    assert response.status_code == 200
    [check] = response.json()
    assert check["provider"] == "groq" and check["outcome"] == "error"
    assert set(check) == {"provider", "at", "outcome"}


def test_email_activity_counts_linked_messages_on_the_business_date(s: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_api, "business_today", lambda: DAY)
    monkeypatch.setattr(mail, "sender_address", lambda: "purchase@example.test")
    s.db.execute(
        text("""
        insert into audit_event (at, actor_type, actor_id, action, entity, entity_id, "after") values
        ('2026-12-01 18:45+00', 'service', 'mailbox', 'email.receive', 'email', '1', jsonb_build_object('linked', 'RFQ-1')),
        ('2026-12-02 06:00+00', 'service', 'mailbox', 'email.receive', 'email', '2', null),
        ('2026-11-26 06:00+00', 'service', 'system', 'email.send', 'email', '3', null),
        ('2026-11-25 06:00+00', 'service', 'system', 'email.send', 'email', '4', null)
    """)
    )
    s.db.commit()

    response = client.get("/api/setup/email-activity", headers=s.a)
    assert response.status_code == 200
    assert response.json() == {"sent": 1, "read_today": 2, "matched_today": 1, "sender": "purchase@example.test"}


def test_jobs_show_only_current_company_runs_and_hide_job_payloads(s: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_api, "business_today", lambda: DAY)
    with tenants.control_engine().begin() as control:
        control.execute(
            text("""
            insert into job (tenant_slug, kind, status, run_at, finished_at) values
            (:slug, 'g5_fixture_job', 'done', '2026-12-02 06:00+05:30', '2026-12-02 06:00+05:30'),
            (:slug, 'g5_fixture_job', 'queued', '2026-12-03 06:00+05:30', null),
            ('another-company', 'g5_other_job', 'done', '2026-12-02 08:00+05:30', '2026-12-02 08:00+05:30')
        """),
            {"slug": s.slug},
        )

    response = client.get("/api/admin/background-jobs", headers=s.a)
    assert response.status_code == 200
    result = response.json()
    assert result["ran_today"] >= 1 and result["waiting"] >= 1
    assert result["running_job_heartbeat"] is None
    assert datetime.fromisoformat(result["last_job_run"]) == datetime(2026, 12, 2, 6, tzinfo=IST)
    assert all(row["kind"] != "g5_other_job" for row in result["schedule"])
    job = next(row for row in result["schedule"] if row["kind"] == "g5_fixture_job")
    assert job["status"] == "done" and job["last_run"] and job["next_run"]
    assert set(job) == {"kind", "name", "last_run", "next_run", "status"}  # the job in words, never its payload


def test_audit_search_resolves_the_users_name_and_keeps_before_after_and_rule(s: Setup) -> None:
    audit.record(
        s.db,
        user(s.admin),
        "setup.test",
        "rule",
        "G5-FIXTURE",
        before={"value": "Old"},
        after={"value": "New"},
        rule_version="test@2",
    )
    s.db.commit()

    response = client.get("/api/admin/audit", headers=s.a, params={"entity_id": "G5-FIXTURE"})
    assert response.status_code == 200
    [event] = response.json()
    assert event["actor_name"] == "An Admin"
    assert (event["before"], event["after"], event["rule_version"]) == ({"value": "Old"}, {"value": "New"}, "test@2")


def test_people_show_configured_approval_authority_and_overlapping_payment_duties(s: Setup) -> None:
    for action in ("invoice.approve", "payment.record"):
        s.db.execute(
            text("insert into role_permission (role, action) values ('Buyer', :action) on conflict do nothing"),
            {"action": action},
        )
    s.db.commit()

    response = client.get("/api/setup/people", headers=s.a)
    assert response.status_code == 200
    buyer = next(person for person in response.json()["people"] if person["user_id"] == s.buyer)
    assert "invoice.approve" in buyer["approval_authority"] and buyer["overlapping_payment_duties"]


def test_recommendation_history_keeps_own_decisions_and_withholds_inaccessible_evidence(
    s: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(admin_api, "business_now", lambda: datetime(2026, 12, 2, tzinfo=IST))

    def record(owner: int, ref: str, accepted: bool) -> int:
        rec_id = recommendations.record(
            s.db,
            capability=advice_cards.CAPABILITY,
            kind=advice_cards.KIND,
            business_key=ref,
            summary=f"Review {ref}.",
            evidence=[{"label": "Document", "value": ref}],
            actor=advice_cards.ACTOR,
            engine_figures={
                "owner_id": owner,
                "title": "Review stock",
                "subject": {"type": "request", "ref": ref},
                "href": "#/requisitions/" + ref,
            },
        )
        recommendations.decide(s.db, rec_id, owner, accepted=accepted)
        return rec_id

    visible = record(s.buyer, "REQ-G5-A", True)
    hidden = record(s.buyer, "REQ-G5-B", False)
    record(s.approver, "REQ-G5-C", False)
    s.db.commit()
    monkeypatch.setattr(advice_cards, "can_read", lambda _db, _ctx, row, _now: row["id"] == visible)

    response = client.get("/api/admin/work-recommendation-history", headers=s.h(s.buyer, "Buyer"))
    assert response.status_code == 200
    result: dict[int, dict[str, Any]] = {row["id"]: row for row in response.json()}
    assert result.keys() == {visible, hidden}
    assert result[visible]["status"] == "accepted" and result[visible]["facts"]
    assert result[hidden]["status"] == "dismissed" and result[hidden]["facts"] == [] and result[hidden]["href"] is None
