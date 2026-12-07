# UI guide

The main app (`ui/`) uses the Enterprise suite direction: a shell bar, collapsible work areas, framed panels and
compact tables. Use the tokens and components below. Inter is served from `ui/vendor/inter`.

## Stylesheets (`ui/css/`, loaded in this order)

| File | Holds |
|---|---|
| `tokens.css` | every colour, size, space, radius and shadow, as CSS custom properties |
| `base.css` | reset, type, links, focus ring, helpers (`.num`, `.muted`, `.mono`, `.sr-only`) |
| `layout.css` | the shell (side menu, top bar), `.page`, `.page-header`, `.doc-layout` |
| `components.css` | buttons, badges, cards, tables, forms, tabs, flow strip, callouts, My work, timeline, toasts, dialogs |
| `kit.css` | cards, status pills, tables, stage strips, record panels, inline insights, decision bars and empty, loading and error states |
| `assistant.css` | the assistant, floating panel, agent trail |
| `focus-mode.css`, `auth.css`, `motion.css` | focus mode, sign-in, animations |
| `responsive.css` | tablet and phone (menu drawer below 900 px, list cards and the receive screen below 600 px) |

## Tokens

- Colour roles: `--color-bg`, `--color-surface`, `--color-border`, `--color-text`, `--color-text-secondary`,
  `--color-text-muted`, `--color-primary` (#0F6F6B), `--color-success | warning | danger` with `-soft` and `-text`.
- Document status, one tone each: `--status-{draft, waiting, approved, sent, received, held, paid, rejected}-{bg, fg, dot}`.
- Type: `--font-sans` (system), `--text-xs` 11.5 to `--text-2xl` 24 px. Space: `--space-1` (4 px) to `--space-10`.
  Radius `--radius-sm|md|lg|xl`, shadow `--shadow-sm|md|lg`, focus `--ring`. Compact rows use `--row-h` (32 px).
- The older names (`--surface`, `--accent`, `--accent-tint`, `--text-muted`, `--warning-text`, …) still work and map to
  these, so screens written with them get the new look.

All text meets WCAG AA contrast; a status always shows its word, never colour alone.

Light is the default. The shell and supplier portal read the saved theme before the first paint. The top-bar toggle
remembers the choice in the browser. Use `--color-bg` for the canvas, `--color-surface` for standard panels,
`--color-surface-panel` for side panels, and `--color-surface-raised` for dialogs and menus.
Use `--color-hover`, `--color-selected` and `--color-selected-hover` for rows. Use `--color-chart-1` through
`--color-chart-5` for chart series and `--color-chart-grid` for grid lines.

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

The reusable Enterprise suite API is documented at the top of [ui-kit.js](../ui/js/ui-kit.js).

| Need | Use |
|---|---|
| Page title and actions on the right | Put `UI.pageActions(primary, secondary)` inside `.page-header.page-header-row`. The primary button stays visible. Secondary actions sit under More. |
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
| Action confirmation | `UI.actionToast({outcome, number, next, href, detail})` names the outcome and uses the API’s next step, owner and created documents. `UI.toast(text, kind, href)` supports a link and announces the message without moving focus. |
| Document number | `UI.documentNumber(number, {href, location})` adds the type, icon and series tooltip. Use `UI.documentText(text)` for document numbers in plain-text sentences. |
| Home screen work | `.start-here`, `.todo-group` > `.todo-head` + `a.todo-row` (`.sub`, `.go`) |
| A status in the new vocabulary | `UI.pill(text, "draft" \| "waiting" \| "done" \| "blocked" \| "info" \| "ai")` |
| A key figure, a card | `UI.kpi({label, value, sub, href})`, `UI.card({title, sub, body, actions, foot})` |
| A row of linked figures | `UI.kpiStrip(items, label)` with one item per work queue |
| Instant filters | `UI.filterSelect({label, name, options, value})`, `UI.periodSelect(options, value)` or `UI.filterDateField({label, name, value, max})` inside a form, then `UI.bindFilters(form, {panel, onChange})` |
| A worklist or report | `UI.dataTable(options)` followed by `UI.bindTable(root, callbacks)`. Pass raw values for sorting and use server permission flags for selectable rows and actions. |
| A record preview and an object page | `UI.openPreview(host, options, {opener})` opens the shared dialog. Pass `owner`, `amount`, `nextStep`, `facets`, `items`, `insight`, `activity`, `footer` and `href`. `UI.refreshPanel(panel, options)` updates it in place. Use `UI.objectHeader(options)` on the full record. |
| Evidence and activity | `UI.insight({summary, details, recommendation})` puts the reason in view, with More for supporting detail. `UI.stockInsight(record)` uses the engine’s stock and demand figures. Use `UI.timeline(items)` for activity. Panels show the last three entries. |
| Form sections and validation | `UI.formSection(title, body)`, `UI.formActions(options)`, and `UI.fieldError(input, message)` |
| Where a case is | `UI.stageStrip({stages: [{name, meta, state, href}], note})` |
| A full record page (MRP run, purchase request) | `UI.loadStyles("/css/record-page.css", ...)`, then `.rec-page` > `.card.rec-head`, `UI.recordTrail({title, sub, label, steps: [{name, href, done, who, lines}], now})` (each step says what happened, what it waits for, or what will happen), `.rec-cards` of `UI.recordFigure(label, value, sub, tone)`, `.card.rec-summary`, and `.rec-chev` / `.rec-work` rows for a line's working |
| The rule behind a calculated figure | `UI.why({title, rule, rows, note})` — the rule and its version, never a confidence percentage |
| One AI suggestion (never applied by itself) | `UI.aiCard({title, text, evidence, acceptId, dismissId})`, then wire the two buttons |
| Record actions | `UI.decisionBar({note, actions})` groups actions and inputs. In a record panel it sits in the sticky footer beside Open full page. |
| The side panel of a record | `UI.tracePanel({title, rows})` |
| A page with several jobs | `UI.tabs(id, [{key, label, count, hot, html}], active)`: the first tab is the job the person came for; an empty tab is left out; every panel stays in the page, so ids and wiring do not change. `UI.showTabOf(el)` opens the tab an element sits in |
| Nothing / loading / broken | `UI.emptyState({title, text, actions})`, `UI.loadingState()`, `UI.errorState({title, text})` |

### Instant filters

Place controls outside the results panel and bind them once. Selects and chips apply on change. Dates apply on change or
blur once the range is valid. Search applies after 300 ms. Filter bars have no Apply button.

```js
UI.bindFilters(form, {
  panel: results,
  read: () => UI.readFilterRange(form, { display: true }),
  onChange: async (values, { isCurrent }) => {
    Router.rememberFilters(values);
    const data = await load(values);
    if (isCurrent()) results.innerHTML = render(data);
  },
});
```

Omit `read` for ordinary named controls. For text dates, use `data-filter-date` and `UI.filterDateText(iso)`.
`UI.bindFilters` skips unchanged values and dims the results while a request is pending.
`Router.rememberFilters` updates the hash without navigating. Pass `null` to remove a parameter.
Use `UI.bindFilterChips(root, onChange)` for `UI.filterChips` and `UI.bindSearch(input, onChange)` for standalone search.
For a saved view that sets controls in code, call the binding's `sync()` after setting the values.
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
