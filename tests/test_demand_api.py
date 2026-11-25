"""The ERP demand screen's API: the uploaded file's name is kept and returned, a check writes nothing, a load records the
order and the component line count the history shows, the ERP administrator may import (a requester may not), and one
company never sees another's imports."""

import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.main import app
from p2p.masters.importer import import_masters
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token

ROOT = Path(__file__).resolve().parents[1]
APEX = ROOT / "data" / "datasets" / "apex-v1"
DEMAND_TABLES = (
    *("demand_change_case", "demand_change"),
    *("material_request_buy", "stock_check", "material_request_line", "material_request"),
    *("material_requirement", "production_order", "product_demand", "joiner_kit", "demand_import", "erp_column_map"),
)
client = TestClient(app)


@pytest.fixture(scope="module")
def dataset() -> Path:
    if not (APEX / "manifest.json").is_file():
        subprocess.run(
            [sys.executable, "-I", str(ROOT / "datagen/generator/company_profile.py"), "apex"], check=True, cwd=ROOT
        )
    return APEX


@pytest.fixture(scope="module")
def company(control_db: str, dataset: Path) -> Iterator[tuple[str, Session]]:
    """An Apex company with its masters, and no demand loaded."""
    slug = "da" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    db = Session(routing.engine_for(slug))
    assert import_masters(db, dataset).rejected == []
    yield slug, db
    db.close()


@pytest.fixture
def db(company: tuple[str, Session]) -> Session:
    session = company[1]
    session.rollback()
    for table in DEMAND_TABLES:
        session.execute(text(f"delete from {table}"))  # noqa: S608
    session.commit()
    return session


def _count(db: Session, table: str) -> int:
    return int(db.execute(text(f"select count(*) from {table}")).scalar_one())  # noqa: S608


def _csv(name: str, header: list[str], rows: list[list[str]]) -> dict[str, tuple[str, bytes, str]]:
    path = Path(name)
    body = "\n".join(",".join(r) for r in [header, *rows]) + "\n"
    return {"file": (path.name, body.encode(), "text/csv")}


def _headers(slug: str, role: str) -> dict[str, str]:
    uid = users.create_user(slug, f"u{uuid.uuid4().hex[:6]}@example.com", "correct horse battery", "Person", role)
    return {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


def test_the_uploaded_file_s_name_is_kept_and_returned(company: tuple[str, Session], db: Session) -> None:
    # given the ERP administrator's own file name for its production orders
    slug, _ = company
    admin = _headers(slug, "Admin")
    files = _csv(
        "acme-orders.csv", ["order_no", "product_code", "qty", "need_by"], [["MO-501", "FG-01", "5", "2026-12-20"]]
    )

    # when it is loaded
    resp = client.post("/api/demand/import/production_order", files=files, headers=admin)

    # then the answer names the file the person uploaded, and the import is on record under it
    assert resp.status_code == 200
    body = resp.json()
    assert body["file_name"] == "acme-orders.csv"
    source = db.execute(text("select source from demand_import where id = :i"), {"i": body["import_id"]}).scalar_one()
    assert source == "acme-orders.csv"
    assert [i["source"] for i in client.get("/api/demand/imports", headers=admin).json()] == ["acme-orders.csv"]


def test_a_goods_receipt_file_is_not_loaded_as_demand(company: tuple[str, Session], db: Session) -> None:
    # given the receipt template the ERP screen also lists
    slug, _ = company
    admin = _headers(slug, "Admin")

    # the template downloads from here, but the file itself is loaded by the receipt import, never as demand
    assert client.get("/api/demand/templates/goods_receipt", headers=admin).status_code == 200
    resp = client.post(
        "/api/demand/import/goods_receipt",
        files=_csv("receipts.csv", ["order_no", "product_code", "qty"], [["GRN-1", "RM-01", "1"]]),
        headers=admin,
    )
    assert resp.status_code == 404 and "receipt import" in resp.json()["detail"]
    assert _count(db, "demand_import") == 0


def test_a_check_lists_a_bad_row_and_writes_nothing(company: tuple[str, Session], db: Session) -> None:
    # given a file with one row that cannot be loaded
    slug, _ = company
    files = _csv(
        "bad-orders.csv",
        ["order_no", "product_code", "qty", "need_by"],
        [["MO-502", "FG-01", "0", "2026-12-20"]],
    )

    # when it is checked rather than loaded
    resp = client.post("/api/demand/import/production_order?dry_run=true", files=files, headers=_headers(slug, "Admin"))

    # then the row comes back with its line and reason, and nothing is written
    assert resp.status_code == 200
    body = resp.json()
    assert body["dry_run"] is True and body["import_id"] is None
    assert body["rejected"] == [{"line": 2, "reason": "qty 0 must be above zero"}]
    for table in ("demand_import", "production_order", "material_requirement", "material_request"):
        assert _count(db, table) == 0, table


def test_a_load_records_the_order_with_its_component_lines(company: tuple[str, Session], db: Session) -> None:
    # given the ERP's order and then its component lines
    slug, _ = company
    admin = _headers(slug, "Admin")
    client.post(
        "/api/demand/import/production_order",
        files=_csv(
            "orders.csv",
            ["order_no", "product_code", "qty", "need_by", "reason", "location_code"],
            [["MO-503", "FG-01", "5", "2026-12-20", "SO-1001", "PLT-CKN"]],
        ),
        headers=admin,
    )
    lines = client.post(
        "/api/demand/import/production_order_line",
        files=_csv(
            "lines.csv",
            ["order_no", "item_code", "qty", "unit", "need_by"],
            [["MO-503", "RM-01", "2", "NOS", "2026-12-20"], ["MO-503", "RM-03", "3", "NOS", "2026-12-20"]],
        ),
        headers=admin,
    )

    # when the history is read
    assert lines.status_code == 200 and lines.json()["loaded"] == 2
    history = client.get("/api/demand/imports", headers=admin).json()

    # then the order's import shows the order and how many component lines it has
    orders = {o["order_no"]: o for i in history for o in i["orders"]}
    assert orders["MO-503"] == {
        "order_no": "MO-503",
        "product_code": "FG-01",
        "qty": "5.0000",
        "need_by": "2026-12-20",
        "status": "open",
        "lines": 2,
    }


def test_the_erp_administrator_may_import_and_a_requester_may_not(company: tuple[str, Session], db: Session) -> None:
    # given an administrator and a requester of the same company
    slug, _ = company
    admin = _headers(slug, "Admin")
    requester = _headers(slug, "Requester")
    files = _csv("orders.csv", ["order_no", "product_code", "qty", "need_by"], [["MO-504", "FG-01", "5", "2026-12-20"]])

    # when each asks for the screen's data and tries to load a file
    assert client.get("/api/demand/kinds", headers=admin).status_code == 200
    assert client.get("/api/demand/imports", headers=admin).status_code == 200
    assert client.post("/api/demand/import/production_order", files=files, headers=admin).status_code == 200
    assert client.get("/api/demand/kinds", headers=requester).status_code == 403
    assert client.get("/api/demand/imports", headers=requester).status_code == 403
    assert client.post("/api/demand/import/production_order", files=files, headers=requester).status_code == 403


def test_one_company_never_sees_another_s_imports(company: tuple[str, Session], db: Session) -> None:
    # given two companies, the second with its own administrator
    slug, _ = company
    other = "db" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    loaded = client.post(
        "/api/demand/import/production_order",
        files=_csv(
            "orders.csv", ["order_no", "product_code", "qty", "need_by"], [["MO-505", "FG-01", "5", "2026-12-20"]]
        ),
        headers=_headers(slug, "Admin"),
    ).json()

    # when each company reads its imports
    mine = client.get("/api/demand/imports", headers=_headers(slug, "Admin")).json()
    theirs = client.get("/api/demand/imports", headers=_headers(other, "Admin")).json()

    # then the first company has its import and the second has none of it
    assert loaded["loaded"] == 1
    assert [i["id"] for i in mine] == [loaded["import_id"]]
    assert theirs == []
