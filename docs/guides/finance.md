# Finance guide

You plan the payment runs and record that the bank paid.

## What you see when you log in

**Dashboard** → **My work**: **Invoices due: plan a payment run**, **Runs waiting for the owner's approval**, **Approved runs: make the bank file**, **Runs sent to the bank: record the payment**.

## Plan a run

1. Open **Payments** and click **See what is due**. It lists approved invoices due within the window, small suppliers first, one payment per supplier, with tax at source worked out and credit notes taken off.
2. Check it, then click **Send the run for approval**.

## The owner approves

The Approver approves the run under **Admin** → **Approvals**. Until then there is no bank file.

## Pay

1. Open the approved run and click **Make the bank file**. **Show the bank file** shows it again.
2. Upload it at the bank. When the bank has paid, click **The bank has paid this run**.
3. Invoices become paid, the orders close, and each supplier gets a payment advice.

Or, instead of step 2, choose the bank's statement (a CSV with a date, the bank reference, the narration and the debit) and click **Import the bank statement**. A payment is settled when the narration carries its payment number and the amount is exact; a run is settled when all its payments are on the statement. Every other line is listed on the page and goes to you as a task.

You cannot enter a date in the future for the payment.

## Bank lines and small suppliers

1. Open **Reconciliation** and choose **Bank lines**: the statement lines no payment fitted, each with the payments of the same amount it could be. Choose the payment and click **Confirm**. The amounts must agree, and the person who approved the run cannot confirm it. When every payment of a run is on the bank, the run is paid.
2. **Small suppliers** lists unpaid invoices of micro and small suppliers that are late, or due within the days you give: at most 45 days from acceptance when agreed in writing, 15 days without (MSMED Act section 15; the days are company settings).

## Release a blocked invoice

If AP asked to pay a blocked invoice anyway, you may decide a tax or arithmetic block under **Admin** → **Approvals** if you did not enter it. A **price variance** is not yours: the price rule names the purchase manager (Apex) or the CFO (Brightwave), and it comes to that person under **My work** → **Price variances to accept**. A quantity or service hold is never released; it waits for the goods, the service confirmation or a corrected invoice.

## What you cannot do, and if you are stuck

You cannot approve a run you proposed. You cannot make the bank file before approval. A small supplier's invoice may have an earlier due date than the terms say (the law caps it). The run page shows each due date. **Exceptions** lists everything stuck that needs a person, oldest first, with the reason, who must act, the next step and the age in working days; tick **Only mine** for what waits on you. A release you may decide shows there as yours.

## Watch the budgets

Open **Control tower**. Under **Budgets, this financial year so far** each cost centre and account shows its budget, what requests already hold, what was spent, and what is left. A figure in red is over budget.

## Budgets: months, year end and adjustments

The budgets panel on the control tower shows each budget with what requests hold, what orders hold and what was spent (stock when it is accepted, the rest when it is paid). Lock a month once it has ended (the earlier months first) with a reason; nothing is booked in a locked month after that, a late posting goes to the next open month. From 1 April close the year: open requests and orders carry into the new year, unspent budget lapses. To add to, take from or move a budget, use **Adjust a budget**: another finance person approves it.

## Bills without an order
Bills for utilities and professional fees arrive without an order: AP enters them for a configured category, the cost centre's owner authorises, and the `non_po_invoice` rule decides who approves by amount. The budget shows them held from authorisation and spent when paid. Change a category's limit or supporting document on the company setup's **Bills without an order** tab (a second administrator approves).
