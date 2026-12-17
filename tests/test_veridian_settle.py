from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p import cli
from p2p.formulas import calendar
from p2p.platform import demo, mail, routing, tenants


def test_veridian_populate_settles_the_due_run_and_settle_has_nothing_left_to_do(
    control_db: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given 30 November in India, even when populate lifts the test suite's business-day pin
    class November30(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            instant = datetime(2026, 11, 30, 9, tzinfo=calendar.IST)
            return instant.astimezone(tz) if tz is not None else instant.replace(tzinfo=None)

    monkeypatch.setattr(calendar, "datetime", November30)
    calendar.pin_today(date(2026, 11, 30))
    monkeypatch.setattr(mail, "send_email", lambda to, subject, body, **kw: str(kw.get("message_id")))
    reset = demo.reset_company

    def reset_in_scratch(profile: demo.DemoCompany, **kwargs: Any) -> demo.DemoResult:
        return reset(profile, tmp_path / "dataset", credentials=None, **kwargs)

    monkeypatch.setattr(demo, "reset_company", reset_in_scratch)
    try:
        assert cli.main(["demo", "populate", "veridian", "--reset"]) == 0, capsys.readouterr().out
        capsys.readouterr()

        # Then PYR-2627-0001 is paid from one matched bank line and another settle leaves it alone.
        with Session(routing.engine_for("veridian")) as db:
            payment = text(
                "select r.status, r.run_date, p.status, b.id, b.status from payment_run r "
                "join payment p on p.run_no = r.no join bank_statement_line b on b.id = p.settled_line_id "
                "where r.no = 'PYR-2627-0001'"
            )
            before = db.execute(payment).one()
            assert (before[0], before[1], before[2], before[4]) == (
                "paid",
                date(2026, 11, 30),
                "settled",
                "matched",
            )
            db.rollback()
            assert cli.main(["demo", "settle", "veridian"]) == 0
            assert "settled: nothing" in capsys.readouterr().out
            assert db.execute(payment).one() == before
    finally:
        tenants.drop_tenant("veridian")
