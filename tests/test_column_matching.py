"""An ERP upload either uses a safe match or waits for the uploader's selections."""

import csv
import io
import json
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.column_match import Column, aliases, propose
from p2p.main import app
from p2p.masters.importer import current_mapping
from p2p.masters.schema import BY_NAME
from p2p.platform import audit, company_state, routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
URL = "/api/demand/import/production_order"
EXACT = ["order_no", "product_code", "qty", "need_by"]
SYNONYMS = ["Production Order", "Material", "Order Qty", "Basic Finish Date"]
FUZZY = ["order_no", "product_code", "qty", "Need Bby"]


@pytest.fixture(scope="module")
def companies(control_db: str) -> Iterator[Callable[[], str]]:
    slugs = []

    def company() -> str:
        slug = "cm" + uuid.uuid4().hex[:8]
        assert tenants.create_tenant(slug, load_reference=False).ok
        slugs.append(slug)
        with Session(routing.engine_for(slug)) as db:
            db.execute(text("insert into location (code, name, is_stock_location) values ('QA', 'Assembly', true)"))
            db.execute(text("insert into item_category (code, name) values ('FG', 'Finished goods')"))
            db.execute(  # a production order needs a product marked Make
                text(
                    "insert into item (code, name, category_code, base_uom, purchase_uom, pack_size, moq, standard_price, "
                    "default_lead_days, active, stocked, make_or_buy) "
                    "values ('FG-01', 'Finished pump', 'FG', 'NOS', 'NOS', 1, 1, 100, 3, true, false, 'make')"
                )
            )
            db.commit()
            # demand files load only once the company is out of setup
            company_state.move(slug, "live", actor=audit.SYSTEM, reason="Test live demand imports", path="demo", db=db)
            db.commit()
        return slug

    yield company
    routing.clear_engine_cache()
    for slug in slugs:
        tenants.drop_tenant(slug)


@pytest.fixture(scope="module")
def company(companies: Callable[[], str]) -> str:
    return companies()


def _headers(slug: str, role: str = "Store") -> dict[str, str]:
    user_id = users.create_user(slug, f"test.{uuid.uuid4().hex[:8]}@erp.example", "correct horse battery", role, role)
    return {"Authorization": f"Bearer {create_access_token(user_id, slug, role)}"}


def _file(headers: list[str], row: list[object]) -> dict[str, tuple[str, bytes, str]]:
    handle = io.StringIO(newline="")
    csv.writer(handle).writerows([headers, row])
    return {"file": ("upload.csv", handle.getvalue().encode(), "text/csv")}


def _upload(
    headers: dict[str, str],
    columns: list[str],
    order: str,
    *,
    check: bool = False,
    chosen: dict[str, str] | None = None,
) -> dict[str, Any]:
    response = client.post(
        URL,
        headers=headers,
        params={"dry_run": check},
        files=_file(columns, [order, "FG-01", "5", "2026-12-22"][: len(columns)]),
        data={"columns": json.dumps(chosen)} if chosen is not None else None,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_exact_headers_load_unchanged(company: str) -> None:
    # Given our published columns.
    store = _headers(company)
    # When the file is uploaded.
    report = _upload(store, EXACT, "MATCH-EXACT")
    # Then the template loads directly with the original values.
    assert report["loaded"] == 1 and report["mapping_version"] == 0
    assert report["column_matching"]["status"] == "exact"
    with Session(routing.engine_for(company)) as db:
        row = db.execute(text("select product_code, qty from production_order where order_no = 'MATCH-EXACT'")).one()
        assert tuple(row) == ("FG-01", 5)


def test_synonyms_load_automatically_and_save_an_audited_mapping_version(company: str) -> None:
    store = _headers(company)
    with Session(routing.engine_for(company)) as db:
        previous, _ = current_mapping(db, "production_order")

    preview = _upload(store, SYNONYMS, "MATCH-HIGH", check=True)
    assert preview["loaded"] == 1 and preview["column_matching"]["status"] == "automatic"
    assert preview["mapping_version"] == 0
    report = _upload(store, SYNONYMS, "MATCH-HIGH")
    version = report["mapping_version"]
    assert report["loaded"] == 1 and version == previous + 1
    assert report["column_matching"]["status"] == "automatic"
    with Session(routing.engine_for(company)) as db:
        expected = dict(zip(EXACT, SYNONYMS, strict=True))
        assert current_mapping(db, "production_order") == (version, expected)
        after = db.scalar(
            text(
                "select after from audit_event where action = 'demand.mapping' and entity = 'erp_column_map' "
                "and entity_id = :id"
            ),
            {"id": f"production_order v{version}"},
        )
        assert after == expected

    again = _upload(store, SYNONYMS, "MATCH-HIGH")
    assert again["already_loaded"] == 1 and again["mapping_version"] == version
    assert again["column_matching"]["status"] == "saved"


def test_fuzzy_header_stops_until_confirmed_and_remembers_the_selections(company: str) -> None:
    store = _headers(company)
    with Session(routing.engine_for(company)) as db:
        previous, _ = current_mapping(db, "production_order")
    checked = _upload(store, FUZZY, "MATCH-FUZZY", check=True)
    stopped = _upload(store, FUZZY, "MATCH-FUZZY")
    assert stopped["import_id"] is None and stopped["loaded"] == 0
    assert stopped["column_matching"] == checked["column_matching"]
    assert stopped["column_matching"]["status"] == "confirmation_required"
    need_by = next(c for c in stopped["column_matching"]["columns"] if c["name"] == "need_by")
    assert (need_by["header"], need_by["confidence"]) == ("Need Bby", "Check")
    assert stopped["column_matching"]["samples"]["Need Bby"] == "2026-12-22"
    with Session(routing.engine_for(company)) as db:
        assert current_mapping(db, "production_order")[0] == previous
        assert db.scalar(text("select id from production_order where order_no = 'MATCH-FUZZY'")) is None

    chosen = dict(zip(EXACT, FUZZY, strict=True))
    loaded = _upload(store, FUZZY, "MATCH-FUZZY", chosen=chosen)
    assert loaded["loaded"] == 1 and loaded["mapping_version"] == previous + 1
    again = _upload(store, FUZZY, "MATCH-FUZZY")
    assert again["already_loaded"] == 1 and again["mapping_version"] == loaded["mapping_version"]


def test_missing_required_column_stops_with_the_reason(company: str) -> None:
    store = _headers(company)
    report = _upload(store, EXACT[:-1], "MATCH-MISSING")
    matching = report["column_matching"]
    assert report["loaded"] == 0 and report["import_id"] is None
    assert matching["status"] == "confirmation_required" and "Needed by" in matching["reason"]
    required = next(c for c in matching["columns"] if c["name"] == "need_by")
    assert required["required"] and required["confidence"] == "Missing"


def test_two_schema_columns_cannot_use_one_file_column() -> None:
    columns = [Column("item_code", "Item code", "text", True), Column("product_code", "Product code", "text", True)]
    matches = propose(columns, ["Material"], {"Material": ["FG-01"]}, aliases("production_order"))
    assert [match.header for match in matches].count("Material") == 1
    assert {match.confidence for match in matches} == {"Check", "Missing"}


def test_sample_types_break_fuzzy_ties_without_making_them_high_confidence() -> None:
    columns = [Column("due_date", "Due date", "date", True), Column("due_rate", "Due rate", "numeric", True)]
    matches = propose(columns, ["Due Gate", "Due Fate"], {"Due Gate": ["15.00"], "Due Fate": ["2026-12-22"]}, {})
    assert [(match.header, match.confidence) for match in matches] == [("Due Fate", "Check"), ("Due Gate", "Check")]


def test_duplicate_confirmation_is_refused_by_the_server(company: str) -> None:
    store = _headers(company)
    chosen = dict(zip(EXACT, FUZZY, strict=True))
    chosen["product_code"] = chosen["order_no"]
    response = client.post(
        URL,
        headers=store,
        files=_file(FUZZY, ["MATCH-DUP", "FG-01", "5", "2026-12-22"]),
        data={"columns": json.dumps(chosen)},
    )
    assert response.status_code == 422
    assert "same file column" in response.json()["detail"]


def test_saved_mappings_are_isolated_by_tenant(companies: Callable[[], str]) -> None:
    a, b = companies(), companies()
    store_a, store_b = _headers(a), _headers(b)
    chosen = dict(zip(EXACT, FUZZY, strict=True))
    assert _upload(store_a, FUZZY, "MATCH-TENANT", chosen=chosen)["mapping_version"] == 1
    stopped = _upload(store_b, FUZZY, "MATCH-TENANT")
    assert stopped["column_matching"]["status"] == "confirmation_required"
    assert stopped["mapping_version"] == 0
    with Session(routing.engine_for(b)) as db:
        assert current_mapping(db, "production_order") == (0, {})


def test_master_upload_keeps_a_separate_mapping_for_the_table(company: str) -> None:
    admin = _headers(company, "Admin")
    names = [column for column, _ in BY_NAME["location"].columns]
    with Session(routing.engine_for(company)) as db:
        row = db.execute(text("select * from location where code = 'QA'")).mappings().one()
        values = [row[column] for column in names]
    names[names.index("code")] = "Plant"
    values[names.index("Plant")] = "QB"  # a new place, so the file is not a replay and its mapping is saved
    response = client.post("/api/masters/imports/location", headers=admin, files=_file(names, values))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["loaded"] == 1 and body["mapping_version"] == 1
    assert body["column_matching"]["status"] == "automatic"
    with Session(routing.engine_for(company)) as db:
        assert current_mapping(db, "masters:location")[1]["code"] == "Plant"


def test_receipt_check_proposes_erp_headers_without_saving(company: str) -> None:
    store = _headers(company)
    response = client.post(
        "/api/demand/receipts",
        headers=store,
        params={"dry_run": True},
        files=_file(
            [
                "Material Document",
                "Material Document Item",
                "Purchase Order",
                "Purchase Order Item",
                "Posting Date",
                "Quantity Received",
            ],
            ["GR-EXAMPLE", "10", "PO-EXAMPLE", "1", "2026-11-06", "2"],
        ),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["column_matching"]["status"] == "automatic"
    assert body["mapping_version"] == 0
    assert "PO-EXAMPLE" in body["rejected"][0]["reason"]
    with Session(routing.engine_for(company)) as db:
        assert current_mapping(db, "goods_receipt") == (0, {})
