"""The job that sources an approved request: Autopilot does it when it is on; the setting rules when it is not."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_sourcing import db  # noqa: F401 - fixture

from p2p.platform import worker
from p2p.sourcing import jobs


@pytest.mark.parametrize(
    ("enabled", "trial", "po_mode", "sourced"),
    [
        (True, False, "local", True),  # Autopilot does the sourcing, whatever the setting says
        (False, False, "local", False),  # Autopilot off: the buyer chooses when
        (True, True, "local", False),  # trial: it decides nothing
        (True, False, "erp", False),  # the ERP makes the orders
    ],
)
def test_a_company_where_the_buyer_chooses_is_sourced_by_autopilot_only_when_it_is_on(
    db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    trial: bool,
    po_mode: str,
    sourced: bool,
) -> None:
    # Given the setting auto_source_requests is false and a policy as parametrised
    db.execute(
        text("insert into org_setting (key, value, description) values ('auto_source_requests', 'false', 'test')")
    )
    db.execute(
        text("update autopilot_policy_version set enabled = :e, trial_mode = :t, po_mode = :m where revision = 1"),
        {"e": enabled, "t": trial, "m": po_mode},
    )
    db.commit()
    called: list[str] = []
    monkeypatch.setattr(jobs.autopilot_buying, "advance_buying", lambda _db, _t, no, **_: called.append(no))

    # When the source_request job runs for an approved request
    ctx = worker.JobContext(1, db.info["slug"], {"request_no": "REQ-1"}, datetime.now(UTC))
    jobs._run(ctx)

    # Then Autopilot sources it only when it is on, not in trial and the orders are local
    assert called == (["REQ-1"] if sourced else [])
