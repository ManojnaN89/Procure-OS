"""Model gateway: one interface, complete() and extract(), over several providers.

The model for each AI step comes from configuration, never from the step's code. A call is retried with backoff on
rate limits and provider errors, then sent to the next model in the step's route list. Every call is logged with
tokens, cost, time and outcome; identical prompts at temperature 0 are answered from a cache. A refusal is final.
Before anything else, every message is masked (ai_steps/masking.py): nothing sensitive or personal (PAN, GSTIN, Aadhaar,
bank details, phones, emails, addresses, names and whatever else the company's records know) reaches a provider; the answer
is put back into real values on our side only. A last check (masking_residual.py) refuses to send anything that still
holds a sensitive value, and the log row records the refusal, never the values. The call's log row counts what was masked.
"""

import hashlib
import json
import random
import re
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import trace
from p2p.ai_steps import costs, masking_residual, model_config, model_routes
from p2p.ai_steps.adapters import (
    FIXED_SEED,
    Adapter,
    AnthropicAdapter,
    BadRequest,
    InvalidOutput,
    Messages,
    ModelError,
    ModelRefusal,
    ModelTokens,
    OpenAICompatAdapter,
    RateLimited,
    RawResponse,
    SearchHit,
    ServerError,
)
from p2p.ai_steps.limits import Limits, QuotaExhausted, RateLimiter, estimate_tokens
from p2p.ai_steps.masking import MaskSession
from p2p.ai_steps.masking_dictionary import Dictionary
from p2p.ai_steps.masking_residual import UnsafePayload
from p2p.ai_steps.prompts import canonical_json
from p2p.config import get_settings
from p2p.formulas.calendar import business_now

OPENAI_COMPATIBLE = {
    "groq": ("https://api.groq.com/openai/v1", "groq_api_key"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "gemini_api_key"),
    "openrouter": ("https://openrouter.ai/api/v1", "openrouter_api_key"),
    "nvidia": ("https://integrate.api.nvidia.com/v1", "nvidia_api_key"),  # free trial: development and testing only
    "ollama": ("http://localhost:11434/v1", ""),
}
# Gemini's OpenAI endpoint and some hosted NVIDIA models do not expose a seed.
SEEDED_PROVIDERS = {"groq", "openrouter", "ollama"}
NVIDIA_SEEDED_MODELS = frozenset({"nvidia/nemotron-3-ultra-550b-a55b"})

DEFAULT_ROUTES = model_routes.DEFAULT_ROUTES

# What each free tier allows, measured on this key on 6 Nov 2026 (see docs/model-selection.md). Override with MODEL_LIMITS.
DEFAULT_LIMITS: dict[str, Limits] = {
    # Groq limits each model separately (checked from the response headers of this key)
    "groq/openai/gpt-oss-120b": Limits(rpm=30, tpm=8000, rpd=1000),
    "groq/openai/gpt-oss-20b": Limits(rpm=30, tpm=8000, rpd=1000),
    "groq/qwen/qwen3.8-27b": Limits(rpm=30, tpm=8000, rpd=1000),
    "groq/allam-2-7b": Limits(rpm=30, tpm=6000, rpd=7000),
    # NVIDIA publishes nothing and sends no headers; forum reports say 30 to 40 a minute for the whole key,
    # so every NVIDIA model shares one bucket.
    "nvidia": Limits(rpm=30),
}


def _traced() -> dict[str, Any]:
    """What the call belongs to (agents/trace.py): the run, capability, person, workflow and document."""
    t = trace.current()
    return {
        "run": t.run_id, "cap": t.capability, "uid": t.user_id, "wf": t.workflow_id, "ent": t.entity,
        "eid": t.entity_id,
    }  # fmt: skip


@dataclass(frozen=True)
class Completion:
    text: str
    provider: str
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: Decimal
    ms: int
    attempts: int
    cached: bool = False
    searches: int = 0  # web searches made (billed per search; `model_call.web_searches`)


@dataclass(frozen=True)
class Extraction[T: BaseModel]:
    value: T
    completion: Completion


@dataclass(frozen=True)
class Searched:
    """An answer found with the web search tool, and the pages the tool returned (the only pages it may cite)."""

    completion: Completion
    hits: tuple[SearchHit, ...]


SEARCH_RESERVE = 6  # search results make the input far larger than the prompt: the budget holds back this many times


def build_adapter(provider: str, key: str, *, timeout: float = 120.0) -> AnthropicAdapter | OpenAICompatAdapter:
    if provider == "anthropic":
        return AnthropicAdapter(key, timeout=timeout)
    return OpenAICompatAdapter(
        OPENAI_COMPATIBLE[provider][0],
        key,
        timeout=timeout,
        supports_seed=provider in SEEDED_PROVIDERS,
        seeded_models=NVIDIA_SEEDED_MODELS if provider == "nvidia" else frozenset(),
    )


def build_adapters() -> dict[str, Adapter]:
    adapters: dict[str, Adapter] = {}
    for provider in (*OPENAI_COMPATIBLE, "anthropic"):
        key = model_routes.model_key(provider) if provider != "ollama" else "ollama"
        if key:
            adapters[provider] = build_adapter(provider, key)
    return adapters


def load_routes() -> dict[str, list[tuple[Any, ...]]]:
    raw = get_settings().model_routes
    if not raw:
        return DEFAULT_ROUTES
    return {step: [tuple(entry) for entry in routes] for step, routes in json.loads(raw).items()}


def load_limits() -> dict[str, Limits]:
    """Limits per 'provider' or 'provider/model'; the most specific entry wins."""
    raw = get_settings().model_limits
    limits = dict(DEFAULT_LIMITS)
    if raw:
        limits.update({key: Limits(**vals) for key, vals in json.loads(raw).items()})
    return limits


class Gateway:
    def __init__(
        self,
        adapters: dict[str, Adapter] | None = None,
        routes: dict[str, list[tuple[Any, ...]]] | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 3,
        limits: dict[str, Limits] | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_wait: float = 45.0,
    ) -> None:
        self._injected_adapters = adapters is not None
        self._injected_routes = routes is not None
        self.adapters = adapters if adapters is not None else build_adapters()
        self.routes = routes if routes is not None else load_routes()
        self.sleep = sleep
        self.max_retries = max_retries
        self.limits = limits if limits is not None else load_limits()
        self.clock = clock
        self.max_wait = max_wait  # longest the gateway waits for room under a limit before using another model
        self._limiters: dict[str, RateLimiter] = {}

    def _limiter(self, provider: str, model: str) -> RateLimiter | None:
        """A limit named for the exact model is that model's own bucket; a provider-wide limit is shared by its models."""
        exact = f"{provider}/{model}"
        key = exact if exact in self.limits else provider
        if key not in self.limits:
            return None
        if key not in self._limiters:
            self._limiters[key] = RateLimiter(
                self.limits[key], clock=self.clock, sleep=self.sleep, max_wait=self.max_wait
            )
        return self._limiters[key]

    def _route(self, step: str, db: Session | None) -> list[tuple[Any, ...]]:
        if self._injected_routes:
            return self.routes.get(step) or self.routes["default"]
        company = model_config.configured_route(db, model_routes.task_of(step)) if db is not None else None
        if company:
            if step.endswith(".strong") and len(company) > 1:
                return [*company[1:], company[0]]
            return company
        return model_routes.environment_route(step, self.routes)

    def _adapter_for(self, db: Session | None, provider: str, clients: ExitStack) -> Adapter | None:
        """The provider's adapter: the company's own key when it set one, else the environment's."""
        adapter = self.adapters.get(provider)
        if db is not None and not self._injected_adapters and provider in model_routes.PROVIDERS:
            key = model_config.company_key(db, provider)
            if key:
                client = build_adapter(provider, key)
                clients.callback(client.close)
                adapter = client
        return adapter

    # ---- public interface --------------------------------------------------------------------

    def configured(self, step: str, db: Session | None = None) -> bool:
        """True when some model of the step's route has a key (the company's or the environment's)."""
        with ExitStack() as clients:
            for entry in self._route(step, db):
                try:
                    if self._adapter_for(db, entry[0], clients) is not None:
                        return True
                except BadRequest:
                    continue
        return False

    def complete(
        self,
        step: str,
        messages: Messages,
        *,
        db: Session | None = None,
        prompt_version: str = "",
        temperature: float = 0.0,
        max_tokens: int = 1024,
        json_output: bool = False,
        use_cache: bool = True,
        schema: dict[str, Any] | None = None,
        max_wait: float | None = None,
        _validate: type[BaseModel] | None = None,
        _repair: Messages | None = None,
    ) -> Completion:
        messages = [{**m, "content": m["content"].replace("\r\n", "\n").replace("\r", "\n")} for m in messages]
        started = time.monotonic()
        session = self._mask_session(db, step, prompt_version, started)  # the one place every prompt passes
        messages = session.messages(messages)
        masked = dict(session.counts)
        route = self._route(step, db)
        effort = model_routes.effort_of(step)
        cache_key = self._hash(
            route, messages, temperature, max_tokens, json_output, effort, schema, step, prompt_version
        )
        if db is not None:
            costs.lock_budget(db)
            try:
                costs.check_stopped(db)
            except costs.CostCapReached as exc:
                self._fail(db, step, prompt_version, None, None, 0, started, "error", str(exc), cache_key, masked)
                raise
        if db is not None and use_cache and temperature == 0:
            db.execute(text("select pg_advisory_xact_lock(hashtextextended(:h, 0))"), {"h": cache_key})
            hit = db.execute(
                text("select response from model_cache where request_hash = :h"), {"h": cache_key}
            ).scalar()
            if hit:
                done = Completion(**{**hit, "cost_usd": Decimal(0), "cached": True, "ms": 0})
                self._log(db, step, prompt_version, done, "cache_hit", None, cache_key, cost=Decimal(0), masked=masked)
                return self._restored(done, session, json_output)
        if _repair:
            messages = [*messages, *session.messages(_repair)]
            masked = dict(session.counts)
        fallback_messages = messages
        if schema is not None:
            instruction = "Reply with a single JSON object matching this schema:\n" + canonical_json(schema)
            fallback_messages = [{"role": "system", "content": instruction}, *messages]
        # the schema instruction is generated from our own classes and holds no data, so only the messages are checked
        self._refuse_if_unsafe(db, session, messages, step, prompt_version, started, cache_key, masked)
        last_error: ModelError | None = None
        attempts = 0
        provider_attempts: dict[str, int] = {}
        capped: tuple[str | None, str | None] = (None, None)  # the model the budget refused, for the log row
        with ExitStack() as clients:
            for entry in route:
                provider, model = entry[0], entry[1]
                extra = entry[2] if len(entry) > 2 else None
                try:
                    adapter = self._adapter_for(db, provider, clients)
                except BadRequest as exc:
                    last_error = exc
                    continue
                if adapter is None:
                    last_error = BadRequest(f"provider '{provider}' is not configured (no API key)")
                    continue
                limiter = self._limiter(provider, model)
                call_messages = messages if isinstance(adapter, AnthropicAdapter) else fallback_messages
                estimate = estimate_tokens(" ".join(m["content"] for m in fallback_messages)) + max_tokens
                if db is not None:
                    try:
                        reserved = (
                            estimate * 2
                            if isinstance(adapter, AnthropicAdapter) and adapter.server_fallbacks(model)
                            else estimate
                        )
                        costs.check_cap(db, provider, model, reserved)
                    except costs.CostCapReached as exc:
                        last_error, capped = exc, (provider, model)
                        continue  # the next model of the route may be free
                for attempt in range(self.max_retries + 1):
                    if limiter is not None:
                        try:
                            # waits for room under the provider's limits, or gives up on this model
                            limiter.acquire(estimate, max_wait)
                        except QuotaExhausted as exc:
                            last_error = exc
                            break
                    attempts += 1
                    provider_attempts[provider] = provider_attempts.get(provider, 0) + 1
                    kwargs: dict[str, Any] = {"extra": extra} if extra else {}
                    if isinstance(adapter, AnthropicAdapter):
                        kwargs.update(schema=schema, effort=effort)
                    try:
                        raw = adapter.chat(
                            model,
                            call_messages,
                            temperature=temperature,
                            max_tokens=max_tokens,
                            json_output=json_output,
                            **kwargs,
                        )
                    except RateLimited as exc:
                        last_error = exc
                        pause = exc.retry_after if exc.retry_after is not None else self._backoff(attempt)
                        if limiter is not None:
                            limiter.penalise(pause)
                        elif attempt < self.max_retries:
                            self.sleep(pause)
                        continue
                    except ServerError as exc:
                        last_error = exc
                        if attempt < self.max_retries:
                            self.sleep(self._backoff(attempt))
                        continue
                    except BadRequest as exc:
                        last_error = exc
                        break  # try the next model; retrying this one will not help
                    if raw.refusal or raw.finish_reason == "content_filter":
                        if db is not None:
                            refused = self._completion(provider, model, raw, attempts, started)
                            self._log(
                                db,
                                step,
                                prompt_version,
                                refused,
                                "refusal",
                                "Model declined to answer.",
                                cache_key,
                                masked=masked,
                                provider_attempts=provider_attempts,
                            )
                            if refused.cost_usd > 0:
                                costs.warn_if_passed(db)
                        raise ModelRefusal(f"{provider}/{model} declined to answer")
                    if limiter is not None:
                        limiter.observe(raw.headers)
                        actual = raw.tokens_in + raw.tokens_out + raw.cache_read_tokens + raw.cache_write_tokens
                        if actual:
                            limiter.settle(estimate, actual)
                    cache_answer = use_cache and temperature == 0
                    if cache_answer and _validate is not None:
                        try:
                            self._parse(raw.text, _validate)
                        except ValueError:
                            cache_answer = False
                    done = self._success(
                        db,
                        step,
                        prompt_version,
                        provider,
                        model,
                        raw,
                        attempts,
                        started,
                        cache_key,
                        cache_answer,
                        masked,
                        provider_attempts,
                    )
                    return self._restored(done, session, json_output)
        self._fail(
            db,
            step,
            prompt_version,
            *capped,
            attempts,
            started,
            "error",
            str(last_error or "No model is configured for this task."),
            cache_key,
            masked,
            provider_attempts,
        )
        raise last_error or ModelError("no model configured for this step")

    def extract[T: BaseModel](
        self,
        step: str,
        messages: Messages,
        schema: type[T],
        *,
        db: Session | None = None,
        prompt_version: str = "",
        max_tokens: int = 2048,
        max_wait: float | None = None,
        use_cache: bool = True,
    ) -> Extraction[T]:
        """Ask for JSON matching a Pydantic model. One repair attempt if the answer is not valid."""
        json_schema = schema.model_json_schema()
        completion = self.complete(
            step,
            messages,
            db=db,
            prompt_version=prompt_version,
            max_tokens=max_tokens,
            json_output=True,
            schema=json_schema,
            max_wait=max_wait,
            use_cache=use_cache,
            _validate=schema,
        )
        try:
            return Extraction(self._parse(completion.text, schema), completion)
        except (ValueError, ValidationError):
            repair = [
                {"role": "assistant", "content": completion.text},
                {
                    "role": "user",
                    "content": "That answer did not match the schema. Reply again with only the required JSON object.",
                },
            ]
            second = self.complete(
                step,
                messages,
                db=db,
                prompt_version=prompt_version,
                max_tokens=max_tokens,
                json_output=True,
                schema=json_schema,
                use_cache=use_cache,
                max_wait=max_wait,
                _validate=schema,
                _repair=repair,
            )
            try:
                return Extraction(self._parse(second.text, schema), second)
            except (ValueError, ValidationError):
                if db is not None:
                    self._log(
                        db,
                        step,
                        prompt_version,
                        second,
                        "invalid",
                        "The answer did not match the schema.",
                        None,
                        cost=Decimal(0),
                    )
                raise InvalidOutput("The model answer did not match the requested format.") from None

    def search(
        self,
        step: str,
        messages: Messages,
        *,
        db: Session | None = None,
        prompt_version: str = "",
        max_tokens: int = 4096,
        max_uses: int = 3,
    ) -> Searched:
        """Ask a question that needs the web: one call with the web search tool, on the Anthropic entries of the step's
        route only (the others cannot search). Never cached here (the caller keeps what it found). The reply is text in
        the shape the prompt asked for; the caller validates it and checks it against `hits`."""
        messages = [{**m, "content": m["content"].replace("\r\n", "\n").replace("\r", "\n")} for m in messages]
        started = time.monotonic()
        session = self._mask_session(db, step, prompt_version, started)
        messages = session.messages(messages)
        masked = dict(session.counts)
        self._refuse_if_unsafe(db, session, messages, step, prompt_version, started, "", masked)
        route = [entry for entry in self._route(step, db) if entry[0] == "anthropic"]
        if db is not None:
            costs.lock_budget(db)
            try:
                costs.check_stopped(db)
            except costs.CostCapReached as exc:
                self._fail(db, step, prompt_version, None, None, 0, started, "error", str(exc), "", masked)
                raise
        last_error: ModelError | None = None if route else BadRequest("web search needs a Claude model on the route")
        attempts = 0
        capped: tuple[str | None, str | None] = (None, None)
        with ExitStack() as clients:
            for entry in route:
                provider, model = entry[0], entry[1]
                try:
                    adapter = self._adapter_for(db, provider, clients)
                except BadRequest as exc:
                    last_error = exc
                    continue
                if not isinstance(adapter, AnthropicAdapter):
                    last_error = BadRequest(f"provider '{provider}' is not configured (no API key)")
                    continue
                limiter = self._limiter(provider, model)
                estimate = estimate_tokens(" ".join(m["content"] for m in messages)) + max_tokens
                if db is not None:
                    try:
                        costs.check_cap(db, provider, model, estimate * SEARCH_RESERVE, searches=max_uses)
                    except costs.CostCapReached as exc:
                        last_error, capped = exc, (provider, model)
                        continue
                for attempt in range(self.max_retries + 1):
                    if limiter is not None:
                        try:
                            limiter.acquire(estimate, None)
                        except QuotaExhausted as exc:
                            last_error = exc
                            break
                    attempts += 1
                    try:
                        raw, hits = adapter.search(
                            model, messages, max_tokens=max_tokens, max_uses=max_uses,
                            effort=model_routes.effort_of(step),
                        )  # fmt: skip
                    except RateLimited as exc:
                        last_error = exc
                        pause = exc.retry_after if exc.retry_after is not None else self._backoff(attempt)
                        if limiter is not None:
                            limiter.penalise(pause)
                        elif attempt < self.max_retries:
                            self.sleep(pause)
                        continue
                    except ServerError as exc:
                        last_error = exc
                        if attempt < self.max_retries:
                            self.sleep(self._backoff(attempt))
                        continue
                    except BadRequest as exc:
                        last_error = exc
                        break
                    done = self._completion(provider, model, raw, attempts, started)
                    if raw.refusal:
                        if db is not None:
                            self._log(
                                db,
                                step,
                                prompt_version,
                                done,
                                "refusal",
                                "Model declined to answer.",
                                None,
                                masked=masked,
                            )
                        raise ModelRefusal(f"{provider}/{model} declined to answer")
                    if limiter is not None:
                        actual = raw.tokens_in + raw.tokens_out + raw.cache_read_tokens + raw.cache_write_tokens
                        if actual:
                            limiter.settle(estimate, actual)
                    if db is not None:
                        self._log(db, step, prompt_version, done, "ok", None, None, masked=masked)
                        if done.cost_usd > 0:
                            costs.warn_if_passed(db)
                    return Searched(self._restored(done, session, False), hits)
        self._fail(db, step, prompt_version, *capped, attempts, started, "error",
                   str(last_error or "No model is configured for this task."), "", masked)  # fmt: skip
        raise last_error or ModelError("no model configured for this step")

    # ---- internals ---------------------------------------------------------------------------

    def _mask_session(self, db: Session | None, step: str, prompt_version: str, started: float) -> MaskSession:
        """The masking for one call, with the company's own sensitive values. When they cannot be read nothing is sent."""
        try:
            return MaskSession(Dictionary.load(db) if db is not None else None)
        except Exception as exc:  # noqa: BLE001 - fail closed whatever went wrong
            error = "Not sent to a model: the company's sensitive values could not be read, so nothing could be masked."
            self._fail(db, step, prompt_version, None, None, 0, started, "error", error, "", {})
            raise UnsafePayload(error) from exc

    def _refuse_if_unsafe(
        self,
        db: Session | None,
        session: MaskSession,
        messages: Messages,
        step: str,
        prompt_version: str,
        started: float,
        cache_key: str,
        masked: dict[str, int],
    ) -> None:
        """The check after masking: anything sensitive still in the text means the call is not made."""
        try:
            masking_residual.check([m["content"] for m in messages], session.dictionary)
        except UnsafePayload as exc:
            self._fail(db, step, prompt_version, None, None, 0, started, "error", str(exc), cache_key, masked)
            raise

    @staticmethod
    def _restored(done: Completion, session: MaskSession, json_output: bool) -> Completion:
        """The answer with each placeholder put back as the value it stood for (our side only; see masking.py)."""
        return replace(done, text=session.restore(done.text, json_text=json_output))

    @staticmethod
    def _parse[T: BaseModel](raw: str, schema: type[T]) -> T:
        raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL)  # some reasoning models show their thinking
        body = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
        return schema.model_validate_json(body)

    @staticmethod
    def _backoff(attempt: int) -> float:
        return min(30.0, 2.0**attempt) + random.uniform(0, 0.5)  # noqa: S311 - jitter, not security

    @staticmethod
    def _hash(
        route: list[tuple[Any, ...]],
        messages: Messages,
        temperature: float,
        max_tokens: int,
        json_output: bool,
        effort: str,
        schema: dict[str, Any] | None,
        step: str = "",
        prompt_version: str = "",
    ) -> str:
        blob = canonical_json(
            [
                step,
                prompt_version,
                route,
                messages,
                temperature,
                max_tokens,
                json_output,
                effort,
                schema,
                FIXED_SEED,
                sorted(SEEDED_PROVIDERS),
                sorted(NVIDIA_SEEDED_MODELS),
            ]
        )
        return hashlib.sha256(blob.encode()).hexdigest()

    def _success(
        self,
        db: Session | None,
        step: str,
        prompt_version: str,
        provider: str,
        model: str,
        raw: RawResponse,
        attempts: int,
        started: float,
        cache_key: str,
        cache_answer: bool,
        masked: dict[str, int],
        provider_attempts: dict[str, int],
    ) -> Completion:
        done = self._completion(provider, model, raw, attempts, started)
        if db is not None:
            self._log(
                db,
                step,
                prompt_version,
                done,
                "ok",
                None,
                cache_key,
                masked=masked,
                provider_attempts=provider_attempts,
                commit=not cache_answer,
            )
            if cache_answer:
                payload = {**done.__dict__, "cost_usd": str(done.cost_usd)}
                payload.pop("cached", None)
                db.execute(
                    text(
                        "insert into model_cache (request_hash, response) values (:h, cast(:r as jsonb)) on conflict do nothing"
                    ),
                    {"h": cache_key, "r": json.dumps(payload)},
                )
                db.commit()
            if done.cost_usd > 0:
                costs.warn_if_passed(db)
        return done

    @staticmethod
    def _completion(provider: str, model: str, raw: RawResponse, attempts: int, started: float) -> Completion:
        used_model = raw.model or model
        day = business_now().date()
        base_price = costs.price(provider, model, day)
        usage = raw.usage_parts or (
            ModelTokens(used_model, raw.tokens_in, raw.tokens_out, raw.cache_write_tokens, raw.cache_read_tokens),
        )
        cost = sum(
            (
                costs.cost(
                    costs.price(provider, part.model, day) or base_price,
                    part.tokens_in,
                    part.tokens_out,
                    part.cache_write,
                    part.cache_read,
                    part.searches,
                )
                for part in usage
                if part.billed
            ),
            Decimal("0.000000"),
        )
        return Completion(
            raw.text,
            provider,
            used_model,
            sum(part.total_input for part in usage),
            sum(part.tokens_out for part in usage),
            cost,
            int((time.monotonic() - started) * 1000),
            attempts,
            searches=sum(part.searches for part in usage),
        )

    def _fail(
        self,
        db: Session | None,
        step: str,
        prompt_version: str,
        provider: str | None,
        model: str | None,
        attempts: int,
        started: float,
        outcome: str,
        error: str,
        cache_key: str,
        masked: dict[str, int],
        provider_attempts: dict[str, int] | None = None,
    ) -> None:
        if db is None:
            return
        db.execute(
            text(
                "insert into model_call (at, step, provider, model, prompt_version, attempts, ms, outcome, error, request_hash, "
                "masked, run_id, capability, user_id, workflow_id, entity, entity_id, provider_attempts) values (:at, :s, :p, :m, :pv, :a, :ms, :o, "
                ":e, :h, cast(:mk as jsonb), :run, :cap, :uid, :wf, :ent, :eid, cast(:pa as jsonb))"
            ),
            {
                **_traced(),
                "at": business_now(),
                "s": step,
                "p": provider,
                "m": model,
                "pv": prompt_version,
                "a": attempts,
                "ms": int((time.monotonic() - started) * 1000),
                "o": outcome,
                "e": error[:500],
                "h": cache_key,
                "mk": json.dumps(masked) if masked else None,
                "pa": json.dumps(provider_attempts) if provider_attempts else None,
            },
        )
        db.commit()

    def _log(
        self,
        db: Session,
        step: str,
        prompt_version: str,
        done: Completion,
        outcome: str,
        error: str | None,
        cache_key: str | None,
        *,
        cost: Decimal | None = None,
        masked: dict[str, int] | None = None,
        provider_attempts: dict[str, int] | None = None,
        commit: bool = True,
    ) -> None:
        db.execute(
            text(
                "insert into model_call (at, step, provider, model, prompt_version, tokens_in, tokens_out, cost_usd, ms, attempts, "
                "outcome, error, request_hash, masked, run_id, capability, user_id, workflow_id, entity, entity_id,"
                " provider_attempts, web_searches) values "
                "(:at, :s, :p, :m, :pv, :ti, :to, :c, :ms, :a, :o, :e, :h, cast(:mk as jsonb), :run, :cap, :uid, :wf, :ent, :eid, cast(:pa as jsonb), :ws)"
            ),
            {
                **_traced(),
                "at": business_now(),
                "s": step,
                "p": done.provider,
                "m": done.model,
                "pv": prompt_version,
                "ti": done.tokens_in,
                "to": done.tokens_out,
                "c": cost if cost is not None else done.cost_usd,
                "ms": done.ms,
                "a": done.attempts,
                "o": outcome,
                "e": error,
                "h": cache_key,
                "mk": json.dumps(masked) if masked else None,
                "pa": json.dumps(provider_attempts) if provider_attempts else None,
                "ws": done.searches,
            },
        )
        if commit:
            db.commit()
