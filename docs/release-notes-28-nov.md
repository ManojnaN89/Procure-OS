# Release notes, 28 November 2026

For the owner. What changed after the end-to-end audit, and what is still open. Nothing here has been through the
full test run yet: the release gate (the full suite and the walks E33, E34, E46) is the lead's next step, so read
"changed" as "built and checked by its engineer", not "proven".

## What changed

- **Screens.** One ordered menu for every role (Home, Plan, Stores, Buy, Approvals, Pay, Masters, Admin); a role sees
  fewer items, never a different order. **Data** (in Admin) holds the ERP link and master data. Pages say their point
  first, lists show fewer columns, money reads one way, and a refused page says why and what permission is needed.
  Decisions fits a phone; menus, tabs (arrow keys) and the assistant panel work from the keyboard; colours and touch
  targets were raised to the accessibility level.
- **Who sees what (the permission fix).** Every business screen now asks for its own permission on the server, not
  only in the menu. A login that only raises requests can no longer read suppliers, the order register, contracts,
  figures or receipts. Dashboard and briefing money is hidden from roles outside the flow. Security headers are on and the
  API documentation pages are off unless `API_DOCS=true`. New sweep tests catch an unguarded route.
- **Tax at source is data.** Rate, threshold, how the tax is charged and the 2025-Act reference of each section
  (194Q, 194C, 194J, 194H, 194-I) are rows of `ref_tds_section`, loaded from `data/reference/tds_sections.csv`. The
  code holds no tax figure; a booking with no row for its section and date is refused rather than guessed. **The
  2025-Act references in the file still need the tax adviser's confirmation**; a section without one prints the old
  section with "(new-Act reference not yet set)". Changing a label or rate is a new row in the file, no code change.
- **Emails.** One calm look for every email (company first, one button, readable in dark mode); the approval mail has
  one "Review and decide" button and shows the facts first; order mails and PDFs say terms in words ("45 days from
  invoice"). Links in mails come from one public address (`PUBLIC_BASE_URL`, else the server's own port).
  The no-login pages (approval, supplier answer, dispatch, service, contract) name the company, label every field,
  and the supplier page opens one choice at a time.
- **Admin app.** The header of every page shows whether automation is on and has the **Stop automation** button: one
  press, a short confirmation, no typed reason needed. Removals and deactivations are confirmed. A badge shows changes
  waiting for a second administrator. Wording is plain; tables fit a phone; dark theme.
- **One server for both companies.** Apex and Veridian are on port 8000; sign-in finds the company by the email.
  Veridian was rebuilt as one chain from the ERP sync to the bank, with work left open for each role.
- **Documents.** The demo script, the role guides, `CLAUDE.md`, the capability matrix and the plan now use the labels
  the screens show. The matrix no longer says 194C and 194J are unapplied, and marks the Apex and Brightwave
  walk-through rows (E34, E46) as not verified on the current head.

## Before the demo

1. **Restart the server and the worker.** The admin app (`/admin`) answers 404 until the server is restarted with
   the new build, and mailed links use the new address logic.
2. **Apply migration 0268** (tax sections) to Apex and Veridian after a fresh backup, then load the tax table for each
   company (`reference.load_tds_sections`). It has not been applied to any live database.
3. **Veridian:** to rebuild, stop the worker, run `demo reset veridian --mrp` and `demo populate veridian`, start the
   worker. Its payment run is dated 30 November: settle it with `demo settle veridian` on or after that day.
4. Regenerate the Apex dataset (`datagen/generator/company_profile.py apex`): the stale one breaks several tests.

## Known open items

**Needs a decision from you**
- Veridian's setup check `cutover_import` (73 old orders and 73 unpaid invoices, about Rs 5.67 lakh, not loaded):
  mark cutover not applicable for a demo company, or load them (they would then enter payment runs).
- Should the emergency stop be open to more than administrators? Today only `admin.settings` can stop.
- Inline confirm steps (not browser pop-ups) for approve, send to supplier, award and RFQ send: five tests and the
  walk-throughs click those buttons today, so it is a later pass with the scripts.
- Not built, plan items with no screen: supplier quote link, supplier invoice submission, award acceptance page,
  prospect self-registration, **approving a purchase order from an email**, a separate **tax owner** role (Finance
  confirms tax and also plans runs), reverse charge (blocked: no data), the "not in GSTR-2B" list, the MSME year-end
  banner, count-proposal decisions, and read-only order status for the person who raised the request (planner,
  operator).

**Wrong or thin data and logic**
- Demo data shows no inter-state order (IGST) and no 194C or 194J invoice on Veridian; sugar tax at source is Rs 0.00.
- Apex RFQ-2627-00003 stores a ranking that contradicts its comparison (no written reason for awarding a
  non-compliant quote); the screen fix needs `ui_api.py` `_comparison_json` to call `comparison_as_shown`.
- A stale shortage on Material requests after a receipt, duplicate holds and dates out of order are data and service
  problems, not screen ones (the free-stock contradiction on Veridian went away with the `--mrp` reset; the store check
  page should say that net MRP lines take no free stock).
- **"Chase suppliers now" chases every supplier, not the one order**: the endpoint ignores the order number.
- The e-way bill typed at receipt is not on the invoice.
- Quantities (806.625, 60) still differ between screens until the unit master says which units take fractions.

**Backend fields the screens already read but the API does not send yet**
- Names instead of ids: invoice `approved_by`, period `locked_by`, receipt `received_by` and `inspected_by`, request
  `ship_to_name`, decision "asked by" and "why this came to you".
- `age_days` and `value` on every My work row (the Waiting column is mostly empty); `to_receive` and the tolerance on
  waiting receipts; `working_days_left` on exceptions (and a duplicate kind title).
- Setup text still carries plan codes such as `(D-xx)`; automation notes still say "Level 'propose'" and "Phase 1".
- "Receive goods" on an order opens the list, not the order's receipt form (needs a `#/receiving?po=` route).
- The Exceptions table is crushed at 390 px; the new-request date field and its dark contrast follow the browser.

**Admin app**
- Not done: the Rule decisions page, a setup overview, History, Agent runs and Model calls, a lint script; partly done:
  grouping of automation rows, one reason box per change, audit filters (no date range, actor by name or export; needs
  the API), headings in cards.
- Dark theme was checked on Home, Automation, Setup and Audit only.

**Permissions, still open**
- `/api/requisitions` returns every request to anyone holding `request.view_own`; some handlers check permission after
  looking the record up (404 before 403); a file whose kind has no screen group is readable by anyone who opens a
  record; no Content-Security-Policy and no HSTS.

**Tests and evals that must change or be re-run (nobody has seen them pass on this head)**
- Evals: `e26` sets a constant that no longer exists; `e41` and `e132` expect the old mail and PDF wording. The
  engineer did not edit these oracles.
- Several tests failed for reasons outside their change (a stale Apex dataset, `test_security` scans, the browser
  tests for orders and demand). Failures reported while two runs overlapped on 28 November are unproven until re-run alone.
- Screens still on their old shape for tests: currency preset (UA-25), register top buttons, trace suggestions, the
  History tab wording.
- The Apex walk-through (E34) and Brightwave walk-through (E46) fail on the 28 November build and are not verified.
