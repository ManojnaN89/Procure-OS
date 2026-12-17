"""Brightwave is an IT services company: it makes nothing, so it has no production orders, no bills of materials and no MRP.

`demo reset brightwave --mrp` still connects the simulated ERP, whose plan names two finished goods the office buys
complete (a laptop and a joiner's kit). A production order must be for an item marked Make, and both are marked Buy, so
the ERP's plan is refused with that reason and nothing is planned. The company is standalone: no item field is the ERP's,
so the ERP's sync cannot overwrite what the company keeps. The office's demand comes from the joiner plan, reorder levels
and manual requests (tests/test_demand_import.py, tests/test_store_check.py), not from an MRP run.
"""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today, pin_today
from p2p.mrp import service as mrp
from p2p.platform import demo, erp_mode, routing, tenants, users
from p2p.platform.sod import user

STORY_DAY = date(2026, 11, 23)  # the reset day of Brightwave's story (company.yaml)
PLAN = ("MO-BLR-2627-0001", "MO-BLR-2627-0002")
BOUGHT = ("LP-01", "KIT-STD")


@dataclass
class Reset:
    slug: str
    db: Session
    sync: dict[str, Any]


@pytest.fixture(scope="module")
def reset(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Reset]:
    slug = "bwmrp" + uuid.uuid4().hex[:6]
    pin_today(STORY_DAY)  # the demand days are written for the story's reset day; the real day must not move them
    result = demo.reset_company(
        demo.company("brightwave"), tmp_path_factory.mktemp("brightwave-mrp") / "dataset", credentials=None, slug=slug,
        with_mrp=True,
    )  # fmt: skip
    assert result.sync is not None
    with Session(routing.engine_for(slug)) as session:
        yield Reset(slug, session, result.sync)
    pin_today(None)
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


def _count(db: Session, table: str) -> int:
    return int(db.execute(text(f"select count(*) from {table}")).scalar_one())  # noqa: S608 - fixed names


def test_the_erps_plan_is_refused_because_what_the_office_buys_is_not_made(reset: Reset) -> None:
    refused = {r["key"]: r["reason"] for r in reset.sync["records"] if r["entity"] == "production_plan"}

    assert sorted(refused) == sorted(PLAN)
    assert refused[PLAN[0]] == "Production orders need an item marked Make. LP-01 is marked Buy."
    assert refused[PLAN[1]] == "Production orders need an item marked Make. KIT-STD is marked Buy."
    assert (_count(reset.db, "production_order"), _count(reset.db, "bom"), _count(reset.db, "mrp_run")) == (0, 0, 0)
    marked = reset.db.execute(
        text("select code, make_or_buy from item where code = any(:c)"), {"c": list(BOUGHT)}
    ).all()
    assert {code: kind for code, kind in marked} == dict.fromkeys(BOUGHT, "buy")


def test_a_company_that_makes_nothing_has_no_mrp_and_no_bills(reset: Reset) -> None:
    assert not erp_mode.manufactures(reset.db) and not erp_mode.has_erp(reset.db)
    admin = users.user_id_by_email(reset.slug, "admin@brightwave.example")
    assert admin is not None

    with pytest.raises(mrp.MrpError, match="nothing to plan"):
        mrp.run(reset.db, user(admin), today=business_today())


def test_the_company_keeps_its_own_item_values_against_the_erps_sync(reset: Reset) -> None:
    owners = set(reset.db.execute(text("select owner from field_owner where entity = 'item'")).scalars())
    items = {r["key"]: r for r in reset.sync["records"] if r["entity"] == "item_master"}

    assert owners == {"platform"}
    assert {item["outcome"] for item in items.values()} == {"unchanged"}  # the ERP's lot and lead time are not taken
    assert reset.db.execute(text("select lot_size_min from item where code = 'KIT-STD'")).scalar_one() is None
