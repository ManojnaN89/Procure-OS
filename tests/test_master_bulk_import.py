"""An administrator can check a mixed delivery of files and load the master files by dependency."""

import csv
import io
import json
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.masters.importer import current_mapping
from p2p.masters.schema import BY_NAME
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
URL = "/api/masters/imports/bulk"
Upload = tuple[str, tuple[str, bytes, str]]
Company = tuple[str, dict[str, str]]


@pytest.fixture(scope="module")
def companies(control_db: str) -> Iterator[Callable[[], Company]]:
    slugs = []

    def company() -> Company:
        slug = "bulk" + uuid.uuid4().hex[:8]
        assert tenants.create_tenant(slug, load_reference=False).ok
        slugs.append(slug)
        admin = users.create_user(
            slug,
            f"{slug}@erp.example",
            "correct horse battery",
            "Import admin",
            "Admin",
        )
        return slug, {"Authorization": f"Bearer {create_access_token(admin, slug, 'Admin')}"}

    yield company
    routing.clear_engine_cache()
    for slug in slugs:
        tenants.drop_tenant(slug)


@pytest.fixture(scope="module")
def company(companies: Callable[[], Company]) -> Company:
    return companies()


def _csv(name: str, headers: list[str], *rows: list[str]) -> Upload:
    buffer = io.StringIO(newline="")
    csv.writer(buffer).writerows([headers, *rows])
    return "files", (name, buffer.getvalue().encode(), "text/csv")


def _location(code: str, region: str) -> Upload:
    headers = [column for column, _ in BY_NAME["location"].columns]
    fields = {
        "code": code,
        "name": "Test plant",
        "type": "plant",
        "is_stock_location": "true",
        "region_code": region,
    }
    return _csv(
        "client/master/location.csv",
        headers,
        [fields.get(column, "") for column in headers],
    )


def _batch(
    company: Company,
    *uploads: Upload,
    check: bool = True,
    selections: dict[int, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    response = client.post(
        URL,
        headers=company[1],
        params={"dry_run": check},
        files=list(uploads),
        data={"selections": json.dumps(selections)} if selections is not None else None,
    )
    assert response.status_code == 200, response.text
    return response.json()["files"]


def test_separate_setup_files_seed_bank_history_and_standard_prices(
    companies: Callable[[], Company],
) -> None:
    company = companies()
    _batch(
        company,
        _csv(
            "supplier.csv",
            ["code", "legal_name", "status"],
            ["SETUP-S1", "Example Seller", "draft"],
        ),
        _csv(
            "item.csv",
            ["code", "name", "base_uom"],
            ["SETUP-I1", "Example Item", "NOS"],
        ),
        check=False,
    )
    bank = _csv(
        "supplier_bank_account.csv",
        ["supplier_code", "account_no", "ifsc", "verified"],
        ["SETUP-S1", "000000050005", "DEMO0000001", "true"],
    )
    history = _csv(
        "supplier_status_history.csv",
        ["supplier_code", "at", "to_status"],
        ["SETUP-S1", "2026-11-01T09:00:00+05:30", "draft"],
    )
    prices = _csv(
        "item_standard_price.csv",
        ["item_code", "price", "version", "effective_from"],
        ["SETUP-I1", "21.50", "1", "2026-11-01"],
    )

    assert [row["added"] for row in _batch(company, bank, history, prices)] == [1, 1, 1]
    assert [row["added"] for row in _batch(company, bank, history, prices, check=False)] == [1, 1, 1]
    assert [row["already_loaded"] for row in _batch(company, bank, history, prices)] == [1, 1, 1]
    with Session(routing.engine_for(company[0])) as db:
        assert db.scalar(text("select verified from supplier_bank_account where supplier_code = 'SETUP-S1'")) is False
        assert db.scalar(text("select count(*) from supplier_status_history where supplier_code = 'SETUP-S1'")) == 1
        assert db.scalar(text("select version from item_standard_price where item_code = 'SETUP-I1'")) == 1


def test_item_and_stock_checks_report_rows_in_file_order(company: Company) -> None:
    today = business_today()
    _batch(
        company,
        _csv(
            "item.csv",
            ["code", "name", "base_uom"],
            ["CHECK-NOS", "Counted item", "NOS"],
        ),
        _location("CHECK-PLANT", ""),
        check=False,
    )
    items = _csv(
        "item.csv",
        ["code", "name", "base_uom", "kind", "moq", "standard_price", "gst_rate_after"],
        ["BAD-UNIT", "Bad unit", "XYZ", "goods", "1", "25", "18"],
        ["BAD-MOQ", "Bad MOQ", "NOS", "goods", "2.5", "25", "18"],
        ["BAD-GST", "Bad GST", "NOS", "goods", "1", "25", "99"],
        ["BAD-KIND", "Bad kind", "NOS", "banana", "1", "25", "18"],
        ["BAD-SIGN", "Bad price", "NOS", "goods", "1", "-25", "18"],
        ["BAD-MOQ-SIGN", "Bad MOQ", "NOS", "goods", "-1", "25", "18"],
        ["X" * 304, "Bad code", "NOS", "goods", "1", "25", "18"],
    )
    stock = _csv(
        "stock_opening.csv",
        ["item_code", "location_code", "qty", "as_of"],
        ["CHECK-NOS", "CHECK-PLANT", "2.5", today.isoformat()],
        ["CHECK-NOS", "CHECK-PLANT", "2", (today + timedelta(days=1)).isoformat()],
    )
    item_result, stock_result = _batch(company, items, stock)
    assert [row["line"] for row in item_result["rejected"]] == list(range(2, 9))
    assert "unit master" in item_result["rejected"][0]["reason"]
    assert "MOQ must be a whole number" in item_result["rejected"][1]["reason"]
    assert "GST rate" in item_result["rejected"][2]["reason"]
    assert "must be Goods or Service" in item_result["rejected"][3]["reason"]
    assert "Standard price must be zero or more" in item_result["rejected"][4]["reason"]
    assert "MOQ must be zero or more" in item_result["rejected"][5]["reason"]
    assert "at most 64 characters" in item_result["rejected"][6]["reason"]
    assert [row["line"] for row in stock_result["rejected"]] == [2, 3]
    assert "whole number in NOS" in stock_result["rejected"][0]["reason"]
    assert "As-of date cannot be after" in stock_result["rejected"][1]["reason"]


def test_bom_preview_and_load_refuse_the_same_buy_item_loops_and_unit(
    company: Company,
) -> None:
    _batch(
        company,
        _csv(
            "item.csv",
            ["code", "name", "base_uom"],
            ["BOM-BUY-A", "Bought A", "NOS"],
            ["BOM-BUY-B", "Bought B", "KGS"],
        ),
        check=False,
    )
    bill = _csv(
        "bom.csv",
        [
            "parent_item_code",
            "version",
            "effective_from",
            "line_no",
            "component_item_code",
            "qty_per",
            "uom",
        ],
        ["BOM-BUY-A", "1", "2026-11-01", "1", "BOM-BUY-A", "1", "NOS"],
        ["BOM-BUY-A", "1", "2026-11-01", "2", "BOM-BUY-B", "1", "SET"],
        ["BOM-BUY-A", "1", "2026-11-01", "3", "BOM-BUY-B", "1", "KGS"],
        ["BOM-BUY-B", "1", "2026-11-01", "1", "BOM-BUY-A", "1", "NOS"],
    )
    checked = _batch(company, bill)[0]
    loaded = _batch(company, bill, check=False)[0]
    assert checked["rejected"] == loaded["rejected"]
    assert [entry["line"] for entry in loaded["rejected"]] == [2, 3, 4, 5]
    assert loaded["loaded"] == 0 and "uses KGS" in loaded["rejected"][1]["reason"]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "is empty"),
        (b"code,name,base_uom\n", "has no data rows"),
        (
            b"code,legal_name,pan,gstin,state_code,msme_category\nBAD,Example,,,,\n",
            "looks like a Suppliers file",
        ),
    ],
)
def test_single_upload_names_empty_or_wrong_files(company: Company, data: bytes, message: str) -> None:
    response = client.post(
        "/api/masters/imports/item?dry_run=true",
        headers=company[1],
        files={"file": ("client-sheet.csv", data, "text/csv")},
    )
    assert response.status_code == 422
    assert "client-sheet.csv" in response.json()["detail"] and message in response.json()["detail"]


def test_folder_with_files_in_random_order_loads_in_dependency_order(
    company: Company,
) -> None:
    # Given a location that refers to a new region appearing later in the folder's upload order.
    uploads = [
        _location("BULK-LOC", "BULK-REG"),
        _csv("client/master/Regions.csv", ["code", "name"], ["BULK-REG", "West"]),
    ]
    # When the folder is checked and then loaded.
    checked = _batch(company, *uploads)
    assert [f["kind"] for f in checked] == ["region", "location"]
    assert [f["status"] for f in checked] == ["ready", "ready"]
    assert checked[1]["depends_on"] == ["region"] and checked[1]["rows"] == 1
    assert checked[1]["load_after"] == [checked[0]["name"]]
    assert [(f["added"], f["changed"], f["already_loaded"]) for f in checked] == [
        (1, 0, 0),
        (1, 0, 0),
    ]
    with Session(routing.engine_for(company[0])) as db:
        assert db.scalar(text("select name from region where code = 'BULK-REG'")) is None
        assert (
            db.scalar(
                text("select 1 from audit_event where entity_id = :file"),
                {"file": checked[0]["name"]},
            )
            is None
        )
    with Session(routing.engine_for(company[0])) as db:
        before = db.scalar(text("select coalesce(max(id), 0) from audit_event"))  # other tests loaded location.csv too
    loaded = _batch(company, *uploads, check=False)
    # Then both files and their audits land in the order the location needs.
    assert [f["added"] for f in loaded] == [1, 1]
    with Session(routing.engine_for(company[0])) as db:
        assert db.scalar(text("select region_code from location where code = 'BULK-LOC'")) == "BULK-REG"
        events = db.scalars(
            text("""
            select entity_id from audit_event where action = 'masters.import' and id > :before and entity_id in (:parent, :child)
            order by id
        """),
            {"before": before, "parent": loaded[0]["name"], "child": loaded[1]["name"]},
        ).all()
        assert events == [f["name"] for f in loaded]


def test_folder_counts_new_changed_and_unchanged_and_replay_has_no_writes(
    company: Company,
) -> None:
    # Given two loaded regions and another delivery with a new row and an edit to just one of them.
    headers = ["code", "name"]
    original = _csv("region.csv", headers, ["REPLAY-A", "North"], ["REPLAY-B", "South"])
    update = _csv(
        "region.csv",
        headers,
        ["REPLAY-A", "North"],
        ["REPLAY-B", "East"],
        ["REPLAY-C", "West"],
    )
    bank = _csv(
        "bank.csv",
        ["code", "name", "ifsc_prefix"],
        ["REPLAY-BANK", "Example Bank", "DEMO"],
    )
    _batch(company, original, bank, check=False)
    # When the new delivery is checked and loaded.
    for check in (True, False):
        results = {f["kind"]: f for f in _batch(company, update, bank, check=check)}
        region, bank_result = results["region"], results["bank"]
        assert (region["added"], region["changed"], region["already_loaded"]) == (
            1,
            1,
            1,
        )
        assert (
            bank_result["added"],
            bank_result["changed"],
            bank_result["already_loaded"],
        ) == (0, 0, 1)
    # Then checking and loading it again report only unchanged rows and add no audit events.
    with Session(routing.engine_for(company[0])) as db:
        before = db.scalar(text("select count(*) from audit_event"))
    for check in (True, False):
        results = {f["kind"]: f for f in _batch(company, update, bank, check=check)}
        assert {kind: f["already_loaded"] for kind, f in results.items()} == {
            "region": 3,
            "bank": 1,
        }
        assert all(not (f["added"] or f["changed"]) for f in results.values())
    with Session(routing.engine_for(company[0])) as db:
        assert db.scalar(text("select count(*) from audit_event")) == before
        assert db.scalar(text("select name from region where code = 'REPLAY-B'")) == "East"


def test_single_file_replay_does_not_write_a_mapping_or_audit(
    companies: Callable[[], Company],
) -> None:
    # Given a region file loaded with a confirmed mapping.
    company = companies()
    _, upload = _csv("region.csv", ["Territory identifier", "name"], ["SINGLE-REG", "North"])
    url = "/api/masters/imports/region"
    columns = {"columns": json.dumps({"code": "Territory identifier", "name": "name"})}
    loaded = client.post(url, headers=company[1], files={"file": upload}, data=columns)
    assert loaded.status_code == 200 and loaded.json()["mapping_version"] == 1
    with Session(routing.engine_for(company[0])) as db:
        before = db.scalar(text("select count(*) from audit_event"))
    # When the same file is checked and loaded again with that mapping.
    checked = client.post(url, headers=company[1], files={"file": upload}, params={"dry_run": True})
    replayed = client.post(url, headers=company[1], files={"file": upload}, data=columns)
    # Then both responses report the row as unchanged and no writes occur.
    for response in (checked, replayed):
        assert response.status_code == 200, response.text
        data = response.json()
        assert (data["added"], data["changed"], data["already_loaded"]) == (0, 0, 1)
        assert data["mapping_version"] == 1
    with Session(routing.engine_for(company[0])) as db:
        assert current_mapping(db, "masters:region")[0] == 1
        assert db.scalar(text("select count(*) from audit_event")) == before


def test_bom_check_and_load_count_an_edit_and_an_unchanged_line(
    company: Company,
) -> None:
    # Given a bill of materials with two existing lines.
    with Session(routing.engine_for(company[0])) as db:
        db.execute(text("insert into item (code, name) values ('BULK-BOM', 'Assembly'), ('BULK-PART', 'Component')"))
        db.commit()
    headers = [
        "parent_item_code",
        "version",
        "effective_from",
        "line_no",
        "component_item_code",
        "qty_per",
    ]
    first = ["BULK-BOM", "1", "2026-12-02", "1", "BULK-PART", "3"]
    second = ["BULK-BOM", "1", "2026-12-02", "2", "BULK-PART", "4"]
    original = _csv("bom.csv", headers, first, second)
    (loaded,) = _batch(company, original, check=False)
    assert loaded["added"] == 2
    update = _csv("bom.csv", headers, [*first[:-1], "5"], second)
    # When one line changes, Check and Load both count the other line as unchanged.
    for check in (True, False):
        (result,) = _batch(company, update, check=check)
        assert (result["added"], result["changed"], result["already_loaded"]) == (
            0,
            1,
            1,
        )
    # Then replaying the same bill leaves both lines and the audit log alone.
    with Session(routing.engine_for(company[0])) as db:
        before = db.scalar(text("select count(*) from audit_event"))
    (replayed,) = _batch(company, update, check=False)
    assert (replayed["added"], replayed["changed"], replayed["already_loaded"]) == (
        0,
        0,
        2,
    )
    with Session(routing.engine_for(company[0])) as db:
        assert db.scalar(text("select count(*) from audit_event")) == before


def test_detection_by_headers_when_the_file_name_is_unknown(company: Company) -> None:
    # Given a client's bank list with an unrecognised name and the exact headers.
    upload = _csv(
        "export-december.csv",
        ["code", "name", "ifsc_prefix"],
        ["BULK-BNK", "Example Bank", "DEMO"],
    )
    # When the file is checked.
    (plan,) = _batch(company, upload)
    # Then the bank is identified and the file is ready.
    assert plan["kind"] == "bank" and plan["status"] == "ready"
    assert plan["rows"] == 1 and plan["column_matching"]["status"] == "exact"


@pytest.mark.parametrize("name", ["production_orders.csv", "planning-export.csv"])
def test_demand_file_in_the_folder_is_reported_and_not_loaded(company: Company, name: str) -> None:
    # Given a folder containing a demand file and a master file.
    demand = _csv(
        name,
        ["order_no", "product_code", "qty", "need_by"],
        ["BULK-DEMAND", "ITEM-X", "4", "2026-12-22"],
    )
    bank = _csv(
        "bank.csv",
        ["code", "name", "ifsc_prefix"],
        ["DEMAND-BANK", "Example Bank", "DEMO"],
    )
    # When the folder is loaded.
    master, other = _batch(company, demand, bank, check=False)
    # Then the master loads and the demand file points to Demand Imports.
    assert master["loaded"] == 1 and other["loaded"] == 0
    assert other["status"] == "other" and other["rows"] == 1
    assert "Demand Imports" in other["reason"]
    with Session(routing.engine_for(company[0])) as db:
        assert db.scalar(text("select 1 from production_order where order_no = 'BULK-DEMAND'")) is None


@pytest.mark.parametrize(
    "unsafe_name",
    ["../../escaped.csv", "/outside.csv", r"C:\outside.csv", r"nested\..\outside.xlsx"],
)
def test_zip_with_a_path_outside_the_archive_is_refused(company: Company, unsafe_name: str) -> None:
    # Given a ZIP with a valid master and a member whose path is unsafe.
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("master/region.csv", "code,name\nZIP-REG,Synthetic region\n")
        archive.writestr(unsafe_name, "code,name\n")
    # When it is sent for loading.
    response = client.post(
        URL,
        headers=company[1],
        params={"dry_run": False},
        files={"files": ("client.zip", buffer.getvalue(), "application/zip")},
    )
    # Then the entire ZIP is refused before any file can load.
    assert response.status_code == 422 and "outside the archive" in response.json()["detail"]
    with Session(routing.engine_for(company[0])) as db:
        assert db.scalar(text("select 1 from region where code = 'ZIP-REG'")) is None


def test_zip_with_nested_csv_and_excel_files_can_be_checked(company: Company) -> None:
    # Given a ZIP with a CSV and an Excel workbook in different nested folders.
    workbook = Workbook()
    workbook.active.append(["code", "name", "ifsc_prefix"])
    workbook.active.append(["ZIP-BANK", "Example Bank", "DEMO"])
    sheet = io.BytesIO()
    workbook.save(sheet)
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("client/banks.xlsx", sheet.getvalue())
        archive.writestr("client/master/region.csv", "code,name\nZIP-REG,Synthetic region\n")
    # When the archive is checked.
    checked = _batch(company, ("files", ("delivery.zip", buffer.getvalue(), "application/zip")))
    # Then both formats are matched as master files and retain their relative paths.
    assert [(f["name"], f["kind"], f["rows"]) for f in checked] == [
        ("client/banks.xlsx", "bank", 1),
        ("client/master/region.csv", "region", 1),
    ]


def _region_zip(code: str, name: str, location: Upload) -> Upload:
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("master/region.xlsx", b"An Excel copy the importer should never open.")
        archive.writestr("README.md", "Synthetic training files")
        archive.writestr(location[1][0], location[1][1])
        archive.writestr(
            "master/region.csv",
            _csv("region.csv", ["code", "name"], [code, name])[1][1],
        )
    return "files", ("delivery.zip", buffer.getvalue(), "application/zip")


def test_zip_twins_and_readme_are_not_loaded_and_only_a_real_failure_skips_the_child(
    companies: Callable[[], Company],
) -> None:
    # Given a new region with its required name blank, a location, an Excel twin and a README.
    company = companies()
    bundle = _region_zip("ZIP-FAIL", "", _location("ZIP-CHILD", "ZIP-FAIL"))
    # When the same archive is checked and loaded.
    checked = _batch(company, bundle)
    loaded = _batch(company, bundle, check=False)
    # Then Check lists the CSV as the dependency and the actual load failure names that same file.
    assert [f["status"] for f in checked] == [
        "ready",
        "ready",
        "not_loaded",
        "not_loaded",
    ]
    assert checked[1]["load_after"] == ["master/region.csv"]
    assert [f["status"] for f in loaded] == [
        "failed",
        "skipped",
        "not_loaded",
        "not_loaded",
    ]
    assert loaded[1]["reason"] == "Skipped because master/region.csv failed to load."
    skipped = {f["name"]: f for f in loaded if f["status"] == "not_loaded"}
    assert "same data as the CSV" in skipped["master/region.xlsx"]["reason"]
    assert "only CSV and Excel" in skipped["README.md"]["reason"]


def test_chosen_files_with_an_excel_copy_of_a_csv_load_the_csv_once(
    company: Company,
) -> None:
    # Given a folder chosen file by file: a region as CSV, its Excel copy and a readme.
    region = _csv("master/region.csv", ["code", "name"], ["TWIN-1", "Twin region"])
    excel = (
        "files",
        ("master/region.xlsx", b"An Excel copy the importer should never open.", "application/octet-stream"),
    )
    readme = ("files", ("master/STEP.md", b"Synthetic training files", "text/markdown"))
    # When the files are checked.
    checked = {f["name"]: f for f in _batch(company, excel, region, readme)}
    # Then only the CSV is read; the copy and the readme are listed with their reason.
    assert checked["master/region.csv"]["status"] == "ready"
    assert checked["master/region.xlsx"]["status"] == "not_loaded"
    assert "same data as the CSV" in checked["master/region.xlsx"]["reason"]
    assert "only CSV and Excel" in checked["master/STEP.md"]["reason"]


def test_existing_parent_satisfies_dependency_even_if_its_uploaded_csv_fails(
    companies: Callable[[], Company],
) -> None:
    # Given a setup company with the region already loaded.
    company = companies()
    _batch(company, _csv("region.csv", ["code", "name"], ["OWN-REG", "East"]), check=False)
    bundle = _region_zip("OWN-REG", "", _location("OWN-LOC", "OWN-REG"))
    # When the location is checked alongside an invalid update to the existing region.
    checked = _batch(company, bundle)
    assert checked[1]["status"] == "ready" and checked[1]["load_after"] == []
    assert checked[1]["existing_dependencies"] == ["region"]
    # Then the failed update leaves the existing region available to the location load.
    loaded = _batch(company, bundle, check=False)
    assert [f["status"] for f in loaded[:2]] == ["failed", "processed"]
    assert loaded[1]["added"] == 1


def test_erp_feed_files_point_to_sync_and_bom_stays_a_master(company: Company) -> None:
    # Given connector exports mixed with a bill of materials.
    supplier_source = _csv(
        "erp/item_supplier_source.csv",
        ["item_code", "supplier_code"],
        ["ITEM-X", "SUP-X"],
    )
    store = _csv("erp/store_location.csv", ["code", "name"], ["STORE-X", "Example store"])
    bom = _csv(
        "erp/bom.csv",
        [
            "parent_item_code",
            "version",
            "effective_from",
            "line_no",
            "component_item_code",
            "qty_per",
        ],
        ["ITEM-X", "1", "2026-12-02", "1", "ITEM-Y", "3"],
    )
    # When the folder is checked.
    master, *feeds = _batch(company, supplier_source, store, bom)
    # Then BOM matches a master table and the connector-only exports point to ERP Sync.
    assert master["kind"] == "bom" and master["status"] == "ready"
    assert [f["status"] for f in feeds] == ["other", "other"]
    assert all(f["rows"] == 1 and f["destination"] == "#/integrations/erp?tab=sync" for f in feeds)
    assert all("ERP feed file" in f["reason"] and "ERP (Sync)" in f["reason"] for f in feeds)


def test_file_needing_column_confirmation_pauses_only_that_file(
    company: Company,
) -> None:
    # Given an unmapped region code, its dependent location and an independent bank list.
    bank = _csv(
        "bank.csv",
        ["code", "name", "ifsc_prefix"],
        ["PAUSE-BANK", "Example Bank", "DEMO"],
    )
    region = _csv("region.csv", ["Territory identifier", "name"], ["PAUSE-REG", "East"])
    location = _location("PAUSE-LOC", "PAUSE-REG")
    # When Check sees a paused parent, it still presents the location as ready.
    checked = {f["kind"]: f for f in _batch(company, location, region, bank)}
    assert checked["region"]["status"] == "paused"
    assert checked["location"]["status"] == "ready" and checked["location"]["load_after"] == []
    # When the folder is loaded without confirming the missing column.
    outcomes = {f["kind"]: f for f in _batch(company, location, region, bank, check=False)}
    # Then the bank loads, the region pauses, and the location receives its own reference check.
    assert outcomes["bank"]["added"] == 1
    assert outcomes["region"]["status"] == "paused" and outcomes["region"]["missing_columns"] == ["code"]
    assert outcomes["location"]["status"] == "failed"
    assert "PAUSE-REG" in outcomes["location"]["rejected"][0]["reason"]
    with Session(routing.engine_for(company[0])) as db:
        assert current_mapping(db, "masters:region") == (0, {})
    choices = {
        1: {
            "kind": "region",
            "columns": {"code": "Territory identifier", "name": "name"},
        },
        2: {"skip": True},
    }
    checked = _batch(company, location, region, bank, selections=choices)
    assert checked[1]["column_matching"]["status"] == "confirmed" and checked[1]["mapping_version"] == 0
    retried = _batch(company, location, region, bank, check=False, selections=choices)
    assert [f["status"] for f in retried] == ["omitted", "processed", "processed"]
    assert retried[1]["mapping_version"] == 1
    with Session(routing.engine_for(company[0])) as db:
        assert db.scalar(
            text("select 1 from audit_event where action = 'masters.mapping' and entity_id = 'masters:region v1'")
        )


def test_bulk_import_keeps_records_and_column_mappings_isolated_by_tenant(
    companies: Callable[[], Company],
) -> None:
    # Given two companies and a region file that requires an explicit mapping.
    first, second = companies(), companies()
    upload = _csv(
        "region.csv",
        ["Territory identifier", "name"],
        ["PRIVATE-REG", "Example region"],
    )
    # When the first company confirms and loads it and the second company checks the same file.
    (loaded,) = _batch(
        first,
        upload,
        check=False,
        selections={
            0: {
                "kind": "region",
                "columns": {"code": "Territory identifier", "name": "name"},
            }
        },
    )
    (checked,) = _batch(second, upload)
    # Then the second company sees neither the saved mapping nor the first company's record.
    assert loaded["added"] == 1 and loaded["mapping_version"] == 1
    assert checked["status"] == "paused" and checked["mapping_version"] == 0
    with Session(routing.engine_for(second[0])) as db:
        assert current_mapping(db, "masters:region") == (0, {})
        assert db.scalar(text("select name from region where code = 'PRIVATE-REG'")) is None
