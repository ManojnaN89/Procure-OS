"""E365: the suggested target from a cost recipe (negotiation spec section 2), written from the spec alone, no live model.

The RFQ of the worked example with its first quotes. The model (the recipe proposal) and the web search (the drivers' price moves)
are faked; the sums are the platform's and the oracle's (`negot.suggestion_of`: one rounding, half up, at the end).
- Without a confirmed recipe the page says 'No market check' and suggests nothing; a proposed (AI) recipe is not confirmed either.
- A recipe whose shares do not total 100 (drivers + fixed share) is refused.
- Bearing (last paid 415.00): steel +8.0% x 40, energy +5.0% x 10, labour +6.0% x 20, fixed 30: move +4.9%, suggested target 444.04 and
  walk-away 457.10 (rounding early would give 444.05 and 457.11). The working line reads 'Steel +8.0% x 40% = +3.2% ... Move +4.9%'.
- Copper (last paid 858.00): copper +12.0% x 85, fixed 15: move +10.2%, target 964.43, walk-away 992.79 (rounding early: 992.80).
- Gasket (last paid 18.50): one driver whose search sentence has no number: 'no data' counts as 0, the suggestion is last paid x 1.02 / 1.05.
- The search is asked for the move since the last-paid date (2 November 2026).
- Nothing changes until the buyer's click: the page's target and walk-away stay the same, then equal the suggestion after 'Use
  suggestion', which leaves an audit row with the sources.
"""

import importlib
from datetime import UTC, datetime
from typing import Any

import aif
import negot as N
from g9 import Apex, js
from lib import Outcome

# --- names this eval assumes (all in evals/negot.py): RECIPE_PROPOSE, RECIPE_CONFIRM, SUGGESTION, SUGGESTION_USE, WEB_SEARCH_HOOK, NO_MARKET_CHECK ---

ID = "E365"
TITLE = "The cost-recipe suggestion: bearing 444.04 / 457.10, copper 964.43 / 992.79, no market check without a recipe, nothing applied until the click"
REQUIREMENT = (
    "Negotiation spec s2: a confirmed recipe (1-4 drivers plus a fixed share, total 100); the driver moves come from a cited search "
    "(the quoted sentence must contain the number, else no data = 0); the sums are code; only the buyer's click applies it"
)
PREFIX = "e365"
URL = "https://example.invalid/market/{}"
MOVES = {  # driver -> (percent change since the last-paid date, the sentence the fake search quotes)
    "Steel": ("8.0", "Steel prices rose 8.0% between 2 November and 14 December 2026."),
    "Energy": ("5.0", "Industrial power tariffs went up 5.0% since 2 November 2026."),
    "Labour": ("6.0", "Wage settlements added 6.0% to labour cost since 2 November 2026."),
    "Copper": ("12.0", "LME copper is 12.0% higher than on 2 November 2026."),
    "Paper": (None, "Paper board prices have moved a lot lately."),  # no number in the sentence: no data
}  # fmt: skip


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    sc = N.spec_scene(co, box, 0)
    ln = sc.lines
    mod_name, attr = N.WEB_SEARCH_HOOK
    try:
        module = importlib.import_module(mod_name)
        real = getattr(module, attr)
    except (ImportError, AttributeError) as exc:
        raise N.Missing("WEB_SEARCH_HOOK", f"{mod_name}.{attr} does not exist ({exc})") from None
    asked: list[str] = []

    def fake_search(*args: Any, **kwargs: Any) -> Any:
        """Answers whichever driver it is asked about, in every shape a result could be read in."""
        seen = repr((args, kwargs))
        asked.append(seen)
        name = next((d for d in MOVES if d.lower() in seen.lower()), None)
        if name is None:
            return []
        _, sentence = MOVES[name]
        hit = {"driver": name, "url": URL.format(name.lower()), "source": URL.format(name.lower()), "title": f"{name} index",
               "quote": sentence, "snippet": sentence, "text": sentence, "sentence": sentence}  # fmt: skip
        return [hit]

    recipe = {
        "drivers": [
            {"name": "Steel", "share": 40},
            {"name": "Energy", "share": 10},
            {"name": "Labour", "share": 20},
        ],
        "fixed_share": 30,
    }
    setattr(module, attr, fake_search)
    try:
        with aif.no_live_models(aif.Model(default=recipe)):
            _cases(co, out, check, sc, ln, asked, recipe)
    finally:
        setattr(module, attr, real)


def _suggestion(co: Apex, sc: N.Scene, line: int) -> dict[str, Any]:
    r = N.call(
        co,
        "Buyer",
        "GET",
        N.SUGGESTION.format(rfq=sc.rfq),
        "SUGGESTION",
        params={"line": line},
    )
    return js(r) | {"_status": r.status_code}


def _cases(
    co: Apex,
    out: Outcome,
    check: Any,
    sc: N.Scene,
    ln: dict[str, int],
    asked: list[str],
    recipe: dict[str, Any],
) -> None:
    bearing, copper, gasket = ln[N.BEARING], ln[N.COPPER], ln[N.GASKET]
    before = {
        c: (sc.item(c)["plan"]["target"], sc.item(c)["plan"]["walk_away"]) for c in (N.BEARING, N.COPPER, N.GASKET)
    }

    # ---- no confirmed recipe: no market check; an AI proposal is not a recipe in force ---------------------------------------
    s = _suggestion(co, sc, bearing)
    check(
        N.NO_MARKET_CHECK in N.deep_text(s),
        f"without a recipe the page should say '{N.NO_MARKET_CHECK}': {N.deep_text(s)[:200]}",
    )
    check(not N.figure(N.deep_text(s), "444.04"), "a suggestion appeared with no recipe")
    r = N.call(
        co,
        "Buyer",
        "POST",
        N.RECIPE_PROPOSE.format(item=N.BEARING),
        "RECIPE_PROPOSE",
        {},
    )
    check(
        r.status_code in (200, 201, 202),
        f"the recipe proposal answered {r.status_code} {r.text[:200]}",
    )
    s = _suggestion(co, sc, bearing)
    check(
        N.NO_MARKET_CHECK in N.deep_text(s),
        "an unconfirmed (AI-proposed) recipe was used for a market check",
    )

    # ---- shares must total 100 -------------------------------------------------------------------------------------------------
    bad = N.call(
        co,
        "Buyer",
        "POST",
        N.RECIPE_CONFIRM.format(item=N.BEARING),
        "RECIPE_CONFIRM",
        {**recipe, "fixed_share": 29},
    )
    check(
        bad.status_code in (409, 422),
        f"a recipe totalling 99 answered {bad.status_code}, expected a refusal",
    )
    ok = N.call(
        co,
        "Buyer",
        "POST",
        N.RECIPE_CONFIRM.format(item=N.BEARING),
        "RECIPE_CONFIRM",
        recipe,
    )
    check(
        ok.status_code in (200, 201),
        f"confirming the bearing recipe answered {ok.status_code} {ok.text[:200]}",
    )
    cu = {"drivers": [{"name": "Copper", "share": 85}], "fixed_share": 15}
    ok = N.call(
        co,
        "Buyer",
        "POST",
        N.RECIPE_CONFIRM.format(item=N.COPPER),
        "RECIPE_CONFIRM",
        cu,
    )
    check(
        ok.status_code in (200, 201),
        f"confirming the copper recipe answered {ok.status_code} {ok.text[:200]}",
    )
    ga = {"drivers": [{"name": "Paper", "share": 50}], "fixed_share": 50}
    ok = N.call(
        co,
        "Buyer",
        "POST",
        N.RECIPE_CONFIRM.format(item=N.GASKET),
        "RECIPE_CONFIRM",
        ga,
    )
    check(
        ok.status_code in (200, 201),
        f"confirming the gasket recipe answered {ok.status_code} {ok.text[:200]}",
    )

    # ---- the sums ---------------------------------------------------------------------------------------------------------
    cases = [
        (
            "bearing",
            bearing,
            N.D("415.00"),
            [(N.D(40), N.D("8.0")), (N.D(10), N.D("5.0")), (N.D(20), N.D("6.0"))],
            ("444.04", "457.10"),
        ),
        (
            "copper",
            copper,
            N.D("858.00"),
            [(N.D(85), N.D("12.0"))],
            ("964.43", "992.79"),
        ),
        (
            "gasket (no number in the sentence)",
            gasket,
            N.D("18.50"),
            [(N.D(50), N.D(0))],
            None,
        ),
    ]
    results: dict[str, str] = {}
    for label, line, paid, drivers, spec in cases:
        _, target, walk = N.suggestion_of(paid, drivers)
        if spec:
            check(
                (str(target), str(walk)) == spec,
                f"the eval's own {label} sums are {target} / {walk}, the spec says {spec}",
            )
        s = _suggestion(co, sc, line)
        check(s["_status"] == 200, f"{label}: the suggestion answered {s['_status']}")
        text = N.deep_text(s)
        check(
            N.figure(text, target) and N.figure(text, walk),
            f"{label}: the suggestion should be {target} / {walk}; the page says {text[:300]}",
        )
        if label == "bearing":
            check(
                "+4.9%" in text and "+8.0%" in text and "40%" in text and "+3.2%" in text,
                f"the bearing's working line is not in the spec's form ('Steel +8.0% × 40% = +3.2% ... Move +4.9%'): {text[:300]}",
            )
            check(
                URL.format("steel") in text,
                "the cited source of the steel move is not on the page",
            )
        results[label] = f"{target} / {walk}"
    check(
        any("2026-11-02" in a or "2 November 2026" in a or "02 Nov" in a for a in asked),
        "the search was not asked for the move since the last-paid date (2 Nov 2026)",
    )

    # ---- nothing changes until the click ------------------------------------------------------------------------------------
    for code in (N.BEARING, N.COPPER, N.GASKET):
        now = (sc.item(code)["plan"]["target"], sc.item(code)["plan"]["walk_away"])
        check(
            now == before[code],
            f"{code}: the target / walk-away moved to {now} before anybody clicked 'Use suggestion' (was {before[code]})",
        )
    mark = datetime.now(UTC)
    r = N.call(
        co,
        "Buyer",
        "POST",
        N.SUGGESTION_USE.format(rfq=sc.rfq),
        "SUGGESTION_USE",
        {"line": bearing},
    )
    check(
        r.status_code == 200,
        f"'Use suggestion' answered {r.status_code} {r.text[:200]}",
    )
    plan = sc.item(N.BEARING)["plan"]
    check(
        (N.D(plan["target"]), N.D(plan["walk_away"])) == (N.D("444.04"), N.D("457.10")),
        f"after the click the bearing's target / walk-away are {plan['target']} / {plan['walk_away']}, expected 444.04 / 457.10",
    )
    rows = co.qd(
        "select action, entity, coalesce(before::text, '') || ' ' || coalesce(after::text, '') || ' ' || coalesce(reason, '') as blob from audit_event where at >= :t",
        t=mark,
    )
    check(
        any("444.04" in x["blob"] for x in rows),
        f"no audit row records the applied suggestion ({[x['action'] for x in rows]})",
    )
    check(
        any(URL.format("steel") in x["blob"] for x in rows),
        "no audit row keeps the sources of the applied suggestion",
    )
    other = sc.item(N.COPPER)["plan"]
    check(
        (other["target"], other["walk_away"]) == before[N.COPPER],
        "the click on the bearing changed the copper's limits",
    )
    out.metrics["suggestions"] = results
    out.metrics["checks"] = check.done
