# Narmada Switchgear Private Limited

Narmada builds LT distribution panels, motor control centres, APFC panels and busbar trunking. Vadodara fabricates enclosures and busbars and assembles panels. Hosur wires and assembles regional orders. Head office is in Vadodara. The people, customers, suppliers, accounts and transactions are synthetic and independent of the standard platform demos. Prices are in INR. The exercise starts on 2 December 2026.

Pick CSV or XLSX when both are provided. Each pair holds the same rows. CSV is the primary copy for the examples.

Build and validate the pack offline from the repository root with `python datagen/catalog/narmada/pack.py`. It writes the folder and ZIP under `data/datasets/`.

## Onboarding Narmada as a new client (start here)

This is how a new client gets the platform: the platform team sets up the company with its people, roles and rules; the client's administrator loads everything else through the screens, goes live, and the team starts working.

**Step 1 — Platform team (done for the test site).** Narmada exists in **Setup**, with its 3 locations, 8 departments and cost centres, GST registrations, bank account, approval and buying rules, budgets, number series and the 15 logins below. It has **no items, suppliers, contracts, BOMs or stock**: those are the client's to load. Sign in with the development password; logins end in `@narmadaswitchgear.example`.

**Step 2 — Administrator (`farah`) loads the masters** in **Company onboarding → Upload master data**. To load one file at a time, choose **Upload one file**, pick the table, check the file and then load it. Confirm the column matches if the screen asks.

| Order | File in `01-masters/` | Table on screen | You should see |
|---|---|---|---|
| 1 | `master/item` | Items | 63 items: raw materials, bought-out parts, sub-assemblies, finished panels |
| 2 | `master/item_location`, `master/item_substitute` | Item planning by location and alternates | 126 item–plant planning rows |
| 3 | `master/supplier` and the `supplier_*` files (address, contact, bank account, category, document, status history) | Suppliers and their details | 15 draft suppliers with documents and bank accounts to verify |
| 4 | `master/contract`, `master/price_record`, `master/item_standard_price` | Contracts, price lists and standard prices | 2 draft rate contracts with ceilings and 63 opening standard prices |
| 5 | `erp/bom` | Bills of materials | 72 lines under 14 parents; open **Integrations → Bills of Material** and follow `NSW-LTDB → SEC-IN → ASM-BUS → SUB-JOINT → CU-FLAT` (five levels) |
| 6 | `02-stock/master/stock_opening` | Opening stock | 94 balances across Vadodara and Hosur |

Chandrika checks supplier identities and documents in **Supplier checks**. Finance verifies the bank accounts against proof. Harmeet activates suppliers that pass the checks, then reviews and activates the draft contracts in **Supplier Management → Contracts**. Later standard price versions go through approval in **Standard prices**.

**Step 3 — Cutover and go-live.** In **Company onboarding → Go live**, clear the setup blockers and select **Request cutover**. The platform team confirms the timing, archives the setup workspace and starts cutover. Keep checking readiness and prepare any open orders, receipts and invoices while you wait. The cutover loader checks and loads those files during cutover. Once the checks pass, the company administrator selects **Go live**. The platform team can also load the optional stock movement history in `02-stock/history/` before go-live.

**Step 4 — Daily work.** Planner `irfan` loads ERP demand under **Demand Imports**. Stores also has access. During setup the same screen can check files. For production orders after go-live, open **Material Planning → MRP**, choose **Run MRP**, pick a place or an order, and then release shortages. The background planning job handles other demand. Follow the buying routes, receipts, invoices and payments in the sections below, and try `05-column-variants/` and `06-checks/` on the same upload screens.

## Appendix — loading everything by command (platform team)

Run the PowerShell commands from the repository root on a local development installation with its control database migrated. Use the backend Python environment. Set the pack path to the extracted folder. Do not pin the business date when running on 2 December 2026: a pinned date earlier than the files' export time makes the ERP sync reject them as "from the future". Enter the exercise date explicitly where a UI form defaults to the current date.

`demo reset` provisions the logins, approval roles and supplier portal memberships. It drops any existing local tenant named `narmada`, so give this exercise a fresh or disposable Narmada tenant. The staging folder contains only setup files so demand is available to upload separately.

```powershell
$pack = (Resolve-Path '.\data\datasets\upload-pack-narmada-v1').Path
$catalog = '.\datagen\catalog\narmada'
if (-not (Test-Path "$catalog\company.yaml")) {
    New-Item -ItemType Directory -Force $catalog | Out-Null
    Copy-Item "$pack\01-masters\company.yaml" "$catalog\company.yaml"
}
$stage = Join-Path (Get-Location).Path 'data\datasets\narmada-pack-setup'
New-Item -ItemType Directory -Force "$stage\master", "$stage\history" | Out-Null
Copy-Item "$pack\01-masters\master\*.csv" "$stage\master"
Copy-Item "$pack\02-stock\master\stock_opening.csv" "$stage\master"
Copy-Item "$pack\02-stock\history\*.csv" "$stage\history"
Set-Location backend
python -m p2p.cli demo reset narmada --dataset "$stage"
python -m p2p.cli company state narmada
python -m p2p.cli erp connect narmada --kind simulated --dataset "$pack\01-masters" --name "Narmada Production ERP"
python -m p2p.cli erp sync narmada --entity store_locations --entity item_supplier_sources --entity bom
```

The reset loads masters and stock, then takes the local demo live. Sign in using the local `.dev-credentials` file from the reset or switch users in the development super admin. Every staff login below ends in `@narmadaswitchgear.example`.

| Work | Login |
|---|---|
| Fabrication and assembly requesters | `aditi`, `naveen` |
| Plant approval | `bhavesh` in Vadodara, `uma` in Hosur |
| Planning, buyer, purchase manager | `irfan`, `manasi`, `harmeet` |
| Stores and inspection | `hiral` or `suresh` in Stores, `keerthana` in Inspection |
| AP, invoice approval, payment preparation | `lalitha`, `dinesh`, `pranav` |
| Director and administrator | `chandrika`, `farah` |

### 01 and 02 — Masters, stores and inventory

- `01-masters/master/` holds the company, three organisation locations, two tax registrations, eight departments and cost centres, 15 people, rules, 63 items, 15 suppliers, two contracts, price lists, one alternate and monthly budgets. During setup, check and load the client files in **Company onboarding**. After go-live, maintain them in **Integrations → ERP → ERP master data**. **Integrations → Items / Locations / Bills of Material** shows the master records.
- `01-masters/erp/` holds 72 BOM lines under 14 parents, the item supplier sources and two receiving buffer stores. The CLI sync selects those three entity kinds. Expect 171 item–supplier–site links. In **Company onboarding**, choose **Bills of materials** when uploading the BOM. The main stock locations `NSW-VAD` and `NSW-HSR` are the plants' primary stores. The two child buffer stores start empty. Inspect `NSW-LTDB` under **Bills of Material**. Follow `LTDB → SEC-IN → ASM-BUS → SUB-JOINT → CU-FLAT` (codes use the `NSW-` prefix). MCC and APFC also descend five levels. The incoming section, joint stacks, harnesses and terminals serve multiple products. One busbar assembly needs 8 KGS of copper flat directly plus three joint stacks at 2 KGS each, both with 5% scrap. `NSW-AL-ALT` is a recorded alternate for engineering review.
- `01-masters/master/item_location` covers all 63 items at Vadodara and Hosur. Pairs without opening stock have no reorder policy and zero safety stock. `item_standard_price` holds version 1 for all 63 items.
- `02-stock/master/stock_opening` holds 94 item-location opening balances and their costs. `02-stock/history/` holds 96 movements across both plants and twelve months, six lots and two quality holds. In **Inventory → Stock** and **Quality Holds**, Vadodara should show 98 KGS usable copper flat and 24 KGS in quarantine. Hosur should show 122 KGS usable aluminium flat and 13 KGS blocked. Check **Inventory → To reorder** for copper flat and solvent at both plants, aluminium flat at Vadodara and bolt kits at Hosur.
- On a tenant in **Setup**, the manual preview commands from `backend/` are `python -m p2p.cli import masters narmada "$stage" --dry-run` and `python -m p2p.cli import stock narmada "$stage" --dry-run`. Remove `--dry-run` to load them in that order. `import masters` reads opening stock with the rest of the masters. Stock history is a CLI dataset import that locks after go-live. The reset above includes the role setup needed for the walkthrough.

### 03 — Demand and planning

As Planner, open **Demand Imports → Load from the ERP** and select the kind below. From `backend/`, a single file loads with `python -m p2p.cli import demand narmada "$pack\03-demand\inputs\production_order.csv" --kind production_order`. Replace the filename and kind as appropriate, or add `--dry-run` to preview.

| File stem | Kind on screen | Source rows and what appears |
|---|---|---|
| `production_order` | Production orders | 4 headers. LT distribution and APFC at Vadodara, MCC and trunking at Hosur |
| `production_order_line` | Component lines (Production order components) | 90 bought-component lines aggregated from each production BOM |
| `mrp_result` | MRP results | 5 lines. 3 gross at Hosur take shelf cover, 2 net at Vadodara are already short |
| `erp_pr` | ERP requisitions (ERP purchase requisitions) | 5 net lines for the contract, single-source, first buy, repeat buy and RFQ rehearsals |
| `sales_order` | Sales orders | 4 customer orders quoted in the production orders' reason fields |
| `demand_plan` | Demand plan | 4 forecast product lines across January to March, with two products in March |
| `joiner_kit` | Joiner kits | 5 lines for the office laptop/dock kit and the shop-floor electrical safety kit |
| `joiner_plan` | Joiner plan | 3 starting cohorts produce 8 component requirements |

Load **only** `production_order` first to see MRP from the BOMs. Sign in as Irfan and open **Material Planning → MRP → Run MRP**. The dialog defaults to `NSW-VAD` and runs both Vadodara orders together. Open **BOM tree** to expand the assemblies. Compare the quantities before reservations with `03-demand/vadodara-mrp-expected.csv`. Vadodara's plans call for 3 LT panels and 2 APFC panels, with a shortage of five 1600 A ACBs. `NSW-WIRE-15` has gross demand 285.6000 MTR, usable stock 460.0000 MTR and safety stock 30.0000 MTR, so there is no net shortage. Copper flat has gross demand 73.5000 KGS, 98.0000 KGS usable and 25.0000 KGS safety stock. The net is 0.5000 KGS and the minimum lot plans 1.0000 KGS. Gasket is roll stock in MTR and keeps its decimal quantity. Run Hosur separately for the MCC and trunking plans. Use **Release shortages** to exercise the platform's MRP buying path. To follow the ERP-exploded path below, review the run before releasing so the same production demand enters purchasing once.

Load the remaining kinds in one CLI call, or in the table order on screen:

```powershell
python -m p2p.cli import demand narmada "$pack\03-demand"
python -m p2p.cli material check narmada --no-submit
python -m p2p.cli replenish narmada --dry-run
```

Expect four production-order material requests, two ERP MRP groups by plan and location, three joiner department groups and five ERP requisition references. **Material Requests → Stock Checks / Material Shortages** shows cover and purchase drafts. The first panel order `NSMO-2701-01` can reserve 73.4400 MTR of blue wire, while its three ACBs require buying. The early Hosur gross MRP plan can use stock for 31.2000 KGS of aluminium, 56.1600 KGS of galvanised sheet and 9.2700 MTR of gasket. The March forecast requires five `NSW-ACB-1600` and eight `NSW-MCCB-250`. The ERP has scheduled supply for three and five respectively, so it sends two and three as net shortages. The store accepts the ERP's net quantities without taking shelf cover a second time. Three office joiners need laptops, and one on the shelf leaves two to buy. Check the current snapshot if you released MRP, posted stock issues or created replenishment requests earlier.

## Follow the buying routes

Use the drafts traced to the `NSEPR-…` references. These net ERP requisitions create specific shortages. Submit each draft separately from **Purchase Requisitions**. The plant head or director acts through **Approvals** as required by the limit. Use **Purchasing Workbench → Requisitions to Source / RFQs & Quotations**. If sourcing workers are stopped, use `python -m p2p.cli source narmada --request <PR-number>` for the approved request, then `python -m p2p.cli order narmada --request <PR-number>` when ready. Replace the placeholder with the platform's PR number.

| ERP reference | Expected route and action |
|---|---|
| `NSEPR-POWER` | Contract. Order 50 KGS of `NSW-CU-TAPE` at ₹880.00/KGS from `NSV-VANTA` for Vadodara. Keep this PO for the finance walkthrough. |
| `NSEPR-LOCK` | Single source. First have Farah open **Configuration → Buying rules → Single-source items → Add item**. Register `NSW-RELAY-SAFE` with `NSV-SOMA` and reason `Matched to the Narmada interlock design`. Submit the 5 NOS line. |
| `NSEPR-BOLT-A` | First buy by RFQ. Invite `NSV-ANE` and `NSV-SURI` for 10 SET of `NSW-BOLT-M8`. Enter ₹120.00 and ₹124.00 per SET delivered with comparable terms. Compare and award to `NSV-ANE`, then receive all 10 on or before the promised day. |
| `NSEPR-BOLT-B` | Safe reorder after that receipt. Leave this draft alone until the first buy is on record. Submit 8 SET at the same site and unit while the first buy is recent. The route records price, age and on-time evidence. |
| `NSEPR-FDR` | Competitive RFQ for 4 `NSW-MCCB-630` at Hosur. Invite `NSV-AARO`, `NSV-NAV` and `NSV-RASA`. Enter ₹49,200.00, ₹48,750.00 and ₹50,100.00 per unit respectively, all delivered, with comparable dates, validity and terms. Review comparison and recommendation. A Maharashtra supplier shipping to Hosur shows IGST. |

Confirm RFQ send proposals as Manasi, enter the bids and award at the comparison, then submit the PO from **Purchase Orders**. Harmeet or Chandrika approves, then Manasi sends it. Open the acknowledgement in the local mail viewer. Follow the supplier link and enter the one-time code when prompted, then accept with a promised working day. For a service request, order `NSW-COAT-SVC` and have its requester use **Service Confirmations**. The inward freight item models a road carrier without a consignment note.

## 04 — Receipt, invoice, payment and reconciliation

Keep the power contract PO separate. Verify 50 KGS of `NSW-CU-TAPE`, ₹880.00/KGS, `NSV-VANTA`, delivery `NSW-VAD` and immediate payment terms. The exercise uses 2 December 2026 for the finance entries. The bank file is for the local simulation.

1. As Hiral, open **Goods Receipt → Inbound Deliveries** and post 32 KGS against the power PO with challan `VANTA-NSDC-1202-A`. As Keerthana, open **Quality Inspection → Pending Inspections**, accept 30 KGS and reject 2 KGS for `Busbar tape edge deformation`. The PO is partially received with 20 KGS still due.
2. Replace the PO token in `goods_receipt.csv`, and edit `po_line_no` if the line differs from `1`. This is the other 20 KGS already inspected in the ERP on challan `VANTA-NSDC-1202-B`. As Hiral, pick **Goods receipts** under **Material Requests → Demand Imports**. From `backend/` the equivalent preview is `python -m p2p.cli import receipts narmada "$stage\goods_receipt.csv" --dry-run`. Repeat without `--dry-run` to load. One line takes the PO to 50 KGS accepted. An identical replay is unchanged. Local usable stock increased by the 30 KGS accepted by inspection. The ERP carries the stock movement for its 20 KGS.
3. As Lalitha, open **Invoices → Invoices** and book `VANTA-NSW-1202` dated 2 December against the power PO for 30 KGS at ₹930.00/KGS. Enter taxable ₹27,900.00, CGST ₹2,511.00, SGST ₹2,511.00 and total ₹32,922.00. The ₹1,500.00 base difference exceeds tolerance. Harmeet decides the price-variance proposal with a reason, and Dinesh approves the invoice. Leave the other 20 KGS unbilled to see them in **Reconciliation → Received not invoiced**.
4. As Pranav, use **Payments → Due / Runs** to prepare a single-invoice run for 2 December on `CBA-01`. Check the net payable of ₹32,922.00 with zero withholding. As Chandrika, approve the run using the local one-time code when prompted. From the run generate and **Download bank file**. Copy its payment number (`PAY-…`).
5. Substitute the payment number in the bank and supplier statements. Import the CSV from **Payments → Runs → Bank Statement** or **Reconciliation → Bank Lines → Import bank statement** with a role that can import a bank statement. One debit settles ₹32,922.00 and `NSW-UTR-1202X` stays open for ₹587.23. As AP, open **Reconciliation → Supplier Statements → Upload supplier statement**, select `NSV-VANTA` and the 2 December period, then **Import and match**. The invoice and payment should match. Use **Order Trace** to follow the request, PO, both receipts, invoice and payment.

Make each working CSV when its document number is available:

```powershell
$fin = "$pack\04-receiving-and-finance"
$po = Read-Host 'Power contract PO number'
(Get-Content "$fin\goods_receipt.csv" -Raw).Replace('NSW-REPLACE-PO', $po) |
    Set-Content "$stage\goods_receipt.csv" -Encoding utf8
$pay = Read-Host 'Power invoice payment number'
foreach ($kind in 'bank_statement', 'supplier_statement') {
    (Get-Content "$fin\$kind.csv" -Raw).Replace('NSW-REPLACE-PAYMENT', $pay) |
        Set-Content "$stage\$kind.csv" -Encoding utf8
}
```

For XLSX, replace the same tokens in a working copy. The bank importer uses CSV.

## 05 — Client column names

`05-column-variants/` repeats all eight demand kinds, the ERP receipt, all non-empty master tables, the BOM and both statements. Use the same screens and table kinds, and preview where offered. Demand replays keep the same ERP keys. Preview stock opening during Setup. Apply the finance token substitutions to the statement and receipt variants. The stock history files and the two master entities loaded through ERP sync use their canonical headers.

- `production_order` uses **Material**, **Material Description**, **Order Quantity**, **Basic Finish Date** and **Plant**. The known aliases match automatically in the matching build. Material Description is informational. `mrp_result` uses **Storage Location** for the platform stock location.
- `production_order-confirm` uses **Basic Fnish Dte** and includes both **Plant** and **Storage Location**. Select **Basic Fnish Dte → Need by** and **Plant → Location code**. Leave the SAP bin code and description unmapped. Preview it first or clear a saved production-order mapping before comparing suggestions.
- Statement variants use aliases built into the two statement readers. Use the BOM variant in the single-file master import on the matching build. The ERP connector takes the canonical BOM CSV.

## 06 — Expected refusals

Use CSV or XLSX with the indicated kind. Preview each file where offered. Exercise the BOM cycle after loading the good BOM.

| File stem | Kind or screen | Expected result |
|---|---|---|
| `unknown-and-negative` | Production order components, Demand Imports | Two rows left out. Unknown `NSW-NOT-REGISTERED` and quantity must be above zero. |
| `impossible-date` | Production orders, Demand Imports | `2027-02-30` cannot be read as a date. |
| `duplicate-key` | Production orders, Demand Imports | The new key is valid in row 2 and row 3 reports the duplicate. |
| `missing-column` | Production orders, Demand Imports | `qty` is missing. The matching dialog asks for a required column with no suitable field. |
| `bom-cycle` | Bills of material, master import | The load refuses a cycle from `SUB-JOINT` back to `LTDB`. A structural preview can accept headers before graph checks run. |
| `receipt-invalid` | Goods receipts from the ERP, Demand Imports | The impossible date is left out before the order lookup. |
| `supplier-invalid` | Supplier Statements | Document type `transfer instruction` is refused. |
| `bank-invalid` | Bank Statement | The parser reports the unreadable value date. Use a disposable rehearsal for this posting. |

For a demand check use `python -m p2p.cli import demand narmada "$pack\06-checks\duplicate-key.csv" --kind production_order --dry-run`, with the file and kind from the table. For the BOM cycle in CLI, copy `bom-cycle.csv` into a separate simulated dataset's `erp` directory as `bom.csv`, connect that dataset and run `python -m p2p.cli erp sync narmada --entity bom`. Reconnect the original pack folder afterwards.

