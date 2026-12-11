# Data dictionary (version 2)

The single reference for every table the platform stores and the generator produces. The backend's Pydantic models are built from this file; the generator imports those models.

**Types:** `code` readable key · `text` · `int` · `money` (2 decimals, text in CSV) · `qty` (3 decimals) · `pct` (percent, up to 3 decimals) · `date` (YYYY-MM-DD) · `ts` (ISO timestamp +05:30) · `bool` · `enum(...)` · `json` · `→table` reference by code.

**Every table** also has `created_at`, `created_by`, `updated_at`. One database per client, so there is no client column.

**Who fills it:** **R** = real reference data · **G** = generator · **S** = produced by the running system (not generated; listed so nothing is forgotten).

---

## A. Reference data (R, shared by all clients)

| Table | Columns | Used by |
|---|---|---|
| gst_state | code, name | GSTIN checks, tax split |
| uqc_unit | code, name | units on items and invoices |
| hsn_sac | code, kind enum(goods,service), description | item master, invoice checks |
| gst_rate | hsn_pattern (code, range or chapter), exclusions, kind, rate_pct, cess_pct, itc_condition, reverse_charge, effective_from, effective_to, source | tax on PO and invoice (FR25), the 22 Sep 2025 change |
| holiday | date, name, scope (central or state code) | business calendar, SLAs, due dates |
| tds_section | act enum(1961,2025), section, new_act_ref (the Income-tax Act 2025 reference, empty until set), nature, payee_type, rate_pct, rate_no_pan_pct, threshold_single, threshold_annual, base_rule (the rule in words), charge_basis enum(entire amount, excess over threshold), effective_from, effective_to | TDS (FR26). The section, rates, thresholds, charge basis and label are read from here; nothing is held in code. The label of a booking is the section on a 1961 row, `<new_act_ref> [<section>]` on a 2025 row, and `<section> (new-Act reference not yet set)` on a 2025 row with no reference. A change is a new row (or edited cell) in `data/reference/tds_sections.csv`, loaded with the reference loader |
| rbi_bank_rate | rate_pct, effective_from | MSME interest (FR44) |
| compliance_parameter | key, value, effective_from, source | e-invoice turnover limit, e-way bill limit, HSN-digit rule, invoice-number length |
| bank | code, name, ifsc_prefix | valid-format supplier and company bank details |
| pincode | pincode, district, state_code | addresses consistent with state |

## B. Master data (G, one set per client)

### B1. Organisation

**company** · legal_name, short_name, pan, cin, registered_address, turnover_band enum(<5cr,5-10cr,10-500cr,>500cr), fy_start_month int, currency, logo_ref, letterhead_text, operating_profile enum(manufacturing_erp,manufacturing_standalone,services_trading) · *switches: TDS on goods, e-invoice duty for our own sales (not used), document headers; the operating profile decides what the company must set up before go-live (`platform/profiles.py`: mandatory, optional or hidden per area, WP2)*

**legal_entity** · code, legal_name, pan, cin, gstin, state_code, registered_address, currency, fy_start_month, active · *the company that issues and receives the documents; exactly one per company in Phase 1 (Q1), kept in step with `company` by a trigger. Every request, quotation request, order, invoice and payment carries its code (`legal_entity_code`), filled by the database when the writer names none, so it cannot be forgotten*

**company_bank_account** · code, bank_code, account_no (fictional), ifsc, purpose enum(payments,receipts), payment_file_format enum(generic_csv,bank_specific) · *payment file (P1), bank reconciliation*

**gst_registration** · gstin, state_code, legal_address, pincode, is_default · *buyer GSTIN on PO and invoice must match the delivery state*

**location** · code, name, type enum(plant,office,store) (a semantic kind, never a display label), gstin →gst_registration, address, city, state_code, pincode, is_stock_location, working_days (e.g. Mon-Sat), receiving_hours, holiday_scope (central + state), head_user →user (the plant or office head; approver role source `location_head`), region_code →region · *ship-to, stock, calendar*

**store** · code, name, location_code →location, kind enum(warehouse,yard,consignment), is_default, active, source_owner · *a warehouse inside a place: one default store under every place with `is_stock_location`, made by a trigger; the flag keeps working and stock still moves by the place. Bins are Phase 2*

**region** · code, name · *a named group of locations; a location is in at most one (D44). A supplier approval or a contract price limited to a region applies at its locations only*

**department** · code, name, head_user →user

**cost_centre** · code, name, department_code, location_code, owner_user, active

**org_unit** · code, name, type enum(company,division,plant,office,store,location,department,cost_centre,team), parent_code →org_unit, location_code | department_code | cost_centre_code (at most one), active, source_owner · *the tree the company's places, departments and cost centres hang on (WP1): `ORG` is the company, `LOC-<place>`, `DEPT-<department>` and `COST-<cost centre>` are made by a trigger from the master row they stand for, so a place and a set of people are never the same unit and a reporting line has any depth*

**display_label** · term, singular, plural, note, updated_by, updated_at · *the company's own word for each canonical term (supplier, purchase request, request for quotation, location, department, cost centre, store, ...); read only through `platform/labels.py` by the screens and the documents, never by a rule or formula*

**gl_account** · code, name, type enum(asset,inventory,expense,liability), is_capex, is_tax_account, parent_code

**project** · code, name, type enum(capex,internal), cost_centre_code, budget_amount, start_date, end_date, status enum(open,closed) · *capital spend goes to capital work in progress by project*

**number_series** · document_type, location_code, fy, prefix, next_no · *PO, request, GRN and payment numbering per unit and year*

### B2. People and control

**user** · code, employee_no, name, designation, email, phone, department_code, location_code, manager_code, approval_limit money, notify_by enum(email,in_app,both), active

**user_role** · user_code, role enum(requester,approver,buyer,store,ap,finance,admin,supplier_portal), scope_location, scope_department

**delegation** · from_user, to_user, start_date, end_date, reason, covers[] enum(approvals,stock_check,draft_requests) · *what the deputy stands in for while the range runs; a row made before `covers` existed stands in for approvals. The deputy acts with the delegator's roles, so the delegator's place and department still limit it, and the audit row keeps whose work it was (WP3)*

**approval_rule** · rule_code, document enum(request,po,po_amendment,price_variance,payment_run,payment_run_cosign,advance,non_po_invoice,supplier_activation), min_value, max_value, category_code|ANY, department_code|ANY, spend_type enum(opex,capex,ANY), location_code|ANY, approver_chain (e.g. `manager>dept_head>director`, `+cfo`), version, effective_from · *the most specific row whose chain does not start with `+` gives the chain (a named dimension earlier in the setting `approval_precedence`, default `category>department>location>spend_type`, outweighs all later ones; two equal rules are refused); every fitting `+` row adds its roles at the end. A `payment_run_cosign` row names who also signs a run when no signer is free of an item's duties (Apex PAY-C1: the Manager; above Rs 5 L the Manager signs the run anyway, so it adds no one)*

**sod_rule** · code, version, duty_a, duty_b, mode enum(block,needs_independent,allowed_logged), note, effective_from, effective_to, created_by, created_at · *which pairs of duties one person may hold on a case (owner 12 Dec). Pairs: each payer duty (requester, request_approver, po_maker, po_approver, receiver, service_confirmer, invoice_approver, advance_requester, bank_changer) with `payer`, and requester with receiver. `needs_independent`: a payment item (each invoice, each advance) is paid only when a signer of its run holds none of its duties; `allowed_logged`: allowed, each use an audit row `sod.exception` (a receipt needs a reason), and only for request approval with paying and the requester with receiving: no row can drop the independent signer. A pair with no row in force is blocked; two rows of one pair never overlap in dates (trigger `sod_rule_no_overlap`). A company with history before 0301 keeps it on an all-`block` version until the day before the migration. The hard blocks (`platform/sod.py` HARD_BLOCKS) are code, not rows*

**sod_review** · month (YYYY-MM), reviewed_by, reviewed_at, note, counts · *a month the Manager (permission `sod.review`) marked reviewed after reading its list: exceptions, runs one person signed alone, payments to suppliers created or with a bank change within `sod_review_new_supplier_days` (30) days, unmatched bank lines*

**budget** · cost_centre_code, gl_code, project_code (optional), period (YYYY-MM), amount, version, policy enum(warn,block), location_code, kind enum(plan,adjustment), reason, proposal_id · *a row is held by a cost centre or, with location_code and no cost centre, by a location as a whole; an adjustment row is written only when another holder of budget.manage approves it*

**budget_period_lock** · period (YYYY-MM), locked_by, locked_at, reason · *a locked month is frozen: no actual is booked in it and no budget row for it is added*

**forward_buy_rule** · category_code, item_code, location_code (with an item only), version, effective_from, effective_to, enabled, min_gap_pct, min_trend_months, max_cover_months, holding_cost_pct_month, min_net_saving_inr, shelf_life_months, storage_max_qty, note · *the company row has every value; a narrower row restates only what it changes and inherits the rest; versions are numbered per scope*

**setting** · key, value · *auto_approve_limit, budget_policy, working Saturday rule, default RFQ response days, reminder intervals, cost_of_capital_pct, default service level, duplicate-check window, autonomy levels*

**document_template** · code, type enum(po_pdf,rfq_email,po_email,reminder,ack_request,invoice_query,payment_advice,approval_request,alert), version, subject, body (with slots) · *templates replace AI-written text (decision D20)*

**terms_template** · code, type enum(po_goods,po_service,po_capex,rfq), version, text · *terms printed on PO and RFQ*

### B3. Catalogue

**category** · code, name, parent_code, kind enum(goods,service), default_gl, stocked, capex, min_quotes, buyer_user, approval_category, spec_template json (required attributes), required_supplier_docs (list), inspection_required, default_tds_section, reverse_charge_default, sac_or_hsn_hint

**item** · code, name, description, category_code, kind, brand, manufacturer, mpn (manufacturer part no.), base_uom, purchase_uom, pack_size, moq, hsn_sac, gst_rate_override, standard_price money, last_price money, attributes json (per spec_template), abc_class enum(A,B,C), stocked, capex, inspection_required, serialised (one serial number per unit on receipt), hazardous, shelf_life_days (days the item keeps; NULL means no limit), active

**uom_conversion** · item_code, from_uom, to_uom, factor qty

**item_substitute** · item_code, substitute_code, note · *supplier offers an alternate (AG02), intake suggestions*

**item_location** · item_code, location_code, reorder_policy enum(none,rop,minmax), reorder_point, safety_stock, min_qty, max_qty, service_level_pct, lead_days_override · *planning (P3); netting (P1)*

### B4. Suppliers

**supplier** · code, legal_name, trade_name, legal_form enum(pvt_ltd,public_ltd,llp,partnership,proprietorship), pan, pan_status enum(operative,inoperative), cin_llpin, gst_reg_type enum(regular,composition,unregistered), turnover_band, e_invoice_applicable, hsn_digits enum(4,6), msme_category enum(micro,small,medium,none), udyam_no, msme_agreement bool, agreed_payment_days, payment_terms_code, tds_section_default, lower_tds_rate, lower_tds_valid_to, lower_tds_limit, reverse_charge, status enum(draft,active,blocked,prospect), blocked_reason, website, registered_by (who registered a prospect), invited_by (the buyer who first invited it), identity_checked_by, identity_checked_at, identity_method (one of the setting `identity_check_methods`), identity_document_ids, identity_note · *a prospect (D-03) may be invited and quote; its quote counts only after an identity check by a person other than its registerer or inviter and with no open flag; it is activated by the usual proposal*

**supplier_address** · supplier_code, type enum(registered,dispatch,billing), gstin (a supplier can hold one per state), address, city, state_code, pincode · *the dispatching GSTIN decides IGST vs CGST+SGST*

**supplier_contact** · supplier_code, name, role enum(sales,accounts,dispatch,owner), email, phone, is_primary

**supplier_bank_account** · supplier_code, bank_code, account_no (fictional; lists show the last four digits), ifsc, verified bool, verified_on, submitted_by (who entered it or asked for the change: never its verifier), verification_method (one of the setting `bank_verification_methods`), evidence_document_id (the proof), verified_by, verified_at · *a new account is unverified and never put in a payment run until Finance verifies it (D61)*

**supplier_bank_candidate** · supplier_code, account_no, ifsc, submitted_by, channel (`staff` or `portal`), evidence_document_id (the cancelled cheque or bank letter), reason, status (`pending`, `live`, `superseded`), submitted_at, decided_at, decided_by, account_id (the account it became), legacy_proposal_id (a bank-change proposal it replaced) · *a new bank account for a supplier in use: one pending per supplier; the verified account stays the one paid until Finance makes the candidate live, alone, in one step (D61)*

**bank_details_link** · invoice_no, payment_no (the payment the bank returned), supplier_code, sent_to, asked_by, issued_at, expires_at, used_at, candidate_id (the pending bank change it made) · *a signed link Finance emails a supplier to give new bank details after a returned payment; works once, and what the supplier enters waits for the call-back check like any bank change (11 Dec)*

**supplier_category** · supplier_code, category_code, approved_from · *for a prospect: the category it may be invited for, not an approval*

**supplier_category_scope** · supplier_code, category_code (→supplier_category), location_code or region_code (exactly one) · *no rows: approved everywhere; rows: only at those locations and regions (D44). Changed through the proposal `supplier.approve_category` (permission `supplier.activate`, never the asker)*

**supplier_flag** · supplier_code, kind enum(same_contact,same_address,same_domain,staff_contact,blocked_match,same_quote), other_ref (the other supplier or staff member), detail, raised_at, cleared_by, cleared_at, clear_reason · *a possible conflict for independent review (D-03 R8), never a verdict; an open flag keeps a prospect's quote from counting, and two suppliers an open flag links count as one*

**supplier_invitation** · name, email, category_code, invited_by (the person who invited), invited_at, status enum(invited,received,more_requested,rejected), supplier_code (made when the form is sent), submitted_at, more_message, more_asked_by/at, rejected_by/at, reject_reason · *one case per invited supplier (owner, 12 Dec): the Buyer invites, the supplier fills the form on a one-time link, Finance checks, the Manager approves; the inviter never checks it*

**supplier_registration_link** · invitation_id, kind enum(invite,more), sent_to, issued_at, expires_at (14 days), used_at, superseded_at · *each emailed link; it works once and a newer link replaces the older ones*

**supplier_review_check** · supplier_code, kind enum(auto,finance), code, result enum(passed,flag,done), found, goes_to (`Manager` for a flag), evidence_document_id, done_by, done_at · *the free automatic checks (rerun after each submission; a flag goes to the Manager with the approval, never blocks Finance) and Finance's own four (GST portal lookup, PAN status, Udyam verify with a screenshot each, the bank call-back)*

**supplier_bank_account.holder_name** · *the account holder the supplier gave on its form; the automatic check compares it with the legal name*

**supplier_document** · supplier_code, doc_type enum(gst_cert,pan,udyam,msme_agreement,iso,licence,insurance,lower_tds_cert,cancelled_cheque), number, issued_on, expires_on, verified, file_ref

**supplier_status_history** · supplier_code, at, from_status, to_status, reason, by_user

**sanction_entry** · name, country, list_name, listed_on · *small fictional list to test screening (P2)*

**payment_terms** · code, name, days, baseline enum(invoice_date,receipt_date,acceptance_date), advance_pct, discount_pct, discount_days

### B5. Prices and rules

**contract** · code, supplier_code, type enum(rate_contract,service_contract,annual_maintenance), valid_from, valid_to, max_value, payment_terms_code, delivery_terms enum(for_destination,ex_works,door_delivery), freight_terms, warranty_months, sla_text, status enum(draft,active,expired,terminated), created_by (never activates it)

**price_record** · supplier_code, item_code, contract_code (optional), uom, price, min_qty (quantity break), price_basis enum(ex_works,for_destination), freight_included, valid_from, valid_to, lead_days, version, status enum(draft,active,withdrawn), created_by, activated_by, activated_at. A contract price is a version (D48): entered as a draft, used only once someone who neither stored the contract nor entered a price of that version activates it (with the contract, or on an active contract through a proposal); from its first day it ends the version in force the day before. Two contract prices of one supplier for the same item, unit and quantity break never apply on the same day in a place both cover. A price may carry one location_code or one region_code (none: everywhere) and is never used outside it (D44)

**tolerance_version** · version, effective_from, effective_to, note, created_by, created_at · *the tolerance set is versioned as a whole (task 3.2); version 1 is the company's set from 2000-01-01; a change makes the next version from a date, ending the one in force the day before*

**tolerance** · version →tolerance_version, key enum(price_pct,price_abs,qty_pct,tax_line_abs,small_diff_abs,receipt_over_pct,supplier_change_pct,supplier_date_days,supplier_price_pct), value, category_code|ANY · *an invoice is judged under the version in force on its received date, a receipt under its business date, a supplier change under the day the buyer decides; `match_result`, `invoice` and `goods_receipt` keep `tolerance_version`*

**price_threshold_rule** · category_code (empty: the company), version, effective_from, effective_to, gap_pct, gap_inr_per_unit, min_saving_inr, evidence_max_age_days, min_sources, expiry_review_days, note, created_by, created_at · *when a contract price above the market opens a strategic review (D41, task 12.5); a category row may only be stricter; the default (5%, Rs 10 a unit, Rs 25,000 saving, 45 days, 1 source, 60 days before expiry) needs validating with each company (O2)*

**market_benchmark** · item_code, price (per uom, before GST), uom, basis enum(delivered,ex_works), effective_date, region_code (empty: national), source_kind enum(index,price_list,market_survey,other), source_name, source_ref, document_id, note, status enum(unverified,verified,rejected), entered_by, entered_at, verified_by, verified_at, verify_note, rejected_reason, replaces · *evidence only (D52): never an estimate, a route, a quote ranking or an order price. Counts only when verified by someone other than its enterer, no older than the rule's freshness limit, for the region and in a convertible unit. A verified record is never edited: a correction replaces it*

**stock_opening** · item_code, location_code, qty, unit_cost, as_of

## C. Transactions (G for history; S once the platform runs)

### C1. Requests and approvals

**request** · no, requester, on_behalf_of, owner_code (the person who answers for a request the platform raised: the head of the department it was raised for), department_code, ship_to_location, type enum(goods,service,capex), priority enum(normal,urgent,emergency), project_code, created_at, need_by, channel enum(form,email,chat,planning), source_ref (email id), justification, preferred_supplier, status enum(draft,submitted,approved,rejected,returned,cancelled,closed), total_value

**request_line** · request_no, line_no, item_code (blank for free text), free_text, attributes json, qty, uom, est_price, est_source, need_by, delivery_location, cost_centre_code, gl_code, category_code, project_code, status enum(open,sourcing,ordered,cancelled)

`est_price` is the same estimate whoever raised the request (the form, the plain-words intake, replenishment, the store check): the contract price in force for the quantity, else the last price paid (the latest order that is not a draft and not cancelled), else the item's standard price; `est_source` says which, in words (`contract CNT-0001`, `last price paid on PO-...`, `standard price`), and the request page shows it.

In the platform, `request_line` also has `base_qty` (the quantity in the stock unit, so open requests count as stock on the way) and `reason` (why a planning line was raised). A request raised by replenishment has channel `planning` and no requester; so does one the store check raises for what a material request is short of, whose `source_ref` is the material request number (`MR-...`), each line priced at the estimate (contract price, else last price paid, else standard price), and two such requests for different material requests are never flagged as repeats of each other. A request the platform raises keeps `owner_code`, the head of the department it was raised for (the request's own department, else the setting `replenishment_department`), who is told when the store confirms what is short and the request is ready to submit. `number_counter` holds the last number used per document type, location and financial year; the format of each series is the `number_series` master.

**approval_event** · document, document_no, step, approver, on_behalf_of (delegation), action enum(approved,rejected,returned,delegated,auto_approved,escalated), at, comment, rule_code

In the platform the approval trail is `approval_step` (request_no, round, step, role, approver, delegate, status, acted_by, acted_at, comment, task_id): one row per person who has to act, one round per submission, so a returned request starts a new round. `request` also carries `rule_code`, `rule_version`, `decision_reason`, `submitted_at`, `decided_at` and `approval_round`, so every decision can be repeated against the rule version it used. `approver_role` says how a role named in a chain becomes a person: the requester's manager, the department's head, the head of a named department, or the holder of a designation. Audit rows carry the actions `request.submit`, `request.auto_approve`, `request.approve`, `request.reject` and `request.return`.

Email approvals (plan step 4, D36). Each `approval_step` also keeps the rule row behind it (`rule_id`, `rule_code`, `rule_version`) and `route_reason`, why it came to this person in words; `opened_at` (the step became this person's turn) and `reminded_at`. When a step opens the person gets an email (a template, no model) with the lines, the estimated total, the budget, why, and approve / reject / return links (signed, one step, one person, work once, expire in 7 days; reject and return ask for a reason; audit `request.approval_email`, never the link). One reminder goes after `approval_reminder_days` working days (default 1, audit `request.remind` by `approval-reminder`); after `approval_escalation_days` (default 2) the task moves to the approver's manager, else the next approver, never the requester, who may then decide too (`request.escalate`) and gets the email. Both count working hours on the business calendar with holidays. Every decision from a link (approve, reject, return) needs a one-time code emailed to the login the link names, at any value (D-07, block 4); the page and the email also link to the request in the app, where the approver signs in instead (`approval_otp_above`, default 500000.00, now governs only the order approval code): `one_time_code` (purpose, ref, user_id, code_hash (HMAC, never the code), created_at, expires_at (10 minutes), attempts (5 at most), status open/used/replaced/expired/locked, used_at), audited as `otp.issue`, `otp.wrong`, `otp.expired`, `otp.use`. An approver names a deputy for a date range (`delegation`, `delegation.create`/`delegation.remove`); a step that opens while the approver is away goes to the deputy, who must be able to approve and never decides their own request. A purchase order step that opens sends the same kind of email (audit `po.approval_email`; the link names the order version, so a revision refuses it); sending an order back makes it a draft for its buyer (`po.return`; the step is `cancelled` with the comment "Sent back: <reason>"). Every approval email replies to `approval+<kind>.<no>.<round>.<step>[.<version>]+<company>@domain` (`email_message.linked_type` `approval`): a reply "Approve", "Reject <reason>" or "Send back <reason>" from the approver or deputy, whose sender our mail server confirmed (`email_message.auth` verdict pass), while the step waits and the amount is at or below `approval_otp_above`, decides it through the same service (via `email reply`, step comment "Approved by email reply"); every reply is audited as `approval.email_reply` with its outcome.

A request is taken back and ended by its requester, not only by an approver. `request.withdraw` puts a request waiting for approval back to `draft` (its open steps and the approvers' tasks are cancelled, the next submission starts a new round); `request.cancel` ends a draft, returned, waiting or approved request with a reason, as long as the buyer has not started buying it (`sourcing_decision` or a line in `sourcing`/`ordered`), and its open lines become `cancelled`; `request.copy` makes a new draft in the copier's name with the same lines (a cancelled request is copied whole, a live one without its struck-out lines), the date needed moved to a week from today unless one is given, and `source_ref` `copy:<number>`. Only the requester may withdraw or cancel (permission `request.cancel_own`); a restock request nobody raised is cancelled by a buyer (`replenishment.run`). The requester is told, in the app and by email, when the request is approved (also when it approves itself), rejected or returned, and an approver whose step was open is told when it is withdrawn or cancelled; an automatic restock request has no requester and tells nobody.

### C2. Sourcing

**rfq** · no, buyer, created_at, due_date, type enum(commercial,combined), weights json, delivery_terms, payment_terms_proposed, terms_version, status enum(draft,sent,closed,award_proposed,awarded,cancelled), kind enum(operational,period), period_from, period_to, review_task_id, confirmed_by, confirmed_at, confirmed_via, sent_at, delivery_location (one RFQ per category and delivery location, D44), min_quotes and min_quotes_rule (kept when the RFQ is made, e.g. `category RAW`, `setting min_quotes_default` or a buying route version; every reader uses them, D-03 R12)

**rfq_line** · rfq_no, line_no, request_no, request_line_no, item_code, description, attributes json, qty, uom, need_by

**rfq_supplier** · rfq_no, supplier_code, invited_at, reminders_sent int, responded_at, declined bool, decline_reason

**rfq_counter_offer** · One row per RFQ, round and supplier. It holds the quote revision the buyer negotiated, unit targets before GST by item, the buyer, sending time, reply-by business date and optional best-and-final flag and note. The supplier can accept the target, submit revised unit prices or decline and keep its last offer. A new price creates a quote revision with the other terms copied from the base quote. An awarded negotiated item records its first quoted unit price and the difference at the awarded quantity for the Savings report. Company setting `rfq_negotiation_rounds` defaults to 2.

**quote** · no, rfq_no, supplier_code, revision int, received_at, valid_until, payment_terms_code, delivery_terms, packing_forwarding money, freight money, insurance money, one_off_charge money (tooling or a pattern, charged once) and one_off_label, freight_included bool (the supplier pays the freight; null when not said), price_basis enum(firm,linked) with price_metal, price_base_rate money and price_base_uom when linked to a metal's price, taxes_extra bool, warranty_months, deviations, document_ref

**quote_line** · quote_no, rfq_line_no, item_code, offered_brand, qty, moq, unit_price, discount_pct, gst_rate, delivery_days, deviation

**award** · rfq_no, rfq_line_no, supplier_code, quote_no, qty, price, reason, reason_code enum(earlier_delivery,quality_concern,cannot_supply_full,commercial_terms,other) (why the buyer chose a supplier other than the recommended one; `reason` then reads the code's words and the note), overridden bool, by_user, at, split bool, selection_rule, conditional bool (a checked prospect: no order until it is active), lapsed_at, lapse_reason (not activated within `prospect_qualification_days` working days, or its activation rejected; nothing is awarded to anyone else automatically), awarded_on (the business date of the award: the deadline counts from it)

Supplier selection (plan step 6, P1-34). A quote is dropped when it fails a must-have, each with its reason: delivered after the need-by date (on the date is on time), expired (valid until today still counts), a minimum order above the quantity, a GST rate other than the item's, a supplier not `active` or not approved for the RFQ's category on the date (`supplier_category.approved_from`), or a GST-registered supplier (`regular`, `composition`) with no GSTIN. The rest are ranked on total cost: quantity times the net price, plus the line's share of the quote's delivery charges (freight, packing, insurance and the one-off charge, all in full: the delivered cost), plus GST only when the input credit cannot be claimed (the rule claims it and the delivery place, or the default registration, has a GSTIN); a composition or unregistered supplier charges no GST. `quote_line.qty` is what the supplier offers, less than asked when it can supply only part. How quotes are compared is a row of `supplier_selection_rule` (version, effective_from, effective_to, `method` `total_cost` or `weighted`, `weight_price`, `weight_delivery`, `weight_quality`, `weight_payment_terms`, `tie_break` e.g. `delivery,vendor_score`, `input_credit`, `split_min_saving_pct` and `max_suppliers` (the owner's numbers are 2.00 and 3, made as a new version, e.g. by the demo reset; versions made before keep their old meaning with 0.00 and 8, which is the earlier test of saving against extra freight); plan default v1: total cost, 40/30/20/10, claim the credit); a change adds the next version and closes the old one (audit `supplier_selection.change`). The weighted score is price (lowest cost over this cost), delivery and quality (the vendor score's parts: receipts and order answers of the last 12 months, pulled towards 0.7 by five imagined average observations, so a supplier with no history scores exactly 0.7; each supplier in the comparison carries `history_receipts`, the deliveries counted, and `new_supplier` when fewer than 5) and payment terms (the quote's or the supplier's days over the longest on offer). Equal results go by the tie-break, then the supplier code. One supplier is the default. A line is split between suppliers only when no one qualifying quote covers the quantity (or its delivery date), or when the best split (every group of two or more offers, at most `max_suppliers`, cheapest per unit first, within what each offers) saves at least `split_min_saving_pct` percent of the best single supplier's landed cost (freight is inside that cost). An award never uses more than `max_suppliers` suppliers, counting those already awarded on earlier lines of the RFQ; when the lines' recommendations together would, the set that keeps the most lines' own recommendations (then the cheapest) replaces them, each line keeping its earlier reasons and a line shared inside the set only by the same percent test; when no set fits, the recommendations stay with one note and a buyer chooses. The system never selects by itself a line that sharing would save on, a line changed by the limit, or an RFQ that needs more suppliers than allowed. Every recommendation carries its reason in words, built by code from the figures; a model may reword it (AI step `award_reason`, stored as the ranking record's `ai_note`) only if every number in it is in the code's figures. When the buyer ticks "Tell the other suppliers" at the award that completes an operational RFQ, each supplier that quoted and won nothing gets one short fixed note (no price, no winner, no reason; audit `rfq.suppliers_told`). A selection needs a written reason when it is not the recommended offer (the one the rule ranks first; or the recommended split), or when the line has fewer qualifying quotes than `rfq.min_quotes`. Each selected supplier is one `award` row with its part (`split` true when shared) and the rule version; the audit row `rfq.award` carries the ranking, the dropped reasons and the reason in words. Orders follow one per supplier; a shared line is one order line per quote (`po_line_request_line` is unique per request line and `source_ref`). The printable RFQ is a PDF per supplier asked (`/api/rfqs/{no}/suppliers/{code}/pdf`).

In the platform an `rfq` is made for one approved request and one category (`request_no`, `category_code`), with `proposal_id` while sending waits for a buyer, and `note` when fewer suppliers are approved than the category asks for. `rfq_supplier` also keeps the address used (`email`) and `send_error`. `sourcing_decision` holds, for each request line, how it is bought: `contract` (supplier, contract, price, the reason in words), `rfq` (the RFQ number) or `manual` (nobody could be asked; a buyer has to act). Only a price record that belongs to an active contract in force on the date, for an active supplier, counts as a contract price; a price record without a contract is a price list. Sending an RFQ is never automatic (D42, block 5): `rfq.send` is locked in the autonomy gate, every RFQ waits as a proposal `rfq.send` for a buyer (one by one, or several at once through `POST /api/rfqs/confirm-send`, at most 50), and `send_rfq` refuses an RFQ with no confirmation record. `rfq.confirmed_by` (the login), `confirmed_at` and `confirmed_via` (`proposal`, `bulk`, or `backfill` for RFQs sent before block 5) keep it. Reminders go only for a confirmed RFQ.

The buying route (D37) picks, per line, the first that applies: `contract` (a contract price in force with money left under the ceiling), `single_source` (the item is in `item_single_source`: item_code, supplier_code, reason), `emergency` (the request's `priority` is `emergency`), `reorder` (the item's last approved order is at most `reorder_within_days` old, from a supplier still usable and on time at least `reorder_on_time_pct` of its judged receipts, the value under `reorder_below`, and the price on file within `reorder_price_pct` of the last price), else `rfq`. The three direct routes are `sourcing_decision.method` `direct` and become order lines with `po_line.source` `direct` (`source_ref` the route); single source above `agree_above` and every emergency set `needs_agreement` and wait for the proposal `sourcing.agree_direct` (permission `sourcing.route_approve`, the Approver role) in `proposal_id`. A quotation asks for 1 quote under `two_quotes_from`, 2 up to and including `three_quotes_above`, 3 above (never fewer than the category's `min_quotes` or `min_quotes_default`), kept in `rfq.min_quotes` and used by the comparison. The value is counted per item over `window_days`: the line (contract or single-source price, else the estimate, else the item's standard price, else the last supplier's price) plus the `line_value` of the item's other decisions with `decided_on` in the window, cancelled lines left out. The thresholds are rows of `buying_route_rule` (version, effective_from, effective_to; no category is the company's rule, plan defaults 25,000 / 90 days / 80% / 25,000 / 2% / 25,000 / 2,00,000 / 30 days): a change adds the next version and closes the old one (audit `buying_route.change`), and a category row only names thresholds it makes stricter (looser values are ignored). Each decision keeps `route`, `route_rule` (e.g. `buying_route v1 + RAW v2`), `checks` (every test with passed and its detail), `line_value`, `window_value`, `min_quotes` and `decided_on`. A buyer may send a line not yet ordered to quotation at once (`sourcing.route_change`); buying it directly instead (a named supplier and price) is the proposal `sourcing.loosen_route` for the purchase manager, refused once its RFQ has gone out.

Strategic sourcing (block 5, tasks 12.1 to 12.3, D40 route B). A **period RFQ** (`rfq.kind` `period`; `operational` is one made for a request) asks prices for a period with no request: `period_from`, `period_to` (calendar dates, starting after the business date, at most 12 months, may cross 31 March), `delivery_location`, and `review_task_id` when a strategic review started it (the review is then closed `rfq_started` with the RFQ number). Each line points to one **period_demand_line** (id, item_code, location_code, period_from, period_to, qty: the buyer's, uom: the item's purchase unit, suggested_qty and suggestion: the engine's, status `on_rfq`, `awarded` or `cancelled`, review_task_id, created_by, created_at). `rfq_line.period_line_id` points to it; a check (`rfq_line_one_source`) keeps a line pointing to a request line or a period line, never neither, never both. The suggested quantity is the larger of the open material requirements of the item at the location needed inside the period and what was bought there in the 12 full calendar months before the month the RFQ is made (the platform's order lines, not draft, submitted or cancelled, plus **order_history**: po_no, line_no, item_code, location_code, ordered_on, qty, uom: the old system's order lines that count, loaded with the stock history from a dataset's `history/po.csv` and `po_line.csv`, read by nothing else), times the months the period touches, over 12, rounded up to a whole unit. Who is asked and how many quotes are wanted are the operational rules on the period's value (quantity x estimate). Nothing is committed: no budget, request or order comes from a period RFQ, its award or its contract until a request buys on the activated contract.

**award_decision** · id, rfq_no, round (1, 2, ... after a rejection or a stale award), status `waiting`, `approved`, `rejected`, `withdrawn` or `stale`, proposed_by (the buyer's login), proposed_at, reason, value_taxable, cgst, sgst, igst, value_total (quantity x net price per awarded part, GST at the quoted rate by the supplier's state and the delivery place's), rule_code and rule_version (the `po` approval row for value_total; an automatic band moves up to the next band with a person: OP-1, interim), approver and delegate (organisation codes; never the buyer), proposal_id (`rfq.award_approve`, permission `po.approve`), recommendation_id (kind `award`, its engine figures checked again before the approval), regret_notes, note and note_source (`template`, or `ai` when the award note step reworded it and every number passed the evidence check), decided_by (the login), decided_at, decision_note. Selecting suppliers on a period RFQ writes `award` rows with `status` `proposed` and `decision_id`, and sets `rfq.status` `award_proposed`; approving makes them `approved` (rejecting `rejected`, a stale or withdrawn award `withdrawn`). `award.id` is its own key; one live award (`final`, `proposed`, `approved`) per RFQ line and supplier. Every reader of awards counts only `final` (an operational RFQ) and `approved` rows.

**award_letter** · id, decision_id, supplier_code, kind `award` or `regret`, message_id (the outbox mail), contract_code (the award letter's), queued_at; one per decision, supplier and kind, so a letter goes once. An award letter is a notice of selection, never an order, with the draft contract as a PDF and a signed link; a regret note (when `regret_notes`) goes to each supplier that quoted and won nothing and never says a price, a quantity, a value or who was selected.

A **contract from an award** is a draft rate contract per awarded supplier made in the approval's transaction: `contract.source_rfq`, `award_decision_id`, the period as its dates, `max_value` the supplier's awarded value before tax, the quote's payment and delivery terms (else the supplier's), `created_by` the proposing buyer, and one draft price per awarded line at the RFQ's location. The supplier accepts or declines it through **contract_link** (id, contract_code, supplier_code, purpose `accept`, sent_to: the address the letter went to, issued_at, expires_at: 14 days, used_at, used_for) plus a one-time code sent only to `sent_to` (`one_time_code.address`, purpose `contract_accept`; a code is for a login, `user_id`, or an address, never both): `contract.supplier_accepted_at` and `supplier_accepted_by`, or `supplier_declined_at`, `decline_reason` and status `declined` (its prices `withdrawn`). It is activated only after the supplier accepted, by a holder of `contract.activate` who neither made it, entered its prices nor approved its award.

In the platform `quote_draft` holds what was read from a supplier's email (one per email): the intent (`quote`, `decline`, `question`, `other`), what the model wrote (`reading`), the quote built from it by code (`proposal`), the `problems` that stop it being applied and the `assumptions` a person should know about (a GST rate taken from the item, a GST-inclusive price converted). Status: `pending` (a person confirms it, or the autonomy gate `quote.read` does when it is clean), `needs_person` (could not be read reliably; the quote is entered by hand), `applied` or `dismissed`. Mail from anyone but a supplier invited to that RFQ is never read by a model.

Quotes and supplier selection (block 6, tasks 1.3, 12.6, 11b.2). **email_message** gains `received_on` (the business date the mail was stored: an emailed quote's receipt date, never the sender's `Date` header) and `auth` (`server`, `spf`, `dkim`, `dmarc`, `verdict` `pass`, `fail` or `none`, and `failed` for a failure), read once at intake from the topmost `Authentication-Results` header whose authserv-id is the setting `mail_authserv_id` (our own receiving server; empty: every verdict `none`). A reply is read only when its From address is a current `supplier_contact` of one supplier invited to the RFQ that is `active` or a `prospect` (the address the RFQ went to identifies nobody); an unknown address, an address of two invited suppliers or a failed verdict is not read and is a `quote_sender_check` task for the RFQ's buyer; a `none` verdict is read but always confirmed by a person. **quote** gains `channel` (`entered`: typed by a buyer, `email`: a confirmed draft), `email_id`, `sender_address`, `contact_id`, `sender_auth` (the mail's `auth`, or `{"method": "login", "user": <id>}` for a typed quote) and `received_on` (the business date). An RFQ closes at the end of `rfq.due_date`, India time: a first quote received later is refused (late bid), a revision from a supplier that quoted on time is accepted; the first sending moves `due_date` to at least `default_rfq_response_days` working days on; a buyer with `rfq.send` may extend it (audit `rfq.extend`). An RFQ that closed with fewer counting quotes than `min_quotes` gets one `rfq_no_response` task per closing (payload: `rfq_no`, `due_date`, `answered`, `silent`, `declined`, `counting`, `min_quotes`). An expired quote is never selected; an award whose quote expired before its order lapses (`award.lapsed_at`, `lapse_reason`; task `quote_expired`). **order_history** gains `unit_price` (the old order's price, the negotiation brief's last price paid). **sourcing_decision** gains `path_case` (`waiting`: a contract fits but its price is above the market beyond every threshold and the line is not urgent, so it waits for the buyer; `chosen_a`: bought on the contract, never touchless; `chosen_b`: sent to quotation), `path_confirmed_by` (the buyer's login) and `path_recommendation_id`. **recommendation** gains `ai_note`, `ai_note_model`, `ai_note_at`: the model's rewording of the fixed words, kept only when every number and date is in the engine's figures (outside the frozen columns). Sourcing records (capability `sourcing`) are kinds `path_case` (key `<request>/<line>`), `rfq_draft` (`<rfq>`, linked to the `rfq.send` proposal), `ranking` (`<rfq>`), `negotiation_brief` (`<rfq>/<line>`) and `review_note` (`review:<task>`).

In the platform `rfq_supplier` also keeps `last_reminded_at`: a silent supplier is reminded after `rfq_reminder_after_days` working days, at most `rfq_max_reminders` times (setting, default 2), never after the reply date, and never once it has replied, declined or the kill switch is on. `request.budget_check` keeps the latest budget test (made at submission and again at each approval step), one entry per GL account and budget holder (`level` cost_centre, department, cost_centres or location; budget, committed, requested, `used_pct`, status ok/warn/over/unchecked, the thresholds used, policy, the months counted): the budget runs from 1 April to the end of the budget period (`budget_period`, below); a line with no cost centre is held against the cost centres of the request's department at its delivery location (all the cost centres there when the department has none), and every line is also held against its location's own budget when it has one; a check warns at `budget_warn_pct` used (default 90, the one share every screen uses: the request check, the Manager dashboard card "Budgets above 90%", the Budgets page status and the alerts) and is over above `budget_block_pct` (default 100); a request over budget follows the policy (`warn` or `block`, from the budget rows or the setting `budget_policy`), never approves itself while `auto_approve_requires_budget` is on, and needs the budget owner as an extra last approval step (`approval_step.role` `budget_owner`: the cost centre's `owner_user`, else the head of its department, else the owner's manager, never the requester; the head of the request's department for a department or location budget; an owner already in the chain decides once) who must write a reason; the owner is also added at the last approval when the budget turned over after submission (`approvals/budget_owner.py`). A request made only of stock sources (the ERP's MRP `mrp`/`erp_mrp`, an ERP purchase requisition `erp_pr`, a reorder point `replenishment:`) is not budget checked and holds no budget: `request.budget_exempt` (set at submit from `formulas.budget.budget_applies`) takes it out of the view `budget_use` (request lines, the order lines made from them through `po_line_source`, their actuals); production order shortfalls, joiner kits, forward buying and persons' requests are budgeted. An order is checked again at its final prices only for a budget whose commitment its price raises above what the requests held (`formulas.budget.recheck_needed`). Who approves a request (owner rule, 9 Dec 2026): a request the system makes (channel `planning`, no requester, and only from the sources in the setting `system_request_sources`: `mrp` and `erp_mrp` the ERP's MRP, `erp_pr` an ERP purchase requisition, `production_order`, `joiner` and `material_request` a stock check's shortfall, `joiner_plan`, `replenishment` a reorder point) approves itself when it is made, at any value, when the setting `system_requests_need_approval` is `false` (default `true`: the rules decide); the decision reason says `No approval needed: made by the system from <source>`, the audit rows `request.submit` and `request.auto_approve` carry `system_request` (in words) and `system_sources` (the kinds, so the decision can be read back after the setting changes), and the History shows that one line. A request a person made, forward buying and the assistant's drafts follow the `request` rows of `approval_rule`: the band that approves itself ends at the limit in the row in force (Rs 50,000 in the Apex profile, rows REQ-01 v2 and REQ-02 v2), the next band names the approvers, and a new version from a date moves the limit from that date. The Autopilot's check `over_limit_request` reads that same limit from the rule (`rules.automatic_limit`) and has none for a request the system made, so the two cannot disagree (`autopilot_limit` is for orders only). Over budget (while `auto_approve_requires_budget` is on and the policy is `warn`; under `block` the submit is refused) and a line with no estimated price or account send a request to a person whatever its value; production-order, joiner and material-request shortfalls are budgeted, so over budget they still go to a person, while ERP, MRP and reorder-point requests are not budget checked (`approvals/system_requests.py`). The requester never approves their own request. Planned request lines (material request shortfalls, restocks) for the same item and delivery location needed within `combine_window_days` (default 7) are bought on one line while its request is a draft; `material_request_buy` keeps each material request line's own quantity and `request_line.stock_qty` what the line buys for stock, the line's quantity is worked out from them, cancelling a material request takes its part off a shared line, and replenishment counts only the stock part as already requested. A contract's `max_value` is a ceiling before tax: sourcing sends a line to quotation when the contract has not enough left, and an order that would pass the ceiling is held for a person (proposal `po.accept_variance`). Required supplier documents: PAN and bank proof for everyone, the GST certificate for regular GST registration, the Udyam certificate for micro, small and medium suppliers; each must be present, verified and not expired (`supplier_document_warn_days` only warns about other documents). A supplier without them is not asked to quote and not used on a contract. Supplier status changes (`draft`, `active`, `blocked`) are proposals (`supplier.set_status`, permission `supplier.activate`), asked for with `supplier.propose`, and write `supplier_status_history`.

In the platform `po` also keeps `sent_to` (the address the order went to), `acknowledged_at` and `ack_note`. An approved order, not held, for an active supplier with good documents is sent by a buyer (`po.send`), or by the worker when the setting `po_send_requires_confirmation` is `false` and the kill switch is off; it then becomes `sent`. The supplier's acknowledgement (`acknowledged`) may carry a promised date, copied to the open lines; a date later than the need-by date by more than `supplier_date_days` is reported. A sent order not acknowledged within `supplier_ack_due_days` working days is overdue.

Supplier confirmation (plan step 8). The order email carries a signed link (`supplier_link`: one order, one supplier, purpose `respond` or `dispatch`, the order version, expiry, `used_at`; it works once and is refused for another supplier's order or an order that has changed since) to a page with no login where the supplier accepts (the acknowledgement), declines or asks for a change. A reply by email is read by the supplier agent. Every change is a `po_change` row (kind `date`, `qty`, `price` or `decline`, `old_value` and `new_value`, `source` link or email, status `proposed`, `waiting_approval`, `accepted`, `rejected` or `withdrawn`, the buyer's `task_id`, the `version_made`): the buyer accepts or rejects it, and an accepted date, quantity or price makes a new order version (`po_revision`) and tells the requester. No price change, a rise or a lower price, is accepted automatically (owner decision 9 Dec; the tolerance `supplier_price_pct`, 0 from 9 Dec, is no longer read by the code): the order's buyer decides each one, whatever its size, and the new version is approved under the order's normal tiers (the proposal `po.supplier_price`, for the person the `price_variance` rule names, is only for a rise the order's own maker would otherwise accept); an accepted decline cancels the order and marks its lines `manual` for the buyer to source again. A `dispatch_note` (date shipped, expected arrival, vehicle, LR/AWB number, the supplier's invoice number; `dispatch_note_line` the quantity per order line, never more than is still to ship) is shown to the store as on the way; it receives nothing. `delivery_reminder` records each reminder about a date: one `delivery_reminder_before_days` working days before it (default 2), and, while nothing of it has arrived, `delivery_overdue_after_days` after it (default 1) then every `delivery_overdue_every_days` (default 3), at most `delivery_overdue_max` (default 3); each is sent and recorded once per order and date.

In the platform a goods receipt (`goods_receipt`, `gr_line`, numbered GRN-<location>-<FY>-<seq>) is posted against a `sent`, `acknowledged` or `part_received` order by a store person who is not the order's buyer, an approver or the requester. Over-delivery is accepted up to `receipt_over_pct` (the category's row in `tolerance`, else the ANY row); what has been accepted plus what waits for inspection counts against it, and rejected goods do not. A rejection needs a reason. An item with `inspection_required` waits (`inspection_status` pending, `qty_accepted` empty) until the inspection decides accepted and rejected quantities (`passed`, or `failed` if anything was rejected). What is accepted raises `po_line.received_qty` (the line becomes `part_received` or `received`; the order follows) and, for stocked items, writes a `stock_movement` of type receipt (`source` platform, `ref_doc` the receipt, quantity in stock units, cost of one stock unit). `accepted_on` is the date the accepted goods were taken in, which starts the MSME payment clock.

Stock also moves from the store's own screen. An issue (`stock.issue`, audit `stock.issue`) takes stock out for use and may not take more than is on the shelf; a count (`stock.adjust`, audit `stock.adjust`, with a reason) makes the books say what was counted: the server works out the difference (`formulas/stock.count_difference`) and writes one `adjust` movement of that size (nothing when the books already agree). Both write `stock_movement` rows with `source` platform, an id `SM-ISS-` or `SM-ADJ-` plus the date and a random suffix, and the last known unit cost; the Store role holds both permissions. Any list can be exported: `GET /api/export/<requests|quotations|orders|receipts|invoices|payment-runs|vendors|contracts|stock>` returns the rows the screen shows as a UTF-8 CSV file with a byte-order mark (cells a spreadsheet would run as a formula are prefixed with an apostrophe) and writes an `export.list` audit row. The master data import reads an Excel file (first sheet, first row the column names) wherever it reads a CSV file of the same name, and the two can be mixed in one folder; a dry run reports exactly what a real run would load.

In the platform an `invoice` (numbered PI-<FY>-<seq>) is entered by AP from the supplier's invoice, with `invoice_line`, `invoice_charge` and what the match found in `match_result`. `dedupe_key` is the supplier's invoice number with no leading zeros in a run of digits and then without case, spaces or punctuation: the same key for the same supplier in the same financial year is a copy, kept as a `cancelled` invoice with `payment_block` duplicate and `duplicate_of`; the same IRN is a copy too, and two live invoices under one key or IRN cannot exist (partial unique indexes). A credit note carries positive amounts and `ref_invoice_no`. The match per line: the invoice price may be above the order price only within both `price_pct` of the price and `price_abs` on the line (D-17, DF-12), and the quantity may not exceed what was accepted at receipt and not yet invoiced by other booked invoices, plus `qty_pct` (all from `tolerance`, the category's row overriding ANY); the GST rate and each tax head are compared with the order's split within `tax_line_abs` (one rupee, versioned). Within tolerance is paid, outside it is `blocked` with a reason (`price_variance`, `qty_over_received`, `gst_mismatch`; `irn_missing`, `gstin_mismatch`, `tax_not_allowed` and block 10's `tax_head` for the invoice as a whole; `arithmetic_mismatch`). A blocked invoice (`payment_block` match or tax) is released through the proposal `invoice.release_block`: a price variance only by the person the `price_variance` rule names, a tax or arithmetic block by another person with `invoice.approve`; AP can match it again, cancel it, or ask for the release. The small-difference limit `small_diff_abs` is not applied, because `price_abs` is the larger of the two. Booking (when an invoice is approved) sets `due_date` (the payment terms' days from their baseline; a micro or small supplier within what was agreed in writing, never over 45 days from acceptance, 15 days without a written agreement, whichever is earlier, DF-30), `pay_by` (the last working day on or before it, central holidays and Monday to Friday) and the tax at source per line and section (`tds_entry`, the item category's section, else the supplier's default, else 194Q for goods; a proposed row holds the invoice until the tax owner confirms it). A `payment_run` takes approved, unblocked invoices whose `pay_by` is within `payment_run_window_days` (default 7), small suppliers first, one `payment` per supplier with approved notes as negative rows (linked notes first, then oldest). The rule `document = 'payment_run'` names the step people (PAY-01: the director at Apex, the CFO at Brightwave); each approves in order with a one-time code (`payment_run_otp_above` 0), and an item whose requester, service confirmer, invoice approver or advance requester is a step person is left out with a reason. The bank file is made only for an approved run; each payment is recorded with its bank reference (never invented) and settled only by the bank's debit line. On settlement the invoices are `paid`, the notes grow `offset_used`, `budget_actual` rows are written for the lines that are not stocked items and for freight (stocked lines were spent at receipt, D-10), order lines received, invoiced and paid in full are closed with their order, an advance is used against the order's invoices, and a payment advice is emailed. A returned payment or a reversed settlement reopens the invoices and the order lines.

A bill without a purchase order (`invoice.kind` `non_po`, task 9a.1) is entered only for a category with an enabled `non_po_rule` version in force on the day it was received: the rule gives the highest total (`max_value`), the one `supporting_doc` it needs, and the category's default GL. The supplier must be active and approved for the category, the cost centre active, and the GL an expense account; the bill copy and the named supporting document are linked in `invoice_document_link`. The invoice carries its own `category_code` and `cost_centre_code`; each `invoice_line` carries `category_code`, `cost_centre_code`, `gl_code` and `location_code` instead of an order line. It is checked for duplicates (the same supplier, category and total within `non_po_duplicate_window_days`, both ends included, is a question a reason answers, `suspect_of`), for the header (composition, GSTINs, and `tax_head`: IGST only across states, CGST and SGST only within one), and for arithmetic. A clean bill waits for its `authoriser` (the cost centre's owner, else its department head, else the owner's manager, never the enterer) and then for the `non_po_invoice` approval rule by amount (`invoice_approval_step`); `approved_by` is the last decider. A bill is never released by proposal: a header or arithmetic fault is corrected and matched again, or the bill is cancelled. Its lines are held in `budget_use` from authorisation and spent at payment from their own cost centre and GL.

In the platform `invoice_draft` holds an invoice read from a document (a mail to the invoice mailbox, or an upload): one per file (`document_hash`, so the same file twice is one draft). `path` says how it was read (`qr`: the e-invoice QR code and the page's rows by code, no model; `model`: the AI step `invoice_reading`, every value found in the text; `none`: not read), `qr` keeps what the code said and whether its IRN recomputes, `proposal` is the invoice built from it by code (lines mapped to order lines), `problems` stop it being entered and `assumptions` are what a person should know. `received_on` and `received_at` are the day and time the mail was stored (or the upload), `sender_verdict` is our mail server's authentication of it and `kind` says whether it is a bill without an order. Status: `pending` (waiting for AP), `needs_person` (nothing reliable was read, or something is wrong), `applied` (`invoice_no`, entered by AP) or `dismissed`. Every draft waits for AP: the automation gate `invoice.read` is locked (D54, OP-13 interim). A mail whose sender failed authentication is not read at all, and becomes a task for AP. Mail from anyone who is not a known supplier (by registered contact or the GSTIN on the page) is never shown to a model.

### C3. Purchase orders

**po** · no, po_type enum(standard,service,capex,contract_release), supplier_code, supplier_gstin, buyer_gstin, ship_to_location, buyer, project_code, contract_code, created_at, approved_at, sent_at, payment_terms_code, advance_pct, delivery_terms, freight_terms, terms_version, version int, taxable, cgst, sgst, igst, total, status enum(draft,approved,sent,acknowledged,part_received,received,closed,cancelled), cancel_reason

**po_line** · po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, unit_price, gst_rate, cgst, sgst, igst, need_by, promised_date, received_qty, invoiced_qty, cost_centre_code, gl_code, price_record_id (the contract price version a contract line was bought at), status enum(open,part_received,received,closed,cancelled)

**po_schedule** · po_no, line_no, delivery_date, qty · *staggered deliveries*

**po_charge** · po_no, type enum(freight,packing_forwarding,installation,other,insurance,one_off), amount, gst_rate, sac

**po_event** · po_no, type enum(acknowledged,date_change,qty_change,price_change,rejected,amended,cancelled), at, field, old_value, new_value, email_ref, applied_by enum(agent,buyer)

In the platform `quote` is numbered `<rfq>-<supplier>-R<revision>` (a new revision is a negotiation round; only the latest is compared) and `quote_line` holds the unit price, discount, GST rate and delivery days. An `award` row is kept per RFQ line with the net price, the reason and whether it overrode the recommendation (the lowest price among offers that are still valid, within the supplier's minimum order, on time and at the expected GST rate). `po` also has `request_no`, `rfq_no`, the status `submitted` (waiting for approvers), `rule_code`, `rule_version`, `decision_reason`, `hold_reason` and `hold_proposal_id` (a price above the estimate by more than `price_band_pct` holds the order until a person accepts it); `po_line` has `base_qty` (the quantity in the stock unit, so open orders count as stock on the way), `est_price`, `source` (contract or award) and `source_ref`; `po_approval_step` is the approval trail, as `approval_step` is for requests. Prices on a purchase order are the net price after discount, to four decimals; the taxable value of a line is quantity times that price rounded to paise; freight and packing take the highest GST rate among the lines. A rejected order is cancelled and its lines can be ordered again. Lines of one request are ordered together per supplier and per set of payment and delivery terms (a contract's terms, else the quote's, else the supplier's own), so a contract line and a quoted line of the same supplier become two orders when their terms differ. `po.version` starts at 1 and goes up with each revision (a change of quantity or need-by date of open lines, never of a price); `po_revision` keeps one row per version (who, why, what changed, the total before and after, whether it went for approval again (`reapproval`), the approved version it was measured from (`baseline_version`) and its material reasons (`material`, a list of plain sentences)). `po_line.short_closed_qty` is the part of a line closed as not coming, and `po.closed_reason` and `po.closed_at` say why and when the balance was closed. `po.budget_accepted` marks an order over budget at its final price that a person accepted, so it is not held again.

PO tiers and touchless orders (plan step 7, P1-35, D35, D36). The tier is the `po` rows of `approval_rule` by the order's total: an automatic band (`auto`) is the touchless band, where only a touchless order is approved, by the rule; any other order there goes up to the next band's chain. Above it the chain's roles approve (Apex: touchless up to 1,00,000, purchase manager to 5,00,000, director above; both ends of a band are inside it). The people who made an order (`po.buyer` and whoever submitted it, `orders/workflow.makers`) never approve it at any value, nor stand in as a deputy, nor accept its price variance: the chain skips them and climbs a band if nobody is left (v1.1, C1). `po.approval_tier` keeps `buyer` for the touchless band or the chain's last role. An order is one per supplier, set of terms and delivery location: a line's place is `request_line.delivery_location`, else the request's `ship_to_location`, and the place decides the buyer GSTIN, the place of supply and the receipt, so two places are two orders (printed on the order PDF and in the email with the address). A touchless order is issued and sent with no buyer when every test passes: every line `contract` or `direct`/`reorder` (single source, emergency and quotation lines never), the order in the touchless band, its total within the touchless limit, the supplier `active`, no contract on it over its ceiling (reaching it exactly is fine), each price at most `price_pct` above the requester's estimate (else the item's standard price; no estimate fails), the budget check on final prices not over, and the autonomy gate `po.issue` set to automatic (kill switch off). The limit and tolerance are rows of `touchless_rule` (version, effective_from, effective_to, `value_limit` empty for the top of the touchless band, `price_pct`; plan default v1: the touchless band, 2%); a change adds the next version (audit `touchless_rule.change`). `po.touchless`, `touchless_checks` (every test with passed and its detail), `touchless_note` (why it was or was not touchless) and `touchless_rule` (the version) are written when the order is submitted, with the audit row `po.touchless_check` (actor the rule, `rule_version` e.g. `touchless_po v1; PO-01:v1`); the send is `po.send` by the same rule actor, and `autonomy_outcome` records it. An order that is not touchless goes to its approvers, never the buyer; one that could not be sent is marked not touchless with the reason. Approving an order whose total is above `approval_otp_above` needs a one-time code (`one_time_code` purpose `po_approval`, ref `<po>:<version>:<round>:<step>`) emailed to the person whose turn it is; rejecting and approval by the rule need none.

### C4. Receiving and stock

**goods_receipt** · no, po_no, location_code, gate_entry_at, received_by, delivery_challan_no, supplier_invoice_ref, eway_bill_no, vehicle_no, inspection_status enum(not_required,pending,passed,failed), accepted_on (date: starts the MSME clock), remarks, `status` enum(posted,reversed), `source` enum(platform,erp,cutover), `external_ref` (the ERP's own receipt number), `inspected_by`, `inspected_at`, `reversed_on`, `reversed_by`, `reversal_reason`, `reversal_proposal_id`

**gr_line** · gr_no, po_no, po_line_no, qty_received, qty_accepted, qty_rejected, reject_reason, `qty_excess` (accepted units above the order, held in quarantine), `external_line` (the ERP's line)

**service_receipt** · no, po_no, po_line_no, period_from, period_to, description, amount_accepted, accepted_by, accepted_on, `status` enum(posted,reversed), `reversed_on`, `reversed_by`, `reversal_reason`, `reversal_proposal_id`

**return_to_vendor** · no, gr_no, item_code, qty, reason, debit_note_no, at

**stock_movement** · id, item_code, location_code, date, type enum(receipt,issue,return,adjust,transfer_in,transfer_out,requalify,receipt_reversal,scrap), qty, unit_cost, cost_centre_code (issues), ref_doc

Service entry, receipt without an order and serial numbers (plan step 9, P1-37). In the platform the dataset's `service_receipt` is `service_entry` (numbered SRN-<location>-<FY>-<seq>): the confirmation by the person who asked for a service (`request.requester` or `on_behalf_of`) that it was done, fully or in part, on a `sent`, `acknowledged` or `part_received` order. A line is a service when its item's `kind` is `service`, or (no kind, or a free-text line) its category's. `basis` says how it was given (`qty`; `pct` of the ordered quantity; `amount` for a lump sum) and `value` what was typed; `qty_accepted` is what it counts in the line's unit (amount / price, half up to four places) and `amount_accepted` its value at the order price; `via` is `app` or `emailed link`, `accepted_by` the person's code, `period_from`/`period_to` the period it covers. It raises `po_line.received_qty` as a goods receipt does (never stock), so the invoice is matched against the order and the confirmations (a two-way match): a service line invoiced beyond what was confirmed is blocked `service_not_confirmed` (payment block `match`) and matched again when a confirmation follows. More than the order plus `receipt_over_pct` is refused. The buyer and the order's approvers may not confirm; the requester or confirmer of a line may not release its invoice's block. The store cannot post a goods receipt on a service line. The emailed link (`/confirm-service/<token>`) is signed like the approval links, names one person and one line, expires after 7 days, and stops working once the line has another confirmation. Confirming from it needs a one-time code emailed to that person (`one_time_code` purpose `service`), so a forwarded email cannot confirm.

**unordered_receipt** (platform) · no (URN-<location>-<FY>-<seq>), supplier_code, item_code, qty, uom, location_code, reason, challan, serials (json list), received_by, posted_by, received_on, status enum(pending, approved, rejected, ordered, received, returned), proposal_id, decided_by, decided_at, decision_note, po_no, gr_no, returned_on, return_ref. Goods that came without an order, taken in by the store as a flagged exception. They stay out of stock (no quarantine location: the record holds them) while the purchase manager decides through the proposal `receipt.unordered` (permission `grn.unordered_approve`). Approved, the buyer raises the order after the fact: a `request` with channel `unordered_receipt` (source_ref the receipt) and an order from it (`po_line.source` `direct`, `source_ref` the receipt), approved like any order; once it is sent the store posts the goods receipt on it (`gr_no`) and the goods enter stock. Rejected goods go back and the store records the return. A proposal rejected elsewhere counts as rejected.

**serial_number** (platform) · id, item_code, serial (unique per item among `received` rows only, kept in capitals), gr_no, po_no, po_line_no, `status` enum(received,rejected,returned,reversed,scrapped), `return_no`. An item with `serialised` true needs one serial per unit received, in whole units; a serial already `received` for the item is refused, so a rejected unit's number no longer blocks its replacement (DF-31).

Goods above the order, returns and reversal (block 9; 9.2-9.7). Good units (received less gate rejections; for an inspection line what the inspection accepted) split into **counted** (up to the room, the most the order and `receipt_over_pct` allow) and **excess**. The excess is `gr_line.qty_excess`; a stocked one goes into quarantine (`SM-<gr>-<line>-X`, hold source `excess`, reason "Above the order on <gr>: waiting for the buyer"), a `receipt_excess` row waits for the buyer, and the buyer accepts it by a revision (`receipt.excess_accept`, approved by the `po` band's person for the new total, never a maker) or returns it. A **supplier_return** (RTN-<location>-<FY>-<seq>) takes blocked holds, excess holds, gate rejections (source `gate`, dispatched with the delivery) or a receipt without an order; its lines say whether they were counted and their outcome (`replace`, `no_replacement`, `none`). Dispatch writes a `return` movement in the hold's quality, closes the hold (`closed_by_doc` the RTN), frees the serials, uncounts a manual hold's accepted goods from the line and budget (source `return`), and mails the supplier. A **recovery_claim** (RCL-...) is raised when a counted return has no replacement and the line was invoiced beyond what remains received: `qty = min(returned, invoiced - received_after)`, the order price and GST; it is `open` (block 12 adds the debit note and settlement). A receipt is reversed whole (`status` reversed, stock `receipt_reversal`, holds closed, serials reversed, the line and budget reduced, the order back to sent or the acknowledged version); inside `grn_edit_window_days` working days on the place's calendar a store person does it, later a proposal `receipt.reverse` approved by `grn.unordered_approve`. ERP receipts (`source` erp, `external_ref` + `gr_line.external_line`) move no stock (OP-17) and are only reversed by the ERP's `reverses` row.

In the platform, `stock_movement` also has `source` (`import` for a loaded history, `platform` for movements it records itself; a re-import replaces only `import`). The view `stock_level` gives on hand per item and location: opening balance plus receipts, transfers in and adjustments (signed), less issues, returns to the vendor, receipt reversals, scrap and transfers out, counting movements from the opening date.

Stock quality (task 4.1). Every `stock_movement` has a `quality` (usable, quarantine, blocked; type `requalify` moves stock between qualities as a pair of signed rows with one `ref_doc`: the receipt for an inspection, `HOLD-<id>` otherwise; the plus row on usable carries the cost). `stock_level.on_hand` is usable stock only, so held stock is never set aside, issued or counted; the view `stock_quality_level` (item, location, quality, qty) shows every quality. Goods that need inspection go into stock as quarantine at posting (`SM-<gr>-<line>-Q`; `po_line.received_qty` is unchanged until the inspection), then the inspection moves the accepted part to usable and the rejected part to blocked. A dataset's `history/stock_held.csv` (`id, item_code, location_code, date, quality, qty, reason, reference`) is loaded by `import stock` after the movements: a receipt of that quality and one hold each (`stock_hold.import_id` is the row's id). A dataset's `history/stock_lots.csv` (`id, item_code, location_code, batch_no,
mfg_date, expiry_date, qty, state`) is loaded by the same `import stock`: one `stock_lot` with no receipt (the opening
balance this dataset brings), a receipt movement of the quality its state names, and, for a batch waiting for a quality
decision, the hold that decision closes. It is how a demo company starts with dated batches, one of them near its
expiry.

Safety stock (C4): free stock for setting aside and for an issue by hand is usable less set aside less `item_location.safety_stock`. Using it takes the proposal `stock.safety_override` (asker, reason; kind `issue` or `material`), approved by someone in the asker's manager chain (`org_user.manager_code` upwards) who holds `request.approve`, never the asker. Planning values of an item at a place (safety stock, reorder policy, point, maximum) change through `POST /api/setup/item-planning`: a `setup_change` of area `item_planning`, applied at once (D60).

Stock by batch (WP15). An item is kept by batch when `item.batch_controlled` says so. Every receipt line of it names the batch, the manufacturing date and the expiry date (`gr_line.batch_no`, `mfg_date`, `expiry_date`), and those units are one **stock_lot** at that place: `status` `received` (no inspection needed), `quarantine` (waiting for the inspection) or `released` (the inspection let it through; `released_by` and `released_at` name the inspector, never the receiver). `stock_movement.lot_id` says which batch a movement moved, and the view `stock_batch_level` (lot, batch, dates, status, on hand) gives what is left of each; the batches of a place plus the stock no batch accounts for (an opening balance, a count, a hold taken by hand) add up to `stock_level.on_hand`. A need is covered by the batch that expires first, then by the earliest receipt (`formulas/stock.fefo`): a batch that has expired is out of everything, and a batch that expires before the need-by cannot serve that need, so it is not set aside for it and the store check says so on its line (`stock_check_line.excluded_qty`, `excluded_reason`); an issue takes the batches earliest expiry first. An item whose category requires a certificate (`item_category.certificate_required`) is released only once that certificate is verified: the certificate is a stored `document` (uploaded with `/api/files`), linked to the batch (`stock_lot.certificate_document_id`, `certificate_no`), verified by a person other than the one who uploaded it (audit `stock.lot_certificate`, `stock.lot_certificate_verify`, `stock.lot_release`).

An internal stock transfer writes equal usable `transfer_out` and `transfer_in` rows per pick, all under one `ref_doc` and `stock.transfer` audit event. It needs `stock.issue` at both locations and does not use reservations, safety or held stock. Batched stock uses FEFO, only unexpired usable lots with any required certificate verified; a destination lot's `source_lot_id` points to the source lot and preserves its inbound cost, batch dates and certificate evidence at posting. A receipt that supplied a transferred lot cannot be reversed. Stock history reimport preserves origin movements already used by a transfer or named in other lot activity; it still replaces unused history and never changes the opening stock.

Time-phased cover (rule Q17): supply bought for a material request line counts for its need only when due by its latest arrival (need-by less `receiving_buffer_days` working days on the location's calendar). The supply date is the order line's promised date, else its need-by; a request line not yet ordered (open or on an RFQ) is dated by its need-by; a date passed with the goods not in counts as today. Of what a line lacks, what only late supply covers is at risk (free stock goes to it before a later need; it is never bought again), the rest short (bought). Settings: `receiving_buffer_days` (0), `late_supply_case_days` (2), `auto_store_check` (true: the store check job at 05:30 IST), `store_check_submit` (false: requests made by the job or after an event wait as drafts).

`po_source_supply` gives the ordered and settled quantities in stock units for each purchase-order source. A receipt counts only against its own source; a short close is shared in need-by order, up to each source's outstanding balance. The dated supply and `material_request_cover` both use these quantities.

### C5. Invoices, tax and payments

**invoice** · no, type enum(invoice,credit_note,debit_note), kind enum(po,non_po), supplier_code, supplier_gstin, buyer_gstin, place_of_supply, supplier_invoice_no, invoice_date, fy, irn, ack_no, ack_date, signed_qr_ref, eway_bill_no, reverse_charge, received_at, received_on (date), channel enum(email,upload,portal), taxable, cgst, sgst, igst, cess, round_off, total, ref_invoice_no, due_date, payment_block enum(none,match,manual,duplicate,tax), status enum(received,matched,blocked,awaiting_authorisation,awaiting_approval,approved,part_paid,paid,cancelled), document_ref, document_hash, category_code, cost_centre_code, non_po_rule_id, authoriser, authorised_by, authorised_at, authorised_on, approval_rule_code, approval_rule_version, suspect_of, not_duplicate_reason, over_budget_reason, approved_by, issuer enum(supplier,company) (who wrote a debit note: ours is netted against what we pay, the supplier's is paid with its next payment)

**non_po_rule** · category_code, version, effective_from, effective_to, enabled, max_value, supporting_doc, note, created_by, created_at · *a bill without an order is allowed only for a category with an enabled version in force; the bill keeps the rule id*

**invoice_approval_step** · invoice_no, step, role, approver, delegate, status enum(waiting,pending,approved,rejected,cancelled), acted_by, acted_at, comment, task_id, rule_id, rule_code, rule_version

**invoice_document_link** · invoice_no, document_id, kind enum(copy,supporting), added_by

**invoice_line** · invoice_no, line_no, po_no, po_line_no, description, hsn_sac, qty, uom, unit_price, discount, taxable, gst_rate, cgst, sgst, igst, category_code, cost_centre_code, gl_code, location_code · *an order line's numbers, or (for a bill) none with the line's own category, cost centre, GL and place*

**invoice_charge** · invoice_no, type, amount, gst_rate, sac

**match_result** · invoice_no, invoice_line_no, result enum(matched,within_tolerance,blocked), reason_codes (the first), reasons (every reason, in the order price_variance, qty_over_received, service_not_confirmed, gst_mismatch), price_var, qty_var, variance_value (the rupee variance, halves up to paise), rules (1 before block 11, 2 from it), resolved_by, resolved_at, resolution, resolution_kind (price_accepted or released), tolerance_version (the version it was judged under; the invoice keeps the version of its latest match and a re-match uses it)

**tds_entry** · invoice_no or payment_no, section (the label of the table row in force on the date: `194C` on a 1961 row, `s.393(1) Table Sl. 6(i)(b) [194C]` on a 2025 row), section_code (the section as the table holds it: 194Q, 194C, 194J(a), 194H, 194-I(b) ...), ref_tds_section_id, base, rate, amount, booked_on, quarter, status enum(proposed,confirmed,cancelled), proposed (the platform's words and the figures it used), confirmed_by, confirmed_at, change_reason · *one row per invoice and section; a proposed row holds the invoice back until the tax owner confirms it (settings `tds.confirm`, `tds_auto_confirm_zero`)*

**tds_challan** · period, amount, paid_on, bsr_code, challan_no · *TDS register (P2)*

**payment_run** · no, run_date, company_bank_account, proposed_by, approved_by, approved_at, status enum(proposed,approved,file_generated,paid,cancelled), total, rule_code, rule_version (the `approval_rule` row that named the approvers), file_text, file_hash, cancelled_at, cancel_reason

**payment_run_approval** · run_no, step, role, approver, delegate, approved_by, approved_at, code_id (the one-time code that let the step through) · *one row per step of the run's chain, plus the `payment_run_cosign` signer when one joined; the run's step people are its payers, and each item needs one of them with no duty on it*

**payment** · no, run_no, type enum(invoice,advance), supplier_code, po_no (advances), amount, tds_amount, msme_interest, mode enum(neft,rtgs,imps), reference, utr, paid_on, remittance_sent_at, status enum(planned,approved,in_file,recorded,settled,failed,reversed,cancelled), value_date, bank_account_id, recorded_by, recorded_at, evidence_document_id, settled_at, settled_line_id, failed_by, failed_at, fail_reason, fail_line_id, cancel_reason · *a payment is `settled` only by a bank line; it is never marked paid by hand (DF-01)*

**payment_allocation** · payment_no, invoice_no, amount, discount · *one payment covers several invoices; notes are negative rows*

**advance_request** · id, po_no, po_version, pct, gross, taxable, status enum(requested,approved,rejected,in_run,paid,recovering,recovered,used,cancelled), reason, requested_by, requested_at, proposal_id, approver, approved_by, approved_at, payment_no, recovery_note, cancel_reason · *one live request per order; the rule `document = 'advance'` names who approves it*

**advance_adjustment** · advance_payment_no, invoice_no, amount, taxable *(taxable is platform-only: the part of the advance's taxable value this invoice takes off)*

**advance** *(platform only)* · payment_no, po_no, request_id, gross, taxable, used_gross, used_taxable, paid_on, settled_on · *one row per advance payment: the advance is `advance_pct` of the order's total and of its taxable value; `used_*` grows as invoices of the order take it off; only a settled advance is taken off*

Platform additions to the tables above: `invoice.advance_used`, `invoice.advance_taxable_used`, `invoice.discount_taken`, `invoice.in_run` (the live run that holds it; cleared on cancel or failure), `invoice.pay_by` (the last working day on or before the due date, on the payment calendar), `invoice.offset_used` (notes used against it), `invoice.reason`, `invoice.source_ref` (`claim:<RCL>`, `advance:<payment>`); `payment_allocation.discount`. A note (credit or debit) enters `received` and another person with `invoice.approve` approves it; it is netted per supplier in a run, linked notes first then oldest, never more than is due. The discount is `payment_terms.discount_pct` of the taxable value still to pay, for payment on or before the last day of `discount_days` from the baseline; tax and tax at source stay as invoiced.

**bank_statement_line** · account, direction enum(debit,credit), value_date, amount, utr, reference, narration, status, payment_no, why, imported_by, confirmed_by, confirmed_at · *each debit line settles its own payment; a credit that names one of our payments is listed as a possible return and never applied by itself*

**vendor_statement_line** · supplier_code, statement_date, supplier_invoice_no, invoice_date, amount, our_invoice_no (empty: an invoice the supplier says it sent that we never received) · *the supplier's side of a statement of account*

**Short-close, closure and month-end (block 13).** `po_short_close` is one ask to close a balance: the lines and their
values, the value including GST, the risk (`low` or `high`), the flags that made it high, the rule code and version,
the named approver and proposal, the reason, and its status (`waiting`, `closed`, `rejected`, `stale`, `withdrawn`).
`item_standard_price` holds the standard price versions (version 1 from the item master; a later version is proposed
by Finance and approved by another holder of `price.standard`, and ends the version before it). `price_measure` is one
row per measure and event (`ppv`, `contract_variance`, `market_gap`, `saving_potential`, `saving_realised`), with its
part, source line, reference price and the reference it used. `gstr2b_import` and `gstr2b_line` keep each uploaded
GSTR-2B and every document's outcome; the tolerance version used is on the import. `period_close` is a closed month:
who, why, the checklist as shown (with every close check's state), the frozen received-not-invoiced lines and total,
and its final export. A month closes only when each close check is done or accepted (owner 11 Dec): `period_close_check`
is one accepted check of a month (`check_key`, the written `reason`, `accepted_by`, `accepted_at`, and what was open:
`open_count`, `open_amount`); `period_close_reminder` is one reminder of a check to the person it is with
(`reminded_user`, `reminded_by`, the task), at most one per check and business day (`reminded_on`).
`accounting_export` is a month's final voucher file with its hash; `accounting_export_doc` records each document in
one final export. `ledger_map` is the versioned purpose-to-ledger map the export reads.

Reconciliation in the platform (plan step 13, P1-39): received not invoiced is worked out when asked, per order line, from goods accepted (at the order price, on `goods_receipt.accepted_on`) and service entries (`amount_accepted` on `accepted_on`) against invoice lines (`taxable`, on `invoice.received_on`; credit notes take off, cancelled invoices count nothing). Small suppliers are checked against the MSMED Act deadline: the days agreed in writing (`supplier.agreed_payment_days`, at most the setting `msme_max_days`, 45) or, without an agreement, `msme_no_agreement_days` (15), counted from the latest acceptance before the invoice came; `msme_warn_days` (7) lists those reaching it soon. The platform's statement tables are in C8.

### C6. Messages and files

**email_message** · id, message_id, in_reply_to, thread_id, mailbox, direction enum(in,out), from, to, cc, subject, body_ref, attachments, at, plus_tag, linked_doc_type, linked_doc_no

**document_file** · id, type enum(quote,invoice,credit_note,certificate,po_pdf,delivery_challan,request_attachment,other), file_path, mime, hash, source enum(email,upload,portal,generated), linked_doc_type, linked_doc_no

### C7. Produced by the running system only (S, not generated)

task, notification, alert, proposal, audit_event, agent_run, agent_step, model_call, rule_evaluation, purchase_case, case_event, job (control database). *Listed so the database design accounts for them; the generator does not create them.* (An earlier version of this list named `approval_task`, `case`, `correction_label` and `kpi_snapshot`; those were never built under those names: approvals are `approval_step` and `po_approval_step`, cases are `purchase_case`, and the key figures are worked out when asked.)

**The complete list of tables and columns as the migrations make them is `database-schema.md`** (generated, and a test keeps it current). This dictionary explains what the data means; the tables below were not described anywhere else.

### C8. Platform tables, by their database names

| Table | What it holds |
|---|---|
| org_user, org_user_role | The people of the organisation (code, department, location, manager, approval limit) and the roles they hold, with the location or department each role is limited to. The generator's `user` and `user_role` become these |
| user_profile, user_limit | A login's display name and role, and its approval limits by document, category and location |
| role_permission | Which action each role may take (the permission table behind every screen and endpoint) |
| rule_table | Versioned decision tables (JDM) for approval rules: key, version, status (draft or published), who and when |
| setup_change | The history of company-setup changes: who made it (`by_user`), who approved it (`approved_by`, only on changes made before D60; empty since, as every change applies at once), area, key, old and new value, and the reason. Insert only, and hash-chained like `audit_event` |
| setup_change_notice | The director's email about a setup change (D60), one per change: `queued` with its Message-ID, or `no_director` with the problem until a director is set up (`setting_changes.retry_notices` sends it for the same change) |
| audit_event (protection) | Insert only (triggers refuse update, delete and truncate). `prev_hash` and `row_hash` chain every row to the one before it (SHA-256 of the previous hash and the row); `audit.verify_chain` names the first row that was changed or taken out. Same for `setup_change` (migration 0059, D-25) |
| model_call.masked | What the gateway masked before the call, as counts per kind (`bank_account`, `ifsc`, `pan`, `aadhaar`); empty when nothing was masked. The values themselves are never logged or sent (D-25) |
| app_setting, org_setting | Settings. `org_setting` holds the organisation's policy values (tolerances, budget policy, reminder days, mailboxes) and the payment ones: `payment_run_otp_above` (0.00: every run with money needs a one-time code), `payment_run_single_signer` (false: the signer cannot review or propose the run; true, for a small team: one finance person may, and the code is then always asked), `tds_auto_confirm_zero` (true: a zero row under the item category's section needs no person), `rtgs_from` (2,00,000: above it a payment goes by RTGS); `app_setting` holds system switches |
| payment settings removed | `manual_mark_paid` is gone (DF-01, DF-02): a run is settled only by the bank statement |
| autonomy_setting, autonomy_global, autonomy_outcome | Per decision type: level, value cap, minimum confidence, tolerated wrong rate; the global kill switch; and each automatic decision's outcome for tracking mistakes |
| agent_step | One step (a tool call or a thought) inside an agent run |
| model_cache | Model answers kept by request hash so the same input is not paid for twice |
| intake_pending | A plain-words request waiting for an answer to one question |
| request_check | A repeat-request or similarity flag on a request, and who overrode it and why |
| invoice_diagnosis | The explanation and fix the exceptions agent worked out for a blocked invoice |
| purchase_case | The case that follows one purchase through its stages (state, title, data) |
| item_category | Item categories: parent, default account, whether stocked or capex, minimum quotes, buyer, required documents, inspection, default TDS section |
| ref_gst_state, ref_gst_rate, ref_hsn_sac, ref_uom, ref_holiday, ref_tds_section, ref_load | Reference data loaded into each company's database: states, GST rates with dates, HSN and SAC codes, units, holidays, TDS sections (rate, no-PAN rate, thresholds, charge basis, the 2025-Act reference, validity) and a record of each load. Rates are data (rule 8) |
| production_order | A production order from the ERP (`order_no` is the ERP's number): product, quantity, need-by date, reason (sales order or plan), location (the company's main stock location, the first by code, when the file names none), status (`open` or `cancelled`: the ERP sent it cancelled, or it was cancelled on Material requests), the import it came with |
| material_requirement | Material still wanted, one row per document line, whatever raised it: a production order's component (`source_kind` production_order, `line_key` the item), an MRP result (`source_kind` mrp, `line_key` its line number), a kit item for joiners (`source_kind` joiner, `source_doc_no` plan/department, `line_key` kit/start date/item, `department_code` the joiners' department), the ERP's own purchase requisition (`source_kind` erp_pr, `line_key` its line number), a person's manual request (`source_kind` manual, `source_doc_no` the material request made for it) or a restock run (`source_kind` replenishment, `source_doc_no` the request it raised); quantity and unit as given, `base_qty` in the item's unit, need-by, location, `basis` (`gross`, the platform nets stock; `net`, already netted: no free stock is set aside for it), status (open, issued, cancelled; `raised` for a need an order meets and the store never covers). `requirement_kind` decides who meets it: `stock` asks the store (a material request line), `non_stock` and `service` are bought and never come from stock (a service is never received either), `replenishment` is raised to bring stock back up and only an order meets it. `demand_key` is its one business key, whatever raised it (`production_order:MO-1:RM-08`, `erp_pr:PR-77:10`, `manual:MR-CKN-2627-00004:RM-06`), unique, and filled by a trigger when the writer names none, so the same demand can never be recorded twice. `netted_by_erp` says the ERP (or its planning run) had already taken stock off it, which is not the same as the platform's own MRP run (a `net` line with `mrp_run_id`). A line sent again with other values is a change (`demand_change`) |
| material_request | What one production order (the joiners of one plan and department, one MRP plan at one location, an ERP purchase requisition, or a person's own request) needs from the store, made when its lines are imported or raised: `source_kind` (production_order, joiner, mrp, erp_pr, manual or replenishment), order (plan/department, `<plan>/<location>` for MRP, the ERP's requisition, or its own number when no ERP document stands behind it), product (kit; none for MRP and ERP requisitions), location, need-by (its earliest live line's), `department_code` (whose request buys the shortfall; else the setting `replenishment_department`), `requested_by` (the person, for a manual request), `cost_centre_code` and `gl_code` (the account the purchase request it raises is charged to: the department's cost centre at the place or the one chosen, and the item's or the chosen account), `priority` and `reason` (what the requester said), status (open, issued, cancelled; a cancelled one keeps its reason). Lines loaded after it is issued or cancelled get a new material request |
| demand_change | A change the ERP sent to demand already loaded (rule Q21), one row per file row (or one per cancel on Material requests, `kind` manual): kind of file, document and line, the requirement (when one), the material request, `what` (qty_down, qty_up, earlier, later, cancelled, unit, basis, header_qty, reference), `before` and `after` (quantity, need-by, status...), `effects` (stock released per item, request lines cut, requests cancelled, need-by dates moved, cases opened, whether the store check ran again), when |
| demand_change_case | A case a change left for a person, one per change and document: its task (kind `demand_change`, owner, due in `demand_change_case_days` working days on the place's calendar, escalation to the owner's manager), `owner_kind` (buyer: the excess is on an order, an RFQ or a request the buyer has, or an order promises later than the new date; store: more was issued than is now needed), document, lines and excess per item, amount (excess x the order's price, else the request's estimate; none for the store), and when closed the outcome (reduced, cancelled, kept_for_stock, expedited, not_possible, returned_to_stock, kept_for_production), note, who and when |
| stock_hold | A lot of stock held out of use (task 4.1): item, place, `quality` (quarantine or blocked), `qty` held and `left_qty` still held (open holds by quality add up to `stock_quality_level`), reason, reference, `source` (receipt: waits for the inspection of `gr_no`/`gr_line_no`; manual: held by the store; import: from `stock_held.csv`, `import_id` its id; decision: blocked from a quarantine decision, `parent_id` that hold; excess: goods above the order, waiting for the buyer), who held it and when, `closed_at` once nothing is left and `closed_by_doc` what closed it (the RTN, a scrap, or the receipt of a reversal) |
| stock_lot | One batch of one item at one place (WP15), made by one receipt line: the batch number, the manufacturing and expiry dates (none means it never expires), the receipt and line that made it, `status` (received: usable at once; quarantine: waiting for the inspection; released: the inspection let it through, `released_by`/`released_at`), and the certificate a category requires (`certificate_no`, the stored `certificate_document_id`, who verified it and when). What is left of it is the sum of its movements (`stock_batch_level`) |
| receipt_excess | Goods above an order, one row per receipt line (block 9, C3): the receipt and order line, quantity and unit, the quarantine hold, `status` (waiting, proposed, accepted, returning, returned), its buyer task, the acceptance proposal, the version the acceptance made, the return that took it back, who decided and why |
| supplier_return | A return to the supplier (RTN-<location>-<FY>-<seq>, task 4.3): one supplier and place, `status` (draft, dispatched, cancelled), `source` (store, gate, excess, unordered), the reason, the challan and vehicle, when and by whom dispatched, its buyer task |
| supplier_return_line | One line of a return: item, quantity and unit, `quality` (blocked, quarantine, none for goods never in stock), its hold and receipt line, the order line, `counted` (a manual hold of accepted goods counts back off the order), serials, the cost, the outcome (replace, no_replacement, none) with who and when, and the recovery claim it raised |
| recovery_claim | A claim back from a supplier after a counted return with no replacement, invoiced beyond what remains received (D-21, block 9; block 12 extends it): supplier, order line and return line, quantity, order price, taxable and CGST/SGST/IGST/total (as the order), the booked invoices that took the quantity, reason, `status` (open, settled, cancelled), the `debit_note_no` block 12 fills, who raised it and when |
| supply_risk | A late-supply case (rule Q17), one open per order and material request: its task (kind `late_supply`, owner the order's buyer, else the category's, else the first buyer; due in `late_supply_case_days` working days on the place's calendar; escalation to the owner's manager), `lines` (`mr_line_no`, `item_code`, `at_risk`, `promised`, `latest_arrival`, `need_by`, `po_line_no`, updated by each evaluation), `buffer_days` it was judged with, and when closed the outcome (expedited, accepted_late, bought_elsewhere by a person, a note for the last two; resolved by the system when nothing on it is at risk), note, who and when |
| event | Something that happened, recorded once by a key from its source (D39 rule 1, task 11a.1): `type` (`email.received`, `material_request.figures_changed`, `ai_cost.warn`, `<kind>.refresh`), `key` (the Message-ID, the request and its figures' hash, the month), source, payload, when it happened and was recorded, `status` (new, routed, ignored: no route, failed with a `note`), the workflow it joined. Unique on (type, key): a replay finds it and does nothing |
| workflow | The work on one business key by one capability (D39 rule 4, task 11a.2): `kind` (e.g. `planning.explain`), business key (e.g. the material request), capability, status (open, waiting, done, cancelled, handed_over), `basis_hash` (the engine's figures the work is based on), first and last event, agent run, the hand-over task. At most one open or waiting per kind and key: a second trigger joins it |
| recommendation | What an agent recommended (D39 rule 7, task 11a.3): capability, kind (`tool.<name>` for an agent's write), business key, workflow, run, event, the agent's words, `evidence` (tool results, documents, mails), `engine_figures` and their `basis_hash`, `rule_versions`, status (proposed, accepted, rejected, stale with `stale_reason`, superseded by a newer one, withdrawn, handed_over with its task), the proposal a person decides (closed `withdrawn` when the figures changed before the confirmation), `created_by`, `directed_by` (the person who asked the agent: never its confirmer), `decided_by` and when. The evidence and figures never change once written (a trigger) |
| ai_capability | One switch per AI capability of D49 (intake, planning, sourcing, execution, invoice_ap, monitoring, assistant): `enabled`, `checks` (the D54 checks given when it was last switched on: permission tests, eval, threshold and result, tracing, switch-off tried), when and by whom. On needs a second administrator; off is immediate and hands open work over as `ai_handover` tasks |
| email_message (outbox) | Outgoing mail is written `queued` with the work it is about and sent after the commit (task 11a.1): `status` (queued, sent, failed, cancelled; empty for incoming), `queued_at`, `attempts`, `last_error`, `sealed` (the full text with any signed link, encrypted, emptied once sent), `reply_to`, `sender`, `job_kind`. `body_text` never holds a signed link. `rfq_supplier.message_id` is the RFQ mail of that supplier |
| agent_run, model_call (tracing) | `agent_run` adds `capability`, `started_by` (`user:<id>`, `job:<id>`, `service:<name>`), `user_id`, `via`, `workflow_id`, `event_id`, `job_id`; `model_call` adds `run_id`, `capability`, `user_id`, `workflow_id`, `entity`, `entity_id` (task 11a.4). No prompt text is stored |
| planning_note | An explanation of a material request by the planning capability (task 11b.1): the agent run, `status` (accepted, or facts_only with `reasons`), summary and line texts when accepted, `snapshot` (the engine's figures it was given) and its hash: unique per request, so the same figures are never explained twice |
| joiner_kit | An office's kit per kind of new joiner (from `joiner_kit.csv`): kit, item, quantity per joiner, unit and `base_qty`; unique on (kit, item) |
| material_request_line | One component of a material request, in the item's base unit: need, `reserved_qty` (stock set aside, earliest need-by first, never more than is free: by the store check, and by the system whenever stock goes up), `issued_qty` (issued at production start), status. On an open line set aside plus issued never exceeds the need (a line cut below what was issued closes as issued); free stock is on hand less what open lines have set aside. Free stock goes first to what no purchase request covers, then to what a request not yet with the buyer covers, and that request line is cut by as much: set aside plus still requested never exceeds the need |
| material_request_buy | Which purchase request line buys a material request line's shortfall, and how much of it (cut, down to 0, when stock takes over). The view `material_request_cover` adds to each line what live purchase requests still bring for it (`requested_qty`: rejected or cancelled ones no longer count, and what already arrived on their orders, or was closed short, no longer counts, given to the lines earliest need-by first) |
| reservation_post | What the platform advised a company whose ERP owns the shelf to set aside, one row per material request line (Q2: advisory and posted). `qty` is the figure last advised, `state` is `advised` (waiting for the ERP), `posted` (the ERP took it, under its own `erp_ref`) or `failed`, with `attempts`, `advised_by`/`advised_at` and `posted_at`. Written by the reservation service only while the setting `inventory_owner` is `erp`: nothing is set aside in the ERP and nothing is mirrored. A company whose shelf the platform owns (the default) writes nothing here |
| stock_check | The store check as a proposal a storekeeper answers (D-4), one row per material request per run: `no` (`SC-000001`, from the sequence `stock_check_no`), `mr_no` (the material request it is for), `as_of` (the business day the stock was read), `trigger` (import, change, job: the 05:30 run, manual: a person asked for it, event: proposed again after the stock moved), `status` (proposed: waiting for the storekeeper, and still `proposed` after one of its lines was corrected; confirming: one person has claimed it and the work is under way, so a second click finds no `proposed` row; confirmed: its stock was set aside and its request raised; corrected: the same, with a corrected line; superseded: a fresh check replaced it unanswered), `rule_version` (the allocation rule it was worked out with), `submit_after` (send the request it raises for approval on confirmation; empty: the setting `store_check_submit` decides), and once answered `confirmed_by`, `confirmed_at` and `correction_reason`. Nothing is set aside and no request is raised until a person confirms; a check whose figures moved since it was proposed is superseded and replaced, never confirmed. A check whose stock is older than the company's `stock_freshness_days` is refused, naming the age and the threshold; the person who asked for the material (its creator, or its department's head) cannot confirm it |
| stock_check_line | The snapshot one line of that request shows the storekeeper, in the item's stock unit: `need_by`, `need_qty`, and what was already `issued_qty` and `reserved_qty` before the check. The stock it saw: `usable` (on hand), `quarantine` and `blocked` (held out of use), `safety` (kept back) and `free` (what may be set aside), and `stock_as_of` (the day that shelf last moved, which the freshness gate reads). The supply dated for that need, by the one rule D-5: `timely` (usable by the need-by: the arrival plus `receiving_buffer_days` working days of receiving and inspection) and `late` (later, so it covers nothing here). `from_incoming` is the part of the timely supply that stands on an order the supplier has promised. What the check would do: `from_stock` (set aside for the line) and `uncovered` (still short, to be bought). The storekeeper's own figure: `counted_qty` with its `correction_reason`, which may only lower the usable quantity (more stock is a stock count, never this screen) |
| supply_peg | Which order line a confirmed stock check relies on for which material request line (D-5, Q11): the order and its line, the item and place, the material request and its line, the quantity, who pegged it and the day. Written only by a confirmation; MRP never counts a pegged order line again |
| stock_count_proposal | A stock count a correction asked for (G11): the check and line it came from, the item and place, `books_qty` (what the check saw as usable), `counted_qty` (what the storekeeper counted), the difference and the reason. `status` proposed, approved or rejected; `proposed_by` and `proposed_at`; `decided_by`, `decided_at` and `decision_note`. One waits per item and location. Only an approval by a person other than the one who counted changes the balance, through `receiving.stock.post_count` (one audited adjustment) |
| product_demand | Sales orders and demand plan lines (finished products): why production orders exist; kept for reference |
| demand_import | One ERP import: source file or folder, per file what loaded, what changed, what was loaded before, what was left out and the mapping version used, `changed` (rows applied as changes), who and when. A cancel on Material requests is recorded as an import of its own. The action `demand.import` is held by the store and by Admin (the ERP administrator) |
| erp_column_map | The client's column names for each kind of ERP file (`columns`: our column -> theirs), versioned; an import uses the latest version and records which |
| vendor_statement | One supplier statement of account as imported (plan step 13): supplier, the period compared, the file's name and hash (the same file for the same supplier is imported once), how many lines, and how many came out matched, amount differs, only on their side, only on ours; who imported it and when |
| vendor_statement_line | The result of matching a statement, one row per line of theirs (`row_no` is the file's line) and per item of ours in the period that is not on it (`row_no` empty): date, type (invoice, credit_note, debit_note, payment), their number, their amount, our number (PI-... or PAY-...) and amount, the difference (theirs less ours), the outcome and the reason in words |
| bank_statement_line | Every line of an imported bank statement, kept once however often it is imported (`line_key` is a hash of direction, date, bank reference, narration, amount and its count in the file): `direction` debit (a payment of ours) or credit (possibly a return); status `matched` (its payment is settled), `waiting` (kept before the settlement ran), `open` (no payment fitted or a credit listed for a person; `why` says why) `confirmed` (a person said which payment it is: `confirmed_by`, `confirmed_at`), `not_ours` (a person said so, with the reason in `why`) or `bank_charge` (a withdrawal a person recorded as a bank charge; `gl_code` keeps the account from the setting `bank_charges_gl` at that moment, and the accounting export books it there against the bank); `payment_no` once known |
| cutover_import | One load of the open documents of the old system at cutover (task 7.4; dry runs are not kept): who, the files with their row counts, `loaded` and `already` per kind (po, goods_receipt, service_entry, invoice, advance, supplier_ytd), how many rows were left out, `control` per kind (the old system's count and total against what the company now holds from the files) and `control_ok` (readiness `cutover_import` needs the last load with nothing left out and control ok) |
| cutover_supplier_ytd | What was bought from a supplier earlier in the financial year in the old system (`fy` like 2026-27, `taxable`): tax at source (194Q) counts it, and then leaves out the invoices loaded at cutover, which it already holds |
| Cutover documents | An order loaded at cutover sits on a carrier request `CUT-<order>` (`channel` cutover, approved; its lines ordered, `est_source` cutover); its lines have `source` cutover; its receipts `posted_by` cutover and post no stock; its service confirmations `via` cutover; its invoices `channel` cutover, entered and matched by the platform's own rules; its advances in one paid run `CUT-<yyyymmdd>` |
| alembic_version | The migration revision of the database |
| tenant, tenant_database, tenant_setting, feature_flag, app_user, refresh_token | Control database: the companies, where each one's database is (the connection string is encrypted) and its migration revision, per-company settings, feature flags, logins (with failed-attempt lock) and refresh tokens |
| tenant (state) | `state` setup, cutover, live or suspended (D-04; `company_state.py` is the only writer), `state_before_suspension` (where a resume goes back to), `state_changed_at`. A new company starts in setup; a demo reset ends live |
| tenant_state_change | Every move of a company between states: from, to, when, by (`by_kind` user, operator or system, and who), `approved_by` (the second administrator of a go-live), `kind` of a suspension (commercial or security), reason. Insert only to the app |
| tenant_archive | The setup database a cutover kept (D-05): its name (`<database>__setup_<yyyymmddHHMM>`), when, the operator and reason, its audit row count and last hashes of `audit_event` and `setup_change`. Only the owner reads it; the app login cannot connect |
| app_user.provisioned_at | Set once the person's profile is written in the company's database (DF-36); until then the login cannot sign in. `p2p.cli user repair` finishes or removes logins a creation left half made |
| job (cancelled) | A job of a company moved to cutover is `cancelled` (it pointed at test data); a company in cutover or suspended runs no job |

## D. Hidden truth (G, read only by tests)

**truth_item_demand** · item_code, location_code, pattern enum(steady,seasonal,trend,intermittent,lumpy), mean_per_month, cv, season_peak_month, trend_pct_per_year, stockout_periods

**truth_supplier** · supplier_code, profile enum(reliable,average,poor), lead_days_mean, lead_days_sd, on_time_prob, part_delivery_prob, rejection_rate, price_drift_pct_per_quarter, invoice_error_rate, reply_hours_mean, writing_style

**truth_case** · case_id, type, documents, cause, expected_result, planted_on

The profile companies (`apex`, `brightwave`, written by `datagen/generator/company_profile.py`) write `truth_supplier` with the columns supplier_code, profile, on_time_prob, part_delivery_prob, rejection_rate and writing_style (taken from the profile's supplier behaviour), have no `truth_item_demand`, and add these answer keys:

| File | Columns | Meaning |
|---|---|---|
| truth_shortfall | material_request_no, line_no, item_code, needed, on_hand, on_order, held_for_earlier, reserved, short, request_no, request_line_no | Stock first: what each material request line needed, what was on hand and on order, what earlier requests already held, what it reserved and what was short (the requisition line that asked for it) |
| truth_combined_lines | po_no, po_line_no, request_no, request_line_no, item_code, qty, route | Which requisition lines went into which order line, and the buying route: contract, single_source, emergency, safe_reorder or rfq |
| truth_supplier_selection | rfq_no, rfq_line_no, item_code, qty, value_counted, quotes_required, suppliers_asked, options, selected, reason | Per RFQ: the item's value over 30 days, quotes needed (two up to the threshold, three above), every quote (`supplier:price:delivery days`), who was chosen (two when split) and why |
| truth_grni | month_end, receipt_no, po_no, po_line_no, item_code, qty_accepted, qty_invoiced, qty_not_invoiced, value_not_invoiced | Goods (and services) accepted but not covered by a valid invoice received by each month end, at the order price |
| truth_payment | invoice_no, supplier_code, total, tds_section, tds_amount, net_payable, due_date, msme, status_at_cutoff, paid_on | Per payable invoice: tax at source, the net to pay, the due date (MSME limit for micro and small suppliers) and when it was paid |
| truth_po_versions | scenario, version, location, place, qty, unit_price, price_record_version, taxable, cgst, sgst, igst, total, rule, approver, material, reasons | Block 7: per scenario of `version_scenarios:` (spec section 7) and per version of its order: the delivery place and its state (the place of supply), the line, the contract price version, the tax (CGST = SGST, each half up, when the supplier is in that state; else IGST, half up once), the approving rule and person (a maker of the version never approves it; a version that is not material carries the approval it is measured from), and whether it is material against the last approved version with the reasons |
| truth_supplier_confirmation | scenario, figure, value | Block 8: scenario P's line amounts, GST and total and version 2 of K3; K3's sending, due and acknowledgement days of each version; the line dates accepted in K4 with their reminder days (before each line, and overdue on the late line); the chaser days and the overdue task (K7, K7b), and the days late (K9, Q), all on the delivery place's calendar (Chakan: Monday to Saturday, its holidays) |
| truth_period_sourcing | scenario, line, item, location, period_from, period_to, qty, suggested_qty, supplier, net_price, taxable, cgst, sgst, igst, total, rule, approver, ceiling, contract_code | Block 5: per period RFQ scenario of `period_scenarios:` and line, the engine's suggested quantity (the larger of the open requirements in the period and the history's orders of the 12 months before, pro rata, rounded up), the awarded value with GST by the states, the `po` band and person that approve it (an automatic band moves up) and the draft contract with its ceiling (before tax); `P1-use` is the later request bought on that contract |

Their `truth_case` types: duplicate_invoice, price_mismatch, qty_mismatch, part_delivery, failed_inspection,
receipt_without_po, supplier_date_change, unmatched_bank_line, invoice_not_received, grni_month_end, split_order.
`history/vendor_statement_line.csv` (supplier_code, statement_date, supplier_invoice_no, invoice_date, amount,
our_invoice_no) is a supplier's month-end statement; a blank `our_invoice_no` is an invoice that never reached us. A
receipt sent again after a rejection says so in `goods_receipt.remarks`. `approval_event.action` can be `reminded` and
`po_event.type` can be `dispatched` (the dispatch note in `new_value`).

## E. Answer keys (G, one JSON line per document or case)

quotes.jsonl · invoices.jsonl · credit_notes.jsonl · emails.jsonl · requests.jsonl · mismatch_cases.jsonl · assistant_questions.jsonl · certificates.jsonl · attacks.jsonl

Each line holds: file, layout, hold_out, the true values, and for planted cases the true cause.

## E2. Cutover files (G, in a dataset's `cutover/` folder; never loaded by a demo reset)

The documents still open in the old system at the history's cutoff, for `p2p.cli company cutover-import` (or the upload on
the Go-live tab), derived from `history/` by `datagen/generator/cutover.py`. Columns are those of `history/` so a legacy
extract maps one to one; the templates are `GET /api/company/cutover/templates/<file>`. An order is open when a line is
not fully received or invoiced, or an invoice on it is unpaid; what a paid invoice already settled stays in the old system
(a line is carried with its open quantity, its receipts less what paid invoices covered). `cutover-bad/` (Apex) adds one
planted row per check; `truth/truth_cutover.csv` (company, kind, key, expected loaded or left_out, reason_contains, amount)
names every document and the totals (open payable, received not invoiced, advance balance; overall and per supplier).

| File | Columns | Meaning |
|---|---|---|
| po.csv, po_line.csv | order: no, supplier, ship-to, created, payment terms, status (approved, sent, acknowledged, received), buyer, contract, terms, totals; line: item, qty, unit, price, GST rate, dates, cost centre, GL, received and invoiced | Open orders; totals are recomputed (Rs 1.00 tolerance) |
| goods_receipt.csv, gr_line.csv | as history; `inspection_status` not_required, passed or failed (pending is refused) | What was received and accepted; no stock moves |
| service_entry.csv | no, order line, period, amount accepted, by, on | Services confirmed in the old system (Brightwave) |
| invoice.csv, invoice_line.csv | as history, plus `paid_amount` (a part-paid invoice is refused, OP-9) | Unpaid invoices: received, approved or blocked |
| advance.csv | payment no, order, paid on, gross, taxable, tax at source, recovered gross and taxable, UTR | Advances paid and not fully recovered |
| supplier_ytd.csv | supplier, fy, taxable | Bought this financial year in the old system |
| control.csv | kind (po, invoice, advance), count, total | The old system's own totals |

## F. ERP input files (G, in a dataset's `inputs/` folder)

Our own simple CSV templates (decision D36) for what a company's ERP or planning sheet tells purchasing. They are not
loaded by `import masters`; `import demand` (and the upload `POST /api/demand/import/<kind>`) loads production orders,
their lines, MRP results, sales orders, the demand plan, joiner kits and the joiner plan, as CSV or Excel. A client's own column names are mapped to
ours by `erp_column_map`. Quantities are in the item's unit unless `unit` names another one with a conversion.

| File | Columns | Meaning |
|---|---|---|
| product.csv | product_code, name, unit | What the company makes |
| bom.csv | product_code, item_code, qty, unit | Materials for one product (optional; used to work out the production order lines) |
| sales_order.csv | order_no, customer, product_code, qty, need_date | A customer order |
| demand_plan.csv | plan_no, product_code, qty, period, status | Planned sales for a month (`YYYY-MM`) |
| production_order.csv | order_no, product_code, qty, need_by, reason, location_code, status | What to make by when; reason is the sales order or demand plan; status blank or `open`, or `cancelled` (sent again cancelled) |
| production_order_line.csv | order_no, item_code, qty, unit, need_by, status | The materials an order needs: the bill of materials times the order quantity (unit and need_by may be blank: the item's unit, the order's date) |
| mrp_result.csv | plan_no, line_no, item_code, qty, unit, need_by, location_code, basis, status | What the ERP's material planning says is needed, per plan line; basis `gross` (blank) or `net` (the ERP already netted stock). Apex has MRP-2027-01 for DP-2027-01 |
| joiner_kit.csv | kit, item_code, qty, unit | An office's "materials per joiner": what each kind of new joiner gets (unit may be blank: the item's unit) |
| joiner_plan.csv | plan_no, department, kit, count, start_date, location_code, status | How many people join a department, with which kit, from when; each row becomes its kit's items times the count, needed by the start date, and one material request per plan and department (location may be blank: the main stock location). A moved start date is the old row cancelled and a new row |
| erp_pr.csv | pr_no, line_no, item_code, qty, unit, need_by, location_code, department_code, basis, status | The ERP's own purchase requisitions, one row per requisition line: demand like an order's component, one material request per requisition (`source_kind` erp_pr), `basis` `gross` (blank) or `net` (the ERP already netted stock, so `netted_by_erp` is set and the store does not count the shelf again). A department that is not the company's is left out with the reason |

A row of these files sent again with other values is applied as a change (rule Q21; refused only for a changed product,
location or item: cancel and send a new one). `changes/<scenario>/` holds the changes of the demo scenarios (Apex A1-A5,
A5b, M2, R1; Brightwave B1-B4; never loaded by a demo reset) and `truth/truth_demand_change.csv` (scenario,
mr_order_no, item_code, location_code, need, reserved and open request before and after, buyer_case_qty,
store_case_qty, new_request_qty) what each must do, worked out by the generator from the raw files: one row per material
request and item touched, `before` after the scenario's setup (a new material request of the same order has need_before
0).

`inputs/history/` holds the same files over the twelve months of history, each with a `status` (sales orders delivered,
production orders completed, lines issued, joiners joined), plus the material requests the platform has no table for
yet: `material_request.csv` (mr_no, source, department, requested_by, raised_on, need_by, status; source is the
production order, `JP-YYYY-MM/<department>` or `replacement`) and `material_request_line.csv` (mr_no, line_no,
item_code, qty, unit, issued_on, status).


---

## Notes on the generated dataset (version 2.1)

Additions and differences between this dictionary and what `datagen/generator` writes:

- **Added tables:** `sanction_entry` (fictional sanctions list, master), `truth_match_expected` (truth: the match result a correct platform must reach for every invoice, with the planted cause), `tds_challan` carries a `section` column (194Q, 194C or 194J), `return_to_vendor`, `po_schedule`, `po_charge`, `invoice_charge`, `advance_adjustment` are generated.
- **Extra columns:** `item` has `gst_rate_before`, `gst_rate_after`, alternative rates, `gst_rate_change_date`, `gst_rate_confidence`; `email_message` has `kind`, `style`, `supplier_code`; `item_location` has `order_qty`; `truth_item_demand` has `seasonal_amplitude`; `payment` has type `advance` for the five 30%-advance suppliers; `tds_entry.payment_no` is filled (and `invoice_no` blank) for TDS deducted on advances.
- **Prospective suppliers:** three suppliers have status `draft` (SUP-0061 to SUP-0063): one matches the sanctions list, one has incomplete documents, one is clean. They have no contracts or orders.
- **Reference tables written to `reference/`:** `gst_state`, `uqc_unit`, `gst_rate_goods`, `gst_rate_services`, `gst_rate_history`, `tds_section`, `rbi_bank_rate`, `compliance_parameter`. The full `pincode_directory` and `hsn_sac_codes` lists stay in `data/reference/`.
- **Not generated:** `document_template`, `terms_template`, `document_file` (the invoice and reply documents themselves come from `datagen/generator/documents.py`, with an answer key `documents/manifest.json`), `match_result` (platform output) and the tables that only the running platform produces.

## Changes after the data audit (version 2.2)

Two independent audits (transactions, tax and payments; master data and realism) found problems that were cleared in this version:

- **Suppliers:** draft suppliers never transact; composition and unregistered suppliers only supply inside their own state; documents (insurance, licence, GST, Udyam, agreement) have varied dates; `turnover_band` is derived from turnover.
- **Master data:** every item HSN/SAC validates against the code directory; cost centre, GL and budget lines agree with the delivery location; budget plan covers every cost centre and project; discrete items (nos, sets, pairs) are planned and requested in whole numbers; contracts respect their ceiling and dates.
- **Orders:** a PO is never created before its request approval plus two days; contract usage is tracked; ordering is spread across weekdays; if a supplier declines a PO the lines are re-sourced; some suppliers never acknowledge (`po_not_acknowledged`); promised dates agree across the lines of one PO.
- **Tax and money:** TDS thresholds are tracked per section; advances are paid before the first invoice of their PO; invoice and credit note totals round half up; credit notes carry an IRN for e-invoice suppliers; e-way bill on invoices follows the goods receipt.
- **Payments:** each payment run has a two-step approval (finance manager, then CFO); MSME late payments produce a supplier follow-up email; challan numbers are unique.
- **Cut-off:** nothing happens after 31 Oct 2026. POs, RFQs and RFQ invitations dated after it have blank timestamps and a `draft` status instead of a leaked date.
- **Emails:** invoice emails arrive in the `invoices@` mailbox; new kinds `substitution`, `bank_change`, `attack` (instructions hidden in an acknowledgement) and `payment_followup`, each with a truth case.
- **Reproducibility:** one set iteration made output depend on Python's hash seed; fixed. Two runs of the same seed are byte-identical.

Accepted simplifications (not fixed on purpose): MSME interest is recorded but not paid in the bank outflow; TDS on the original invoice is not reduced when a credit note follows; no stock returns or adjustments other than returns to vendor; all services use the base unit "OTH"; "blocked but paid" invoices carry no variance-approval record; six request lines for plant cost centres are delivered to the head office.


### Supplier communication and intake additions (platform)

`supplier_message` keeps each supplier email read by the supplier communication agent (class, reading, what was applied, the buyer task it opened); `po_commitment` records a quantity a supplier committed to within the accepted percentage (the order itself is never changed by an email); `supplier_chase` records each reminder or part-delivery chase so repeats are limited by `supplier_chase_days` and `supplier_chase_max`. A promised date within `supplier_date_days` moves the open lines' promised date through the gate `supplier.change`; reminders go through `supplier.remind`; anything else (price, substitution, late date, quantity beyond `supplier_change_pct`, questions, bank-detail changes) becomes a buyer or AP task with a drafted reply. The intake agent reads attachments of request emails, makes service and capex drafts as free-text lines, answers a follow-up message from the requester's own open request, and warns about a split order within `split_order_window_days`. A request, in plain words or on the
form, is routed by item kind: a stocked item becomes one material request (kind `stock`) the store checks, a service or
non-stock item a draft purchase request at once, and a mixed request makes one of each. It asks one question at a time
(which item, how many, a firm date when the message only says "next week", the place, and the cost centre when the
department has several at that place and none is its own); the cost centre and account are kept on the material request
(`cost_centre_code`, `gl_code`) and reach the purchase request the store check raises. The files attached to the message
stay on what it raised (`document.linked_type` `request` or `material_request`).

Approval bound to the version (block 4, task 0.2; DF-07, DF-08, Q19). Each `po_approval_step` keeps the `version` of the order it approves; an approver states the version they saw and is refused if the order changed since. When an order becomes approved, `po.approved_version` is its version and **po_approved_version** keeps what it said · id, po_no, version (unique per order), approved_at, approved_by (org codes joined by `,`, or `rule:PO-01` for a touchless order, `backfill` for orders approved before the block), rule_code, rule_version, band_max (the approving `po` rule's top; empty for the top band), total, snapshot (supplier_code, ship_to_location, payment_terms_code, lines: line_no, item_code, qty, unit_price, need_by). A revision is measured from the last approved version: a price up, a quantity above the approved one, an item changed or a new line, another supplier, delivery location or payment terms, a need-by moved more than `supplier_date_days` either way, a total above `band_max`, or a higher total is material and approved again on the `po` rule of the new total (`po_amendment` rows are not read); anything else carries the approval. A materially revised order is never touchless (check `touchless.revision`) and is not sent until approved. A supplier's price change is judged from the first approved price (`po_change.base_value`), so small rises add up; the variance of a rise a maker of the order may not accept is (new - base) x quantity.

Purchase order versions (block 7, task 0.2 versions, D48). **po_version** keeps every version of an order · id, po_no,
version (unique per order), made_at (on the business date), made_by (`user:<id>`, `service:ordering`,
`service:supplier-change` for a supplier's price a person accepted, `cutover`, `backfill` for the current version of an
order made before the block), reason (the revision's; none for version 1), snapshot (header: supplier_code,
ship_to_location, buyer_gstin, payment_terms_code, delivery_terms, contract_code, taxable, cgst, sgst, igst, total;
lines: line_no, item_code, description, qty, uom, unit_price, gst_rate, taxable, cgst, sgst, igst, need_by,
price_record_id, contract_version, status; charges: type, amount, gst_rate, cgst, sgst, igst), document_id (the PDF
mailed for the version, `document.doc_type` `po_version`, stored once and attached to the mail by id; empty for a version
never mailed), sent_at, sent_to, acknowledged_at, acknowledged_by (`kind:id`), ack_via (`link`, `app` or `email`).
`po.acknowledged_version` is the version the supplier acknowledged; a revision clears it with `acknowledged_at` and the
older version keeps its acknowledgement on its own row. A respond link (`supplier_link.po_version`) answers only the
version it was mailed with. A buyer changes the delivery place (tax worked out again from the new place of supply and
the place's GSTIN; refused after a receipt, a dispatch note, or for a contract price that does not apply there), the
payment terms (refused once an invoice or an advance exists), the delivery terms (1 to 200 characters), or moves a
contract line to the contract price in force (`po_line.price_record_id` changes only then, when the order is made, and
when a supplier's price is accepted, which clears it). Delivery place and payment terms are material; delivery terms are
not (Q19; OP-2 waits for the owner). `po_revision.changes` gains `{"header", "from", "to"}` entries (and `gst` for a
place) and a line's `contract_version` `{from, to}`. A touchless order a person changes is no longer touchless.

Supplier confirmation (block 8: task 1.3 acknowledgement code, 11b.3, D53, DF-27). A supplier's answer from a respond
link needs a one-time code (`one_time_code.purpose` `po_answer`, `ref` `<po_no>:<link id>`, `address` the contact)
emailed only to **supplier_link.sent_to** (the address the link's mail went to), while it is a registered contact of an
active supplier; the dispatch link needs none. The version's **po_version** row keeps how it was acknowledged, written
only by `orders/dispatch.acknowledge` · ack_address (the contact's address, link or email), ack_link_id, ack_code_id,
ack_email_id, ack_sender_auth (the mail's sender check, `{server, spf, dkim, dmarc, verdict}`), ack_change_ids (the
supplier's changes an accepted answer was made of: an answer all accepted whose last version carried the approval is
that version's acknowledgement, `ack_via` `app`), ack_note (the buyer's note of how the supplier confirmed; required).
An acknowledgement carries a date per open line (`formulas/deliveries.check_promised`: not in the past, a working day of
the delivery place, at most `supplier_date_days` calendar days after the date ordered; the buyer's record may give a
closed day, said back as a warning); each goes to
`po_line.promised_date` and to a **po_commitment** row · po_version, source (`ack_link`, `ack_email`, `ack_app`,
`agent_date` for one line's date moved by the agent, `agent_qty` for a quantity noted), acknowledgement_id (the
`po_version` row). A line's due date is its promised date, else its need-by date (`line_due`): late-delivery alerts,
the store's list and delivery reminders go by line on the delivery place's calendar. **po_change.po_version** is the
version a change was asked on; status `stale` when the order changed since in another way (OP-11). An outbound order
mail records **email_message.po_version**: a reply answers the version of the mail it threads to (no thread: version 1
if there was never another). An emailed acknowledgement is recorded only from a registered contact with sender
authentication `pass` and the gate `supplier.change` allowing (OP-4 interim, `supplier_comms.EMAIL_ACK`); `none` makes a
task `supplier_ack_confirm`; `fail` is not read (task `supplier_sender_check`). A reply the model calls an
acknowledgement that gives another delivery date is judged as a date change first (`supplier_comms.date_to_judge`). **supplier_chase.po_version**: chasers
go on working days of the delivery place, the first once `supplier_ack_due_days` working days after the version's
`sent_at` have passed, then every `supplier_chase_days` working days, at most `supplier_chase_max` per version (both
settings); then one task `po_ack_overdue` for the buyer (escalating to the purchase manager), done when the version is
acknowledged, revised or the order cancelled. Supplier scoring counts acknowledgement timeliness per sent version: a
version counts when acknowledged or when its due day passed before a newer one replaced it.

## Budget engine and forward buying (block 3: tasks 3.7 and 13.5)

What counts against a budget (FR27): for a GL account and a holder (cost-centre scope or location), `used = held by
requests + held by orders + spent`, read from the view `budget_use` (part, request_no, request_line_no, po_no,
po_line_no, gl_code, cost_centre_code, department_code, charge_location, location_code, period, amount, allocation_seq,
and since migration 0302 `invoice_no` (a bill without an order, or the invoice whose payment made an actual) and `gr_no`
(the receipt that made an actual), so the Budgets page names the documents behind its figures). Held by requests:
request lines `open` or `sourcing` on requests `submitted` or `approved`, at qty x estimate, whatever their date (open
commitments carry into a new year). Held by orders: order lines not cancelled or closed on orders not cancelled, rejected
or closed, at (qty - short closed) x price less what is already actual on the line, never below 0, before GST, charges
never. Spent: `budget_actual` rows of the financial year up to the end of the budget period. The budget period
(decision 12) is the setting `budget_period`: `month` (the default: 1 April to the end of the month checked), `quarter`
(1 April to the end of the current quarter: Apex) or `year`; the budget rows counted are the same months, so what was not
used in an earlier month is still there, and a new financial year starts again from April. Every budget figure counts
this one window (`approvals/budget.py` `window`): the check, the variance view, the Budgets page, the Manager card, the
alerts and the budget-change decision page; each `request.budget_check` entry keeps the window it used (`period_basis`,
`period_from`, `period_to`, and `period` in words, "FY 2026-27 Q3"). The request checked counts in none of
them. A closed request no longer counts at its estimate: its orders and actuals do. `request.budget_check` entries and
`GET /api/budgets/check/{no}` carry `held_by_requests`, `held_by_orders`, `spent` and `committed` (their sum).

When spend is actual (D-10): a stocked item when its goods are accepted (at once, or when inspection accepts them), at the
order price, in the month of acceptance (`budget_actual.source` receipt, `gr_no`); a rejected quantity never. Anything
else when its invoice is paid, at the line's taxable value, in the month the invoice was received (`source` payment); an
invoice's freight and packing less a discount taken are one more row (no order line). Invoice price differences on stocked
lines are not posted (PPV, task 13.2). `budget_actual` keeps `po_no`, `po_line_no`, `request_no`, `request_line_no`,
`location_code`, `event_period` (the month it happened) and `period` (the month it is booked in) and `posted_at`. One
writer: `approvals/budget_ledger.py` (audit `budget.actual`).

Months (D-09): a month is `locked`, `open` (ended and not locked) or `future` (not ended: the current month, which
still takes postings, and the months after it). Finance (`budget.manage`) locks a month that has ended once every earlier month of its year is
locked (`budget.period_lock`); a lock is never undone in Phase 1. An actual whose month is locked is booked in the first
open month after it, keeping `event_period` (`budget.actual_moved`). A masters import leaves out a new budget row for a
locked month ("period 2026-11 is locked"). The year end (`budget_year_end`: fy, closed_by, closed_at, note, carried,
totals; from 1 April, `budget.year_close`) locks the year's months not yet locked and keeps the open commitments carried
per account, cost centre and location; unspent budget lapses. A budget adjustment (supplement, return, transfer) is the
proposal `budget.adjust`, decided by another holder of `budget.manage`, written as `budget` rows of kind `adjustment`.

Forward buying (13.5): `forward_buy` keeps one recommendation (item, location, the anchor request line, status open,
accepted, approved, declined, rejected, superseded or lapsed; the rule label, the `rule_evaluation` and benchmark it used;
price now, trend now, slope, dip, average use, cover, the months with expected price, net saving per unit and quantity;
the quantity in purchase units and stock units, estimate, value, gross saving, holding cost, net saving, the limit that
set the quantity; the explanation and its source template or ai; the buyer's decision, accepted quantity and net saving,
the proposal `forward_buy.approve`, the approver, the request it made, superseded_by, lapse_reason). At most one is open or
accepted per item and location. The limit, when several bind: budget or storage, then holding cost, then shelf life, then
the cover months; `need` when the cover (stock and open supply) already meets part of the need ahead (need ahead in a
month = max(open material requirements due then, 12-month average use)). The rule versions are changed from the admin
app (`/api/setup/forward-buy`, answered 202 with a proposal a second administrator approves, D-22; audit
`forward_buy_rule.change`); the approver of the extra quantity is the `forward_buy` row of `approval_rule`.

## ERP to MRP (the feed from the client's system to the store)

An item now says how it is supplied: `item.make_or_buy` (`make` or `buy`), `item.low_level_code` (the level at which MRP
nets it; a component's code is higher than its parent's) and `item.lot_size_min` (the smallest quantity it is bought in).
The lead time is the item's `default_lead_days`, or `item_location.lead_days_override` at a place.

A bill of materials is versioned per parent: `bom` (parent_item_code, version, effective_from, effective_to, status
`draft`/`active`/`obsolete`, source), and `bom_line` (line_no, component_item_code, qty_per, uom, scrap_pct). The one in
force is the active version effective on the day, highest version wins. Quantities are Decimal(18,4); nothing about a
bill is money.

`bom.bom_type` says which kind of bill it is. `assembly` (the default) counts `qty_per` pieces per unit of the parent.
`formula` is a recipe: `qty_per` is the material of one batch of the parent, `batch_qty` is what one batch holds before
the loss and `yield_pct` (above zero, at most 100) is the share of it the process turns into good output. MRP plans a
formula item in whole batches of `batch_qty x yield_pct / 100` and claims every component once per batch started; a
packaging bill is the packaging lines of the finished item's own formula bill, not a separate table. `yield_pct` defaults
to 100, so an assembly bill is unchanged. The ERP sends the three columns with every line of the parent
(`erp/bom.csv`); absent, the bill is an assembly bill.

`erp_connection` is the link: name, system, `kind` (`simulated`, `sftp`, `api`), the schedule (e.g. `daily 05:00`),
status, `last_sync_at`, and a `config` JSON that holds what the connector needs (the demo's dataset folder, a client's
drop folder, or an endpoint and field map per entity — never a secret). `erp_sync_run` is one pull (connection, trigger
`manual`/`schedule`/`retry`/`demo reset`, started_at, finished_at, status `running`/`done`/`failed`, ran_by, note).
`erp_sync_record` is one row the ERP sent: entity (item_master, bom, stock, open_po, production_plan), its key, the
outcome (`loaded`, `updated`, `rejected`) and, for a refused row, the reason. The counts on the screen are read from these
records, never typed. What a sync writes, per entity: items through the master upsert, bills through `masters/bom.py`,
stock as a count (`receiving/stock.post_count`, reason "ERP stock on hand, synced"), open orders as acknowledged orders
(`erp/open_orders.py`, tax and totals from `formulas/orders.py`), and the plan as one demand import plus
`production_order` rows. A second sync changes nothing and says so. Audit actions: `erp.connection`, `erp.item`,
`bom.import`, `erp.open_order`, `erp.production_order`, `erp.plan_change`, plus `stock.adjust` and `demand.import` where
the existing services write.

`mrp_run` keeps one run of the plan through the bills: its number, plan_no, when, who, the parameters it used (the plan,
the day, the place, the orders, the bill versions, the working week) and its status (`done`, `superseded` by a later run,
`released`). `mrp_line` is one line per item of that run: level, make_or_buy, the parent it is pegged to and the plan order
it belongs to, the date it is needed, the figures the netting used (gross, usable `on_hand`, acknowledged `incoming` that
arrives by that date, `safety`), what came out (`net`, `planned_qty`, `order_by`, `lead_days`) and the unit.

The arithmetic (`formulas/mrp.py`, pure): `net = max(0, gross + safety − free stock (on hand less what open material requests hold) − incoming in time)`; quarantine
and blocked stock never cover; lot for lot but never below the minimum lot; the order date is the need date less the lead
time in the place's working days (its working week and its state's holidays); a MAKE item's planned quantity becomes its
components' demand at the parent's order date, and a component shared by several parents is netted once, at the earliest
date. Planned MAKE lines are production orders on the screen, not shop-floor work.

Release (`mrp/service.py:release`) writes one `material_requirement` per short buy line — `source_kind='mrp'`, the run's
number as `source_doc_no`, `mrp_run_id`, `need_by` the line's need date, and **`basis='net'`**: the ERP has already
counted the stock, so the store check takes none in place of buying. Then the existing path runs unchanged:
`requests/material.make_requests` makes the material request and `requests/stock_check.propose` leaves the storekeeper a
proposal. Nothing is reserved by a release.

Who may do what: `master.view` (Admin, Buyer, Store, Approver, Planner) opens Items, BOMs and Locations; `mrp.run` and
`mrp.release` (Planner) run the plan and hand the buy lines to the store; `admin.erp` (Admin) owns the link, and the
demand import is the store's (`demand.import`). Admin is a setup role and holds no business permission. The Planner is a
login role of its own (`users.ROLES`), and a person holding the planner job gets it.

Match and cases (block 11). **invoice** gains `variance_accepted` (the price variance a person accepted, paid with the invoice) and `match_rules` (2 on a match or release from block 11; null before). **match_result** keeps every reason of a line in `reasons`, the rupee `variance_value`, the rule set `rules` (2 from block 11, 1 before) and `resolution_kind` (`price_accepted` for an accepted price line, else `released`). A match locks the invoice row and then its `po_line` rows in `(po_no, line_no)` order; the accepted quantity less the booked invoices is worked out under that lock, so the invoiced quantity never exceeds what was accepted (AT-05). A quantity or service hold is matched again by the receipt, inspection or service confirmation that raises the accepted quantity; a price block is not. A release is the proposal `invoice.release_block`: a price variance only by the person the `price_variance` rule names (or their deputy), never the enterer, the asker, a requester or service confirmer, a receiver or an order maker; the executor re-checks the quantities under the same locks and leaves the invoice blocked if the goods were taken. A quantity or service hold is never released. **task** gains `case_key` (the one open case of a stuck item, unique while open or overdue), `step` (the row's owner step) and `resolution` (resolved or handled_otherwise). Every exceptions row is a case: the task it already is, or an `exception` task whose assignee is the person named on the row, else the document's own person, else the first login that may act, with `case_due_days` x 9 working hours on the company calendar and the assignee's manager then that manager's manager as its chain. The sweep resolves a case whose row is gone; a person reassigns it, re-checks it or (a failed mail only) closes it with a note. **invoice_diagnosis** gains `query_email_id`, `query_sent_by` and `query_sent_at` (AP's query, sent through the outbox, never by the agent).
## ERP data quality (WP12)

`external_ref` is what the ERP calls a thing and which of our rows it is: entity (item, supplier, location, customer, po,
production_order), `internal_id` (our code, the primary key), `system` (the connector a key came from, `erp:simulated` /
`erp:sftp` / `erp:api`, or the connection's own `external_system` config), `external_key`, `external_label` (the name the
ERP sent), `source_owner` (the row's hint), `first_seen_at` and `last_seen_at`. One key names one row within an entity and
system (unique `(entity, system, external_key)`); one row may keep several keys
(an order's own number here, then the number the ERP gave it when it was posted). The sync resolves a row by its key
first: a key already known wins over the code in the row, so a client's own item number lands on the same item every
time, and a key that claims a second existing row is refused with both named, never written over. A new key whose name is
an item we already have is taken in with a note that it may be the same thing. Written only by `erp/external_ref.py`
(audit `erp.external_ref`). `source_owner` is only a hint; the `field_owner` matrix below is what enforces ownership.

`field_owner` (entity, field, owner `erp`/`platform`, set_by, set_at) is the ownership matrix: both writers read it. An ERP
sync writes only the fields the ERP owns (`erp/master_sync.py` now asks the matrix instead of a fixed list) and a masters
import leaves them alone with a warning ("name stays as the ERP keeps it"); a field with no row is the platform's. A
person's change through `ownership.refuse_edit` is refused while the ERP owns the field. Seeded for `item`: the twelve
fields the ERP kept, plus the platform's own (GST rates, HSN, ABC class, flags, GL, brand, pack size). Changed by an
administrator (`PUT /api/erp/ownership/{entity}/{field}`, audit `erp.field_owner`).

`erp_freshness` (entity, `last_synced_at`, `last_run_id`, `threshold_hours`) is how old each thing the ERP sends is and the
company's own threshold. The sync records one row per entity it took in whole. An entity that never came from the ERP is
not tracked (so a company without an ERP connection is never held up); a tracked one past its threshold is stale and
`erp/freshness.py:paused()` says so in one sentence with the age and the threshold. The automatic steps that read it pause:
a touchless order's own gate test (`orders/touchless.py`, checks `item_master`, `stock` and `open_po`) fails with that
sentence, so the order goes to a buyer. Defaults: stock and open orders 24 h, the production plan 48 h, the item master and
the bills 168 h. Thresholds change from the ERP screen (`PUT /api/erp/freshness/{entity}`, audit `erp.freshness`).

`item_uom_conversion` (item_code, from_uom, to_uom, factor, note) is how many of our unit one of the ERP's makes, per item.
`erp/uom.py` converts to four places with the row or its inverse, and a pair with no factor is a refusal naming both units
and what to give ("give the conversion ... and the row is taken"), kept in the run's record: that is the conflict report.
An ERP stock row may carry `uom` (converted before the count) and an open order line keeps the ERP's quantity in `qty`
and ours in `base_qty`. Recorded with `POST /api/erp/uom` (audit `erp.uom`).

`erp_posting` is one document handed to the ERP: connection, entity (`po`), `document_no`, `version` (unique together with
the connection), `idempotency_key` (`po:<number>:v<version>`, unique), status `pending`/`posted`/`failed`, `attempts`,
`next_attempt_at`, `erp_document_no`, `last_error`, `system`, `task_id`, `posted_at`. Posting the same number and version
again returns the same row; a `posted` row cannot exist without the ERP's own document number (the table's own check), and
that number is kept as an `external_ref` of the order. A failure waits 1, 2, 4, 8 and 16 minutes between attempts; the
fifth marks it `failed` and opens one task `erp_posting` for the administrator. A connector that cannot take documents
back (a folder drop) says so, and every attempt records why. `POST /api/erp/postings`, `POST /api/erp/postings/{id}/attempt`
(a person's nudge), the job `erp_post` (audit `erp.posting`, `erp.posted`, `erp.post_failed`, `erp.posting_case`).

The connection's name and system are never a demo company's: a connection nobody named is called "ERP" and "ERP
(simulated)"; the demo's own names come from its profile (`erp:` in `datagen/catalog/<name>/company.yaml`).
## A request's structure: allocations, versions and its stage (WP9)

**Allocations.** `pr_line_allocation` holds the parts of a request line when it is charged to more than one place: the
line, its `seq`, a `cost_centre_code`, `gl_code` and/or `project_code` (at least one), and its share as a `qty` (in the
line's unit) **or** a `pct` (never both), with the money it carries in `amount`. `formulas/allocations.split` is the one
place that shares the line out: each part's fraction of the line's value in paise, the last part taking the remainder, so
the parts add up to the line exactly. The database refuses a split that leaves the line short or long, or that says both a
quantity and a percentage (constraint triggers from migration 0247, checked when the transaction ends so a service may
lower a quantity and re-share the line in one step). A line with one part also carries that cost centre and GL account on
itself, so every reader that charges a line to one cost centre keeps working; a line with no allocations is one part of
the whole line, as before. `pct` and `qty` are the only figures a person gives; `amount` is derived.

**Per-allocation budget.** `budget_use` counts a split line once for each part, at that part's cost centre, GL account and
amount; a line without allocations is one row as before. The check at submit and at each approval (`approvals/budget.py`)
therefore tests each part against the budget of the cost centre that will pay it, and reports which line and part it
covers (`GroupCheck.allocations`, "line 3 part 2").

**The order and the ledger.** `po_line_allocation` is the order line's own copy of the split, at the order's quantity and
price (`requests/structure.carry_to_po`, called when an order is made). A copy, never a view: a request changed later must
not move an order already placed. `budget_actual.allocation_seq` says which part a receipt or a payment was booked
against: a split order line writes one row for each part when its goods are accepted (at the order price) and when its
service is paid, adding up to what was actually spent, to the paisa.

**Versions.** `request_version` is the request as it was when it was submitted — the header, every line with its
allocations, a `digest`, and how that version ended (`submitted`, `approved`, `returned`, `rejected`, `superseded`).
`request.version` is the version in play and `approval_step.request_version` the one a step was handed when it was opened.
Before a step decides, the facts of the request are compared with that version (`requests/versions.differences`): a moved
need-by (an ERP demand change writes exactly that), a quantity, an estimate, a delivery place, a charge or an allocation
that differs makes the approval stale — the request goes back to its requester with the differences in words, its steps
are cancelled and the audit row `request.approval_stale` says what moved. Submitting it again makes the next version. An
approver who lowers a quantity decides on a new version, and the next approver is given that one.

**The stage is derived.** `request_line.status` (`open`, `sourcing`, `ordered`, `cancelled`) is a projection of the facts,
computed by `p2p_request_line_state` (migration 0250, source-aware from 0260): cancelled when a person cancelled the line
(`cancelled_at`), ordered when a non-cancelled `po_line_source` (or legacy `po_line`) exists for it, sourcing when a
sourcing decision exists, open otherwise. Two
facts are recorded by the writer and are not derived: a cancellation, and a stage that arrived already decided from
another system (`state_declared`: a migrated line, a line from a receipt without an order). A request is `closed` when
every line on it is ordered or cancelled, and back to `approved` when one is freed again (an order cancelled, a supplier's
decline); no service sets that by hand. `cancelled_at` is a time, not a flag: the audit log keeps who did it.

**Attachments and the entity.** A file that comes with a request is an ordinary `document` row with `linked_type =
'request'` and `linked_id` the request's number (`requests/structure.attach`, audit `request.attach`); the request already
carries `legal_entity_code` from WP1's trigger (0220).


## Consolidation at sourcing (WP10, A11.1: the data only)

`consolidation_rule` is a versioned, scope-inheriting rule like `forward_buy_rule`: a company row that states every
figure, then category, item, or item-at-a-place rows that fill what they state from a date and inherit the rest. Its
figures decide money and are cited, never computed in code: `window_days` (21: how far apart two need dates may be and
still merge), `group_days` (5: the most a delivery may be brought forward), `ordering_cost_per_po` (500.00),
`holding_cost_pct_pa` (18.0000), `min_saving_inr` (0.00: below it no proposal is made), `manager_above_saving` (NULL:
the buyer confirms alone, switched on by data) and `expiry_working_days` (2: after which a proposal lapses). Version 1
of the company row is the design default, not yet validated.

`freight_rate` is a lane: what one delivery from a supplier costs, to a place or to a region (one of the two, never
both), in force from a date. `per_delivery` NULL means the freight is *known to be unknown*, which is different from no
row at all: the comparison shows freight unknown rather than zero. `item.shelf_life_days` and
`item_location.storage_capacity` are physical facts (NULL: no limit) read by the engine, not ordering policy.

`consolidation_proposal` is one group of approved request lines with the same item, place, supplier and unit, and the
whole comparison (options A, B, C, D and X with every figure, reason, band, assumption and risk) in `options`,
`figures`, `assumptions` and `risks`. It keeps `rule_version` and the `settings` it used, so a decision reproduces; at
most one is `proposed` per lane. `saving` is the recommended option's saving on the comparison total, a management
figure that never reaches the order. `consolidation_line` holds one request line while the proposal waits (`held`),
then `ordered` or `released`; at most one live hold per request line.

`po_line_source` is one row per request line an order line serves: its quantity, what was received and invoiced against
it, its need date, the cost centre and GL the charge belongs to, and the source it was ordered on (`source_ref`: the
route, contract or quote). A consolidated order line serves several request lines; a line split between suppliers is one
order line per quote, which is why the "ordered once" key is `(request_no, request_line_no, source_ref)` and not just the
request line. `po_line.request_no` / `request_line_no` stay and mean the earliest-need source, NULL when a line serves
several; `po.request_no` stays the leading request. The view `po_request` (po_no, request_no, qty) is the truth of every
request a purchase order serves, and a cancelled source stays as history but counts in neither.

A receipt on a consolidated line is shared to its sources earliest need first, each up to what it still needs, and a
rejection (a return, a reversal, or the quantity an inspection rejects) is taken back latest need first
(`formulas/sources.spread`, `return_of`), so a source's `received_qty` is that request line's own quantity; the stock
is posted once at the item and place. `budget_actual` is written once for each source at its own cost centre and GL
account, split again by that source's allocation parts, and the rows add up to the accepted value. A source whose
request line is cancelled stops without touching the order: the order line is reduced only when a person approves the
proposal `po.reduce_source` (a source that has all arrived closes instead).

**AI models** are configured per company. The `ai_model_config` table holds encrypted provider keys, their display
suffixes, and ordered model routes for each task. `model_call.provider_attempts` counts requests sent to each
provider for the call, including retries and fallbacks. The monthly budget stays in the company settings.

### Purchase order dispatch retries

An initial PO dispatch email has `email_message.job_kind` set to `po_dispatch` and carries the order's `po_version`.
The order stays approved and appears under To send until SMTP accepts the email. The outbox records each attempt and
keeps the next scheduled attempt in `email_message.po_retry_at`. It retries after 15 minutes, one hour and four hours.
After those retries fail, the buyer gets an email failure exception. **Retry now** attempts delivery immediately.
If SMTP acceptance is uncertain, the buyer gets an exception to check with the supplier. The worker does not resend it.
Regenerate `docs/database-schema.md` with `python scripts/gen_schema_doc.py` after applying tenant migration 0293.

The RFQ quote comparison (Quotes tab). Each supplier column carries its delivered total (`total_compared`), its landed parts (ex-works `goods_value`, freight and who pays it, packing, insurance, the one-off charge with its per-unit figure over the quantity when every item has one unit), its price basis (firm unless the quote says linked to a metal), its history (`history_receipts`, `new_supplier`; a supplier with no record is shown with the assumed mark `neutral_mark`, never as measured) and, under the weighted rule, `score_table` (each factor's mark and points, the points adding up to the score). *Terms worth* is the delivered total times the credit days over the shortest credit stated on the RFQ, over 365, times the company setting `cost_of_money_pct` (default 12, percent a year); it is shown beside the cost and never added to it, and a quote that states no credit has none. The comparison also gives `why_recommended` (three or four facts from the quotes, made by code), the selection rule's version and the date it came into force. An award that is not the recommendation takes a `reason_code` from the pick list plus a note and needs no approval; an award to a supplier that fails a must-have is still the proposal `rfq.award_short` for the Purchase Manager and keeps its code. A period RFQ's award keeps the reason's words only.
