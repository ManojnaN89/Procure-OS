"""The ERP demand screen's API: the uploaded file's name is kept and returned, a check writes nothing, a load records the
    order and the component line count the history shows, planners and the store may import, and one
company never sees another's imports."""

import csv
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.masters.bom_import import import_bom
from p2p.masters.importer import import_masters
from p2p.platform import audit, company_state, demo, routing, tenants, users
from p2p.platform.tokens import create_access_token

ROOT = Path(__file__).resolve().parents[1]
DEMAND_TABLES = (
    *("demand_change_case", "demand_change"),
    *(
        "material_request_buy",
        "stock_check",
        "material_request_line",
        "material_request",
    ),
    *(
        "material_requirement",
        "production_order",
        "product_demand",
        "joiner_kit",
        "demand_import",
        "erp_column_map",
    ),
)
client = TestClient(app)


@pytest.fixture(scope="module")
def dataset(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("review_apex")
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(ROOT / "datagen/generator/company_profile.py"),
            "apex",
            "--out",
            str(folder),
        ],
        check=True,
        cwd=ROOT,
    )
    return folder


@pytest.fixture(scope="module")
def company(control_db: str, dataset: Path) -> Iterator[tuple[str, Session]]:
    """An Apex company with its masters, and no demand loaded."""
    slug = "da" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    db = Session(routing.engine_for(slug))
    assert import_masters(db, dataset).rejected == []
    company_state.move(
        slug,
        "live",
        actor=audit.SYSTEM,
        reason="Test live demand imports",
        path="demo",
        db=db,
    )
    db.commit()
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


def _csv(
    name: str, header: list[str], rows: list[list[str]]
) -> dict[str, tuple[str, bytes, str]]:
    path = Path(name)
    body = "\n".join(",".join(r) for r in [header, *rows]) + "\n"
    return {"file": (path.name, body.encode(), "text/csv")}


def _headers(slug: str, role: str) -> dict[str, str]:
    uid = users.create_user(
        slug,
        f"u{uuid.uuid4().hex[:6]}@erp.example",
        "correct horse battery",
        "Person",
        role,
    )
    return {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


def test_the_uploaded_file_s_name_is_kept_and_returned(
    company: tuple[str, Session], db: Session
) -> None:
    # given the ERP administrator's own file name for its production orders
    slug, _ = company
    admin = _headers(slug, "Store")
    files = _csv(
        "acme-orders.csv",
        ["order_no", "product_code", "qty", "need_by"],
        [["MO-501", "FG-01", "5", "2026-12-20"]],
    )

    # when it is loaded
    resp = client.post(
        "/api/demand/import/production_order", files=files, headers=admin
    )

    # then the answer names the file the person uploaded, and the import is on record under it
    assert resp.status_code == 200
    body = resp.json()
    assert body["file_name"] == "acme-orders.csv"
    source = db.execute(
        text("select source from demand_import where id = :i"), {"i": body["import_id"]}
    ).scalar_one()
    assert source == "acme-orders.csv"
    assert [
        i["source"] for i in client.get("/api/demand/imports", headers=admin).json()
    ] == ["acme-orders.csv"]


def test_the_import_result_keeps_row_reasons_and_links_to_the_production_order(
    company: tuple[str, Session], db: Session
) -> None:
    # Given an order already loaded and a new file with an unchanged, a valid new and an invalid row.
    slug, _ = company
    store = _headers(slug, "Store")
    path = "/api/demand/import/production_order"
    columns = ["order_no", "product_code", "qty", "need_by"]
    old = ["MO-REVIEW-1", "FG-01", "5", "2026-12-20"]
    assert (
        client.post(
            path, headers=store, files=_csv("first.csv", columns, [old])
        ).status_code
        == 200
    )
    files = _csv(
        "second.csv",
        columns,
        [
            old,
            ["MO-REVIEW-2", "FG-01", "6", "2026-12-20"],
            ["MO-REVIEW-3", "FG-01", "0", "2026-12-20"],
        ],
    )

    # When the file is loaded and its history opened.
    upload = client.post(path, headers=store, files=files)
    assert upload.status_code == 200, upload.text
    result = upload.json()
    detail_path = f"/api/demand/imports/{result['import_id']}"
    detail = client.get(detail_path, headers=store).json()
    history = client.get(
        "/api/demand/imports", headers=store, params={"import_id": result["import_id"]}
    ).json()

    # Then the new order and both reasons remain visible in history under the original upload.
    assert detail == result["documents"]
    assert detail["production_orders"] == ["MO-REVIEW-2"]
    (saved,) = history
    file_result = saved["files"]["production_order"]
    assert (
        file_result["loaded"],
        file_result["already_loaded"],
        file_result["rejected"],
    ) == (1, 1, 1)
    assert file_result["skipped_rows"] == [
        {"line": 2, "reason": "Already loaded and unchanged."}
    ]
    assert file_result["rejected_rows"] == [
        {"line": 4, "reason": "Quantity must be more than zero."}
    ]
    assert (
        client.get(detail_path, headers=_headers(slug, "Requester")).status_code == 403
    )


def test_a_goods_receipt_file_is_not_loaded_as_demand(
    company: tuple[str, Session], db: Session
) -> None:
    # given the receipt template the ERP screen also lists
    slug, _ = company
    admin = _headers(slug, "Store")

    # the template downloads from here, but the file itself is loaded by the receipt import, never as demand
    assert (
        client.get("/api/demand/templates/goods_receipt", headers=admin).status_code
        == 200
    )
    resp = client.post(
        "/api/demand/import/goods_receipt",
        files=_csv(
            "receipts.csv",
            ["order_no", "product_code", "qty"],
            [["GRN-1", "RM-01", "1"]],
        ),
        headers=admin,
    )
    assert resp.status_code == 404 and "receipt import" in resp.json()["detail"]
    assert _count(db, "demand_import") == 0


def test_a_check_lists_a_bad_row_and_writes_nothing(
    company: tuple[str, Session], db: Session
) -> None:
    # given a file with one row that cannot be loaded
    slug, _ = company
    files = _csv(
        "bad-orders.csv",
        ["order_no", "product_code", "qty", "need_by"],
        [["MO-502", "FG-01", "0", "2026-12-20"]],
    )

    # when it is checked rather than loaded
    resp = client.post(
        "/api/demand/import/production_order?dry_run=true",
        files=files,
        headers=_headers(slug, "Store"),
    )

    # then the row comes back with its line and reason, and nothing is written
    assert resp.status_code == 200
    body = resp.json()
    assert body["dry_run"] is True and body["import_id"] is None
    assert body["rejected"] == [
        {"line": 2, "reason": "Quantity must be more than zero."}
    ]
    for table in (
        "demand_import",
        "production_order",
        "material_requirement",
        "material_request",
    ):
        assert _count(db, table) == 0, table


def test_a_load_records_the_order_with_its_component_lines(
    company: tuple[str, Session], db: Session
) -> None:
    # given the ERP's order and then its component lines
    slug, _ = company
    admin = _headers(slug, "Store")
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
            [
                ["MO-503", "RM-01", "2", "NOS", "2026-12-20"],
                ["MO-503", "RM-03", "3", "NOS", "2026-12-20"],
            ],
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
    assert lines.json()["documents"]["production_orders"] == ["MO-503"]
    assert lines.json()["documents"]["materials"]

    # Each component has its own progress on the plan record after the upload.
    detail = client.get("/api/trace/plan", headers=admin, params={"plan_no": "MO-503"})
    assert detail.status_code == 200, detail.text
    (plan,) = detail.json()["lines"]
    assert {row["item_code"] for row in plan["components"]} == {"RM-01", "RM-03"}
    assert all(row["stage"] and row["no"] for row in plan["components"])


@pytest.mark.parametrize(
    ("role", "status"),
    [("Store", 200), ("Planner", 200), ("Admin", 403), ("Requester", 403)],
)
def test_only_production_planning_and_the_store_may_load_erp_demand(
    company: tuple[str, Session], db: Session, role: str, status: int
) -> None:
    # given the signed-in person's role and a valid production order file
    slug, _ = company
    headers = _headers(slug, role)
    files = _csv(
        "orders.csv",
        ["order_no", "product_code", "qty", "need_by"],
        [["MO-504", "FG-01", "5", "2026-12-20"]],
    )

    # when they open the import form and load a file, then only the business roles may proceed
    assert client.get("/api/demand/kinds", headers=headers).status_code == status
    assert client.get("/api/demand/imports", headers=headers).status_code == status
    assert (
        client.post(
            "/api/demand/import/production_order", files=files, headers=headers
        ).status_code
        == status
    )
    assert _count(db, "demand_import") == int(status == 200)


def test_an_erp_plan_refuses_fractional_counts_and_keeps_fractional_weights(
    company: tuple[str, Session], db: Session
) -> None:
    # Given one counted item and one item measured by weight
    slug, _ = company
    planner = _headers(slug, "Planner")
    path = "/api/demand/import/mrp_result"
    files = _csv(
        "counted.csv",
        ["plan_no", "line_no", "item_code", "qty", "unit", "need_by", "basis"],
        [
            ["PLAN-COUNT", "1", "RM-01", "12.0001", "NOS", "2026-12-20", "net"],
            ["PLAN-COUNT", "2", "RM-08", "12.0001", "KGS", "2026-12-20", "net"],
        ],
    )

    # When the planner loads the plan and then loads the same file again
    loaded = client.post(path, headers=planner, files=files)
    again = client.post(path, headers=planner, files=files)
    assert loaded.status_code == 200 and loaded.json()["loaded"] == 1
    assert loaded.json()["rejected"] == [
        {"line": 2, "reason": "Quantity must be a whole number in NOS."}
    ]
    assert again.status_code == 200 and again.json()["already_loaded"] == 1

    # Then the stored requirements keep the source number and the requests buy in the proper unit
    rows = db.execute(
        text(
            "select q.item_code, q.qty, l.need_qty from material_requirement q "
            "join material_request_line l on l.requirement_id = q.id order by q.item_code"
        )
    ).all()
    assert rows == [("RM-08", Decimal("12.0001"), Decimal("12.0001"))]


def test_setup_demand_checks_inputs_without_loading(
    company: tuple[str, Session], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    slug, _ = company
    planner = _headers(slug, "Planner")
    monkeypatch.setattr(company_state, "state_of", lambda slug: "setup")
    now = business_today()
    soon = (now + timedelta(days=3)).isoformat()
    files = _csv(
        "setup-orders.csv",
        ["order_no", "product_code", "qty", "need_by"],
        [
            ["SET-1", "FG-01", "2.5", soon],
            ["SET-2", "FG-01", "999999999", soon],
            ["SET-3", "RM-01", "2", soon],
            ["SET-4", "FG-01", "2", (now - timedelta(days=30)).isoformat()],
            ["SET-5", "FG-01", "2", (now - timedelta(days=1)).isoformat()],
        ],
    )
    url = "/api/demand/import/production_order"
    check = client.post(url, params={"dry_run": True}, headers=planner, files=files)
    assert check.status_code == 200, check.text
    assert [row["line"] for row in check.json()["rejected"]] == [2, 3, 4, 5]
    assert check.json()["loaded"] == 1 and "has passed" in check.json()["warnings"][0]
    load = client.post(url, headers=planner, files=files)
    assert load.status_code == 409 and "during setup" in load.json()["detail"]
    assert _count(db, "production_order") == 0


def test_the_erp_requisition_file_loads_once_and_routes_purchases_by_value(
    company: tuple[str, Session], db: Session
) -> None:
    # Given a plant with an active approver, Autopilot, and no usable stock of these parts.
    slug, _ = company
    demo.configure(db, demo.company("apex"), slug)
    store = _headers(slug, "Store")
    head_email, head_name = db.execute(
        text("select email, name from org_user where code = 'U07'")
    ).one()
    users.create_user(slug, head_email, "synthetic password", head_name, "Approver")
    db.execute(
        text("update autopilot_policy_version set enabled = true where revision = 1")
    )
    db.execute(
        text("update stock_opening set qty = 0 where item_code in ('RM-01', 'RM-07')")
    )
    db.commit()
    files = _csv(
        "ERP-PR-9001_9002_purchase_requisitions.csv",
        [
            "pr_no",
            "line_no",
            "item_code",
            "qty",
            "unit",
            "need_by",
            "location_code",
            "department_code",
            "basis",
            "status",
        ],
        [
            [
                "PR-9001",
                "10",
                "RM-07",
                "40",
                "NOS",
                "2027-01-15",
                "PLT-CKN",
                "PRD",
                "gross",
                "",
            ],
            [
                "PR-9002",
                "10",
                "RM-01",
                "100",
                "NOS",
                "2027-01-20",
                "PLT-CKN",
                "PRD",
                "gross",
                "",
            ],
        ],
    )

    # When the person uses the wrong kind, then checks and loads under the kind offered by the wizard.
    assert any(
        k["kind"] == "erp_pr"
        for k in client.get("/api/demand/kinds", headers=store).json()
    )
    wrong = client.post(
        "/api/demand/import/production_order?dry_run=true", files=files, headers=store
    )
    assert (
        wrong.status_code == 422
        and "looks like an ERP purchase requisitions file" in wrong.json()["detail"]
    )
    check = client.post(
        "/api/demand/import/erp_pr?dry_run=true", files=files, headers=store
    )
    assert (
        check.status_code == 200
        and check.json()["loaded"] == 2
        and _count(db, "demand_import") == 0
    )
    load = client.post("/api/demand/import/erp_pr", files=files, headers=store)
    assert load.status_code == 200, load.text

    # Then both ERP lines are recorded, the small purchase goes on, and the larger one goes to the plant head.
    loaded = load.json()
    assert loaded["import_id"] and loaded["loaded"] == 2 and loaded["rejected"] == []
    assert _count(db, "material_requirement") == 2
    requests = {r["source_ref"]: r for r in loaded["documents"]["requests"]}
    assert requests["PR-9001"]["status"] == "approved"
    assert (
        requests["PR-9002"]["status"] == "submitted"
        and requests["PR-9002"]["owner"] == head_name
    )
    amounts = dict(db.execute(text("select no, total_value from request")).all())
    assert [amounts[requests[pr]["no"]] for pr in ("PR-9001", "PR-9002")] == [
        Decimal("3800"),
        Decimal("65000"),
    ]
    repeat = client.post("/api/demand/import/erp_pr", files=files, headers=store)
    assert repeat.status_code == 200 and repeat.json()["already_loaded"] == 2
    assert _count(db, "material_requirement") == 2


def test_mrp_plans_mo_3_after_the_erp_order_is_loaded(
    company: tuple[str, Session], db: Session, dataset: Path
) -> None:
    # Given the made products and versioned bills supplied by the fresh Apex dataset
    slug, _ = company
    with (dataset / "erp" / "bom.csv").open(encoding="utf-8-sig", newline="") as handle:
        bills = import_bom(db, audit.SYSTEM, list(csv.DictReader(handle)))
    assert all(status != "rejected" for _, status, _ in bills.rows)
    planner = _headers(slug, "Planner")

    # When the planner loads production order MO-3 and runs MRP for it
    loaded = client.post(
        "/api/demand/import/production_order",
        headers=planner,
        files=_csv(
            "MO-3_production_order.csv",
            ["order_no", "product_code", "qty", "need_by", "location_code"],
            [["MO-3", "FG-01", "20", "2027-01-20", "PLT-CKN"]],
        ),
    )
    assert loaded.status_code == 200 and loaded.json()["loaded"] == 1
    result = client.post("/api/mrp/run", headers=planner, json={"plan": "MO-3"})

    # Then the run plans the pump as Make and explodes its own components.
    assert result.status_code == 200, result.text
    lines = {line["item_code"]: line for line in result.json()["lines"]}
    assert lines["FG-01"]["make_or_buy"] == "make"
    assert Decimal(lines["FG-01"]["gross"]) == 20
    assert Decimal(lines["RM-06"]["gross"]) == 40


def test_one_company_never_sees_another_s_imports(
    company: tuple[str, Session], db: Session
) -> None:
    # given two companies, the second with its own administrator
    slug, _ = company
    other = "db" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    loaded = client.post(
        "/api/demand/import/production_order",
        files=_csv(
            "orders.csv",
            ["order_no", "product_code", "qty", "need_by"],
            [["MO-505", "FG-01", "5", "2026-12-20"]],
        ),
        headers=_headers(slug, "Store"),
    ).json()

    # when each company reads its imports
    mine = client.get("/api/demand/imports", headers=_headers(slug, "Store")).json()
    theirs = client.get("/api/demand/imports", headers=_headers(other, "Store")).json()

    # then the first company has its import and the second has none of it
    assert loaded["loaded"] == 1
    assert [i["id"] for i in mine] == [loaded["import_id"]]
    assert theirs == []
