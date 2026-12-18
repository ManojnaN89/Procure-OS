# Store guide

Start on **Dashboard** for due deliveries, checks to confirm and material requests ready to issue.

## Check stock for a material request

1. Open **Material requests** → **Stock checks** and open a check that reads **To confirm**. Review what can be covered from stock, what is already on order and what must be bought.
2. To lower the shelf quantity, choose **Lower a quantity**, give a reason and choose **Save correction**. Use a stock count if you find more.
3. Choose **Confirm and set aside**. This reserves stock and raises purchase requests for shortages. Review and submit any drafts that come to you. A purchase request the store check makes for a shortage is made by the system, so it needs no approval at any value.
4. Open **Material requests**. Use **Run stock check** to start a check. To issue the reserved stock, open the request, choose **Issue** and then **Issue what is set aside**. If the need is cancelled, open **More** on the request, choose **Cancel request** and give a reason. To change one line, choose **More** → **Change a line**, pick the line, enter the new quantity (zero cancels the line) or date and a reason, then **Save change**: less releases stock and cuts requests the buyer does not have yet, more is bought through a fresh stock check. A line the ERP sent is changed in the ERP.

Planning owns ERP demand. Stores can also load a demand file in **Demand imports** → **Load from the ERP**. Choose **Check file**, fix any refused rows, then **Load file**. **Import history** shows what changed. Check **Changes and cases** if stock was already issued against a reduced or cancelled need. **Open orders** changes an open production order or sales order line here, when no ERP sends them: it is applied the same way as a re-sent file.

With Autopilot on, a check on usable stock is confirmed by Autopilot and its purchase requests go into approval with no click; one that stock on quality hold could cover waits for you with a task. An issue that takes an item to its reorder point starts the reorder-point run for that place by itself, and the run never counts stock set aside for orders or incoming goods a confirmed check pegged for them.

A store check for a manual request uses free stock at its location after existing reservations and safety stock. It protects stock already set aside for production. Running MRP counts stock for planning only. Releasing MRP sends the net shortages to Stores, and those lines can take stock from deliveries bought for them. Use a net ERP requisition for a requirement the ERP has already checked against stock.

## Receive goods

1. Open **Goods receipts** → **Inbound Deliveries** and choose **Receive goods** on the order. Count what arrived. Enter received and rejected quantities, the reason for any rejection, delivery details and serial numbers where required.
2. Choose **Review receipt**, check the figures and choose **Post receipt**. Goods needing inspection go to quarantine. Ask Quality to inspect them. Excess goods wait for the buyer. When received goods are accepted, an invoice that was waiting for them clears by itself.
3. To correct a posted receipt, open it in **Goods receipts** and use **Reverse receipt** with a reason. After the correction window use **Propose reversal** when offered. If goods were issued or an invoice matched, check with the buyer and AP.

If a supplier says goods have shipped but no receipt is recorded, the held invoice task comes to Operations (the people who receive), with the reason in small grey words.

For goods without an order, go to **Receive without order** and choose **Record goods**. The purchase manager decides and the buyer raises the order. Once it has been sent, open the record and choose **Post the goods receipt**. For a rejected case, enter the challan and vehicle and choose **Mark returned**.

## Issue, count, transfer or hold stock

In **Inventory** → **Stock**, open **Actions** on the item. Use **Issue** to record who took stock, **Count** to record the usable quantity, **Transfer** to record a completed move, or **Hold** to set suspect stock aside. If an issue needs safety stock, use **Ask to use safety stock** and give a reason for your manager. On a material request, use **Use safety stock** when offered.

Use **Held** → **Decide** to review an eligible hold. Enter the quantities and reason, then save the decision. To return blocked goods, go to **Returns to supplier** → **Held stock**, open the hold, enter the quantity and reason, and choose **Return to supplier**. Open the draft under **Returns**, enter the challan and vehicle, and choose **Dispatch return**. Use **Cancel draft** if it should stay in stock, or **Scrap** on the hold to write off goods with a reason.

## Late quotes

Where your company has set limits, a quote that arrives later than the Buyer may accept, for an item whose stock covers the delay, comes to **Approvals** for you. Approve it if production can wait, or reject it with a reason.
