"""The first administrator can load their company and hand off supplier checks."""

import csv
import io
import json
import secrets
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.masters.schema import BY_NAME
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
CHECKLIST = "/api/setup/checklist?include_steps=true"
Upload = tuple[str, tuple[str, bytes, str]]
Company = tuple[str, dict[str, str]]


@pytest.fixture
def company(control_db: str) -> Iterator[Company]:
    slug = "setupflow" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        admin = users.create_user(slug, f"admin@{slug}.example", secrets.token_urlsafe(24), "Setup Admin", "Admin")
        yield slug, _headers(slug, admin, "Admin")
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _headers(slug: str, uid: int, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


def _csv(file_name: str, fields: list[str], *rows: dict[str, str]) -> Upload:
    body = io.StringIO(newline="")
    writer = csv.DictWriter(body, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    return "files", (file_name, body.getvalue().encode(), "text/csv")


def _master(kind: str, *rows: dict[str, str], omit: tuple[str, ...] = ()) -> Upload:
    spec = BY_NAME[kind]
    return _csv(f"{spec.csv}.csv", [key for key, _ in spec.columns if key not in omit], *rows)


def _load(company: Company, *files: Upload, kind: str | None = None) -> list[dict[str, Any]]:
    response = client.post(
        "/api/masters/imports/bulk",
        headers=company[1],
        params={"dry_run": False},
        files=list(files),
        data={"selections": json.dumps({0: {"kind": kind}})} if kind else None,
    )
    assert response.status_code == 200, response.text
    entries = response.json()["files"]
    assert all(entry["status"] == "processed" and not entry["rejected"] for entry in entries), [
        (entry["name"], entry["status"], entry.get("reason"), entry.get("rejected")) for entry in entries
    ]
    return entries


def _check(company: Company) -> dict[str, Any]:
    response = client.get(CHECKLIST, headers=company[1])
    assert response.status_code == 200, response.text
    return response.json()


def _item(code: str, make_or_buy: str) -> dict[str, str]:
    return {
        "code": code,
        "name": f"Example {code}",
        "kind": "goods",
        "category_code": "PART",
        "base_uom": "EA",
        "purchase_uom": "EA",
        "make_or_buy": make_or_buy,
        "active": "true",
        "stocked": "true",
        "batch_controlled": "false",
        "capex": "false",
        "inspection_required": "false",
        "serialised": "false",
        "hazardous": "false",
        "gst_rate_before": "18",
        "gst_rate_after": "18",
    }


def _items_and_bom() -> tuple[Upload, Upload, Upload]:
    category = _master("item_category", {"code": "PART", "name": "Example parts", "kind": "goods"})
    items = _master("item", _item("ASSEMBLY", "make"), _item("PART-1", "buy"))
    bom = _csv(
        "bom.csv",
        ["parent_item_code", "component_item_code", "version", "effective_from", "line_no", "qty_per", "uom"],
        {
            "parent_item_code": "ASSEMBLY",
            "component_item_code": "PART-1",
            "version": "1",
            "effective_from": business_today().isoformat(),
            "line_no": "1",
            "qty_per": "2",
            "uom": "EA",
        },
    )
    return category, items, bom


def _supplier() -> Upload:
    return _master("supplier", {"code": "SUP-1", "legal_name": "Example supplier", "status": "active"})


def test_a_company_with_only_its_admin_can_complete_steps_1_to_8(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a new company with one administrator and no other logins.
    slug, headers = company
    assert _check(company)["logins"]["active"] == 1

    # When the administrator configures the company, places, people and approval rules.
    _load(
        company,
        _master(
            "company",
            {
                "code": "EXAMPLE",
                "legal_name": "Example Manufacturing",
                "short_name": "Example",
                "pan": "AAAAA0000A",
                "fy_start_month": "4",
                "currency": "INR",
                "email_domain": f"{slug}.example",
            },
        ),
    )
    _load(
        company,
        _master("bank", {"code": "SYN", "name": "Example bank", "ifsc_prefix": "TEST"}),
        _master(
            "company_bank_account",
            {
                "code": "OPERATING",
                "bank_code": "SYN",
                "account_no": "000000000001",
                "ifsc": "TEST0000001",
                "purpose": "payments",
                "payment_file_format": "generic_csv",
            },
        ),
    )
    _load(
        company,
        _master(
            "location",
            {"code": "PLANT", "name": "Example plant", "type": "plant", "is_stock_location": "true"},
            omit=("head_user",),
        ),
        kind="location",
    )
    (place,) = _load(
        company,
        _master(
            "location",
            {
                "code": "PLANT-2",
                "name": "Other plant",
                "type": "plant",
                "is_stock_location": "true",
                "head_user": "HEAD",
            },
        ),
    )
    assert "left blank" in place["reason"]
    _load(
        company,
        _master(
            "org_user",
            {
                "code": "HEAD",
                "name": "Example Head",
                "designation": "Plant Head",
                "email": f"head@{slug}.example",
                "location_code": "PLANT",
                "active": "true",
            },
        ),
    )
    head = client.put(
        "/api/setup/locations/PLANT/head",
        headers=headers,
        json={"person_code": "HEAD", "reason": "Appoint the plant head"},
    )
    assert head.status_code == 200, head.text
    monkeypatch.setattr("p2p.platform.outbox.send_now", lambda *args, **kwargs: None)
    invitation = client.post(
        "/api/setup/people/invite",
        headers=headers,
        json={
            "email": f"head@{slug}.example",
            "display_name": "Example Head",
            "role": "Approver",
            "reason": "Invite the head",
        },
    )
    assert invitation.status_code == 201, invitation.text
    approver = client.put(
        "/api/setup/approvers/location_head",
        headers=headers,
        json={"source": "location_head", "reason": "Route to the plant head"},
    )
    assert approver.status_code == 200, approver.text
    rule = client.post(
        "/api/setup/approval-rules",
        headers=headers,
        json={
            "document": "request",
            "min_value": "0.00",
            "max_value": "1000000.00",
            "approver_chain": "location_head",
            "effective_from": business_today().isoformat(),
            "reason": "Set the first request approval rule",
        },
    )
    assert rule.status_code == 200, rule.text

    # And then loads items, BOMs, opening balances and suppliers.
    _load(
        company,
        *_items_and_bom(),
        _master(
            "stock_opening",
            {
                "item_code": "PART-1",
                "location_code": "PLANT",
                "qty": "12",
                "unit_cost": "3.00",
                "as_of": business_today().isoformat(),
            },
        ),
        _supplier(),
    )

    # Then all eight steps have data, and the supplier still needs an independent check.
    result = _check(company)
    assert result["logins"] == {"active": 1, "accepted": 0, "invited": 1}
    assert result["records"]["active_suppliers"] == 0
    for step in ("company", "places", "people", "rules", "items", "boms", "stock", "suppliers"):
        assert result["records"][step] > 0, step
    for kind in ("items", "boms", "places", "stock", "suppliers"):
        preview = client.get(f"/api/setup/onboarding-records/{kind}", headers=headers)
        assert preview.status_code == 200 and preview.json()["rows"], preview.text
    stock = client.get("/api/setup/onboarding-records/stock", headers=headers).json()
    assert [(row["item_code"], row["location_code"]) for row in stock["rows"]] == [("PART-1", "PLANT")]
    assert not stock["more"]
    assert result["planning"]["without_reorder_point"] == 1
    assert result["supplier_checks"]["to_verify"] == 1


def test_supplier_step_names_the_independent_verifier_and_configured_activator(company: Company) -> None:
    # Given a verifier and a purchase manager in the organisation, with one imported supplier.
    slug, headers = company
    buyer = users.create_user(slug, f"buyer@{slug}.example", secrets.token_urlsafe(24), "Example Buyer", "Buyer")
    manager = users.create_user(
        slug, f"manager@{slug}.example", secrets.token_urlsafe(24), "Example Manager", "Approver"
    )
    _load(
        company,
        _master(
            "org_user",
            {"code": "BUY", "name": "Example Buyer", "email": f"buyer@{slug}.example", "active": "true"},
            {
                "code": "PM",
                "name": "Example Manager",
                "designation": "Purchase Manager",
                "email": f"manager@{slug}.example",
                "active": "true",
            },
        ),
        _supplier(),
        _master("supplier_document", {"supplier_code": "SUP-1", "doc_type": "pan", "verified": "true"}),
    )
    with Session(routing.engine_for(slug)) as db:
        db.execute(
            text(
                "insert into role_permission (role, action) values ('Buyer', 'supplier.verify_docs') "
                "on conflict do nothing"
            )
        )
        db.commit()

    # When the administrator opens onboarding and reminds the verifiers.
    work = _check(company)["supplier_checks"]
    reminder = client.post("/api/setup/supplier-checks/remind", headers=headers, json={"task": "verify"})

    # Then the page identifies the eligible people and the reminder is queued and audited.
    assert {"id": buyer, "name": "Example Buyer", "status": "Active"} in work["verifiers"]
    assert work["activators"] == [{"id": manager, "name": "Example Manager", "status": "Active"}]
    assert work["to_verify"] == 1 and work["ready_to_activate"] == 0
    assert work["waiting_for_documents"] == 0 and work["documents_to_verify"] == 1
    assert work["checks_href"] == "#/supplier-checks"
    assert work["href"] == "#/supplier-management/vendors"
    assert reminder.status_code == 200 and reminder.json()["queued"] == len(work["verifiers"])
    with Session(routing.engine_for(slug)) as db:
        assert (
            db.scalar(
                text("select 1 from email_message where linked_type = 'supplier_onboarding' and to_addr = :to"),
                {"to": f"buyer@{slug}.example"},
            )
            == 1
        )
        assert db.scalar(text("select 1 from audit_event where action = 'onboarding.supplier_reminder'")) == 1
    buyer_headers = _headers(slug, buyer, "Buyer")
    for kind in ("items", "boms", "places", "stock", "suppliers"):
        assert client.get(f"/api/setup/onboarding-records/{kind}", headers=buyer_headers).status_code == 403


def test_supplier_summary_separates_document_checks_from_activation(company: Company) -> None:
    # Given two draft suppliers with checked identities and one already active.
    with Session(routing.engine_for(company[0])) as db:
        db.execute(
            text("""
                insert into supplier (code, legal_name, status, identity_checked_at) values
                ('DOCS', 'Example documents', 'draft', :today),
                ('READY', 'Example activation', 'draft', :today),
                ('ACTIVE', 'Example active', 'active', :today)
                """),
            {"today": business_today()},
        )
        db.execute(
            text("""
                insert into supplier_document (supplier_code, doc_type, verified) values
                ('DOCS', 'pan', false), ('DOCS', 'insurance', false),
                ('READY', 'pan', true), ('ACTIVE', 'insurance', false)
                """)
        )
        db.commit()

    # When the administrator checks onboarding, each draft appears in one queue.
    result = _check(company)
    work = result["supplier_checks"]
    assert result["records"]["suppliers"] == 3
    assert work["to_verify"] == 0
    assert work["waiting_for_documents"] == work["ready_to_activate"] == 1
    assert work["documents_to_verify"] == 2


def test_go_live_blockers_list_matches_readiness(company: Company) -> None:
    # Given the first administrator with a company still being set up.
    actual = client.get("/api/company/readiness", headers=company[1])
    assert actual.status_code == 200
    # When the administrator opens onboarding, its blockers have the same checks as go-live.
    shown = _check(company)
    blockers = {
        check["code"]: check["findings"]
        for area in shown["areas"]
        for check in area["checks"]
        if not check["ok"] and check["severity"] == "blocker"
    }
    expected = {
        check["code"]: check["findings"]
        for check in actual.json()["checks"]
        if not check["ok"] and check["severity"] == "blocker"
    }
    assert blockers == expected
    assert all(finding["owner"] and finding["step"] for findings in blockers.values() for finding in findings)
    assert shown["ready"] == actual.json()["ready"]
    stock = next(finding for finding in blockers["stock_position"] if finding["step"] == "stock")
    assert stock["message"].startswith("0 opening stock records")
    assert stock["label"] == "Load opening stock"
    prices = next(
        finding
        for area in shown["areas"]
        for check in area["checks"]
        for finding in check["findings"]
        if finding.get("href") == "#/budgets-period-close/prices"
    )
    assert prices["message"] == "Standard prices not loaded — price variance (PPV) cannot be measured until they are"
    assert prices["owner"] == "Finance"


def test_reloading_the_same_masters_reports_unchanged(company: Company) -> None:
    # Given an item master and a BOM.
    category, items, bom = _items_and_bom()
    loaded = _load(company, category, items, bom)
    # When the same data is sent again, once as a folder and once as a single file.
    again = _load(company, category, items, bom)
    (single,) = _load(company, bom, kind="bom")
    # Then all files report their rows unchanged and the BOM service did not write another version or audit event.
    assert {entry["kind"]: entry["already_loaded"] for entry in again} == {
        entry["kind"]: entry["added"] for entry in loaded
    }
    assert all(not entry["added"] and not entry["changed"] for entry in [*again, single])
    assert single["already_loaded"] == 1
    with Session(routing.engine_for(company[0])) as db:
        assert db.scalar(text("select count(*) from audit_event where action = 'bom.import'")) == 1


def test_activation_role_sees_supplier_management() -> None:
    # Given the shell and a person with activation permission, even without the Buyer role.
    if not (node := shutil.which("node")):
        pytest.skip("Node is needed to execute the sidebar configuration")
    root = Path(__file__).resolve().parents[1]
    script = """
        const assert = require("node:assert/strict");
        const fs = require("node:fs");
        const vm = require("node:vm");
        const shell = fs.readFileSync("ui/index.html", "utf8");
        const grants = new Map([...shell.matchAll(/data-route="([^"]+)" data-needs="([^"]+)"/g)]
          .map(([, route, needs]) => [route, needs]));
        const catalog = { content: { querySelector: (selector) => ({
          dataset: { needs: grants.get(selector.split('"')[1]) },
        }) } };
        const context = {
          document: { getElementById: () => catalog },
          WorkViews: { keys: () => ["purchase_manager"], active: () => "purchase_manager", labels: { purchase_manager: "Purchase manager" } },
          Auth: { can: (...actions) => actions.includes("supplier.activate") },
          assert,
        };
        const code = fs.readFileSync("ui/js/nav.js", "utf8");
        vm.runInNewContext(code + `
          const menu = Nav.visibleMenus().find(({ key }) => key === "supplier-management");
          assert.equal(menu.tabs[0].key, "vendors");
          assert.equal(menu.tabs[0].label, "Supplier list");
          assert.equal(menu.tabs[0].route, "vendors");
          Auth.can = (...actions) => actions.includes("supplier.verify_docs");
          const verifier = Nav.visibleMenus().find(({ key }) => key === "supplier-management");
          assert.equal(verifier.tabs[0].key, "documents");  // the checks moved into Suppliers
          assert.equal(verifier.tabs[0].route, "supplier-checks");
        `, context);
    """
    result = subprocess.run([node, "-e", script], cwd=root, check=False, capture_output=True, text=True)  # noqa: S603
    assert result.returncode == 0, result.stderr
