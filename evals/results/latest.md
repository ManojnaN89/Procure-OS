# Evals report

Run on 2026-11-28 20:43; AI evals used a scripted model.

| ID | What it checks | Result | Seconds | Key figures |
|---|---|---|---|---|
| E34 | The whole application for a real user: the demo script from low stock to a paid invoice in a browser, every role guide followed as a new user, and every screen swept for errors, overflow and raw codes | **FAIL** | 144.6 | people / master rows loaded 12 / 866; steps taken at screens 82; checks passed / failed 101 / 0; transcript and screenshots evals/results/journeys/ |
| E46 | The IT services company (Brightwave) through all 13 steps in a browser: services, a serialised laptop, two-way match | **FAIL** | 102.8 | approvers per request {'REQ-BLR-2627-00001': ['depthead', 'ithead'], 'REQ-BLR-2627-00002': ['depthead', 'ithead'], 'REQ-BLR-2627-00003': ['depthead']}; steps taken at screens 32; plan steps shown 8 of 13; checks passed / failed 39 / 0 |

**0 of 2 passed.**

## Findings

- **high** (E34): journey: stopped after 'chooses the bank's statement and clicks Import the bank statement': AssertionError: Locator expected to contain text 'The bank has paid'
- **high** (E46): brightwave: stopped after 'clicks Record acknowledgement on PO-BLR-2627-00002: each line on the date ordered, and how the supplier confirmed': TimeoutError: Locator.click: Timeout 30000ms exceeded.
- **medium** (E34): journey: the browser reported: ['quality: console error: Failed to load resource: the server responded with a status of 403 (Forbidden)', 'quality: console error: Failed to load resource: the server responded with a status of 403 (Forbidden)']

## Details

### E34 The whole application for a real user: the demo script from low stock to a paid invoice in a browser, every role guide followed as a new user, and every screen swept for errors, overflow and raw codes

Checks: Phase 1 acceptance: the flow works end to end for real people at real screens; a new user completes their first task from the guide; no screen shows an error, a blank panel, a raw code or sideways scrolling

- people / master rows loaded: 12 / 866
- steps taken at screens: 82
- checks passed / failed: 101 / 0
- transcript and screenshots: evals/results/journeys/
- note: control tower with the seal invoice blocked: {'request_approval': 0, 'sourcing': 0, 'rfq_out': 0, 'award': 0, 'po_approval': 0, 'po_sent': 0, 'awaiting_receipt': 0, 'awaiting_invoice': 0, 'invoice_blocked': 1, 'awaiting_payment': 3}
- note: Traceback (most recent call last):
  File "C:\CBC\PR to PO\.claude\worktrees\release-fixes\evals\e34_flow_journey.py", line 1326, in _run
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
  - text: Apex Pumps Private Limited Data as of 21 Dec
  - search:
    - textbox "Search requests, orders and suppliers":
      - /placeholder: Search requests, orders, suppliers…
  - button "Ask ProcureOS"
  - button "Switch to dark theme"
  - button "Notifications"
  - button "Anil Mehta Finance"
- main:
  - link "Payments":
    - /url: "#/payments"
  - heading "PR-2627-0001" [level=1]
  - paragraph: Paid · ₹1,91,917 · run date 21 Dec 2026 · Payment approval rule PAY-01, version 1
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
    - listitem: Meera Iyer Approved director
  - heading "Gujarat Bearings and Seals" [level=2]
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
      - row "PI-2627-000004 GBS/2611/0418 ₹14,908 —":
        - cell "PI-2627-000004":
          - link "PI-2627-000004":
            - /url: "#/invoices/PI-2627-000004"
        - cell "GBS/2611/0418"
        - cell "₹14,908"
        - cell "—"
  - term: Payment amount
  - definition: ₹14,908
  - term: Bank reference
  - definition: UTR000002
  - term: Value date
  - definition: 21 Dec 2026
  - term: Settled
  - definition: 28 Nov 2026
  - group: Record or correct this payment
  - heading "Shree Wires and Electricals Pvt Ltd" [level=2]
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
      - row "PI-2627-000001 SW/26-27/1101 ₹1,28,148 —":
        - cell "PI-2627-000001":
          - link "PI-2627-000001":
            - /url: "#/invoices/PI-2627-000001"
        - cell "SW/26-27/1101"
        - cell "₹1,28,148"
        - cell "—"
  - term: Payment amount
  - definition: ₹1,28,148
  - term: Bank reference
  - definition: UTR000003
  - term: Value date
  - definition: 21 Dec 2026
  - term: Settled
  - definition: 28 Nov 2026
  - group: Record or correct this payment
  - heading "Deccan Castings Pvt Ltd" [level=2]
  - paragraph: PAY-2627-000003 · NEFT · Settled by the bank
  - paragraph: Settled on 28 Nov 2026; its invoices are paid.
  - table:
    - rowgroup:
      - row "Invoice Supplier's number Allocated Discount":
        - columnheader "Invoice"
        - columnheader "Supplier's number"
        - columnheader "Allocated"
        - columnheader "Discount"
    - rowgroup:
      - row "PI-2627-000002 DC/2611/0207 ₹46,200 —":
        - cell "PI-2627-000002":
          - link "PI-2627-000002":
            - /url: "#/invoices/PI-2627-000002"
        - cell "DC/2611/0207"
        - cell "₹46,200"
        - cell "—"
  - term: Payment amount
  - definition: ₹46,200
  - term: Bank reference
  - definition: UTR000001
  - term: Value date
  - definition: 21 Dec 2026
  - term: Settled
  - definition: 28 Nov 2026
  - group: Record or correct this payment
  - heading "Western Industrial Supplies" [level=2]
  - paragraph: PAY-2627-000004 · NEFT · Settled by the bank
  - paragraph: Settled on 28 Nov 2026; its invoices are paid.
  - table:
    - rowgroup:
      - row "Invoice Supplier's number Allocated Discount":
        - columnheader "Invoice"
        - columnheader "Supplier's number"
        - columnheader "Allocated"
        - columnheader "Discount"
    - rowgroup:
      - row "PI-2627-000003 WIS/2611/0031 ₹2,661 —":
        - cell "PI-2627-000003":
          - link "PI-2627-000003":
            - /url: "#/invoices/PI-2627-000003"
        - cell "WIS/2611/0031"
        - cell "₹2,661"
        - cell "—"
  - term: Payment amount
  - definition: ₹2,661
  - term: Bank reference
  - definition: UTR000004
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
  - definition: ₹1,91,917
  - term: Run date
  - definition: 21 Dec 2026
  - term: Payments
  - definition: 4 payments
  - term: Approval rule
  - definition: Payment approval rule PAY-01, version 1
  - paragraph:
    - link "Open reconciliation":
      - /url: "#/reconciliation"
    - text: for received-not-invoiced, supplier statements and the same open bank lines.
- status


### E46 The IT services company (Brightwave) through all 13 steps in a browser: services, a serialised laptop, two-way match

Checks: Phase 1 done-when: both demo companies run through all 13 steps in the browser; services are confirmed by the requester and matched two ways; a serialised item is received with its serial; each step by its own person

- approvers per request: {'REQ-BLR-2627-00001': ['depthead', 'ithead'], 'REQ-BLR-2627-00002': ['depthead', 'ithead'], 'REQ-BLR-2627-00003': ['depthead']}
- steps taken at screens: 32
- plan steps shown: 8 of 13
- checks passed / failed: 39 / 0
- transcript and screenshots: evals/results/journeys/brightwave.md
- note: Traceback (most recent call last):
  File "C:\CBC\PR to PO\.claude\worktrees\release-fixes\evals\e46_brightwave_walk.py", line 532, in _run
    page.locator("#poAck").click()
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\sync_api\_generated.py", line 11021, in click
    self._sync(
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\_impl\_sync_base.py", line 111, in _sync
    return task.result()
           ^^^^^^^^^^^^^
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\_impl\_locator.py", line 174, in click
    return await self._frame._click(self._selector, strict=True, **params)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "C:\CBC\PR to PO\backend\.venv\Lib\site-packages\playwright\_impl\_frame.py", line 598, in _click
    await self._channel.send("click", self._timeout, locals_to_params(locals()))
playwright._impl._errors.TimeoutError: Locator.click: Timeout 30000ms exceeded.
Call log:
  - waiting for locator("#poAck")
    - locator resolved to <button id="poAck" type="button" class="btn btn-primary">Record the confirmation</button>
  - attempting click action
    - waiting for element to be visible, enabled and stable
    - element is visible, enabled and stable
    - scrolling into view if needed
    - done scrolling
  - element was detached from the DOM, retrying
    - locator resolved to <button id="poAck" type="button" class="btn btn-primary">Record the confirmation</button>
  - attempting click action
    2 × waiting for element to be visible, enabled and stable
      - element is not visible
    - retrying click action
    - waiting 20ms
    2 × waiting for element to be visible, enabled and stable
      - element is not visible
    - retrying click action
      - waiting 100ms
    56 × waiting for element to be visible, enabled and stable
       - element is not visible
     - retrying click action
       - waiting 500ms


