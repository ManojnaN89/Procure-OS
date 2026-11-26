# Evals report

Run on 2026-11-25 15:31; AI evals used a scripted model.

| ID | What it checks | Result | Seconds | Key figures |
|---|---|---|---|---|
| E144 | Goods above the order are held, then accepted by the band's approver or returned | **FAIL** | 9.6 |  |
| E145 | Someone other than the receiver decides the inspection; the category flag counts | **FAIL** | 11.4 | room / counted / excess / blocked 510 / 510 / 2 / 3 |
| E146 | A return document takes blocked goods back and the replacement is received normally | **FAIL** | 0.0 | after inspection / after replacement (budget) 18620 / 19000 |
| E147 | A return after acceptance raises a recovery claim for exactly what was invoiced beyond what remains | **FAIL** | 0.0 | claim (500 invoiced) 20 units, 760 + IGST 136.8 = 896.8; claim (490 invoiced) 10 units, 380 + IGST 68.4 = 448.4 |
| E148 | Reversing a receipt undoes stock, the line, the order and the budget, inside the window | **FAIL** | 0.0 | order D total 18900 |
| E149 | Serials of rejected units are freed for the replacement (DF-31) | **FAIL** | 11.0 |  |
| E150 | ERP receipts load by their keys, skip what was loaded, and never move stock | **FAIL** | 0.0 | room 102 |
| E151 | Service reversal, scrap of blocked stock, and the company boundary | **FAIL** | 0.0 |  |
| E152 | Bills without an order are allowed only as the rule table configures them | **FAIL** | 0.0 | N1 / N2 / B1 / B2 totals 17700 / 88500 / 50000.00 / 50001.01 |
| E153 | Authorisation by the cost centre's owner, approval by amount, and nobody decides their own bill | **FAIL** | 0.0 | the fee's total 88500 |
| E154 | The budget sees bills without an order from authorisation, and a reason approves over it | **FAIL** | 0.0 | held at the last bill / budget 330000.00 / 320000.00 |
| E155 | One live invoice per normalised number and per IRN, even when two are entered at once | **FAIL** | 11.1 | keys by the spec's rule {'PIS/2425/0036': 'PIS242536', 'INV-001': 'INV1', 'INV-000': 'INV0'} |
| E156 | A possible duplicate bill is asked about within the window, and only bills are asked | **FAIL** | 19.7 | window / the two dates 7 days / 2026-11-30 and 2026-12-01 |
| E157 | GST heads must fit the two states, GSTINs are checked, and notes follow the same rules | **FAIL** | 18.9 | states plant 27, SUP-002 24 |
| E158 | A read invoice waits for AP, keeps the day it arrived, and the gate can never act alone | **FAIL** | 56.2 | draft after the upload ('pending', 'qr') |
| E159 | Invoice intake, drafts and bills never cross the company boundary | **FAIL** | 17.9 |  |
| E160 | A price passes only within both the percent and the rupees | **FAIL** | 20.2 | tolerance in force 2.00% and Rs 500.00; oracle {'exactly 2%': ('within', '44'), 'one paisa over the percent': ('blocked', '44.1'), 'the rupee limit on the line, far over the percent': ('blocked', '500')} |
| E161 | GST rate and tax per line are compared with the order | **FAIL** | 21.9 | taxable / CGST / SGST / tolerance 27000 / 675 / 675 / 1.00 |
| E162 | Invoiced never passes accepted, even with two entries at once; a quantity hold is never released | **FAIL** | 15.3 |  |
| E163 | A quantity hold is matched again by itself when the goods arrive | **FAIL** | 13.6 |  |
| E164 | Only the price variance rule's person accepts a price, never finance, the enterer or the receiver | **FAIL** | 10.3 | variance on the line 500 |
| E165 | Every stuck item is one case with an owner, a deadline and a re-check before it closes | **FAIL** | 0.0 |  |
| E166 | Held stock, failed mails and failed jobs are cases; a live job is not claimed twice | **FAIL** | 0.0 |  |
| E167 | The invoice agent's causes and fixes follow the new reasons, and nothing it says changes an invoice | **FAIL** | 0.0 |  |
| E168 | Due dates and pay-by dates on the payment calendar; the MSME deadline and its interest | **FAIL** | 14.1 | Y1 due / pay-by 2026-12-25 / 2026-12-24 |
| E169 | Tax at source is proposed by the platform and confirmed by the tax owner | **FAIL** | 0.0 | tax on the second invoice 13.58 |
| E170 | One live run per invoice; a rejected run releases its items; a run only ever shrinks | **FAIL** | 0.0 |  |
| E171 | The run's own approver, with a one-time code, and a payer who differs from the requester | **FAIL** | 0.0 | the rule PAY-01 director |
| E172 | Payments are recorded with evidence, settled by the bank, and never given an invented UTR | **FAIL** | 0.0 |  |
| E173 | A failed or reversed payment reopens its invoices and undoes its settlement | **FAIL** | 0.0 |  |
| E174 | An advance is approved, paid, used by the invoice, and recovered before the order may be cancelled | **FAIL** | 0.0 | advance gross / taxable 11505 / 9750 |
| E175 | Credit and debit notes take a second person, net against a run, and never make a negative payment | **FAIL** | 0.0 | invoice / note / net 5310 / 1180 / 4130 |
| E176 | A short-close is the buyer's below the limit, a named person's above it, and stale if goods arrive | **FAIL** | 0.0 | SC1 / SC2 value 18480 / 33984 |
| E177 | A flagged short-close always needs a person, and an open advance keeps the order from closing | **FAIL** | 0.0 | the balance's value 15340 |
| E178 | An order closes only when supply is complete and its money is settled, and a note reopens it | **FAIL** | 12.6 | blockers before the invoice []; the invoice ('approved', 'none', datetime.date(2026, 12, 6)); order / lines after settlement received ['received'] |
| E179 | The GSTR-2B comparison names each difference and holds nothing | **FAIL** | 0.0 |  |
| E180 | PPV, contract variance, market gap and saving are kept apart, each with its own reference | **FAIL** | 0.0 | the line's variance 264 |
| E181 | A month close freezes received-not-invoiced and sends late documents to the next open month | **FAIL** | 0.0 | received and not invoiced at 30 Nov 72600 |
| E182 | Every accounting voucher balances, to the right ledger, and a document is in one final export | **FAIL** | 0.0 |  |
| E183 | Statement periods, bank lines that are not ours, the trace, and the company boundary | **FAIL** | 0.0 |  |

**0 of 40 passed.**

## Findings

- **high** (E144): the public interface of blocks 9-13 is not built on this branch: GET /api/receipt-excess, POST /api/receipt-excess/{id}/accept, POST /api/receipt-excess/{id}/return, POST /api/returns/{no}/dispatch (nothing else could be checked)
- **high** (E145): the migration's columns are missing from goods_receipt: inspected_by, inspected_at
- **high** (E146): the public interface of blocks 9-13 is not built on this branch: POST /api/returns, POST /api/returns/{no}/dispatch, POST /api/returns/{no}/outcome (nothing else could be checked)
- **high** (E147): the public interface of blocks 9-13 is not built on this branch: POST /api/returns, POST /api/returns/{no}/dispatch, POST /api/returns/{no}/outcome, GET /api/recovery-claims (nothing else could be checked)
- **high** (E148): the public interface of blocks 9-13 is not built on this branch: POST /api/receipts/{no}/reverse (nothing else could be checked)
- **high** (E149): the migration's columns are missing from serial_number: status
- **high** (E150): the public interface of blocks 9-13 is not built on this branch: POST /api/receiving/import (nothing else could be checked)
- **high** (E151): the public interface of blocks 9-13 is not built on this branch: POST /api/services/entries/{no}/reverse, POST /api/inventory/holds/{id}/scrap, GET /api/recovery-claims (nothing else could be checked)
- **high** (E152): the public interface of blocks 9-13 is not built on this branch: POST /api/invoices/{no}/authorise, GET /api/invoices/non-po/options (nothing else could be checked)
- **high** (E153): the public interface of blocks 9-13 is not built on this branch: POST /api/invoices/{no}/authorise, POST /api/invoices/{no}/approve, POST /api/invoices/{no}/reject (nothing else could be checked)
- **high** (E154): the public interface of blocks 9-13 is not built on this branch: POST /api/invoices/{no}/authorise, POST /api/invoices/{no}/approve (nothing else could be checked)
- **high** (E155): block 10's data-first step (spec 3.1) is not in this company: table non_po_rule (migration 0170), category UTL, category PRF, cost centre CC-ADM, supplier SUP-010, supplier SUP-011, the non_po_invoice approval rows
- **high** (E156): the migration's columns are missing from invoice: suspect_of, not_duplicate_reason
- **high** (E157): the migration's columns are missing from invoice: kind
- **high** (E158): Requester can list invoice drafts
- **high** (E158): Store can list invoice drafts
- **high** (E158): the invoice is received on 2026-11-09; the document arrived on 2026-11-06
- **high** (E159): block 10's data-first step (spec 3.1) is not in this company: table non_po_rule (migration 0170), category UTL, category PRF, cost centre CC-ADM, supplier SUP-010, supplier SUP-011, the non_po_invoice approval rows
- **high** (E160): the migration's columns are missing from match_result: reasons, variance_value, rules
- **high** (E161): the migration's columns are missing from match_result: reasons
- **high** (E162): the migration's columns are missing from match_result: reasons
- **high** (E163): the migration's columns are missing from match_result: reasons
- **high** (E164): the migration's columns are missing from invoice: variance_accepted
- **high** (E165): the public interface of blocks 9-13 is not built on this branch: POST /api/cases/{task_id}/recheck, POST /api/cases/{task_id}/reassign, GET /api/cases/{task_id}/candidates, POST /api/cases/{task_id}/close (nothing else could be checked)
- **high** (E166): the public interface of blocks 9-13 is not built on this branch: POST /api/cases/{task_id}/requeue (nothing else could be checked)
- **high** (E167): the public interface of blocks 9-13 is not built on this branch: POST /api/invoices/{no}/query (nothing else could be checked)
- **high** (E168): the migration's columns are missing from invoice: pay_by
- **high** (E169): the public interface of blocks 9-13 is not built on this branch: GET /api/tds, POST /api/tds/confirm (nothing else could be checked)
- **high** (E170): the public interface of blocks 9-13 is not built on this branch: POST /api/payment-runs/{no}/reject (nothing else could be checked)
- **high** (E171): the public interface of blocks 9-13 is not built on this branch: POST /api/payment-runs/{no}/approve, POST /api/payment-runs/{no}/code (nothing else could be checked)
- **high** (E172): the public interface of blocks 9-13 is not built on this branch: POST /api/payments/{no}/record (nothing else could be checked)
- **high** (E173): the public interface of blocks 9-13 is not built on this branch: POST /api/payments/{no}/failed (nothing else could be checked)
- **high** (E174): the public interface of blocks 9-13 is not built on this branch: POST /api/purchase-orders/{no}/advance, GET /api/advances, POST /api/advances/{id}/recover (nothing else could be checked)
- **high** (E175): the public interface of blocks 9-13 is not built on this branch: POST /api/invoices/{no}/approve (nothing else could be checked)
- **high** (E176): the public interface of blocks 9-13 is not built on this branch: GET /api/purchase-orders/{no}/close-balance/preview (nothing else could be checked)
- **high** (E177): the public interface of blocks 9-13 is not built on this branch: POST /api/purchase-orders/{no}/advance (nothing else could be checked)
- **high** (E178): goods received and not invoiced are not a blocker: []
- **high** (E178): supply is not reported complete after everything arrived: None
- **high** (E178): after the bank settled the invoice the order is received with lines ['received']
- **high** (E178): closing the order wrote no audit row
- **high** (E179): the public interface of blocks 9-13 is not built on this branch: POST /api/gst/gstr2b, GET /api/gst/gstr2b (nothing else could be checked)
- **high** (E180): the public interface of blocks 9-13 is not built on this branch: GET /api/prices/measures, GET /api/prices/standard (nothing else could be checked)
- **high** (E181): the public interface of blocks 9-13 is not built on this branch: POST /api/close/periods/{period}/close, GET /api/close/periods/{period}, GET /api/close/periods/{period}/grni, GET /api/close/exports/{period} (nothing else could be checked)
- **high** (E182): the public interface of blocks 9-13 is not built on this branch: GET /api/close/exports/{period}, GET /api/close/periods/{period} (nothing else could be checked)
- **high** (E183): the public interface of blocks 9-13 is not built on this branch: POST /api/reconciliation/bank-lines/{line_id}/not-ours (nothing else could be checked)
- **medium** (E158): the refusal does not say a person decides: {"detail":"a reason is needed"}

## Details

### E144 Goods above the order are held, then accepted by the band's approver or returned

Checks: Block 9 (3.8, 4.2, C3, DF-31): over-delivery within a receipt is not refused but held in quarantine, a task goes to the buyer, only the person the `po` band names (never a maker) may accept it by revision, and the return path leaves the line untouched


### E145 Someone other than the receiver decides the inspection; the category flag counts

Checks: Block 9 (3.8, DF-35, OP-3): an item or its category may need inspection; the person who received the goods can never inspect them, nor the order's buyer, approver or requester; the accepted, excess and blocked split follows the room

- room / counted / excess / blocked: 510 / 510 / 2 / 3
- note: mutation it must catch: the person who received the goods may also inspect them
- note: mutation it must catch: the category's inspection flag is ignored (only the item's is read)

### E146 A return document takes blocked goods back and the replacement is received normally

Checks: Block 9 (4.3, D-21): blocked stock leaves only through a return with its challan and mail; a counted acceptance is untouched by it; the buyer decides replace or no replacement; a replacement is an ordinary receipt and inspection

- after inspection / after replacement (budget): 18620 / 19000

### E147 A return after acceptance raises a recovery claim for exactly what was invoiced beyond what remains

Checks: Block 9 (4.3, D-21, OP-10): a counted return with no replacement claims min(returned, invoiced less received) at the order's price and tax heads, names the invoices that counted it, and never claims goods that were not counted

- claim (500 invoiced): 20 units, 760 + IGST 136.8 = 896.8
- claim (490 invoiced): 10 units, 380 + IGST 68.4 = 448.4

### E148 Reversing a receipt undoes stock, the line, the order and the budget, inside the window

Checks: Block 9 (3.6, OP-13 to OP-16): the whole receipt is reversed in one transaction with its stock, reservation, line, order, budget and serial effects; the window is working days on the receiving calendar; later it needs a person who did not propose it; a booked invoice refuses it

- order D total: 18900

### E149 Serials of rejected units are freed for the replacement (DF-31)

Checks: Block 9 (3.4, DF-31): a serial is unique per item only among received rows; a gate or inspection rejection names the serials it rejects, and a replacement unit with one of those serials is received as a new row

- note: mutation it must catch: a rejected serial still blocks its replacement
- note: mutation it must catch: the rejected unit's serial kept as `received`

### E150 ERP receipts load by their keys, skip what was loaded, and never move stock

Checks: Block 9 (4.5, D-20, OP-17, OP-18): a goods_receipt file loads row by row with the room checked, duplicates skipped, changes reported and not applied, a reverses row undoing its receipt; stock is never moved and the order, order status and budget follow as for any receipt

- room: 102

### E151 Service reversal, scrap of blocked stock, and the company boundary

Checks: Block 9 (9.6, 9.7.6, OP-12, OP-21): a service entry is reversed by its confirmer or requester and counts nothing afterwards; only blocked stock is scrapped, with its value in the log; every new list and endpoint is scoped to its own company and the Quality role holds its own permissions


### E152 Bills without an order are allowed only as the rule table configures them

Checks: Block 10 (9a.1, D-14, 10.1): an enabled non_po_rule per category with a maximum total and a named supporting document; refusals for the category, the supplier's status and approval, the GL, the evidence and a line with an order; the limit on the total, equal allowed

- N1 / N2 / B1 / B2 totals: 17700 / 88500 / 50000.00 / 50001.01

### E153 Authorisation by the cost centre's owner, approval by amount, and nobody decides their own bill

Checks: Block 10 (10.2, 10.3, OP-3, OP-4): the authoriser is the cost centre's owner and never the enterer; the chain comes from the non_po_invoice rows by total; the enterer and authoriser never approve; a rejection cancels and frees the number; a bill's due date runs from its authorisation for a small supplier

- the fee's total: 88500

### E154 The budget sees bills without an order from authorisation, and a reason approves over it

Checks: Block 10 (10.4, OP-7, D-10): a bill's taxable value is held in `budget_use` from authorisation until payment, the check runs at authorisation and at each approval, and a bill over a blocking budget needs a reason, never a refusal

- held at the last bill / budget: 330000.00 / 320000.00

### E155 One live invoice per normalised number and per IRN, even when two are entered at once

Checks: Block 10 (3.3, FR33, 10.6): the key drops separators and leading zeros and keeps letters; a twin is same supplier, financial year, type, key or the same IRN; a copy is cancelled with its original named; never two live, even racing

- keys by the spec's rule: {'PIS/2425/0036': 'PIS242536', 'INV-001': 'INV1', 'INV-000': 'INV0'}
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
- note: mutation it must catch: the percent or the rupees alone lets a line through
- note: mutation it must catch: the percent limit rounded to paise before comparing

### E161 GST rate and tax per line are compared with the order

Checks: Block 11 (3.4, 11.2, OP-4): each line's rate against the order's rate and each of CGST, SGST and IGST within tax_line_abs of the expected amount, inclusive; a wrong tax head is block 10's `tax_head`, one reason not two

- taxable / CGST / SGST / tolerance: 27000 / 675 / 675 / 1.00
- note: mutation it must catch: a rate difference that the amounts hide
- note: mutation it must catch: tax compared on the invoice total only

### E162 Invoiced never passes accepted, even with two entries at once; a quantity hold is never released

Checks: Block 11 (3.3, DF-11, AT-05, AT-07, OP-3): the match locks the order lines and every path that books or receives takes the same lock; a quantity or service hold is refused a release; booked quantity never exceeds accepted, line by line

- note: mutation it must catch: two matches at once both approved without a line lock
- note: mutation it must catch: a quantity hold released by a person

### E163 A quantity hold is matched again by itself when the goods arrive

Checks: Block 11 (3.5, 11.4, OP-6): every path that raises a line's accepted quantity re-matches the invoices blocked on it, oldest received first, names them in its own response, and never approves beyond the accepted quantity

- note: mutation it must catch: no re-match after a receipt
- note: mutation it must catch: a re-match that approves more than was accepted

### E164 Only the price variance rule's person accepts a price, never finance, the enterer or the receiver

Checks: Block 11 (11.5, rule 5, rule 7, C1, OP-2): a price block is a proposal for the person the `price_variance` rule names, who is not a maker of the order, the enterer, the asker or the receiver; the variance and the rule version are kept

- variance on the line: 500
- note: mutation it must catch: finance accepting a price variance
- note: mutation it must catch: the person who received the goods approving the release

### E165 Every stuck item is one case with an owner, a deadline and a re-check before it closes

Checks: Block 11 (5.1, 5.2, 5.5, OP-9 to OP-12): each exceptions row has one open case (case_key unique), an assignee who may act, a due time from case_due_days working hours; a second sweep writes nothing; recheck refuses while stuck; reassign needs someone who may act; a person never closes an exception case by hand


### E166 Held stock, failed mails and failed jobs are cases; a live job is not claimed twice

Checks: Block 11 (11.8, 5.3, 5.4, DF-24, OP-13): each open hold is a held_stock row resolved by the hold's decision; a job that failed its last attempt is one job_failed case for the first Admin, with Run again; a job lock older than five minutes may be taken again, a refreshed one may not


### E167 The invoice agent's causes and fixes follow the new reasons, and nothing it says changes an invoice

Checks: Block 11 (11.9, AG03, D54 check 2, OP-15): service_not_confirmed and gst_mismatch are their own causes with their own fixes; the model only explains; diagnosis and the supplier query need invoice.match or invoice.approve; a query is AP's act through the outbox to the order contact


### E168 Due dates and pay-by dates on the payment calendar; the MSME deadline and its interest

Checks: Block 12 (12.8, 12.2.5, DF-30, rule 9): due_date stays the terms' calendar date, pay_by is the last working day on or before it (Mon-Fri, central holidays); a run is dated on a working day; a micro supplier's 45-day agreement decides the deadline and the interest runs from it

- Y1 due / pay-by: 2026-12-25 / 2026-12-24
- note: mutation it must catch: the due date used instead of the working day before it
- note: mutation it must catch: interest counted from pay-by instead of the legal due date

### E169 Tax at source is proposed by the platform and confirmed by the tax owner

Checks: Block 12 (2.5, 12.5, D-16, DF-22): one tds_entry per invoice and section with the base, the row in force, the rate by payee, the year's cumulative plus the cutover figure; a zero under the section's own rule needs nobody; an invoice with a proposed row is not payable until the tax owner confirms it

- tax on the second invoice: 13.58

### E170 One live run per invoice; a rejected run releases its items; a run only ever shrinks

Checks: Block 12 (2.2, 12.2, DF-05, OP-23): propose takes a lock and only what is free; a rejected, withdrawn or expired run is cancelled with its payments, its invoices' in_run cleared and its advances due again; a blocked item is taken out at approval with its reason and the total falls


### E171 The run's own approver, with a one-time code, and a payer who differs from the requester

Checks: Block 12 (2.7, 12.1, OP-1, OP-2, OP-17): PAY-01 names the director; only that person or a deputy decides, each step with a one-time code from the mail; the approvals card refuses a run; a step person who asked for an invoice is left out with a task, never allowed to pay it

- the rule: PAY-01 director

### E172 Payments are recorded with evidence, settled by the bank, and never given an invented UTR

Checks: Block 12 (2.1, 12.3, 12.4, Q18, C2, OP-6): states planned to settled with failed and reversed; record needs evidence and a value date and is not settlement; the bank statement settles per payment; no code path writes a UTR nobody gave


### E173 A failed or reversed payment reopens its invoices and undoes its settlement

Checks: Block 12 (12.4.3-12.4.5, Q18, AT-12, OP-7): a credit statement line is only a suggestion; failed puts the invoices back to approved with in_run cleared and a task, and the next run pays again; reversed undoes the settlement's postings


### E174 An advance is approved, paid, used by the invoice, and recovered before the order may be cancelled

Checks: Block 12 (2.3, 12.6, D-18, D-23, DF-17, AT-06, OP-12 to OP-14): a request within the terms' percentage, approved by the `advance` rule's person and never its asker; paid in a run; its tax written only when paid; the invoice takes it off; a paid advance refuses the cancel until a debit note recovers it

- advance gross / taxable: 11505 / 9750

### E175 Credit and debit notes take a second person, net against a run, and never make a negative payment

Checks: Block 12 (2.4, 12.7, DF-21, OP-15): a note enters received and another `invoice.approve` holder approves it; a run nets the supplier's notes oldest first, up to what is still to pay, carrying the rest; a company's notes and runs stay inside it

- invoice / note / net: 5310 / 1180 / 4130

### E176 A short-close is the buyer's below the limit, a named person's above it, and stale if goods arrive

Checks: Block 13 (R1, 6.6, D-13, DF-26, AT-14, OP-1 to OP-4): value = balance x price plus GST at the line's rate; the `short_close` band decides; low risk runs at once, high risk waits for the named person who is no maker; a changed balance fails the approval and is asked again

- SC1 / SC2 value: 18480 / 33984

### E177 A flagged short-close always needs a person, and an open advance keeps the order from closing

Checks: Block 13 (R1.2, R1.3, R2.3, SC4, AT-14, OP-2): unmet need, an open advance or goods in transit make a short-close high risk whatever its value; after execution the closure reports `advance_open` until the advance is used or recovered

- the balance's value: 15340

### E178 An order closes only when supply is complete and its money is settled, and a note reopens it

Checks: Block 13 (R2, 6.6, D-12, E-3, OP-5 to OP-7): supply done means every line received or short-closed; money settled means no blocker of the ten; the order and all its live lines close together, once; a note on a closed order reopens it

- blockers before the invoice: []
- the invoice: ('approved', 'none', datetime.date(2026, 12, 6))
- order / lines after settlement: received ['received']
- note: mutation it must catch: the order closed on payment while its money is not settled
- note: mutation it must catch: a closed order left closed after a credit note

### E179 The GSTR-2B comparison names each difference and holds nothing

Checks: Block 13 (9b.1, R4, D-19, OP-8 to OP-11): the portal JSON is read with exact decimals; key = supplier GSTIN, type, normalised number, document FY; matched when taxable and each head are within gstr2b_diff_abs and the date is equal; differs, only_2b, only_books, gstin_differs, duplicate named; nothing held, one task


### E180 PPV, contract variance, market gap and saving are kept apart, each with its own reference

Checks: Block 13 (13.2, 13.3, R6, D47, DF-29, OP-12 to OP-16): qty x (actual - reference) per measure at its recognition point; the standard version in force and the contract version recorded; five labelled lists, no single sum

- the line's variance: 264

### E181 A month close freezes received-not-invoiced and sends late documents to the next open month

Checks: Block 13 (R7, 6.5, D-09, OP-17 to OP-19): one action closes the month (ended, in order, never reopened); the month's received-not-invoiced is frozen with its ledger; the export is final; a late document is booked in the next open month and keeps its event month

- received and not invoiced at 30 Nov: 72600

### E182 Every accounting voucher balances, to the right ledger, and a document is in one final export

Checks: Block 13 (2.6, R8, OP-20 to OP-22): vouchers from formulas only, each balancing to the paisa or the export stops; ledgers from ledger_map in force with each line's own GL; MSME payables apart; the final file is kept and identical


### E183 Statement periods, bank lines that are not ours, the trace, and the company boundary

Checks: Block 13 (R3, P1-39, OP-23 to OP-25): a statement line outside its period is matched and flagged; a difference is explained by AP with a note; an open bank line a person marks not ours completes its task; the trace carries the closure state; another company sees nothing

