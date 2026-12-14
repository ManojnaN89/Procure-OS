"""The suggested target from a cost recipe (owner, 14 Dec): the formula on the owner's two examples, the checks on a
recipe and on the web search answer, the weekly cache shared by items, no suggestion from an unconfirmed recipe, the
daily job, and the permission and audit row of each API write. No live model or web call: the gateway is faked."""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import TODAY, _headers, _quote, _sent_rfq, shop  # noqa: F401 - fixture
from test_orders import _logins as _make
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.ai_steps import cost_recipe as recipe_step
from p2p.ai_steps import driver_move as move_step
from p2p.ai_steps.adapters import AnthropicAdapter, BadRequest, SearchHit
from p2p.ai_steps.gateway import Completion, Extraction, Gateway, Searched
from p2p.formulas import cost_recipe as f
from p2p.main import app
from p2p.platform import sod, ui_api
from p2p.sourcing import award_walk_away, cost_recipe, cost_suggestion

D = Decimal
client = TestClient(app)
PAID_ON = date(2026, 4, 15)  # 205 days before the pinned business day, 6 Nov 2026
STEEL_URL = "https://steel.example/index"
BEARING = [f.Driver("Steel", D(40)), f.Driver("Energy", D(10)), f.Driver("Labour", D(20))]

# ---- the formula: the owner's two examples ---------------------------------------------------------------------------


def test_a_bearing_last_paid_415_with_steel_energy_and_labour_moves_gives_the_owners_figures() -> None:
    got = f.suggest(D("415.00"), BEARING, D(30), {"steel": D(8), "energy": D(5), "labour": D(6)}, D(2), D(5))

    assert got.move_pct == D("4.9")
    assert got.adjusted == D("435.335") and got.adjusted_shown == D("435.34")
    assert got.target == D("444.04")  # 435.335 x 1.02 = 444.0417
    assert got.walk_away == D("457.10")  # 435.335 x 1.05 = 457.10175
    assert got.no_data == ()
    assert got.working == (
        "Steel +8.0% × 40% = +3.2% · Energy +5.0% × 10% = +0.5% · Labour +6.0% × 20% = +1.2% · Fixed 30% · Move +4.9%"
    )


def test_copper_wire_last_paid_858_with_copper_up_12_percent_gives_the_owners_figures() -> None:
    got = f.suggest(D("858.00"), [f.Driver("Copper", D(85))], D(15), {"copper": D(12)}, D(2), D(5))

    assert got.move_pct == D("10.2") and got.adjusted == D("945.516")
    assert (got.target, got.walk_away) == (D("964.43"), D("992.79"))


def test_a_fall_in_the_drivers_lowers_the_target() -> None:
    got = f.suggest(D("100.00"), [f.Driver("Rubber", D(50)), f.Driver("Labour", D(20))], D(30),
                    {"rubber": D("-10"), "labour": D("-2.5")}, D(2), D(5))  # fmt: skip

    assert got.move_pct == D("-5.5")  # -5.0 and -0.5
    assert got.adjusted == D("94.500") and got.target == D("96.39")
    assert "Rubber -10.0% × 50% = -5.0%" in got.working and got.working.endswith("Move -5.5%")


def test_a_driver_with_no_data_counts_as_no_change_and_is_named() -> None:
    got = f.suggest(D("415.00"), BEARING, D(30), {"steel": D(8), "energy": None}, D(2), D(5))

    assert got.move_pct == D("3.2")  # only steel
    assert got.no_data == ("Energy", "Labour")
    assert "Energy no data, counted as no change" in got.working and "Labour no data" in got.working


def test_the_tolerance_and_the_walk_away_are_the_companys_percents() -> None:
    got = f.suggest(D("100"), [f.Driver("Steel", D(50))], D(50), {"steel": D(10)}, D(0), D(10))

    assert (got.adjusted, got.target, got.walk_away) == (D("105.0"), D("105.00"), D("115.50"))


# ---- what makes a recipe ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("drivers", "fixed", "expected"),
    [
        ([("Steel", "40"), ("Energy", "10"), ("Labour", "20")], "30", None),
        ([("Steel", "40.5"), ("Labour", "20")], "39.5", None),  # one decimal is fine
        ([("Steel", "40"), ("Labour", "20")], "30", "add up to 100"),  # 90
        ([("A", "10"), ("B", "10"), ("C", "10"), ("D", "10"), ("E", "10")], "50", "1 to 4 cost drivers"),
        ([], "100", "1 to 4 cost drivers"),
        ([("Steel", "96")], "4", "between 1 and 95"),
        ([("Steel", "0.5")], "99.5", "between 1 and 95"),
        ([("Steel", "40.25"), ("Labour", "19.75")], "40", "at most one decimal"),
        ([("Steel", "40"), ("steel ", "20")], "40", "named twice"),
    ],
)
def test_a_recipe_needs_one_to_four_drivers_with_shares_adding_up_to_100(
    drivers: list[tuple[str, str]], fixed: str, expected: str | None
) -> None:
    found = f.problems([f.Driver(n, D(s)) for n, s in drivers], D(fixed))

    assert (not found) if expected is None else any(expected in p for p in found)


# ---- the web search answer and its evidence ---------------------------------------------------------------------------

HITS = (SearchHit(STEEL_URL, "Steel index"),)
SINCE, NOW = date(2026, 4, 1), date(2026, 11, 6)


def _answer(**given: Any) -> move_step.Answer:
    base: dict[str, Any] = {
        "found": True, "change_pct": "8", "from_date": "2026-04-01", "to_date": "2026-11-01",
        "sources": [{"url": STEEL_URL, "title": "Steel index", "quote": "Bearing steel prices rose 8% since April."}],
    }  # fmt: skip
    return move_step.Answer.model_validate({**base, **given})


def test_a_percent_that_a_quoted_sentence_holds_is_accepted() -> None:
    assert move_step.check(_answer(), HITS, SINCE, NOW) == (D("8.00"), [])


def test_a_number_that_is_in_no_quoted_sentence_is_rejected() -> None:
    change, why = move_step.check(_answer(change_pct="9"), HITS, SINCE, NOW)

    assert change is None and "9% is not in a quoted sentence" in why[0]


def test_two_prices_in_the_quotes_give_a_percent_that_code_works_out() -> None:
    sources = [{"url": STEEL_URL, "title": "t", "quote": "Steel was Rs 50,000 a tonne in April and Rs 54,000 now."}]
    # the model's own 50 is not used; the two prices are
    answer = _answer(change_pct="50", price_from="50000", price_to="54000", sources=sources)

    assert move_step.check(answer, HITS, SINCE, NOW) == (D("8.00"), [])


def test_two_prices_must_both_be_in_a_quote() -> None:
    sources = [{"url": STEEL_URL, "title": "t", "quote": "Steel is Rs 54,000 a tonne now."}]
    answer = _answer(change_pct=None, price_from="50000", price_to="54000", sources=sources)

    change, why = move_step.check(answer, HITS, SINCE, NOW)

    assert change is None and "both in a quoted sentence" in why[0]


def test_a_fall_is_read_from_the_sentence_without_a_minus_sign() -> None:
    sources = [{"url": STEEL_URL, "title": "t", "quote": "Copper fell 3% over the period."}]

    assert move_step.check(_answer(change_pct="-3", sources=sources), HITS, SINCE, NOW)[0] == D("-3.00")
    change, why = move_step.check(_answer(change_pct="3", sources=sources), HITS, SINCE, NOW)
    assert change is None and "other way" in why[0]


def test_a_source_the_search_never_returned_is_not_evidence() -> None:
    invented = [{"url": "https://made-up.example/x", "title": "t", "quote": "Steel rose 8% since April."}]

    change, why = move_step.check(_answer(sources=invented), HITS, SINCE, NOW)

    assert change is None and "returned" in why[0]


@pytest.mark.parametrize(
    "quote",
    [
        "Steel was quoted on 8 May.",
        "Steel prices were reviewed in 2008, and 8 buyers were asked.",
        "Steel was 8 dollars cheaper than in the 8th edition.",
    ],
)
def test_a_percent_must_be_written_as_a_percentage_not_a_day_or_a_year(quote: str) -> None:
    sources = [{"url": STEEL_URL, "title": "t", "quote": quote + " Prices rose."}]

    change, why = move_step.check(_answer(change_pct="8", sources=sources), HITS, SINCE, NOW)

    assert change is None and "8% is not in a quoted sentence" in why[0]


@pytest.mark.parametrize(
    "quote",
    [
        "Steel rose 8%.",
        "Steel rose 8 %.",
        "Steel rose 8 per cent.",
        "Steel rose 8 percent.",
        "Steel is up +8%.",
        "Steel is higher by 8.0 percent.",
        "Steel: +8% on the period.",
    ],  # fmt: skip
)
def test_a_percent_written_the_usual_ways_is_accepted(quote: str) -> None:
    sources = [{"url": STEEL_URL, "title": "t", "quote": quote}]

    assert move_step.check(_answer(sources=sources), HITS, SINCE, NOW)[0] == D("8.00")


def test_a_quote_that_gives_no_direction_does_not_pass() -> None:
    sources = [{"url": STEEL_URL, "title": "t", "quote": "Steel stood at 8% on the index since April."}]

    for pct in ("8", "-8"):
        change, why = move_step.check(_answer(change_pct=pct, sources=sources), HITS, SINCE, NOW)
        assert change is None and "does not say whether the price rose or fell" in why[0]


def test_a_sign_in_the_quote_is_a_direction() -> None:
    down = [{"url": STEEL_URL, "title": "t", "quote": "Steel index: -3% since April."}]

    assert move_step.check(_answer(change_pct="-3", sources=down), HITS, SINCE, NOW)[0] == D("-3.00")
    change, why = move_step.check(_answer(change_pct="3", sources=down), HITS, SINCE, NOW)
    assert change is None and "other way" in why[0]


@pytest.mark.parametrize(
    ("quote", "pct", "ok"),
    [
        ("Wage settlements added 6.0% to labour cost since April.", "6.0", True),
        ("Labour cost grew 6.0% since April.", "6.0", True),
        ("Labour cost was reduced by 6.0% since April.", "-6.0", True),
        ("Wage settlements added 6.0% to labour cost since April.", "-6.0", False),
    ],
)
def test_added_and_reduced_are_directions(quote: str, pct: str, ok: bool) -> None:
    sources = [{"url": STEEL_URL, "title": "t", "quote": quote}]

    change, why = move_step.check(_answer(change_pct=pct, sources=sources), HITS, SINCE, NOW)
    assert (change == D(pct).quantize(D("0.01"))) if ok else (change is None and "other way" in why[0])


@pytest.mark.parametrize(
    "quote",
    [
        "Steel was 50,000 on 8 May 2026 and 54,000 on 1 November 2026.",  # numbers with no currency or unit
        "On 8 May 2026 steel was 50,000 and on 1 Nov 2026 it was 54,000.",
        "Steel in 2026 cost Rs 54,000 a tonne, in 2025 about 2025.",  # a year is not the lower price
    ],
)
def test_two_prices_must_be_amounts_not_dates_or_years(quote: str) -> None:
    sources = [{"url": STEEL_URL, "title": "t", "quote": quote}]
    prices = {"price_from": "50000", "price_to": "54000"}
    if "2025" in quote:
        prices = {"price_from": "2025", "price_to": "54000"}

    change, why = move_step.check(_answer(change_pct=None, sources=sources, **prices), HITS, SINCE, NOW)

    assert change is None and "both in a quoted sentence" in why[0]


@pytest.mark.parametrize(
    "quote",
    [
        "Steel was $50,000 per tonne in April and $54,000/tonne now.",
        "Steel went from 50,000 a tonne in April to 54,000 a tonne now.",
        "Steel went from 50,000 rupees in April to 54,000 rupees now.",
        "Steel went from INR 50000 in April to INR 54000 now.",
    ],
)
def test_two_prices_with_a_currency_or_a_unit_are_amounts(quote: str) -> None:
    sources = [{"url": STEEL_URL, "title": "t", "quote": quote}]

    answer = _answer(change_pct=None, price_from="50000", price_to="54000", sources=sources)
    assert move_step.check(answer, HITS, SINCE, NOW) == (D("8.00"), [])


def test_two_prices_in_the_wrong_order_for_the_direction_the_quote_states_are_refused() -> None:
    sources = [{"url": STEEL_URL, "title": "t", "quote": "Steel fell from Rs 54,000 to Rs 50,000 a tonne."}]
    answer = _answer(change_pct=None, price_from="50000", price_to="54000", sources=sources)

    change, why = move_step.check(answer, HITS, SINCE, NOW)

    assert change is None and "other way" in why[0]


@pytest.mark.parametrize(
    ("hits", "kept"),
    [
        ((SearchHit(STEEL_URL, "Steel index"),), [(STEEL_URL, "Steel index")]),
        ((SearchHit("ftp://steel.example/index", "Steel index"),), []),
    ],
)
def test_the_stored_sources_are_the_searchs_own_http_pages_never_the_models_address(
    shop: Session, hits: tuple[SearchHit, ...], kept: list[tuple[str, str]]
) -> None:
    _confirmed(shop, "B", [f.Driver("Steel", D(50))], "50")
    quote = "Bearing steel rose 8% since April."
    claimed = "javascript://steel.example/index"  # the same host and path as the hit, another scheme
    answer = {"found": True, "change_pct": "8", "from_date": "2026-04-01", "to_date": "2026-11-01",
              "sources": [{"url": claimed, "title": "Click me", "quote": quote}]}  # fmt: skip

    class Gateway(FakeGateway):
        def search(self, route: str, messages: list[dict[str, str]], **kw: Any) -> Searched:
            return Searched(self._done(json.dumps(answer)), hits)

    got = move_step.find(shop, Gateway(), "Steel", SINCE, NOW)

    assert [(s["url"], s["title"]) for s in got.sources] == kept
    assert (got.status == "found") == bool(kept)
    stored = shop.execute(text("select sources::text from driver_move")).scalar_one()
    assert "javascript" not in stored and "Click me" not in stored


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ({"to_date": "2026-08-01"}, "too old"),
        ({"from_date": "2026-06-01"}, "start near"),
        ({"to_date": None}, "dates are missing"),
        ({"from_date": "2026-11-03", "to_date": "2026-11-01"}, "not in order"),
    ],
)
def test_the_dates_must_be_recent_in_order_and_start_near_the_date_asked(given: dict[str, Any], expected: str) -> None:
    change, why = move_step.check(_answer(**given), HITS, SINCE, NOW)

    assert change is None and expected in why[0]


# ---- the gateway's web search: a canned Anthropic reply ---------------------------------------------------------------


def _message(content: list[dict[str, Any]], stop: str) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={"id": "m", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5", "content": content,
              "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 20}},
    )  # fmt: skip


SEARCHED = [
    {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "steel price"}},
    {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": [
        {"type": "web_search_result", "url": STEEL_URL, "title": "Steel index", "encrypted_content": "x", "page_age": "1 day"},
    ]},
]  # fmt: skip


def test_the_search_call_resumes_a_paused_turn_and_returns_the_json_and_the_pages_found(db: Session) -> None:
    seen: list[dict[str, Any]] = []

    def handler(r: httpx2.Request) -> httpx2.Response:
        body = json.loads(r.content)
        seen.append(body)
        assert body["tools"][0]["type"] == "web_search_20250305" and "format" not in body["output_config"]
        if len(seen) == 1:
            return _message(SEARCHED, "pause_turn")
        return _message([{"type": "text", "text": 'Found it: {"found": true, "change_pct": 8} done'}], "end_turn")

    claude = AnthropicAdapter("key", http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    gateway = Gateway(
        {"anthropic": claude}, {"driver_move": [("anthropic", "claude-sonnet-5-5")]}, sleep=lambda s: None
    )

    got = gateway.search("driver_move", [{"role": "user", "content": "Steel since April"}], db=db)

    assert got.completion.text == '{"found": true, "change_pct": 8}'
    assert got.hits == (SearchHit(STEEL_URL, "Steel index"),)
    assert len(seen) == 2 and seen[1]["messages"][-1]["role"] == "assistant"  # the paused turn went back
    assert (got.completion.tokens_in, got.completion.tokens_out) == (200, 40)


def test_the_search_needs_a_claude_model_on_the_route(db: Session) -> None:
    gateway = Gateway({}, {"driver_move": [("groq", "openai/gpt-oss-20b")]}, sleep=lambda s: None)

    with pytest.raises(BadRequest, match="web search needs a Claude model"):
        gateway.search("driver_move", [{"role": "user", "content": "Steel since April"}], db=db)


# ---- a world with recipes ---------------------------------------------------------------------------------------------


@dataclass
class FakeGateway:
    """Step A answers with `recipe`; step B with what `moves` holds for the driver named in the question (a percent and
    the sentence that holds it), else 'nothing found'."""

    recipe: recipe_step.Recipe | None = None
    moves: dict[str, tuple[str, str]] | None = None
    asked: list[str] | None = None

    def _done(self, body: str = "") -> Completion:
        return Completion(body, "fake", "model", 0, 0, D(0), 0, 1)

    def extract(self, route: str, messages: list[dict[str, str]], schema: Any, **kw: Any) -> Extraction[Any]:
        assert self.recipe is not None and route in ("cost_recipe", "cost_recipe.strong")
        return Extraction(self.recipe, self._done())

    def search(self, route: str, messages: list[dict[str, str]], **kw: Any) -> Searched:
        assert route == "driver_move"
        driver = messages[-1]["content"].split("Cost driver: ")[1].split("\n")[0]
        if self.asked is not None:
            self.asked.append(driver)
        found = (self.moves or {}).get(driver.casefold())
        answer: dict[str, Any] = {"found": False, "sources": []}
        if found:
            answer = {
                "found": True, "change_pct": found[0], "from_date": "2026-04-01", "to_date": "2026-11-01",
                "sources": [{"url": STEEL_URL, "title": "Index", "quote": found[1]}],
            }  # fmt: skip
        return Searched(self._done(json.dumps(answer)), HITS)


MOVES = {
    "steel": ("8", "Bearing steel rose 8% since April."),
    "energy": ("5", "Industrial power tariffs went up 5% over the period."),
    "labour": ("6", "Wages in the sector were higher by 6% on the year."),
}
RECIPE = recipe_step.Recipe(
    drivers=[
        recipe_step.DriverShare(name="Steel", share=D(40), reason="the rings are bearing steel"),
        recipe_step.DriverShare(name="Energy", share=D(10), reason="heat treatment"),
        recipe_step.DriverShare(name="Labour", share=D(20), reason="grinding and assembly"),
    ],
    fixed_share=D(30),
)


def _logins(shop: Session) -> dict[str, int]:
    """The shop's logins, made once per test."""
    if "logins" not in shop.info:
        shop.info["logins"] = _make(shop)
    return dict(shop.info["logins"])


def _buyer(shop: Session) -> sod.Actor:
    return sod.user(_logins(shop)["buyer"])


def _confirmed(shop: Session, item: str, drivers: list[f.Driver] = BEARING, fixed: str = "30") -> None:
    cost_recipe.confirm(shop, "item", item, _buyer(shop), TODAY, drivers=drivers, fixed_share=D(fixed))
    shop.commit()


def _paid(shop: Session, item: str, price: str, on: date = PAID_ON, po: str = "OLD-1") -> None:
    shop.execute(
        text(
            "insert into order_history (po_no, line_no, item_code, location_code, ordered_on, qty, uom, unit_price) "
            "values (:po, 1, :i, 'WH-BLR', :on, 10, 'NOS', :p)"
        ),
        {"po": po, "i": item, "on": on, "p": price},
    )
    shop.commit()


def test_a_confirmed_recipe_with_the_weeks_driver_moves_suggests_the_target_and_the_walk_away(shop: Session) -> None:
    _confirmed(shop, "B")

    got = cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY, gateway=FakeGateway(moves=MOVES))

    assert got["status"] == "ready"
    assert (got["suggested_target"], got["suggested_walk_away"]) == ("444.04", "457.10")
    assert got["working_line"].endswith("Fixed 30% · Move +4.9%") and got["no_data_drivers"] == []
    assert {s["driver"] for s in got["sources"]} == {"Steel", "Energy", "Labour"}
    assert all(s["url"] == STEEL_URL and s["quote"] for s in got["sources"])


def test_a_proposed_recipe_that_nobody_confirmed_gives_no_market_check(shop: Session) -> None:
    gateway = FakeGateway(recipe=RECIPE, moves=MOVES, asked=[])

    cost_recipe.propose(shop, shop.info["slug"], gateway, "item", "B", _buyer(shop), TODAY)
    got = cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY, gateway=gateway)

    assert got["status"] == "no_market_check" and got["reason"] == "recipe_not_confirmed"
    assert got["suggested_target"] is None and gateway.asked == []  # no search was made for it


def test_an_item_without_a_recipe_gives_no_market_check(shop: Session) -> None:
    got = cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY)

    assert (got["status"], got["reason"]) == ("no_market_check", "no_recipe")


def test_an_item_never_bought_here_gives_no_market_check(shop: Session) -> None:
    _confirmed(shop, "B")

    assert cost_suggestion.suggest(shop, "B", None, None, TODAY)["reason"] == "no_last_paid"


def test_the_weeks_driver_move_is_looked_up_once_and_shared_by_items_with_that_driver(shop: Session) -> None:
    _confirmed(shop, "A", [f.Driver("Steel", D(50)), f.Driver("Labour", D(20))], "30")
    _confirmed(shop, "B")
    gateway = FakeGateway(moves=MOVES, asked=[])

    cost_suggestion.suggest(shop, "A", D("100.00"), date(2026, 4, 20), TODAY, gateway=gateway)
    cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY, gateway=gateway)  # last paid in April too

    assert sorted(gateway.asked or []) == ["Energy", "Labour", "Steel"]  # Steel and Labour once, not twice
    # the next week it is looked up again
    from p2p.formulas.calendar import pin_today

    pin_today(date(2026, 11, 13))
    cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, date(2026, 11, 13), gateway=gateway)
    assert len(gateway.asked or []) == 6


def test_the_get_reads_only_what_is_kept_and_never_asks_a_model(shop: Session) -> None:
    _confirmed(shop, "B")
    gateway = FakeGateway(moves=MOVES, asked=[])

    before = cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY)
    cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY, gateway=gateway)
    after = cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY)

    assert (before["status"], before["reason"]) == ("no_market_check", "no_data")  # nothing kept yet
    assert after["status"] == "ready" and after["suggested_target"] == "444.04"


def test_no_data_for_any_driver_gives_no_market_check_and_is_not_searched_again_that_week(shop: Session) -> None:
    _confirmed(shop, "B")
    gateway = FakeGateway(moves={}, asked=[])

    first = cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY, gateway=gateway)
    cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY, gateway=gateway)

    assert (first["status"], first["reason"]) == ("no_market_check", "no_data")
    assert first["no_data_drivers"] == ["Steel", "Energy", "Labour"] and len(gateway.asked or []) == 3
    rejected = shop.execute(
        text("select count(*) from audit_event where action = 'ai_step.rejected' and entity = 'driver_move'")
    )
    assert rejected.scalar_one() == 3


def test_one_driver_without_data_counts_as_no_change_and_is_named(shop: Session) -> None:
    _confirmed(shop, "B")
    gateway = FakeGateway(moves={"steel": MOVES["steel"], "labour": MOVES["labour"]})

    got = cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY, gateway=gateway)

    assert got["status"] == "ready" and got["no_data_drivers"] == ["Energy"]
    assert D(got["move_pct"]) == D("4.4") and got["suggested_target"] == "441.93"  # 415 x 1.044 x 1.02 = 441.9252


def test_an_answer_whose_number_is_not_in_its_quote_is_stored_as_no_data(shop: Session) -> None:
    _confirmed(shop, "B", [f.Driver("Steel", D(50))], "50")
    gateway = FakeGateway(moves={"steel": ("9", "Bearing steel rose 8% since April.")})

    got = cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY, gateway=gateway)

    assert (got["status"], got["reason"]) == ("no_market_check", "no_data")
    why = shop.execute(text("select reason from driver_move where status = 'no_data'")).scalar_one()
    assert "9% is not in a quoted sentence" in why


def test_the_job_looks_up_aged_items_of_open_rfqs_with_quotes_in(shop: Session, outbox: Outbox) -> None:
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "5", None, "C1")])
    _confirmed(shop, "B")
    _paid(shop, "B", "415.00")
    gateway = FakeGateway(moves=MOVES, asked=[])
    assert cost_suggestion.refresh_open_rfqs(shop, gateway, TODAY) == 0  # no quote yet

    _quote(shop, rfq, "S1", "480")

    assert cost_suggestion.refresh_open_rfqs(shop, gateway, TODAY) == 1
    assert sorted(gateway.asked or []) == ["Energy", "Labour", "Steel"]
    assert cost_suggestion.for_line(shop, rfq, 1, TODAY)["suggested_target"] == "444.04"


def test_the_job_leaves_an_item_last_paid_within_the_aged_days_alone(shop: Session, outbox: Outbox) -> None:
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "5", None, "C1")])
    _quote(shop, rfq, "S1", "480")
    _confirmed(shop, "B")
    _paid(shop, "B", "415.00", date(2026, 9, 1))  # 66 days
    gateway = FakeGateway(moves=MOVES, asked=[])

    assert cost_suggestion.refresh_open_rfqs(shop, gateway, TODAY) == 0 and gateway.asked == []
    assert shop.execute(text("select value from org_setting where key = 'cost_recipe_aged_days'")).scalar_one() == "90"


# ---- the API: who may, and the audit row ------------------------------------------------------------------------------


@pytest.fixture
def fake_gateway() -> Any:
    gateway = FakeGateway(recipe=RECIPE, moves=MOVES, asked=[])
    ui_api.use_gateway(gateway)  # type: ignore[arg-type]
    yield gateway
    ui_api.use_gateway(None)


def _actions(shop: Session) -> list[str]:
    shop.rollback()
    return [r[0] for r in shop.execute(text("select action from audit_event order by id"))]


def test_a_buyer_proposes_confirms_checks_and_applies_and_each_write_leaves_an_audit_row(
    shop: Session, outbox: Outbox, fake_gateway: FakeGateway
) -> None:
    slug, logins = shop.info["slug"], _logins(shop)
    buyer = _headers(slug, logins["buyer"], "Buyer")
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "5", None, "C1")])
    _quote(shop, rfq, "S1", "480")
    _paid(shop, "B", "415.00")

    proposed = client.post("/api/cost-recipes/item/B/propose", headers=buyer)
    assert proposed.status_code == 200 and proposed.json()["proposed"]["status"] == "proposed"
    assert proposed.json()["in_force"] is None
    assert proposed.json()["proposed"]["decided_by"] is None  # nobody has confirmed it yet
    waiting = client.get(f"/api/rfqs/{rfq}/lines/1/cost-suggestion", headers=buyer).json()
    assert (waiting["status"], waiting["reason"]) == ("no_market_check", "recipe_not_confirmed")

    confirmed = client.post(
        "/api/cost-recipes/item/B/confirm", json={"reason": "checked with the plant"}, headers=buyer
    )
    assert confirmed.status_code == 200 and confirmed.json()["in_force"]["status"] == "confirmed"
    assert confirmed.json()["in_force"]["source"] == "ai" and confirmed.json()["proposed"] is None
    assert confirmed.json()["in_force"]["decided_by"] == sod.user(logins["buyer"]).identity  # the confirmer is shown
    assert client.get(f"/api/rfqs/{rfq}/lines/1/cost-suggestion", headers=buyer).json()["reason"] == "no_data"

    checked = client.post(f"/api/rfqs/{rfq}/lines/1/cost-suggestion/check", headers=buyer).json()
    assert checked["status"] == "ready" and checked["suggested_target"] == "444.04"
    applied = client.post(f"/api/rfqs/{rfq}/lines/1/cost-suggestion/apply", headers=buyer)
    assert applied.status_code == 200 and applied.json()["suggested_walk_away"] == "457.10"
    taken = shop.execute(
        text("select target, walk_away, working from rfq_cost_target where rfq_no = :r"), {"r": rfq}
    ).one()
    assert tuple(taken)[:2] == (D("444.04"), D("457.10")) and "Move +4.9%" in taken[2]
    page = client.get(f"/api/rfqs/{rfq}/negotiation", headers=buyer).json()["items"][0]["plan"]
    assert (page["target"], page["walk_away"], page["target_basis"]) == ("444.04", "457.10", "cost_recipe")
    assert page["basis_ref"]["source"] == "cost recipe" and page["walk_default"] == "457.10"
    assert page["ask"] == "415.00"  # the last price paid is still the first round's ask
    assert award_walk_away.for_rfq(shop, rfq, TODAY) == {1: D("457.10")}  # and it is the award's gate

    audited = _actions(shop)
    assert {"cost_recipe.proposed", "cost_recipe.confirmed", "rfq.cost_recipe.applied", "ai_step.accepted"} <= set(
        audited
    )


def test_a_person_edits_the_proposal_and_the_edit_is_the_one_confirmed(
    shop: Session, fake_gateway: FakeGateway
) -> None:
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")
    client.post("/api/cost-recipes/item/B/propose", headers=buyer)

    edited = client.post(
        "/api/cost-recipes/item/B/confirm", headers=buyer,
        json={"drivers": [{"name": "Steel", "share": "50"}, {"name": "Labour", "share": "20"}], "fixed_share": "30"},
    )  # fmt: skip

    assert edited.status_code == 200
    live = edited.json()["in_force"]
    assert live["source"] == "person" and [d["name"] for d in live["drivers"]] == ["Steel", "Labour"]
    assert edited.json()["proposed"] is None  # the proposal it replaced is closed


@pytest.mark.parametrize(
    "body", [{"drivers": [{"name": "Steel", "share": "50"}], "fixed_share": "30"}, {"fixed_share": "30"}]
)
def test_a_recipe_that_does_not_add_up_is_refused(shop: Session, body: dict[str, Any]) -> None:
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")

    refused = client.post("/api/cost-recipes/item/B/confirm", json=body, headers=buyer)

    assert refused.status_code in (409, 422)
    assert shop.execute(text("select count(*) from cost_recipe")).scalar_one() == 0


def test_five_drivers_are_refused_by_the_api(shop: Session) -> None:
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")
    five = [{"name": n, "share": "10"} for n in "ABCDE"]

    refused = client.post(
        "/api/cost-recipes/item/B/confirm", json={"drivers": five, "fixed_share": "50"}, headers=buyer
    )

    assert refused.status_code == 422 and "1 to 4 cost drivers" in refused.json()["detail"]


def test_a_model_answer_whose_shares_do_not_add_up_is_not_stored_as_a_proposal(
    shop: Session, fake_gateway: FakeGateway
) -> None:
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")
    fake_gateway.recipe = recipe_step.Recipe(drivers=RECIPE.drivers, fixed_share=D(35))  # 105

    refused = client.post("/api/cost-recipes/item/B/propose", headers=buyer)

    assert refused.status_code == 422 and "add up to 100" in refused.json()["detail"]
    assert shop.execute(text("select count(*) from cost_recipe")).scalar_one() == 0


@pytest.mark.parametrize("bad", ["Infinity", "-Infinity", "NaN"])
def test_a_share_that_is_not_a_finite_number_is_refused_with_422(shop: Session, bad: str) -> None:
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")
    path = "/api/cost-recipes/item/B/confirm"

    in_driver = client.post(
        path, json={"drivers": [{"name": "Steel", "share": bad}], "fixed_share": "50"}, headers=buyer
    )
    in_fixed = client.post(
        path, json={"drivers": [{"name": "Steel", "share": "50"}], "fixed_share": bad}, headers=buyer
    )

    assert in_driver.status_code == 422 and in_fixed.status_code == 422
    assert shop.execute(text("select count(*) from cost_recipe")).scalar_one() == 0


def test_a_requester_may_not_propose_confirm_check_or_apply(
    shop: Session, outbox: Outbox, fake_gateway: FakeGateway
) -> None:
    slug = shop.info["slug"]
    requester = _headers(slug, _logins(shop)["keeper"], "Requester")
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "5", None, "C1")])

    for path, body in [
        ("/api/cost-recipes/item/B/propose", None),
        ("/api/cost-recipes/item/B/confirm", {"drivers": [{"name": "Steel", "share": "50"}], "fixed_share": "50"}),
        (f"/api/rfqs/{rfq}/lines/1/cost-suggestion/check", None),
        (f"/api/rfqs/{rfq}/lines/1/cost-suggestion/apply", None),
    ]:
        assert client.post(path, json=body, headers=requester).status_code == 403, path
    assert client.get("/api/cost-recipes/item/B", headers=requester).status_code == 403
    assert fake_gateway.asked == [] and shop.execute(text("select count(*) from cost_recipe")).scalar_one() == 0


def test_taking_a_suggestion_with_nothing_to_take_is_refused_and_writes_nothing(shop: Session, outbox: Outbox) -> None:
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "5", None, "C1")])

    refused = client.post(f"/api/rfqs/{rfq}/lines/1/cost-suggestion/apply", headers=buyer)

    assert refused.status_code == 409
    assert shop.execute(text("select count(*) from rfq_cost_target")).scalar_one() == 0


def test_a_category_default_is_used_by_an_item_without_its_own_recipe(shop: Session) -> None:
    cost_recipe.confirm(shop, "category", "C1", _buyer(shop), TODAY, drivers=BEARING, fixed_share=D(30))
    shop.commit()

    got = cost_suggestion.suggest(shop, "B", D("415.00"), PAID_ON, TODAY, gateway=FakeGateway(moves=MOVES))

    assert got["status"] == "ready" and got["suggested_target"] == "444.04"


def test_a_new_version_starts_today_or_later_and_closes_the_one_in_force(shop: Session) -> None:
    _confirmed(shop, "B")

    cost_recipe.confirm(shop, "item", "B", _buyer(shop), TODAY, drivers=[f.Driver("Steel", D(60))], fixed_share=D(40),
                        effective_from=date(2026, 12, 1))  # fmt: skip
    shop.commit()
    rows = shop.execute(
        text(
            "select version, effective_from, effective_to from cost_recipe where status = 'confirmed' order by version"
        )
    ).all()

    assert [tuple(r) for r in rows] == [(1, TODAY, date(2026, 11, 30)), (2, date(2026, 12, 1), None)]
    with pytest.raises(cost_recipe.RecipeError, match="today or later"):
        cost_recipe.confirm(shop, "item", "B", _buyer(shop), TODAY, drivers=BEARING, fixed_share=D(30),
                            effective_from=date(2026, 11, 1))  # fmt: skip
    assert cost_recipe.in_force(shop, "B", date(2026, 11, 20)).version == 1  # type: ignore[union-attr]
    assert cost_recipe.in_force(shop, "B", date(2026, 12, 2)).version == 2  # type: ignore[union-attr]
