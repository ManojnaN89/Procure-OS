# Database schema (generated)

Every table and column the migrations make, one line per table. **Do not edit by hand:** run `python scripts/gen_schema_doc.py`
after a migration (a test fails when this file is out of date). The meaning of the data is in `data-dictionary.md`.

Reading a line: `name*` is part of the primary key, `name?` may be empty, then the type (`num` is an exact decimal, never a float).


## Control database (one for the platform)

12 tables.

**app_user** · id* int, tenant_id int, email text, password_hash text, active bool, failed_attempts int, locked_until? timestamptz, created_at timestamptz, provisioned_at? timestamptz

**audit_event** · id* bigint, at timestamptz, actor_type text, actor_id text, action text, entity text, entity_id text, before? jsonb, after? jsonb, reason? text, rule_version? text, model? text, prompt_version? text

**client_onboarding** · slug* text, tenant_id? int, request jsonb, stage text, updated_at timestamptz

**feature_flag** · id* int, tenant_id int, key text, enabled bool

**job** · id* bigint, tenant_slug text, kind text, payload jsonb, run_at timestamptz, status text, attempts int, locked_at? timestamptz, last_error? text, created_at timestamptz, finished_at? timestamptz, dedupe_key? text

**refresh_token** · id* int, user_id int, token_hash text, expires_at timestamptz, revoked_at? timestamptz, created_at timestamptz

**tenant** · id* int, slug text, name text, active bool, created_at timestamptz, state text, state_before_suspension? text, state_changed_at timestamptz

**tenant_archive** · id* int, tenant_id int, database_name text, archived_at timestamptz, operator text, reason text, audit_rows int, audit_last_hash? text, setup_change_last_hash? text

**tenant_database** · tenant_id* int, database_name text, connection_encrypted text, schema_revision? text, migrated_at? timestamptz

**tenant_setting** · id* int, tenant_id int, key text, value json

**tenant_state_change** · id* int, tenant_id int, from_state text, to_state text, at timestamptz, by_kind text, by_id text, approved_by? text, kind? text, reason text

**user_invite** · user_id* int, digest? text, expires_at? timestamptz, accepted_at? timestamptz


## Tenant database (one per company)

266 tables.

**accounting_export** · id* bigint, period text, format text, vouchers int, debit num, credit num, content text, file_hash text, made_by text, made_at timestamptz

**accounting_export_doc** · export_id bigint, doc_type* text, doc_no* text, event_date? date

**advance** · payment_no* text, po_no text, gross num, taxable num, used_gross num, used_taxable num, paid_on? date, request_id? bigint, settled_on? date

**advance_adjustment** · id* bigint, advance_payment_no text, invoice_no text, amount num, taxable num

**advance_request** · id* bigint, po_no text, po_version int, pct num, gross num, taxable num, status text, reason? text, requested_by text, requested_at timestamptz, proposal_id? bigint, approver? text, approved_by? text, approved_at? timestamptz, payment_no? text, recovery_note? text, cancel_reason? text

**agent_run** · id* int, thread_id text, agent text, status text, input? text, result? text, waiting_for? text, started_at timestamptz, finished_at? timestamptz, capability? text, started_by? text, user_id? int, via? text, workflow_id? int, event_id? bigint, job_id? bigint

**agent_step** · id* bigint, run_id int, at timestamptz, kind text, name? text, detail? jsonb

**ai_capability** · code* text, enabled bool, checks? jsonb, changed_at timestamptz, changed_by text

**ai_capability_policy_version** · capability* text, effective_from date, revision* int, enabled bool, parameters jsonb, reason text, created_at timestamptz, created_by text

**ai_digest_delivery** · recipient* int, business_date* date, status text, outbox_id text, policy_revision int

**ai_feed_entry** · id* bigint, source_key text, source_kind text, capability text, case_key text, subject_type text, subject_ref text, subject_version? text, occurred_at timestamptz, outcome text, scope_refs jsonb, why text, fact_refs jsonb, recommendation_id? bigint, run_id? int, undo_ref? text, undo_deadline? timestamptz

**ai_forecast_snapshot** · id* bigint, location_code text, item_code text, target_month date, source_series jsonb, facts jsonb, basis text, rule_revision int, recommendation_id bigint

**ai_model_config** · kind* text, name* text, credential? text, key_suffix? text, route? jsonb

**ai_mutation_receipt** · actor_id* int, path* text, request_key* text, body_hash text, response jsonb

**alert** · id* bigint, key text, rule text, subject_type text, subject_id text, severity text, title text, detail? text, link? text, roles text, status text, opened_at timestamptz, resolved_at? timestamptz, last_seen_at timestamptz, times_opened int

**app_setting** · key* text, value text, updated_at timestamptz

**approval_rule** · id* bigint, rule_code? text, document? text, min_value? num, max_value? num, category_code? text, department_code? text, spend_type? text, approver_chain? text, version? int, effective_from? date, effective_to? date, location_code? text, max_pct? num

**approval_step** · id* bigint, request_no text, round int, step int, role text, approver text, delegate? text, status text, acted_by? text, acted_at? timestamptz, comment? text, task_id? bigint, rule_id? bigint, rule_code? text, rule_version? int, route_reason? text, opened_at? timestamptz, reminded_at? timestamptz, request_version? int

**approver_role** · role* text, source text, value? text

**audit_event** · id* bigint, at timestamptz, actor_type text, actor_id text, action text, entity text, entity_id text, before? jsonb, after? jsonb, reason? text, rule_version? text, model? text, prompt_version? text, prev_hash text, row_hash text

**autonomy_global** · id* int, kill_switch bool

**autonomy_outcome** · id* bigint, decision_type text, at timestamptz, auto bool, wrong bool, ref? text, recommendation_id? int

**autonomy_setting** · decision_type* text, level text, value_cap? num, min_confidence num, max_wrong_rate num, updated_by? int, updated_at timestamptz

**autopilot_buying_intent** · channel* text, intent_ref* text, case_keys ARRAY, po_no? text, version? int, log_id? bigint, claimed_at? timestamptz

**autopilot_day_usage** · business_date* date, count int, taxable num

**autopilot_delivery_policy_version** · revision* int, effective_from date, actor text, created_at timestamptz, reason text, supplier_ack_due_days int, supplier_chase_days int, supplier_chase_max int, delivery_reminder_before_days int, delivery_overdue_after_days int, delivery_overdue_every_days int, delivery_overdue_max int

**autopilot_demand_line** · id* bigint, source_kind text, source_system text, source_ref text, source_line text, intake_group_id? text, source_revision int, item_code? text, uom? text, qty num, need_by date, location_code text, requester? text, department_code? text, intended_unit_price? num, status text, first_seen_at timestamptz, updated_at timestamptz, case_key text, disposition? text, recommendation_id? bigint, task_id? bigint

**autopilot_demand_link** · demand_id* bigint, document_type* text, document_ref* text, document_line* text, role* text, qty num, source_revision int, created_at timestamptz

**autopilot_log** · id* bigint, case_key text, action text, task_id? bigint, attempt_key text, subject_type text, subject_ref text, subject_version? text, location_code? text, occurred_at timestamptz, business_date date, actor text, policy_revision int, related_rule_versions jsonb, decision text, checks jsonb, reason_code text, reason_text text, assignee_id? bigint, next_action? jsonb, recommendation_id? bigint, evidence jsonb, phase text

**autopilot_po_capacity** · po_no* text, version* int, business_date date, taxable num, state text

**autopilot_po_release** · po_no* text, version* int, case_keys ARRAY, basis jsonb, policy_revision int, drafted_at timestamptz, available_at timestamptz, state text, capacity_ref? bigint, reason_code? text, task_id? bigint, undo_actor? text, undo_at? timestamptz, undo_reason? text, external_at? timestamptz, external_channel? text

**autopilot_policy_version** · id* bigint, effective_from date, revision int, created_at timestamptz, created_by text, reason text, enabled bool, trial_mode bool, autopilot_limit num, daily_cap_count int, daily_cap_value num, undo_minutes int, price_check_pct num, duplicate_window_days int, mrp_mode text, request_mode text, po_mode text, receipt_mode text, invoice_mode text, person_actions ARRAY

**autopilot_quote_ingress** · rfq_no* text, supplier_code* text, source* text, source_ref* text, result jsonb

**autopilot_receipt_event** · event_key* text, po_no text, receipt_ref text, result jsonb, stopped bool, recorded_at timestamptz

**autopilot_receipt_state** · case_key* text, source_id* bigint, po_no text, po_version int, po_line_no int, demand_id bigint, demand_required num, required num, accepted num, pending_inspection num, rejected num, remaining num, status text, open_reason? text, receipt_refs jsonb, updated_at timestamptz, completed_at? timestamptz, last_event_key text

**autopilot_rfq_policy_version** · revision* int, effective_from date, created_at timestamptz, created_by text, reason text, default_rfq_response_days int, rfq_reminder_after_days int, rfq_max_reminders int

**autopilot_supplier_answer** · po_no* text, po_version* int, source* text, source_ref* text, result jsonb

**award** · rfq_no text, rfq_line_no int, supplier_code text, quote_no text, qty num, price num, reason? text, overridden bool, by_user? text, at timestamptz, split bool, selection_rule? text, conditional bool, lapsed_at? timestamptz, lapse_reason? text, awarded_on? date, id* bigint, status text, decision_id? bigint, first_quote_price? num, negotiation_saving? num, reason_code? text

**award_decision** · id* bigint, rfq_no text, round int, status text, proposed_by text, proposed_at timestamptz, reason? text, value_taxable num, cgst num, sgst num, igst num, value_total num, rule_code? text, rule_version? int, approver? text, delegate? text, proposal_id? bigint, recommendation_id? int, regret_notes bool, note? text, note_source? text, decided_by? text, decided_at? timestamptz, decision_note? text

**award_letter** · id* bigint, decision_id bigint, supplier_code text, kind text, message_id? text, contract_code? text, queued_at timestamptz

**bank** · code* text, name? text, ifsc_prefix? text

**bank_details_link** · id* bigint, invoice_no text, payment_no text, supplier_code text, sent_to text, asked_by text, issued_at timestamptz, expires_at timestamptz, used_at? timestamptz, candidate_id? bigint

**bank_statement_line** · id* bigint, line_key text, row_no int, value_date? date, utr? text, narration? text, amount num, status text, payment_no? text, why? text, imported_by text, imported_at timestamptz, confirmed_by? text, confirmed_at? timestamptz, direction text, gl_code? text

**bom** · id* bigint, parent_item_code text, version int, effective_from date, effective_to? date, status text, source? text, created_at timestamptz, updated_at timestamptz, bom_type text, batch_qty? num, yield_pct num

**bom_line** · id* bigint, bom_id bigint, line_no int, component_item_code text, qty_per num, uom? text, scrap_pct num

**budget** · id* bigint, cost_centre_code? text, gl_code? text, project_code? text, period? text, amount? num, version? int, policy? text, location_code? text, kind text, reason? text, proposal_id? bigint

**budget_actual** · id* bigint, invoice_no? text, cost_centre_code? text, gl_code? text, period text, amount num, source text, gr_no? text, po_no? text, po_line_no? int, request_no? text, request_line_no? int, location_code? text, event_period? text, posted_at timestamptz, allocation_seq? int

**budget_period_lock** · period* text, locked_by text, locked_at timestamptz, reason text

**budget_year_end** · fy* text, closed_by text, closed_at timestamptz, note? text, carried jsonb, totals jsonb

**buying_route_rule** · id* bigint, category_code? text, version int, effective_from date, effective_to? date, agree_above? num, reorder_within_days? int, reorder_on_time_pct? num, reorder_below? num, reorder_price_pct? num, two_quotes_from? num, three_quotes_above? num, window_days? int, note? text, created_by? text, created_at timestamptz

**case_event** · id* bigint, case_id int, at timestamptz, event text, from_state? text, to_state? text, actor_type text, actor_id text, detail? jsonb

**checkpoint_blobs** · thread_id* text, checkpoint_ns* text, channel* text, version* text, type text, blob? bytea

**checkpoint_migrations** · v* int

**checkpoint_writes** · thread_id* text, checkpoint_ns* text, checkpoint_id* text, task_id* text, idx* int, channel text, type? text, blob bytea, task_path text

**checkpoints** · thread_id* text, checkpoint_ns* text, checkpoint_id* text, parent_checkpoint_id? text, type? text, checkpoint jsonb, metadata jsonb

**company** · code* text, legal_name? text, short_name? text, pan? text, cin? text, registered_address? text, turnover_band? text, fy_start_month? int, currency? text, email_domain? text, letterhead_text? text, source_owner text, operating_profile text, tan? text

**company_bank_account** · code* text, bank_code? text, account_no? text, ifsc? text, purpose? text, payment_file_format? text

**consolidation_line** · proposal_id* bigint, request_no* text, request_line_no* int, qty num, need_by date, unit_price? num, est_price? num, state text

**consolidation_proposal** · id* bigint, item_code text, location_code text, uom? text, supplier_code text, legal_entity_code? text, price_basis text, price_record_id? bigint, quote_no? text, status text, rule_version int, settings jsonb, options jsonb, recommended? text, chosen? text, figures? jsonb, assumptions? jsonb, risks? jsonb, saving? num, explanation? text, explanation_source? text, recommendation_id? bigint, created_at timestamptz, created_by text, confirmed_by_user? bigint, confirmed_at? timestamptz, decision_reason? text, superseded_by? bigint

**consolidation_rule** · id* bigint, version int, category_code? text, item_code? text, location_code? text, effective_from date, effective_to? date, window_days? int, group_days? int, ordering_cost_per_po? num, holding_cost_pct_pa? num, min_saving_inr? num, manager_above_saving? num, expiry_working_days? int, note? text, entered_by? text, entered_at? timestamptz

**contract** · code* text, supplier_code? text, type? text, valid_from? date, valid_to? date, max_value? num, payment_terms_code? text, delivery_terms? text, freight_terms? text, warranty_months? text, sla_text? text, status? text, created_by? text, source_rfq? text, award_decision_id? bigint, supplier_accepted_at? timestamptz, supplier_accepted_by? text, supplier_declined_at? timestamptz, decline_reason? text

**contract_link** · id* bigint, contract_code text, supplier_code text, purpose text, sent_to text, issued_at timestamptz, expires_at timestamptz, used_at? timestamptz, used_for? text

**cost_centre** · code* text, name? text, department_code? text, location_code? text, owner_user? text, active? bool, source_owner text

**cost_recipe** · id* bigint, item_code? text, category_code? text, version int, status text, source text, drivers jsonb, fixed_share num, effective_from? date, effective_to? date, reason? text, model? text, prompt_version? text, created_by? text, created_at timestamptz, decided_by? text, decided_at? timestamptz

**cutover_import** · id* int, at timestamptz, imported_by int, files jsonb, dry_run bool, loaded jsonb, already jsonb, rejected int, control jsonb, control_ok bool

**cutover_supplier_ytd** · supplier_code* text, fy* text, taxable num, section* text

**delegation** · id* bigint, from_user? text, to_user? text, start_date? date, end_date? date, reason? text, covers ARRAY, created_at timestamptz

**delivery_reminder** · id* bigint, po_no text, kind text, promised_date date, number int, sent_to? text, sent_at timestamptz, po_version int, policy_revision? int, message_id? text, legacy_chase_id? bigint

**demand_change** · id* bigint, import_id bigint, kind text, doc_no text, line_key? text, requirement_id? bigint, mr_no? text, what ARRAY, before jsonb, after jsonb, effects jsonb, applied_at timestamptz

**demand_change_case** · task_id* int, change_id bigint, owner_kind text, doc_type text, doc_no text, lines jsonb, excess jsonb, amount? num, outcome? text, note? text, closed_by? text, closed_at? timestamptz

**demand_import** · id* bigint, source text, files jsonb, loaded int, already_loaded int, rejected int, imported_by? text, imported_at timestamptz, changed int

**department** · code* text, name? text, head_user? text, source_owner text

**dispatch_note** · id* bigint, po_no text, shipped_on date, expected_on? date, vehicle_no? text, lr_no? text, invoice_no? text, source text, email_id? bigint, recorded_by text, created_at timestamptz, po_version int, source_ref? text, result? jsonb

**dispatch_note_line** · note_id* bigint, po_line_no* int, qty num, accepted_at_dispatch num

**display_label** · term* text, singular text, plural text, note? text, updated_by? text, updated_at? timestamptz

**document** · id* int, doc_type text, filename text, content_type text, size bigint, sha256 text, storage_key text, linked_type? text, linked_id? text, uploaded_by? int, created_at timestamptz

**driver_move** · id* bigint, driver text, iso_week text, since date, status text, change_pct? num, from_date? date, to_date? date, sources jsonb, reason? text, model? text, prompt_version? text, checked_at timestamptz

**email_inbox_read** · email_id* int, principal_kind* text, principal_id* bigint, read_at timestamptz

**email_inbox_recipient** · id* bigint, email_id int, address text, user_id? bigint, supplier_code? text, contact_id? bigint

**email_message** · id* int, message_id text, in_reply_to? text, direction text, from_addr? text, to_addr? text, subject? text, body_text? text, sent_at? timestamptz, plus_tag? text, linked_type? text, linked_id? text, case_id? int, raw_document_id? int, attachment_ids jsonb, created_at timestamptz, status? text, queued_at? timestamptz, attempts int, last_error? text, sealed? text, reply_to? text, sender? text, job_kind? text, received_on? date, auth? jsonb, po_version? int, inbox_body? text, inbox_is_code bool, po_retry_at? timestamptz

**erp_column_map** · kind* text, version* int, columns jsonb, created_by? text, created_at timestamptz

**erp_connection** · id* bigint, name text, system text, kind text, schedule text, status text, last_sync_at? timestamptz, config jsonb, created_at timestamptz

**erp_document_observation** · external_system* text, entity* text, external_key* text, payload jsonb, version_hash text, source_at? timestamptz, active bool, sync_id? bigint, accepted_at timestamptz

**erp_freshness** · entity* text, last_synced_at? timestamptz, last_run_id? bigint, threshold_hours num, updated_at timestamptz

**erp_freshness_policy_version** · connection_id? bigint, entity text, revision int, effective_from date, threshold_hours num, actor text, reason text, recorded_at timestamptz

**erp_item_supplier_source** · id* bigint, item_code text, supplier_code text, location_code? text, supplier_item_code? text, order_uom text, status text, external_system text, external_key text

**erp_posting** · id* bigint, connection_id bigint, entity text, document_no text, version int, system text, idempotency_key text, status text, attempts int, next_attempt_at? timestamptz, erp_document_no? text, last_error? text, task_id? bigint, posted_at? timestamptz, created_at timestamptz

**erp_sync_observation** · connection_id* bigint, entity* text, last_synced_at timestamptz, last_run_id bigint

**erp_sync_policy_version** · connection_id* bigint, revision* int, effective_from date, cadence text, local_time time without time zone, time_zone text, actor text, reason text, recorded_at timestamptz

**erp_sync_record** · id* bigint, run_id bigint, entity text, key? text, outcome text, reason? text, row_no? int, source_at? timestamptz, refusals jsonb

**erp_sync_run** · id* bigint, connection_id bigint, trigger text, started_at timestamptz, finished_at? timestamptz, status text, ran_by? int, note? text, policy_revision? int, entities jsonb, scheduled_for? timestamptz, mrp_completed bool

**event** · id* bigint, type text, key text, source text, payload jsonb, occurred_at timestamptz, recorded_at timestamptz, status text, workflow_id? int, routed_at? timestamptz, note? text

**external_ref** · id* bigint, entity text, internal_id text, system text, external_key text, external_label? text, source_owner? text, first_seen_at timestamptz, last_seen_at timestamptz

**field_owner** · entity* text, field* text, owner text, set_by? int, set_at timestamptz

**forward_buy** · id* bigint, item_code text, location_code text, request_no? text, line_no? int, status text, rule_label text, evaluation_id? bigint, benchmark_id? bigint, price_now? num, trend_now? num, slope? num, dip_pct? num, avg_use? num, cover? num, qty_base? num, qty? num, est_price? num, uom? text, months jsonb, value? num, gross_saving? num, holding_cost? num, net_saving? num, limit_kind? text, explanation? text, explanation_source? text, created_at timestamptz, decided_by? text, decided_at? timestamptz, decision_reason? text, accepted_qty? num, accepted_net_saving? num, proposal_id? bigint, approved_by? text, approved_at? timestamptz, new_request_no? text, superseded_by? bigint, lapse_reason? text

**forward_buy_rule** · id* bigint, version int, category_code? text, item_code? text, location_code? text, effective_from date, effective_to? date, enabled? bool, min_gap_pct? num, min_trend_months? int, max_cover_months? int, holding_cost_pct_month? num, min_net_saving_inr? num, shelf_life_months? int, storage_max_qty? num, note? text, entered_by? text, entered_at? timestamptz

**freight_rate** · id* bigint, supplier_code text, location_code? text, region_code? text, per_delivery? num, valid_from date, valid_to? date, source text, note? text, entered_by? text, entered_at? timestamptz

**gl_account** · code* text, name? text, type? text, is_capex? bool, is_tax_account? bool, parent_code? text, source_owner text

**goods_receipt** · no* text, po_no text, location_code text, gate_entry_at timestamptz, received_by text, delivery_challan_no? text, supplier_invoice_ref? text, eway_bill_no? text, vehicle_no? text, inspection_status text, accepted_on? date, remarks? text, posted_by text, created_at timestamptz, tolerance_version? int, status text, source text, external_ref? text, inspected_by? text, inspected_at? timestamptz, reversed_on? date, reversed_by? text, reversal_reason? text, reversal_proposal_id? bigint

**gr_line** · gr_no* text, po_no text, po_line_no* int, qty_received num, qty_accepted? num, qty_rejected? num, reject_reason? text, qty_excess num, external_line? text, batch_no? text, mfg_date? date, expiry_date? date, lot_id? bigint, qty_refused num, refused_reason? text

**gst_registration** · gstin* text, state_code? text, legal_address? text, pincode? text, is_default? bool

**gstr2b_import** · id* bigint, gstin text, period text, generated_on? date, file_name? text, file_hash text, tolerance_version? int, documents int, outcomes jsonb, current bool, imported_by text, imported_at timestamptz

**gstr2b_line** · id* bigint, import_id bigint, supplier_gstin? text, doc_type text, doc_no? text, doc_date? date, taxable num, igst num, cgst num, sgst num, cess num, reverse_charge bool, itc_available bool, itc_reason? text, our_invoice_no? text, outcome text, differences? jsonb, reason? text

**intake_pending** · id* bigint, user_id int, channel text, source_text text, question text, asked text, attempts int, status text, created_at timestamptz, updated_at timestamptz

**invoice** · no* text, type text, supplier_code text, supplier_gstin? text, buyer_gstin? text, place_of_supply? text, supplier_invoice_no text, dedupe_key text, invoice_date date, fy text, irn? text, ack_no? text, ack_date? date, eway_bill_no? text, reverse_charge bool, received_at timestamptz, received_on date, channel text, taxable num, cgst num, sgst num, igst num, cess num, round_off num, total num, ref_invoice_no? text, due_date? date, payment_block text, status text, duplicate_of? text, block_reason? text, cancel_reason? text, document_ref? text, entered_by? text, created_at timestamptz, tds_amount num, paid_on? date, booked_at? timestamptz, advance_used num, advance_taxable_used num, discount_taken num, tolerance_version? int, kind text, category_code? text, cost_centre_code? text, non_po_rule_id? bigint, authoriser? text, authorised_by? text, authorised_at? timestamptz, authorised_on? date, approval_rule_code? text, approval_rule_version? int, suspect_of? text, not_duplicate_reason? text, over_budget_reason? text, approved_by? text, variance_accepted num, match_rules? smallint, in_run? text, pay_by? date, offset_used num, reason? text, source_ref? text, legal_entity_code? text, portal_id bigint, issuer text

**invoice_approval_step** · id* bigint, invoice_no text, step int, role text, approver text, delegate? text, status text, acted_by? text, acted_at? timestamptz, comment? text, task_id? bigint, rule_id? bigint, rule_code? text, rule_version? int

**invoice_charge** · id* bigint, invoice_no text, type text, amount num, gst_rate num, sac? text

**invoice_diagnosis** · id* bigint, invoice_no text, cause text, fix text, explanation text, vendor_subject? text, vendor_body? text, source text, run_id? bigint, created_by? int, created_at timestamptz, query_email_id? int, query_sent_by? int, query_sent_at? timestamptz

**invoice_document_link** · invoice_no* text, document_id* int, kind text, added_by? text

**invoice_draft** · id* bigint, source text, email_id? bigint, document_id? bigint, filename? text, document_hash? text, supplier_code? text, status text, path? text, reading? jsonb, qr? jsonb, proposal? jsonb, problems jsonb, assumptions jsonb, confidence? num, model? text, prompt_version? text, invoice_no? text, decided_by? text, decided_at? timestamptz, decision_note? text, created_by? text, created_at timestamptz, received_on? date, received_at? timestamptz, sender_verdict? text, kind? text

**invoice_line** · invoice_no* text, line_no* int, po_no? text, po_line_no? int, description? text, hsn_sac? text, qty num, uom? text, unit_price num, discount num, taxable num, gst_rate num, cgst num, sgst num, igst num, category_code? text, cost_centre_code? text, gl_code? text, location_code? text, free_line bool

**item** · code* text, name? text, description? text, category_code? text, kind? text, default_gl? int, brand? text, base_uom? text, purchase_uom? text, pack_size? int, moq? int, hsn_sac? text, gst_rate_before? int, gst_rate_after? int, gst_rate_alt_before? int, gst_rate_alt_after? int, gst_rate_change_date? date, gst_rate_confidence? text, gst_reverse_charge? text, gst_note? text, standard_price? num, abc_class? text, stocked? bool, capex? bool, inspection_required? bool, hazardous? bool, default_lead_days? int, attributes? text, active? bool, serialised? bool, make_or_buy text, low_level_code? int, lot_size_min? num, source_owner text, batch_controlled bool, shelf_life_days? int, subcontractor_code? text, subcontract_lead_days? int

**item_category** · code* text, name? text, parent_code? text, kind? text, default_gl? int, stocked? bool, capex? bool, min_quotes? int, buyer_user? text, approval_category? text, required_attributes? text, required_supplier_docs? text, inspection_required? bool, default_tds_section? text, reverse_charge_default? text, source_owner text, certificate_required bool

**item_location** · item_code* text, location_code* text, reorder_policy? text, reorder_point? num, safety_stock? num, min_qty? num, max_qty? num, order_qty? num, service_level_pct? int, lead_days_override? int, storage_capacity? num

**item_single_source** · item_code* text, supplier_code text, reason? text, marked_by? text, marked_at timestamptz

**item_standard_price** · id* bigint, item_code text, price num, version int, effective_from date, effective_to? date, status text, reason? text, proposal_id? int, created_by? text, created_at timestamptz, approved_by? text, approved_at? timestamptz

**item_substitute** · item_code* text, substitute_code* text, note? text

**item_uom_conversion** · id* bigint, item_code text, from_uom text, to_uom text, factor num, note? text, created_at timestamptz

**joiner_kit** · id* bigint, kit text, item_code text, qty num, unit text, base_qty num, import_id bigint, created_at timestamptz

**ledger_map** · id* bigint, purpose text, gl_code? text, ledger_name text, version int, effective_from date, effective_to? date

**legal_entity** · code* text, legal_name text, pan? text, cin? text, gstin? text, state_code? text, registered_address? text, currency text, fy_start_month int, active bool, created_at timestamptz

**location** · code* text, name? text, type? text, gstin? text, address? text, city? text, state_code? text, pincode? text, is_stock_location? bool, working_days? text, receiving_hours? text, holiday_scope? text, loc_short? text, head_user? text, region_code? text, source_owner text

**market_benchmark** · id* bigint, item_code text, price num, uom text, basis text, effective_date date, region_code? text, source_kind text, source_name text, source_ref? text, document_id? bigint, note? text, status text, entered_by? text, entered_at timestamptz, verified_by? text, verified_at? timestamptz, verify_note? text, rejected_reason? text, replaces? bigint

**match_result** · id* bigint, invoice_no text, invoice_line_no? int, result text, reason_codes? text, price_var? num, qty_var? num, detail? text, created_at timestamptz, resolved_by? text, resolved_at? timestamptz, resolution? text, tolerance_version? int, reasons ARRAY, rules smallint, variance_value? num, resolution_kind? text

**material_request** · no* text, production_order_id? bigint, order_no text, product_code? text, location_code text, need_by date, status text, cancel_reason? text, created_by? text, created_at timestamptz, source_kind text, department_code? text, requested_by? text, cost_centre_code? text, gl_code? text, priority text, reason? text

**material_request_buy** · id* bigint, mr_line_id bigint, request_no text, request_line_no int, qty num, created_at timestamptz, excess_qty num, excess_reason? text

**material_request_line** · id* bigint, mr_no text, line_no int, requirement_id bigint, item_code text, location_code text, uom text, need_qty num, reserved_qty num, issued_qty num, need_by date, status text, project_code? text

**material_requirement** · id* bigint, source_kind text, source_doc_no text, line_key text, production_order_id? bigint, item_code text, qty num, unit text, base_qty num, need_by date, location_code text, status text, import_id bigint, created_at timestamptz, department_code? text, basis text, mrp_run_id? bigint, requirement_kind text, demand_key text, netted_by_erp bool, project_code? text, mrp_line_no? int, mrp_demand_ref? text

**model_cache** · request_hash* text, response jsonb, created_at timestamptz

**model_call** · id* bigint, at timestamptz, step text, provider? text, model? text, prompt_version? text, tokens_in int, tokens_out int, cost_usd num, ms int, attempts int, outcome text, error? text, request_hash? text, masked? jsonb, run_id? int, capability? text, user_id? int, workflow_id? int, entity? text, entity_id? text, provider_attempts? jsonb, web_searches int

**mrp_exception** · id* bigint, run_id bigint, line_no int, item_code text, location text, source_ref text, kind text, qty num, uom text, current_due_on date, target_due_on? date, firm bool, inside_fence bool, policy_revision bigint

**mrp_firm_order** · id* bigint, revision* int, item_code text, location text, qty num, uom text, due_on date, source_type text, source_ref text, status text, reason text, actor text, recorded_at timestamptz, run_no? text, line_no? int, request_key? text, pegs jsonb

**mrp_line** · id* bigint, run_id bigint, line_no int, item_code text, item_name? text, level int, make_or_buy text, pegged_parent? text, pegged_order_no? text, need_date date, gross num, on_hand num, incoming num, safety num, net num, planned_qty num, uom? text, order_by? date, lead_days? int, planning_result? jsonb

**mrp_policy_version** · revision* bigint, item_code? text, location? text, effective_from date, lot_mode text, fixed_lot? num, pack_qty? num, fence_workdays? int, date_tolerance_workdays int, qty_tolerance num, qty_quantum num, receiving_buffer_workdays int, rounding_policy text, created_by text, created_at timestamptz, reason text

**mrp_run** · id* bigint, no text, plan_no? text, run_at timestamptz, run_by? int, parameters jsonb, status text, bom_version? int, released_at? timestamptz, note? text, input_snapshot? jsonb, release_result? jsonb

**mrp_supplier_share_version** · revision* bigint, item_code text, location? text, effective_from date, shares jsonb, created_by text, created_at timestamptz, reason text

**need_check_policy_version** · revision* int, effective_from date, usage_lookback_days int, unusual_qty_multiplier num, unusual_price_pct num, combine_window_days int, actor text, reason text, created_at timestamptz

**non_po_rule** · id* bigint, category_code text, version int, effective_from date, effective_to? date, enabled bool, max_value num, supporting_doc? text, note? text, created_by? text, created_at timestamptz

**notification** · id* bigint, user_id? int, kind text, title text, body? text, link? text, created_at timestamptz, read_at? timestamptz, severity text, related_type? text, related_id? text, resolved bool, resolved_at? timestamptz

**number_counter** · document_type* text, scope_key* text, fy* text, last_seq int

**number_series** · id* bigint, document_type? text, prefix? text, scope? text, format? text, reset? text

**one_time_code** · id* bigint, purpose text, ref text, user_id? bigint, code_hash text, created_at timestamptz, expires_at timestamptz, attempts int, status text, used_at? timestamptz, address? text

**order_history** · id* bigint, po_no text, line_no int, item_code text, location_code text, ordered_on date, qty num, uom? text, unit_price? num, supplier_code? text, promised_date? date, received_on? date

**org_setting** · key* text, value? text, description? text

**org_unit** · code* text, name text, type text, parent_code? text, location_code? text, department_code? text, cost_centre_code? text, active bool, source_owner text, created_at timestamptz

**org_user** · code* text, employee_no? text, name? text, designation? text, email? text, phone? text, department_code? text, location_code? text, manager_code? text, approval_limit? num, notify_by? text, active? bool

**org_user_role** · id* bigint, user_code? text, role? text, scope_location? text, scope_department? text

**payment** · no* text, run_no text, type text, supplier_code text, po_no? text, amount num, tds_amount num, msme_interest num, mode text, reference? text, utr? text, paid_on? date, remittance_sent_at? timestamptz, created_at timestamptz, status text, value_date? date, bank_account_id? bigint, recorded_by? text, recorded_at? timestamptz, evidence_document_id? bigint, settled_at? timestamptz, settled_line_id? bigint, failed_by? text, failed_at? timestamptz, fail_reason? text, fail_line_id? bigint, cancel_reason? text, legal_entity_code? text, bank_checked_by? text, bank_checked_at? timestamptz, bank_check_reason? text

**payment_allocation** · payment_no* text, invoice_no* text, amount num, discount num

**payment_run** · no* text, run_date date, company_bank_account? text, proposed_by text, approved_by? text, approved_at? timestamptz, status text, total num, proposal_id? bigint, file_text? text, created_at timestamptz, rule_code? text, rule_version? int, file_hash? text, cancelled_at? timestamptz, cancel_reason? text

**payment_run_approval** · run_no* text, step* int, role text, approver text, delegate? text, approved_by? text, approved_at? timestamptz, code_id? bigint

**payment_terms** · code* text, name? text, days? int, baseline? text, advance_pct? int, discount_pct? num, discount_days? int, source_owner text

**period_close** · period* text, closed_by text, closed_at timestamptz, reason text, checklist jsonb, grni jsonb, grni_total num, export_id? bigint

**period_close_check** · period* text, check_key* text, reason text, accepted_by text, accepted_at timestamptz, open_count? int, open_amount? num

**period_close_reminder** · id* bigint, period text, check_key text, reminded_on date, reminded_user int, reminded_by text, task_id? bigint, created_at timestamptz

**period_demand_line** · id* bigint, item_code text, location_code text, period_from date, period_to date, qty num, uom? text, suggested_qty? num, suggestion? text, status text, review_task_id? int, created_by text, created_at timestamptz

**planning_note** · id* bigint, mr_no text, run_id? int, status text, summary? text, lines? jsonb, snapshot jsonb, snapshot_hash text, reasons ARRAY, created_by text, created_at timestamptz

**po** · no* text, po_type text, supplier_code text, supplier_gstin? text, buyer_gstin? text, ship_to_location text, buyer? text, request_no? text, rfq_no? text, contract_code? text, created_at timestamptz, approved_at? timestamptz, sent_at? timestamptz, payment_terms_code? text, delivery_terms? text, taxable num, cgst num, sgst num, igst num, total num, status text, cancel_reason? text, rule_code? text, rule_version? int, approval_round int, decision_reason? text, hold_reason? text, hold_proposal_id? bigint, sent_to? text, acknowledged_at? timestamptz, ack_note? text, version int, budget_accepted bool, closed_reason? text, closed_at? timestamptz, approval_tier? text, touchless bool, touchless_checks? jsonb, touchless_note? text, touchless_rule? text, approved_version? int, acknowledged_version? int, legal_entity_code? text, consolidation_proposal_id? bigint, portal_id bigint, cess num, round_off num, reverse_charge? bool

**po_approval_step** · id* bigint, po_no text, round int, step int, role text, approver text, delegate? text, status text, acted_by? text, acted_at? timestamptz, comment? text, task_id? bigint, version? int

**po_approved_version** · id* bigint, po_no text, version int, approved_at timestamptz, approved_by text, rule_code? text, rule_version? int, band_max? num, total num, snapshot jsonb

**po_change** · id* bigint, po_no text, po_line_no? int, kind text, old_value? text, new_value? text, reason? text, source text, email_id? bigint, status text, within_tolerance? bool, task_id? bigint, proposal_id? bigint, decided_by? text, decided_at? timestamptz, decision_note? text, version_made? int, created_at timestamptz, base_value? text, po_version? int

**po_charge** · id* bigint, po_no text, type text, amount num, gst_rate num, cgst num, sgst num, igst num

**po_commitment** · id* bigint, po_no text, po_line_no? int, promised_qty? num, promised_date? date, email_id? bigint, note? text, created_at timestamptz, po_version? int, source? text, acknowledgement_id? bigint

**po_line** · po_no* text, line_no* int, request_no? text, request_line_no? int, item_code? text, description? text, qty num, uom? text, base_qty? num, unit_price num, est_price? num, gst_rate num, taxable num, cgst num, sgst num, igst num, need_by? date, promised_date? date, received_qty num, invoiced_qty num, gl_code? text, source text, source_ref? text, status text, short_closed_qty num, price_record_id? bigint, cgst_rate? num, sgst_rate? num, igst_rate? num, cess_rate? num, cess num

**po_line_allocation** · po_no* text, line_no* int, seq* int, cost_centre_code? text, gl_code? text, project_code? text, qty? num, pct? num, amount num

**po_line_source** · id* bigint, po_no text, po_line_no int, request_no text, request_line_no int, qty num, received_qty num, invoiced_qty num, need_by? date, cost_centre_code? text, gl_code? text, source_ref? text, status text, created_at timestamptz

**po_revision** · id* bigint, po_no text, version int, changed_by? text, changed_at timestamptz, reason text, changes jsonb, total_before num, total_after num, reapproval bool, baseline_version? int, material jsonb

**po_short_close** · id* bigint, po_no text, lines jsonb, value num, risk text, flags jsonb, rule_code? text, rule_version? int, approver? text, proposal_id? int, reason text, status text, asked_by text, asked_at timestamptz, decided_by? text, decided_at? timestamptz, note? text

**po_supplier_acceptance** · po_no* text, po_version* int, source* text, source_ref* text, auth_ref text, acceptor_name text, acceptor_designation text, accepted_at timestamptz, payment_terms text, payment_days? int, msme_agreement? text, msme_days? int

**po_version** · id* bigint, po_no text, version int, made_at timestamptz, made_by text, reason? text, snapshot jsonb, document_id? int, sent_at? timestamptz, sent_to? text, acknowledged_at? timestamptz, acknowledged_by? text, ack_via? text, ack_address? text, ack_link_id? bigint, ack_code_id? bigint, ack_email_id? int, ack_sender_auth? jsonb, ack_change_ids? ARRAY, ack_note? text, payment_offer? jsonb, promised_dates? jsonb

**pr_line_allocation** · id* bigint, request_no text, line_no int, seq int, cost_centre_code? text, gl_code? text, project_code? text, qty? num, pct? num, amount num, budget_status? text, checked_on? date

**price_measure** · id* bigint, measure text, part? text, source_type text, source_ref text, source_line int, item_code? text, supplier_code? text, po_no? text, po_line_no? int, on_date date, period text, qty num, unit_price? num, reference_price? num, reference text, amount num, pct? num, basis jsonb, recorded_at timestamptz

**price_record** · id* bigint, supplier_code? text, item_code? text, contract_code? text, uom? text, price? num, min_qty? int, price_basis? text, freight_included? bool, valid_from? date, valid_to? date, lead_days? int, version int, status text, created_by? text, activated_by? text, activated_at? timestamptz, location_code? text, region_code? text

**price_threshold_rule** · id* bigint, category_code? text, version int, effective_from date, effective_to? date, gap_pct num, gap_inr_per_unit num, min_saving_inr num, evidence_max_age_days int, min_sources int, expiry_review_days int, note? text, created_by? text, created_at timestamptz

**product_demand** · id* bigint, kind text, doc_no text, product_code text, customer? text, qty num, need_by? date, period? text, status? text, import_id? bigint, created_at timestamptz, source? text, location_code? text, forecast_revision? int, forecast_recommendation_id? bigint, route? text

**production_order** · id* bigint, order_no text, product_code text, qty num, need_by date, reason? text, location_code text, status text, import_id? bigint, created_at timestamptz, project_code? text, source text, sales_order_no? text

**project** · code* text, name? text, type? text, cost_centre_code? text, budget_amount? num, start_date? date, end_date? date, status? text

**proposal** · id* int, action text, summary text, payload jsonb, proposed_by_type text, proposed_by_id text, proposed_for? text, risk text, required_permission text, document? text, value? num, case_id? int, status text, execution? text, result? jsonb, created_at timestamptz, expires_at? timestamptz, decided_by? int, decided_at? timestamptz, decision_note? text

**purchase_case** · id* int, ref text, state text, title? text, data jsonb, created_at timestamptz, updated_at timestamptz

**quote** · no* text, rfq_no text, supplier_code text, revision int, received_at timestamptz, valid_until? date, payment_terms_code? text, delivery_terms? text, packing_forwarding num, freight num, warranty_months? int, deviations? text, document_ref? text, entered_by? text, channel text, email_id? int, sender_address? text, contact_id? bigint, sender_auth? jsonb, received_on date, remarks? text, insurance num, one_off_charge num, one_off_label? text, freight_included? bool, price_basis text, price_metal? text, price_base_rate? num, price_base_uom? text, min_order_value? num, all_or_none bool

**quote_draft** · id* bigint, rfq_no text, supplier_code? text, email_id bigint, intent? text, status text, reading? jsonb, proposal? jsonb, problems jsonb, assumptions jsonb, confidence? num, model? text, prompt_version? text, quote_no? text, created_at timestamptz, decided_by? text, decided_at? timestamptz, decision_note? text

**quote_line** · quote_no* text, rfq_line_no* int, item_code? text, offered_brand? text, qty? num, moq? num, unit_price num, discount_pct num, gst_rate num, delivery_days? int, deviation? text

**receipt_excess** · id* bigint, gr_no text, po_no text, po_line_no int, qty num, uom? text, hold_id? bigint, status text, task_id? int, proposal_id? bigint, version_made? int, return_no? text, decided_by? text, decided_at? timestamptz, reason? text, created_at timestamptz

**recommendation** · id* int, capability text, kind text, business_key text, workflow_id? int, run_id? int, event_id? bigint, summary text, evidence jsonb, engine_figures jsonb, rule_versions jsonb, basis_hash text, status text, proposal_id? int, created_by text, directed_by? int, decided_by? int, decided_at? timestamptz, decision_note? text, stale_reason? text, superseded_by? int, task_id? int, created_at timestamptz, ai_note? text, ai_note_model? text, ai_note_at? timestamptz

**recovery_claim** · no* text, supplier_code text, po_no text, po_line_no int, return_no text, return_line_no int, qty num, unit_price num, taxable num, cgst num, sgst num, igst num, total num, invoices ARRAY, reason text, status text, debit_note_no? text, raised_by text, raised_at timestamptz

**ref_gst_rate** · id* int, kind text, code_prefix text, description? text, cgst num, sgst num, igst num, effective_from date, effective_to? date, reverse_charge bool, needs_review bool, source? text

**ref_gst_state** · code* text, name text

**ref_holiday** · id* int, holiday_date date, name text, kind text, scope text

**ref_hsn_sac** · code* text, kind* text, level? text, description? text

**ref_load** · id* int, loaded_at timestamptz, files jsonb

**ref_rbi_bank_rate** · effective_from* date, rate_pct num

**ref_tds_section** · id* int, act text, section text, nature? text, payee_type? text, rate_pct? num, rate_no_pan_pct? num, threshold_single? num, threshold_annual? num, base_rule? text, effective_from date, effective_to? date, status? text, new_act_ref? text, charge_basis? text

**ref_uom** · code* text, name text

**region** · code* text, name text, source_owner text

**request** · no* text, requester? text, on_behalf_of? text, department_code? text, ship_to_location text, type text, priority text, project_code? text, created_at timestamptz, need_by? date, channel text, source_ref? text, justification? text, preferred_supplier? text, status text, total_value num, rule_code? text, rule_version? int, decision_reason? text, submitted_at? timestamptz, decided_at? timestamptz, approval_round int, budget_check? jsonb, owner_code? text, legal_entity_code? text, version int, budget_exempt bool

**request_check** · id* bigint, request_no text, kind text, other_request text, similarity num, detail? jsonb, flagged_at timestamptz, override_reason? text, overridden_by? text, overridden_at? timestamptz

**request_line** · request_no* text, line_no* int, item_code? text, free_text? text, attributes? jsonb, qty num, uom? text, base_qty? num, est_price? num, need_by? date, delivery_location? text, cost_centre_code? text, gl_code? text, category_code? text, project_code? text, reason? text, status text, stock_qty? num, est_source? text, cancelled_at? timestamptz, state_declared? text, order_by? date

**request_version** · request_no* text, version* int, status text, round int, rule_code? text, rule_version? int, total_value num, digest text, snapshot jsonb, made_at timestamptz, made_by? text, reason? text, decided_at? timestamptz, decided_by? text

**reservation_post** · mr_line_id* bigint, mr_no text, line_no int, item_code text, location_code text, qty num, state text, erp_ref? text, attempts int, advised_by? text, advised_at timestamptz, posted_at? timestamptz

**rfq** · no* text, buyer? text, request_no? text, category_code? text, created_at timestamptz, due_date date, type text, delivery_terms? text, payment_terms_proposed? text, status text, sent_at? timestamptz, proposal_id? bigint, note? text, min_quotes? int, min_quotes_rule? text, delivery_location? text, kind text, period_from? date, period_to? date, review_task_id? int, confirmed_by? int, confirmed_at? timestamptz, confirmed_via? text, legal_entity_code? text, autopilot_policy_revision? int, autopilot_cutoff? timestamptz, autopilot_closed_at? timestamptz, autopilot_recommendation_id? int, portal_id bigint

**rfq_cost_target** · id* bigint, rfq_no text, rfq_line_no int, recipe_id bigint, last_paid num, last_paid_date date, move_pct num, adjusted num, target num, walk_away num, working text, sources jsonb, applied_by text, applied_at timestamptz

**rfq_counter_offer** · id* bigint, rfq_no text, supplier_code text, round int, base_quote_no text, targets jsonb, sent_by text, sent_at timestamptz, reply_by date, final_round bool, note text, response? text, responded_at? timestamptz, response_quote_no? text, response_email_id? bigint, proposed_terms? jsonb, terms_decision? text, terms_decided_by? text, terms_decided_at? timestamptz, terms_decision_note? text

**rfq_line** · rfq_no* text, line_no* int, request_no? text, request_line_no? int, item_code? text, description? text, qty num, uom? text, need_by? date, period_line_id? bigint

**rfq_supplier** · rfq_no* text, supplier_code* text, email? text, invited_at? timestamptz, send_error? text, reminders_sent int, responded_at? timestamptz, declined bool, decline_reason? text, last_reminded_at? timestamptz, invited_by? text, message_id? text, viewed_at? timestamptz, line_nos? ARRAY

**rfq_walk_away** · id* bigint, rfq_no text, rfq_line_no int, price num, best num, reason text, set_by text, set_at timestamptz

**role_permission** · role* text, action* text

**rule_evaluation** · id* bigint, at timestamptz, key text, version int, input jsonb, output? jsonb, trace? jsonb, actor text, case_ref? text

**rule_table** · id* int, key text, version int, status text, jdm jsonb, note? text, created_by text, created_at timestamptz, published_at? timestamptz

**sanction_entry** · id* bigint, name? text, country? text, list_name? text, listed_on? date, aliases? text

**serial_number** · item_code text, serial text, gr_no text, po_no text, po_line_no int, created_at timestamptz, id* bigint, status text, return_no? text

**service_entry** · no* text, po_no text, po_line_no int, period_from? date, period_to? date, basis text, value num, qty_accepted num, amount_accepted num, accepted_by text, accepted_on date, via text, remarks? text, posted_by text, created_at timestamptz, status text, reversed_on? date, reversed_by? text, reversal_reason? text, reversal_proposal_id? bigint

**setup_change** · id* bigint, at timestamptz, by_user text, area text, key text, old_value? jsonb, new_value? jsonb, reason text, approved_by? text, prev_hash text, row_hash text

**setup_change_notice** · change_id* bigint, status text, message_id? text, director? text, problem? text, created_at timestamptz, updated_at timestamptz

**small_decision_rule** · id* bigint, kind text, code text, version int, limits jsonb, note? text, effective_from date, effective_to? date, created_by text, created_at timestamptz

**sod_review** · month* text, reviewed_by text, reviewed_at timestamptz, note? text, counts jsonb, scope* text

**sod_rule** · id* bigint, code text, version int, duty_a text, duty_b text, mode text, note? text, effective_from date, effective_to? date, created_by text, created_at timestamptz

**sourcing_decision** · id* bigint, request_no text, line_no int, method text, supplier_code? text, contract_code? text, price? num, uom? text, lead_days? int, price_valid_to? date, rfq_no? text, reason text, decided_at timestamptz, route? text, route_rule? text, checks? jsonb, line_value? num, window_value? num, min_quotes? int, decided_on? date, needs_agreement bool, proposal_id? bigint, price_record_id? bigint, path_case? text, path_confirmed_by? int, path_recommendation_id? int

**stock_check** · id* bigint, no text, mr_no text, as_of date, trigger text, status text, confirmed_by? text, confirmed_at? timestamptz, correction_reason? text, rule_version? text, created_at timestamptz, submit_after? bool

**stock_check_line** · id* bigint, check_id bigint, mr_line_id bigint, item_code text, location_code text, uom text, need_by date, need_qty num, issued_qty num, reserved_qty num, usable num, quarantine num, blocked num, safety num, free num, timely num, late num, from_stock num, uncovered num, counted_qty? num, correction_reason? text, from_incoming num, stock_as_of? date, excluded_qty num, excluded_reason? text

**stock_count_proposal** · id* bigint, check_id? bigint, mr_no? text, mr_line_id? bigint, item_code text, location_code text, uom? text, books_qty num, counted_qty num, difference num, reason text, status text, proposed_by text, proposed_at timestamptz, decided_by? text, decided_at? timestamptz, decision_note? text

**stock_hold** · id* bigint, item_code text, location_code text, quality text, qty num, left_qty num, reason text, reference? text, source text, import_id? text, gr_no? text, gr_line_no? int, parent_id? bigint, held_by text, held_at timestamptz, closed_at? timestamptz, closed_by_doc? text

**stock_lot** · id* bigint, item_code text, location_code text, batch_no text, mfg_date? date, expiry_date? date, gr_no? text, gr_line_no? int, status text, released_by? text, released_at? timestamptz, certificate_no? text, certificate_document_id? bigint, certificate_verified_by? text, certificate_verified_at? timestamptz, created_at timestamptz, source_lot_id? bigint

**stock_movement** · id* text, item_code text, location_code text, date date, type text, qty num, unit_cost? num, cost_centre_code? text, ref_doc? text, source text, quality text, lot_id? bigint

**stock_opening** · item_code* text, location_code* text, qty? num, unit_cost? num, as_of? date

**store** · code* text, name text, location_code text, kind text, is_default bool, active bool, source_owner text, created_at timestamptz

**supplier** · code* text, legal_name? text, trade_name? text, legal_form? text, pan? text, pan_status? text, gst_reg_type? text, gstin? text, state_code? text, e_invoice_applicable? bool, hsn_digits? text, msme_category? text, udyam_no? text, msme_agreement? bool, agreed_payment_days? int, payment_terms_code? text, tds_section_default? text, lower_tds_rate? num, lower_tds_valid_to? date, lower_tds_limit? num, reverse_charge? text, status? text, turnover_band? text, registered_by? text, invited_by? text, identity_checked_by? text, identity_checked_at? timestamptz, identity_method? text, identity_document_ids? ARRAY, identity_note? text, source_owner text

**supplier_address** · id* bigint, supplier_code? text, type? text, gstin? text, address? text, city? text, state_code? text, pincode? text

**supplier_bank_account** · id* bigint, supplier_code? text, bank_code? text, account_no? text, ifsc? text, verified? bool, verified_on? date, submitted_by? text, verification_method? text, evidence_document_id? bigint, verified_by? text, verified_at? timestamptz, holder_name? text, changed_on? date

**supplier_bank_candidate** · id* bigint, supplier_code text, account_no text, ifsc text, submitted_by text, channel text, evidence_document_id? bigint, reason text, status text, submitted_at timestamptz, decided_at? timestamptz, decided_by? text, account_id? bigint, legacy_proposal_id? int

**supplier_category** · supplier_code* text, category_code* text, approved_from? date

**supplier_category_scope** · id* bigint, supplier_code text, category_code text, location_code? text, region_code? text

**supplier_chase** · id* bigint, po_no text, kind text, how text, sent_at timestamptz, task_id? bigint, po_version? int, ordinal? int, policy_revision? int, message_id? text

**supplier_contact** · id* bigint, supplier_code? text, name? text, role? text, email? text, phone? text, is_primary? bool

**supplier_document** · id* bigint, supplier_code? text, doc_type? text, number? text, issued_on? date, expires_on? date, verified? bool, added_by? text, verified_by? text, verified_at? timestamptz

**supplier_flag** · id* bigint, supplier_code text, kind text, other_ref? text, detail? text, raised_at timestamptz, cleared_by? text, cleared_at? timestamptz, clear_reason? text

**supplier_invitation** · id* bigint, name text, email text, category_code text, invited_by text, invited_at timestamptz, status text, supplier_code? text, submitted_at? timestamptz, more_message? text, more_asked_by? text, more_asked_at? timestamptz, rejected_by? text, rejected_at? timestamptz, reject_reason? text

**supplier_link** · id* bigint, po_no text, supplier_code text, purpose text, po_version int, issued_at timestamptz, expires_at timestamptz, used_at? timestamptz, used_for? text, sent_to? text

**supplier_message** · id* bigint, email_id bigint, linked_type text, linked_ref text, supplier_code? text, kind? text, status text, reading? jsonb, action? text, task_id? bigint, reply_draft? text, confidence? num, model? text, prompt_version? text, created_at timestamptz

**supplier_portal_policy_version** · revision* int, effective_from date, policy jsonb, finance_review_sla_hours int, created_by? bigint, created_at timestamptz, reason text

**supplier_portal_quote_draft** · id* bigint, supplier_code text, rfq_no text, rfq_revision int, author bigint, revision* int, state text, file_id? bigint, lines jsonb, issues jsonb, evidence jsonb, quote_id? text, policy_revision int, valid_until? date, remarks? text, payment_days? int, freight_included? bool, freight? num, warranty_months? int, packing_forwarding? num, insurance? num, one_off_charge? num, one_off_label? text, price_basis? text, price_metal? text, price_base_rate? num, price_base_uom? text

**supplier_portal_rate_hit** · bucket text, hit_at timestamptz

**supplier_portal_session** · id* bigint, user_id bigint, principal_revision int, token_hash text, issued_at timestamptz, expires_at timestamptz, revoked_at? timestamptz, policy_revision int

**supplier_portal_submission** · id* bigint, supplier_code text, kind text, slot text, author text, revision int, state text, protected_fields jsonb, evidence_file_id? bigint, bank_candidate_id? bigint, submitted_at timestamptz, policy_revision int, task_id? bigint, decision_by? bigint, decided_at? timestamptz, reason? text

**supplier_portal_user** · id* bigint, supplier_code text, contact_id bigint, canonical_email text, enabled bool, revision int, created_by bigint, created_at timestamptz

**supplier_portal_write** · principal* text, route* text, idempotency_key* text, payload_hash text, result jsonb

**supplier_registration_link** · id* bigint, invitation_id bigint, kind text, sent_to text, issued_at timestamptz, expires_at timestamptz, used_at? timestamptz, superseded_at? timestamptz

**supplier_return** · no* text, supplier_code text, location_code text, status text, source text, reason text, challan? text, vehicle? text, dispatched_on? date, created_by text, dispatched_by? text, task_id? int, created_at timestamptz

**supplier_return_line** · return_no* text, line_no* int, item_code? text, description? text, qty num, uom? text, quality text, hold_id? bigint, gr_no? text, po_no? text, po_line_no? int, unordered_no? text, counted bool, serials jsonb, unit_cost? num, outcome? text, outcome_by? text, outcome_at? timestamptz, claim_no? text

**supplier_review_check** · id* bigint, supplier_code text, kind text, code text, result text, found text, goes_to? text, evidence_document_id? bigint, done_by? text, done_at timestamptz

**supplier_selection_rule** · id* bigint, version int, effective_from date, effective_to? date, method text, weight_price num, weight_delivery num, weight_quality num, weight_payment_terms num, tie_break text, input_credit bool, note? text, created_by? text, created_at timestamptz, split_min_saving_pct num, max_suppliers int

**supplier_status_history** · id* bigint, supplier_code? text, at? timestamptz, from_status? text, to_status? text, reason? text, by_user? text

**supply_peg** · id* bigint, po_no text, po_line_no int, item_code text, location_code text, mr_no text, mr_line_id bigint, qty num, pegged_by text, pegged_at date, created_at timestamptz

**supply_risk** · task_id* int, po_no text, mr_no text, location_code text, lines jsonb, buffer_days int, outcome? text, note? text, closed_by? text, closed_at? timestamptz

**task** · id* int, case_id? int, kind text, title text, assignee int, status text, sla_hours num, due_at timestamptz, escalation_chain jsonb, escalation_level int, payload? jsonb, created_at timestamptz, completed_at? timestamptz, completed_by? int, case_key? text, step? text, resolution? text, priority text

**tds_entry** · id* bigint, invoice_no? text, payment_no? text, section text, base num, rate num, amount num, booked_on date, quarter text, section_code? text, ref_tds_section_id? int, status text, proposed? jsonb, confirmed_by? text, confirmed_at? timestamptz, change_reason? text

**tolerance** · id* bigint, key? text, value? text, category_code? text, note? text, version int

**tolerance_version** · version* int, effective_from date, effective_to? date, note? text, created_by? text, created_at timestamptz

**touchless_rule** · id* bigint, version int, effective_from date, effective_to? date, value_limit? num, price_pct num, note? text, created_by? text, created_at timestamptz

**unordered_receipt** · no* text, supplier_code text, item_code text, qty num, uom? text, location_code text, reason text, challan? text, serials jsonb, received_by text, posted_by text, received_on date, status text, proposal_id? bigint, decided_by? text, decided_at? timestamptz, decision_note? text, po_no? text, gr_no? text, returned_on? date, return_ref? text, created_at timestamptz, return_no? text

**uom_conversion** · item_code* text, from_uom* text, to_uom* text, factor? num

**user_limit** · id* int, user_id int, document text, category_code? text, location_code? text, max_value num

**user_profile** · user_id* int, display_name text, role text, created_at timestamptz

**user_role** · id* int, user_id int, role text, scope_location? text, scope_department? text

**vendor_statement** · id* bigint, supplier_code text, period_from date, period_to date, file_name? text, file_hash text, lines int, matched int, amount_differs int, only_theirs int, only_ours int, imported_by text, imported_at timestamptz

**vendor_statement_line** · id* bigint, statement_id bigint, row_no? int, doc_date? date, doc_type text, doc_no? text, their_amount? num, our_ref? text, our_amount? num, difference? num, outcome text, reason text, flag? text, note? text, resolved_by? text, resolved_at? timestamptz

**workflow** · id* int, kind text, business_key text, capability text, status text, basis_hash? text, first_event_id? bigint, last_event_id? bigint, run_id? int, task_id? int, created_at timestamptz, updated_at timestamptz, closed_at? timestamptz, close_reason? text
