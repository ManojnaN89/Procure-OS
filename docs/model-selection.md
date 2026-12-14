# Model selection

Checked on 6 Nov 2026 with the project's own keys, using synthetic data only. Re-run `python scripts/model_eval.py` whenever models, limits or test sets change.

## What each provider gives us

| | Groq (free plan) | NVIDIA (free trial, build.nvidia.com) |
|---|---|---|
| Limits | Per model: **1,000 requests a day, 8,000 tokens a minute**, about 30 requests a minute. The tiny models differ (allam-2-7b: 7,000 a day, 6,000 a minute). Sent back in `x-ratelimit-*` headers | Not published. Forum posts say 30 to 40 requests a minute for the whole key. No headers sent, so we pace conservatively at 30 |
| Models that answer for our key | gpt-oss-120b, gpt-oss-20b, qwen3.8-27b (was "over capacity" once), allam-2-7b, gpt-oss-safeguard-20b | About 9 of 84 listed: nemotron-3-ultra-550b, nemotron-3.5-super-vl-120b, nemotron-3-nano-omni-30b, nemotron-3.5-lightning-30b, nemotron-3.5-bolt-e4b, laguna-xs-2.1, step-5-preview, mistral-large-4, muse-glimmer-30b. Many others return 404 "not found for account" or time out |
| Allowed use | Development. Production on the free plan is not realistic because of the limits | **Prototyping and testing only.** Production needs a paid NVIDIA AI Enterprise licence. Prompts may be used by NVIDIA, so synthetic data only |

Consequence: both free tiers are for building and testing. Before any real client data or pilot, choose a paid plan (Groq Developer tier, or another provider) and check its data terms. No route may depend only on the NVIDIA trial (a test enforces this).

## How the gateway stays inside the limits

- It paces each model to **90% of its limit** for requests a minute, tokens a minute and requests a day. Groq limits are per model; NVIDIA models share one bucket.
- It counts input plus the reserved answer length, then replaces the estimate with the real count.
- It trusts Groq's own remaining-token headers, and waits as long as `Retry-After` says after a 429.
- A person at a screen waits at most 45 seconds for room; a background job can pass `max_wait` and wait longer. If the wait would be longer, or the day's quota is gone, it moves to the next model.
- In practice one Groq model handles about 10 small reads a minute, so a batch of documents is spread across gpt-oss-20b and gpt-oss-120b, which have separate budgets.

## Results on our own jobs

Score is the share of checked fields that are exactly right. Time is per call without waiting for limits. The test sets are small (3 quotes, 2 invoices, 7 replies, 6 item mappings, 5 agent turns, 6 blocked invoices), so most good models reach the ceiling. The Phase 1 test sets (30 or more per job) will separate them.

| Model | Quote | Invoice | Reply | Mapping | Agent | Reason | Speed | Notes |
|---|---|---|---|---|---|---|---|---|
| Groq gpt-oss-120b | 0.94 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 0.4 to 1.2 s | Best all-round |
| Groq gpt-oss-20b | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 0.3 to 0.8 s | One agent turn of five failed (it tried a native tool call); prompt changed, to be re-checked |
| Groq qwen3.8-27b | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 0.1 to 4 s | Perfect, but a preview model and was over capacity once |
| NVIDIA laguna-xs-2.1 | 0.97 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 0.3 to 2.7 s | Fast and accurate; best NVIDIA model |
| NVIDIA nemotron-3-ultra-550b | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 2 to 14 s | Strongest, slow (long thinking) |
| NVIDIA nemotron-3-nano-omni-30b | 1.00 | 1.00 | 1.00 | 1.00 | 0.80 | 1.00 | 1 to 11 s | Slow for its size |
| NVIDIA nemotron-3.5-super-vl-120b | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1 to 26 s | 1 of 3 quotes and 1 of 2 invoices gave no valid answer |
| NVIDIA nemotron-3.5-bolt-e4b | 1.00 | 1.00 | 0.96 | 1.00 | 0.20 | 0.67 | 0.3 to 2.6 s | Reads well but cannot choose tools or reason |
| NVIDIA nemotron-3.5-lightning-30b | 0.00 | 0.00 | mixed | mixed | 0.80 | mixed | 3 to 36 s | Often returns empty text for JSON requests: not usable |
| NVIDIA step-5-preview | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | slow | Empty answers every time: not usable |
| NVIDIA mistral-large-4 | | | | | | | | Did not finish: calls were very slow under test. Retest later |

## What we use for each job

| Task | First with an Anthropic key | Fallback order |
|---|---|---|
| Quote and invoice extraction, supplier messages, item matching, request and demand intake | Claude Haiku 5.5 (`claude-haiku-5-5`), low effort | Groq GPT OSS, Gemini 2.5 Flash, NVIDIA |
| Assistant, recommendations, negotiation, need check, planning, award and sourcing notes | Claude Sonnet 5.5 (`claude-sonnet-5-5`), medium effort | Groq GPT OSS, Gemini 2.5 Flash, NVIDIA |

Set company credentials, routes and the monthly budget under **Configuration → AI Models**.
Company routes and keys take precedence over `MODEL_ROUTES` and provider keys in the development environment.
`MODEL_ROUTES` overrides the built-in routes. `MODEL_LIMITS` overrides provider limits.

Claude uses [JSON schemas for structured steps](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
and can cache long system instructions. Sonnet uses Anthropic's
[server-side fallback](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback) when the SDK
supports it. The gateway also has its own provider fallback list.

## Prices and the monthly budget (task 11a.6)

Prices are in `data/reference/model_prices.csv`: one row per provider, model and the date the price took effect, in US
dollars per million input and output tokens (and per 1,000 web searches, `usd_per_1000_searches`), with the plan, where the price was read and when. The development rates specified for Claude are **$0.10 input / $0.50 output** for Haiku 5.5 and
**$2 input / $10 output** for Sonnet 5.5, per million tokens. The existing free-tier rows are zero.
`MODEL_PRICES` in `.env` adds rows. Each call's cost is calculated in Decimal and saved on `model_call.cost_usd`.
The usage includes any provider fallback attempts reported by Anthropic. Cache reads and writes use
[Anthropic's documented rates](https://platform.claude.com/docs/en/about-claude/pricing).

An administrator can set a monthly AI budget in US dollars. The gateway checks the estimated cost before each call.
At 80% of the budget, administrators receive a warning. At 100%, AI stops for the company and each step uses its usual
coded handling. The AI Models page shows calls and cost by provider and task for the current business month.

## What is stored about a model call (task 11a.4)

- Prompts and raw model answers are **not** stored. `model_call` keeps the request hash, the prompt version, tokens,
  web searches, cost, time, outcome, the count of masked values, and what the call belonged to: the agent run, the capability, the
  person, the workflow and the document an AI step read.
- `agent_step` keeps the agent's decisions and the tool results (the company's own data, in its own database).
- `model_cache` keeps answers to identical prompts at temperature 0, so the same reading is not paid twice. It is to be
  emptied after 30 days (a trimming job is not built yet).

## Web search (cost recipe, step `driver_move`)

`Gateway.search` is the one call that uses a tool: Anthropic's `web_search` server tool, on the Claude entries of the step's route only (Groq, Gemini and NVIDIA go through the OpenAI-compatible adapter and cannot search; there is no fallback to them). A route with no Claude model gives "no data", not an error. The answer's format is asked for in the prompt and checked in code. Search is billed per search on top of tokens: the response's count of searches is saved on `model_call.web_searches` and priced at `usd_per_1000_searches` ($10 per 1,000 for the Claude rows, Anthropic's published price for the [web search tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool#usage-and-pricing)), so `cost_usd` and the monthly budget include it. Before a search call the budget check assumes the call's most searches (`max_uses`). Each driver is searched once per ISO week and month asked about, shared by all items, and a call is limited to three searches.

## Open points

- Choose the paid plan or provider for the pilot, and check its data terms with the client.
- Build the 30-item test sets in Phase 1 and re-run the evaluation. Today's sets cannot rank models that are all near 100%.
- Re-check qwen3.8-27b and mistral-large-4 when they are stable.

Sources: Groq [rate limits](https://console.groq.com/docs/rate-limits) and [models](https://console.groq.com/docs/models); NVIDIA [NIM FAQ](https://forums.developer.nvidia.com/t/nvidia-nim-faq/300317), [General FAQ](https://docs.api.nvidia.com/nim/docs/product) and forum posts on the [40 requests a minute limit](https://forums.developer.nvidia.com/t/request-for-nvidia-nim-api-rate-limit-increase-40-200-rpm/375340). Limits on our own key were read from the live response headers.
