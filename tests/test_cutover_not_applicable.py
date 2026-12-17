import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.main import app
from p2p.platform import demo, readiness, routing, tenants, users
from p2p.platform.tokens import create_access_token
from p2p.platform.ui_api import all_settings

KEY = "cutover_not_applicable"


def test_a_new_real_company_still_needs_its_open_documents(control_db: str) -> None:
    slug = "rdreal" + uuid.uuid4().hex[:8]
    try:
        # Given a newly created company, when readiness checks cutover
        assert tenants.create_tenant(slug).ok
        with Session(routing.engine_for(slug)) as db:
            assert all_settings(db)[KEY] == "false"
            checks = readiness.check(db, slug, group="cutover").checks

        # Then the missing open documents still block readiness.
        cutover = next(check for check in checks if check.code == "cutover_import")
        assert not cutover.ok and cutover.severity == "blocker"
    finally:
        tenants.drop_tenant(slug)


def test_an_admin_waives_the_open_documents_at_once_and_it_is_logged(control_db: str, tmp_path: Path) -> None:
    slug = "rddemo" + uuid.uuid4().hex[:8]
    try:
        # Given a fresh demo company: it has an old system's open documents, so the check applies
        demo.reset_company(demo.company("apex"), tmp_path / "dataset", credentials=None, slug=slug)
        with Session(routing.engine_for(slug)) as db:
            assert all_settings(db)[KEY] == "false"
            assert any(check.code == "cutover_import" for check in readiness.check(db, slug, group="cutover").checks)

        admin = users.user_id_by_email(slug, "admin@apexpumps.example")
        assert admin is not None
        headers = {"Authorization": f"Bearer {create_access_token(admin, slug, 'Admin')}"}

        # When an admin says the company began on the platform (no old system to load)
        client = TestClient(app)
        try:
            changed = client.post("/api/settings", json={KEY: "true"}, headers=headers)
            assert changed.status_code == 200 and changed.json() == {"updated": [KEY]}
        finally:
            client.close()

        # Then readiness drops the check at once, with no second approval, and the change is in the audit log
        with Session(routing.engine_for(slug)) as db:
            assert all(check.code != "cutover_import" for check in readiness.check(db, slug, group="cutover").checks)
            trail = db.execute(
                text(
                    "select action, actor_id, before->>'value', after->>'value' from audit_event "
                    "where entity = 'app_setting' and entity_id = :key order by id"
                ),
                {"key": KEY},
            ).all()
            assert [(row[0], row[3]) for row in trail] == [("setting.change", "true")]
            assert trail[0].actor_id == str(admin)
    finally:
        tenants.drop_tenant(slug)
