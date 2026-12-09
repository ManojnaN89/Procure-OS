# AP clerk guide

Start on **Dashboard** for invoice drafts, receipts without invoices and invoices on hold.

## Enter an invoice

1. Open **Invoices**. Use **Enter manually** for a new invoice. Check the supplier's invoice number, date, order and lines, then choose **Save and match**.
2. For PDFs, photos or invoices already read from email, choose **Upload invoices** or **Open drafts** when shown. Use **Choose files** to add new documents. Select a draft under **Invoice drafts**, check it against the supplier document and choose **Confirm and match** or **Dismiss draft**.
3. For a bill without a purchase order, choose **Enter manually** and set **Invoice basis** to **No purchase order**. Pick the category, cost centre and ledger account, attach the bill and required evidence, then choose **Enter the bill**. It goes to the cost centre owner and then through approval. Find it under **Without an order**.

## Work a blocked invoice

Open **Blocked** and read the match result and next step. If you need the supplier, choose **Contact supplier**, check the draft and choose **Send query to supplier**. After an order correction, use **Match again**. New receipts, inspections and service confirmations can trigger a match by themselves. An invoice billed before its goods arrive reads **Waiting for goods**: it cannot be paid, and it is matched again when the receipt is posted. It is not your work, so it is not in **On hold**, on the dashboard, in the menu count or in Exceptions; find it in **All** or by search (it shows since when, its order and the buyer) when a supplier phones. When the goods are received and the match passes, it is approved and shows in **New** until it is in a payment. A price hold is matched again when the order's price changes in an approved version, or when an approved credit note against the invoice leaves the price within tolerance. Every night the held invoices are matched again for anything missed. A manual block, a duplicate and an invoice with a release asked for are never cleared this way. A held invoice is also a task for the person who can fix it: the buyer for a price above the order or for goods past their delivery date, operations when the supplier says it shipped but no receipt is recorded, the requester for a service not confirmed. Goods not yet due create no task. The task closes by itself when the hold clears.

For an eligible hold, use **Propose price release** or **Propose release**, give the reason and choose **Send the release for approval**. The approver must be someone other than the invoice maker. A quantity or service hold waits for the goods, confirmation or a corrected invoice. Use **Cancel** if the invoice itself is wrong. To enter a supplier note, use **Credit note** or **Debit note** on the invoice. A separate approver uses **Approve note**.

## Reconcile

- Under **Reconciliation** → **Received not invoiced**, choose an as-of date to check what was received or confirmed and what has been invoiced.
- Under **Supplier Statements**, choose **Upload supplier statement**, then **Import and match**. Review differences and use **Mark explained** with a note when resolved.
- Use **Order Trace** to follow the request through to payment. **GSTR-2B Reconciliation** → **Import GSTR-2B** → **Upload and compare** checks the tax portal file against the books.
- **Invoices** also shows recovery claims from returns. Review the claimed quantity and amount with the buyer before any correction.
