# Demo script

## Apex Pumps manager review

From `backend/`, run `python -m p2p.cli demo populate apex --reset` against the local demo database. Stop the job worker during the rebuild. Set `P2P_PINNED_BUSINESS_DATE=2026-12-04` for both the rebuild and the server for this review. The command recreates Apex and writes its development logins to `.dev-credentials`.

| Login at apexpumps.example | What to open on Dashboard |
|---|---|
| operations@ | Two production orders due soon with shortages. The new 25 mm seal has no price, two suppliers missed delivery quantities or dates, and bearings with rusty races are on hold. |
| buyer@ | Three approved lines to source (**Create RFQ**, **Ask Manager**, **Create PO**), three RFQs with quotes to compare, Western Packaging has yet to confirm its order, and the foundry asks a higher price on pump shafts (**Review**): a supplier price change of any size waits for the buyer and is never accepted automatically. The seal supplier promised a late date because rubber arrived late. |
| manager@ | Open the request waiting for a revised schedule, the copper-wire order, the proposed quarterly award and the budget proposal. Trial pump tooling is about 92% committed after the approved transfer. |
| finance@ | Review the returned bank transfer and its due invoice, the micro supplier approaching its payment deadline, a price-blocked invoice (a task for the buyer, with the reason in small grey words) and an invoice billed ahead of its goods, which reads "Waiting for goods" and is not in Finance's work (only in All and search) until the rest is received and accepted, and the emailed V-belt invoice without an order reference. The repeated supplier invoice number was caught as a duplicate. |
| admin@ | The setup check identifies the outstanding legacy open-document import. The supplier master upload has two rejected GSTINs. |

Operations runs planning, raises purchase requests, confirms stock checks, receives and inspects. The Buyer chooses the buying route and approves within ?1,00,000 when eligible. The Manager approves above that limit, takes decisions on the Buyer's own orders, and approves advances and budget changes. The system proposes the weekly payment run; Finance reviews it, signs it with the emailed code (the setting `payment_run_single_signer`, on for this small team) and makes the bank file. Finance signs a run alone up to Rs 5,00,000 (PAY-01 v2); above it the Manager signs after Finance (PAY-02). Finance books invoices, verifies bank details and records payments. The three-way match rule approves clean invoices. A second person handles receipt or inspection when another duty makes the usual person ineligible.

The Buyer's newer screens each have a case (`demo_cases_buyer.py`): an RFQ awarded to a supplier other than the recommended one, with its reason; an RFQ whose cheapest quote delivers after the due date, awarded with a reason and waiting in the Manager's inbox; one requisition with a contract line and two RFQ lines, one line shared between two suppliers (the Sourcing tab); a quote read from an email waiting to be confirmed, beside a quote whose price follows copper with packing, insurance and a one-off charge; the order with the price change asked (a small rise, from Rs 180.00 to Rs 183.00 a shaft, by email: it waits for the buyer like a rise of any size, and nothing is accepted automatically), whose Messages tab holds our follow-up and the reply; the foundry with five deliveries in the year beside suppliers marked new. The ERP requisition PR-4711 and a store-check shortfall were made by the system and need no approval at any value ("No approval needed: made by the system from ..."), while a typed request at Rs 50,000.00 or less is approved automatically and only above Rs 50,000 does it wait for the Manager. The emailed quote is read by a recorded stand-in for the model, so the case needs no key.

Behind the review cases sits the plant's year to date (`demo_cases_year.py`, about four minutes of the populate): seven four-weekly buying cycles since June, each item quoted or bought on the rate contract, the order approved (above Rs 5,00,000 with the emailed code), sent, acknowledged, received and its invoice matched, then a payment run every Thursday signed by Finance (and the Manager above Rs 5,00,000) and settled by the bank's statement. Prices move from cycle to cycle and copper, casings and cable were bought in bulk at a dip, so the Manager's savings figure is about Rs 2 lakh, the cost centres are 30 to 75 percent used, and the suppliers have deliveries behind their scores (the bearings supplier has only two lots in the year, so a comparison marks it new). One requisition (shafts on the rate contract, copper and cable, lathe inserts and oil) became two quotation requests and a contract order, with the copper shared between two suppliers, and was received, invoiced and paid. At the hand-over Finance has five invoices to pay this week, a payment run waiting for sign-off, Shree Wires' statement of account to review and two bank lines nobody has matched; the Buyer has a quotation request still waiting for its quotes.

Most requisitions have several lines, as in a real plant: the split requisition above (3 lines); a maintenance requisition for a pump overhaul (4 lines: shafts on the rate contract, bearings and V-belts by quotation, enamel paint from its one qualified supplier) approved and not yet sourced, which the Buyer's list shows as "Pump shaft and 3 more" with the step "Create RFQ"; the short components of the 3 HP pump lot (4 lines) that the store check put on one requisition (approved at once, as the system made it); two shop consumables in one quotation request with the replies in; the motor-body request waiting over seven working days (2 lines); and the ERP requisition PR-4711 (2 lines, both on the contract). The Buyer's list and the *To buy* list show one row per requisition (items, quantity when one unit covers every line, value, earliest due date); the Requisitions menu badge, the dashboard card and the lists count requisitions, not lines.

New purchase requests use `PR-CKN-2627-00001` and payment runs use `PYR-2627-0001`. The production orders use the ERP's `PRO-CKN-2627-00001` format. Supplier selection scores price at 50%, delivery at 30%, quality at 15% and payment terms at 5%.

Apex's Autopilot no longer keeps **MRP** with a person: with the worker running, a production order loaded in **Demand imports** is planned, released, checked and bought by itself (requests/autoflow.py), and the buyer finds the approved request. For an ERP-to-MRP rehearsal, run `python -m p2p.cli demo reset apex --mrp`. Admin opens the ERP connection and syncs, Operations opens **MRP**, runs planning, releases the buy lines and confirms the stock check. Buyer opens **Purchase requisitions**, sources the approved lines, and confirms sending the RFQs from **Quotations**.

## Services and goods with no order (Brightwave)

On `python -m p2p.cli demo reset brightwave` (logins `@brightwave.example`, same password). Brightwave buys services (housekeeping, guards, AC maintenance on a service contract with Clean and Secure; software and cloud) and laptops, which are serialised. Eval E43 checks the same rules through the API on Brightwave's history; eval E46 walks the whole flow in a browser (`evals/results/journeys/brightwave.md`): employee@ asks for a laptop, five headsets and the housekeeping of the engineering floor; depthead@, ithead@ and cfo@ approve (the last step by the emailed link); the laptop and housekeeping go on their contracts, the headsets to two quotes; cfo@ approves the housekeeping order (above ₹1,00,000 with GST); buyer@ sends every order (Brightwave has no touchless orders); the laptop supplier accepts by its link; facilities@ receives the laptop with its serial; the housekeeping invoice waits until employee@ (who asked for it) confirms the service; finance@ plans the run, cfo@ approves it, the bank statement pays and closes everything.

| # | Who | Where and what | You should see |
|---|---|---|---|
| 1 | facilities@ | **Requests** → **New request** → **Housekeeping**, 1 → submit; once it is approved the order goes to Clean and Secure on the contract | The order for the month, sent |
| 2 | ap@ | **Enter an invoice** for the housekeeping order before anyone confirms it | **Blocked**: "Service not confirmed" (one task for facilities@, who asked for the service, with the reason in small grey words) |
| 3 | facilities@ | **Confirm services** → the housekeeping line → percent 100 → **Confirm** (or the link in the end-of-period email: `python -m p2p.cli confirm-services brightwave`; the page emails facilities@ a one-time code to type in) | The confirmation is listed; the blocked invoice is matched again and approved. 100.01% is refused |
| 4 | facilities@ | **Receive without order** → two laptops (LP-01) that came against a phone call, with their two serial numbers → **Record and ask the purchase manager** | Waiting; stock unchanged |
| 5 | ithead@, then buyer@ | ithead@: **Receive without order** → **Approve**. buyer@: **Raise the order** at ₹62,000 a laptop, then send it | An order for ₹1,24,000 plus GST, linked to the receipt |
| 6 | facilities@ | **Post the receipt** | Two laptops in stock with their serials; the same serial again is refused |

## The FMCG company: Veridian Consumer Foods (biscuits)

`python -m p2p.cli demo reset veridian --mrp` builds **Veridian Consumer Foods Pvt Ltd**: one biscuit plant at
Bengaluru (two lines) and a co-packer store at Tumakuru, fourteen people, twenty-five raw materials, fifteen packaging
materials, four batch-controlled SKUs and four batch-controlled doughs, and a year of buying history from 1 November 2025
to 31 October 2026. The formula (recipe) bill of materials is the new part: a dough is planned in 250 kg batches and a SKU
in batches of cases, each batch losing its `yield_pct` (96%) to baking and packing, so the plan is rounded up to whole
batches and every material is claimed once per batch started. Packaging is part of the SKU's own bill, bought by
quotation because the artwork is specific. Raw materials belong to the raw-material buyer and packaging to the
packaging buyer; both the quality analyst and the QA manager sign in as Quality, and the line operator is a requester
only.

| Log in as (`@veridian.example`) | Role | Does |
|---|---|---|
| admin@ | Admin (ERP administrator) | Syncs the ERP (**Data**), reads the master data; does not run MRP or load demand |
| planner@ | Planner, Requester | Runs MRP, releases the buy items to the store, and requests and confirms co-packing |
| store@ | Store (RM and PM stores) | Loads the ERP's demand, confirms stock checks and posts goods receipts |
| quality@ / qa@ | Quality | The analyst attaches the COA; the QA manager verifies it and passes inspection |
| operator@ | Requester (line operator) | Raises requests for the biscuit lines |
| rmbuyer@ / pmbuyer@ | Buyer | Sources commodities against the rate contracts, packaging by RFQ |
| planthead@ | Approver (Plant Head) | Approves requests from ₹10,000 to ₹1,00,000 |
| purchasehead@ | Approver (Purchase Head) | Approves orders to ₹5,00,000, price variances |
| cfo@ | Approver (CFO) | Requests and orders above ₹1,00,000 / ₹5,00,000 |
| ap@ | AP | Enters invoices |
| finance@ | Finance (Finance Controller) | Plans and pays |

**What is in the company.** A four-week December plan: 900 cases of choco chip 75 g (due 10 Dec), 520 of butter 150 g
(14 Dec), 640 of glucose 250 g family pack (17 Dec) and 360 of cashew 100 g (21 Dec). The opening stock is deliberately
short of maida, sugar, palm oil, cartons and laminate. Sugar, palm oil and maida are on rate contracts (each with a
draft revision from 1 Jan 2027); cartons and laminate go to quotation. A batch of maida expires on 28 November and
cannot serve the December need; 30 kg of cocoa is in quarantine for want of a COA and 20 kg of butter is blocked.

The history is generated like Apex's and Brightwave's: from 1 November 2025 to 31 October 2026 it raises requisitions,
buys on contract or by RFQ, receives and issues stock, and pays invoices. Its `history/stock_movement.csv` holds 4,287
movements (1,811 receipts and 2,476 issues), the first on 22 November 2025 and the last on 31 October 2026; both raw
materials and packaging are received and consumed at the Bengaluru plant. The co-packer is represented by the monthly
co-packing job-work service from Tumakuru. To record a packaging transfer not in that history, sign in as the storekeeper,
open **Stock**, open the row's **Actions** and choose **Transfer** for `PK-LAM-GLU` at `PLT-BLR`. Select `COP-TMK`, enter 10 KGS and post while that
quantity is free. The stock at both places changes by 10 KGS under one transfer reference; the co-packing service is separate.
The store starts with 30 kg of cocoa in quarantine for want of a COA and 20 kg of butter blocked
after a cold-store failure, alongside eight dated batches, one of them expiring on 28 November 2026; the QA release of
the cocoa is worked out in `truth/stock_scenarios.json` and `truth/truth_stock_position.csv`. No invoice problems are
planted in the history, and the cutover carries the unpaid invoices and the tax adviser's YTD services but no advance.

Two verified market benchmarks, one for sugar and one for palm, give the price review evidence to compare the contracts
against. The ERP's `stock_on_hand.csv` now carries each row's unit and two planted rows the sync refuses: maida at
`2.0000 MTS`, for which no conversion to KGS exists, and sugar at `-1.0000 KGS`, a negative count. The worked MRP figures
use the good stock, not those rows.

The worked figures (independent of the engine) are in `data/datasets/veridian-v1/erp/mrp_expected.csv`;
`python evals/run.py --only E262,E263` checks the arithmetic (the independent BOM oracle in E262) and the whole path.

### Build the company, one story from the ERP to the bank

Veridian is on the same server as Apex (port 8000); sign in as `<role>@veridian.example`. To rebuild it from nothing, from
`backend/`, with the same `.env` and `STORAGE_DIR` the running server uses (the commands refuse a database that is not
on this machine):

1. **Stop the background job worker.** `populate` drives the real API as Veridian's own logins, and a running worker
   would take the same work (it sends and approves by itself) while the story is being written.
2. `python -m p2p.cli demo reset veridian --mrp` drops and makes the company: masters, recipes, stock, the ERP's open
   orders and the production plan, all from the simulated ERP. The `--mrp` is required.
3. `python -m p2p.cli demo populate veridian` writes the story below through the real API (about three minutes;
   `populate --reset` does steps 2 and 3 together). It refuses a company that already ran MRP, and it prints any payment
   run that is left to settle.
4. Start the worker again.
5. **On or after Monday 30 November 2026**, `python -m p2p.cli demo settle veridian` settles the filed payment run from a
   synthetic bank statement (one UTR, one matched bank line). The run is dated 30 November, so a statement cannot carry
   its date before that day, and until then the run shows as filed, not settled.

Every document and audit row carries one date, the business day of the build. The quantities, prices and totals are the
same from document to document:

| Step | Who | Document | Figures that must agree |
|---|---|---|---|
| ERP sync (done by the reset) | admin | five entities synced, two stock rows refused | the BOM register lists the eight recipes |
| MRP over the recipes, release, store check | planner, store | `MRP-2627-0001`, `SC-000001` | maida 3,156 KGS needed, 2,000 on hand, 1,000 incoming |
| One requisition approved by the CFO | planner, CFO | `PR-BLR-2627-00002` | ₹6,36,239.72, the sum of its lines at the estimate |
| Three touchless orders on the rate contracts | the rule, no buyer | maida `PO-BLR-2627-00002`, sugar `-00003`, palm oil `-00004` | 1,000 KGS at ₹38.50 = ₹40,425; 1,000 KGS at ₹46 = ₹48,300; 500 KGS at ₹112 = ₹58,800 |
| Packaging RFQ: three quotes, the recommendation awarded, order sent | packaging buyer, purchase head | `RFQ-2627-00003`, `PO-BLR-2627-00005` | the order total is the awarded prices plus GST |
| Sugar received by batch with expiry, COA verified by a second person, QA release | store, quality | `GRN-BLR-2627-00001`, batch `SUG-<yymm>-0001` | 1,000 KGS received, 1,000 accepted |
| Co-pack service confirmed by the planner who asked | planner | `PO-TMK-2627-00001`, `SRN-TMK-2627-00001` | 800 cartons at ₹34 = ₹32,096 |
| Sugar invoice matched at the order price | AP | `PI-2627-000001` | 1,000 KGS at ₹46, ₹48,300 |
| Payment run: CFO approves, finance files the bank file | finance, CFO | `PR-2627-0001` | ₹48,300 (no tax at source: under the 194Q threshold) |
| Settled from a synthetic bank statement | finance | same run | one UTR, one matched bank line |

A payment run is dated a working day that is not in the past. The Veridian run (`PR-2627-0001`) is dated 30 November 2026: filed by populate, settled by `demo settle veridian` on or after that day (step 5 above).

**Left open for the roles** (Decisions and My work are not empty):

| Role | What waits | Document |
|---|---|---|
| Plant head | a pest-control request, ₹18,000 | `PR-BLR-2627-00003` |
| CFO, purchase head | the payment run for the palm oil invoice (₹58,800) waits for the code | `PR-2627-0002` |
| Purchase head | the new price from 1 January 2027 on the palm oil contract | `CNT-0002` |
| Whoever the price variance rule names | the co-packer billed ₹36 for a ₹34 order; AP asked for the release | `PI-2627-000002` |
| Raw-material buyer | the raw-material RFQ with three quotes in, not yet awarded | `RFQ-2627-00002` |
| QA | the maida lot received and in quarantine, no certificate or inspection yet | `GRN-BLR-2627-00002` |
| Store | the ERP's three open orders to receive, and the packaging order | |

The co-pack service is confirmed and not invoiced yet ("received, not invoiced" on Reconciliation). All the suppliers are
in Karnataka, so every order is CGST and SGST and there is no tax at source on the sugar: a service invoice (194C) and one
supplier in another state would add those cases.

### Walk the ERP plan to a touchless order without an upload

Run `python -m pytest -q ../tests/test_veridian_erp_browser.py` from `backend/` with local Postgres and Playwright
Chromium. Set `P2P_TEST_CONTROL_DB`, `P2P_TENANT_DB_PREFIX` and `P2P_WEB_TEST_PORT` to unused scratch values,
and point SMTP at a local mail catcher. The test seeds Veridian's masters and history, not its demand, and pins
the business day to 6 November 2026. It leaves the production plan in the simulated ERP until the browser pulls it.

1. **Admin:** In **Data → Integrations**, select **SAP S/4HANA (simulated)**, then **Test connection → Sync now**.
   **Open the run** shows all five entities and exactly two refused stock rows: maida sent in `MTS` with no conversion
   to `KGS`, and sugar with a negative stock count. All four production orders load from the connector; no file is uploaded.
2. **Planner:** On **MRP runs**, select **Run MRP**, then **Release N buy items** (the button names the count) and **Yes, release N buy items**. For maida the recipe needs
   **3,156 KGS**; **2,000 KGS** available and **1,000 KGS** incoming leave **156 KGS** net. The **1,000 KGS**
   purchase lot is what carries to the material request.
3. **Store and planner:** The store confirms the proposed check. MRP already counted stock and incoming supply, so
   the store does not deduct either again. The planner submits the linked **₹6,36,239.72** requisition; the **CFO**
   approves it because its total exceeds ₹1 lakh.
4. **Worker and raw-material buyer:** The worker creates and sends the separate maida PO: **1,000 KGS at ₹38.50** on
   **CNT-0003** with **Cauvery Roller Flour Mills**, **₹40,425 including GST**. The buyer opens it and sees **Touchless**.
   The ₹1 lakh PO band applies to this supplier order, not to the requisition the CFO approved. No limits or demand
   rows are changed for the test.

### Walk the manual sugar order in the browser

Use an isolated synthetic Veridian company. For the exact quantities below, start with the standard reset's opening
balances; a previous receipt, reservation or ERP sync can change the quantity available to set aside.

1. **Planner (`planner@`)** — Open **Requests → New request**, pick **Refined cane sugar (powdered)** (`RM-SUGAR`),
   enter **1,700 KGS** for **Biscuit plant, Bengaluru** (`PLT-BLR`), and **Save as draft**. Under **My material needs**,
   record the `MR-…` number. It initially says **Waiting for the store to check**.
2. **Store (`store@`)** — Open the proposed **Store check** for that material number and confirm it. The verified
   fixture sets aside **700 KGS** and makes one draft purchase request for **1,000 KGS**. Record the `REQ-…` number.
3. **Planner** — Reload **Requests** to see **Checked by the store**. Open the linked requisition by its number and
   select **Submit for approval**. **Plant Head (`planthead@`)** opens the request and selects **Approve**.
4. **System → raw-material buyer (`rmbuyer@`)** — Let the job worker run. Open the linked **Purchase order** and
   check **Touchless**, supplier **Tungabhadra Sugar Works**, `CNT-0001`, and **₹48,300** including GST. The system
   issues and sends the order; the buyer does not have to confirm dispatch.

```text
Planner saves material need → Store confirms 700 KGS from stock → Draft PR for 1,000 KGS
    → Planner submits → Plant Head approves → System issues and sends the ₹48,300 PO
```

To show the ERP separately, sign in as `admin@`, open **Data → Integrations**, select **SAP S/4HANA (simulated)**,
then **Test connection → Sync now**. Review the five entities and the two refused stock rows in the sync run. The
simulation reads the synthetic ERP export; no manual ERP upload or live SAP credentials are involved.

To review the rest of the populated flow, follow the printed document numbers. `pmbuyer@` opens the awarded
**Quotations** record; `store@` opens **Goods receipt**; `qa@` opens **Stock → Batches** to see the verified certificate;
`planner@` opens **Confirm services → Your confirmations**; `ap@` opens the paid invoice and `finance@` opens the
payment run showing **Paid**. The bank statement is a separate step: recording the UTR alone leaves
the payment open.

The browser run exercised the sugar request through dispatch, and confirmed that the populated downstream records
are visible to the named roles. The API-driven populate tests verify the downstream writes; opening those records in
the browser does not constitute replaying the transaction actions.

