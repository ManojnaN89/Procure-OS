"""Decision 12 and the Budgets page (owner, 10 and 12 Dec): a quarterly company's budget check counts from 1 April to the
end of the current quarter; the Budgets page, the Manager card and the alerts count the same months; the page's columns
add up (Waiting approval + On order + Spent + Left = Budget, in paise) and each row opens on its months and the documents
that used it."""

import csv
import dataclasses
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import PASSWORD, _row, _submit, db  # noqa: F401 - fixtures
from test_budget import _ask, _budgets
from test_manager_work import _budget_world
from test_orders import _headers

from p2p.approvals import budget, budget_overview
from p2p.formulas.calendar import pin_today
from p2p.formulas.fy import budget_period_label, budget_window
from p2p.main import app
from p2p.platform import alerts, demo, reference, routing, users
from p2p.platform.boards import manager
from p2p.platform.boards.common import Env

D = Decimal
client = TestClient(app)
NOV = date(2026, 11, 6)


def _basis(db: Session, value: str) -> None:  # noqa: F811
    db.execute(
        text(
            "insert into org_setting (key, value) values ('budget_period', :v) on conflict (key) do update set value = :v"
        ),
        {"v": value},
    )
    db.commit()


def _world(db: Session, budget_: str = "100000") -> None:  # noqa: F811
    """`test_manager_work`'s budget of CC-1 at the db, with an approved and a waiting request."""
    db.execute(text("insert into location (code, name) values ('WH-BLR', 'Store') on conflict do nothing"))
    db.execute(text("insert into item (code, name) values ('A', 'Bearing') on conflict do nothing"))
    _budget_world(db, budget_)


def _people(db: Session) -> dict[str, int]:  # noqa: F811
    """Two Managers who may see budgets and decide budget changes (budget.manage): one proposes, the other decides."""
    slug, sfx = db.info["slug"], db.info["sfx"]
    db.execute(
        text(
            "insert into role_permission (role, action) values ('Manager', 'reports.view'), ('Manager', 'budget.view'), "
            "('Manager', 'budget.manage') on conflict do nothing"
        )
    )
    db.commit()
    return {
        "finance": users.create_user(slug, f"fin{sfx}@x.example", PASSWORD, "Finance Anil", "Manager"),
        "manager": users.create_user(slug, f"mgr{sfx}@x.example", PASSWORD, "Manager Vikram", "Manager"),
    }


# ---- the window -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("day", "window", "label"),
    [
        (date(2026, 4, 1), ("2026-04", "2026-06"), "FY 2026-27 Q1"),
        (
            date(2026, 6, 30),
            ("2026-04", "2026-06"),
            "FY 2026-27 Q1",
        ),  # the last day of a quarter
        (
            date(2026, 7, 1),
            ("2026-04", "2026-09"),
            "FY 2026-27 Q2",
        ),  # the first day of the next: one more quarter
        (date(2026, 11, 6), ("2026-04", "2026-12"), "FY 2026-27 Q3"),
        (date(2027, 1, 1), ("2026-04", "2027-03"), "FY 2026-27 Q4"),
        (
            date(2027, 3, 31),
            ("2026-04", "2027-03"),
            "FY 2026-27 Q4",
        ),  # the year's last day
        (
            date(2027, 4, 1),
            ("2027-04", "2027-06"),
            "FY 2027-28 Q1",
        ),  # a new year starts again from April
    ],
)
def test_a_quarterly_window_runs_from_1_april_to_the_end_of_the_quarter(
    day: date, window: tuple[str, str], label: str
) -> None:
    assert budget_window(day, "quarter") == window
    assert budget_period_label(day, "quarter") == label


def test_a_monthly_window_ends_with_the_month_and_a_yearly_one_with_march() -> None:
    assert budget_window(date(2026, 11, 6)) == (
        "2026-04",
        "2026-11",
    )  # the default: today's behaviour
    assert budget_period_label(date(2026, 11, 6)) == "FY 2026-27 to Nov 2026"
    assert budget_window(date(2026, 6, 30), "year") == ("2026-04", "2027-03")
    assert budget_window(date(2027, 3, 31), "year") == ("2026-04", "2027-03")
    assert budget_period_label(date(2026, 6, 30), "year") == "FY 2026-27"


def test_the_company_setting_picks_the_window_and_an_unknown_value_is_monthly(
    db: Session,
) -> None:  # noqa: F811
    assert budget.window(db, NOV).basis == "month"
    _basis(db, "quarter")
    span = budget.window(db, NOV)
    assert (span.basis, span.first, span.last, span.label) == (
        "quarter",
        "2026-04",
        "2026-12",
        "FY 2026-27 Q3",
    )
    assert budget.window(db, NOV, "year").last == "2027-03"  # a page may ask for the year
    _basis(db, "fortnight")
    assert budget.window(db, NOV).basis == "month"


# ---- the check ----------------------------------------------------------------------------------------------------------


def test_on_30_june_a_quarterly_check_has_q1_and_on_1_july_it_has_q2(
    db: Session,
) -> None:  # noqa: F811
    # given CC1's budget of 1,00,000 a month and a quarterly company
    _budgets(db)
    _basis(db, "quarter")
    no = _ask(db, "R-Q", "300000", cc="CC1")
    # then on 30 June the check has April to June: 3,00,000 fits exactly (100% used warns)
    (june,) = budget.check_request(db, no, date(2026, 6, 30))
    assert (june.check.budget, june.check.status, june.period) == (
        D("300000"),
        "warn",
        "FY 2026-27 Q1",
    )
    # and one paisa more is over
    db.execute(
        text("update request_line set est_price = 300000.01 where request_no = :n"),
        {"n": no},
    )
    db.commit()
    (over,) = budget.check_request(db, no, date(2026, 6, 30))
    assert over.check.status == "over" and over.check.over_by == D("0.01")
    # and on 1 July the window runs to September: 6,00,000
    (july,) = budget.check_request(db, no, date(2026, 7, 1))
    assert (july.check.budget, july.check.status, july.period) == (
        D("600000"),
        "ok",
        "FY 2026-27 Q2",
    )


def test_on_31_march_the_check_has_the_whole_year_and_on_1_april_a_new_first_quarter(
    db: Session,
) -> None:  # noqa: F811
    _budgets(db)
    _basis(db, "quarter")
    no = _ask(db, "R-Y", "1000", cc="CC1")
    (march,) = budget.check_request(db, no, date(2027, 3, 31))
    assert march.check.budget == D("1200000")
    db.execute(
        text(
            "insert into budget (cost_centre_code, gl_code, period, amount, version, policy) "
            "select 'CC1', 'G1', p, 90000, 1, 'warn' from unnest(array['2027-04', '2027-05', '2027-06', '2027-07']) p"
        )
    )
    db.commit()
    (april,) = budget.check_request(db, no, date(2027, 4, 1))
    assert (april.check.budget, april.period) == (
        D("270000"),
        "FY 2027-28 Q1",
    )  # unused budget of last year lapses


def test_a_monthly_company_is_unchanged_in_november_and_a_quarterly_one_has_december_too(
    db: Session,
) -> None:  # noqa: F811
    # given 8,50,000 asked of CC1 on 6 November
    _budgets(db)
    no = _ask(db, "R-N", "850000", cc="CC1")
    (monthly,) = budget.check_request(db, no, NOV)
    assert (monthly.check.budget, monthly.check.status) == (
        D("800000"),
        "over",
    )  # April to November
    _basis(db, "quarter")
    (quarterly,) = budget.check_request(db, no, NOV)
    assert (quarterly.check.budget, quarterly.check.status) == (
        D("900000"),
        "warn",
    )  # April to December


def test_a_decision_keeps_the_window_it_used_when_the_setting_changes_later(
    db: Session,
) -> None:  # noqa: F811
    # given a quarterly company whose request is submitted on 6 November
    _budgets(db)
    _basis(db, "quarter")
    no = _ask(db, "R-K", "20000", cc="CC1")
    _submit(db, no)
    kept = _row(db, no)["budget_check"]
    assert [(c["period_basis"], c["period_from"], c["period_to"], c["period"]) for c in kept] == [
        ("quarter", "2026-04", "2026-12", "FY 2026-27 Q3")
    ]
    assert kept[0]["budget"] == "900000.00"
    # when the company moves to monthly budgets, the dbd decision still says what it counted
    _basis(db, "month")
    assert _row(db, no)["budget_check"] == kept
    assert budget.check_request(db, no, NOV)[0].as_json()["period_to"] == "2026-11"


def test_the_variance_view_counts_the_same_window(db: Session) -> None:  # noqa: F811
    _budgets(db)
    _basis(db, "quarter")
    got = budget.variance(db, NOV)
    assert (got["from"], got["to"], got["period"], got["basis"]) == (
        "2026-04",
        "2026-12",
        "FY 2026-27 Q3",
        "quarter",
    )
    cc1 = next(r for r in got["rows"] if r["cost_centre"] == "CC1")
    assert cc1["budget"] == "900000.00"


# ---- the Manager card and the alerts ----------------------------------------------------------------------------------


def test_the_manager_card_and_the_alerts_count_the_quarter(db: Session) -> None:  # noqa: F811
    # given CC2 (50,000 a month) with 4,20,000 asked: 105% of April to November, 93.3% of April to December; and GL G1
    # (1,50,000 a month over CC1 and CC2) with 12,60,000 asked in all: the same shares for the alert, which is per account
    _budgets(db)
    _ask(db, "R-A", "420000", cc="CC2", status="approved")
    _ask(db, "R-B", "840000", cc="CC1", status="approved")
    ctx = routing.TenantContext(db.info["slug"], 1, "Manager")
    env = Env(db, ctx, NOV, reference.calendar_for(db))
    calendar = reference.calendar_for(db)

    def card() -> dict[str, Any]:
        return next(r for r in manager.budgets(env) if r["holder"] == "CC2")

    assert (card()["budget"], card()["tone"]) == (D("400000"), "red")
    monthly = alerts.budgets_nearly_used(alerts.Context(db, NOV, calendar))
    assert monthly and "105% of the budget for FY 2026-27 to Nov 2026" in monthly[0].title
    _basis(db, "quarter")
    assert (card()["budget"], card()["tone"]) == (D("450000"), "amber")
    (found,) = alerts.budgets_nearly_used(alerts.Context(db, NOV, calendar))
    assert "93% of the budget for FY 2026-27 Q3" in found.title and found.severity == "medium"


# ---- the Budgets page --------------------------------------------------------------------------------------------------


def _adds_up(r: dict[str, Any]) -> None:
    parts = [D(r[k]) for k in ("waiting", "on_order", "spent", "left")]
    assert sum(parts, D(0)) == D(r["budget"])
    for key in ("budget", "waiting", "on_order", "spent", "left"):
        assert D(r[key]) == D(r[key]).quantize(D("0.01")) and "." in r[key] and len(r[key].split(".")[1]) == 2


def test_the_columns_add_up_to_the_budget_even_when_a_budget_has_fractions_of_a_paisa(
    db: Session,
) -> None:  # noqa: F811
    # given 1,00,000 a year (8,333.3333 a month), 30,000 approved and 10,000 waiting, and a quarterly company
    _world(db)
    _basis(db, "quarter")
    page = budget_overview.overview(db, date(2026, 12, 8))
    row = next(r for r in page["rows"] if r["holder"] == "CC-1")
    # then the budget is April to December in paise (74,999.9997 is 75,000.00), and the four columns add up to it
    assert (row["budget"], row["waiting"], row["on_order"], row["spent"], row["left"]) == (
        "75000.00", "10000.00", "30000.00", "0.00", "35000.00",
    )  # fmt: skip
    _adds_up(row)
    assert (row["used_pct"], row["status"], row["tone"]) == ("53.3", "ok", "")
    assert (page["period"], page["label"], page["from"], page["to"]) == (
        "quarter",
        "FY 2026-27 Q3",
        "2026-04",
        "2026-12",
    )
    assert page["periods"] == [
        {"key": "quarter", "label": "FY 2026-27 Q3"},
        {"key": "year", "label": "FY 2026-27"},
    ]
    _adds_up(page["total"])
    assert page["total"]["budget"] == "75000.00" and page["plant_total"] is None
    assert page["plant_totals"]["WH-BLR"] == page["total"]
    # and the year is a choice: 1,00,000 (99,999.9996 in paise)
    year = next(r for r in budget_overview.overview(db, date(2026, 12, 8), "year")["rows"] if r["holder"] == "CC-1")
    assert (year["budget"], year["left"]) == ("100000.00", "60000.00")
    _adds_up(year)


def test_amber_above_the_warning_share_and_red_above_100_percent(db: Session) -> None:  # noqa: F811
    _world(db, "60000")  # 5,000 a month: 45,000 from April to December
    _basis(db, "quarter")

    def row(waiting: str) -> dict[str, Any]:
        db.execute(
            text("update request_line set est_price = :v where request_no = 'R-B2'"),
            {"v": waiting},
        )
        db.commit()
        page = budget_overview.overview(db, date(2026, 12, 8))
        return next(r for r in page["rows"] if r["holder"] == "CC-1")

    assert (row("10499.99")["tone"], row("10499.99")["used_pct"]) == (
        "",
        "90.0",
    )  # 89.99999%: not yet
    assert (row("10500")["tone"], row("10500")["status"]) == (
        "amber",
        "near",
    )  # exactly 90%
    assert (row("15000")["tone"], row("15000")["status"]) == (
        "amber",
        "over",
    )  # exactly 100%: amber, no room left
    over = row("15000.01")
    assert (over["tone"], over["left"]) == ("red", "-0.01")
    _adds_up(over)


def test_a_row_opens_on_its_months_and_the_documents_that_add_up_to_its_columns(
    db: Session,
) -> None:  # noqa: F811
    _world(db)
    _basis(db, "quarter")
    # an actual paid on an invoice in November, charged to CC-1
    db.execute(text("insert into supplier (code, legal_name, status) values ('SV', 'Vendor', 'active')"))
    db.execute(
        text(
            "insert into invoice (no, type, supplier_code, supplier_invoice_no, invoice_date, fy, received_on, taxable, "
            "total, status, dedupe_key) values ('PI-2627-00001', 'invoice', 'SV', 'X1', '2026-11-02', '2026-27', "
            "'2026-11-02', 1234.56, 1234.56, 'paid', 'X1')"
        )
    )
    db.execute(
        text(
            "insert into budget_actual (invoice_no, cost_centre_code, gl_code, period, amount, source) "
            "values ('PI-2627-00001', 'CC-1', '1410', '2026-11', 1234.56, 'payment')"
        )
    )
    db.commit()
    logins = _people(db)
    today = date(2026, 12, 8)
    pid = budget_overview.request_change(
        db,
        logins["manager"],
        {"holder": "CC-1", "kind": "add", "amount": "500", "reason": "Extra batch"},
        today,
    )
    detail = budget_overview.detail(db, "CC-1", True, today)
    assert detail is not None
    row = detail["row"]
    _adds_up(row)
    # the months: April to December, adding up to the row's budget and spent
    assert [m["period"] for m in detail["months"]] == [f"2026-{m:02d}" for m in range(4, 13)]
    assert sum((D(m["budget"]) for m in detail["months"]), D(0)) == D(row["budget"])
    assert sum((D(m["spent"]) for m in detail["months"]), D(0)) == D(row["spent"]) == D("1234.56")
    assert {m["budget"] for m in detail["months"]} <= {"8333.33", "8333.34"}
    # the documents: each in its column, adding up to it
    docs = detail["documents"]
    for part in ("waiting", "on_order", "spent"):
        assert sum((D(d["amount"]) for d in docs if d["part"] == part), D(0)) == D(row[part])
    by_no = {d["doc_no"]: d for d in docs}
    assert (by_no["R-B2"]["part"], by_no["R-B2"]["href"]) == (
        "waiting",
        "#/requisitions/R-B2",
    )
    assert by_no["R-B1"]["what"] == "Requisition · approved, not ordered"
    assert (by_no["PI-2627-00001"]["part"], by_no["PI-2627-00001"]["what"]) == (
        "spent",
        "Invoice paid",
    )
    change = by_no[budget_overview.change_no(pid, budget_overview.number_of(db, pid))]  # its BC number
    assert (change["part"], change["amount"], change["href"]) == (
        "pending",
        "500.00",
        f"#/decision/budget_change/{pid}",
    )


def test_review_shows_only_for_the_person_a_budget_change_waits_for(
    db: Session,
) -> None:  # noqa: F811
    # given a budget change one budget manager proposed for CC-1
    _world(db)
    logins = _people(db)
    today = date(2026, 12, 8)
    pin_today(today)
    pid = budget_overview.request_change(
        db,
        logins["finance"],
        {"holder": "CC-1", "kind": "add", "amount": "500", "reason": "Extra batch"},
        today,
    )
    slug = db.info["slug"]
    # then the proposer sees View: nobody decides their own proposal
    mine = budget_overview.overview(db, today, viewer=routing.TenantContext(slug, logins["finance"], "Manager"))
    assert next(r for r in mine["rows"] if r["holder"] == "CC-1")["change_href"] is None
    # and the other holder of budget.manage, who decides it, sees Review with its decision page
    other = routing.TenantContext(slug, logins["manager"], "Manager")
    row = next(r for r in budget_overview.overview(db, today, viewer=other)["rows"] if r["holder"] == "CC-1")
    assert row["change_href"] == f"#/decision/budget_change/{pid}"
    # and no one sees Review without a viewer (the Manager card, a script)
    assert budget_overview.overview(db, today)["rows"][0]["change_href"] is None


def test_the_budgets_api_takes_a_period_and_refuses_one_it_does_not_know(
    db: Session,
) -> None:  # noqa: F811
    _world(db)
    _basis(db, "quarter")
    logins = _people(db)
    pin_today(date(2026, 12, 8))
    headers = _headers(db.info["slug"], logins["manager"], "Manager")
    got = client.get("/api/manager/budgets", headers=headers)
    assert got.status_code == 200, got.text
    assert (got.json()["label"], got.json()["rows"][0]["budget"]) == (
        "FY 2026-27 Q3",
        "75000.00",
    )
    year = client.get("/api/manager/budgets?period=year", headers=headers).json()
    assert (year["label"], year["rows"][0]["budget"]) == ("FY 2026-27", "100000.00")
    assert client.get("/api/manager/budgets?period=week", headers=headers).status_code == 422
    one = client.get("/api/manager/budgets/CC-1?centre=true&period=year", headers=headers)
    assert one.status_code == 200 and len(one.json()["months"]) == 12


# ---- the demo dataset ---------------------------------------------------------------------------------------------------


def test_a_setting_the_profile_adds_rebuilds_a_demo_dataset_built_before_it(tmp_path: Path) -> None:
    # given Apex's dataset as the generator writes it (its profile says budget_period quarter)
    company = demo.company("apex")
    folder = tmp_path / "apex-v1"
    assert company.build(folder) == []
    built: list[Path] = []

    def record(f: Path) -> list[str]:
        built.append(f)
        return []

    mine = dataclasses.replace(company, dataset=folder, build=record)
    # then a dataset with every setting of the profile is kept
    demo.ensure_dataset(folder, mine)
    assert built == []
    # and one built before the setting existed is made again, so `demo reset` loads the quarterly budget period
    setting = folder / "master" / "setting.csv"
    with setting.open(encoding="utf-8-sig", newline="") as fh:
        rows = [r for r in csv.DictReader(fh) if r["key"] != "budget_period"]
    with setting.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    demo.ensure_dataset(folder, mine)
    assert built == [folder]
