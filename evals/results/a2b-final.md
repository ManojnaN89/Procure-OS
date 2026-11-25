# Evals report

Run on 2026-11-25 21:55; AI evals used a scripted model.

| ID | What it checks | Result | Seconds | Key figures |
|---|---|---|---|---|
| E144 | Goods above the order are held, then accepted by the band's approver or returned | **PASS** | 30.1 | room from the dataset's tolerance 204; counted on the line 204.0000; usable / quarantine after the receipt 204.0000 / 3.0000; new line / order total 45540 / 51004.8 |
| E145 | Someone other than the receiver decides the inspection; the category flag counts | **PASS** | 12.5 | room / counted / excess / blocked 510 / 510 / 2 / 3 |
| E146 | A return document takes blocked goods back and the replacement is received normally | **PASS** | 9.9 | after inspection / after replacement (budget) 18620 / 19000 |
| E147 | A return after acceptance raises a recovery claim for exactly what was invoiced beyond what remains | **PASS** | 18.8 | claim (500 invoiced) 20 units, 760 + IGST 136.8 = 896.8; claim (490 invoiced) 10 units, 380 + IGST 68.4 = 448.4; claim raised RCL-CKN-2627-00001 (Decimal('20.0000'), Decimal('760.00'), Decimal('0.00'), Decimal('0.00'), Decimal('136.80'), Decimal('896.80'), 'open') |
| E148 | Reversing a receipt undoes stock, the line, the order and the budget, inside the window | **FAIL** | 20.8 | order D total 18900 |
| E149 | Serials of rejected units are freed for the replacement (DF-31) | **FAIL** | 12.6 | serials after the gate {'BWL-0001': 'received', 'BWL-0002': 'returned'}; BWL-0002 rows by status {'received': 1, 'returned': 1} |
| E150 | ERP receipts load by their keys, skip what was loaded, and never move stock | **PASS** | 8.8 | room 102; first import {'loaded': 2, 'already': 0, 'left_out': [{'row': 4, 'reason': 'order EV-NO-SUCH-ORDER does not exist'}, {'row': 0, 'reason': 'line 1 (Motor body casting 0.5 HP): 50 is more than the 42.0000 that may still be received'}]} |
| E151 | Service reversal, scrap of blocked stock, and the company boundary | **PASS** | 22.6 |  |
| E152 | Bills without an order are allowed only as the rule table configures them | **PASS** | 12.9 | N1 / N2 / B1 / B2 totals 17700 / 88500 / 50000.00 / 50001.01; refusals checked 6 |
| E153 | Authorisation by the cost centre's owner, approval by amount, and nobody decides their own bill | **PASS** | 23.8 | the fee's total 88500; the small bill after authorisation ('approved', 'U07', '125', 'NPO-01', datetime.date(2026, 12, 23)); the fee after approval ('approved', '128', datetime.date(2026, 12, 27), Decimal('88500.00')) |
| E154 | The budget sees bills without an order from authorisation, and a reason approves over it | **PASS** | 19.4 | held at the last bill / budget 330000.00 / 320000.00 |
| E155 | One live invoice per normalised number and per IRN, even when two are entered at once | **FAIL** | 20.1 | keys by the spec's rule {'PIS/2425/0036': 'PIS242536', 'INV-001': 'INV1', 'INV-000': 'INV0'}; parallel pairs run 4 |
| E156 | A possible duplicate bill is asked about within the window, and only bills are asked | **FAIL** | 21.2 | window / the two dates 7 days / 2026-11-30 and 2026-12-01 |
| E157 | GST heads must fit the two states, GSTINs are checked, and notes follow the same rules | **FAIL** | 14.8 | states plant 27, SUP-002 24 |
| E158 | A read invoice waits for AP, keeps the day it arrived, and the gate can never act alone | **PASS** | 35.3 | draft after the upload ('pending', 'qr') |
| E159 | Invoice intake, drafts and bills never cross the company boundary | **PASS** | 26.3 |  |
| E160 | A price passes only within both the percent and the rupees | **PASS** | 9.1 | tolerance in force 2.00% and Rs 500.00; oracle {'exactly 2%': ('within', '44'), 'one paisa over the percent': ('blocked', '44.1'), 'the rupee limit on the line, far over the percent': ('blocked', '500')}; cases checked 3 |
| E161 | GST rate and tax per line are compared with the order | **FAIL** | 11.2 | taxable / CGST / SGST / tolerance 27000 / 675 / 675 / 1.00; cases checked 4 |
| E162 | Invoiced never passes accepted, even with two entries at once; a quantity hold is never released | **PASS** | 11.1 | 1,000 against 400 accepted blocked ['qty_over_received']; parallel pairs run 3 |
| E163 | A quantity hold is matched again by itself when the goods arrive | **PASS** | 10.0 | rematched by the receipt ['PI-2627-000001']; line after the re-match (Decimal('200.0000'), Decimal('190.0000')) |
| E164 | Only the price variance rule's person accepts a price, never finance, the enterer or the receiver | **PASS** | 9.4 | variance on the line 500; the rule's person U08; the proposal {'kind': 'price', 'variance': '500.00', 'approver': 'U08'}; after the acceptance approved variance 500.00 ['price_accepted'] |
| E165 | Every stuck item is one case with an owner, a deadline and a re-check before it closes | **FAIL** | 28.2 | exceptions rows naming the invoice 1; its case {'task_id': 1, 'assignee': None, 'due_at': '2026-11-27T12:30:00+00:00', 'overdue': False, 'level': 0} |
| E166 | Held stock, failed mails and failed jobs are cases; a live job is not claimed twice | **FAIL** | 49.5 | held-stock rows 3; job_failed rows 0 |
| E167 | The invoice agent's causes and fixes follow the new reasons, and nothing it says changes an invoice | **FAIL** | 13.1 | gst diagnosis {'cause': None, 'fix': None}; quantity diagnosis {'cause': None, 'fix': None} |
| E168 | Due dates and pay-by dates on the payment calendar; the MSME deadline and its interest | **FAIL** | 11.8 | Y1 due / pay-by 2026-12-25 / 2026-12-24; the invoice's dates 2026-12-25 / 2026-12-25; MSME due / pay-by 2026-12-17 / 2026-12-17; interest on the day / a day late 0 / 1.76 |
| E169 | Tax at source is proposed by the platform and confirmed by the tax owner | **FAIL** | 13.2 | tax on the second invoice 13.58; tds rows ["('PI-2627-000001', '194Q', Decimal('0.00'), Decimal('0.00'), 'confirmed')", "('PI-2627-000002', '194Q', Decimal('13575.00'), Decimal('13.58'), 'proposed')"]; the second invoice's net 16004.42 |
| E170 | One live run per invoice; a rejected run releases its items; a run only ever shrinks | **PASS** | 12.9 | proposals [(200, '{"run":"PR-2627-0001","status":"proposed","total":"3240.00","left_out":[]}'), (409, '{"detail":"nothing is due: no approved invoice or advance falls in this window"}')]; total before / after 3240.00 / 3240.00 |
| E171 | The run's own approver, with a one-time code, and a payer who differs from the requester | **PASS** | 14.8 | the rule PAY-01 director; run total 1890.00 |
| E172 | Payments are recorded with evidence, settled by the bank, and never given an invented UTR | **FAIL** | 12.6 | after recording payment recorded, invoice approved, budget 0 |
| E173 | A failed or reversed payment reopens its invoices and undoes its settlement | **FAIL** | 9.8 |  |
| E174 | An advance is approved, paid, used by the invoice, and recovered before the order may be cancelled | **FAIL** | 9.5 | advance gross / taxable 11505 / 9750; the request {'gross': '11505.00', 'taxable': '9750.00', 'approver': 'U08'}; tax rows after the advance was paid []; advance used / invoice total 0 / 38350.00 |
| E175 | Credit and debit notes take a second person, net against a run, and never make a negative payment | **FAIL** | 8.7 | invoice / note / net 5310 / 1180 / 4130 |
| E176 | A short-close is the buyer's below the limit, a named person's above it, and stale if goods arrive | **PASS** | 7.5 | SC1 / SC2 value 18480 / 33984; the high-risk answer {'status': 'waiting_approval', 'risk': 'high', 'value': '33984.00', 'approver': 'Sanjay Rao'} |
| E177 | A flagged short-close always needs a person, and an open advance keeps the order from closing | **FAIL** | 7.5 | the balance's value 15340; risk / flags low / []; closure blockers ['not_invoiced'] |
| E178 | An order closes only when supply is complete and its money is settled, and a note reopens it | **FAIL** | 8.0 | blockers before the invoice ['not_invoiced']; the invoice ('approved', 'none', datetime.date(2026, 12, 6)); order / lines after settlement received ['received'] |
| E179 | The GSTR-2B comparison names each difference and holds nothing | **PASS** | 281.0 | history invoices entered 480; month / tolerance 2026-02 / 1.00; outcomes {'differs': 1, 'matched': 2, 'only_2b': 1, 'duplicate': 1, 'only_books': 155, 'gstin_differs': 1} |
| E180 | PPV, contract variance, market gap and saving are kept apart, each with its own reference | **FAIL** | 14.2 | the line's variance 264; measures recorded []; invoice measured PI-2627-000001 |
| E181 | A month close freezes received-not-invoiced and sends late documents to the next open month | **FAIL** | 14.5 | received and not invoiced at 30 Nov 72600; the close {'period': '2026-11', 'grni_total': '72600.00'} |
| E182 | Every accounting voucher balances, to the right ledger, and a document is in one final export | **FAIL** | 8.1 | vouchers / rows 0 / 0; payable / taxable / IGST / TDS 0 / 9500.00 / 1710.00 / 0.00 |
| E183 | Statement periods, bank lines that are not ours, the trace, and the company boundary | **FAIL** | 8.6 | statement rows [(2, 'only_theirs'), (3, 'only_theirs')] |

**19 of 40 passed.**

## Findings

- **high** (E148): the receipt is not reversed
- **high** (E148): the line still counts the reversed goods
- **high** (E148): the order is received, not back to sent
- **high** (E148): usable RM-05 went from 160.0000 to 160.0000; the 100 must come back out
- **high** (E148): the budget still holds 18000.00 for a receipt that was reversed (the +18,000.00 and -18,000.00 must cancel)
- **high** (E148): the reversal wrote no audit row
- **high** (E148): a reversal on 2026-12-11 answered 200: 3 working days from 2026-12-07 end on 2026-12-10 on a Mon-Sat calendar, so this one waits for a proposal
- **high** (E149): a receipt refusal escaped as an unhandled error: ValueError('line 1: name the 1 serial number rejected, from those received') (409 or 422 is due)
- **high** (E149): rejecting a serialised unit without naming its serial answered 500 (422 is due)
- **high** (E155): a credit note with the same number was refused: 422 {"detail":"a note cannot be a bill without an order"}
- **high** (E156): the bill with a reason names PI-2627-000002; the spec expects the earlier bill PI-2627-000001 (23 Nov), not the later 1 Dec one
- **high** (E157): CGST and SGST on a Gujarat supplier's invoice are approved/none//; the spec's head-rule refusal is due
- **high** (E157): IGST within Maharashtra is approved/none//; the spec's head-rule refusal is due
- **high** (E161): 3 tax check(s) differ from the oracle; first: CGST a paisa over: approved with []; `gst_mismatch` is due
- **high** (E165): the row has no case with an owner and a deadline: {'task_id': 1, 'assignee': None, 'assignee_name': None, 'due_at': '2026-11-27T12:30:00+00:00', 'overdue': False, 'level': 0}
- **high** (E166): the held-stock case is open after its hold was decided
- **high** (E166): a job that failed its last attempt is not a case for the administrator
- **high** (E167): the cause is None; the rate differs, so `gst_mismatch` is due
- **high** (E167): the quantity hold is None / None; it waits for the goods
- **high** (E168): pay-by 2026-12-25; the calendar says 2026-12-24
- **high** (E168): the 24 Dec run was refused: 409 {"detail":"nothing is due: no approved invoice or advance falls in this window"}
- **high** (E168): a run dated 2026-12-25 was taken: 200
- **high** (E169): the invoice waiting for its tax is not held back with that reason: 
- **high** (E169): the invoice's tax is 13.58 and its net 16004.42; 13.58 and 16,004.92 are due
- **high** (E169): changing the tax section without a reason raised TdsError('a reason is needed to change the section'), not a 422 refusal
- **high** (E172): the bank line left the payment recorded and the invoice approved
- **high** (E172): settling the payment posted nothing to the budget
- **high** (E173): the invoice is not paid after the bank line settled its payment
- **high** (E174): paying the advance booked no tax row (the base is its taxable part)
- **high** (E174): the invoice took 0 of the advance off; 11505 was paid
- **high** (E174): the advance could not be recovered: 409 {"detail":"a debit note must say which invoice it is for"}
- **high** (E175): the credit note was refused: 422 {"detail":"an invoice needs supplier_code, number, date and lines with qty and unit_price (an invoice line names po_no and po_line_no; a bill line does not)"}
- **high** (E177): a balance below the limit but with a flag is low, not high
- **high** (E177): the advance on the order is not one of the flags: []
- **high** (E177): the closure does not report the open advance: ['not_invoiced']
- **high** (E178): after the bank settled the invoice the order is received with lines ['received']
- **high** (E178): closing the order wrote no audit row
- **high** (E180): booking the invoice recorded no purchase price variance
- **high** (E181): closing December before November answered 422, not 409
- **high** (E181): the late document was booked 2026-11-25 16:24:26.301916+00:00; December is the first open month
- **high** (E182): the payable is 0; 9500.00 less tax at source 0.00 is due (tax has its own ledger)
- **high** (E182): the IGST input is 0; the invoice's is 1710.00
- **high** (E182): the invoice is recorded in 0 final exports; one is due
- **high** (E183): the January invoice inside a February statement is only_theirs, not matched
- **high** (E183): a payment dated outside the statement's period was left as only theirs
- **high** (E183): AP could not explain the difference: 404 {"detail":"line 3 is not on statement 1"}
- **high** (E183): the bank charge was not imported
- **medium** (E174): the refusal does not say to recover the advance: {"detail":"an invoice has been entered against EV-707DD99D: it cannot be cancelled"}

## Details

### E144 Goods above the order are held, then accepted by the band's approver or returned

Checks: Block 9 (3.8, 4.2, C3, DF-31): over-delivery within a receipt is not refused but held in quarantine, a task goes to the buyer, only the person the `po` band names (never a maker) may accept it by revision, and the return path leaves the line untouched

- room from the dataset's tolerance: 204
- counted on the line: 204.0000
- usable / quarantine after the receipt: 204.0000 / 3.0000
- new line / order total: 45540 / 51004.8
- note: mutation it must catch: the excess counted on the order line at once, nothing held
- note: mutation it must catch: the buyer (a maker of the order) approving the acceptance

### E145 Someone other than the receiver decides the inspection; the category flag counts

Checks: Block 9 (3.8, DF-35, OP-3): an item or its category may need inspection; the person who received the goods can never inspect them, nor the order's buyer, approver or requester; the accepted, excess and blocked split follows the room

- room / counted / excess / blocked: 510 / 510 / 2 / 3
- note: mutation it must catch: the person who received the goods may also inspect them
- note: mutation it must catch: the category's inspection flag is ignored (only the item's is read)

### E146 A return document takes blocked goods back and the replacement is received normally

Checks: Block 9 (4.3, D-21): blocked stock leaves only through a return with its challan and mail; a counted acceptance is untouched by it; the buyer decides replace or no replacement; a replacement is an ordinary receipt and inspection

- after inspection / after replacement (budget): 18620 / 19000
- note: mutation it must catch: the returned blocked units are still counted after dispatch
- note: mutation it must catch: a return closes the order line, so the replacement has nowhere to go

### E147 A return after acceptance raises a recovery claim for exactly what was invoiced beyond what remains

Checks: Block 9 (4.3, D-21, OP-10): a counted return with no replacement claims min(returned, invoiced less received) at the order's price and tax heads, names the invoices that counted it, and never claims goods that were not counted

- claim (500 invoiced): 20 units, 760 + IGST 136.8 = 896.8
- claim (490 invoiced): 10 units, 380 + IGST 68.4 = 448.4
- claim raised: RCL-CKN-2627-00001 (Decimal('20.0000'), Decimal('760.00'), Decimal('0.00'), Decimal('0.00'), Decimal('136.80'), Decimal('896.80'), 'open')
- note: mutation it must catch: the claim is raised for the whole returned quantity
- note: mutation it must catch: an inter-state supplier's claim carries CGST and SGST

### E148 Reversing a receipt undoes stock, the line, the order and the budget, inside the window

Checks: Block 9 (3.6, OP-13 to OP-16): the whole receipt is reversed in one transaction with its stock, reservation, line, order, budget and serial effects; the window is working days on the receiving calendar; later it needs a person who did not propose it; a booked invoice refuses it

- order D total: 18900
- note: mutation it must catch: the reversal window counted in calendar days or on Mon-Fri
- note: mutation it must catch: a reversal of goods an invoice already covers

### E149 Serials of rejected units are freed for the replacement (DF-31)

Checks: Block 9 (3.4, DF-31): a serial is unique per item only among received rows; a gate or inspection rejection names the serials it rejects, and a replacement unit with one of those serials is received as a new row

- serials after the gate: {'BWL-0001': 'received', 'BWL-0002': 'returned'}
- BWL-0002 rows by status: {'received': 1, 'returned': 1}
- note: mutation it must catch: a rejected serial still blocks its replacement
- note: mutation it must catch: the rejected unit's serial kept as `received`

### E150 ERP receipts load by their keys, skip what was loaded, and never move stock

Checks: Block 9 (4.5, D-20, OP-17, OP-18): a goods_receipt file loads row by row with the room checked, duplicates skipped, changes reported and not applied, a reverses row undoing its receipt; stock is never moved and the order, order status and budget follow as for any receipt

- room: 102
- first import: {'loaded': 2, 'already': 0, 'left_out': [{'row': 4, 'reason': 'order EV-NO-SUCH-ORDER does not exist'}, {'row': 0, 'reason': 'line 1 (Motor body casting 0.5 HP): 50 is more than the 42.0000 that may still be received'}]}
- note: mutation it must catch: a second import of the same rows loads them again
- note: mutation it must catch: an ERP receipt also moves stock (double count with `import stock`)

### E151 Service reversal, scrap of blocked stock, and the company boundary

Checks: Block 9 (9.6, 9.7.6, OP-12, OP-21): a service entry is reversed by its confirmer or requester and counts nothing afterwards; only blocked stock is scrapped, with its value in the log; every new list and endpoint is scoped to its own company and the Quality role holds its own permissions

- note: mutation it must catch: scrap posted against usable stock
- note: mutation it must catch: another company's receipt or claim read from this one

### E152 Bills without an order are allowed only as the rule table configures them

Checks: Block 10 (9a.1, D-14, 10.1): an enabled non_po_rule per category with a maximum total and a named supporting document; refusals for the category, the supplier's status and approval, the GL, the evidence and a line with an order; the limit on the total, equal allowed

- N1 / N2 / B1 / B2 totals: 17700 / 88500 / 50000.00 / 50001.01
- refusals checked: 6
- note: mutation it must catch: the limit compared on the taxable value
- note: mutation it must catch: a stocked category allowed to be billed without an order

### E153 Authorisation by the cost centre's owner, approval by amount, and nobody decides their own bill

Checks: Block 10 (10.2, 10.3, OP-3, OP-4): the authoriser is the cost centre's owner and never the enterer; the chain comes from the non_po_invoice rows by total; the enterer and authoriser never approve; a rejection cancels and frees the number; a bill's due date runs from its authorisation for a small supplier

- the fee's total: 88500
- the small bill after authorisation: ('approved', 'U07', '125', 'NPO-01', datetime.date(2026, 12, 23))
- the fee after approval: ('approved', '128', datetime.date(2026, 12, 27), Decimal('88500.00'))
- note: mutation it must catch: AP authorising the bill it entered
- note: mutation it must catch: the finance manager's step decided by the plant head

### E154 The budget sees bills without an order from authorisation, and a reason approves over it

Checks: Block 10 (10.4, OP-7, D-10): a bill's taxable value is held in `budget_use` from authorisation until payment, the check runs at authorisation and at each approval, and a bill over a blocking budget needs a reason, never a refusal

- held at the last bill / budget: 330000.00 / 320000.00
- note: mutation it must catch: the bill held from entry, not from authorisation
- note: mutation it must catch: a bill never posted to the budget at payment

### E155 One live invoice per normalised number and per IRN, even when two are entered at once

Checks: Block 10 (3.3, FR33, 10.6): the key drops separators and leading zeros and keeps letters; a twin is same supplier, financial year, type, key or the same IRN; a copy is cancelled with its original named; never two live, even racing

- keys by the spec's rule: {'PIS/2425/0036': 'PIS242536', 'INV-001': 'INV1', 'INV-000': 'INV0'}
- parallel pairs run: 4
- note: mutation it must catch: leading zeros kept, so INV-001 and INV-1 are two documents
- note: mutation it must catch: the twin check and the insert without a lock

### E156 A possible duplicate bill is asked about within the window, and only bills are asked

Checks: Block 10 (10.6.5, FR33, OP-9): same supplier, category and total within non_po_duplicate_window_days (both ends included) and another key is a question with a reason, recorded and audited; invoices with an order are never asked

- window / the two dates: 7 days / 2026-11-30 and 2026-12-01
- note: mutation it must catch: the window exclusive at its last day
- note: mutation it must catch: an invoice with an order asked the same question

### E157 GST heads must fit the two states, GSTINs are checked, and notes follow the same rules

Checks: Block 10 (10.7, G1-G3, N-2, N-6): an intra-state supply may only carry CGST and SGST and an inter-state one only IGST; a GSTIN that fails its own check is refused 422; the buyer GSTIN must be the bill's place; notes are checked too

- states: plant 27, SUP-002 24
- note: mutation it must catch: IGST or CGST/SGST accepted whatever the two states
- note: mutation it must catch: a credit note approved with a GSTIN that is not on file

### E158 A read invoice waits for AP, keeps the day it arrived, and the gate can never act alone

Checks: Block 10 (10.8, 10.9, 10.10, D54, OP-12, OP-13): a QR e-invoice is read by code with no model call into a draft; AP confirms and the draft's own received date is kept; the automation gate is locked; drafts are not readable by everyone

- draft after the upload: ('pending', 'qr')
- note: mutation it must catch: the invoice dated the day AP confirmed it
- note: mutation it must catch: a clean reading entered without a person

### E159 Invoice intake, drafts and bills never cross the company boundary

Checks: Block 10 (10.11, T1, P1): drafts need invoice.view or invoice.book; a bill is readable by its authoriser and step approvers only; another company's invoice, supplier and rule are never seen; keys are per company

- note: mutation it must catch: drafts listable by any login of the company
- note: mutation it must catch: another company's non_po_rule used for this company's bill

### E160 A price passes only within both the percent and the rupees

Checks: Block 11 (3.1, DF-12, D-17): per line, diff = unit price less the order price; within only when diff <= price x 2% and diff x qty <= Rs 500.00, both inclusive; every line keeps its variance; the percent-or-rupees rule is gone

- tolerance in force: 2.00% and Rs 500.00
- oracle: {'exactly 2%': ('within', '44'), 'one paisa over the percent': ('blocked', '44.1'), 'the rupee limit on the line, far over the percent': ('blocked', '500')}
- cases checked: 3
- note: mutation it must catch: the percent or the rupees alone lets a line through
- note: mutation it must catch: the percent limit rounded to paise before comparing

### E161 GST rate and tax per line are compared with the order

Checks: Block 11 (3.4, 11.2, OP-4): each line's rate against the order's rate and each of CGST, SGST and IGST within tax_line_abs of the expected amount, inclusive; a wrong tax head is block 10's `tax_head`, one reason not two

- taxable / CGST / SGST / tolerance: 27000 / 675 / 675 / 1.00
- cases checked: 4
- note: mutation it must catch: a rate difference that the amounts hide
- note: mutation it must catch: tax compared on the invoice total only

### E162 Invoiced never passes accepted, even with two entries at once; a quantity hold is never released

Checks: Block 11 (3.3, DF-11, AT-05, AT-07, OP-3): the match locks the order lines and every path that books or receives takes the same lock; a quantity or service hold is refused a release; booked quantity never exceeds accepted, line by line

- 1,000 against 400 accepted: blocked ['qty_over_received']
- parallel pairs run: 3
- note: mutation it must catch: two matches at once both approved without a line lock
- note: mutation it must catch: a quantity hold released by a person

### E163 A quantity hold is matched again by itself when the goods arrive

Checks: Block 11 (3.5, 11.4, OP-6): every path that raises a line's accepted quantity re-matches the invoices blocked on it, oldest received first, names them in its own response, and never approves beyond the accepted quantity

- rematched by the receipt: ['PI-2627-000001']
- line after the re-match: (Decimal('200.0000'), Decimal('190.0000'))
- note: mutation it must catch: no re-match after a receipt
- note: mutation it must catch: a re-match that approves more than was accepted

### E164 Only the price variance rule's person accepts a price, never finance, the enterer or the receiver

Checks: Block 11 (11.5, rule 5, rule 7, C1, OP-2): a price block is a proposal for the person the `price_variance` rule names, who is not a maker of the order, the enterer, the asker or the receiver; the variance and the rule version are kept

- variance on the line: 500
- the rule's person: U08
- the proposal: {'kind': 'price', 'variance': '500.00', 'approver': 'U08'}
- after the acceptance: approved variance 500.00 ['price_accepted']
- note: mutation it must catch: finance accepting a price variance
- note: mutation it must catch: the person who received the goods approving the release

### E165 Every stuck item is one case with an owner, a deadline and a re-check before it closes

Checks: Block 11 (5.1, 5.2, 5.5, OP-9 to OP-12): each exceptions row has one open case (case_key unique), an assignee who may act, a due time from case_due_days working hours; a second sweep writes nothing; recheck refuses while stuck; reassign needs someone who may act; a person never closes an exception case by hand

- exceptions rows naming the invoice: 1
- its case: {'task_id': 1, 'assignee': None, 'due_at': '2026-11-27T12:30:00+00:00', 'overdue': False, 'level': 0}
- note: mutation it must catch: a case completed while its invoice is still blocked
- note: mutation it must catch: a second case opened for the same item

### E166 Held stock, failed mails and failed jobs are cases; a live job is not claimed twice

Checks: Block 11 (11.8, 5.3, 5.4, DF-24, OP-13): each open hold is a held_stock row resolved by the hold's decision; a job that failed its last attempt is one job_failed case for the first Admin, with Run again; a job lock older than five minutes may be taken again, a refreshed one may not

- held-stock rows: 3
- job_failed rows: 0
- note: mutation it must catch: a failed job leaves no case
- note: mutation it must catch: a job with a fresh heartbeat is taken by a second worker
- note: a lock one minute old is within the five minutes that keep a second worker out

### E167 The invoice agent's causes and fixes follow the new reasons, and nothing it says changes an invoice

Checks: Block 11 (11.9, AG03, D54 check 2, OP-15): service_not_confirmed and gst_mismatch are their own causes with their own fixes; the model only explains; diagnosis and the supplier query need invoice.match or invoice.approve; a query is AP's act through the outbox to the order contact

- gst diagnosis: {'cause': None, 'fix': None}
- quantity diagnosis: {'cause': None, 'fix': None}
- note: mutation it must catch: a service hold diagnosed as an arithmetic problem
- note: mutation it must catch: the diagnosis readable by any login of the company

### E168 Due dates and pay-by dates on the payment calendar; the MSME deadline and its interest

Checks: Block 12 (12.8, 12.2.5, DF-30, rule 9): due_date stays the terms' calendar date, pay_by is the last working day on or before it (Mon-Fri, central holidays); a run is dated on a working day; a micro supplier's 45-day agreement decides the deadline and the interest runs from it

- Y1 due / pay-by: 2026-12-25 / 2026-12-24
- the invoice's dates: 2026-12-25 / 2026-12-25
- MSME due / pay-by: 2026-12-17 / 2026-12-17
- interest on the day / a day late: 0 / 1.76
- note: mutation it must catch: the due date used instead of the working day before it
- note: mutation it must catch: interest counted from pay-by instead of the legal due date

### E169 Tax at source is proposed by the platform and confirmed by the tax owner

Checks: Block 12 (2.5, 12.5, D-16, DF-22): one tds_entry per invoice and section with the base, the row in force, the rate by payee, the year's cumulative plus the cutover figure; a zero under the section's own rule needs nobody; an invoice with a proposed row is not payable until the tax owner confirms it

- tax on the second invoice: 13.58
- tds rows: ["('PI-2627-000001', '194Q', Decimal('0.00'), Decimal('0.00'), 'confirmed')", "('PI-2627-000002', '194Q', Decimal('13575.00'), Decimal('13.58'), 'proposed')"]
- the second invoice's net: 16004.42
- note: mutation it must catch: tax charged when the year is exactly at the threshold
- note: mutation it must catch: a service or mixed invoice given no tax at all

### E170 One live run per invoice; a rejected run releases its items; a run only ever shrinks

Checks: Block 12 (2.2, 12.2, DF-05, OP-23): propose takes a lock and only what is free; a rejected, withdrawn or expired run is cancelled with its payments, its invoices' in_run cleared and its advances due again; a blocked item is taken out at approval with its reason and the total falls

- proposals: [(200, '{"run":"PR-2627-0001","status":"proposed","total":"3240.00","left_out":[]}'), (409, '{"detail":"nothing is due: no approved invoice or advance falls in this window"}')]
- total before / after: 3240.00 / 3240.00
- note: mutation it must catch: two proposals taking the same invoice
- note: mutation it must catch: a rejected run keeping its invoices out of every later run

### E171 The run's own approver, with a one-time code, and a payer who differs from the requester

Checks: Block 12 (2.7, 12.1, OP-1, OP-2, OP-17): PAY-01 names the director; only that person or a deputy decides, each step with a one-time code from the mail; the approvals card refuses a run; a step person who asked for an invoice is left out with a task, never allowed to pay it

- the rule: PAY-01 director
- run total: 1890.00
- note: mutation it must catch: a plant head with payment.approve approving the run
- note: mutation it must catch: the director paying an invoice he asked for

### E172 Payments are recorded with evidence, settled by the bank, and never given an invented UTR

Checks: Block 12 (2.1, 12.3, 12.4, Q18, C2, OP-6): states planned to settled with failed and reversed; record needs evidence and a value date and is not settlement; the bank statement settles per payment; no code path writes a UTR nobody gave

- after recording: payment recorded, invoice approved, budget 0
- note: mutation it must catch: the invoice marked paid when its payment is only recorded
- note: mutation it must catch: a UTR invented for a statement line that has none

### E173 A failed or reversed payment reopens its invoices and undoes its settlement

Checks: Block 12 (12.4.3-12.4.5, Q18, AT-12, OP-7): a credit statement line is only a suggestion; failed puts the invoices back to approved with in_run cleared and a task, and the next run pays again; reversed undoes the settlement's postings

- note: mutation it must catch: a returned payment leaves its invoice paid
- note: mutation it must catch: a credit line applied to a payment with no person's act

### E174 An advance is approved, paid, used by the invoice, and recovered before the order may be cancelled

Checks: Block 12 (2.3, 12.6, D-18, D-23, DF-17, AT-06, OP-12 to OP-14): a request within the terms' percentage, approved by the `advance` rule's person and never its asker; paid in a run; its tax written only when paid; the invoice takes it off; a paid advance refuses the cancel until a debit note recovers it

- advance gross / taxable: 11505 / 9750
- the request: {'gross': '11505.00', 'taxable': '9750.00', 'approver': 'U08'}
- tax rows after the advance was paid: []
- advance used / invoice total: 0 / 38350.00
- note: mutation it must catch: an advance paid without its own approval
- note: mutation it must catch: an order cancelled while its advance is unpaid back
- note: no tax row before the advance is paid, as DF-17 asks

### E175 Credit and debit notes take a second person, net against a run, and never make a negative payment

Checks: Block 12 (2.4, 12.7, DF-21, OP-15): a note enters received and another `invoice.approve` holder approves it; a run nets the supplier's notes oldest first, up to what is still to pay, carrying the rest; a company's notes and runs stay inside it

- invoice / note / net: 5310 / 1180 / 4130
- note: mutation it must catch: the same credit note netted twice
- note: mutation it must catch: a payment written with a negative amount

### E176 A short-close is the buyer's below the limit, a named person's above it, and stale if goods arrive

Checks: Block 13 (R1, 6.6, D-13, DF-26, AT-14, OP-1 to OP-4): value = balance x price plus GST at the line's rate; the `short_close` band decides; low risk runs at once, high risk waits for the named person who is no maker; a changed balance fails the approval and is asked again

- SC1 / SC2 value: 18480 / 33984
- the high-risk answer: {'status': 'waiting_approval', 'risk': 'high', 'value': '33984.00', 'approver': 'Sanjay Rao'}
- note: mutation it must catch: the short-close value compared without GST
- note: mutation it must catch: the approval executed on the old balance

### E177 A flagged short-close always needs a person, and an open advance keeps the order from closing

Checks: Block 13 (R1.2, R1.3, R2.3, SC4, AT-14, OP-2): unmet need, an open advance or goods in transit make a short-close high risk whatever its value; after execution the closure reports `advance_open` until the advance is used or recovered

- the balance's value: 15340
- risk / flags: low / []
- closure blockers: ['not_invoiced']
- note: mutation it must catch: a flagged balance closed at once just because it is small
- note: mutation it must catch: an order closed while an advance is still open

### E178 An order closes only when supply is complete and its money is settled, and a note reopens it

Checks: Block 13 (R2, 6.6, D-12, E-3, OP-5 to OP-7): supply done means every line received or short-closed; money settled means no blocker of the ten; the order and all its live lines close together, once; a note on a closed order reopens it

- blockers before the invoice: ['not_invoiced']
- the invoice: ('approved', 'none', datetime.date(2026, 12, 6))
- order / lines after settlement: received ['received']
- note: mutation it must catch: the order closed on payment while its money is not settled
- note: mutation it must catch: a closed order left closed after a credit note

### E179 The GSTR-2B comparison names each difference and holds nothing

Checks: Block 13 (9b.1, R4, D-19, OP-8 to OP-11): the portal JSON is read with exact decimals; key = supplier GSTIN, type, normalised number, document FY; matched when taxable and each head are within gstr2b_diff_abs and the date is equal; differs, only_2b, only_books, gstin_differs, duplicate named; nothing held, one task

- history invoices entered: 480
- month / tolerance: 2026-02 / 1.00
- outcomes: {'differs': 1, 'matched': 2, 'only_2b': 1, 'duplicate': 1, 'only_books': 155, 'gstin_differs': 1}
- note: mutation it must catch: the JSON read as floats, so a 0.50 difference becomes a mismatch
- note: mutation it must catch: a difference that holds an invoice

### E180 PPV, contract variance, market gap and saving are kept apart, each with its own reference

Checks: Block 13 (13.2, 13.3, R6, D47, DF-29, OP-12 to OP-16): qty x (actual - reference) per measure at its recognition point; the standard version in force and the contract version recorded; five labelled lists, no single sum

- the line's variance: 264
- measures recorded: []
- invoice measured: PI-2627-000001
- note: mutation it must catch: PPV against the standard price of the day, not the version in force
- note: mutation it must catch: a saving measured from the first quote

### E181 A month close freezes received-not-invoiced and sends late documents to the next open month

Checks: Block 13 (R7, 6.5, D-09, OP-17 to OP-19): one action closes the month (ended, in order, never reopened); the month's received-not-invoiced is frozen with its ledger; the export is final; a late document is booked in the next open month and keeps its event month

- received and not invoiced at 30 Nov: 72600
- the close: {'period': '2026-11', 'grni_total': '72600.00'}
- note: mutation it must catch: the GRNI worked out when read, so it changes with later documents
- note: mutation it must catch: a late document altering the closed month's export

### E182 Every accounting voucher balances, to the right ledger, and a document is in one final export

Checks: Block 13 (2.6, R8, OP-20 to OP-22): vouchers from formulas only, each balancing to the paisa or the export stops; ledgers from ledger_map in force with each line's own GL; MSME payables apart; the final file is kept and identical

- vouchers / rows: 0 / 0
- payable / taxable / IGST / TDS: 0 / 9500.00 / 1710.00 / 0.00
- note: mutation it must catch: tax at source left inside the payable
- note: mutation it must catch: one document exported in two months

### E183 Statement periods, bank lines that are not ours, the trace, and the company boundary

Checks: Block 13 (R3, P1-39, OP-23 to OP-25): a statement line outside its period is matched and flagged; a difference is explained by AP with a note; an open bank line a person marks not ours completes its task; the trace carries the closure state; another company sees nothing

- statement rows: [(2, 'only_theirs'), (3, 'only_theirs')]
- note: mutation it must catch: a line dated outside the statement's period left as only theirs
- note: mutation it must catch: the trace's closure query without the company in it
