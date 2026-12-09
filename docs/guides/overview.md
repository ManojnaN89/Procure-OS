# How a purchase flows

Start on **Dashboard** for the work that needs your role. Use **Exceptions** when something is stuck. If a decision is assigned to you, open it from **Approval Inbox** or your dashboard.

| Step | Who | Where |
|---|---|---|
| Ask for goods or a service | Requester | **Purchase Requisitions** → **New request** |
| Check whether stock can cover a material need | Store | **Material Requests** → **Stock Checks** → **Confirm and set aside** |
| Decide a purchase request | Approver | **Approval Inbox** → **Approve request**, **Send back** or **Reject** |
| Source the request and compare quotes | Buyer | **Requisitions to Source** → **Find suppliers**, then **RFQs & Quotations** |
| Approve and send the order | Approver, buyer | **Approval Inbox**, then **Purchase Orders** → **Send to supplier** |
| Receive goods or confirm services | Store, requester | **Inbound Deliveries** → **Receive goods** or **Service Confirmations** → **Confirm service** |
| Check goods awaiting inspection | Quality | **Pending Inspections** → **Review inspection** |
| Enter and match the invoice | AP | **Invoices** → **Enter manually** or **Upload invoices** |
| Propose and approve the run | Finance, approver | **Payments** → **Due** → **Propose run**, then **Approve run** |
| File with the bank and settle payments | Finance | **Runs** → **Make bank file**, then **Bank Lines** → **Import bank statement** |

## Who can act

Different people request, approve, receive, approve the invoice and pay on the same purchase. The invoice maker cannot release its hold. The person who proposed a payment run cannot approve it. A request the system makes (a planning run, a store check shortfall, a reorder point or an ERP requisition) needs no approval at any value. A request a person types is approved automatically at Rs 50,000.00 or less and waits for the Manager only above Rs 50,000. Every supplier price change, any size and by any channel, waits for the buyer; nothing is accepted automatically.

## Held invoices and awards

An invoice for goods not yet received reads "Waiting for goods": it is not in Finance's work (only in All and in search), clears by itself when the goods are received and accepted, and is also cleared by a nightly check. A held invoice goes to whoever can fix it: a price above the order or goods late to the buyer, a service not confirmed to the requester, and goods shipped but not received to Operations (the people who receive). The reason shows in small grey words.

An award recommends one supplier by default. A split is suggested only when the best supplier cannot cover the quantity or the date, or the split saves at least 2% (a setting), and to at most three suppliers; the buyer picks the final plan, and may award before the quote deadline once every invited supplier has replied. At award, "Tell the other suppliers" is ticked by default and sends each supplier who quoted and won nothing one short polite note, with no prices and no winner. The quote comparison shows commercial points with Meets or Deviation.

## Follow the work

Open the record to see its status and next step. **Order Trace** follows a document from request to payment when you have access. Where a list offers **Export**, you can save it for Excel. For steps specific to your role, open **Help** from the user menu.
