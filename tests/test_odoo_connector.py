"""Synthetic offline Odoo protocol fixtures and source projection tests."""

import json
import runpy
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from p2p.config import get_settings
from p2p.erp import entity_import
from p2p.erp.base import ENTITIES, Document
from p2p.erp.odoo import OdooErp, source_config

ROOT = Path(__file__).parents[1]
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "odoo_protocol.json").read_text(encoding="utf-8"))
PROJECTION = runpy.run_path(str(ROOT / "odoo" / "addons" / "p2p_bridge" / "projection.py"))
SCOPE = {"database": "p2p_odoo", "company_id": 1}
CONFIG = {"driver": "odoo", "url": "http://127.0.0.1:8069", **SCOPE, "page_size": 2}


@pytest.fixture
def reader(monkeypatch):
    settings = get_settings()
    for key, value in {
        "odoo_url": CONFIG["url"],
        "odoo_database": SCOPE["database"],
        "odoo_company_id": "1",
        "odoo_tenant": "apex",
        "odoo_api_key": "mock transport only",
    }.items():
        monkeypatch.setattr(settings, key, value)
    return lambda handler: OdooErp(CONFIG, tenant="apex", transport=httpx.MockTransport(handler))


def page(entity, rows, *, upper="B", total=None, done=True, snapshot_at=None):
    return httpx.Response(
        200,
        json={
            **SCOPE,
            "entity": entity,
            "upper": upper,
            "count": len(rows),
            "total": len(rows) if total is None else total,
            "done": done,
            "rows": rows,
            "snapshot_at": snapshot_at,
        },
    )


def test_given_source_scope_when_tested_then_all_feeds_consistent_with_the_platform(reader):
    # Given the scoped JSON-2 service and its add-on projection
    def probe(request):
        assert request.url.path == "/json/2/p2p.bridge/probe"
        assert request.headers["X-Odoo-Database"] == "p2p_odoo"
        assert json.loads(request.content) == {"company_id": 1}
        return httpx.Response(200, json={**SCOPE, "ok": True, "entities": list(ENTITIES)})

    # When the connector tests the scope
    result = reader(probe).test()
    # Then the feeds agree, with Odoo identifying PO rows by order and item.
    assert result["ok"]
    assert datetime.fromisoformat(result["checked_at"]).utcoffset() is not None
    assert PROJECTION["KEYS"] == {**entity_import.KEYS, "open_po": (*entity_import.KEYS["open_po"], "item_code")}
    assert all(hasattr(PROJECTION["Projection"], entity) for entity in ENTITIES)


@pytest.mark.parametrize("entity", ENTITIES)
def test_given_canonical_feed_when_pulled_then_scalar_identity_and_required_columns_survive(reader, entity):
    # Given a synthetic boundary row in this feed's canonical shape
    sample = FIXTURE["feeds"][entity]
    canonical = PROJECTION["canonical"](entity, [sample])
    entries = [{"key": key, "row": row} for key, row in canonical.items()]
    # When the connector reads the boundary
    result = reader(lambda _: page(entity, entries)).pull(entity)
    # Then the same key fields and required values reach the shared import path
    assert result.status == "complete" and result.rows == [sample]
    assert all(name in sample for name in entity_import.required(entity))


def test_given_bootstrap_when_the_source_changes_between_pages_then_the_original_boundary_is_kept(reader):
    # Given a source with a two-row page and a later, unchanged continuation snapshot
    rows = FIXTURE["stock_opening"]
    calls = []

    def remote(request):
        params = json.loads(request.content)
        calls.append(params)
        if params["upper"] is None:
            return page("stock", rows[:2], done=False, total=3)
        assert params["upper"] == "B" and params["position"] == rows[1]["key"]
        return page("stock", rows[2:], total=3)

    # When the reader pages the original snapshot
    result = reader(remote).pull("stock")
    # Then it has the entire original feed and one candidate cursor
    assert result.status == "complete" and result.cursor == "B"
    assert result.rows == [entry["row"] for entry in rows]
    assert len(calls) == 2


@pytest.mark.parametrize("problem", ["timeout", "revision", "truncated", "duplicate", "scope"])
def test_given_page_one_when_page_two_fails_then_the_reader_returns_no_rows_or_cursor(reader, problem):
    # Given a valid first page
    rows = FIXTURE["stock_opening"]

    def remote(request):
        params = json.loads(request.content)
        if params["upper"] is None:
            return page("stock", rows[:2], done=False, total=3)
        if problem == "timeout":
            raise httpx.ReadTimeout("private detail", request=request)
        if problem == "revision":
            return page("stock", rows[2:], upper="C", total=3)
        if problem == "truncated":
            return page("stock", [], total=3)
        if problem == "duplicate":
            return page("stock", rows[1:2], total=3)
        return httpx.Response(200, json={**SCOPE, "company_id": 2})

    # When the continuation fails validation or transport
    result = reader(remote).pull_since("stock", "A")
    # Then no candidate rows can enter the import, and transport detail stays private
    assert (result.status, result.rows, result.cursor) == ("failed", [], None)
    assert "private detail" not in result.note


@pytest.mark.parametrize(
    ("error", "expected", "word"),
    [
        ("cursor", "failed", "Rebaseline"),
        ("missing", "missing", "unavailable"),
        ("ambiguous", "failed", "conflicting"),
        ("removed", "failed", "terminal"),
    ],
)
def test_given_a_feed_refusal_when_requested_then_the_error_names_the_feed(reader, error, expected, word):
    # Given a specific source refusal
    connector = reader(lambda _: httpx.Response(200, json={**SCOPE, "error": error}))
    # When the reader resumes that feed
    result = connector.pull_since("open_po", "A")
    # Then its status and message describe the next action
    assert result.status == expected and "open po" in result.note and word in result.note


def test_given_an_accepted_revision_when_delta_is_empty_then_repeat_timestamp_is_kept(reader):
    # Given an accepted revision from an explicitly dated source
    stamp = "2026-09-01T05:30:00+05:30"

    def remote(request):
        assert json.loads(request.content)["after"] == "B"
        return page("stock", [], snapshot_at=stamp)

    # When the same historical source revision is observed again
    result = reader(remote).pull_since("stock", "B")
    # Then empty is complete and the original source timestamp still applies
    assert (result.status, result.rows, result.exported_at) == ("complete", [], datetime.fromisoformat(stamp))


def test_given_changed_quant_keys_when_stock_is_projected_then_old_key_is_explicitly_zero():
    # Given one accepted projection and a later stable projection with a moved quant
    canonical, changes = PROJECTION["canonical"], PROJECTION["changes"]
    rows = FIXTURE["stock_opening"]
    before = canonical("stock", [entry["row"] for entry in rows])
    moved = FIXTURE["stock_moved"]
    after = canonical("stock", [entry["row"] for entry in [*rows[1:], moved[1]]])
    # When a movement deletes its old nonzero key
    delta = changes("stock", before, after)
    # Then the batch contains only the old store's explicit zero and the new store's quantity
    assert list(delta.values()) == [entry["row"] for entry in moved]


def test_given_an_archived_bom_when_comparing_revisions_then_siblings_are_sent_and_unexplained_deletion_is_refused():
    # Given a two-line assembly
    canonical, changes = PROJECTION["canonical"], PROJECTION["changes"]
    base = {"parent_item_code": "PMP-100", "version": 1, "status": "active"}
    lines = [{**base, "line_no": 1}, {**base, "line_no": 2}]
    before = canonical("bom", lines)
    # When one line changes or the complete BOM is archived
    changed = canonical("bom", [{**lines[0], "qty_per": "2"}, lines[1]])
    archived = canonical("bom", [{**line, "status": "obsolete"} for line in lines])
    # Then the delta contains full groups and a disappearance needs reconciliation
    assert len(changes("bom", before, changed)) == 2
    assert {row["status"] for row in changes("bom", before, archived).values()} == {"obsolete"}
    with pytest.raises(PROJECTION["FeedProblem"], match="removed"):
        changes("bom", before, canonical("bom", lines[:1]))


def test_given_a_lost_po_response_when_retried_then_lookup_returns_the_same_native_number(reader):
    # Given an approved two-line payload and a response lost after Odoo accepts it
    accepted = []

    def remote(request):
        data = json.loads(request.content)
        if request.url.path.endswith("/mirror_po"):
            accepted.append(data)
            raise httpx.ReadTimeout("private detail", request=request)
        assert request.url.path.endswith("/lookup_po")
        if not accepted:
            result = {"status": "absent"}
        elif accepted[0] == data:
            result = {"status": "matched", "number": "P00008"}
        else:
            result = {"status": "conflict"}
        return httpx.Response(200, json={**SCOPE, **result})

    connector = reader(remote)
    order = Document("po", "PO-001", 1, {"document": FIXTURE["purchase"]})
    # When a retry looks up the version and matches the already accepted payload
    with pytest.raises(ValueError, match="timed out"):
        connector.post(order)
    number = connector.post(order)
    # Then exactly one create was attempted and a conflicting payload stops
    assert number == "P00008" and len(accepted) == 1
    with pytest.raises(ValueError, match="differs"):
        connector.post(Document("po", "PO-001", 1, {"document": {**FIXTURE["purchase"], "total": "999.99"}}))


def test_given_owner_credentials_when_connection_scope_changes_then_no_request_is_sent(reader):
    # Given the authorized scope and a different company
    different_company = {**CONFIG, "company_id": 2}
    # When the source configuration changes
    assert source_config(CONFIG)["external_system"] != source_config(different_company)["external_system"]
    # Then the connector refuses the new scope before using the credential
    with pytest.raises(ValueError, match="authorize"):
        OdooErp(different_company, tenant="apex")
    with pytest.raises(ValueError, match="Put credentials"):
        source_config({**CONFIG, "token": "not a configuration field"})
