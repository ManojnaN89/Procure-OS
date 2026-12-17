"""Segregation of duties as a matrix (WP3): every pair of the five duties, and every two-person control in the catalogue,
refused for one person and satisfied by a second. A test that loops the catalogue, so a rule added later is covered."""

import itertools
import uuid
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import readiness, routing, sod, tenants, users

BACKEND = Path(readiness.__file__).resolve().parents[1]
ON = date(2026, 11, 6)
PASSWORD = "correct horse battery"


@pytest.fixture
def new_company(control_db: str) -> Iterator[Callable[[], tuple[str, Session]]]:
    """Each test gets a company of its own: what one matrix plants must not be seen by the next."""
    opened: list[tuple[str, Session]] = []

    def build() -> tuple[str, Session]:
        slug = "sx" + uuid.uuid4().hex[:8]
        assert tenants.create_tenant(slug, load_reference=False).ok
        db = Session(routing.engine_for(slug))
        opened.append((slug, db))
        return slug, db

    yield build
    for _, db in opened:
        db.close()
    routing.clear_engine_cache()
    for slug, _ in opened:
        tenants.drop_tenant(slug)


def _person(db: Session, slug: str, role: str) -> int:
    """A login with a profile, holding one role of the matrix (any role name: only its permissions matter here)."""
    name = role.lower().replace(".", "-").replace("_", "-")
    uid = users.create_user(slug, f"{name}.{uuid.uuid4().hex[:6]}@example.com", PASSWORD, role, "Requester")
    db.execute(
        text("insert into user_role (user_id, role) values (:u, :r)"),
        {"u": uid, "r": role},
    )
    db.commit()
    return uid


def _allow(db: Session, role: str, *actions: str) -> None:
    for action in actions:
        db.execute(
            text("insert into role_permission (role, action) values (:r, :a) on conflict do nothing"),
            {"r": role, "a": action},
        )
    db.commit()


# ---- the five duties of one case ------------------------------------------------------------------------------------


def test_every_pair_of_duties_is_refused_for_one_person() -> None:
    refused = 0
    for first, second in itertools.permutations(sod.DUTIES, 2):
        with pytest.raises(sod.SegregationError, match=f"already the {first}"):
            sod.check_segregation({first: sod.user(1)}, second, sod.user(1))
        refused += 1
    assert refused == len(sod.DUTIES) * (len(sod.DUTIES) - 1)


def test_a_second_person_is_always_allowed_for_every_pair() -> None:
    for first, second in itertools.permutations(sod.DUTIES, 2):
        sod.check_segregation({first: sod.user(1)}, second, sod.user(2))


def test_an_agent_counts_as_the_person_it_acts_for_in_every_pair() -> None:
    for first, second in itertools.permutations(sod.DUTIES, 2):
        agent = sod.Actor("agent", "assistant", acts_as="user:1")
        with pytest.raises(sod.SegregationError):
            sod.check_segregation({first: sod.user(1)}, second, agent)


def test_the_five_duties_need_five_different_people_and_not_four(
    new_company: Callable[[], tuple[str, Session]],
) -> None:
    slug, db = new_company()
    duties = [action for _, action in readiness.DUTIES]
    people = []
    for action in duties:
        role = f"One.{action}"
        _allow(db, role, action)
        people.append(_person(db, slug, role))
    readable = readiness.People(db, slug)
    assert readiness._duties(readable) == []

    # the payer's role moves to the invoice approver: four people for five duties
    db.execute(
        text("delete from user_role where user_id = :u and role = :r"),
        {"u": people[-1], "r": f"One.{duties[-1]}"},
    )
    db.execute(
        text("insert into user_role (user_id, role) values (:u, :r)"),
        {
            "u": people[-2],
            "r": f"One.{duties[-1]}",
        },  # the invoice approver also became the payer
    )
    db.commit()
    again = readiness.People(db, slug)
    problems = readiness._duties(again)
    assert problems and "no five different people" in problems[0]


# ---- every two-person control in the catalogue ----------------------------------------------------------------------


def _plain_permission(who: str) -> bool:
    return not who.startswith("chain:")


def test_every_control_is_named_by_a_module_that_exists_and_has_a_maker_and_a_checker() -> None:
    for rule in readiness.SEPARATION:
        assert rule.makers and rule.checkers and rule.what and rule.enforced_in, rule.code
        for module in rule.enforced_in:
            assert (BACKEND / module).is_file(), (rule.code, module)


def test_a_maker_who_is_also_the_only_checker_fails_the_control_for_every_rule_it_can_apply_to(
    new_company: Callable[[], tuple[str, Session]],
) -> None:
    """One person holding what starts a control and what finishes it: readiness names them for every such rule. Nothing
    is planted in the product: the permissions are given to one login, as a company could."""
    slug, db = new_company()
    role = "Both.Ends"
    maker_uid = _person(db, slug, role)
    rules = [r for r in readiness.SEPARATION if _plain_permission(r.makers) and _plain_permission(r.checkers)]
    assert len(rules) >= 10, [r.code for r in rules]
    seen = []
    for rule in rules:
        db.execute(text("delete from role_permission where role = :r"), {"r": role})
        _allow(db, role, rule.makers, rule.checkers)
        people = readiness.People(db, slug)
        problems = readiness._separation(db, people, ON)
        mine = [p for p in problems if f"({rule.code})" in p]
        assert any("could not get" in p for p in mine), (rule.code, problems)
        assert any(people.name(maker_uid) in p for p in mine), (rule.code, mine)
        seen.append(rule.code)

    # a second person who may check, and the maker able to start every control: each is the other's checker
    checker = _person(db, slug, "Second.Checker")
    assert checker
    _allow(db, role, *{r.makers for r in rules})
    _allow(db, "Second.Checker", *{r.checkers for r in rules})
    people = readiness.People(db, slug)
    left = [p for p in readiness._separation(db, people, ON) if any(f"({code})" in p for code in seen)]
    assert left == [], left
