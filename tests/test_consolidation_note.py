"""The consolidation adviser (WP11): one grounded rewording, with the engine's template as the always-safe fallback."""

import json
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from p2p.agents import autonomy, capabilities
from p2p.ai_steps.gateway import Gateway
from p2p.platform import routing, sod, tenants
from p2p.sourcing import consolidation, consolidation_notes
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_ai_steps import Scripted
from test_consolidation_pricing import TODAY, _freight, _stored, _three, _world

GOOD = (
    "Option B, under consolidation rule company v1, costs Rs 9,303.25 against Rs 13,080.00 bought separately, "
    "saving Rs 3,776.75. The order total is Rs 10,361.58. One lot of 210 may leave all 3 lines short if it fails "
    "inspection."
)
CAUSE = "one lot of 210: if it fails inspection, all 3 lines are short"


@pytest.fixture
def shop(control_db: str) -> Iterator[Session]:
    slug = "cn" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with Session(routing.engine_for(slug)) as session:
            session.info["slug"] = slug
            _world(session)
            yield session
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _gateway(*answers: str) -> tuple[Gateway, Scripted]:
    provider = Scripted({"cheap": list(answers)})
    return Gateway(
        {"fake": provider},
        {"consolidation_note": [("fake", "cheap")]},
        sleep=lambda _: None,
    ), provider


def _answer(
    note: str = GOOD, *, option: str = "B", causes: list[str] | None = None
) -> str:
    return json.dumps({"note": note, "option": option, "causes": causes or []})


def _proposal(db: Session) -> int:
    _freight(db, "1200")
    _three(db)
    assert consolidation.suggest(db, TODAY).held == 3
    db.commit()
    row, options = _stored(db)
    assert set(options) == {"A", "B", "C", "D", "X"}
    assert row["recommended"] == "B"
    return int(row["id"])


def _row(db: Session, proposal_id: int) -> dict[str, Any]:
    return dict(
        db.execute(
            text("select * from consolidation_proposal where id = :i"),
            {"i": proposal_id},
        )
        .mappings()
        .one()
    )


def test_the_template_names_the_recommended_option_and_rule_version(
    shop: Session,
) -> None:
    proposal_id = _proposal(shop)

    row = _row(shop, proposal_id)

    assert row["explanation_source"] == "template"
    assert "Option B" in row["explanation"]
    assert "consolidation rule company v1" in row["explanation"]
    assert "9,303.25" in row["explanation"] and "13,080.00" in row["explanation"]


def test_a_faithful_note_is_kept_without_touching_the_figures_or_duplicating_the_recommendation(
    shop: Session,
) -> None:
    proposal_id = _proposal(shop)
    before = _row(shop, proposal_id)
    gateway, provider = _gateway(_answer(causes=[CAUSE]))

    assert consolidation_notes.explain(shop, proposal_id, gateway) == "ai"

    after = _row(shop, proposal_id)
    assert provider.calls == ["cheap"]
    assert after["explanation"] == GOOD
    assert after["explanation_source"] == "ai"
    assert "Option B" in after["explanation"] and "company v1" in after["explanation"]
    assert (
        after["options"],
        after["figures"],
        after["recommended"],
        after["saving"],
    ) == (
        before["options"],
        before["figures"],
        before["recommended"],
        before["saving"],
    )
    rec = (
        shop.execute(
            text("select * from recommendation where id = :i"),
            {"i": after["recommendation_id"]},
        )
        .mappings()
        .one()
    )
    assert rec["ai_note"] == GOOD and rec["ai_note_model"] == "fake/cheap"
    assert (
        shop.execute(
            text("select count(*) from recommendation where kind = 'consolidation'")
        ).scalar_one()
        == 1
    )
    accepted = shop.execute(
        text(
            "select entity, entity_id, model from audit_event where action = 'ai_step.accepted' order by id desc limit 1"
        )
    ).one()
    assert tuple(accepted) == ("consolidation_proposal", str(proposal_id), "fake/cheap")


def test_an_invented_number_keeps_the_template_and_is_recorded(shop: Session) -> None:
    proposal_id = _proposal(shop)
    template = _row(shop, proposal_id)["explanation"]
    gateway, _ = _gateway(_answer(GOOD.replace("9,303.25", "9,999.00")))

    assert consolidation_notes.explain(shop, proposal_id, gateway) == "template"

    row = _row(shop, proposal_id)
    assert (row["explanation"], row["explanation_source"]) == (template, "template")
    rejected = shop.execute(
        text(
            "select reason from audit_event where action = 'ai_step.rejected' order by id desc limit 1"
        )
    ).scalar_one()
    assert "number 9999" in rejected


def test_a_wrong_cause_keeps_the_template_and_is_recorded(shop: Session) -> None:
    proposal_id = _proposal(shop)
    template = _row(shop, proposal_id)["explanation"]
    gateway, _ = _gateway(
        _answer(causes=["the store has no capacity for the combined lot"])
    )

    assert consolidation_notes.explain(shop, proposal_id, gateway) == "template"

    row = _row(shop, proposal_id)
    assert (row["explanation"], row["explanation_source"]) == (template, "template")
    rejected = shop.execute(
        text(
            "select reason from audit_event where action = 'ai_step.rejected' order by id desc limit 1"
        )
    ).scalar_one()
    assert "the cause" in rejected and "is not in the proposal" in rejected


class _Unavailable:
    def extract(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no model available")


def test_a_model_failure_keeps_the_template_and_is_recorded(shop: Session) -> None:
    proposal_id = _proposal(shop)
    template = _row(shop, proposal_id)["explanation"]

    assert consolidation_notes.explain(shop, proposal_id, _Unavailable()) == "template"

    row = _row(shop, proposal_id)
    assert (row["explanation"], row["explanation_source"]) == (template, "template")
    reason = shop.execute(
        text(
            "select reason from audit_event where action = 'ai_step.rejected' order by id desc limit 1"
        )
    ).scalar_one()
    assert "RuntimeError: no model available" in reason


def test_a_different_option_or_a_ranking_is_refused(shop: Session) -> None:
    proposal_id = _proposal(shop)
    template = _row(shop, proposal_id)["explanation"]
    gateway, _ = _gateway(_answer(GOOD + " Option C ranks second.", option="B"))

    assert consolidation_notes.explain(shop, proposal_id, gateway) == "template"

    assert _row(shop, proposal_id)["explanation"] == template
    reason = shop.execute(
        text(
            "select reason from audit_event where action = 'ai_step.rejected' order by id desc limit 1"
        )
    ).scalar_one()
    assert "names other options C instead of only B" in reason


def test_the_sourcing_switch_off_makes_no_model_call(shop: Session) -> None:
    proposal_id = _proposal(shop)
    template = _row(shop, proposal_id)["explanation"]
    capabilities.switch_off(
        shop, shop.info["slug"], sod.user(1), "sourcing", "testing the switch"
    )
    gateway, provider = _gateway(_answer())

    assert consolidation_notes.explain(shop, proposal_id, gateway) == "template"

    assert provider.calls == []
    assert (
        _row(shop, proposal_id)["explanation"],
        _row(shop, proposal_id)["explanation_source"],
    ) == (
        template,
        "template",
    )
    assert (
        shop.execute(
            text("select count(*) from model_call where step = 'consolidation_note'")
        ).scalar_one()
        == 0
    )
    assert (
        shop.execute(
            text("select status from recommendation where kind = 'consolidation'")
        ).scalar_one()
        == "proposed"
    )
    assert (
        shop.execute(
            text("select count(*) from task where kind = 'ai_handover'")
        ).scalar_one()
        == 0
    )


def test_the_kill_switch_makes_no_model_call(shop: Session) -> None:
    proposal_id = _proposal(shop)
    autonomy.set_kill_switch(shop, sod.user(1), True, "testing the kill switch")
    gateway, provider = _gateway(_answer())

    assert consolidation_notes.explain(shop, proposal_id, gateway) == "template"

    assert provider.calls == []
    assert _row(shop, proposal_id)["explanation_source"] == "template"
    assert (
        shop.execute(
            text("select count(*) from model_call where step = 'consolidation_note'")
        ).scalar_one()
        == 0
    )


def test_a_missing_template_is_rebuilt_only_from_stored_figures(shop: Session) -> None:
    proposal_id = _proposal(shop)
    shop.execute(
        text("update consolidation_proposal set explanation = null where id = :i"),
        {"i": proposal_id},
    )
    shop.commit()
    gateway, provider = _gateway(_answer())

    assert consolidation_notes.explain(shop, proposal_id, gateway) == "ai"

    row = _row(shop, proposal_id)
    assert provider.calls == ["cheap"]
    assert row["explanation_source"] == "ai"
    assert Decimal("9303.25") == Decimal(row["figures"]["total"])
