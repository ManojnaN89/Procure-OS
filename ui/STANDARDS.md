# Screen standards (owner decisions, 9 Dec)

Every work list and record page uses these shared pieces. Do not restyle them per page. Code: `js/ui-kit.js`, `js/doc-timeline.js`, `js/views/tracker-tab.js`, `css/standards.css`. Tests: `tests/check_ui_standards.cjs`.

| Piece | Use | When |
|---|---|---|
| Work-list table | `UI.dataTable({ worklist: true, columns })`. Give each column a `type`: `doc`, `qty`, `date`, `person`, `route`, `status`, `money` (widths in `UI.COLUMN_WIDTHS`). Leave the item column without a type: it takes the rest. | Every work list: requisitions, RFQs, POs, suppliers, contracts. Fixed widths, no wrapping, no sideways scroll. Long text ends with "…" and shows in full on hover. Width budget: doc, qty, person, date, status, money and Next step leave the item column 200 px at 1440 with the menu open. A tab that adds a select box or route drops another column. |
| Column order | doc no. → item → qty → who → date → status → value → Next step | Same order on every tab of a list. |
| Money and dates | `UI.listMoney(value)`, `UI.listDate(value)` | Lists and headers. Money right-aligned with paise kept (₹13,876.80). Dates left-aligned, "23 Dec", year only when not this year (a `date` column does this by itself). |
| Status | `UI.statusChip(text, tone, { act, reason })` | A chip only when someone must act (`act: true`). A normal state uses `act: false` and reads as plain text. `reason` is the hover note. Don't repeat the tab's own status. |
| Sorting | built in | The arrow shows only on the sorted column, after the label. |
| Next step | `UI.nextStepColumn()` and `UI.nextStep(verb, { href \| data, title })` in `cells.actions` | Every row of every tab has exactly one button. The verb comes from the page: Remind, Create PO, Create RFQ, Compare, Award, Follow up, Chase, Review, or View when nothing is due. Same width, soft teal tint. Never `btn-primary` or `btn-warn` here. |
| Record header | `UI.recordHeader({ number, title, value, status, facts, trail, primary, more })` | Requisition, RFQ and PO pages (load `css/record-page.css` for the trail). Line 1: number, title, value and status, once. Line 2: at most 5 `[label, html]` facts. Under them, the trail: `UI.purchaseTrail({ compact: true, ... })`. At the right, `primary` is one button, only when this person has a next step. For now that button is `UI.nextStep(...)`, waiting for the owner to confirm. Every other real action goes in `more` (shown under "More"). Nothing that only opens a page. |
| History | `DocTimeline.tab(path, empty, ref)` then `DocTimeline.mountIn(page)`, or `DocTimeline.table(events, empty, ref)` | Every record, last tab, always named "History" (never "Activity"). When · Who · What, oldest first, from the audit log (`platform/timeline.py`). Rows with `automated: true` get the star. |
| Tracker | `TrackerTab.tab(no)` and `TrackerTab.mount(page)`; the generic tree is `UI.trackerTree({ summary, steps })` | The document chain of a buying case: Requisition → Approval → RFQ → Purchase orders → Receipts → Invoices → Payment (`UI.TRACKER_STEPS`). Each step is a button with `aria-expanded` that opens and closes. Each document shows its status and date. |
| Autopilot star ✦ | `UI.autopilotStar()`; `UI.automatedAction(ref, label)` adds it to the actor's name | The single mark for "done by the system", wherever it appears: History, trail, messages, record notes. Never a robot icon. `ti-sparkles` stays for AI suggestions and the assistant. |

Keep the side menu, top bar, fonts, colours and Tabler icons as they are.
