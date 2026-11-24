# Evals report

Run on 2026-11-25 01:50; AI evals used a scripted model.

| ID | What it checks | Result | Seconds | Key figures |
|---|---|---|---|---|
| E201 | An ERP sync loads exactly the dataset's files, and a second sync adds nothing | **PASS** | 29.3 | items 18; bom lines 22; stock rows 13; open orders 2 |
| E202 | Quarantine and blocked bearings never cover a need: RM-06 plans 352.6, not 327.6 | **PASS** | 32.6 | gross 392.6000; usable 60.0000; quarantine 20.0000; blocked 5.0000 |
| E203 | An MRP release only asks the store: net requirements, nothing reserved, a proposed check | **PASS** | 33.3 | short bought items 13; requirements 13; request lines 13; checks 1 |
| E204 | A confirmed store check raises the draft request at the oracle's price: 451,562.80 | **PASS** | 54.8 | short bought items 13; request REQ-CKN-2627-00002; total 451562.80; contract lines 3 |
| E205 | An approved request's RFQs wait for the buyer, and each supplier's PDF names the request, the supplier and the lines | **PASS** | 61.4 | request REQ-CKN-2627-00002; rfqs 2; suppliers asked 4; items quoted 10 |
| E206 | The plan-to-RFQ tracker: one row per plan line, seven stages in order, and the person each waiting stage names | **FAIL** | 58.1 | plan rows 2; stages per row 7; planner Prasad Kale; storekeeper Sunil Pawar |
| E207 | Every new table stays in its company: B's own readers see none of A's bills, syncs or MRP runs | **PASS** | 77.8 | company A e207aa6a2fdbe; company B e207b607bcf6b; A rows {'bom': 5, 'bom_line': 22, 'erp_connection': 1, 'erp_sync_run': 1, 'erp_sync_record': 57, 'mrp_run': 1, 'mrp_line': 18}; B rows {'bom': 0, 'bom_line': 0, 'erp_connection': 0, 'erp_sync_run': 0, 'erp_sync_record': 0, 'mrp_run': 0, 'mrp_line': 0} |

**6 of 7 passed.**

## Findings

- **high** (E206): MO-2627-0001: the RFQ stage waits for None, not the buyer Neha Kulkarni who confirms sending
- **high** (E206): MO-2627-0001: the row waits on None, not Neha Kulkarni
- **high** (E206): MO-2627-0002: the RFQ stage waits for None, not the buyer Neha Kulkarni who confirms sending
- **high** (E206): MO-2627-0002: the row waits on None, not Neha Kulkarni
- **medium** (E206): MO-2627-0001: the confirmed check names user:57, not the storekeeper who confirmed it Sunil Pawar
- **medium** (E206): MO-2627-0002: the confirmed check names user:57, not the storekeeper who confirmed it Sunil Pawar
- **medium** (E206): MO-2627-0001: with only the RFQ left the row says stage done (Done) and state waiting, not the RFQ waiting
- **medium** (E206): MO-2627-0002: with only the RFQ left the row says stage done (Done) and state waiting, not the RFQ waiting

## Details

### E201 An ERP sync loads exactly the dataset's files, and a second sync adds nothing

Checks: Stream B (erp/sync): the five files the simulated ERP sends land in item, bom/bom_line, stock_level (as a count), po/po_line (acknowledged) and production_order, one row each; the counts equal the CSVs; a second sync only reports the rows again and no table grows

- items: 18
- bom lines: 22
- stock rows: 13
- open orders: 2
- plan orders: 2
- sync records: 57
- first sync: {'item_master': '0+18', 'bom': '22+0', 'stock': '5+8', 'open_po': '2+0', 'production_plan': '2+0'}
- second sync: {'item_master': '0+18', 'bom': '0+22', 'stock': '13+0', 'open_po': '0+2', 'production_plan': '0+2'}
- note: The plain demo reset already imports the dataset's inputs/ demand, so MO-1 and MO-2 are in production_order before the sync; the eval only requires the ERP's own two orders to be there once each.
- note: An item already in the master data is reported as updated, which is why the first sync's item count is 18 updated, not 18 loaded.

### E202 Quarantine and blocked bearings never cover a need: RM-06 plans 352.6, not 327.6

Checks: ERP -> MRP netting (task 6.4, block 1 spec): usable stock only (quarantine and blocked never cover a need), safety stock added; RM-06 gross 392.6, usable 60, safety 20 -> planned 352.6

- gross: 392.6000
- usable: 60.0000
- quarantine: 20.0000
- blocked: 5.0000
- safety: 20.0000
- planned: 352.6000
- if held counted: 327.6000
- if safety ignored: 332.6000
- note: Arithmetic: gross 392.6 = 50 x 2 x 1.01 (SMA-MOT under PMP-100) + 50 x 1 (SMA-IMP) + 80 x 2 x 1.01 + 80 x 1; net = 392.6 + 20 safety - 60 usable = 352.6.

### E203 An MRP release only asks the store: net requirements, nothing reserved, a proposed check

Checks: ERP -> MRP -> store check: release writes basis='net' requirements and one draft check with status proposed; reserved_qty stays 0 and no stock moves until the storekeeper confirms

- short bought items: 13
- requirements: 13
- request lines: 13
- checks: 1
- check status: proposed
- reserved: 0.0000
- free stock taken: 0.0000
- stock movements added: 0
- note: The 13 short bought items are the answer key's buy lines with a net above zero: CA-01, FA-01, PK-01, RM-01, RM-03, RM-05, RM-06, RM-07, RM-08, RM-09, RM-10, RM-11 and RM-12.

### E204 A confirmed store check raises the draft request at the oracle's price: 451,562.80

Checks: ERP -> MRP -> store check -> draft purchase request: one line per short bought item at the planned quantity, estimated contract price / last price paid / standard price, GST excluded; total equals the oracle

- short bought items: 13
- request: REQ-CKN-2627-00002
- total: 451562.80
- contract lines: 3
- last-paid lines: 2
- standard-price lines: 8
- note: Oracle arithmetic (quantity x GST-free unit price): CA-01 148.9000 x 82.00 = 12209.80 (standard price); FA-01 100.0000 x 46.00 = 4600.00 (standard price); PK-01 50.0000 x 45.00 = 2250.00 (standard price); RM-01 51.3000 x 650.00 = 33345.00 (contract CNT-0001); RM-03 71.9500 x 220.00 = 15829.00 (contract CNT-0001); RM-05 110.0000 x 180.00 = 19800.00 (contract CNT-0001); RM-06 352.6000 x 38.0000 = 13398.80 (last price paid); RM-07 125.0000 x 95.0000 = 11875.00 (last price paid); RM-08 281.3600 x 920.00 = 258851.20 (standard price); RM-09 50.0000 x 85.00 = 4250.00 (standard price); RM-10 80.0000 x 60.00 = 4800.00 (standard price); RM-11 35.0000 x 350.00 = 12250.00 (standard price); RM-12 107.6000 x 540.00 = 58104.00 (standard price); total 451562.80.
- note: RM-01, RM-03 and RM-05 are on CNT-0001 (650.00, 220.00 and 180.00); RM-06's last price paid is 38.00 (PO-CKN-2627-00052) and RM-07's 95.00 (the demo order); the rest have no contract and no earlier order here, so their standard price is used.

### E205 An approved request's RFQs wait for the buyer, and each supplier's PDF names the request, the supplier and the lines

Checks: ERP -> MRP -> request -> approval -> sourcing (D37, D42): RFQs in draft waiting for the buyer; each supplier's document carries the RFQ number, the supplier's name and GSTIN, every item code and the reply-by date

- request: REQ-CKN-2627-00002
- rfqs: 2
- suppliers asked: 4
- items quoted: 10
- contract items not quoted: ['RM-01', 'RM-03', 'RM-05']
- note: The two RFQs are the RAW and PKG categories: the two groups the short lines fall into. RM-01, RM-03 and RM-05 are on CNT-0001 and are therefore not in either RFQ.

### E206 The plan-to-RFQ tracker: one row per plan line, seven stages in order, and the person each waiting stage names

Checks: Plan-to-RFQ tracker: one row per open plan line; the stages ERP sync, MRP run, store check, shortages, purchase request, approval and RFQ in that order, each with its state and record; the waiting stage names the person who acts next

- plan rows: 2
- stages per row: 7
- planner: Prasad Kale
- storekeeper: Sunil Pawar
- request owner: Rahul Deshmukh
- approver: Meera Iyer
- rfq buyer: Neha Kulkarni
- note: The RFQ stage's person is the buyer the RFQ names (the category's buyer); the screen shows this stage on the Quotations screen, where the buyer confirms the send (D42).

### E207 Every new table stays in its company: B's own readers see none of A's bills, syncs or MRP runs

Checks: Rule 6 (tenant safety), new tables bom, bom_line, erp_connection, erp_sync_run, erp_sync_record, mrp_run, mrp_line: one database per company; the app's readers on company B return none of company A's rows

- company A: e207aa6a2fdbe
- company B: e207b607bcf6b
- A rows: {'bom': 5, 'bom_line': 22, 'erp_connection': 1, 'erp_sync_run': 1, 'erp_sync_record': 57, 'mrp_run': 1, 'mrp_line': 18}
- B rows: {'bom': 0, 'bom_line': 0, 'erp_connection': 0, 'erp_sync_run': 0, 'erp_sync_record': 0, 'mrp_run': 0, 'mrp_line': 0}
- A run: MRP-2627-0001
- A sync run: 1
- note: Company A is the evals' own build of the dataset (`lib.build_world`) plus the real sync and MRP services; company B is the same build without either, so every new table is empty there by construction as well as by the readers.
