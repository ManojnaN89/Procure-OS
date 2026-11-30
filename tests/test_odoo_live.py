"""Opt-in checks against the dedicated, pinned Odoo Community service."""

import os
import subprocess
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from p2p.config import get_settings
from p2p.erp.base import ENTITIES, Document
from p2p.erp.odoo import OdooErp

pytestmark = pytest.mark.odoo_live
ROOT = Path(__file__).parents[1]


@pytest.fixture(scope="module")
def live_config():
    settings = get_settings()
    if os.environ.get("P2P_ODOO_LIVE") != "1":
        pytest.skip("set P2P_ODOO_LIVE=1 to test the pinned local Odoo service")
    if not all(
        (
            settings.odoo_url,
            settings.odoo_database,
            settings.odoo_company_id,
            settings.odoo_tenant,
            settings.odoo_api_key,
        )
    ):
        pytest.skip("the owner has not configured the local Odoo service and credential")
    url = httpx.URL(settings.odoo_url)
    assert url.host in {"127.0.0.1", "::1", "localhost"} and settings.odoo_database == "p2p_odoo"
    return {
        "driver": "odoo",
        "url": str(url),
        "database": settings.odoo_database,
        "company_id": int(settings.odoo_company_id),
        "page_size": 2,
    }, settings.odoo_tenant


def seed(action="seed", **options):
    result = subprocess.run(
        ["docker", "compose", "--profile", "odoo", "--profile", "odoo-seed", "run", "--rm", "-T", "odoo-seed"],
        cwd=ROOT,
        env={**os.environ, "ODOO_PREPARE": action, **options},
        capture_output=True,
        timeout=240,
        check=False,
    )
    assert result.returncode == 0, "The dedicated Odoo seed command failed. Inspect its local output."


def test_given_seeded_community_when_apex_is_seeded_twice_then_keys_and_feeds_are_stable(live_config):
    # Given the installed Community add-on and the generated Apex dataset
    config, tenant = live_config
    connector = OdooErp(config, tenant=tenant)
    seed()
    assert connector.test()["ok"]
    first = {entity: connector.pull(entity) for entity in ENTITIES}

    # When the same masters and opening supply are loaded again
    seed()
    second = {entity: connector.pull_since(entity, first[entity].cursor) for entity in ENTITIES}

    # Then all feeds are available, the BOM is multilevel and the rerun has no source changes
    assert all(result.status == "complete" for result in first.values())
    assert all(result.status == "complete" and not result.rows for result in second.values())
    assert len(first["item_master"].rows) > config["page_size"]
    parents = {row["parent_item_code"] for row in first["bom"].rows}
    assert any(row["component_item_code"] in parents for row in first["bom"].rows)
    assert {row["code"] for row in first["plants"].rows} >= {"PLT-CKN", "PLT-SND"}


def test_given_a_native_confirmed_po_when_response_is_lost_then_readback_and_mirror_amendment_match(live_config):
    # Given two mapped Apex products, an exact synthetic approved payload and a real HTTP transport
    from test_odoo_connector import FIXTURE

    config, tenant = live_config
    connector = OdooErp(config, tenant=tenant)
    name = f"P2P-TEST-{uuid4().hex}"
    payload = {"document": FIXTURE["purchase"]}
    order = Document("po", name, 1, payload)

    def lose_reply(request):
        with httpx.Client(trust_env=False) as client:
            response = client.send(request)
        if request.url.path.endswith("/mirror_po") and response.is_success:
            raise httpx.ReadTimeout("simulated loss after Odoo accepted the order", request=request)
        return response

    # When the connector loses the first confirmation response, retries, and then sends an approved date revision
    with pytest.raises(ValueError, match="timed out"):
        OdooErp(config, tenant=tenant, transport=httpx.MockTransport(lose_reply)).post(order)
    native = connector.post(order)
    amended = {
        **payload["document"],
        "lines": [
            {**payload["document"]["lines"][0], "need_by": "2026-11-12"},
            payload["document"]["lines"][1],
        ],
    }

    # Then both versions use the same confirmed Purchase order and its native line references
    assert connector.post(Document("po", name, 2, {"document": amended})) == native
    pulled = connector.pull("open_po")
    assert pulled.status == "complete"
    mirror = [row for row in pulled.rows if row.get("platform_po_no") == name]
    assert len(mirror) == 2 and {row["po_no"] for row in mirror} == {native}
    assert {row["source_line"] for row in mirror} and all(row["mirror_matches"] for row in mirror)
    assert all(row["platform_version"] == 2 for row in mirror)


def test_given_firm_demand_when_native_scheduler_runs_then_linked_net_results_are_stable(live_config):
    # Given the native Apex goods, routes, available stock and confirmed manufacturing demand
    config, tenant = live_config
    connector = OdooErp(config, tenant=tenant)
    plan = "APEX-LIVE-2026-11-30"
    seed()

    # When Odoo runs the same scheduler delivery twice
    seed("plan", ODOO_PLAN=plan, ODOO_PLAN_DAY="2026-11-30")
    requirements = connector.pull("mrp_results")
    seed("plan", ODOO_PLAN=plan, ODOO_PLAN_DAY="2026-11-30")
    again = connector.pull_since("mrp_results", requirements.cursor)
    proposals = connector.pull("planned_orders")

    # Then the run produces one net result per linked native proposal and republishes no changes
    assert (requirements.status, again.status, proposals.status) == ("complete", "complete", "complete")
    assert not again.rows
    own = {
        (row["plan_no"], row["line_no"])
        for row in requirements.rows
        if row["basis"] == "net" and row["plan_no"] == plan
    }
    assert own
    assert own == {
        (row["plan_no"], row["line_no"]) for row in proposals.rows if row["proposal_no"] and row["plan_no"] == plan
    }
