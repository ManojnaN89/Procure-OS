"""The weekly payment run goes from the system to Finance and then to the named signer."""

# ruff: noqa: F811 - pytest injects the imported fixtures by name

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import TODAY, _headers, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import (
    _code,
    _due_on,
    _earlier_purchase,
    _people,
    _two_suppliers,
    client,
)
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p import cli
from p2p.invoices import payment_jobs, runs, tds
from p2p.invoices.service import InvoiceError


def _setting(db_: Session, key: str, value: str) -> None:
    db_.execute(
        text(
            "insert into org_setting (key, value) values (:k, :v) on conflict (key) do update set value = excluded.value"
        ),
        {"k": key, "v": value},
    )
    db_.commit()


def _bill(
    db_: Session,
    no: str,
    supplier: str,
    due: date | None,
    *,
    received: date = TODAY,
    status: str = "approved",
    block: str = "none",
    approver: int | None = None,
) -> str:
    db_.execute(
        text(
            "insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, "
            "received_on, taxable, total, status, payment_block, due_date, pay_by, booked_at, approved_by, kind) "
            "values (:n, :s, :n, :n, :r, '2026-27', :r, 100, 100, :st, :b, :d, :d, "
            "case when :st = 'approved' then now() end, :a, 'non_po')"
        ),
        {
            "n": no,
            "s": supplier,
            "r": received,
            "st": status,
            "b": block,
            "d": due,
            "a": str(approver) if approver else None,
        },
    )
    db_.commit()
    return no


@pytest.fixture
def automatic(ledger: Session) -> tuple[int, int]:
    finance, manager, _ = _people(ledger)
    _setting(ledger, "auto_payment_run", "true")
    return finance, manager


def test_friday_proposes_one_run_with_due_invoices_and_the_earliest_msme_deadline_first(
    ledger: Session, automatic: tuple[int, int]
) -> None:
    # Given two small suppliers whose legal deadlines are in the opposite order to their terms.
    ledger.execute(
        text("update supplier set msme_category = 'small', msme_agreement = false where code in ('S1','S2')")
    )
    ledger.execute(text("update supplier set msme_category = null where code = 'S3'"))
    _setting(ledger, "msme_no_agreement_days", "15")
    normal = _bill(ledger, "PI-NORMAL", "S3", TODAY)
    earlier = _bill(
        ledger,
        "PI-EARLIER-LIMIT",
        "S1",
        TODAY + timedelta(days=7),
        received=date(2026, 10, 29),
    )
    later = _bill(ledger, "PI-LATER-LIMIT", "S2", TODAY, received=date(2026, 10, 30))
    _bill(ledger, "PI-TOO-LATE", "S3", TODAY + timedelta(days=8))

    # When the daily check runs on Friday, then its allocations follow the legal dates and include the cutoff.
    result = payment_jobs.propose_on(ledger, ledger.info["slug"], TODAY)
    assert result is not None
    assert runs.run_invoices(ledger, result["run"]) == [earlier, later, normal]
    assert result["total"] == Decimal("300.00")
    assert result["decisions"][0].startswith("Proposed automatically on Fri 6 Nov: 3 invoices due by 13 Nov")
    assert "earliest deadline 13 Nov" in result["decisions"][1]
    assert ledger.execute(text("select count(*) from payment_run")).scalar_one() == 1
    assert (
        ledger.execute(text("select actor_type from audit_event where action = 'payment_run.propose'")).scalar_one()
        == "service"
    )


def test_a_second_call_on_the_same_friday_changes_nothing(
    ledger: Session, automatic: tuple[int, int], capsys: pytest.CaptureFixture[str]
) -> None:
    # Given the CLI has already proposed today's run, even an additional invoice leaves that day's proposal alone.
    _bill(ledger, "PI-FIRST", "S1", TODAY)
    slug = ledger.info["slug"]
    args = ["payment-run", slug, "--propose", "--on", TODAY.isoformat()]
    assert cli.main(args) == 0
    assert "ready for Finance review" in capsys.readouterr().out
    run = ledger.execute(text("select no from payment_run")).scalar_one()
    _bill(ledger, "PI-ARRIVED-LATER", "S1", TODAY)
    notice = text("select count(*) from notification where kind = 'payment_run_review'")
    before = ledger.execute(notice).scalar_one()

    assert cli.main(args) == 0
    assert "No automatic payment run proposed" in capsys.readouterr().out
    assert ledger.execute(text("select no from payment_run")).scalar_one() == run
    assert runs.run_invoices(ledger, run) == ["PI-FIRST"]
    assert ledger.execute(notice).scalar_one() == before


def test_blocked_and_not_yet_approved_invoices_are_left_out_with_a_reason(
    ledger: Session, automatic: tuple[int, int]
) -> None:
    finance, manager = automatic
    open_invoice = _bill(ledger, "PI-IN-OPEN-RUN", "S1", TODAY)
    open_run = runs.propose_run(ledger, TODAY, finance, include_advances=False)["run"]
    ready = _bill(ledger, "PI-READY", "S1", TODAY)
    blocked = _bill(ledger, "PI-BLOCKED", "S1", TODAY, status="blocked", block="match")
    waiting = _bill(
        ledger,
        "PI-WAITING",
        "S1",
        None,
        status="awaiting_approval",
        received=date(2026, 10, 6),
    )
    conflict = _bill(ledger, "PI-MANAGER", "S1", TODAY, approver=manager)
    ledger.execute(
        text(
            "insert into match_result (invoice_no, result, reason_codes, reasons) "
            "values (:n, 'blocked', 'price_variance', array['price_variance'])"
        ),
        {"n": blocked},
    )
    ledger.commit()

    result = payment_jobs.propose_on(ledger, ledger.info["slug"], TODAY)
    assert result is not None
    assert runs.run_invoices(ledger, result["run"]) == [ready]
    reasons = {item["item"]: item["reason"] for item in result["left_out"]}
    assert reasons[blocked] == "blocked (price difference with the Buyer)"
    assert reasons[waiting] == "not yet approved (awaiting approval)"
    assert "approved the invoice and approves this run" in reasons[conflict]
    assert reasons[open_invoice] == f"in run {open_run}"


def test_setting_off_proposes_nothing(ledger: Session, automatic: tuple[int, int]) -> None:
    _bill(ledger, "PI-DUE", "S1", TODAY)
    _setting(ledger, "auto_payment_run", "false")

    assert payment_jobs.propose_on(ledger, ledger.info["slug"], TODAY) is None
    assert ledger.execute(text("select count(*) from payment_run")).scalar_one() == 0


def test_manager_signs_a_system_proposed_run_with_a_code_after_finance_submits(
    ledger: Session, automatic: tuple[int, int], outbox: Outbox
) -> None:
    finance, manager = automatic
    _bill(ledger, "PI-DUE", "S1", TODAY)
    slug = ledger.info["slug"]

    result = payment_jobs.propose_on(ledger, slug, TODAY)
    assert result is not None
    url = f"/api/payment-runs/{result['run']}"
    finance_headers = _headers(slug, finance, "Finance")
    manager_headers = _headers(slug, manager, "Approver")
    assert client.get(url, headers=finance_headers).json()["can_submit_review"] is True
    assert client.get("/api/payment-runs?mine=true", headers=manager_headers).json() == []
    assert client.post(f"{url}/code", headers=manager_headers).status_code == 403
    assert ledger.execute(
        text("select user_id, title from notification where kind = 'payment_run_review' and user_id = :uid"),
        {"uid": finance},
    ).one() == (finance, "Review the payment run proposed today")

    assert client.post(f"{url}/submit", headers=finance_headers).status_code == 200
    assert client.get("/api/payment-runs?mine=true", headers=manager_headers).json()[0]["id"] == result["run"]
    assert client.post(f"{url}/approve", headers=manager_headers, json={}).status_code == 409
    assert client.post(f"{url}/code", headers=manager_headers).status_code == 200
    signed = client.post(f"{url}/approve", headers=manager_headers, json={"code": _code(outbox)})
    assert signed.status_code == 200 and signed.json()["status"] == "approved"
    assert client.get(url, headers=finance_headers).json()["has_file"] is False


def _finance_signs(db_: Session) -> None:
    """The company's rule names the Finance person (and nobody else) as the run's signer."""
    db_.execute(
        text(
            "insert into approver_role (role, source, value) values ('finance_head', 'designation', 'Finance Manager') "
            "on conflict (role) do nothing"
        )
    )
    db_.execute(text("update approval_rule set approver_chain = 'finance_head' where document = 'payment_run'"))
    db_.commit()


def _signer_run(db_: Session, automatic: tuple[int, int]) -> tuple[str, int]:
    finance, _ = automatic
    _finance_signs(db_)
    _bill(db_, "PI-DUE", "S1", TODAY)
    result = payment_jobs.propose_on(db_, db_.info["slug"], TODAY)
    assert result is not None
    return str(result["run"]), finance


def test_with_the_single_signer_setting_one_finance_person_reviews_and_signs_with_a_code(
    ledger: Session, automatic: tuple[int, int], outbox: Outbox
) -> None:
    # Given a small team: the same Finance person reviews the run and is the one the rule names to sign it.
    _setting(ledger, "payment_run_single_signer", "true")
    run_no, finance = _signer_run(ledger, automatic)

    # When Finance sends it for sign-off and then signs it with the emailed code
    runs.submit_review(ledger, run_no, finance, ledger.info["slug"])
    with pytest.raises(InvoiceError, match="one-time code"):
        runs.approve_step(ledger, run_no, finance, None)
    runs.send_code(ledger, run_no, finance)
    assert runs.approve_step(ledger, run_no, finance, _code(outbox))["status"] == "approved"

    # Then the approval records that one person did both
    after = ledger.execute(
        text("select after from audit_event where action = 'payment_run.step_approved'")
    ).scalar_one()
    assert after["single_signer"] is True


def test_without_it_the_signer_cannot_review_their_own_run(ledger: Session, automatic: tuple[int, int]) -> None:
    # Given the same run with the setting off
    run_no, finance = _signer_run(ledger, automatic)

    # When the signer tries to review and submit it, then segregation of duties refuses
    with pytest.raises(InvoiceError, match="someone other than the signer"):
        runs.submit_review(ledger, run_no, finance, ledger.info["slug"])


def test_single_signer_always_needs_the_code_even_below_the_threshold(
    ledger: Session, automatic: tuple[int, int], outbox: Outbox
) -> None:
    # Given the setting on and a code threshold far above the run, and a run Finance proposed by hand
    finance, _ = automatic
    _setting(ledger, "payment_run_single_signer", "true")
    _setting(ledger, "payment_run_otp_above", "999999999.00")
    _finance_signs(ledger)
    _bill(ledger, "PI-DUE", "S1", TODAY)
    run_no = str(runs.propose_run(ledger, TODAY, finance, include_advances=False)["run"])

    # When the proposer, also the signer, signs without a code, then it is refused; with the code it is approved
    with pytest.raises(InvoiceError, match="one-time code"):
        runs.approve_step(ledger, run_no, finance, None)
    runs.send_code(ledger, run_no, finance)
    assert runs.approve_step(ledger, run_no, finance, _code(outbox))["status"] == "approved"


def test_tds_is_previewed_and_finance_must_confirm_it_before_submitting(
    ledger: Session, automatic: tuple[int, int]
) -> None:
    finance, _ = automatic
    _earlier_purchase(ledger, "4999900")
    _, invoice = _two_suppliers(ledger)
    _due_on(ledger, invoice, TODAY)
    slug = ledger.info["slug"]
    result = payment_jobs.propose_on(ledger, slug, TODAY)
    assert result is not None
    assert result["total"] == Decimal("1179.10")
    assert any("Tax at source worked out for 1 invoice" in line for line in result["decisions"])
    with pytest.raises(InvoiceError, match="Confirm tax at source"):
        runs.submit_review(ledger, result["run"], finance, slug)

    row = ledger.execute(text("select id from tds_entry where invoice_no = :n"), {"n": invoice}).scalar_one()
    tds.confirm(ledger, [row], finance)
    ledger.commit()
    assert runs.submit_review(ledger, result["run"], finance, slug)["total"] == Decimal("1179.10")
