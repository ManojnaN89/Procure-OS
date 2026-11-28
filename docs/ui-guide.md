# UI guide

One look for the main app (`ui/`), the admin app (`frontend/`), the emails and the no-login pages: light, calm, one
teal for commitments, violet only for the assistant, Geist served from `ui/vendor/geist`, 14 px text and nothing under 12. Build a new screen from the pieces below; do not add colours, fonts or one-off styles.

## Stylesheets (`ui/css/`, loaded in this order)

| File | Holds |
|---|---|
| `tokens.css` | every colour, size, space, radius and shadow, as CSS custom properties |
| `base.css` | reset, type, links, focus ring, helpers (`.num`, `.muted`, `.mono`, `.sr-only`) |
| `layout.css` | the shell (side menu, top bar), `.page`, `.page-header`, `.doc-layout` |
| `components.css` | buttons, badges, cards, tables, forms, tabs, flow strip, callouts, My work, timeline, toasts, dialogs |
| `kit.css` | the design system from `design/stitch/.../DESIGN.md`: cards, status pills, the data table, the stage strip, the side trace panel, the "Why?" panel, the AI suggestion card, the decision bar, empty/loading/error states |
| `assistant.css` | the assistant, floating panel, agent trail |
| `focus-mode.css`, `auth.css`, `motion.css` | focus mode, sign-in, animations |
| `responsive.css` | tablet and phone (menu drawer below 900 px, list cards and the receive screen below 600 px) |

## Tokens

- Colour roles: `--color-bg`, `--color-surface`, `--color-border`, `--color-text`, `--color-text-secondary`,
  `--color-text-muted`, `--color-primary` (#0B5F6A), `--color-success | warning | danger` with `-soft` and `-text`.
- Document status, one tone each: `--status-{draft, waiting, approved, sent, received, held, paid, rejected}-{bg, fg, dot}`.
- Type: `--font-sans` (system), `--text-xs` 11.5 to `--text-2xl` 24 px. Space: `--space-1` (4 px) to `--space-10`.
  Radius `--radius-sm|md|lg|xl`, shadow `--shadow-sm|md|lg`, focus `--ring`.
- The older names (`--surface`, `--accent`, `--accent-tint`, `--text-muted`, `--warning-text`, …) still work and map to
  these, so screens written with them get the new look.

All text meets WCAG AA contrast; a status always shows its word, never colour alone.

Light and dark: `index.html` sets `data-theme` before the first paint from the person's choice (or the system's);
`Theme` in `ui-kit.js` wires the top bar's button and stores the choice. Every colour has a dark value in `tokens.css`,
so a screen needs no rule of its own.

## The menu

`Home · Plan · Stores · Buy · Approvals · Pay · Masters · Admin`, every screen in exactly one group. `ui/js/nav.js`
builds the groups from the catalog in `index.html`: an item with `data-needs` is shown only to a role that holds one of
its permissions, and a group with nothing in it is not shown. Add a screen by putting its item in the catalog with its
`data-section`, `data-route` and `data-needs`.

## One page for every role

A page's title, tabs, columns, cards and sections are the same for every role; only the actions differ. A permission
never removes a column or a section: the column stays and its cell shows who may act in one quiet line, and a section
a role cannot use keeps its heading with one line saying who it is for. An action a role cannot take is not shown as a
dead button — the reason stands where the button would be. Use the existing `UI.callout("info", "Read only", …)` and
`cell-muted` vocabulary, not new wording per page. Never invent data the API did not return to fill a gap; the section
says the figure is unavailable.

## Components

| Need | Use |
|---|---|
| Page title, one-line description, actions on the right | `<div class="page-header page-header-row"><div><h1>…</h1><p>…</p></div><div class="page-actions">…</div></div>` |
| Buttons | `.btn` (secondary), `.btn-primary` (one per screen), `.btn-danger`, `.btn-ghost`, `.btn-sm`, `.btn-lg`; group in `.btn-row` |
| Status | `statusBadge(status)` (badges.js) picks the tone; by hand: `<span class="badge badge-held">Blocked</span>` |
| A list | `.table-wrap` > `table.data-table` with `id="tableWrap"` on list pages: sticky header, search box, Export, phone cards |
| Figures in a table | right-aligned by themselves (`UI.enhanceTables`); force with `class="num"` |
| Filters above a list | `.tabs` > `button.tab` (`.active`, `<span class="count">`) |
| Card | `.panel` with `.panel-title` |
| Form | `.form-grid` of `<label>Text<input></label>`; `.help` under a field; `.form-actions` for the buttons |
| A document page | `UI.backLink(href, label)`, `<h1>`, a facts line, `FlowStrip.forX(doc)` (its "Now:" band is the next step), then `.doc-layout` > `.doc-main` (actions first, lines, `UI.totals`) and `.doc-side` (`UI.facts`, `UI.approvalSteps`, history) |
| A hold, an error, a tip | `UI.callout("warning" \| "danger" \| "info" \| "success", title, html)`: say what happened and what to do |
| Empty list | `.empty-next` with `<strong>No … yet.</strong><br>Next: …` |
| Short confirmation | `UI.toast(text, "success")` |
| Home screen work | `.start-here`, `.todo-group` > `.todo-head` + `a.todo-row` (`.sub`, `.go`) |
| A status in the new vocabulary | `UI.pill(text, "draft" \| "waiting" \| "done" \| "blocked" \| "info" \| "ai")` |
| A key figure, a card | `UI.kpi({label, value, sub, href})`, `UI.card({title, sub, body, actions, foot})` |
| Where a case is | `UI.stageStrip({stages: [{name, meta, state, href}], note})` |
| The rule behind a calculated figure | `UI.why({title, rule, rows, note})` — the rule and its version, never a confidence percentage |
| One AI suggestion (never applied by itself) | `UI.aiCard({title, text, evidence, acceptId, dismissId})`, then wire the two buttons |
| The one action bar of a screen | `UI.decisionBar({note, actions})`; never also at the top, never a fixed footer |
| The side panel of a record | `UI.tracePanel({title, rows})` |
| A page with several jobs | `UI.tabs(id, [{key, label, count, hot, html}], active)`: the first tab is the job the person came for; an empty tab is left out; every panel stays in the page, so ids and wiring do not change. `UI.showTabOf(el)` opens the tab an element sits in |
| Nothing / loading / broken | `UI.emptyState({title, text, actions})`, `UI.loadingState()`, `UI.errorState({title, text})` |
| A section a role cannot use | keep the heading and add one `cell-muted` line naming who it is for (never drop the section) |

## A new screen, step by step

1. Add the view in `ui/js/views/`, the route in `router.js`, the menu item in `index.html` (with `data-needs`).
2. Start with the page header; put the one primary action there or in the first card.
3. Lists: `id="tableWrap"` and the route in `ExportList.NAMES` give search, Export and phone cards.
4. Documents: the layout above. What the person must do goes at the top of `.doc-main`.
5. Write errors in words, with the next step. Keep ids, labels and button texts stable: tests and evals use them.
6. Check at 1440 and 390 px wide: no sideways scroll, no raw codes.

## Admin app, emails and no-login pages

- `frontend/src/index.css` holds the same tokens for Tailwind (`bg-primary`, `text-muted-foreground`, …); use the
  components in `frontend/src/components/ui/`.
- The admin app has the light and dark themes too, and shares the person's choice with the main app (the `procureos_theme` key). Its header carries the automation state and the emergency stop (`components/kill-switch.tsx`); words that come from the server's plan texts go through `lib/words.ts` (`plainWords`).
- Emails: `platform/email_layout.py`. Plain-text emails get the branded HTML version automatically
  (`emails.send_linked_email`, `notifications.notify`); build richer ones with `wrap()` and `button()`.
- Pages opened from an email without signing in: `platform/link_pages.page(title, body)`, with the classes listed in
  its docstring.

## Shared helpers added in the release fixes

| Need | Use |
|---|---|
| A failed read, in the server's words | `API.getJSON` throws an Error with `status`, `detail` and `permission`; a 403 renders `UI.noAccess({ what, error })` |
| India's business date | `businessToday()` and `businessDate(days)` (never `new Date()` for a business date) |
| Stored terms as words | `Terms.payment(code)` and `Terms.delivery(code)` |
| Money in a sentence the server wrote | `tidyMoney(text)` (`₹ 960.00` reads `₹960.00`) |
| The "Now:" line under the flow strip | `FlowStrip.noteHtml(text)`; the one vocabulary lives in `flow-strip.js` |
| Tabs by keyboard | `UI.tabs`: Left and Right move between tabs, Home and End jump |
| Contrast | `design/tools/contrast_check.py` checks every text, link, pill, placeholder and input edge pair in both themes |
