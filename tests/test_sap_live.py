"""Opt-in wire and posting evidence against owner-authorized SAP systems."""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.erp import outbound, sync
from p2p.erp.base import Document
from p2p.erp.sap import ReadEvidence, SapErp
from p2p.platform import routing
from p2p.platform.sod import user

# Each enabled probe must return a known canonical sample. These operations have SAP catalog candidates;
# any remaining omission during an opted-in run is an unresolved coverage gate.
HUB_FEEDS = (
    "plants",
    "store_locations",
    "cost_centres",
    "gl_accounts",
    "supplier_master",
    "item_master",
    "unit_conversions",
    "contracts",
    "prices",
    "item_supplier_sources",
    "bom",
    "stock",
    "open_po",
    "production_plan",
    "production_order_line",
    "mrp_results",
    "planned_orders",
    "erp_purchase_requests",
    "sales_orders",
    "demand_plan",
    "goods_receipts",
    "invoices",
)


def _file(variable: str) -> Any:
    path = os.environ.get(variable)
    if not path:
        pytest.skip(f"Set {variable} to the owner-approved SAP endpoint and validation profile.")
    return json.loads(Path(path).read_text(encoding="utf-8"))


@pytest.mark.sap_sandbox
@pytest.mark.parametrize("entity", HUB_FEEDS)
def test_sap_hub_projects_a_known_sample(entity: str, record_property: Any) -> None:
    # Given opted-in sandbox reads with a known Hub sample for the operation
    if os.environ.get("P2P_RUN_SAP_SANDBOX") != "1":
        pytest.skip("Set P2P_RUN_SAP_SANDBOX=1 to run the SAP Hub reads.")
    settings = get_settings()
    if not settings.sap_sandbox_api_key:
        pytest.skip("Set SAP_SANDBOX_API_KEY in the git-ignored .env.")
    profile = _file("P2P_SAP_SANDBOX_PROFILE")
    cfg, tenant = profile["config"], profile["tenant"]
    assert cfg["profile"] == "sandbox"
    assert entity in cfg["entities"], f"Required Hub coverage unresolved for {entity}."
    operation = cfg["entities"][entity]
    expected = profile["expected"][entity]
    assert expected, f"Select known canonical fields for {entity} in the validation profile."

    # When all returned pages are projected by the connector
    evidence: list[ReadEvidence] = []
    result = SapErp(cfg, settings=settings, tenant=tenant, observe_read=evidence.append).pull(entity)

    # Then the known sample matches and the evidence excludes URLs, headers and document values
    assert result.status == "complete", result.note
    assert any(all(str(row.get(k)) == str(v) for k, v in expected.items()) for row in result.rows)
    record_property("sap_operation", f"OData V{operation['version']} {operation['collection']}")
    record_property("sap_http_statuses", ",".join(str(status) for status in sorted({read.status for read in evidence})))
    record_property("sap_fields", ",".join(sorted({key for read in evidence for key in read.fields})))
    record_property("sap_pages_read", len(evidence))
    record_property("sap_continuation_offered", any(read.continuation for read in evidence))


@pytest.mark.sap_test_system
def test_authorized_sap_system_posts_one_approved_two_line_order_and_reads_it_back(record_property: Any) -> None:
    # Given a deliberately selected approved synthetic order already in the authorized test tenant
    if os.environ.get("P2P_RUN_SAP_TEST_SYSTEM") != "1":
        pytest.skip("Set P2P_RUN_SAP_TEST_SYSTEM=1 after SAP authorizes the non-production test.")
    runtime = get_settings()
    if not runtime.sap_test_bearer_token and not (runtime.sap_test_user and runtime.sap_test_password):
        pytest.skip("Set authorized SAP test credentials in the git-ignored .env.")
    proof = _file("P2P_SAP_TEST_PROOF")
    slug, order, version = proof["tenant"], proof["order"], int(proof["version"])
    if not proof.get("test_endpoint"):
        pytest.skip("Specify the authorized test endpoint in the SAP proof profile.")

    with Session(routing.engine_for(slug)) as db:
        connection = sync._connection(db, None)
        cfg = connection["config"]
        erp = sync._connector(db, connection)
        assert isinstance(erp, SapErp) and cfg["profile"] == "test"
        assert cfg["base_url"] == proof["test_endpoint"]
        assert erp.posting_problem is None
        approved = db.execute(
            text("select snapshot from po_approved_version where po_no = :p and version = :v"),
            {"p": order, "v": version},
        ).scalar_one()
        assert len(approved["lines"]) == 2
        permissioned_user = user(int(proof["actor_id"]))

        # When the approved version is posted and the same version is submitted again
        first = outbound.submit(db, permissioned_user, order, version=version, tenant=slug)
        replay = outbound.submit(db, permissioned_user, order, version=version, tenant=slug)

        # Then the shared service and a fresh independent read resolve the same one SAP order and platform link
        assert first["status"] == "posted", first.get("last_error")
        number = first["erp_document_no"]
        assert first == replay
        assert erp.post_order(Document("po", order, version, {"document": approved}), reconcile_only=True) == number
        opened = erp.pull("open_po")
        assert opened.status == "complete", opened.note
        assert any(row["po_no"] == number for row in opened.rows)
        linked = (
            db.execute(
                text(
                    "select internal_id from external_ref where entity = 'po' "
                    "and system = :source and external_key = :number"
                ),
                {"source": erp.source, "number": number},
            )
            .scalars()
            .all()
        )
        assert linked == [order]
        record_property("sap_native_purchase_order", number)
