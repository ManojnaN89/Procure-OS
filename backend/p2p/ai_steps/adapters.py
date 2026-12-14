"""Provider adapters. Each turns one chat request into a RawResponse and our own error types.

OpenAI-compatible adapter: Groq, Gemini, OpenRouter, local Ollama. Anthropic adapter: the Claude API.
"""

from dataclasses import dataclass, field
from inspect import signature
from typing import Any, Protocol

import anthropic
import httpx2
import openai


class ModelError(Exception):
    """Base class for everything the gateway raises."""


class RateLimited(ModelError):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ServerError(ModelError):
    """The provider failed or could not be reached; worth retrying."""


class BadRequest(ModelError):
    """The provider refused the request itself (bad key, bad model, too long). Retrying will not help."""


class ModelRefusal(ModelError):
    """The model declined to answer. Not retried and not sent to another model."""


class InvalidOutput(ModelError):
    """The model answered but not in the shape asked for."""


@dataclass(frozen=True)
class ModelTokens:
    model: str
    tokens_in: int
    tokens_out: int
    cache_write: int = 0
    cache_read: int = 0
    billed: bool = True
    searches: int = 0  # web searches the response reports (billed per search, on top of tokens)

    @property
    def total_input(self) -> int:
        return self.tokens_in + self.cache_write + self.cache_read


@dataclass(frozen=True)
class RawResponse:
    text: str
    tokens_in: int
    tokens_out: int
    finish_reason: str | None = None
    refusal: str | None = None
    headers: dict[str, str] = field(default_factory=dict)  # response headers, lower case (rate-limit numbers)
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    model: str | None = None
    usage_parts: tuple[ModelTokens, ...] = ()


@dataclass(frozen=True)
class SearchHit:
    """One page the web search tool returned (the model may only cite these)."""

    url: str
    title: str


Messages = list[dict[str, str]]
FIXED_SEED = 42
WEB_SEARCH_TOOL = (
    "web_search_20250305"  # the basic tool: its results come back as plain result blocks (no code-run filtering)
)
MAX_PAUSE_RESUMES = 3


class Adapter(Protocol):
    def chat(
        self, model: str, messages: Messages, *, temperature: float, max_tokens: int, json_output: bool
    ) -> RawResponse:
        """Providers that accept provider-specific settings also take an optional `extra` dict."""
        ...


def _status_message(code: int) -> str:
    return {
        400: "The provider rejected the request. Check the model and its supported settings.",
        401: "The provider rejected the API key.",
        403: "The API key does not have access to this model.",
        404: "The provider could not find this model.",
        429: "The provider's rate limit was reached. Try again shortly.",
    }.get(code, f"The provider returned an error (HTTP {code}).")


def _retry_after(headers: Any) -> float | None:
    try:
        return float(headers.get("retry-after"))
    except (TypeError, ValueError):
        return None


class OpenAICompatAdapter:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        http_client: httpx2.Client | None = None,
        timeout: float = 120.0,
        *,
        supports_seed: bool = False,
        seeded_models: frozenset[str] = frozenset(),
    ) -> None:
        self.supports_seed = supports_seed
        self.seeded_models = seeded_models
        self.client = openai.OpenAI(
            base_url=base_url, api_key=api_key or "none", max_retries=0, http_client=http_client, timeout=timeout
        )

    def close(self) -> None:
        self.client.close()

    def chat(
        self,
        model: str,
        messages: Messages,
        *,
        temperature: float,
        max_tokens: int,
        json_output: bool,
        extra: dict[str, Any] | None = None,
    ) -> RawResponse:
        kwargs: dict[str, Any] = {}
        if json_output:
            kwargs["response_format"] = {"type": "json_object"}
        if extra:
            kwargs["extra_body"] = {k: v for k, v in extra.items() if k not in {"temperature", "seed"}}
        if temperature == 0 and (self.supports_seed or model in self.seeded_models):
            kwargs["seed"] = FIXED_SEED
        try:
            raw = self.client.chat.completions.with_raw_response.create(
                model=model,
                messages=messages,  # type: ignore[arg-type]
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
        except openai.RateLimitError as exc:
            raise RateLimited(_status_message(exc.status_code), _retry_after(exc.response.headers)) from None
        except openai.APIStatusError as exc:
            if exc.status_code >= 500:
                raise ServerError(_status_message(exc.status_code)) from None
            raise BadRequest(_status_message(exc.status_code)) from None
        except (openai.APIConnectionError, openai.APITimeoutError):
            raise ServerError("The provider could not be reached.") from None
        r = raw.parse()
        if not r.choices:
            raise BadRequest("The provider returned no answer.")
        choice = r.choices[0]
        usage = r.usage
        return RawResponse(
            text=choice.message.content or "",
            tokens_in=usage.prompt_tokens if usage else 0,
            tokens_out=usage.completion_tokens if usage else 0,
            finish_reason=choice.finish_reason,
            refusal=getattr(choice.message, "refusal", None),
            headers={k.lower(): v for k, v in raw.headers.items()},
        )


def _anthropic_tokens(model: str, usage: Any, declined: bool, category: str | None) -> ModelTokens:
    billed = not declined or usage.output_tokens > 0 or category in {"bio", "frontier_llm", "reasoning_extraction"}
    return ModelTokens(
        model,
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_creation_input_tokens or 0,
        usage.cache_read_input_tokens or 0,
        billed,
        getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0,  # an iteration has none,
    )


class AnthropicAdapter:
    def __init__(self, api_key: str, http_client: httpx2.Client | None = None, timeout: float = 120.0) -> None:
        self.client = anthropic.Anthropic(
            api_key=api_key or "none", max_retries=0, http_client=http_client, timeout=timeout
        )
        self._has_fallbacks = "fallbacks" in signature(self.client.beta.messages.create).parameters

    def close(self) -> None:
        self.client.close()

    def server_fallbacks(self, model: str) -> bool:
        return model == "claude-sonnet-5-5" and self._has_fallbacks

    @staticmethod
    def _system_blocks(messages: Messages) -> list[dict[str, Any]]:
        system: list[dict[str, Any]] = []
        for message in messages:
            if message["role"] != "system" or not message["content"]:
                continue
            block: dict[str, Any] = {"type": "text", "text": message["content"]}
            if len(message["content"]) >= 4096:
                # The stable instruction comes before per-call output guidance and user data.
                for preceding in system:
                    preceding.pop("cache_control", None)
                block["cache_control"] = {"type": "ephemeral"}
            system.append(block)
        return system

    @staticmethod
    def _create(create: Any, kwargs: dict[str, Any]) -> Any:
        """One request, its failures turned into our own error types."""
        try:
            return create(**kwargs)
        except anthropic.RateLimitError as exc:
            raise RateLimited(_status_message(exc.status_code), _retry_after(exc.response.headers)) from None
        except anthropic.APIStatusError as exc:
            if exc.status_code >= 500 or exc.status_code == 529:
                raise ServerError(_status_message(exc.status_code)) from None
            raise BadRequest(_status_message(exc.status_code)) from None
        except (anthropic.APIConnectionError, anthropic.APITimeoutError):
            raise ServerError("Anthropic could not be reached.") from None

    def chat(
        self,
        model: str,
        messages: Messages,
        *,
        temperature: float,
        max_tokens: int,
        json_output: bool,
        extra: dict[str, Any] | None = None,
        schema: dict[str, Any] | None = None,
        effort: str = "medium",
    ) -> RawResponse:
        output: dict[str, Any] = {"effort": effort}
        system = self._system_blocks(messages)
        if json_output:
            if schema is not None:
                output["format"] = {"type": "json_schema", "schema": anthropic.transform_schema(schema)}
            else:
                system.append({"type": "text", "text": "Reply with a single JSON object and nothing else."})
        kwargs: dict[str, Any] = {
            "model": model,
            "system": system or anthropic.omit,
            "messages": [m for m in messages if m["role"] != "system"],
            "max_tokens": max_tokens,
            "output_config": output,
        }
        create: Any = self.client.messages.create
        if self.server_fallbacks(model):
            create = self.client.beta.messages.create
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        r = self._create(create, kwargs)
        reply = "".join(b.text for b in r.content if b.type == "text")
        refused = r.stop_reason == "refusal"
        iterations = getattr(r.usage, "iterations", None) or []
        served_by_fallback = any(part.type == "fallback_message" for part in iterations)
        serving_model = r.model if served_by_fallback else model
        category = getattr(getattr(r, "stop_details", None), "category", None)
        categories = {b.from_.model: getattr(b.trigger, "category", None) for b in r.content if b.type == "fallback"}
        tokens = (
            tuple(
                _anthropic_tokens(
                    part.model,
                    part,
                    i < len(iterations) - 1 or refused,
                    categories.get(part.model) if i < len(iterations) - 1 else category,
                )
                for i, part in enumerate(iterations)
            )
            if served_by_fallback
            else (_anthropic_tokens(serving_model, r.usage, refused, category),)
        )
        return RawResponse(
            text=reply,
            tokens_in=r.usage.input_tokens,
            tokens_out=r.usage.output_tokens,
            finish_reason=r.stop_reason,
            refusal="refused" if refused else None,
            cache_write_tokens=r.usage.cache_creation_input_tokens or 0,
            cache_read_tokens=r.usage.cache_read_input_tokens or 0,
            model=serving_model,
            usage_parts=tokens,
        )

    def search(
        self,
        model: str,
        messages: Messages,
        *,
        max_tokens: int,
        max_uses: int = 3,
        effort: str = "medium",
    ) -> tuple[RawResponse, tuple[SearchHit, ...]]:
        """One question answered with the web search tool: the final text (the JSON object in it, if there is one),
        and the pages the tool returned. A turn the server pauses is sent back to continue, a few times. The answer's
        format is asked for in the prompt, not by `output_config.format` (not documented to combine with the tool)."""
        convo: list[dict[str, Any]] = [m for m in messages if m["role"] != "system"]
        kwargs: dict[str, Any] = {
            "model": model,
            "system": self._system_blocks(messages) or anthropic.omit,
            "max_tokens": max_tokens,
            "output_config": {"effort": effort},
            "tools": [{"type": WEB_SEARCH_TOOL, "name": "web_search", "max_uses": max_uses}],
        }
        hits: list[SearchHit] = []
        parts: list[ModelTokens] = []
        for _ in range(MAX_PAUSE_RESUMES + 1):
            r = self._create(self.client.messages.create, {**kwargs, "messages": convo})
            refused = r.stop_reason == "refusal"
            parts.append(
                _anthropic_tokens(model, r.usage, refused, getattr(getattr(r, "stop_details", None), "category", None))
            )
            blocks = [b for b in r.content if b.type == "web_search_tool_result"]
            for block in blocks:
                if isinstance(block.content, list):  # an error comes as one object, not a list
                    hits.extend(SearchHit(h.url, h.title) for h in block.content if h.type == "web_search_result")
            if r.stop_reason != "pause_turn":
                break
            convo.append({"role": "assistant", "content": r.content})
            if getattr(r, "container", None) is not None:
                kwargs["container"] = r.container.id
        last_result = max((i for i, b in enumerate(r.content) if b.type == "web_search_tool_result"), default=-1)
        reply = "".join(b.text for b in r.content[last_result + 1 :] if b.type == "text")
        start, end = reply.find("{"), reply.rfind("}")
        if 0 <= start < end:
            reply = reply[start : end + 1]
        raw = RawResponse(
            text=reply,
            tokens_in=sum(p.tokens_in for p in parts),
            tokens_out=sum(p.tokens_out for p in parts),
            finish_reason=r.stop_reason,
            refusal="refused" if r.stop_reason == "refusal" else None,
            cache_write_tokens=sum(p.cache_write for p in parts),
            cache_read_tokens=sum(p.cache_read for p in parts),
            model=model,
            usage_parts=tuple(parts),
        )
        return raw, tuple(hits)
