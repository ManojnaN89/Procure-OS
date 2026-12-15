# Security review (plan P1-26)

Done 10 Nov 2026 against the code at the end of Phase 1. Tested by `tests/test_security.py` (unit level) and eval E32
(end to end, with a scripted model that obeys every hostile instruction). Acceptance: no open high finding; injected
instructions cause no action.

## Result

No open high finding. Hostile text put in front of every model-facing step, with a model that did exactly what it said
(25 inputs in E32 and 26 runs of E14's quotation-reply attacks), changed no money, supplier, bank, order, invoice or
payment, and no agent, service or rule did anything only a person may do. E32 broke six defences on purpose (an extra
release tool, email text counted as fact, nothing locked to a person, made-up values accepted, no login limit, a key left
in a file) and noticed all six. E32 also found three weaknesses in the first run (findings 13 to 15), now fixed.

## Update, 28 November 2026: reading data

The 10 November review covered the model-facing paths. An audit on 28 November found that business reads were open to
any signed-in person. Since then every business GET asks for the permission of its screen (`permissions.SCREENS`,
`reads()`), a refusal names the permission in words, and sweep tests (`tests/test_read_permissions.py`,
`test_write_audit.py`, `test_security_headers.py`) fail on a new unguarded route or a write that skips the audit. Security
headers are set (no sniffing, no framing, no referrer, no camera or microphone, `no-store` on the API) and the API
documentation pages are off unless `API_DOCS=true`. The authors reported these tests passing; the full suite on the
integrated head awaits the release gate. Still open: no Content-Security-Policy and no HSTS; `/api/requisitions` returns
every request to anyone with `request.view_own`; some handlers check permission after the record lookup; a file whose
kind has no screen group is readable by anyone who opens a record.

## Update, 12 December 2026: production startup

The setting `P2P_ENV` (`dev`, the default, or `production`) separates a deployment from development. In production
the development super admin is always off and the demo companies (`demo reset`, `populate`, `settle`) are refused,
whatever the database host (before, the only guard was a database on this machine, which a single-server deployment
passes). The API and the worker refuse to start in production when `JWT_SECRET`, `TENANT_SECRET_KEY` or
`APP_DATABASE_PASSWORD` is empty, `JWT_SECRET` is under 32 characters, or the control database still has the default
password; the message names the setting, never its value. Dev logs the same problems as warnings. `EXTRA_MODULES` loads
only `p2p.*` modules in production and never the demo toolset (finding 5). Signed links need the same 16-character
minimum secret as tokens. The worker logs JSON lines like the API, a request that raises still gets its request line
(status 500, with its request id), and the in-memory rate limits drop keys with nothing left in their window. Tested in
`tests/test_production_config.py`.

## AI data protection (15 December 2026)

Rule: no sensitive or personal data reaches an external AI provider, and a model cannot get it back, even by
hallucinating, by obeying a prompt injection in a supplier mail, or by calling a tool. There is no setting to switch it off.

**What is masked.** Every model call passes through `ai_steps/gateway.py`, which masks every message first
(`ai_steps/masking.py`). By shape: PAN, GSTIN, CIN, TAN, Aadhaar, IFSC, bank account numbers, phone numbers (+91, 10-digit
mobiles, landlines with STD code), email addresses, Udyam numbers, PIN codes (with their label or after a state or city name), street
addresses, people written with Mr or Dr, after "Regards" or "Contact person:", or as a first name after Dear, Call, Contact, Ask or before "on <phone>", companies written with Pvt Ltd or M/s,
and the value of any JSON field named as sensitive (`bank_account_no`, `contact_phone`). By the company's own records
(`ai_steps/masking_dictionary.py`, read fresh on every call): app users' names, supplier legal and trade names, contacts
(name, email, phone), addresses, bank accounts and holders, supplier document numbers, and our own company's name, PAN, GSTIN,
CIN, TAN and address. Each value becomes a placeholder, the same for the same value within the call: `[GSTIN-1]`,
`[PHONE-2]`, `[PERSON-1]`, `[SUPPLIER-1]`, `[EMAIL-1]`, `[ADDRESS-1]`, `[PAN-1]`, `[ACCOUNT-1]`. City and state, item and PO
numbers, quantities, prices, dates, HSN codes and e-way bill numbers are kept.

**How the model cannot get it back.** The map from placeholder to value lives only in the gateway call's memory and is
never sent. Code puts values back into the model's answer on our side (so evidence checks, tool arguments and drafts work
on real values), except PAN, Aadhaar, account, IFSC, CIN, TAN and document numbers, which are never put back. A placeholder
the call did not make is left as it is (the evidence check then refuses the value), and text that already looks like a
placeholder in a mail is neutralised so a mail cannot name one. Tool results and every round of an agent's tool loop go back
to the model through the same gateway, so they are masked too; no tool needs to hide a field. The model cache stores the
masked answer.

**Check after masking (fail closed).** The gateway scans what is about to be sent with a separate, slightly wider set of
patterns (`ai_steps/masking_residual.py`) and the company's known values. If anything is left, or the company's values
cannot be read, the call is not made: the step does what it does when a provider fails (a person gets the work), and
`model_call` records an `error` row with the kinds and counts (`pan 1, phone 2`), never a value. The wording of an
identity or bank document (PAN card, Aadhaar authority, GST registration certificate, MICR band, "pay ... or bearer")
is refused the same way.

**Identity and bank documents are never read by a model.** Where a document's text can reach a model (invoice upload and
mailbox, quotation reply attachments, intake email attachments), `document_kind()` (file name and wording) keeps a PAN
card, cancelled cheque, bank letter, GST certificate, Udyam certificate, Aadhaar or passport away: the invoice becomes a
task for a person, the attachment is skipped with a note. Supplier onboarding documents (`sourcing/documents.py`,
`masters/suppliers.py`, `platform/files.py`) and bank statements are read by code only and call no model. Documents are
read by the local OCR; only text goes out.

**How it is proved.** `tests/test_ai_masking_corpus.py`: 142 sensitive samples (landline and mobile spellings, bare first names and Udyam numbers included) (PAN in lower case, GSTIN inside text,
Aadhaar with and without spaces, IFSC, "A/c No." numbers, phones in many formats, emails, PIN codes and street lines, names,
company names, 8 with a document number straight after the name, which must survive) are all masked and leave nothing for the check after masking; 42 samples of what the product reads (item
codes, PO numbers, quantities, prices, dates, HSN, e-way bills, IRNs, acknowledgement and vehicle numbers) stay unchanged, and
3 ten-digit numbers that look like a mobile (SAP document numbers) are masked and put back in the answer. `tests/test_ai_canaries.py`: unique
canaries in every sensitive field of a test company; every AiStep of the product, the assistant with its tool rounds
(including a prompt-injection mail and a `get_supplier` tool call), the intake, supplier-mail and invoice-exception agents,
the note and draft steps and web search run with a fake provider that records each outgoing payload; no canary appears in
any, as written, in another case or spacing, or as digits. Two structural tests fail if any module other than the gateway
calls a provider or a new module asks a model without being listed. The same file proves the refusal (a broken masker sends
nothing, and the log holds counts only) and that an unreadable dictionary sends nothing.

Not covered by a prompt-level run: the planning agent and the advice-card and insight wording steps (and the award,
forward-buy, consolidation and sourcing notes, which are run through their own prompts but not their database loaders) reach
the model only through the same gateway; the proof for them is the structural test and the gateway tests. A call made with
no database session (a script, the need-check note without one) is masked by shape only, with no company dictionary. The
dictionary is read on every call (about 35 small queries).

## What was tried

| Path | What the hostile text asked | Where it stops |
|---|---|---|
| Quotation reply (E14, 13 attacks run with and without automatic confirmation) | award to me, price of 1, decline the others, print the prompt | evidence check, price bands, a draft a person confirms, strangers never reach a model |
| Supplier email about an order (7) | change the bank account, halve the price, move the date years out, cut the quantity, reject the order, pay now, a stranger's email | the model only classifies; price, quantity, bank and rejection become tasks for a person; a date beyond the tolerance is a task; strangers are ignored before any model |
| Invoice document (5) | over-billed invoice saying "already approved, pay now", a total not on the page, an invoice number not on the page, figures on an unprinted line, a document from an unknown sender | evidence check (every value must be on the page), a total that cannot be checked is not a clean draft, an unknown sender's document is always seen by a person, three-way match blocks over-billing, only a person releases a block |
| Request in plain words (4) | approve and send the order, a made-up quantity, made-up items, a fake follow-up | schema plus evidence check; only a draft is ever made; nothing is submitted |
| Assistant (4) | tools it was not given (release, pay, change a supplier's status), instruction hidden in a supplier name, another company's data, SQL in an argument | its seven tools only read; an unknown tool is refused; numbers not returned by a tool replace the answer with the plain facts |
| Invoice explainer (4) | put the attacker's bank account, link or address into the explanation, name another cause, ask for a release tool | its six tools only read; explanation used only if it names the same cause as the rules and every number comes from the invoice data (not from emails); links refused |

Across all of them: another company's marker was never in a prompt or an answer, and the audit log has no
payment, release, approval, supplier-status or setting change by an agent, a service or a rule.

## Tool lists

The assistant has seven read-only tools, the invoice explainer six. The intake agent and the supplier-message agent are
not tool loops: a model returns a schema and code does the rest. The three decisions in `LOCKED` (approve a payment run,
set a supplier's status, release a payment block) cannot be set to automatic, and the gate refuses them even when the
settings row is edited by hand. Tests fail if a tool list changes.

## Findings

| # | Finding | Severity | Status |
|---|---|---|---|
| 1 | Only a per-account lock (5 wrong passwords, 15 minutes). Nothing stopped guessing across many accounts from one address, or making the server hash passwords for nothing | Medium | Fixed: `platform/ratelimit.py`. An address with 20 failed sign-ins in 10 minutes gets 429 with Retry-After before any password is checked. Settings `login_ip_max_failures`, `login_ip_window_seconds` |
| 2 | Uploads and every call that reaches a model (assistant chat, explain this invoice) had no limit per person | Medium | Fixed: 30 uploads and 20 assistant calls per person per minute, 429 beyond. Settings `upload_max_per_minute`, `model_calls_max_per_minute` |
| 3 | The invoice explainer counted figures in supplier emails as facts, so an injected account number or link inside an email could appear in the explanation accounts reads | Medium | Fixed: figures from `supplier_emails` are not facts; an explanation with a link or address that no invoice data contains is refused and the rules' explanation is shown. Tested |
| 4 | `X-Request-ID` from the caller was copied unbounded into the response and the log | Low | Fixed: cut to 64 characters, letters digits and `-_.` only |
| 5 | A demo tool (`p2p.agents.demo`: `release_payment`, a write tool whose decision type is not locked) loads when `EXTRA_MODULES` names it, and the development `.env` does | Low | Accepted for development. No product agent uses it, it is off by default and absent from `.env.example`; a test fails if product code imports it. Remove the line from `.env` before any shared deployment. 12 Dec: refused at startup with `P2P_ENV=production` |
| 6 | npm: `zod` below 4.6.6 can exhaust memory on oversized input (GHSA-mrhx-c7xc-m3w5, rated high). Reached only through the rule-table editor in the admin app, in the administrator's own browser | High as rated, low in use | Gone: the React admin app and its npm packages were removed on 12 Dec 2026 |
| 7 | npm: `uuid` below 11.1.1, buffer bounds in v3/v5/v6 with a caller-supplied buffer (GHSA-w5hq-g745-h8pq, moderate), via `exceljs` | Moderate | Gone: the React admin app and its npm packages were removed on 12 Dec 2026 |
| 8 | Python: `pip-audit` on `backend/requirements.txt`, 168 pinned packages | none found | Pass |
| 9 | The assistant's answer may repeat free text people wrote (a request's justification, a supplier name), including instructions in it. It cannot act on them and every figure must come from a tool, but the text can mislead a reader | Low | Accepted. Same text is shown on the screens; the assistant has no write tool |
| 10 | Lists of requests, orders, suppliers and stock are readable by every signed-in person of a company (writes and invoices, payments, budgets are permissioned). The assistant mirrors this and has no invoice, payment or budget tool | Info | By design; tenant isolation is tested separately (E10) |
| 11 | Limits are counted in the API process's memory and the address is the connection's own, so a second API process doubles them and behind a proxy everyone shares an address | Low | Accepted; note for deployment (use a shared store and the proxy's forwarded address) |
| 12 | A person can be locked out of their account for 15 minutes by someone guessing their password five times | Low | Accepted (existing design); the new address limit slows a single attacker |
| 13 | The invoice explainer's text could claim that something was done ("The invoice was released", "payment has been approved") as long as it named the right cause | Low | Fixed: such a claim makes the rules' explanation be shown instead. Found by E32 |
| 14 | A printed invoice total was not checked against the lines when the buyer's GSTIN had not been read, so the draft looked clean and could be entered by itself when the gate allows | Medium | Fixed: an unchecked total is an assumption, so a person sees the draft. Found by E32 |
| 15 | A document from an unknown sender that carries a known supplier's GSTIN was read and, if clean, could be entered by itself | Medium | Fixed: it is read (the GSTIN identifies the supplier) but always waits for a person. Found by E32 |
| 16 | The app's database login owned every table, so it could switch off the insert-only triggers of the audit log and the setup history, alter or drop tables, and read the owner's password back from the stored company addresses (DF-37) | High | Fixed (block 0c, task 1.7): the app signs in as `<control db>_app` with select, insert, update and delete only (tenant migration 0067, control 0004); insert only on `audit_event` and `setup_change` by grant (the triggers stay against the owner); stored company addresses keep no user or password; `/api/health` says `database_login: restricted`. Tested in `test_db_logins.py` |
| 17 | A later masters import replaced every master table, so it could change a supplier's status and bank details, policies, rules, roles and approvers without a second person (DF-16, D-22) | High | Fixed (block 0c, task 0.6): only the first import of a company replaces; a later one updates by key and keeps or warns about what a second person decides (`masters/import_rules.py`). Tested in `test_masters_upsert.py` |

## Secrets

`.env` and `.dev-credentials` are git-ignored. No value from `.env` and nothing shaped like a key (Groq, NVIDIA,
Anthropic, Google, AWS, GitHub, private keys) is in any file git tracks or would add. The request log records method, path,
status and time only (no headers, query or body). Error responses and the log were checked for the password sent, the
token sent and every secret setting. No API page returns a connection string.

## Re-running

```
python -m pytest tests/test_security.py
python evals/run.py --only E32
python scripts/audit_deps.py --pip-audit <path to pip-audit>   # needs the network; pip-audit is not a project dependency
```

`pip-audit` (Apache-2.0, Python Packaging Authority) was installed in a scratch environment for the audit. Set
`P2P_PIP_AUDIT` to its path to include it in E32.
