# AP clerk guide
You enter supplier invoices and work the ones that do not match.
## What you see when you log in
**My work** is where you land: **Goods received, waiting for an invoice** and **Blocked invoices to work**. **Decisions** lists the blocked invoices that wait for your release.
## Enter an invoice
1. Open **Invoices**. Click **Enter an invoice**, or **Upload an invoice** for a PDF or a photograph. Invoices mailed to the company's invoice address appear as drafts: click **Check and enter**, or **Dismiss**.
2. Fill in or check the supplier's invoice number, date, the order and the lines.
3. Click **Enter and match**. The system checks duplicates and matches the invoice to the order and the receipt. A good one is approved for payment.
## When it is blocked

The **Blocked** list shows each blocked invoice with the reason and a line starting "Next:" that says what to do about it. Open the invoice. It says why: price over the order (within neither 2% nor the rupee limit), more quantity than received, GST that differs from the order by rate or by more than a rupee a head, a service the requester has not confirmed yet, tax or IRN problem, or a duplicate. Every reason on a line is shown, and the tax cell gives the order's rate, the invoice's rate, and the expected and charged CGST, SGST and IGST.

1. Click **Explain why and what to do** for a plain-words explanation and a draft query. Open **Draft a query to the supplier**, edit it and click **Send query to supplier**: it goes from the platform to the supplier's order contact, with replies to the invoice mailbox.
2. If goods or a service are being corrected, wait: a receipt, an inspection or a service confirmation matches the invoice again by itself. **Match again** is for a changed order.
3. A price variance is accepted only by the person the price rule names, under **My work** → **Price variances to accept**: click **Accept the price and request payment**, write the reason and **Send**. Finance cannot accept a price; a tax or arithmetic block still goes to an approver as **Ask to pay it anyway**.
4. A quantity or service hold is never released: it waits for the goods, the confirmation or a corrected invoice.
5. If the invoice is wrong, click **Cancel**.

## Reconcile with a supplier and with the store
1. Open **Reconciliation**. **Received not invoiced** lists, per order line, goods accepted and services confirmed that have no invoice yet (and invoices for more than was received), with their age and totals by supplier. Pick a date and click **Show**; **Export** gives the list as a file.
2. Under **Supplier statements**, choose the supplier, the statement file (CSV or Excel in the template) and click **Import and match**. Each line comes back **Matched**, **Amount differs**, **Only theirs** or **Only ours**, with the reason. The same file twice is imported once.
3. **Order trace** shows the whole chain of any document: request, quotation, order, receipts, invoices and payment, with dates, amounts and who acted.
## What you cannot do
You cannot release a block on an invoice you entered, and you cannot approve payments.
## If you are stuck
If the goods were never received, the Store has to post the receipt first. Use the filters **Blocked**, **Approved for payment** and **Paid** to find an invoice.
## Exceptions
**Exceptions** lists everything stuck that needs a person, oldest first, with the reason, who must act, the next step and the age in working days; tick **Only mine** for what waits on you. Blocked invoices show there with what to do next.
## Recovery claims from a return
When the store returns goods to a supplier after an inspection rejection or a manual hold, and the buyer says no replacement, the system raises a recovery claim (RCL-...) if the supplier had invoiced more than the goods kept. **Invoices** lists the claims, read only: supplier, order line, quantity, taxable value, GST and total, the booked invoices that took the quantity, and its status. Nothing is netted yet: the debit note and its settlement come with a later step. Tell the buyer if a claim should not have been raised; do not adjust an invoice for it yourself.

## Bills without an order
On **Invoices**, choose **Invoice basis** → **No purchase order** for a utility, a telephone bill or a professional fee. Pick the category (its limit is shown), the cost centre and GL, attach the bill copy and any supporting document the category names, and enter the lines. A bill that is not a duplicate goes to the cost centre's authoriser, then up the approval chain. **Without an order** lists them. A header or arithmetic fault can only be corrected and matched again: a bill is never released by proposal.

## GSTR-2B and statement differences

Under **Close**, **GSTR-2B check** takes the portal's JSON or our CSV; the results show ours and theirs side by side and one task comes to you when anything is not matched. Under **Reconciliation**, **Supplier statements** lets you **Mark explained** a difference with a note.
