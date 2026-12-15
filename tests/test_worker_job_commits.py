"""Worker jobs keep what they did: the work is read back through a new session, as the next job or a screen would."""

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_po_release import _approved
from test_autopilot_po_release import shop as shop
from test_autopilot_policy import NOW
from test_sourcing import db as db
from test_sourcing import outbox as outbox

from p2p.platform import routing, worker
from p2p.sourcing import autopilot_buying, jobs


def _count(slug: str, sql: str, **params: str) -> int:
    with Session(routing.engine_for(slug)) as fresh:
        return int(fresh.execute(text(sql), params).scalar_one())


def test_given_an_approved_request_with_autopilot_live_when_the_source_job_runs_then_the_sourcing_is_kept(shop, outbox):
    slug = shop.info["slug"]
    request = _approved(shop)
    shop.commit()  # the approval is kept before the worker picks the job up

    jobs._run(worker.JobContext(id=-1, tenant=slug, payload={"request_no": request}, now=NOW))

    assert _count(slug, "select count(*) from sourcing_decision where request_no = :n", n=request) == 1
    assert _count(slug, "select count(*) from po_line_source where request_no = :n", n=request) == 1
    assert _count(slug, "select count(*) from autopilot_log where action = 'source.route'") == 1


def test_given_the_source_job_fails_midway_when_it_runs_then_nothing_is_kept_and_the_error_surfaces(
    shop, outbox, monkeypatch
):
    slug = shop.info["slug"]
    request = _approved(shop)
    shop.commit()

    def broken(db, tenant, request_no, **_):
        db.execute(text("update request set justification = 'half done' where no = :n"), {"n": request_no})
        raise RuntimeError("boom")

    monkeypatch.setattr(autopilot_buying, "advance_buying", broken)
    with pytest.raises(RuntimeError, match="boom"):
        jobs._run(worker.JobContext(id=-1, tenant=slug, payload={"request_no": request}, now=NOW))

    assert _count(slug, "select count(*) from request where no = :n and justification = 'half done'", n=request) == 0


def test_given_buying_leaves_its_work_uncommitted_when_the_source_job_returns_then_the_work_is_kept(
    shop, outbox, monkeypatch
):
    slug = shop.info["slug"]
    request = _approved(shop)
    shop.commit()

    def leaves_open(db, tenant, request_no, **_):
        db.execute(text("update request set justification = 'sourced' where no = :n"), {"n": request_no})

    monkeypatch.setattr(autopilot_buying, "advance_buying", leaves_open)
    jobs._run(worker.JobContext(id=-1, tenant=slug, payload={"request_no": request}, now=NOW))

    assert _count(slug, "select count(*) from request where no = :n and justification = 'sourced'", n=request) == 1
