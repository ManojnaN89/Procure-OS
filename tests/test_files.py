import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.main import app
from p2p.platform import routing, storage, tenants, users
from p2p.platform.files import MAX_BYTES, safe_filename
from p2p.platform.tokens import create_access_token

client = TestClient(app)


@pytest.fixture(autouse=True)
def storage_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


def _login(control_db: str) -> tuple[str, int, dict[str, str]]:
    slug = "t" + uuid.uuid4().hex[:8]
    tenants.create_tenant(slug, load_reference=False)
    uid = users.create_user(slug, f"u{uuid.uuid4().hex[:6]}@example.com", "correct horse battery", "U", "Buyer")
    return slug, uid, {"Authorization": f"Bearer {create_access_token(uid, slug, 'Buyer')}"}


def test_a_file_can_be_uploaded_and_downloaded_unchanged(control_db: str) -> None:
    _, _, auth = _login(control_db)
    r = client.post(
        "/api/files", files={"file": ("quote.pdf", b"%PDF-1.4 fake quote", "application/pdf")}, headers=auth
    )

    assert r.status_code == 201
    body = r.json()
    assert body["size"] == 19 and body["filename"] == "quote.pdf" and len(body["sha256"]) == 64
    got = client.get(f"/api/files/{body['id']}", headers=auth)
    assert got.status_code == 200 and got.content == b"%PDF-1.4 fake quote"
    assert got.headers["content-type"] == "application/pdf"
    assert "attachment" in got.headers["content-disposition"]


def test_one_tenant_cannot_fetch_another_tenants_file(control_db: str) -> None:
    _, _, auth_a = _login(control_db)
    _, _, auth_b = _login(control_db)
    file_id = client.post("/api/files", files={"file": ("a.txt", b"secret of A", "text/plain")}, headers=auth_a).json()[
        "id"
    ]

    assert client.get(f"/api/files/{file_id}", headers=auth_a).status_code == 200
    assert client.get(f"/api/files/{file_id}", headers=auth_b).status_code == 404  # B has no such row
    assert client.get(f"/api/files/{file_id}").status_code == 401  # no login, no file


def test_the_storage_layer_itself_keeps_tenants_apart_and_refuses_odd_keys(storage_dir: Path) -> None:
    store = storage.LocalDiskStorage(storage_dir)
    key = store.put("alpha", b"data")
    assert store.get("alpha", key) == b"data"
    with pytest.raises(storage.StorageError):
        store.get("beta", key)  # the same key under another tenant does not exist
    for bad in ("../alpha/" + key, "..", "/etc/passwd", ""):
        with pytest.raises(storage.StorageError):
            store.get("beta", bad)
    store.delete("alpha", key)
    with pytest.raises(storage.StorageError):
        store.get("alpha", key)


def test_every_upload_is_audited_and_filenames_are_made_harmless(control_db: str) -> None:
    slug, uid, auth = _login(control_db)
    r = client.post(
        "/api/files", files={"file": ("..\\..\\evil name?.exe", b"x", "application/octet-stream")}, headers=auth
    )
    assert r.json()["filename"] == "evil name_.exe"
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("???") == "file"

    from sqlalchemy import text
    from sqlalchemy.orm import Session

    with Session(routing.engine_for(slug)) as db:
        row = db.execute(text("select actor_id, action from audit_event where action = 'file.upload'")).one()
    assert tuple(row) == (str(uid), "file.upload")


def test_an_oversized_upload_is_refused(control_db: str) -> None:
    _, _, auth = _login(control_db)
    r = client.post(
        "/api/files", files={"file": ("big.bin", b"0" * (MAX_BYTES + 1), "application/octet-stream")}, headers=auth
    )
    assert r.status_code == 413


def test_a_requester_cannot_download_another_locations_attachment_by_id(control_db: str) -> None:
    # given a buyer's attachment on a request of another location
    slug, _, buyer = _login(control_db)
    db = Session(routing.engine_for(slug))
    db.execute(text("insert into location (code, name) values ('L-A', 'Plant A'), ('L-B', 'Plant B')"))
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status, total_value) "
            "values ('PR-B', 'L-B', 'goods', 'planning', 'submitted', 0)"
        )
    )
    db.commit()
    file_id = client.post("/api/files", files={"file": ("spec.pdf", b"plant B spec", "application/pdf")}, headers=buyer)
    db.execute(text("update document set linked_type = 'request', linked_id = 'PR-B' where id = :i"),
               {"i": file_id.json()["id"]})  # fmt: skip
    db.commit()
    requester = users.create_user(
        slug, f"r{uuid.uuid4().hex[:6]}@example.com", "correct horse battery", "R", "Requester"
    )
    db.execute(text("update user_role set scope_location = 'L-A' where user_id = :u"), {"u": requester})
    approver = users.create_user(slug, f"a{uuid.uuid4().hex[:6]}@example.com", "correct horse battery", "A", "Approver")
    db.execute(text("update user_role set scope_location = 'L-B' where user_id = :u"), {"u": approver})
    db.commit()
    db.close()
    auth = {"Authorization": f"Bearer {create_access_token(requester, slug, 'Requester')}"}

    # when the requester asks for it by its number, then it is refused; its uploader still has it
    assert client.get(f"/api/files/{file_id.json()['id']}", headers=auth).status_code == 403
    assert client.get(f"/api/files/{file_id.json()['id']}", headers=buyer).status_code == 200
    plant_b = {"Authorization": f"Bearer {create_access_token(approver, slug, 'Approver')}"}
    assert client.get(f"/api/files/{file_id.json()['id']}", headers=plant_b).status_code == 200  # plant B reads it
    # and a kind of document the upload screen does not make is refused
    odd = client.post(
        "/api/files?doc_type=payment_evidence", files={"file": ("x.pdf", b"x", "application/pdf")}, headers=auth
    )
    assert odd.status_code == 422
    routing.clear_engine_cache()
