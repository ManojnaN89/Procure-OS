# Evals report

Run on 2026-11-25 01:59; AI evals used a scripted model.

| ID | What it checks | Result | Seconds | Key figures |
|---|---|---|---|---|
| E206 | The plan-to-RFQ tracker: one row per plan line, seven stages in order, and the person each waiting stage names | **PASS** | 56.1 | plan rows 2; stages per row 7; planner Prasad Kale; storekeeper Sunil Pawar |

**1 of 1 passed.**

## Details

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
