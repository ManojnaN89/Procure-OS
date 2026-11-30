# SAP S/4HANA connector

The ERP connection uses kind `api`, driver `sap_s4hana`, and the display name SAP S/4HANA. Use the existing `erp connect`, connection test, sync, run details, retry and posting commands or APIs. The capability record lists the SAP operations and their validation status.

## Configure a source

- Set `profile` to `sandbox` or `test`. Set `base_url` from SAP Hub Try Out or the authorized communication arrangement. The sandbox requires the SAP Hub sandbox origin and permits reads only.
- Describe `scope` with `edition`, `system`, `client`, and the applicable `organisation` codes. Set a scoped OData `filter` for each authorized test operation. Have the SAP administrator enforce the same scope on the communication user. Tenant and source binding also apply when a source has read-only credentials.
- In `entities`, give each validated feed its relative `service`, `collection`, and OData `version` (2 or 4). Optional `select`, `expand`, `orderby` and `nav` configure the read. Each navigation entry names the SAP property and its expected cardinality (`one`, `optional`, `many` or `all`). A `where` object selects specific values, such as the agreed text language.
- Give `maps` for units and organizational keys. A feed may supply `fields` to map a canonical column to an SAP property or a dotted navigation path, `constants` for verified source facts such as planning basis, and `maps` to name the lookup for a canonical column. Set the company `currency`, verified `usable_stock_type` and `receipt_movements`. For PO balance reads, set `received_quantity_field` to a verified quantity in the order unit and `acknowledgement_field` to the verified supplier confirmation state. For local MRP, include the required demand sources in `mrp_demand_entities`.
- The sync attempts all canonical feeds by default. Use `enabled_entities` to record client-approved exclusions and fallbacks. Keep a required but unavailable feed in scope so its run shows as stale. Use sandbox data only in an isolated validation tenant with downstream actions disabled.
- Changing edition, client, operation or organizational scope produces a new source identity. For a used connection, supply the prior source identity as `bootstrap_from` to confirm the audited reset of freshness. Reconcile local records and outstanding postings before changing scope. The reset retains historical logs and external references.

Connection JSON contains only configuration. Set `SAP_SANDBOX_API_KEY` in the git-ignored `.env`. Bind it with `SAP_SANDBOX_SOURCE` using the form `<tenant slug>/<derived SAP source identity>`. The test profile uses `SAP_TEST_SOURCE` and either `SAP_TEST_USER` with `SAP_TEST_PASSWORD`, or `SAP_TEST_BEARER_TOKEN` if the SAP arrangement allows bearer authentication. You can calculate the source identity with `p2p.erp.sap.source_identity(config)`. [SAP Hub sandbox instructions](https://help.sap.com/docs/business-accelerator-hub/sap-business-accelerator-hub/trying-out-apis-in-sandbox-environment)

## Snapshot semantics

Each operation reads full scoped collections and the configured navigation pages. The connector rejects broken continuations and ambiguous repeated keys. For a verified SAP snapshot timestamp, configure the operation's `source_timestamp_header`. For historical replay, set its time-zone-aware `exported_at`. Feeds that supply neither use the sync's observation time. Page links are never persisted as cursors. No SAP delta is enabled while a reliable released mechanism for the selected edition, projection and terminal states remains unverified.

An absent stock row leaves the last quantity intact. An explicit zero applies only from the agreed unrestricted stock scope. Conflicting PO items, different outstanding balances, or unmapped units require reconciliation. Historical receipts require an agreed bootstrap with the full ordered quantity and receipt history, or an agreed cutover balance. SAP receipt identities include source, fiscal year, document and item, so a referenced item reversal does not reverse unrelated receipt items.

ERP-MRP can import a verified, configured projection with explicit basis and provenance. With ERP-owned requests, a verified matching PR can own the actionable need while the MRP requirement and planned-order reference remain evidence. Local MRP uses the existing gated job. Invoice and payment facts are observations.

## Authorized purchase order proof

Start with posting disabled. Enable `posting.enabled` and `posting.authorized_nonproduction` only for the authorized test system. Set the communication scenario, company code, purchasing organization and group, plant and store mappings, PO type, currency, terms, supplier, stock material, UOM and tax mappings. Bind the authorized source in `SAP_TEST_POSTING_SOURCE`. The supported proof is the OData V2 standard stocked-material order. Confirm that the dedicated `YY1_` header field is writable and filterable and accepts a 64-character stable reference. Verify field limits and the two-item deep create against the client's edition.

The service journals create intent before sending. It looks up the reference, verifies the order and schedules, and stores the native PO and item links for later feeds. If a create may have succeeded and read-back cannot establish the outcome, it sends the posting for review. A different already-sent version requires an amendment decision. Account-assigned orders, freight or other charges, and contract conditions require a separate validated mapping before posting. [SAP PO deep create](https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE/91af7f8d3acd47da90d33aaacfcd0d59/258dba1216b445b183c7c913d48c3f71.html)

## Client Digital Access note

Our integration can create purchase order items in SAP. SAP Digital Access can count document items created indirectly. Before enabling posting, ask your SAP licensing contact which agreement applies, which document items count, and how to measure and attribute them for your deployment and expected volume. Please have the owner record your decision before enabling posting outside the agreed proof system. [SAP Digital Access overview](https://help.sap.com/docs/SAP_S4HANA_CLOUD/a630d57fc5004c6383e7a81efee7a8bb/ab8d39dfec6a4299a4562b3a2df22bb2.html)

## Verification

From `backend`, run `python -m pytest -c pyproject.toml -q ../tests/test_sap_connector.py ../tests/test_sap_sync.py`. The sync suite uses the repository's local Postgres fixtures.

For sandbox evidence, set `P2P_RUN_SAP_SANDBOX=1` and `P2P_SAP_SANDBOX_PROFILE` to a JSON file with `tenant`, `config` and an `expected` dictionary of known canonical sample fields per feed. Run `python -m pytest -c pyproject.toml -q ../tests/test_sap_live.py -m sap_sandbox`. A configured run fails on an unverified required operation, transport error or incorrect projection.

For the authorized write proof, set `P2P_RUN_SAP_TEST_SYSTEM=1` and `P2P_SAP_TEST_PROOF` to JSON containing `tenant`, `test_endpoint`, `order`, `version` and `actor_id`. The tenant must already have the authorized connection, and the order must be an approved synthetic two-line order. Run `python -m pytest -c pyproject.toml -q ../tests/test_sap_live.py -m sap_test_system`.
