"""Supplier replies are read from the day a company goes live: the self-renewing mailbox job gets its first run."""

import uuid

from sqlalchemy import text

from p2p.platform import audit, company_state, emails, tenants


def _waiting(slug: str) -> int:
    with tenants.control_engine().connect() as c:
        return int(
            c.execute(
                text("select count(*) from job where tenant_slug = :t and kind = 'mailbox_poll' and status = 'queued'"),
                {"t": slug},
            ).scalar_one()
        )


def test_given_a_new_company_when_it_goes_live_then_exactly_one_mailbox_poll_waits(control_db: str) -> None:
    slug = "mp" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        assert _waiting(slug) == 0

        company_state.move(slug, "live", actor=audit.SYSTEM, reason="a demo company", path="demo")

        assert _waiting(slug) == 1
    finally:
        tenants.drop_tenant(slug)


def test_given_a_poll_is_waiting_when_it_is_started_again_then_there_is_still_one(control_db: str) -> None:
    slug = "mp" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        first = emails.schedule_poll(slug)
        second = emails.schedule_poll(slug)

        assert first is not None
        assert second is None
        assert _waiting(slug) == 1
    finally:
        tenants.drop_tenant(slug)
