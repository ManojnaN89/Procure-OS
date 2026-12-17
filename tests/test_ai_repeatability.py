"""Recorded model answers exercise the production prompts without a provider or a database."""

import json
import runpy
from contextlib import AbstractContextManager, nullcontext
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
from sqlalchemy.orm import Session

from p2p.agents import intake
from p2p.ai_steps import grounded_note, invoice_reading, item_matching, need_check_note, quote_reading, supplier_message
from p2p.ai_steps.adapters import FIXED_SEED, Messages, OpenAICompatAdapter, RawResponse
from p2p.ai_steps.gateway import Gateway
from p2p.ai_steps.prompts import canonical_json

MODEL_EVAL = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "model_eval.py"))
CASES = list(MODEL_EVAL["production_cases"]())


class Recorded:
    def __init__(self, *responses: str) -> None:
        self.responses = iter(responses)
        self.prompts: list[Messages] = []
        self.temperatures: list[float] = []

    def chat(
        self, model: str, messages: Messages, *, temperature: float, max_tokens: int, json_output: bool
    ) -> RawResponse:
        assert model == "recorded" and json_output
        self.prompts.append(messages)
        self.temperatures.append(temperature)
        return RawResponse(next(self.responses), 10, 5)


class MemorySession:
    """The gateway's audit and tenant cache boundary, without a connection."""

    def __init__(self) -> None:
        self.responses: dict[str, dict[str, Any]] = {}
        self.outcomes: list[str] = []

    def begin_nested(self) -> AbstractContextManager[None]:
        return nullcontext()

    def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(statement)
        if sql.startswith("select distinct"):  # the company's sensitive values (masking): this one has none
            return SimpleNamespace(scalars=lambda: iter(()))
        assert params is not None
        if sql.startswith("select response from model_cache"):
            return SimpleNamespace(scalar=lambda: self.responses.get(params["h"]))
        if sql.startswith("insert into model_cache"):
            self.responses.setdefault(params["h"], json.loads(params["r"]))
        elif sql.startswith("insert into model_call"):
            self.outcomes.append(params["o"])
        elif "pg_advisory_xact_lock" not in sql:
            raise AssertionError(sql)
        return None

    def commit(self) -> None:
        pass


def _gateway(fake: Recorded) -> Gateway:
    return Gateway({"fake": fake}, {"default": [("fake", "recorded")]}, max_retries=0, limits={})


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch) -> MemorySession:
    from p2p.ai_steps import costs

    monkeypatch.setattr(costs, "lock_budget", lambda _: None)
    monkeypatch.setattr(costs, "check_stopped", lambda _: None)
    monkeypatch.setattr(costs, "check_cap", lambda *_: None)
    return MemorySession()


@pytest.mark.parametrize("case", CASES, ids=[case.job for case in CASES])
def test_each_production_prompt_repeats_the_same_structured_answer(case: Any, cache: MemorySession) -> None:
    recording = canonical_json(case.recorded)
    fake = Recorded(recording, recording, recording)
    gateway = _gateway(fake)

    values = [case.run(gateway, 2048, None)[0] for _ in range(3)]

    assert [value.model_dump() for value in values] == [values[0].model_dump()] * 3
    assert all(case.check(value) == [] for value in values)
    assert fake.prompts == [fake.prompts[0]] * 3
    assert fake.temperatures == [0, 0, 0]
    if case.tools:
        assert case.messages[0]["content"] in fake.prompts[0][1]["content"]

    cached_fake = Recorded(recording)
    cached_gateway = _gateway(cached_fake)
    cached_values = [
        case.run(cached_gateway, 2048, None, use_cache=True, db=cast(Session, cache))[0].model_dump() for _ in range(3)
    ]
    assert cached_values == [values[0].model_dump()] * 3
    assert len(cached_fake.prompts) == 1
    assert cache.outcomes == ["ok", "cache_hit", "cache_hit"]


def test_repaired_output_is_cached_under_the_original_prompt(cache: MemorySession) -> None:
    case = next(case for case in CASES if case.job == "supplier_message")
    fake = Recorded('{"unexpected":true}', canonical_json(case.recorded))
    gateway = _gateway(fake)
    db = cast(Session, cache)
    # Line-ending differences across input devices do not change the canonical prompt.
    messages = [{**m, "content": m["content"].replace("\n", "\r\n")} for m in case.messages]

    first = gateway.extract(case.route, messages, case.schema, db=db, prompt_version=case.version)
    second = gateway.extract(case.route, case.messages, case.schema, db=db, prompt_version=case.version)
    third = gateway.extract(case.route, case.messages, case.schema, db=db, prompt_version=case.version)

    assert first.value == second.value == third.value
    assert second.completion.cached and third.completion.cached
    assert len(fake.prompts) == 2
    assert len(cache.responses) == 1


def test_live_repeat_metrics_count_disagreement_between_fresh_trials(monkeypatch: pytest.MonkeyPatch) -> None:
    case = next(case for case in CASES if case.job == "supplier_message")
    recorded = canonical_json(case.recorded)
    changed = canonical_json({**case.recorded, "confidence": 0.9})
    fake = Recorded(recorded, changed, recorded)
    run_model = MODEL_EVAL["run_model"]
    monkeypatch.setitem(run_model.__globals__, "build_adapters", lambda: {"fake": fake})
    monkeypatch.setitem(run_model.__globals__, "load_limits", dict)

    stat = run_model("fake", "recorded", None, 2048, {case.job}, 1, repeat=3)["jobs"][case.job]

    assert len(fake.prompts) == stat["trials"] == 3
    assert stat["failures"] == 0
    assert stat["all_repeats_agree"] == 0
    assert stat["pairwise_agreement"] == 0.333


def test_supported_adapter_sends_zero_temperature_and_fixed_seed() -> None:
    sent = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(
            200, json={"choices": [{"message": {"role": "assistant", "content": "{}"}, "finish_reason": "stop"}]}
        )

    adapter = OpenAICompatAdapter(
        "https://models.example/v1",
        "synthetic-key",
        http_client=httpx2.Client(transport=httpx2.MockTransport(answer)),
        supports_seed=True,
    )
    try:
        gateway = Gateway(
            {"fake": adapter}, {"default": [("fake", "recorded", {"seed": 99, "temperature": 1})]}, limits={}
        )
        for _ in range(3):
            gateway.complete("supplier_message", [{"role": "user", "content": "Synthetic email"}])
    finally:
        adapter.close()

    assert sent == [sent[0]] * 3
    assert sent[0]["temperature"] == 0
    assert sent[0]["seed"] == FIXED_SEED


def test_supplied_number_must_have_the_right_unit_and_role() -> None:
    source = "Delivery is 7 weeks late, payment is due in 7 days. Freight is Rs 7."
    value = supplier_message.SupplierMessage(type="delay", delay_days=7, new_price=7, confidence=1)
    assert [problem.split(":")[0] for problem in supplier_message.evidence_problems(value, source)] == [
        "delay_days",
        "new_price",
    ]
    assert grounded_note.invented(["Delivery in 7 days."], "Delivery in 7 weeks.") == ["number 7 day"]


def test_supplier_mail_keeps_the_offered_qty_and_quantity_unit() -> None:
    source = "Only 400 of the 500 pieces are available now."
    reading = supplier_message.SupplierMessage(type="qty_change", qty=400, confidence=1)
    assert supplier_message.evidence_problems(reading, source) == []
    assert supplier_message.quantity_units(reading, source) == {"each"}
    reading.qty = Decimal(500)
    assert supplier_message.evidence_problems(reading, source)


def test_invoice_prices_and_taxes_cannot_be_taken_from_another_row_or_column() -> None:
    case = next(case for case in CASES if case.job == "invoice_reading")
    value = invoice_reading.InvoiceReading.model_validate(case.recorded)
    value.lines[0].unit_price = value.lines[0].taxable
    value.igst = value.lines[0].gst_rate
    problems = case.check(value)
    assert any(problem.startswith("line 1") for problem in problems)
    assert any(problem.startswith("igst:") for problem in problems)


def test_intake_does_not_attach_another_items_quantity_or_read_a_different_year() -> None:
    reading = intake.RequestReading(
        intent="request",
        lines=[intake.IntakeLine(item="Seal", qty=12, uom="NOS")],
        confidence=1,
    )
    assert intake.reading_evidence(reading, "Need 6 NOS Seal and 12 NOS Washers")
    assert not intake.date_traceable(date(2026, 12, 4), "by 4 Dec 2027", 2026)
    assert intake.date_traceable(date(2026, 12, 4), "by 4 Dec", 2026)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        intake.RequestReading.model_validate({"intent": "request", "need_by": 0, "confidence": 1})


def test_the_quote_replay_converts_weeks_using_the_recorded_receipt_date() -> None:
    case = next(case for case in CASES if case.job == "quote_reading")
    recording = canonical_json(case.recorded)
    gateway = _gateway(Recorded(recording, recording, recording))
    item = quote_reading.RfqLine(1, "ITM-SYN-01", "Lock Washer", Decimal(5), Decimal(18))

    proposals = [
        quote_reading.build_proposal(case.run(gateway, 2048, None)[0], [item], received_on=date(2026, 12, 1))
        for _ in range(3)
    ]

    assert proposals == [proposals[0]] * 3
    assert [(line.delivery_days, line.delivery_on) for line in proposals[0].lines] == [(49, date(2027, 1, 19))]


def test_portal_quote_reading_replays_literal_tokens_on_invited_lines(
    cache: MemorySession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from p2p.platform import ui_api
    from p2p.platform.parsing import ParsedDocument
    from p2p.sourcing import replies

    token = {"field": "unit_price", "token": "12.00", "locator": {"page": 1}}
    recording = canonical_json({"lines": [{"line_no": 1, "fields": [token]}, {"line_no": 2, "fields": [token]}]})
    fake = Recorded(recording)
    gateway = _gateway(fake)
    monkeypatch.setattr(ui_api, "assistant_gateway", lambda: gateway)
    monkeypatch.setattr(replies.capabilities, "is_on", lambda *_: True)
    monkeypatch.setattr(replies, "Session", lambda *_args, **_kwargs: nullcontext(cache))
    db = cast(Session, SimpleNamespace(connection=lambda: None))
    doc = ParsedDocument("", pages={1: "1. Lock Washer, unit price INR 12.00", 2: "Terms"})

    results = [replies.read_portal_tokens(db, "RFQ-SYN-01", doc, {1}) for _ in range(3)]

    assert results == [[{"line_no": 1, **token}]] * 3
    assert len(fake.prompts) == 1


def test_item_codes_take_priority_and_two_codes_stay_ambiguous() -> None:
    items = [
        {"code": "ITM-SYN-01", "name": "Washer", "uom": "NOS", "category": None},
        {"code": "ITM-SYN-02", "name": "Sealing washer", "uom": "NOS", "category": None},
    ]
    fake = Recorded()
    gateway = _gateway(fake)
    db = cast(Session, object())
    for _ in range(3):
        exact = item_matching.match_phrase(db, "synthetic", "ITM SYN 02", items, gateway=gateway, review_assignee=1)
        unclear = item_matching.match_phrase(
            db,
            "synthetic",
            "ITM-SYN-01 or ITM-SYN-02",
            items,
            gateway=gateway,
            review_assignee=1,
        )
        assert exact.candidate is not None and exact.candidate.code == "ITM-SYN-02"
        assert unclear.candidate is None and not unclear.asked_model
    assert not fake.prompts


def test_matching_does_not_guess_a_different_numeric_specification() -> None:
    items = [
        {"code": "B", "name": "Bearing 6205", "uom": "NOS", "category": None},
    ]
    assert item_matching.decide(item_matching.rank("bearing 6206", items)) is None
    exact = item_matching.decide(item_matching.rank("B", items))
    assert exact is not None and exact.code == "B"


def test_need_check_reordering_cannot_change_the_engine_action() -> None:
    wrong = '{"flags_in_order":["stock_covers"],"next_action":"advance","confidence":"high"}'
    fake = Recorded(wrong, wrong, wrong)
    gateway = _gateway(fake)
    results = [
        need_check_note.explain(["stock_covers"], figures, gateway=gateway)
        for figures in ({"a": 1, "b": 2}, {"b": 2, "a": 1}, {"a": 1, "b": 2})
    ]
    assert all(result["next_action"] == "review" and result["grounding"] == "template" for result in results)
    assert fake.prompts == [fake.prompts[0]] * 3
