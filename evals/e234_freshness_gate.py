"""E234: stock too old to trust cannot be confirmed, and the message says how old it is and what the company allows.

Independence: written from WP6 (the review's §2.6 row 4, G10) and the dataset. The company's threshold is a policy this
eval sets to a value it chooses (30 days), so nothing here depends on a default in the code. The shelf's age is made by
this eval: the generator's stock history is moved back sixty days at the plant, which is what a stale shelf is.

Scenarios: with the threshold at thirty days, confirming the check answers 409 and the message names the item, the
place, the age (sixty days) and the threshold; with the company's threshold at a hundred and twenty days the same check
goes through. A check's figures are untouched by a refusal.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import block1 as b
import env
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E234"
TITLE = "A stock check on a stale shelf is refused, naming the age and the company's threshold"
REQUIREMENT = (
    "WP6 (review §2.6 row 4, G10): a per-company freshness threshold; a confirmation is refused with the age and the "
    "threshold; the refusal changes nothing"
)
PREFIX = "e234"
CKN = "PLT-CKN"
ITEM = "RM-06"  # the bearing, whose shelf the demo reset leaves at forty
D = Decimal


def run(ctx: Any) -> Outcome:
    env.forget_tenants(PREFIX)
    try:
        return _run(ctx)
    finally:
        env.forget_tenants(PREFIX)


def _run(ctx: Any) -> Outcome:
    from fastapi.testclient import TestClient

    from p2p.main import app
    from p2p.platform import audit, routing, tenants
    from p2p.requests import demand, material

    out = Outcome(True)
    check = b.Checker(out)
    lib.capture_mail()
    world = lib.build_world(PREFIX)
    try:
        client = TestClient(app)
        report = demand.import_demand(world.db, lib.DATASET, tenant=world.slug)
        check(report.rejected == [], f"the dataset's demand was not loaded: {report.rejected[:3]}")
        _setting(world, "stock_freshness_days", "30")

        # given the plant's stock history last moved sixty days before the business day
        _age(world, 60)
        asked = client.post("/api/material-requests/check", headers=world.headers("Store"), json={})
        check(asked.status_code == 200, f"the check answered {asked.status_code}: {asked.text[:200]}")
        # the button leaves a check that is already waiting for the storekeeper as it is (it was proposed when the demand
        # was loaded, before the shelf grew old); the change this eval makes replaces it, as the event does
        material.store_check(world.db, audit.SYSTEM, tenant=world.slug, trigger="event")
        world.db.commit()
        proposals = client.get("/api/store-checks", headers=world.headers("Store")).json()
        mo1 = next(p for p in proposals if str(p.get("order_no")) == "PRO-CKN-2627-00001")

        # when the storekeeper confirms it
        refused = client.post(f"/api/store-checks/{mo1['no']}/confirm", headers=world.headers("Store"))
        message = (
            refused.json().get("detail", "")
            if refused.headers.get("content-type", "").startswith("application/json")
            else refused.text
        )
        check(refused.status_code == 409, f"the confirmation answered {refused.status_code}: {message[:200]}")
        check("days ago" in message and "60" in message, f"the refusal does not say how old the stock is: {message!r}")
        check("30" in message, f"the refusal does not name the company's 30-day threshold: {message!r}")
        check("cannot be confirmed" in message, f"the refusal is not a plain refusal: {message!r}")
        still = client.get("/api/store-checks", headers=world.headers("Store")).json()
        check(
            any(p["no"] == mo1["no"] for p in still),
            "the refused check is no longer waiting: a refusal must leave it as it was",
        )

        # and when the company decides a hundred and twenty days are acceptable, the same check goes through
        _setting(world, "stock_freshness_days", "120")
        done = client.post(f"/api/store-checks/{mo1['no']}/confirm", headers=world.headers("Store"))
        check(done.status_code == 200, f"the confirmation answered {done.status_code}: {done.text[:300]}")
        if done.status_code == 200:
            check(done.json().get("status") == "confirmed", f"the check is {done.json().get('status')}")
        out.metrics.update({"checks": check.done, "failed": len(check.failed), "age_days": 60})
        out.notes.append(
            "The age is read from the stock movements at the item's location, which is what a stale shelf means; the "
            "demo's own history ends about a month before the business day, so the threshold must be a company policy."
        )
        return out
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(world.slug)


def _age(world: lib.World, days: int) -> None:
    """Move the plant's stock history back, as a company whose stock data was last refreshed long ago."""
    world.db.execute(
        text("update stock_movement set date = :d where location_code = :loc"),
        {"d": date(2026, 11, 6) - timedelta(days=days), "loc": CKN},
    )
    world.db.commit()


def _setting(world: lib.World, key: str, value: str) -> None:
    world.db.execute(
        text(
            "insert into org_setting (key, value, description) values (:k, :v, 'eval E234') "
            "on conflict (key) do update set value = :v"
        ),
        {"k": key, "v": value},
    )
    world.db.commit()
