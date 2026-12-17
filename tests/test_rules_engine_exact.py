"""A decision table compares a Decimal exactly: a value a hair above the boundary is above it, even when its float
would round onto the boundary, and reproducing the decision later gives the same answer."""

import uuid
from collections.abc import Iterator
from decimal import Decimal as D

import pytest
from sqlalchemy.orm import Session
from test_rules_engine import ADMIN, approval_table

from p2p.platform import routing, tenants
from p2p.rules import engine

LIMIT = "123456789012345.66"  # 17 digits: its float is ...67 or ...65, never this number


def test_a_value_on_a_long_boundary_stays_in_the_lower_band() -> None:
    # Given a band "<= 123456789012345.66" and exactly that value
    table = engine._compile(approval_table(first_limit=LIMIT, second_limit=LIMIT + "1"))
    # When it is evaluated, then it belongs to the lower band (a float of it would be ...67, above the limit)
    assert table.evaluate(engine._json({"value": D(LIMIT)}))["result"]["approver"] == "manager"
    assert table.evaluate(engine._json({"value": D(LIMIT) + D("0.001")}))["result"]["approver"] == "dept_head"


def test_the_input_is_written_with_its_decimals_exact() -> None:
    data = {"value": D("0.10"), "lines": [D("3"), True, None, "PO"], "rate": D("1E+2")}
    assert engine._json(data) == '{"value": 0.10, "lines": [3, true, null, "PO"], "rate": 100}'
    with pytest.raises(engine.RuleError):
        engine._json({"value": D("NaN")})


@pytest.fixture
def db(control_db: str) -> Iterator[Session]:
    slug = "t" + uuid.uuid4().hex[:8]
    tenants.create_tenant(slug, load_reference=False)
    with Session(routing.engine_for(slug)) as session:
        yield session


def test_a_decision_on_a_long_boundary_is_reproduced_exactly(db: Session) -> None:
    engine.save_draft(db, "approval", approval_table(first_limit=LIMIT, second_limit=LIMIT + "1"), ADMIN)
    engine.publish(db, "approval", ADMIN)
    decision = engine.evaluate(db, "approval", {"value": D(LIMIT)}, ADMIN)
    assert decision.result["approver"] == "manager"
    assert engine.reproduce(db, decision.id)["approver"] == "manager"
