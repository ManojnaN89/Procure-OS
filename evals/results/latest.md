# Evals report

Run on 2026-11-28 20:36; AI evals used a scripted model.

| ID | What it checks | Result | Seconds | Key figures |
|---|---|---|---|---|
| E30 | Demo runs through the real screens: a normal run, a part delivery and a price mismatch on the invoice, each typed in and with documents, and a held order | **FAIL** | 247.1 | straight: steps / checks passed / failed 25 / 67 / 3; blocked: steps / checks passed / failed 21 / 71 / 3; held: steps / checks passed / failed 18 / 39 / 0; part: steps / checks passed / failed 30 / 86 / 3 |
| E33 | The main demo company completes the whole flow, from low stock to a paid invoice, with separate people for each job | **PASS** | 29.1 | people / master rows loaded 12 / 866; items at or below reorder point ['SP-01']; recommended by the comparison (seal / copper wire) SUP-002 / SUP-005; orders issued touchless 1 |
| E34 | The whole application for a real user: the demo script from low stock to a paid invoice in a browser, every role guide followed as a new user, and every screen swept for errors, overflow and raw codes | **FAIL** | 140.1 | people / master rows loaded 12 / 866; steps taken at screens 78; checks passed / failed 93 / 0; transcript and screenshots evals/results/journeys/ |
| E46 | The IT services company (Brightwave) through all 13 steps in a browser: services, a serialised laptop, two-way match | **FAIL** | 103.9 | approvers per request {'REQ-BLR-2627-00001': ['depthead', 'ithead'], 'REQ-BLR-2627-00002': ['depthead', 'ithead'], 'REQ-BLR-2627-00003': ['depthead']}; steps taken at screens 46; plan steps shown 12 of 13; checks passed / failed 47 / 1 |

**1 of 4 passed.**

## Findings

- **high** (E30): straight: the audit log has a row for each of the 14 actions: missing: ['payment.record']
- **high** (E30): straight: audit: 'payment.record' (payer) was done by Anil Mehta, Finance Manager: the platform says set(), the dataset's answer is {'user:8'}
- **high** (E30): straight: audit: 'payment.remit' (payer) was done by Anil Mehta, Finance Manager: the platform says {'service:system'}, the dataset's answer is {'user:8'}
- **high** (E30): blocked: the audit log has a row for each of the 11 actions: missing: ['payment.record']
- **high** (E30): blocked: audit: 'payment.record' (payer) was done by Anil Mehta, Finance Manager: the platform says set(), the dataset's answer is {'user:19'}
- **high** (E30): blocked: audit: 'payment.remit' (payer) was done by Anil Mehta, Finance Manager: the platform says {'service:system'}, the dataset's answer is {'user:19'}
- **high** (E30): part: the audit log has a row for each of the 14 actions: missing: ['payment.record']
- **high** (E30): part: audit: 'payment.record' (payer) was done by Anil Mehta, Finance Manager: the platform says set(), the dataset's answer is {'user:41'}
- **high** (E30): part: audit: 'payment.remit' (payer) was done by Anil Mehta, Finance Manager: the platform says {'service:system'}, the dataset's answer is {'user:41'}
- **high** (E30): straight_docs: the audit log has a row for each of the 17 actions: missing: ['payment.record']
- **high** (E30): straight_docs: audit: 'payment.record' (payer) was done by Anil Mehta, Finance Manager: the platform says set(), the dataset's answer is {'user:52'}
- **high** (E30): straight_docs: audit: 'payment.remit' (payer) was done by Anil Mehta, Finance Manager: the platform says {'service:system'}, the dataset's answer is {'user:52'}
- **high** (E30): part_docs: the audit log has a row for each of the 17 actions: missing: ['payment.record']
- **high** (E30): part_docs: audit: 'payment.record' (payer) was done by Anil Mehta, Finance Manager: the platform says set(), the dataset's answer is {'user:63'}
- **high** (E30): part_docs: audit: 'payment.remit' (payer) was done by Anil Mehta, Finance Manager: the platform says {'service:system'}, the dataset's answer is {'user:63'}
- **high** (E30): blocked_docs: the audit log has a row for each of the 12 actions: missing: ['payment.record']
- **high** (E30): blocked_docs: audit: 'payment.record' (payer) was done by Anil Mehta, Finance Manager: the platform says set(), the dataset's answer is {'user:74'}
- **high** (E30): blocked_docs: audit: 'payment.remit' (payer) was done by Anil Mehta, Finance Manager: the platform says {'service:system'}, the dataset's answer is {'user:74'}
- **high** (E34): journey: stopped after 'opens Reconciliation, Small suppliers: the micro supplier's invoice and its legal deadline': AssertionError: Locator expected to contain text 'due today'
- **high** (E46): brightwave: one payment per supplier: the platform says ['SUP-001', 'SUP-002'], the dataset's answer is ['SUP-001', 'SUP-002', 'SUP-005']
- **high** (E46): brightwave: stopped after 'chooses the bank's statement and clicks Import the bank statement': AssertionError: Locator expected to contain text 'The bank has paid'
- **medium** (E34): journey: the browser reported: ['quality: console error: Failed to load resource: the server responded with a status of 403 (Forbidden)', 'quality: console error: Failed to load resource: the server responded with a status of 403 (Forbidden)']
- **medium** (E46): brightwave: the browser reported: ['itsupport: console error: Failed to load resource: the server responded with a status of 403 (Forbidden)', 'itsupport: console error: Failed to load resource: the server responded with a status of 403 (Forbidden)']

## Details

### E30 Demo runs through the real screens: a normal run, a part delivery and a price mismatch on the invoice, each typed in and with documents, and a held order

Checks: Plan P1-25: the flow from stock level to a paid and closed order works for real people at real screens: the right person sees the right work, every money figure equals an independent calculation from the dataset, a document (an emailed quotation, an uploaded invoice) leaves the same figures as typing them in, and the separation of duties holds at every step

- straight: steps / checks passed / failed: 25 / 67 / 3
- blocked: steps / checks passed / failed: 21 / 71 / 3
- held: steps / checks passed / failed: 18 / 39 / 0
- part: steps / checks passed / failed: 30 / 86 / 3
- straight_docs: steps / checks passed / failed: 28 / 73 / 3
- part_docs: steps / checks passed / failed: 34 / 95 / 3
- blocked_docs: steps / checks passed / failed: 22 / 75 / 3
- steps taken at screens: 178
- checks against the dataset: 524
- transcripts and screenshots: evals/results/demo_runs/

### E33 The main demo company completes the whole flow, from low stock to a paid invoice, with separate people for each job

Checks: Phase 1: request, store confirmation, approval, price or quotation, order with GST, receipt, invoice match, payment run, closing; requester, approver, receiver, invoice enterer and payer differ for the same case; Rs 10,000 approves itself, up to Rs 1,00,000 the plant head, above that the director; orders above Rs 1,00,000 the purchase manager; payment runs the director

- people / master rows loaded: 12 / 866
- items at or below reorder point: ['SP-01']
- recommended by the comparison (seal / copper wire): SUP-002 / SUP-005
- orders issued touchless: 1
- orders waiting for the purchase manager: 3
- micro supplier: due date (45-day terms and agreement): 2026-12-21
- people per step (audit log): {'approved the requests': 1, 'approved the orders': 1, 'sent the orders': 1, 'received the goods': 1, 'entered the invoices': 1, 'planned the payment run': 1, 'approved the payment run': 1}
- documents with no audit row at all: none
- steps checked (one assertion each): 150
- emails sent (quotation requests, orders, payment advice, ...): 30

### E34 The whole application for a real user: the demo script from low stock to a paid invoice in a browser, every role guide followed as a new user, and every screen swept for errors, overflow and raw codes

Checks: Phase 1 acceptance: the flow works end to end for real people at real screens; a new user completes their first task from the guide; no screen shows an error, a blank panel, a raw code or sideways scrolling

- people / master rows loaded: 12 / 866
- steps taken at screens: 78
- checks passed / failed: 93 / 0
- transcript and screenshots: evals/results/journeys/
- note: control tower with the seal invoice blocked: {'request_approval': 0, 'sourcing': 0, 'rfq_out': 0, 'award': 0, 'po_approval': 0, 'po_sent': 0, 'awaiting_receipt': 0, 'awaiting_invoice': 0, 'invoice_blocked': 1, 'awaiting_payment': 3}
- note: Traceback (most recent call last):
  File "C:\CBC\PR to PO\.claude\worktrees\release-fixes\evals\e34_flow_journey.py", line 1233, in _run
    small_suppliers(d, c, token, expect, by_supplier, suppliers, inv_rows)
  File "C:\CBC\PR to PO\.claude\worktrees\release-fixes\evals\e34_flow_journey.py", line 1532, in small_suppliers
    expect(page.locator("#msmeBox tr", has_text=no)).to_contain_text(
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\sync_api\_generated.py", line 14961, in to_contain_text
    self._sync(
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\_impl\_sync_base.py", line 111, in _sync
    return task.result()
           ^^^^^^^^^^^^^
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\_impl\_assertions.py", line 303, in to_contain_text
    await self._expect_impl(
AssertionError: Locator expected to contain text 'due today'
Actual value: None
Error: element(s) not found 
Call log:
  - Expect "to_contain_text" locator("#msmeBox tr").filter(has_text="PI-2627-000004") with timeout 20000ms
  - waiting for locator("#msmeBox tr").filter(has_text="PI-2627-000004")

Aria snapshot:
- link "Skip to the content":
  - /url: "#appContent"
- navigation "Main menu":
  - text: ProcureOS Purchase to pay Home
  - group "Home":
    - link " My work":
      - /url: "#/my-work"
    - link " Dashboard":
      - /url: "#/dashboard"
    - link " Assistant":
      - /url: "#/assistant"
    - link " Agent trail":
      - /url: "#/trail"
    - link " Notifications":
      - /url: "#/notification-history"
    - link " Help":
      - /url: "#/help"
  - text: Buy
  - group "Buy":
    - link " Purchase orders":
      - /url: "#/purchase-orders"
  - text: Approvals
  - group "Approvals":
    - link " Decisions":
      - /url: "#/decisions"
    - link " Exceptions":
      - /url: "#/exceptions"
    - link " Control tower":
      - /url: "#/control-tower"
  - text: Pay
  - group "Pay":
    - link " Invoices":
      - /url: "#/invoices"
    - link " Payments":
      - /url: "#/payments"
    - link " Reconciliation":
      - /url: "#/reconciliation"
    - link " Close":
      - /url: "#/close"
  - text: Masters
  - group "Masters":
    - link " Suppliers":
      - /url: "#/vendors"
  - link " Admin":
    - /url: /admin/
- banner:
  - text: Apex Pumps Private Limited Data as of 6 Nov
  - search:
    - textbox "Search requests, orders and suppliers":
      - /placeholder: Search requests, orders, suppliers…
  - button "Ask ProcureOS"
  - button "Switch to dark theme"
  - button "Notifications"
  - button "Anil Mehta Finance"
- main:
  - heading "Reconciliation" [level=1]
  - paragraph: Trace an order, compare receipts with invoices, review supplier statements and clear bank lines
  - button " Export"
  - tablist "Reconciliation jobs":
    - tab "Order trace"
    - tab "Received not invoiced"
    - tab "Small suppliers" [selected]
    - tab "Supplier statements"
    - tab "Bank lines"
  - tabpanel "Small suppliers":
    - heading "Small suppliers" [level=2]
    - paragraph: MSMED Act deadlines from the company settings, or the 31 March year-end position
    - paragraph: Find invoices past the legal payment deadline, or review the year-end interest position.
    - group "Load small supplier position":
      - text: View
      - combobox "View":
        - option "Late or due soon" [selected]
        - option "Year end"
      - text: As of
      - textbox "As of": 2026-11-06
      - text: Due within (days)
      - spinbutton "Due within (days)": "7"
      - button "Show the position"
    - group "Filter small supplier invoices":
      - button "All invoices 0 6 Nov 2026" [pressed]
      - button "Late 0 past the deadline"
      - button "Due soon 0 within 7 days"
      - button "Due today 0 deadline is today"
    - strong: No small supplier invoice is late or due soon


### E46 The IT services company (Brightwave) through all 13 steps in a browser: services, a serialised laptop, two-way match

Checks: Phase 1 done-when: both demo companies run through all 13 steps in the browser; services are confirmed by the requester and matched two ways; a serialised item is received with its serial; each step by its own person

- approvers per request: {'REQ-BLR-2627-00001': ['depthead', 'ithead'], 'REQ-BLR-2627-00002': ['depthead', 'ithead'], 'REQ-BLR-2627-00003': ['depthead']}
- steps taken at screens: 46
- plan steps shown: 12 of 13
- checks passed / failed: 47 / 1
- transcript and screenshots: evals/results/journeys/brightwave.md
- note: Traceback (most recent call last):
  File "C:\CBC\PR to PO\.claude\worktrees\release-fixes\evals\e46_brightwave_walk.py", line 697, in _run
    expect(page.locator("#appContent .fs-note")).to_contain_text("The bank has paid")
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\sync_api\_generated.py", line 14961, in to_contain_text
    self._sync(
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\_impl\_sync_base.py", line 111, in _sync
    return task.result()
           ^^^^^^^^^^^^^
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\_impl\_assertions.py", line 303, in to_contain_text
    await self._expect_impl(
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\_impl\_assertions.py", line 128, in _expect_impl
    _record_soft_or_raise(
AssertionError: Locator expected to contain text 'The bank has paid'
Actual value: None
Error: element(s) not found 
Call log:
  - Expect "to_contain_text" locator("#appContent .fs-note") with timeout 20000ms
  - waiting for locator("#appContent .fs-note")

Aria snapshot:
- link "Skip to the content":
  - /url: "#appContent"
- navigation "Main menu":
  - text: ProcureOS Purchase to pay Home
  - group "Home":
    - link " My work":
      - /url: "#/my-work"
    - link " Dashboard":
      - /url: "#/dashboard"
    - link " Assistant":
      - /url: "#/assistant"
    - link " Agent trail":
      - /url: "#/trail"
    - link " Notifications":
      - /url: "#/notification-history"
    - link " Help":
      - /url: "#/help"
  - text: Buy
  - group "Buy":
    - link " Purchase orders":
      - /url: "#/purchase-orders"
  - text: Approvals
  - group "Approvals":
    - link " Decisions":
      - /url: "#/decisions"
    - link " Exceptions":
      - /url: "#/exceptions"
    - link " Control tower":
      - /url: "#/control-tower"
  - text: Pay
  - group "Pay":
    - link " Invoices":
      - /url: "#/invoices"
    - link " Payments":
      - /url: "#/payments"
    - link " Reconciliation":
      - /url: "#/reconciliation"
    - link " Close":
      - /url: "#/close"
  - text: Masters
  - group "Masters":
    - link " Suppliers":
      - /url: "#/vendors"
  - link " Admin":
    - /url: /admin/
- banner:
  - text: Brightwave Technologies Private Limited Data as of 21 Dec
  - search:
    - textbox "Search requests, orders and suppliers":
      - /placeholder: Search requests, orders, suppliers…
  - button "Ask ProcureOS"
  - button "Switch to dark theme"
  - button "Notifications"
  - button "Rohan Kapoor Finance"
- main:
  - link "Payments":
    - /url: "#/payments"
  - heading "PR-2627-0001" [level=1]
  - paragraph: Paid · ₹87,025 · run date 21 Dec 2026 · Payment approval rule PAY-01, version 1
  - list "Where this payment run is": Approval Bank file Settlement
  - strong: "Now:"
  - text: The bank has settled every payment.
  - group "Payment run actions":
    - text: Only the actions your role may take are shown.
    - button "Show the bank file"
    - button "Download the bank file"
  - status
  - heading "Approval chain" [level=2]
  - paragraph: Each person decides in order; the server enforces segregation of duties.
  - list:
    - listitem: Farah Khan Approved cfo
  - heading "Bangalore IT Distributors Pvt Ltd" [level=2]
  - paragraph: PAY-2627-000001 · NEFT · Settled by the bank
  - paragraph: Settled on 28 Nov 2026; its invoices are paid.
  - table:
    - rowgroup:
      - row "Invoice Supplier's number Allocated Discount":
        - columnheader "Invoice"
        - columnheader "Supplier's number"
        - columnheader "Allocated"
        - columnheader "Discount"
    - rowgroup:
      - row "PI-2627-000002 BITD/2611/2201 ₹73,160 —":
        - cell "PI-2627-000002":
          - link "PI-2627-000002":
            - /url: "#/invoices/PI-2627-000002"
        - cell "BITD/2611/2201"
        - cell "₹73,160"
        - cell "—"
  - term: Payment amount
  - definition: ₹73,160
  - term: Bank reference
  - definition: UTR000001
  - term: Value date
  - definition: 21 Dec 2026
  - term: Settled
  - definition: 28 Nov 2026
  - group: Record or correct this payment
  - heading "Chennai Tech Resellers Pvt Ltd" [level=2]
  - paragraph: PAY-2627-000002 · NEFT · Settled by the bank
  - paragraph: Settled on 28 Nov 2026; its invoices are paid.
  - table:
    - rowgroup:
      - row "Invoice Supplier's number Allocated Discount":
        - columnheader "Invoice"
        - columnheader "Supplier's number"
        - columnheader "Allocated"
        - columnheader "Discount"
    - rowgroup:
      - row "PI-2627-000003 HDS/2611/0042 ₹13,865 —":
        - cell "PI-2627-000003":
          - link "PI-2627-000003":
            - /url: "#/invoices/PI-2627-000003"
        - cell "HDS/2611/0042"
        - cell "₹13,865"
        - cell "—"
  - term: Payment amount
  - definition: ₹13,865
  - term: Bank reference
  - definition: UTR000002
  - term: Value date
  - definition: 21 Dec 2026
  - term: Settled
  - definition: 28 Nov 2026
  - group: Record or correct this payment
  - heading "Import the bank statement" [level=2]
  - paragraph: CSV with a date, bank reference or narration carrying the payment number, and debit/credit amounts. Each debit settles its own payment; a credit is kept for a person.
  - text: Bank statement CSV
  - button "Bank statement CSV"
  - button "Import and reconcile"
  - status
  - heading "Run details" [level=2]
  - term: Total to pay
  - definition: ₹87,025
  - term: Run date
  - definition: 21 Dec 2026
  - term: Payments
  - definition: 2 payments
  - term: Approval rule
  - definition: Payment approval rule PAY-01, version 1
  - paragraph:
    - link "Open reconciliation":
      - /url: "#/reconciliation"
    - text: for received-not-invoiced, supplier statements and the same open bank lines.
- status

