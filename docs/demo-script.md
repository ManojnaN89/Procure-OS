# Demo script: Apex Pumps

Apex Pumps is the main demo company, with a pump plant at Chakan, 13 people, 24 items and twelve months of stock history.
The ERP sends production orders as demand. The planner runs MRP in ProcureOS.
This script follows one demonstrable flow, from the ERP's data to a quotation request waiting for the buyer's Send, with
no file upload anywhere in it. By hand it takes about twenty minutes. The second demo company, Brightwave Technologies
(`brightwave`, IT services), is made the same way and has no bills of materials.

**Make it (any time, safe to repeat):** `python -m p2p.cli demo reset apex --mrp` from `backend/`. That builds the
company from the simulated ERP: item master, bills of materials, stock on hand, the ERP's open orders and the production
plan. It only runs against a database on this machine. **All passwords: the throwaway development password** (synthetic
data only; the logins and the password are in `.dev-credentials` under `apex`; never say it out loud in the room). Start
the app with `python scripts/dev.py` (which also starts the job worker), open http://127.0.0.1:8000/ and use two browser
windows (one normal, one private) so you can switch role quickly. Test emails land in Mailpit at http://127.0.0.1:8025.
The job worker must be running: it turns an approved request into RFQs by itself. Apex and Veridian are on the one server on port 8000: sign-in finds the company from the email (`@apexpumps.example`, `@veridian.example`), so there is no second address to open.

| Log in as (staff use `@apexpumps.example`) | Role in the app | Does |
|---|---|---|
| admin2@ | Requester (Accounts Assistant) | Raises requests |
| planner@ | Planner | Runs MRP, releases the buy items to the store |
| store@ | Store (Storekeeper) | Loads the ERP's demand (**Demand from ERP**), confirms the stock check, reads the shortages |
| production@ | Requester (Production Manager) | Owns and submits the draft request |
| planthead@ | Approver (Plant Head) | Approves requests from ₹10,000 to ₹1,00,000 |
| director@ | Approver (Director) | Approves requests above ₹1,00,000 |
| purchasemanager@ | Approver (Purchase Manager) | Approves orders, price variances |
| buyer@ | Buyer | Sources, previews and sends quotation requests |
| ap@ | AP (AP Executive) | Enters invoices |
| finance@ | Finance (Finance Manager) | Approves invoices and verifies supplier bank details |
| finance2@ | Payment Preparer (Finance Executive) | Plans payment runs, makes bank files and records payments |
| quality@ | Quality (Quality Inspector) | Inspects receipts |
| admin@ | Admin | Configures the company and the ERP link, and runs sync |
| `sales@deccancastings.example` | Supplier · Deccan Castings | Supplier Portal |
| `sales@gujaratbearings.example` | Supplier · Gujarat Bearings and Seals | Supplier Portal |
| `sales@shreewires.example` | Supplier · Shree Wires and Electricals | Supplier Portal |
| `sales@westernpackaging.example` | Supplier · Western Packaging | Supplier Portal |
| `sales@punecopper.example` | Supplier · Pune Copper | Supplier Portal |
| `sales@westernindustrial.example` | Supplier · Western Industrial Supplies | Supplier Portal |
| `billing@sahyadrinetlink.example` | Supplier · Sahyadri Netlink | Supplier Portal |
| `accounts@mehendalegokhale.example` | Supplier · Mehendale and Gokhale | Supplier Portal |

For a supplier, choose **Supplier portal** on the sign-in page or open `/portal.html?company=apex`. Enter the email and use the code from Mailpit.

The Admin does setup and the ERP link only (migration 0263): it does not run MRP, release a run or load the ERP's demand. The planner runs and releases MRP; the store loads demand and confirms the stock check.

**What is in the company.** The two pumps **PMP-100** (5 HP centrifugal, 50 nos due 10 December) and **PMP-200**
(3 HP monoblock, 80 nos due 20 December), each built from the same three sub-assemblies (motor, impeller, casing), which
are built from thirteen bought parts — so twelve bought parts are shared by both pumps and netting is visible. The stock
is the brief's: RM-06 60 usable, **20 in quarantine and 5 blocked**, 20 as safety stock; RM-07 10 with 5 safety; and so
on for every bought part. Two acknowledged orders come from the ERP: `PO-CKN-2627-00051` (50 castings, promised
25 November, **in time**) and `PO-CKN-2627-00052` (100 bearings, promised 15 December, **too late to count**). Three
bought parts have a rate contract, the rest go to quotation. Rules: up to ₹10,000 a request approves itself, then the
plant head, above ₹1,00,000 the director. When a PO needs a human decision, the buyer approves through ₹1,00,000 unless
they made or submitted it. The purchase manager takes the buyer's own orders in that band and approves through
₹5,00,000. The director approves above ₹5,00,000 and approves payment runs. With Autopilot enabled, eligible POs up to
₹50,000 before GST are issued and sent after the undo window under the step 7 policy. Apex also sends approved orders
without a second send confirmation. The purchase manager activates suppliers once their identity and required
documents are verified.

## The flow: ERP → MRP → RFQ

The figures below are those a company reset on Wed 25 November 2026 showed; the app's own "as of" date is the server's business day, so on another day the due dates differ. The labels were read against the current screens on 28 November ("Check that it still works" says what was and was not walked).

| # | Who | Where and what | You should see |
|---|---|---|---|
| 1 | admin@ | **Data** (Admin group of the menu, `#/erp`) → **Integrations** | "SAP S/4HANA (simulated)" marked **Working**; the connection shows kind **Simulated ERP**, schedule **daily 05:00**, status **Connected** and the last sync. The **Sync log** lists the five entities of the last run: **18 items, 22 BOM lines, 13 stock rows, 2 open orders, 2 plan orders** |
| 2 | admin@ | **Test connection**, then **Sync now** | A sentence that it answered, then a new run in the sync log with per-entity counts; a second sync changes nothing and says so |
| 3 | admin@ | **Masters** → **Items**, then **Bills of material** (the **Master data** tab on **Data** shows freshness, who owns each field and units instead) | MAKE/BUY, lead time, minimum lot, low-level code, usable stock and safety per item, with `Source: ERP (simulated) · synced <time>`; the BOM tree pump → sub-assembly → bought part with qty per, scrap % and level |
| 4 | planner@ | **MRP** (`#/mrp`) → **Run MRP** | `MRP-2627-0001`: 2 pumps, 3 sub-assemblies at 130 each, 13 bought parts — **18 items, 5 make, 13 buy**. The summary reads **13 short to buy, 5 planned production orders** and planned quantity **1618.45 NOS · 281.36 KGS · 35 LTR · 148.9 MTR** |
| 5 | planner@ | Read the netting | **RM-06**: 392.6 needed, 60 usable, 20 quarantine, 5 blocked, 20 safety → **352.6 to buy**. **RM-01**: 131.3 needed, 30 on the shelf, **50 arriving 25 Nov** → only **51.3 to buy**. **RM-06 on `PO-…00052`** promised 15 Dec: not counted for a 30 Nov need. Order-by: pumps **4 Dec** and **15 Dec** (the plant works Mon–Sat) |
| 6 | planner@ | **Release 13 buy items** (the button names the count) → **Yes, release 13 buy items** | Material request **MR-CKN-2627-00001** and stock check **SC-000001**; the 5 MAKE lines stay planned production orders |
| 7 | store@ | **Store check** (or the task **Stock check to confirm** on **My work**), open **SC-000001** | 13 lines, each with usable / quarantine / blocked / safety / free / incoming in time, and what stays short |
| 8 | store@ | **Confirm: set this aside** | Nothing was reserved before this click; the request follows. **Shortages** now lists the 13 lines, earliest need-by first |
| 9 | production@ | **Requests** → **REQ-CKN-2627-00002** (₹4,51,562.80, 13 lines, CC-PRD, raised for Rahul Deshmukh) → **Submit for approval** | Rule REQ-03 sends it to the **Director** (above ₹1,00,000) |
| 10 | director@ | **Requests → Needs my decision** → **Approve** | Approved by Meera Iyer |
| 11 | planner@ | **Plan tracker** (`#/plan-tracker`) | One row per plan line with the seven stages, the record at each, when, and who it waits on |
| 12 | buyer@ | **Quotations** (`#/rfqs`) | **RFQ-2627-00002** (9 lines, 3 suppliers) and **RFQ-2627-00003** (the carton, its one supplier), both in draft: **3 lines went by contract**. Open one: route, why, rule version, source on each line |
| 13 | buyer@ | **Preview** a supplier | The subject, the letter and both attachments — **RFQ (PDF)** and the **Excel quote form** — exactly what Send will mail |
| 14 | buyer@ | **Confirm and send** (or stop here) | One mail per supplier with both files, held by Mailpit; the flow is at "RFQ ready" |

**Why some lines never reach a quotation:** the buying-route rule (version 1) sends a line on contract when the item has
one with room (the castings, the impellers, the shafts), and the ERP's acknowledged incoming that arrives in time is
counted, so those lines are bought or covered without an RFQ. The rest go to quotation: 3 quotes by value, fewer when
only one supplier is approved for the category (the packing carton).

**The reconciliation of the numbers:** the MRP run is checked line by line against
`data/datasets/apex-v1/erp/mrp_expected.csv`, a table worked out by hand in the generator independently of the engine —
18 lines, zero differences, including the order-by dates on the plant's calendar.

## The journey

A small purchase from request to payment, on the same company: run it after the flow above (it uses its own requests, so the two do not interfere).

| # | Who | Where and what | You should see |
|---|---|---|---|
| 1 | buyer@ | **Requests** → the spares: **Check stock levels** → read the preview → **Create and submit** | "1 item at or below their reorder point would become 1 request, about ₹2,310 in all." The V-belt request (11 belts) approves itself |
| 2 | production@ | **Requests** → **New request** → **Copper winding wire**, 120 → **Save as draft** → **Submit for approval**. The same for **Mechanical seal 18 mm**, 120, and **Impeller 1 HP**, 200 | The wire (₹1,10,400) waits for Meera Iyer (director); the seals (₹11,400) and impellers (₹44,000) wait for Vikram Joshi (plant head) |
| 3 | planthead@ | **My work** lists both. Open one: **Approve**, **Approve less…**, **Return for changes** and **Reject** are offered. Then **Requests** → **Needs my decision** → tick both → **Approve selected** | Both approved |
| 4 | director@ | Open the email about the wire in Mailpit: it shows the line, the estimated total, the budget and why it came to the director, with **Approve**, **Reject** and **Send back for changes**. Click **Approve** → **Email me a code** → type the code from the new mail in Mailpit → **Approve** | The page decides nothing until you click; the same link does not work a second time. Every decision from an email link needs the one-time code, emailed only to the person the link names, so a forwarded link decides nothing (D-07); or **Open the request in the app** and sign in. Reject and send back also ask for a reason. Not deciding brings one reminder after a working day and escalation to the manager after two |
| 5 | buyer@ | **Requests** → open the seal request → **Find suppliers**. Then **My work** → the task **Sent orders waiting for the supplier's acknowledgement** → open the impeller order | A quotation request. The impellers go straight to an order on the castings contract (₹44,000, the worker does it), and it goes out **touchless**: approved by the rule and sent to Deccan Castings with no buyer. The order shows the **Touchless** badge, "Issued without a buyer" with the reason and the facts checked, and "Sent to"; there is no **Send to supplier** button. The order and its PDF are already in Mailpit |
| 6 | production@ | The bell shows the wire request approved. **Assistant** → "Where is my request?" | The answer names the request and its status |
| 7 | buyer@ | **My work** → **RFQs waiting to be sent**: open the belts RFQ → **Confirm and send**; then on **Quotations** tick the other two → **Confirm and send selected** (D42) | Emails to the suppliers in Mailpit (belts to Western Industrial; seals and wire to three suppliers each) |
| 8 | the supplier, then buyer@ | Western Industrial replies to the belt RFQ by email (205 a belt). **Quotations** → "Replies read from email" → **Confirm this quote**. One quote where two are wanted: write a reason → **Select these suppliers** | The selection is refused without a reason |
| 9 | buyer@ | Seals: **Enter a quote** for Gujarat (94), Deccan (99), Shree (97); wire: Shree (905), Pune Copper (915), Deccan (930) → **Select these suppliers** | The cheapest is recommended: Gujarat for seals, Shree for wire |
| 10 | purchasemanager@ | **My work** → **Orders waiting for my approval** → open each of the belt, seal and wire orders → **Approve** | The buyer made these three orders. The purchase manager takes them, including those in the buyer's band through ₹1,00,000. IGST applies to Gujarat's order. CGST and SGST apply to the rest. The panel shows the version being approved. If the buyer changes the order after you open the page, reopen it to approve the current version. The director needs a one-time code for an order above ₹5,00,000 |
| 11 | buyer@, the suppliers | Open the belt, seal and wire orders after approval and check **Sent to** once the worker sends them. Deccan Castings opens the link in its order email → **Email me a code**, types the code from its Mailpit mail → **Accept the order** (a date per line, as ordered). Gujarat Bearings opens its link → **Email me a code** → **Ask for a change**: a date nine days on, with the code → **Submit changes**. buyer@ opens the seal order → **Supplier's answer** → **Accept**. **Record the supplier's confirmation** on the belt and wire orders: the version, each line's date and a note of how the supplier confirmed | "Sent", then "acknowledged"; the seal order becomes version 2 with the new date and the production manager is told; the PDFs are in Mailpit |
| 12 | store@, then quality@ | **Goods receipt** → **Receive goods**: impellers 120 of 200, later the other 80; the rest in full. The seals wait for inspection; quality@ opens the receipt → **Record inspection** (the store person who received them cannot) | The impeller order stays open after 120 and the buyer is told. Stock goes up only after inspection for the seals. Above the order, the receipt says "held in quarantine; the buyer decides" |
| 13 | ap@ | **Invoices** → **Upload an invoice** with Shree's PDF (e-invoice QR code) → **Check and enter**. **Enter an invoice** for Deccan (200 at 220) and Western Industrial (11 at 205) | The QR invoice is read by code alone. Each matches and is approved |
| 14 | ap@, then purchasemanager@ | **Enter an invoice** for Gujarat's seals 12% above the order. It is **Blocked** → **Explain why and what to do** → **Accept the price and request payment** → reason → **Send**. purchasemanager@: **My work** → **Price variances to accept** → **Approve** | The clerk cannot release their own invoice, and finance@ cannot accept a price variance: VAR-01 names the purchase manager only. Afterwards it is approved for payment, with the accepted variance kept on the line |
| 15 | finance2@ | **My work → Invoices due: plan a payment run** → **Payments** → **See what is due** (the **On hold** list says why anything waits) → **Send the run for approval** | One payment per supplier, the micro supplier first; tax at source shown; finance2@ sends the run to the director for approval |
| 16 | director@, then finance2@ | director@: **My work → Payment runs to approve** → open the run → **Email me a code** → the code from Mailpit → **Approve**. finance2@: **Make the bank file**, then **Record payment** using the bank's UTR and **Import the bank statement** to settle | The run waits for the director alone; each payment settles only on the bank's line; invoices paid, orders closed, advice with the bank reference to each supplier |
| 17 | director@ | **Control tower** → **Where cases stand**, and **Dashboard** → **The flow at a glance** | Nothing left in any stage; the cycle KPIs count the four requests |
| 18 | admin@ | **Company setup** → **Policies** → change **Days suppliers get to quote**, give a reason and **Save**. Open **Audit** and **History** | The change takes effect immediately. Both views show the reason, and the director receives an email (D60) |
| 19 | store@ | **Demand from ERP** (Plan; or **Load from the ERP** on **Material requests**) → kind **Production orders**, a CSV with MO-3 (20 pumps of 1 HP, 20 Jan) → **Check the file** → **Load the file**; the same for **Production order components** (the template is **Download our template**) | "Loaded 1 row"; MO-3 gets its material request |
| 20 | store@ | **Run store check**, then **Issue for production** on MO-1 → **Issue what is set aside** | Stock is set aside earliest need-by first; what is short goes for approval, priced at the contract price, else the last price paid (the wire and seals the journey bought), else the standard price |
| 21 | planthead@, then buyer@ | Open MO-1's request (lines "Short for MO-1", the budget) and approve it by the emailed link; buyer@ opens it | Each line shows its buying route and why; the castings go straight to an order on the contract |

## A bill without an order

Sahyadri Netlink and Mehendale and Gokhale bill without a purchase order: an internet line and the auditor's fee.

1. ap@: **Invoices** → **Enter an invoice** → **Invoice basis**: No purchase order. Choose Sahyadri, the category **Utilities and telecom** (its limit, Rs 50,000, is shown), the cost centre **CC-ADM**, the bill number and date, the line (1 at 15,000 at 18%), and attach the bill copy. **Enter the bill.** It waits for the plant head, who owns CC-ADM.
2. planthead@: **My work -> Bills to authorise -> Authorise.** The amount is in the automatic band: the bill is approved, due 30 days from its date, and its Rs 15,000 is held on CC-ADM 5460.
3. ap@: the auditor's bill, **Professional fees**, Rs 75,000, with the **Engagement letter** attached (the category names it). planthead@ authorises it; it then waits for finance@, because the amount is in the finance manager's band.
4. finance@: **My work -> Bills to approve -> Approve.** The due date is the MSME deadline (30 days from the acceptance) where that is earlier than the terms. finance2@ files and records the payment after the director approves the run. finance@ is refused if they try to pay this invoice.
5. Try a bill with no supporting document, a blocked supplier, a stocked category or a total over the limit: each is refused with the reason. A header or arithmetic fault blocks the bill and is corrected and matched again; it is never released by proposal.

## Reconciliation (step 13)

After step 16, everything is paid. **Reconciliation** is in the menu of finance@ and ap@:

| # | Who | Where and what | You should see |
|---|---|---|---|
| 1 | finance@ | Before the run in step 15: **Reconciliation** → **Small suppliers** | Gujarat's seal invoice, due by law 45 days after the seals were accepted (the days agreed in writing) |
| 2 | finance@ | **Order trace** → the impeller order's number under **Document number** → **Trace document** | Every step of the case: the request, the order, both receipts (120, then 80), the invoice and the payment, with dates, amounts and who acted |
| 3 | ap@ | **Received not invoiced** → as of the payment day → **Show the position** | Nothing received and not invoiced; one line invoiced and not received: the seals, invoiced ₹1,353.60 above the order price (the block that was released) |
| 4 | finance@ | **Bank lines** (if the bank statement had a line no payment fits, such as the bank's charge) | The line, why it is open, and the payments of the same amount it could be |
| 5 | ap@ | **Supplier statements** → Deccan Castings → a statement (template: **Download template**) with its invoice DC/2611/0207 at ₹1,180 more than ours and our payment → **Import and match** | The payment **Matched**; the invoice **Amount differs** by ₹1,180, with ours and theirs side by side; **Mark explained** keeps the note |
| 6 | finance@ | **Bank lines** → **Not ours** on a bank charge line, with a reason | The line leaves the open list, the task completes, and the audit shows who said so |
| 7 | buyer@ | Open a part-delivered order → **Close what is still to come** | The preview: the lines and balances, the value including GST, "Closes now" below Rs 25,000 with no flag, or the person it goes to. Above the limit it waits, the supplier hears only after approval, and goods arriving meanwhile make it stale |
| 8 | finance@ | **Close** → **GSTR-2B check** → upload the dataset's `gst/gstr2b_27APXCA0000P1ZL_202610.json` | Each document's outcome against our books, ours and theirs side by side; nothing is held or changed; one task for AP |
| 9 | finance@ | **Close** → **Month-end close** → **Preview** November → a reason → **Close the month** | The warnings, the received-not-invoiced frozen, the final export with its accrual, and the budget month locked; the file downloads the same bytes again |
| 10 | finance@ | **Close** → **Price variance and savings** | PPV, contract variance, market gap and potential and realised saving in their own lists, never one sum; the standard price versions |

After the month close a document dated in it lands in the next open month and keeps its event month; that month's export does not change. **Small suppliers** has the year-end view at 31 March.

Every step of the plan's 13 has a picture in `evals/results/journeys/steps/` (Apex and Brightwave), and `journey.md` says which step of the journey shows it; the reconciliation screens have one each too (`journey-13-1-…` onwards).

## The supplier's answer (step 8)

Instead of **Record the supplier's confirmation** in step 11, let the suppliers answer. Each order email in Mailpit has a link (it works once). Every answer needs the one-time code: on the page press **Email me a code**, open the code mail in Mailpit (it goes only to the address the order went to, s****@... on the page) and type it in; a wrong code gives "wrong code; 4 tries left":

| # | Who | Where and what | You should see |
|---|---|---|---|
| 1 | the suppliers | Open the belt and wire order emails → the link → **Email me a code** → the code from Mailpit; each line shows its delivery date as ordered (change one by a day or two) → **Accept the order** | The orders are acknowledged (**Versions**: "by link with a code" and the line dates); a slip of up to 3 calendar days can be accepted automatically. A slip of 4 or more calendar days goes to the buyer. Choose a working day at the delivery location; each supplier gets a second email with a link to record the dispatch |
| 2 | Gujarat Bearings and Seals | Open the seal order email → the link → **Email me a code** → **Ask for a change**: a working-day date more than 3 calendar days later, with the code → **Submit changes** | The order is unchanged: version 1 |
| 3 | buyer@ | **Purchase orders** → the seal order → **Supplier's answer**: "delivery date and its new value" → **Accept** | Version 2 with the new date; the supplier gets the revised order. A date moved more than 3 days from the approved one, a higher quantity or price, or a higher total goes for approval again; anything else carries the approval. A cumulative price rise of up to 2% can be accepted automatically when the amended PO is within the Autopilot limit and passes the last-paid price check. If either check fails, buyer@ decides. Above 2%, purchasemanager@ receives the proposal directly |
| 4 | Western Industrial | The dispatch link → part of the belts, a vehicle and LR number → **Record the dispatch** | store@ sees **On the way** on **Goods receipt**; the supplier gets a link for the rest |

Two working days before a line's date (promised, else needed) the supplier is reminded, and while nothing has arrived after it, on the plant's working days (Monday to Saturday at Chakan; the job worker sends these each morning). An order not acknowledged two working days after its version was sent is chased with a fresh link every three working days, three times at most; then buyer@ gets a task. An old version's link says which version is current and offers **Email me the current version**.

## Production orders: the store check (on a plain reset)

The same flow with the dataset's own components and stock (1.8 kg of wire per pump, paint, 200 bearings for MO-2), as `python -m p2p.cli demo reset apex` (without `--with-order`) leaves it. Steps 1 to 3 of the flow, on their own (they add three requests, so do them after the journey or on a fresh reset):

| # | Who | Where and what | You should see |
|---|---|---|---|
| 1 | store@ | **Material requests** | MO-1, MO-2 and MRP-2027-01/PLT-CKN · MRP plan, each with its materials, and the check the import proposed for each |
| 2 | store@ | **Confirm** MO-1's check, then MO-2's | MO-1 (needed first) gets its stock first: all 50 impellers, shafts, seals, capacitors, terminal boxes and paint, 40 of 100 bearings, 50 of 90 kg copper wire, 20 of 50 cartons. One request for what is short goes to Vikram Joshi (plant head): castings 50 (contract ₹650), bearings 60, copper wire 40 kg, cartons 30, ₹72,930 in all, as in the plan. MO-2 gets what is left; its request goes to Meera Iyer (director); the MRP plan (needed 10 January) gets the rest (10 impellers, 50 seals, 5 L paint) and its request goes to the director too |
| 3 | store@ | **Stock** | The impellers show 50 of 60 set aside for production; the free 10 are all that can be issued |
| 4 | store@ | **Material requests** → MO-1 → **Issue for production** | Everything set aside is issued; what is short stays on the request until it arrives, and is set aside for MO-1 by itself when it does (the store gets a notice), then issue it |

## Returns, goods above an order and a reversal (block 9)

1. store@: **Goods receipt** → **Receive goods** on an order whose item allows a little over: enter two more than ordered. The receipt says "2 above the order held in quarantine; the buyer decides"; **Quality hold and returns** shows the excess hold.
2. buyer@: **Dashboard → My work** has "2 NOS of ... arrived above PO-... on GRN-..." with **Accept by revision** and **Return**. Accept it with a reason: the proposal waits for the purchase manager (never the buyer), and once approved the order shows version 2 at the higher quantity, the goods are usable, and the supplier has the new version by mail. Or return it: the store dispatches the draft and the supplier is mailed the return challan.
3. quality@: reject a few units in an inspection, or store@: **Hold** some usable stock as blocked. store@: **Quality hold and returns** → select the hold → **Return to supplier** under Action, a quantity and a reason → **Apply quality action** (that makes the draft) → open it, challan and vehicle → **Dispatch return**. The stock leaves, the hold closes, and the buyer decides **Replace** or **No replacement** in **My work**. No replacement with an invoice already booked raises a **recovery claim**, listed under **Invoices** for AP.
4. store@: open a receipt posted in the last three working days → **Reverse** with a reason: the whole receipt goes back, the line and budget follow, and the order returns to sent or acknowledged. After the window the button asks the purchase manager, who approves it on Approvals. A receipt already invoiced or whose goods were issued is refused.
5. store@: **Receive without order** → reject a receipt → the return form (challan and vehicle) → **Mark returned**: one return document, one mail to the supplier. On **Quality hold and returns** select a blocked hold → **Scrap blocked stock** with a reason for what cannot go back.

## Held stock, safety stock and late supply (block 2)
On a plain `python -m p2p.cli demo reset apex` (the dataset's own stock, not `--with-order`), after the store check of the section above. The scenarios and their expected figures are in `data/datasets/apex-v1/truth/stock_scenarios.json`.

| # | Who | Where and what | You should see |
|---|---|---|---|
| 1 | store@ | **Stock**, row Mechanical seal | "20 in quarantine" (the Gujarat lot waiting for the seal face check); bearings "8 blocked" (rust). Neither is ever set aside |
| 2 | store@ | Seals → the **Held and quarantine** tab → **Release** 14 to usable, 6 to blocked, "Seal face check passed; six with a cut lip" | 74 usable, 6 blocked. MO-2 gets the 14 at once: its request is cut 90 -> 76 seals (₹2,08,370) |
| 3 | store@ | V-belt → the row's **Actions** → **Issue** 3 ("Lathe 2 main drive") | "Only 2 is free; 2 is safety stock". **Ask to use safety stock** → "Sent to Vikram Joshi"; planthead@ approves on My work and the 3 are issued (1 left, below safety) |
| 4 | planthead@, buyer@ | On a fresh reset and store check: approve MO-1's request, `python -m p2p.cli source apex`, then the castings order → **Record the supplier's confirmation**, promised 8 Dec | MO-1's castings: "at risk 50", "50 on PO-..., promised 8 Dec (late)"; nothing bought again. buyer@ has "Supply promised too late" on **Exceptions**, due 26 Nov (24 Nov is a holiday), escalating to Sanjay Rao |
| 5 | store@ | The castings row's **Actions** → **Count**: 20 | The 20 go to MO-1 (stock beats a late order): at risk 30, and the case says 30 |

## Demand changes from the ERP

On a fresh reset, after the store check above. The files are in `data/datasets/apex-v1/changes/` (load them on **Demand from ERP**, or **Material requests → Load from the ERP**, one kind at a time, headers first, or `python -m p2p.cli import demand apex data/datasets/apex-v1/changes/A1-cut`).

| # | Who | Where and what | You should see |
|---|---|---|---|
| 1 | store@ | A1: **Production orders** `A1-cut/production_order.csv`, then **Production order components** `A1-cut/production_order_line.csv` (Sahyadri moved 40 of the 0.5 HP pumps to February: MO-2 to 60) | "Changed: 10" with each line: MO-2's request (with the director, not yet with the buyer) is cut first (bearings 200 -> 120 and so on, ₹1,24,380 left); the 40 seals and 6 L of paint MO-2 no longer needs go at once to the MRP plan, whose request is cut by as much (₹3,64,990). MO-2's card says "Changed on ...: 100 -> 60". No case |
| 2 | planthead@, then buyer@ | On another fresh reset: approve MO-1's request (₹72,930), then `python -m p2p.cli source apex` | MO-1's castings go on the contract order, the rest to quotation |
| 3 | store@ | A2: **Production orders** `A2-cancel/production_order.csv` (SO-1001 cancelled: MO-1 `cancelled`) | MO-1's material request is cancelled; its stock goes to MO-2 and the MRP plan (their requests cut). The buyer has a case per order or RFQ holding the castings 50, bearings 60, wire 40 kg and cartons 30 |
| 4 | buyer@ | **Exceptions** → kind **Demand changes to act on** | One row per document, owner "Buyer: Neha Kulkarni", due in two working days, with the amount; **Close** → "Order reduced" closes it. ap@ cannot close it |

Brightwave (`demo reset brightwave` now loads the joiner plan: two material requests, ADM and ENG, on 1 December) has B1-B4 in `brightwave-v1/changes/`: one admin offer withdrawn, the engineering intake on hold (after approval and sourcing: cases for Arjun Reddy), a fifth developer, admin joiners moved to 30 November.

## Services and goods with no order (Brightwave)

On `python -m p2p.cli demo reset brightwave` (logins `@brightwave.example`, same password). Brightwave buys services (housekeeping, guards, AC maintenance on a service contract with Clean and Secure; software and cloud) and laptops, which are serialised. Eval E43 checks the same rules through the API on Brightwave's history; eval E46 walks the whole flow in a browser (`evals/results/journeys/brightwave.md`): employee@ asks for a laptop, five headsets and the housekeeping of the engineering floor; depthead@, ithead@ and cfo@ approve (the last step by the emailed link); the laptop and housekeeping go on their contracts, the headsets to two quotes; cfo@ approves the housekeeping order (above ₹1,00,000 with GST); buyer@ sends every order (Brightwave has no touchless orders); the laptop supplier accepts by its link; facilities@ receives the laptop with its serial; the housekeeping invoice waits until employee@ (who asked for it) confirms the service; finance@ plans the run, cfo@ approves it, the bank statement pays and closes everything.

| # | Who | Where and what | You should see |
|---|---|---|---|
| 1 | facilities@ | **Requests** → **New request** → **Housekeeping**, 1 → submit; once it is approved the order goes to Clean and Secure on the contract | The order for the month, sent |
| 2 | ap@ | **Enter an invoice** for the housekeeping order before anyone confirms it | **Blocked**: "Service not confirmed" |
| 3 | facilities@ | **Confirm services** → the housekeeping line → percent 100 → **Confirm** (or the link in the end-of-period email: `python -m p2p.cli confirm-services brightwave`) | The confirmation is listed; the blocked invoice is matched again and approved. 100.01% is refused |
| 4 | facilities@ | **Receive without order** → two laptops (LP-01) that came against a phone call, with their two serial numbers → **Record and ask the purchase manager** | Waiting; stock unchanged |
| 5 | ithead@, then buyer@ | ithead@: **Receive without order** → **Approve**. buyer@: **Raise the order** at ₹62,000 a laptop, then send it | An order for ₹1,24,000 plus GST, linked to the receipt |
| 6 | facilities@ | **Post the receipt** | Two laptops in stock with their serials; the same serial again is refused |

## Two plants, prospects, market prices and tolerance versions (block 0b)

The data holds what these show; the screens come with the backend of block 0b.

- **Sanand cartons with a prospect.** Apex has a second plant, Plant 2 at Sanand (Gujarat, region GJ), starting in January 2027 with no history. Western Packaging (SUP-004) is approved for cartons in Maharashtra only and the casting contract CNT-0001 is priced for Maharashtra, so a Sanand request for cartons finds no approved supplier and a Sanand request for RM-01 goes to quotation. Sabarmati Corrugators (SUP-008, Ahmedabad) is a prospect the buyer registered on 2 Nov 2026: it can quote, but its quote counts only after someone other than the buyer checks its identity, and no order is made until it is activated. Chakan Enamel Wires (SUP-009) is a prospect flagged for review: same phone and address as Pune Copper (SUP-005). Shivneri Foundry Works (SUP-007) is blocked since 15 Jun 2026.
- **The October copper benchmark to verify.** The copper wire reference rate for October 2026 (897.00 a kg, entered 2 Nov) is unverified, so on 20 Nov the latest counting benchmark is September's, 51 days old and stale at 45 days: the item shows no market evidence until purchasemanager@ verifies October. The RM-01 price list (628.00 in October) is 3.38% under the contract's 650.00: below the 5% threshold, no review. A Gujarat price (600.00) never counts for the Maharashtra contract.
- **The LP-01 5% boundary (Brightwave).** The laptop channel price fell to 58,900.00 on 31 Oct 2026, exactly 5.0000% under CNT-0001's 62,000.00: not above the threshold, so no review opens.
- **Hyderabad housekeeping (Brightwave).** The new Hyderabad office (region TS) opens in January 2027. Clean and Secure (SUP-005) and its contract CNT-0002 cover Karnataka only, so housekeeping for Hyderabad never uses CNT-0002; Deccan Facility Management (SUP-006) is the prospect registered to quote for it.
- **Tolerance versions (Apex).** Version 2 from 1 Jul 2026 removed the quantity tolerance and cut the rupee tolerance to 300.00; the price must be within both the percentage and the rupee limit (D-17, DF-12). Bearings invoiced 3% over what was accepted pass in June (version 1) and are blocked in August (version 2); a line 1.5% to 1.9% over, Rs 301 to 499 on the line, passes in March (inside version 1's 500.00) and is blocked in August (over version 2's 300.00). Two invoices carry a planted GST problem: one bills a 5% item at 18%, one charges CGST five rupees above the order's split; each is blocked, cancelled and followed by a corrected invoice.

## Go-live (block 0d)

`python -m p2p.cli demo reset apex --state setup` makes the company and leaves it in setup (a plain reset ends live).

1. admin@ **Company setup** → **Go-live**: state setup, readiness with no blocker; warnings for the bank accounts verified by a file.
2. Make some test data in setup (a request, an order). Then, as the platform team: `python -m p2p.cli company cutover apex --reason "go-live rehearsal" --operator "Your name"`. The setup database is kept as `..._apex__setup_<time>` (`company archives apex`); the test documents are gone from the company, numbers start again.
3. store@ cannot sign in now ("Sign-in opens at go-live ..."); finance@ can. As finance@, on the Go-live tab, load the files of `data/datasets/apex-v1/cutover/` (dry run, then load): 31 orders, 45 receipts, 44 invoices (Rs 6,05,557; PI-2627-000247 blocked as in the old system), the advance on PO-CKN-2627-00202 and the control totals, all ok. `cutover-bad/` shows every refusal with its reason.
4. admin@ chooses **Go live** and enters a reason. Readiness and cutover checks must pass. Once live, everyone can sign in, jobs run, and finance2@ can prepare the first payment run for the cutover invoices.

## Budget and forward buying (block 3)

After `demo reset apex` and the store check (A0), on 23 Nov 2026:

1. **Budget.** As Anil Mehta (finance), open the MRP request: account 1410 of department PRD at PLT-CKN, Apr to Nov 2026,
   Rs 1,16,00,000 in all; Rs 2,76,780 held by requests, Rs 0 by orders, Rs 0 spent; this request asks for Rs 3,64,090,
   5.52% used. Approve MO-1, buy the wire directly from SUP-005 at Rs 880 (the purchase manager agrees), make the orders:
   MO-2's check now shows Rs 69,980 held by orders (the order prices, not the estimates). Receive the 40 kg of wire:
   Rs 35,200 is spent in November at once (D-10). Pay its invoice later: only the Rs 500 freight is added.
2. **Months.** The control tower's budgets panel shows the months: April to October locked, November open. On 7 Dec
   finance locks November with a reason; a payment for a November invoice is then booked in December. An adjustment is
   sent for another finance person to approve. From 1 April 2027 finance closes FY 2026-27: Rs 6,52,120 of open requests
   is carried into the new year.
3. **Forward buying.** As Neha Kulkarni (buyer), enter the Pune wire bulletin at Rs 828 a kg (16 Nov); Sanjay Rao
   verifies it. The MRP request shows "Buy more now while the price is low": 746 kg more for February to April, net saving
   Rs 44,982.36, with the evidence. The buyer accepts ("Copper dip; Q4 plan firm"); Sanjay Rao approves the extra
   quantity, and a new planning request for 746 kg goes to the director for approval with its own budget check (11.44%
   used). Command line: `python -m p2p.cli forward-buy apex --item RM-08 --dry-run`.

## Strategic sourcing (block 5)

After `demo reset apex`, on Mon 23 Nov 2026 (scenario P1, AT-02; the figures are in `truth/truth_period_sourcing.csv`):

1. **Period RFQ.** As Neha Kulkarni (buyer), **Quotations** → **New period request**: Plant, Chakan, 1 Jan to 31 Mar 2027,
   copper winding wire. **Suggest** gives 753 kg (3,009.5 kg bought in the last 12 months, 752.375 for 3 months; 216 kg
   of open requirements); type 900. SUP-003, SUP-005 and SUP-001 are asked (three quotes above Rs 2,00,000). Nothing goes
   out until she ticks it and clicks **Confirm and send selected** (D42): the mail says the period and that the quantity
   is an estimate, not a commitment.
2. **Award.** Enter the quotes (SUP-005 Rs 880, SUP-003 Rs 895, SUP-001 Rs 910, valid to 31 Dec 2026) and **Propose
   award** to SUP-005: Rs 7,92,000 before GST, Rs 9,34,560 with it, so the director (PO-03) decides; no order, no budget.
   As Meera Iyer (director), **Approve the award**: one award letter with draft contract CNT-0002 (ceiling Rs 7,92,000, NET45,
   Rs 880 a kg at Chakan) and two regret notes with no prices. Approving on 1 Jan 2027 instead says the award is stale.
3. **Contract.** Open the award letter's link (Mailpit), **Email me a code**, accept. The director cannot activate it
   (she approved the award), nor the buyer; Sanjay Rao (purchase manager) activates it.
4. **Use.** On 4 Jan 2027 a request for 120 kg is bought on CNT-0002 at Rs 880: the order is Rs 1,24,608 with GST for the
   purchase manager, and the contract has Rs 6,86,400 left. Brightwave (B1): only two IT suppliers, so the award needs a
   reason and the purchase agreement before the CFO decides; CNT-0003 is activated by the IT head.

## Quotes and supplier selection (block 6)

Business date Mon 23 Nov 2026. production@ asks for 500 kg of copper winding wire (RM-08) at Chakan, need-by 21 Dec; it is approved and goes to quotation with Shree Wires, Pune Copper and Deccan Castings. buyer@ confirms the send (the RFQ shows **Why these suppliers**).

1. **Negotiation brief.** buyer@ enters Pune Copper 960.00, Shree Wires 975.00 and Deccan Castings 990.00. The RFQ shows **Why this ranking** and a **Negotiation brief**: Pune Copper is lowest at 960.00, above the last price paid, 905.91 on PO-CKN-2627-00199 of 05 Oct 2026 (5.63% gap); ask for 905.91: 27,045.00 less on 500 kg. After purchasemanager@ verifies the October copper benchmark (897.00), the brief adds the market and the target becomes 897.00 (31,500.00 less). A revised 900.00 from Pune Copper withdraws the brief.
2. **Closed short.** On an RFQ where only one supplier quotes by the closing date, the next morning's job gives the buyer a case "closed with 1 of 3 quotes wanted"; **Move the closing date** (on the RFQ's **Suppliers and letter** tab) completes it and tells the suppliers.
3. **Path A or B.** With a verified RM-01 benchmark of 600.00 (Maharashtra), a request for 600 castings at Chakan needed in January waits for the buyer: CNT-0001's 650.00 is 7.69% above the market, 30,000.00 on 600. **Ask for quotes (B)** prepares an RFQ; **Buy on the contract (A)** with a reason makes an order that waits for the purchase manager.

## Purchase order versions (block 7)

Business date Mon 23 Nov 2026. Figures: `truth/truth_po_versions.csv`.

1. **Acknowledgement of a version.** An award of 120 kg of copper wire to Pune Copper at 905.00 makes an order of 1,28,148.00 (CGST and SGST 9,774.00 each) that purchasemanager@ approves; buyer@ sends it and the supplier accepts from its link. buyer@ cuts it to 100 kg: version 2 (1,06,790.00) keeps the approval, the supplier gets version 2's document and a new link, and the order shows "Version 2 not yet acknowledged". The first link now says the order changed. **Versions** → **Compare** 1 with 2 shows the quantity, the taxable value, the tax and the total.
2. **A new delivery place (Brightwave).** Two laptops on CNT-0001 for Bengaluru (1,46,320.00 with CGST and SGST), approved by the CFO and acknowledged; buyer@ moves the delivery to Hyderabad: IGST 22,320.00, our Telangana GSTIN, and the order goes back to the CFO.
3. **The contract price version.** An order of 200 castings at 650.00 on CNT-0001 version 1 keeps that price when version 2 (672.00 from 1 Jan 2027) is activated. On 4 Jan 2027 **Use the contract price in force** makes version 2 of the order at 672.00 (1,58,592.00), approved again because the price went up.
4. **A minor change.** Changing the delivery terms of a touchless order to ex works keeps the rule's approval, but the order is no longer touchless; its note says who changed it.

## Start with cases in flight

`python -m p2p.cli demo populate apex --reset` (about 20 seconds, local database only) makes the company and then does what the people would do, through the real API, so every figure, email, notification and audit row is real:

| Where to look | What is there |
|---|---|
| buyer@ **Requests** → **Check stock levels** | Two spares used up with nothing on the way (lathe inserts, hydraulic oil) |
| buyer@ My work | The V-belt quotation request waiting to be sent; the capacitor quotation request with three quotes, not yet awarded |
| production@ **Requests** | A draft (bearings) to submit |
| planthead@ / director@ My work | Winding wire (₹18,400) for the plant head; motor bodies (₹1,30,000) for the director; the payment run for the director |
| purchasemanager@ My work | The copper wire order from an award; the blocked invoice to release |
| later stages | An order approved and waiting to be sent, one acknowledged at version 2 (its delivery terms changed to ex works: on the order, **Versions** → **Compare** version 1 with version 2), one part received (store@), one received and waiting for an invoice (ap@), an invoice not due yet, a run with its bank file made, and one case paid and closed |

It refuses a company that already has requests. To go back to the empty company (what E34 and the journey above expect), run `demo reset apex` again.

## Check that it still works

`python evals/run.py --only E34` runs the journey in a real browser, then follows each role's guide, then opens every screen of every role at laptop and phone width (about three minutes). `python evals/run.py --only E33` does the money side through the API against the dataset's own files. `tests/test_demo_company.py` and `tests/test_demo_populate.py` check the company and the cases in flight.

**State on 28 November 2026.** Every bold label in this script was compared with the text of the current screens and the
guides, and the menus of every Apex and Veridian login were read in the running app. No step was clicked through (the
live app was read only), so the figures in the tables are those of an earlier reset. The recorded runs of E34 and E46
fail on the integrated build of that date and are not verified on the current head: re-run them before presenting.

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
| One requisition approved by the CFO | planner, CFO | `REQ-BLR-2627-00002` | ₹6,36,239.72, the sum of its lines at the estimate |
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
| Plant head | a pest-control request, ₹18,000 | `REQ-BLR-2627-00003` |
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
payment run showing **Settled by the bank**. The bank statement is a separate step: recording the UTR alone leaves
the payment open.

The browser run exercised the sugar request through dispatch, and confirmed that the populated downstream records
are visible to the named roles. The API-driven populate tests verify the downstream writes; opening those records in
the browser does not constitute replaying the transaction actions.

For a focused, role-separated browser walkthrough of packaging RFQ, sugar receipt and COA, co-pack confirmation, typed
invoice and payment, see [`handoff/veridian-downstream-walkthrough.md`](../handoff/veridian-downstream-walkthrough.md).
