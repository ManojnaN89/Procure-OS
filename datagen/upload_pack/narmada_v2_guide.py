"""Screen instructions and case descriptions for the Narmada rehearsal."""

from pathlib import Path

from build_pack import read_csv

MASTER_FILES = (
    ("item", "Items"),
    ("item_location", "Item planning by location"),
    ("item_substitute", "Item substitute"),
    ("supplier", "Suppliers"),
    ("supplier_address", "Supplier address"),
    ("supplier_contact", "Supplier contact"),
    ("supplier_bank_account", "Supplier bank account"),
    ("supplier_category", "Supplier category"),
    ("supplier_document", "Supplier document"),
    ("supplier_status_history", "Supplier status history"),
    ("contract", "Contracts"),
    ("price_record", "Price lists and contract prices"),
    ("item_standard_price", "Standard prices"),
    ("bom", "Bills of materials"),
)

PEOPLE = {
    "operations": "Loads demand, runs MRP and releases shortages, confirms stock checks, raises requests, receives goods, "
    "inspects deliveries, confirms services and counts stock.",
    "buyer": "Sources requests, sends RFQs, checks quotes, compares and awards, sends POs, handles supplier changes and "
    "books the receipt when Operations may not (Operations asked for the goods or inspects them).",
    "manager": "The one approval level: requests and POs above Rs 50,000, PO changes, price variances, short close, "
    "supplier identity, documents and activation, contracts, advances and the payment run (with a code).",
    "finance": "Enters and matches invoices, verifies supplier bank accounts, confirms TDS, prepares the payment run and "
    "bank file, imports bank and supplier statements and closes the period.",
    "admin": "Configuration only: users, rules, automation, settings, onboarding uploads and go-live. Takes no part in a "
    "purchase.",
}

STEPS = {
    "01-masters": """# 1. Load the masters

Sign in as **Admin**. Open **Company onboarding → Upload master data**. In **Files or ZIP**, select the CSVs in this
folder together, then select **Check**. Review the table names below and select **Load all**. The importer orders
dependent tables for you. For a single file, use **Upload one file**, choose its table, then select **Check the file →
Load file**. Select one format per table.

{masters}

## WHAT YOU SHOULD SEE

- The result should show the row counts above. The 15 suppliers and 2 contracts arrive as drafts. The 15 bank
  accounts and 69 documents need verification. These import notices are expected.
- Operations can use **Master Data → Bills of Material** to open `NSW-LTDB` and follow the five levels through
  `NSW-SEC-IN → NSW-ASM-BUS → NSW-SUB-JOINT → NSW-CU-FLAT`. The 72 component lines belong to 14 parents.
- The Manager and Finance take the supplier and contract checks next.""",
    "02-supplier-and-contract-checks": """# 2. Check suppliers and activate contracts

1. The **Manager** opens **Approvals → Approval Inbox → Suppliers to verify → Check identity and documents**.
   In **Supplier checks**, expand the **Documents** column, check the identity and documents against the
   synthetic records, select the suppliers, fill **Verification method** and **What you checked**, then select
   **Check selected suppliers**.
2. **Finance** opens **Supplier bank account checks** using the **Bank account checks** link. Admin can share that
   link from **Company onboarding → Supplier checks → Bank account checks**. Compare the selected accounts against
   the corresponding `bank-proofs/<supplier code>.pdf` files. Choose **Bank letter** and attach one PDF for each
   selected row, then select **Verify selected accounts**.
3. The **Manager** opens **Approvals → Approval Inbox → Suppliers to activate**, opens each supplier's **Supplier
   checks** row and selects **Activate supplier**. Enter the reason and select **Activate selected**. Check **Bank** on
   the same page before handing the supplier to Purchasing. Each activated supplier's primary contact can then sign
   in to the supplier portal.
4. The **Manager**, with **Activate rate contracts** (`contract.activate`), opens **Supplier Management → Contracts**,
   opens `NSRC-CU-VAD` and `NSRC-WIRE-HSR` in turn and selects **Activate contract**.

## WHAT YOU SHOULD SEE

- Checked identity and verified documents, verified bank accounts and active suppliers. Make sure VANTA and VEGA
  are active for the two contracts, and AARO, NAV and RASA can quote. The number of suppliers that pass every
  category-specific activation check and the effective role assignments on the test site (Claude will confirm).
- Two contracts in force, with ceilings of Rs 8,50,000.00 for Vadodara copper and Rs 3,60,000.00 for Hosur wire.
  The copper tape rate is Rs 880.00/KGS. Admin takes the go-live checks next.""",
    "03-go-live": """# 3. Request cutover and go live

Sign in as **Admin**. Open **Company onboarding → Go live**. Clear setup blockers and select **Request cutover**.
The platform team starts cutover. Select **Check again** to see when the company reaches **Cutover**.

While it is in **Cutover**, do [Step 4](../04-opening-stock/STEP.md). Then return here. When the readiness checks
pass, select **Go live**, add the rehearsal reason and confirm **Go live**. Open documents from an earlier system
are inapplicable for this synthetic exercise. The readiness result on the provisioned company (Claude will confirm).

## WHAT YOU SHOULD SEE

**Setup → Cutover → Live**. Operations can now load production orders. If you entered opening stock during Setup,
verify that it carried through to Cutover before taking the company live.""",
    "04-opening-stock": """# 4. Load opening stock during cutover

While Step 3 is waiting for **Go live**, sign in as **Admin**. Open **Company onboarding → Opening stock →
Upload one file**. Choose `stock_opening.csv` or `stock_opening.xlsx`, then select **Check the file → Load file**.
Return to Step 3 to take the company live. Operations can review **Inventory → Stock** afterwards.

## WHAT YOU SHOULD SEE

- 94 opening balances across Vadodara and Hosur. Vadodara has 98.0000 KGS of copper flat and 10.0000 KGS of copper
  tape. Hosur has 122.0000 KGS of aluminium flat.
- Admin's readiness shows the stock position loaded. Operations uses these balances when running MRP.""",
    "05-production-orders": """# 5. Load the four production orders

Sign in as **Operations**. Open **Material Planning → Demand Imports → Load from the ERP**. Select **Production orders →
Continue**, choose `production_order.csv` or `production_order.xlsx` and select **Check file → Load file**.

## WHAT YOU SHOULD SEE

4 orders loaded. Match these rows before going to MRP.

| Production order | Plant | Product and quantity | Needed by |
|---|---|---|---|
| NSMO-2701-01 | Vadodara | 3 LT distribution panels | 12 Jan 2027 |
| NSMO-2701-02 | Hosur | 2 motor control centres | 20 Jan 2027 |
| NSMO-2702-01 | Vadodara | 2 APFC panels | 10 Feb 2027 |
| NSMO-2703-01 | Hosur | 6 busbar trunking units | 2 Mar 2027 |

Operations runs MRP from these headers and the BOMs in Step 6.""",
    "06-mrp-and-release": """# 6. Run MRP and release shortages

As **Operations**, open **Material Planning → MRP → Run MRP**. Pick **Vadodara** (`NSW-VAD`) and run both orders
together. Open **BOM tree**, then review the requirements against `vadodara-mrp-expected.csv`. Keep that CSV
open beside the screen as a reference. Run Hosur separately to see the MCC and trunking requirements.

For Vadodara, select **Release shortages → Yes, release … buy items**. Do the same for Hosur if testing both
stores. Operations receives the stock checks (one per plant). If you plan to test **Component lines** in Step 6a, use a
separate rehearsal for those same production orders so each order enters purchasing once.

## WHAT YOU SHOULD SEE

44 item rows and 15 buy items with positive net shortage in the Vadodara reference. Check these before release.

| Item | Gross | On hand | Safety | Net | Planned |
|---|---:|---:|---:|---:|---:|
| 1600 A ACB, NOS | 5 | 0 | 0 | 5 | 5 |
| Blue wire, MTR | 285.6000 | 460.0000 | 30.0000 | 0 | 0 |
| Copper flat, KGS | 73.5000 | 98.0000 | 25.0000 | 0.5000 | 1.0000 |
| Copper tape, KGS | 51.0000 | 10.0000 | 0 | 41.0000 | 41.0000 |
| Gasket, MTR | 12.3600 | 100.0000 | 0 | 0 | 0 |

The run moves to **Released** and the buy shortages go to Operations as stock checks. The Hosur run totals and the
number of stock checks produced per release on the test site (Claude will confirm).""",
    "06a-other-demand": """# 6a. Optional · Load other demand kinds

As **Operations**, use **Material Planning → Demand Imports → Load from the ERP**. Pick each kind below and select
**Continue → Check file → Load file**. Use one format per kind. Load joiner kits before the joiner plan. Test
component lines in a separate rehearsal where the four production orders are loaded and their MRP shortages
were left unreleased.

| File stem | File kind | Source rows |
|---|---|---:|
| `production_order_line` | Component lines | 90 |
| `mrp_result` | MRP results | 5 |
| `erp_pr` | ERP requisitions | 5 |
| `sales_order` | Sales orders | 4 |
| `demand_plan` | Demand plan | 4 |
| `joiner_kit` | Joiner kits | 5 |
| `joiner_plan` | Joiner plan | 3 |

## WHAT YOU SHOULD SEE

- From the ERP-exploded route, 4 production-order material requests. `NSMO-2701-01` can reserve 73.4400 MTR
  of blue wire and needs to buy 3 ACBs.
- The 5 MRP rows give 2 groups by plan and location. Hosur gross rows use shelf cover for 31.2000 KGS aluminium,
  56.1600 KGS galvanised sheet and 9.2700 MTR gasket. Vadodara gets 2 ACBs and 3 MCCBs as net shortages. March
  demand of 5 ACBs and 8 MCCBs less scheduled ERP supply of 3 and 5 gives those quantities. The net lines take
  zero shelf cover.
- The 3 joiner cohorts give 3 department groups and 8 component requirements. Three office joiners need laptops.
  One is on the shelf and two need buying. Five net ERP requisition references are available for Step 8a.
- Operations reviews the resulting stock checks. Review figures against the shelf position at the time of
  loading if you already confirmed checks or issued stock.""",
    "07-store-check": """# 7. Confirm the stock check

Sign in as **Operations** (both plants). Open **Material Requests → Stock Checks → To confirm**.
Open an entry from the MRP release. Review **From stock**, **On order** and **To buy**. Select **Confirm and set aside**
and confirm in the dialog. Open **Material Requests → Material Shortages** to follow the shortages.

## WHAT YOU SHOULD SEE

The check becomes **Confirmed**. Shelf cover is reserved up to the available quantity and uncovered lines go
to purchase drafts. Compare the ACB and copper-flat requirements in Step 6. The confirmed quantities and final
draft count depend on the stock and supply at confirmation (Claude will confirm). With the setting
`store_check_submit` on, the confirmed shortfalls are submitted for approval at once. The requests carry no person as
requester (the platform raised them); their owner is the head of the department, the Manager, at both plants.""",
    "08-requests-and-approval": """# 8. Submit purchase requests and approve them

The MRP requests were submitted when the stock check was confirmed (Step 7). Keep one request number to follow
the MRP buying path. To get the two orders used below, create these separate requests
in **Purchase Requisitions → New request → Add item → Submit for approval**. If you loaded `erp_pr.csv` in Step 6a,
use the corresponding drafts from Step 8a for these two purchases instead.

| Sign in | Item and quantity | Delivery and need-by |
|---|---|---|
| Operations | 50 KGS `NSW-CU-TAPE` | Vadodara, 7 Jan 2027 |
| Operations | 4 NOS `NSW-MCCB-630` | Hosur, 4 Feb 2027 |

As the approver shown on each requisition, open **Approvals → Approval Inbox**, review the request and select
**Approve**. The Manager is the one approval level for both plants.

## WHAT YOU SHOULD SEE

**Waiting for approval → Approved** for requests needing a person. The rules auto-approve up to Rs 50,000.00 and
route anything above to the Manager. Vadodara has 10 KGS of tape on the shelf: the store check sets those aside
and the shortfall of 40 KGS becomes a contract request estimated at Rs 35,200.00 before GST, approved
automatically. The breaker request (4 x Rs 49,200.00) goes to the Manager. Verify the assigned approver and estimate on
the other requests (Claude will confirm). The Buyer receives the approved work in **Requisitions to Source**.""",
    "08a-buying-routes": """# 8a. Optional · Try each buying route

Use the five ERP requisition drafts from Step 6a. Open the references in **Purchase Requisitions** as their
named owners and select **Submit for approval**. Follow **Approvals → Approval Inbox → Approve** with the
person shown. As the **Buyer**, open **Purchasing Workbench → Requisitions to Source → Choose how to buy**.

| ERP reference | What to do | Expected route and result |
|---|---|---|
| NSEPR-POWER | Buy 50 KGS `NSW-CU-TAPE` for Vadodara from VANTA. | Contract, Rs 880.00/KGS, Rs 44,000.00 before GST. Keep this PO for finance. |
| NSEPR-LOCK | Admin uses **Configuration → Buying rules → Single-source items → Add item** to register `NSW-RELAY-SAFE` with SOMA. Use the reason “Matched to the Narmada interlock design”. Submit 5 NOS. | Single source, sent to the buyer for SOMA. |
| NSEPR-BOLT-A | Invite ANE and SURI for 10 SET of `NSW-BOLT-M8`. Use delivered quotes of Rs 120.00 and Rs 124.00 per SET, respectively, with comparable terms. Award to ANE and receive all 10 by the promised date. | First buy by RFQ. The receipt supplies evidence for the reorder. |
| NSEPR-BOLT-B | Submit 8 SET at the same site and unit after the first buy and on-time receipt. | Safe reorder while the prior purchase is recent. Check the route's price, age and delivery evidence. |
| NSEPR-FDR | Use the RFQ in Steps 9–10 for 4 NOS of `NSW-MCCB-630` at Hosur. | Competitive RFQ with AARO, NAV and RASA. |

## WHAT YOU SHOULD SEE

Five different routes. Buyers can see which rule and evidence produced the route. The buyers and approvers shown
on each draft or resulting order get the next action. The safe-reorder outcome on the configured rule version
and test dates (Claude will confirm).""",
    "09-sourcing-and-rfqs": """# 9. Source the requests and send the RFQ

As the **Buyer**, open **Purchasing Workbench → Requisitions to Source**. Select the approved tape and breaker
requests and use **Choose how to buy** if the platform has left this action for you.

Open **Purchasing Workbench → RFQs & Quotations**. Open the breaker draft. Use **Edit suppliers** if needed to
invite `NSV-AARO`, `NSV-NAV` and `NSV-RASA`. Review the letter and select **Confirm and send**.
Claude sends the supplier replies by email. Tell Claude the RFQ numbers. Use comparable terms, working delivery
dates and validity that covers the award date. Give Claude the reply table below.

| Supplier | Offered delivered price for 4 NOS of NSW-MCCB-630 |
|---|---:|
| AARO | Rs 49,200.00 per NOS |
| NAV | Rs 48,750.00 per NOS |
| RASA | Rs 50,100.00 per NOS |

## WHAT YOU SHOULD SEE

The tape line takes the VANTA contract route. The breaker RFQ is sent to 3 suppliers. Their replies come back
to the Buyer and appear against the RFQ after they are processed. The exact reply status and timing on the test
site (Claude will confirm).""",
    "10-compare-and-award": """# 10. Compare quotations and award

As the **Buyer**, open **Purchasing Workbench → RFQs & Quotations → Ready to compare**. Select **Compare** on the
breaker RFQ and open **Review award**. Check qualification, delivery, price, freight and tax. For the order
award select the supplier, choose **Select these suppliers**, then confirm **Yes**.

## WHAT YOU SHOULD SEE

With comparable terms, NAV has the lowest delivered base quote at Rs 48,750.00/NOS, or Rs 1,95,000.00 for 4.
NAV ships from Maharashtra to Hosur, so the comparison should show IGST. Review the displayed recommendation
and qualifying quote count under the in-force rule before awarding (Claude will confirm). The RFQ becomes
**Awarded** when the selection completes. The resulting PO goes to the order approver.""",
    "11-po-approval-and-sending": """# 11. Approve and send the POs

As the **Buyer**, open **Purchasing Workbench → Purchase Orders**. Open the contract PO and the awarded breaker PO.
Generated POs normally arrive in **Waiting for approval**. Follow the named next action if the order is held.
As the **Manager**, open **Approvals → Approval Inbox**, review the breaker PO and select **Approve**. Approved
orders are sent to the supplier without a separate confirmation (setting `po_send_requires_confirmation` off).

The supplier opens the emailed link, selects **Email me a code**, enters the code, supplies a promised working
**Delivery date** and selects **Accept the order**. A supplier can also sign in to the supplier portal
(`/portal.html`, company `narmada`, its supplier code and contact email, then the emailed code) to see the RFQ,
quote, and accept, decline or ask for a change on the PO. Ask Claude to take the supplier side if you are only testing
staff logins. Keep the 40 KGS VANTA PO number (from the request in Step 8) for Steps 12–17. The MRP release also
buys its 41 KGS tape shortage from VANTA on a second touchless contract PO.

## WHAT YOU SHOULD SEE

**Waiting for approval → Ready to send to supplier → Sent**, then the supplier's acceptance and promised date.
The VANTA PO shows Vadodara, 40 KGS at Rs 880.00/KGS, Rs 35,200.00 before GST, and immediate payment terms.
At 18% GST the full PO total is Rs 41,536.00: a contract line within the Rs 50,000.00 touchless limit, so the
platform issues and sends it with no approver. The breaker PO is above Rs 50,000.00 and waits for the Manager.
The actual order approval timing on the provisioned site (Claude will confirm). Operations sees the VANTA delivery
next.""",
    "12-goods-receipt-and-inspection": """# 12. Receive and inspect the VANTA order

1. Copper tape needs inspection, and the person who receives goods may not inspect them. So the **Buyer** books
   this receipt (setting `buyer_may_receive`) and Operations inspects. As the **Buyer**, open **Goods Receipt →
   Inbound Deliveries**, find the VANTA PO and select **Receive goods**. Record 22 KGS in **Now** and enter challan `VANTA-NSDC-1202-A` under **Delivery references**. Select
   **Review receipt → Post receipt**.
2. As **Operations**, open **Quality Inspection → Pending Inspections → Review inspection**. Accept 20 KGS and
   reject 2 KGS with the reason “Busbar tape edge deformation”. Select **Record inspection** and confirm.
3. Give Claude your VANTA PO number, line number and the first receipt's business date. Claude prepares this
   file for you with your number.
   The starting file is `goods_receipt.csv` or `goods_receipt.xlsx`. As Operations, open **Material Requests →
   Demand Imports → Load from the ERP → Goods receipts**. Select **Continue**, choose the prepared file, then
   **Check file → Load file**.

## WHAT YOU SHOULD SEE

The first receipt waits for inspection. After inspection, 20 KGS is accepted into usable stock and 20 KGS is
still due. The single ERP line on challan `VANTA-NSDC-1202-B` adds 20 KGS accepted to the PO, bringing it to
40 KGS accepted. An identical replay adds zero receipt lines. The ERP carries the stock movement for its receipt,
so local usable stock rose by 20 KGS from the inspection. Goods that need no inspection are received by Operations. Finance can now process the invoice.""",
    "13-invoice": """# 13. Upload the VANTA invoice

Claude generates the invoice from your PO number. Give Claude the VANTA PO number and ask for the CLEAN invoice
`VANTA-NSW-1202`, dated 2 Dec 2026 for the original rehearsal or the actual receipt date if running later, for
30 KGS at Rs 880.00/KGS. As **Finance**, open **Invoices → Upload invoices →
Choose files** and choose Claude's PDF. Open the resulting draft and verify the extracted figures and PO line.

## WHAT YOU SHOULD SEE

One invoice draft showing the VANTA GSTIN and the Vadodara registration, 30 KGS, Rs 26,400.00 taxable,
Rs 2,376.00 CGST, Rs 2,376.00 SGST and Rs 31,152.00 total. The upload-to-draft result depends on the invoice
reader configured on the test site (Claude will confirm). Finance reviews and confirms the draft in Step 14.""",
    "14-three-way-match": """# 14. Check the three-way match and approve

As **Finance**, open the invoice draft under **Invoices → Upload invoices** and select **Confirm and match**.
Review the invoice's comparison with the PO and accepted receipts. **Match again** is available on the invoice
if it still shows **Received**. A clean match is approved by the match rule (setting `clean_match_approver`), so
Finance can enter, pay and file it. A price variance goes to the Manager.

## WHAT YOU SHOULD SEE

30 KGS invoiced against 40 KGS accepted, the same Rs 880.00/KGS as the PO and zero price variance. The
Rs 31,152.00 invoice passes the match. The exact match and approval state shown on the test site (Claude will confirm).
**Reconciliation → Received not invoiced** shows the other 10 KGS open for billing. The approved invoice goes
to Finance for payment.""",
    "15-payment-run-and-bank-file": """# 15. Propose, approve and download the payment run

1. As **Finance**, open **Payments → Due**. Pick the VANTA invoice and select bank account `CBA-01`. Set
   **Run date** to 2 Dec 2026 for the original rehearsal or the current working date shown if running later.
   Select **Propose run**. If the invoice is listed under **Payments → TDS to confirm**, review the tax row and
   use **Confirm tax** before proposing the run.
2. As the **Manager**, open **Approvals → Approval Inbox**, review the run and select **Approve run**. Use
   **Email me a code** and enter the code from your test inbox if the screen asks.
3. As **Finance**, open **Payments → Runs**, open the approved run and select **Make bank file → Download bank file**.
   Keep the payment number from the run. Use the downloaded file only in the rehearsal.

## WHAT YOU SHOULD SEE

One invoice and one payment on the run. Expected withholding is Rs 0.00 and net payable is Rs 31,152.00.
The configured tax decision, code prompt and filing date on the test site (Claude will confirm).
The run has a bank file and the payment awaits the bank statement. Finance continues in Step 16.""",
    "16-bank-and-supplier-statements": """# 16. Import bank and supplier statements

Give Claude your payment number, invoice date and completed run date. Claude prepares these files for you with
your number, using `bank_statement.csv` and `supplier_statement.csv` (or its Excel copy).

1. As **Finance**, open **Reconciliation → Bank Lines → Import bank statement**. Choose Claude's bank CSV and
   select **Import and reconcile**. If the matched line is still open with a payment suggestion, open it,
   verify the payment number and select **Confirm payment**.
2. As **Finance**, open **Reconciliation → Supplier Statements → Upload supplier statement**. Choose
   `NSV-VANTA`, a period covering both the invoice and payment dates, and Claude's prepared file. Select
   **Import and match**.

## WHAT YOU SHOULD SEE

One bank debit, `NSW-UTR-1202A`, settles Rs 31,152.00 and the invoice becomes **Paid**. The supplier statement
has 2 matched lines for Rs 31,152.00 each, one invoice and one payment, with zero difference. Whether the bank
line settles at import or first needs a manual confirmation on the test site (Claude will confirm).
Finance can now follow the order trace.""",
    "17-order-trace": """# 17. Follow the order trace

As **Finance**, open **Reconciliation → Order Trace**. Enter the VANTA PO number and select **Trace document**.
Open the linked requisition, both goods receipts, the invoice and the settled payment. Use the MRP requisition
number from Step 8 separately to view the production-side links on that purchase.

## WHAT YOU SHOULD SEE

The VANTA path connects the request, PO, 2 receipts, 1 invoice and 1 payment. Check 40 KGS ordered and accepted,
30 KGS invoiced, 10 KGS still unbilled and Rs 31,152.00 settled. The full set of trace nodes visible to each role
(Claude will confirm).""",
}

MASTER_MEANING = {
    "item": "Raw materials, bought-out parts, subassemblies, finished panels and services.",
    "item_location": "Planning settings for each item at each stocked plant, including safety stock and reorder rules.",
    "item_substitute": "Aluminium flat has one recorded alternate, NSW-AL-ALT, for engineering review.",
    "supplier": "15 suppliers, including 3 breaker bidders (AARO, NAV, RASA), VANTA on the copper contract, VEGA on the wire contract, SOMA for single source, and ANE and SURI for the bolt-kit buy.",
    "supplier_address": "Registered supplier addresses and tax details for the identity check.",
    "supplier_contact": "Synthetic supplier contacts used for RFQs, POs and registered email replies.",
    "supplier_bank_account": "One synthetic account per supplier for Finance to verify.",
    "supplier_category": "What each supplier is allowed to supply, used when choosing RFQ invitees.",
    "supplier_document": "GST, PAN, bank and small-business documents used in Supplier checks.",
    "supplier_status_history": "Starting status entries for the supplier records.",
    "contract": "Two rate contracts, VANTA copper for Vadodara and VEGA wire for Hosur.",
    "price_record": "Supplier list rates plus the agreed contract item rates for buying.",
    "item_standard_price": "Version 1 standard prices for costing and price variance, one per item.",
    "bom": "Assembly recipes for 14 parents. These are the components MRP explodes into requirements.",
}

DEMAND_MEANING = {
    "production_order": "Four manufacturing orders for LT distribution, MCC, APFC and busbar trunking.",
    "production_order_line": "Bought components already calculated by the ERP for the four orders. Use in the alternate planning run.",
    "mrp_result": "Three gross Hosur requirements and two net Vadodara shortages. The gross lines can take shelf cover.",
    "erp_pr": "Five net ERP purchase requests for the optional buying routes.",
    "sales_order": "Four customer orders cross-referenced in the production orders.",
    "demand_plan": "Forecast product quantities across January to March 2027, with two products in March.",
    "joiner_kit": "Office laptop/dock and shop-floor safety kit contents.",
    "joiner_plan": "Three joining cohorts that expand into eight item requirements.",
}

CASES = {
    "A-column-names": {},
    "B-bad-rows": {
        "unknown-and-negative.csv": (
            "Component lines",
            "Unknown item NSW-NOT-REGISTERED and a negative quantity.",
            "2 rejected rows. The report gives the unknown item and positive quantity reasons.",
        ),
        "impossible-date.csv": (
            "Production orders",
            "Needed-by date 30 Feb 2027.",
            "1 rejected row with an unreadable date.",
        ),
        "duplicate-key.csv": (
            "Production orders",
            "The same new ERP order number appears twice.",
            "Row 2 is eligible. Row 3 reports a duplicate of row 2. Use **Check file** to leave the baseline intact.",
        ),
        "missing-column.csv": (
            "Production orders",
            "The quantity column is absent.",
            "The required Quantity mapping is missing and loading is blocked.",
        ),
        "bom-cycle.csv": (
            "Bills of materials",
            "SUB-JOINT links back to LTDB after the good BOM is loaded.",
            "The graph check refuses the cycle. A header-only check can pass before the graph is checked.",
        ),
        "receipt-invalid.csv": (
            "Goods receipts",
            "The ERP receipt has an impossible posting date.",
            "1 row rejected for its date before PO lookup.",
        ),
        "supplier-invalid.csv": (
            "Supplier Statements",
            "Document type is ‘transfer instruction’.",
            "The statement reader refuses that line’s document type.",
        ),
        "bank-invalid.csv": (
            "Bank Lines",
            "The bank value date is unreadable.",
            "1 bank line is reported as unreadable, with zero settled payments.",
        ),
        "negative-and-fractional-nos.csv": (
            "Component lines",
            "An ACB is sent as −1 NOS and again as 1.5 NOS.",
            "2 rejected rows, one for positivity and one requiring a whole NOS quantity.",
        ),
        "unknown-unit.csv": (
            "Component lines",
            "An ACB is expressed in BLORP.",
            "1 row rejected because the unit differs from NOS and has no conversion.",
        ),
        "price-with-text.csv": (
            "Price lists and contract prices",
            "‘Rs eight hundred’ in the price cell.",
            "1 row rejected because the price must be numeric.",
        ),
        "duplicate-code-case.csv": (
            "Items",
            "Two new codes differ only by case.",
            "Expected business result is a duplicate warning and at most 1 item. The current importer compares exact keys, so check whether both preview as new (Claude will confirm).",
        ),
        "invalid-gstin.csv": (
            "Suppliers",
            "The synthetic GSTIN checksum is altered.",
            "1 row rejected with an invalid GSTIN message.",
        ),
        "gstin-state-mismatch.csv": (
            "Suppliers",
            "The GSTIN begins with Gujarat 24 but the row says Tamil Nadu 33.",
            "1 row rejected with a state mismatch.",
        ),
        "empty.csv": (
            "Production orders",
            "Zero bytes, with no header or data.",
            "The file is reported as empty. Zero orders loaded.",
        ),
        "header-only.csv": (
            "Production orders",
            "Correct headers with zero rows.",
            "The file is reported as having no data rows. Zero orders loaded.",
        ),
        "supplier-as-items.csv": (
            "Items",
            "15 supplier rows sent to the Items table.",
            "Required item columns are missing. Expect zero items added. Review any suggested matches without accepting them.",
        ),
        "bom-self-loop.csv": (
            "Bills of materials",
            "LTDB directly contains itself at line 99.",
            "1 rejected BOM line, with LTDB → LTDB in the loop reason.",
        ),
    },
    "C-demand-changes": {
        "changed-quantity.csv": (
            "NSMO-2701-01",
            "3 → 4 NOS.",
            "1 changed existing order. Zero new orders.",
        ),
        "changed-date.csv": (
            "NSMO-2701-02",
            "20 → 22 Jan 2027.",
            "1 changed existing order. Zero new orders.",
        ),
        "cancelled-order.csv": (
            "NSMO-2702-01",
            "Open → cancelled.",
            "1 cancelled existing order. Zero new orders.",
        ),
    },
    "D-supplier-replies": {
        "delivery-seven-weeks.txt": (
            "Delivery quoted as 7 weeks.",
            "Delivery lead time should be captured as seven weeks and compared to the requested date. The parsed value and date convention on this build (Claude will confirm).",
        ),
        "delivery-calendar-date.txt": (
            "A promised calendar date replaces a lead-time number.",
            "The promise should appear as 25 Jan 2027 or be flagged for review if the reader cannot ground a date (Claude will confirm).",
        ),
        "freight-ex-works.txt": (
            "‘Ex works’ with freight excluded.",
            "The base price should be visible with freight on the buyer. Any missing freight should stay visible in the comparison (Claude will confirm).",
        ),
        "missing-item.txt": (
            "Only one of two requested items is quoted.",
            "Only the breaker has an offer. The second line stays unquoted. Check how the comparison labels it (Claude will confirm).",
        ),
        "reply-table.txt": (
            "A two-item quote arrives in a plain-text table.",
            "Two lines should be captured with their own quantities, units, rates and delivery. The reader's extraction for this format (Claude will confirm).",
        ),
        "different-unit.txt": (
            "Wire is quoted per KGS against a request in MTR.",
            "No direct price comparison without an applicable conversion. Check whether the quote is held for review or excluded (Claude will confirm).",
        ),
        "wrong-rfq.txt": (
            "The reply names a different RFQ.",
            "The reply should not be applied to the intended RFQ. Check whether the system flags the conflict or trusts the email thread (Claude will confirm).",
        ),
    },
    "E-invoices": {
        "price-above-po.txt": (
            "30 KGS at Rs 930.00/KGS against Rs 880.00/KGS on the PO.",
            "Rs 27,900.00 taxable, Rs 2,511.00 each CGST and SGST, Rs 32,922.00 total. Rs 1,500.00 base variance exceeds tolerance and holds payment. Use the Manager's variance decision if testing release, followed by the invoice approval.",
        ),
        "quantity-above-received.txt": (
            "Invoice 51 KGS after 50 KGS has been accepted against the VANTA PO.",
            "1 KGS above accepted receipts results in a quantity hold. Payment waits for a corrected invoice or eligible receipts.",
        ),
        "missing-po.txt": (
            "Leave out the PO number and other direct order references.",
            "Draft shows the missing or unresolved order. Leave it unlinked to test the check. The exact draft or non-PO routing message (Claude will confirm).",
        ),
        "duplicate-number.txt": (
            "Replay VANTA-NSW-1202 as ‘ vanta-nsw-1202 ’ after the original is booked.",
            "The normalised number matches the original. Expect a duplicate warning or cancelled duplicate, with one payable invoice.",
        ),
        "wrong-gstin.txt": (
            "Print another synthetic supplier's valid GSTIN on VANTA's invoice.",
            "The reader should flag the mismatch or the match should block the invoice. Where the upload stops on this build (Claude will confirm).",
        ),
        "future-date.txt": (
            "Use an invoice date one day after the test site's business date.",
            "Booking refuses an invoice date after the site's business date. No payable invoice is created.",
        ),
    },
    "F-receipts-and-bank": {
        "over-receipt.txt": (
            "Goods Receipt → Inbound Deliveries",
            "Attempt 52 KGS on a fresh 50 KGS VANTA PO line.",
            "The 2% receiving tolerance allows at most 51 KGS. Refuse 52 KGS and leave the receipt quantity unchanged.",
        ),
        "fractional-nos.txt": (
            "Goods Receipt → Inbound Deliveries",
            "Attempt 1.5 NOS on the Hosur breaker PO.",
            "Quantity must be a whole NOS. No receipt is posted for that input.",
        ),
        "unmatched-bank.csv": (
            "Reconciliation → Bank Lines",
            "One unexplained debit, NSW-UTR-1202X, Rs 587.23.",
            "1 open line with no matching payment. Zero additional settlements.",
        ),
        "supplier-difference.csv": (
            "Reconciliation → Supplier Statements",
            "The invoice is overstated by Rs 100.00 as Rs 31,252.00. The payment is Rs 31,152.00.",
            "1 invoice amount difference of Rs 100.00 and 1 matched payment.",
        ),
    },
}

REPLIES = {
    "delivery-seven-weeks.txt": "Thank you for the enquiry. NSW-MCCB-630, 4 NOS, Rs 48,750.00 each delivered. Delivery in 7 weeks from order. Quote valid through 15 Jan 2027.",
    "delivery-calendar-date.txt": "We offer 4 NOS of NSW-MCCB-630 at Rs 48,750.00 each, delivered to Hosur on 25 Jan 2027. Quote valid through 15 Jan 2027.",
    "freight-ex-works.txt": "Our offer is Rs 48,750.00 each for 4 NOS of NSW-MCCB-630, ex works. Freight is extra, for your account. Material ready to collect on 25 Jan 2027. Valid through 15 Jan 2027.",
    "missing-item.txt": "We can supply NSW-MCCB-630, 4 NOS, Rs 48,750.00 each delivered, on 25 Jan 2027. Quote valid through 15 Jan 2027.",
    "reply-table.txt": """Please see our delivered offer below. Valid through 15 Jan 2027.

Item          | Qty | Unit | Rs/unit   | Delivery
NSW-MCCB-630  | 4   | NOS  | 48,750.00 | 25 Jan 2027
NSW-WIRE-15   | 10  | MTR  |     16.00 | 25 Jan 2027""",
    "different-unit.txt": "For NSW-WIRE-15, our delivered price is Rs 288.00 per kg. We quote by weight. Delivery on 25 Jan 2027. This offer is valid through 15 Jan 2027.",
    "wrong-rfq.txt": "This offer is for RFQ-NSW-WRONG-999999. NSW-MCCB-630, 4 NOS, Rs 48,750.00 each delivered 25 Jan 2027. Valid through 15 Jan 2027.",
}

INVOICES = {
    "price-above-po.txt": "Use distinct number VANTA-NSW-PRICE. Invoice 30 KGS at Rs 930.00/KGS. Taxable Rs 27,900.00, CGST and SGST Rs 2,511.00 each, total Rs 32,922.00.",
    "quantity-above-received.txt": "Use distinct number VANTA-NSW-QTY. Invoice 51 KGS at Rs 880.00/KGS. Taxable Rs 44,880.00, CGST and SGST Rs 4,039.20 each, total Rs 52,958.40.",
    "missing-po.txt": "Use distinct number VANTA-NSW-NOPO. Omit the PO number and any text that gives it away. Use the clean invoice quantities and rates.",
    "duplicate-number.txt": "After the CLEAN invoice is booked, make an additional PDF showing the invoice number as ' vanta-nsw-1202 '. Keep the supplier, PO, date, quantities and rates.",
    "wrong-gstin.txt": "Use distinct number VANTA-NSW-GST. Keep VANTA as the named supplier and use synthetic SAHIL GSTIN 27NSBCN0000X1ZV. Use the clean invoice quantities and rates.",
    "future-date.txt": "Use distinct number VANTA-NSW-FUTURE. Date the invoice one day after the site's business date. Use the clean invoice quantities and rates.",
}

RECEIPT_CASES = {
    "over-receipt.txt": "Open a separate VANTA order for 50 KGS NSW-CU-TAPE with the full balance still due. Enter 52 KGS for its line and select Review receipt. Check the 51 KGS limit and verify that the received quantity is unchanged.",
    "fractional-nos.txt": "Sign in as Operations. On the Hosur order for 4 NOS of NSW-MCCB-630, try to receive 1.5 NOS. Check the field error and verify that the received quantity is unchanged.",
}

CASE_INTRO = {
    "A-column-names": """The file rows are the same as the original Narmada fixtures, with client headers. Sign in as
the person for that kind in CLEAN. Use **Check file** for demand, **Check the file** for one master file, or
**Check** on the master batch. Use a disposable setup company to check opening stock or bank masters.
Preview the renamed files and review any column matches before loading. Use one format per case. For a
receipt or statement, give Claude your PO or payment number and ask for an upload-ready version. The renamed
statement examples use the original v1 amount of Rs 32,922.00. To match the CLEAN payment, ask Claude to use
Rs 31,152.00. Table entries name the CSV and its identically named Excel copy where supplied.""",
    "B-bad-rows": """Use a disposable rehearsal with the CLEAN masters, production headers and BOM already loaded.
As Operations, use **Material Planning → Demand Imports → Load from the ERP** for demand or ERP receipt files and select
**Continue → Check file**. As Admin, use **Company onboarding → Upload one file** during onboarding, or
**Integrations → ERP → ERP master data** after go-live, and select **Check the file**. For statements use the
actors and upload actions in CLEAN Step 16. Each CSV entry also covers the matching Excel copy where supplied.""",
    "C-demand-changes": """Load the CLEAN production headers first. As **Operations**, use **Material Planning →
Demand Imports → Load from the ERP → Production orders → Continue → Check file → Load file** for each CSV or
its Excel copy. Look in **Changes and cases**. Expected in each case is “already loaded; changed” in meaning:
the platform lists the existing row under **Changed** or **Updated** and adds nothing. An identical replay is
already loaded and unchanged. Do this in a separate rehearsal before releasing MRP if you need the original
CLEAN figures.""",
    "D-supplier-replies": """As the **Buyer**, use **Purchasing Workbench → RFQs & Quotations** to send the RFQ and
review **Quotes** or **Compare** after replies arrive. Give Claude the real rehearsal RFQ numbers. Use separate
RFQs or suppliers so one reply does not overwrite another. Use a breaker RFQ for the first three and the wrong-RFQ
case. Use a two-line RFQ for 4 NOS of `NSW-MCCB-630` and 10 MTR of `NSW-WIRE-15` for the missing-item and table
cases, and an RFQ with the wire line for the unit case. Claude sends each text from a registered synthetic supplier.
For the wrong-RFQ case, reply in the correct thread with the deliberately conflicting reference in the body.""",
    "E-invoices": """Give Claude the VANTA PO number and ask for each case as a separate synthetic invoice PDF.
Use a disposable copy with the receipts from CLEAN Step 12 and the normal invoice booked only for the duplicate
case. As **Finance**, use **Invoices → Upload invoices → Choose files** and inspect each draft. Select
**Confirm and match** where the defect only appears at booking or matching. The text files give Claude the inputs.""",
    "F-receipts-and-bank": """Use separate receipt orders with the full quantity still due. Sign in as **Operations**
for the VANTA delivery, **Operations** for the Hosur breaker and use **Receive goods → Post receipt**. Sign in as
**Finance** for **Import bank statement → Import and reconcile**. Use **Finance** for **Upload supplier statement →
Import and match**. For the difference file, give Claude the CLEAN payment number so Claude can prepare the
statement. Use the CSV or its Excel copy.""",
}


def write_text(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body.strip() + "\n", encoding="utf-8", newline="\n")


def write_start(out: Path, source: Path) -> None:
    _, users = read_csv(source / "01-masters/master/user.csv")
    roster = "\n".join(
        f"| {row['name']} | `{row['email']}` | {row['designation']} | {PEOPLE[row['email'].split('@')[0]]} |"
        for row in users
    )
    write_text(
        out / "00-START-HERE.md",
        f"""# Narmada Switchgear · Screen rehearsal

Narmada Switchgear Private Limited builds LT distribution panels, motor control centres, APFC panels and busbar
trunking. Vadodara fabricates and assembles panels and houses head office. Hosur wires and assembles regional
orders. Everyone and everything in the pack is synthetic. Ask for the test-site sign-in details. The company
should open in **Setup** with its people, locations and rules already configured. The exercise uses 2 December
2026 for its finance entries. The test site's business date and initial configuration (Claude will confirm).

**CLEAN** is the screen walkthrough. Start at [Step 1](CLEAN/01-masters/STEP.md) and follow the numbered folders.
Pause Step 3 in Cutover, load Step 4, then finish Step 3 and continue at Step 5. Steps 6a and 8a are optional.
Choose either CSV or Excel when both are supplied. [Data explained](01-DATA-EXPLAINED.md) gives the file contents
and the expected figures. Keep the VANTA PO and payment numbers for the finance handoffs.

**MESSY** uses the same screens. Pick a case in folders A–F and follow its **CASES.md**. Use a separate rehearsal
where a case changes stock, demand or a payable. Start with client column names and bad rows, then try demand
changes, supplier replies, invoices and receipts or bank exceptions.

| Person | Login | Job | What they do |
|---|---|---|---|
{roster}""",
    )


def master_table(source: Path, *, explain: bool) -> str:
    rows = []
    for stem, title in MASTER_FILES:
        folder = "erp" if stem == "bom" else "master"
        _, records = read_csv(source / f"01-masters/{folder}/{stem}.csv")
        description = MASTER_MEANING[stem] if explain else title
        rows.append(f"| `{stem}.csv` | {len(records)} | {description} |")
    label = "What it holds" if explain else "Table on screen"
    return "\n".join([f"| File | Rows | {label} |", "|---|---:|---|", *rows])


def write_data(out: Path, source: Path) -> None:
    demand = []
    for stem, meaning in DEMAND_MEANING.items():
        _, records = read_csv(source / f"03-demand/inputs/{stem}.csv")
        demand.append(f"| `{stem}.csv` | {len(records)} | {meaning} |")
    write_text(
        out / "01-DATA-EXPLAINED.md",
        f"""# Narmada Switchgear · Data explained

A CSV and its Excel copy contain the same rows. Each **STEP.md** gives the screen actions and observable
results. Each MESSY **CASES.md** names the files and expected effect, including the files Claude uses to prepare
emails and invoice PDFs.

## Masters and opening stock

{master_table(source, explain=True)}
| `bank-proofs/NSV-*.pdf` | 15 files | One synthetic verification proof per supplier account. Use the supplier code in the filename. |
| `stock_opening.csv` | 94 | Starting quantities and costs at the two plants. Check these balances before running planning or moving stock. |

People, locations, departments, cost centres, bank and approval rules are part of the provisioned company.
The v1 pack described 3 locations, 8 departments and cost centres, 2 GST registrations, 1 company bank account
and 5 people, one login per role (Operations, Buyer, Manager, Finance, Admin). The opening stock file has the two plants' stock. The optional v1 stock history, its 96 movements,
6 lots, 2 holds and 12 months, and the ERP connector's 171 item–supplier–site links and 2 buffer stores are outside
the screen walkthrough.

## Demand and planning

| File | Rows | What it represents |
|---|---:|---|
{chr(10).join(demand)}
| `vadodara-mrp-expected.csv` | 44 | Reference for the Vadodara MRP run before reservation. Compare each item's gross, on-hand, incoming, safety, net and planned quantities and dates. |

## Receiving and finance

| File | Rows | What it represents |
|---|---:|---|
| `goods_receipt.csv` | 1 | The second VANTA delivery, already inspected in the ERP, of 20 KGS. Claude prepares it with your PO number. |
| `bank_statement.csv` | 1 | The matched debit of Rs 31,152.00 for the CLEAN VANTA payment. Claude prepares it with your payment number. |
| `supplier_statement.csv` | 2 | One VANTA invoice and one payment, each Rs 31,152.00. Claude prepares it with your payment number. |

## Key items in the flow

| Item | Where to look |
|---|---|
| `NSW-LTDB`, `NSW-APFC`, `NSW-MCC`, `NSW-TRUNK` | The four production orders. LTDB and APFC use the Vadodara materials in the expected MRP file. |
| `NSW-CU-FLAT` | At the bottom of the LTDB branch. A busbar assembly needs 8 KGS directly and three 2 KGS joint stacks, both with 5% scrap. Vadodara's MRP has a 0.5000 KGS shortage and a 1.0000 KGS planned minimum lot. |
| `NSW-WIRE-15` and `NSW-GASKET` | MRP examples that keep fractional MTR. Blue wire also appears in the Hosur wire contract and the ERP-exploded cover check. |
| `NSW-ACB-1600`, `NSW-MCCB-250` | MRP and the March net shortages. ACB also exercises counted-quantity rejection. |
| `NSW-CU-TAPE` | VANTA contract purchase, receipt and inspection, invoice, payment and order trace. |
| `NSW-MCCB-630` | Competitive breaker RFQ, comparison and supplier acknowledgement. |
| `NSW-RELAY-SAFE`, `NSW-BOLT-M8` | Single source and the first-buy/safe-reorder pair in Step 8a. |

## Sources for the expected numbers

- Master, opening-stock and demand upload counts come from the corresponding CSVs and agree with v1's
  `00-README.md` where it gives a count. The counts for the tenant setup and optional v1-only data described
  above come from that README and the v1 files.
- All 44 MRP reference rows are copied from v1's `03-demand/vadodara-mrp-expected.csv`. Four order quantities and
  dates come from `production_order.csv`. Store cover, joiner and ERP netting examples come from v1's demand
  walkthrough. Contract ceilings and the tape price come from `contract.csv` and `price_record.csv`.
- Buying routes, need-by dates, bid prices, quantities and receipt/inspection amounts come from v1's README and
  `erp_pr.csv`. Approval bands come from the provisioned Narmada `approval_rule.csv`. NAV's displayed base
  comparison value is 4 × Rs 48,750.00. VANTA's PO total is 50 × Rs 880.00 plus 18% GST.
- CLEAN uses the PO price for the 30 KGS invoice. Its base is 30 × Rs 880.00 = Rs 26,400.00, and each 9% tax
  component is Rs 2,376.00. The payment and matching statements use the resulting Rs 31,152.00. The finance
  baseline's date, receipt quantities, zero withholding and immediate terms come from the v1 walkthrough.
- MESSY keeps v1's Rs 930.00/KGS variance example, its Rs 32,922.00 invoice and the Rs 587.23 open debit. New
  deliberately changed inputs and their expected outcomes are listed beside each file in **CASES.md**.""",
    )


def write_cases(out: Path, source: Path) -> None:
    originals = {
        path.stem: path
        for folder in (
            "01-masters/master",
            "01-masters/erp",
            "02-stock/master",
            "03-demand/inputs",
            "04-receiving-and-finance",
        )
        for path in (source / folder).glob("*.csv")
    }
    for folder, cases in CASES.items():
        directory = out / "MESSY" / folder
        if folder == "A-column-names":
            rows = []
            for path in sorted(directory.glob("*.csv")):
                header_names, records = read_csv(path)
                if path.stem == "production_order-confirm":
                    defect = "‘Basic Fnish Dte’ is misspelled and both Plant and Storage Location look like locations."
                    expected = "Use **Confirm column matching**. Match **Basic Fnish Dte → Need by** and **Plant → Location code**. Leave Storage Location and Material Description unmapped. Four original orders, zero new orders on replay."
                elif path.stem == "production_order":
                    defect = "Material, Order Quantity, Basic Finish Date and Plant replace platform headers."
                    expected = "Automatic matches for the recognised fields. Material Description is informational. Existing keys replay unchanged."
                elif path.stem in {"bank_statement", "supplier_statement"}:
                    defect = "Client statement labels replace platform headers."
                    expected = "Built-in aliases read the rows. The bank file has one payment debit and one open debit. The supplier file has two lines."
                else:
                    canonical, _ = read_csv(originals[path.stem])
                    renamed = ", ".join(
                        f"`{label}`" for label in header_names if label not in canonical
                    )
                    defect = f"Client headers {renamed} and rearranged columns."
                    expected = {
                        "goods_receipt": "The original 20 KGS receipt line loads. An identical loaded receipt is unchanged.",
                        "mrp_result": "Storage Location maps to the platform stock location. The three gross and two net rows keep their ERP keys.",
                        "bom": "Match parent and component item codes. The original 72 lines cover 14 parents.",
                    }.get(
                        path.stem,
                        "Review the suggested matches. The original row keys and quantities are preserved.",
                    )
                name = path.name + (
                    f" / {path.with_suffix('.xlsx').name}"
                    if path.with_suffix(".xlsx").exists()
                    else ""
                )
                rows.append(f"| {name} | {len(records)} | {defect} | {expected} |")
            header = (
                "| Files | Rows | What changed | Expected result |\n|---|---:|---|---|"
            )
        else:
            headers = {
                "B-bad-rows": ("Table or screen", "Deliberate defect"),
                "C-demand-changes": ("Production order", "Change"),
                "F-receipts-and-bank": ("Screen", "Deliberate defect"),
            }
            if folder in headers:
                first, second = headers[folder]
                header = f"| File | {first} | {second} | Expected result |\n|---|---|---|---|"
            else:
                header = (
                    "| File | Deliberate variation | Expected result |\n|---|---|---|"
                )
            rows = [
                f"| `{file}` | " + " | ".join(details) + " |"
                for file, details in cases.items()
            ]
        write_text(
            directory / "CASES.md",
            "\n\n".join(
                [
                    "# " + folder.replace("-", " ", 1).replace("-", " ").capitalize(),
                    CASE_INTRO[folder],
                    "\n".join([header, *rows]),
                ]
            ),
        )
    for folder, texts in (
        ("D-supplier-replies", REPLIES),
        ("E-invoices", INVOICES),
        ("F-receipts-and-bank", RECEIPT_CASES),
    ):
        for file, body in texts.items():
            write_text(out / "MESSY" / folder / file, body)


def write_guides(out: Path, source: Path) -> None:
    write_start(out, source)
    write_data(out, source)
    for folder, guide in STEPS.items():
        if folder == "01-masters":
            guide = guide.format(masters=master_table(source, explain=False))
        write_text(out / "CLEAN" / folder / "STEP.md", guide)
    write_cases(out, source)
