"""Company model configuration and the Anthropic request shape, with scripted provider responses."""

import json
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents.runtime import Decision
from p2p.ai_steps import costs, gateway, model_routes
from p2p.ai_steps.adapters import AnthropicAdapter, BadRequest, ModelRefusal, RawResponse
from p2p.config import get_settings
from p2p.formulas.calendar import pin_today
from p2p.main import app
from p2p.platform import crypto, routing, setting_changes, tenants, users
from p2p.platform.tokens import create_access_token

API = "/api/setup/ai-models"
MESSAGE = [{"role": "user", "content": "A synthetic document."}]


class Extracted(BaseModel):
    item: str


def _anthropic_reply(result: str, *, stop: str = "end_turn", model: str = model_routes.HAIKU) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "type": "message",
            "id": "msg_test",
            "role": "assistant",
            "model": model,
            "stop_reason": stop,
            "stop_sequence": None,
            "content": [{"type": "text", "text": result}],
            "usage": {
                "input_tokens": 20,
                "output_tokens": 4,
                "cache_creation_input_tokens": 10,
                "cache_read_input_tokens": 30,
            },
        },
    )


def test_haiku_uses_structured_extraction_effort_and_a_long_stable_cache_breakpoint() -> None:
    seen: list[dict[str, Any]] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return _anthropic_reply('{"item":"Washer"}')

    pin_today(date(2026, 12, 1))
    adapter = AnthropicAdapter("synthetic-key", http_client=httpx2.Client(transport=httpx2.MockTransport(respond)))
    try:
        gw = gateway.Gateway({"anthropic": adapter}, {"default": [("anthropic", model_routes.HAIKU)]})
        input_messages = [{"role": "system", "content": "Read only text from the source. " * 180}, *MESSAGE]
        result = gw.extract("quote_reading", input_messages, Extracted)
    finally:
        adapter.close()
    assert result.value.item == "Washer"
    assert (result.completion.tokens_in, result.completion.tokens_out) == (60, 4)
    assert result.completion.cost_usd == Decimal("0.000006")
    sent = seen[0]
    assert sent["output_config"]["effort"] == "low"
    assert sent["output_config"]["format"]["schema"]["properties"]["item"]["type"] == "string"
    assert sent["system"] == [
        {"type": "text", "text": input_messages[0]["content"], "cache_control": {"type": "ephemeral"}},
    ]
    assert not {"temperature", "top_k", "top_p", "thinking", "budget_tokens"}.intersection(sent)


def test_sonnet_uses_the_supported_beta_and_keeps_refusal_final() -> None:
    seen: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _anthropic_reply("", stop="refusal", model=model_routes.SONNET)

    adapter = AnthropicAdapter("synthetic-key", http_client=httpx2.Client(transport=httpx2.MockTransport(respond)))
    try:
        gw = gateway.Gateway({"anthropic": adapter}, {"default": [("anthropic", model_routes.SONNET)]})
        with pytest.raises(ModelRefusal):
            gw.complete("recommendation", MESSAGE, json_output=True)
    finally:
        adapter.close()
    assert len(seen) == 1
    assert "server-side-fallback-2026-07-01" in seen[0].headers["anthropic-beta"]
    sent = json.loads(seen[0].content)
    assert sent["fallbacks"] == "default" and sent["output_config"] == {"effort": "medium"}
    assert any("JSON object" in block["text"] for block in sent["system"])


def test_structured_tool_calls_keep_named_arguments() -> None:
    args = Decision.model_json_schema()["properties"]["args"]
    assert args["type"] == "string"
    response = '{"tool":"find_item","args":"{\\"query\\":\\"Washer\\"}"}'
    assert Decision.model_validate_json(response).args == {"query": "Washer"}
    assert Decision(tool="find_item", args={"query": "Washer"}).args == {"query": "Washer"}


@pytest.fixture
def companies(control_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, int, dict[str, str]]]]:
    monkeypatch.setattr(setting_changes, "outbox_send", lambda *args: None)
    results = []
    try:
        for _ in range(2):
            slug = "models" + uuid4().hex[:8]
            assert tenants.create_tenant(slug, load_reference=False).ok
            uid = users.create_user(slug, f"admin-{slug}@test.example", "synthetic-password", "Admin", "Admin")
            token = create_access_token(uid, slug, "Admin")
            results.append((slug, uid, {"Authorization": f"Bearer {token}"}))
        yield results
    finally:
        routing.clear_engine_cache()
        for slug, _, _ in results:
            tenants.drop_tenant(slug)


def test_admin_can_save_replace_and_remove_keys_without_returning_or_auditing_the_secret(companies: Any) -> None:
    slug, _, admin = companies[0]
    client = TestClient(app)
    key, replacement = "synthetic-company-key-4f2a", "synthetic-replacement-key-8c6b"
    path = f"{API}/providers/anthropic"
    with Session(routing.engine_for(slug)) as db:
        db.execute(
            text(
                "insert into org_user (code, name, designation, email) values "
                "('DIRECTOR', 'Ravi Rao', 'Director', 'ravi@test.example')"
            )
        )
        db.commit()

    denied_user = users.create_user(slug, f"viewer-{slug}@test.example", "synthetic-password", "Viewer", "Requester")
    viewer = {"Authorization": f"Bearer {create_access_token(denied_user, slug, 'Requester')}"}
    assert client.get(API, headers=viewer).status_code == 403
    assert client.put(path, json={"key": key}, headers=viewer).status_code == 403
    for secret in (key, replacement):
        response = client.put(path, json={"key": secret}, headers=admin)
        assert response.status_code == 200 and secret not in response.text
        assert response.json()["key_suffix"] == secret[-4:]
        response = client.get(API, headers=admin)
        assert response.status_code == 200 and secret not in response.text
        with Session(routing.engine_for(slug)) as db:
            saved = db.execute(text("select credential from ai_model_config where kind = 'provider'")).scalar_one()
            assert saved != secret and crypto.decrypt(saved) == secret
    assert client.delete(path, headers=admin).json()["key_set"] is False
    with Session(routing.engine_for(slug)) as db:
        assert db.execute(text("select count(*) from ai_model_config")).scalar_one() == 0
        changes = list(db.execute(text("select before, after from audit_event where action = 'setup.ai_models'")))
        assert len(changes) == 3 and key not in str(changes) and replacement not in str(changes)
        assert "4f2a" not in str(changes) and "8c6b" not in str(changes)
        assert db.execute(text("select count(*) from setup_change_notice where status = 'queued'")).scalar_one() == 3


def test_company_routes_take_precedence_and_company_keys_do_not_cross_tenants(
    companies: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slug_a, _, a = companies[0]
    slug_b, _, b = companies[1]
    settings = get_settings()
    monkeypatch.setattr(settings, "model_routes", json.dumps({"quote_reading": [["groq", "env-model"]]}))
    for provider in (*model_routes.PROVIDERS, "openrouter"):
        monkeypatch.setattr(settings, f"{provider}_api_key", "")
    monkeypatch.setattr(settings, "groq_api_key", "synthetic-development-key")
    observed: list[tuple[str, str, str]] = []

    class Scripted:
        def __init__(self, provider: str, key: str) -> None:
            self.provider, self.key = provider, key

        def chat(self, model: str, messages: Any, **kwargs: Any) -> RawResponse:
            observed.append((self.provider, self.key, model))
            return RawResponse("A scripted answer", 10, 1)

        def close(self) -> None:
            pass

    monkeypatch.setattr(gateway, "build_adapter", Scripted)
    gw = gateway.Gateway()
    client = TestClient(app)
    path = f"{API}/providers/anthropic"
    key_a, key_b = "synthetic-key-company-a", "synthetic-key-company-b"
    assert client.put(path, json={"key": key_a}, headers=a).status_code == 200
    assert client.put(path, json={"key": key_b}, headers=b).status_code == 200
    route = {"route": [{"provider": "anthropic", "model": "company-model"}]}
    assert client.put(f"{API}/tasks/extraction", json=route, headers=a).status_code == 200

    with Session(routing.engine_for(slug_a)) as company_a, Session(routing.engine_for(slug_b)) as company_b:
        gw.complete("quote_reading", MESSAGE, db=company_a, use_cache=False)
        gw.complete("quote_reading", MESSAGE, db=company_b, use_cache=False)
        assert observed == [
            ("anthropic", key_a, "company-model"),
            ("groq", "synthetic-development-key", "env-model"),
        ]
        overview = client.get(API, headers=a).json()
        assert key_b not in str(overview)
        assert next(task for task in overview["tasks"] if task["id"] == "extraction")["last_used"] == {
            "provider": "anthropic",
            "model": "company-model",
        }
        assert client.delete(path, headers=a).status_code == 200
        with pytest.raises(BadRequest):
            gw.complete("quote_reading", MESSAGE, db=company_a, use_cache=False)
        assert len(observed) == 2
        assert client.put(f"{API}/tasks/extraction", json=route, headers=b).status_code == 200
        gw.complete("quote_reading", MESSAGE, db=company_b, use_cache=False)
        assert observed[-1] == ("anthropic", key_b, "company-model")
        assert client.delete(f"{API}/tasks/extraction", headers=a).status_code == 200
        gw.complete("quote_reading", MESSAGE, db=company_a, use_cache=False)
        assert observed[-1] == ("groq", "synthetic-development-key", "env-model")


def test_budget_warning_and_stop_include_a_free_fallback_and_a_cache_hit(
    companies: Any,
) -> None:
    slug, _, admin = companies[0]
    pin_today(date(2026, 12, 1))
    client = TestClient(app)
    path = f"{API}/budget"
    assert client.put(path, json={"amount": "0.010"}, headers=admin).status_code == 200
    calls: list[str] = []

    class Scripted:
        def chat(self, model: str, messages: Any, **kwargs: Any) -> RawResponse:
            calls.append(model)
            return RawResponse("A scripted answer", 10_000, 14_000)

    gw = gateway.Gateway(
        {"anthropic": Scripted(), "groq": Scripted()},
        {
            "default": [
                ("anthropic", model_routes.HAIKU),
                ("groq", "openai/gpt-oss-20b"),
            ]
        },
        limits={},
    )
    with Session(routing.engine_for(slug)) as db:
        result = gw.complete("quote_reading", MESSAGE, db=db, max_tokens=64)
        assert result.cost_usd == Decimal("0.008000")
        usage = client.get(API, headers=admin).json()["usage"]
        assert usage["warning"] and not usage["stopped"] and usage["warning_at"] == 80
        lowered = client.put(path, json={"amount": "0.008"}, headers=admin)
        assert lowered.json()["stopped"]
        assert usage["items"] == [
            {
                "provider": "anthropic",
                "task": model_routes.TASKS["extraction"],
                "calls": 1,
                "cost_usd": "0.008000",
            }
        ]
        with pytest.raises(costs.CostCapReached):
            gw.complete("quote_reading", MESSAGE, db=db, max_tokens=64)
        assert calls == [model_routes.HAIKU]


def test_provider_failures_are_counted_without_exposing_provider_error_bodies(
    companies: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slug, _, admin = companies[0]
    client = TestClient(app)
    provider_path = f"{API}/providers/anthropic"
    assert client.put(provider_path, json={"key": "synthetic-provider-test-key"}, headers=admin).status_code == 200
    calls: list[str] = []

    class Scripted:
        def chat(self, model: str, messages: Any, **kwargs: Any) -> RawResponse:
            calls.append(model)
            raise BadRequest("The provider rejected the API key.")

        def close(self) -> None:
            pass

    monkeypatch.setattr("p2p.platform.ai_model_settings.build_adapter", lambda *args, **kwargs: Scripted())
    response = client.post(f"{provider_path}/test", headers=admin)
    assert response.json() == {"ok": False, "message": "The provider rejected the API key."}
    assert calls == [model_routes.SONNET]
    with Session(routing.engine_for(slug)) as db:
        assert db.execute(text("select provider_attempts from model_call")).scalar_one() == {"anthropic": 1}


def test_claude_then_groq_gemini_and_nvidia_are_the_defaults_for_each_ai_task() -> None:
    for task in model_routes.TASKS:
        route = model_routes.default_route(task)
        assert [hop[0] for hop in route] == ["anthropic", "groq", "gemini", "nvidia"]
        assert route[0][1] == (model_routes.HAIKU if task in {"extraction", "intake"} else model_routes.SONNET)


def test_sonnet_fallback_counts_both_model_attempts_at_their_own_rates() -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "type": "message",
                "id": "msg_fallback",
                "role": "assistant",
                "model": "claude-sonnet-5",
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "content": [
                    {
                        "type": "fallback",
                        "from": {"model": model_routes.SONNET},
                        "to": {"model": "claude-sonnet-5"},
                        "trigger": {"type": "refusal", "category": "reasoning_extraction"},
                    },
                    {"type": "text", "text": "The fallback answered."},
                ],
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 10,
                    "cache_read_input_tokens": 20,
                    "iterations": [
                        {
                            "type": "message",
                            "model": model_routes.SONNET,
                            "input_tokens": 100,
                            "output_tokens": 0,
                            "cache_read_input_tokens": 20,
                            "cache_creation_input_tokens": 0,
                        },
                        {
                            "type": "fallback_message",
                            "model": "claude-sonnet-5",
                            "input_tokens": 100,
                            "output_tokens": 10,
                            "cache_read_input_tokens": 20,
                            "cache_creation_input_tokens": 0,
                        },
                    ],
                },
            },
        )

    pin_today(date(2026, 12, 1))
    adapter = AnthropicAdapter("synthetic-key", http_client=httpx2.Client(transport=httpx2.MockTransport(respond)))
    try:
        gw = gateway.Gateway({"anthropic": adapter}, {"default": [("anthropic", model_routes.SONNET)]})
        result = gw.complete("recommendation", MESSAGE)
    finally:
        adapter.close()
    assert result.model == "claude-sonnet-5"
    assert (result.tokens_in, result.tokens_out) == (240, 10)
    assert result.cost_usd == Decimal("0.000506")
