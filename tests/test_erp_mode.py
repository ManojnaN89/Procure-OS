"""Has an ERP or standalone: one choice in the company profile decides who owns the items and the bills of material,
whether MRP runs here, and what the menus show. Given a company, when its profile is set, then the Planner's upload, the
ownership matrix, MRP and /api/auth/me follow it. The last price paid is one setting for both features that read it."""

import csv
import io
import json
import secrets
import uuid
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.erp import ownership
from p2p.erp.entity_import import MASTERS
from p2p.main import app
from p2p.masters.schema import BY_NAME
from p2p.mrp import service as mrp
from p2p.platform import routing, tenants, users
from p2p.platform.sod import user
from p2p.platform.tokens import create_access_token
from p2p.sourcing import cost_suggestion, negotiation_map

client = TestClient(app)
Shop = tuple[str, dict[str, dict[str, str]], dict[str, int]]


def _headers(slug: str, uid: int, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


def _csv(fields: list[str], *rows: dict[str, str]) -> bytes:
    body = io.StringIO(newline="")
    writer = csv.DictWriter(body, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    return body.getvalue().encode()


def _item(code: str, name: str) -> dict[str, str]:
    return {
        "code": code, "name": name, "kind": "goods", "category_code": "PART", "base_uom": "EA", "purchase_uom": "EA",
        "make_or_buy": "buy", "active": "true", "stocked": "true", "batch_controlled": "false", "capex": "false",
        "inspection_required": "false", "serialised": "false", "hazardous": "false", "gst_rate_before": "18",
        "gst_rate_after": "18",
    }  # fmt: skip


def _item_file(*rows: dict[str, str]) -> bytes:
    return _csv([key for key, _ in BY_NAME["item"].columns if key not in ()], *rows)


@pytest.fixture
def shop(control_db: str) -> Iterator[Shop]:
    """A new company with a category and one item (as the Admin's own first load), an Admin and a Planner."""
    slug = "erpmode" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        logins = {}
        ids = {}
        for role in ("Admin", "Planner"):
            ids[role] = users.create_user(slug, f"{role.lower()}@{slug}.example", secrets.token_urlsafe(24), role, role)
            logins[role] = _headers(slug, ids[role], role)
        with Session(routing.engine_for(slug)) as db:
            db.execute(text("insert into company (code, legal_name, short_name) values ('C1', 'Mode Ltd', 'Mode')"))
            db.commit()
        category = _csv(["code", "name", "kind"], {"code": "PART", "name": "Parts", "kind": "goods"})
        loaded = client.post(
            "/api/masters/imports/bulk", headers=logins["Admin"], params={"dry_run": False},
            files=[("files", ("item_category.csv", category, "text/csv")),
                   ("files", ("item.csv", _item_file(_item("PART-1", "Original name")), "text/csv"))],
            data={"selections": json.dumps({})},
        )  # fmt: skip
        assert loaded.status_code == 200, loaded.text
        yield slug, logins, ids
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _profile(shop: Shop, code: str) -> Any:
    slug, logins, _ = shop
    return client.put("/api/setup/operating-profile", json={"profile": code, "reason": "test"}, headers=logins["Admin"])


def _upload(shop: Shop, role: str, kind: str, body: bytes) -> Any:
    return client.post(
        f"/api/masters/imports/{kind}", headers=shop[1][role], files={"file": (f"{kind}.csv", body, "text/csv")}
    )


def _name(shop: Shop) -> str:
    with Session(routing.engine_for(shop[0])) as db:
        return str(db.execute(text("select name from item where code = 'PART-1'")).scalar_one())


def _owners(shop: Shop, entity: str) -> set[str]:
    with Session(routing.engine_for(shop[0])) as db:
        return {
            str(o) for o in db.execute(text("select owner from field_owner where entity = :e"), {"e": entity}).scalars()
        }


def test_a_company_with_an_erp_keeps_items_read_only_and_does_not_run_mrp_here(shop: Shop) -> None:
    slug, logins, ids = shop
    # given a company whose ERP sends its own MRP results (A2)
    assert _profile(shop, "manufacturing_erp").status_code == 200

    # then the item fields are the ERP's
    assert _owners(shop, "item") == {"erp", "platform"}
    with Session(routing.engine_for(slug)) as db:
        assert ownership.erp_owned(db, "item") == set(ownership.ERP_DEFAULT["item"])
    # the Planner may not load items or bills of material: they come from the ERP
    refused = _upload(shop, "Planner", "item", _item_file(_item("PART-1", "Renamed by a person")))
    assert refused.status_code == 409 and "ERP" in refused.json()["detail"], refused.text
    assert _upload(shop, "Planner", "bom", b"parent_item_code\n").status_code == 409
    # and the Admin's own file does not change what the ERP keeps
    kept = _upload(shop, "Admin", "item", _item_file(_item("PART-1", "Renamed by the admin")))
    assert kept.status_code == 200 and kept.json()["changed"] == 0, kept.text
    assert _name(shop) == "Original name"
    # MRP is neither run nor released here
    with Session(routing.engine_for(slug)) as db:
        with pytest.raises(mrp.Conflict) as run:
            mrp.run(db, user(ids["Planner"]))
        assert run.value.code == "stage_conflict"
        with pytest.raises(mrp.Conflict):
            mrp.release(db, "MRP-2627-0001", user(ids["Planner"]))
    api = client.post("/api/mrp/run", headers=logins["Planner"], json={})
    assert api.status_code == 409 and api.json()["code"] == "stage_conflict"
    me = client.get("/api/auth/me", headers=logins["Planner"]).json()
    assert (me["has_erp"], me["manufactures"], me["mrp_from_erp"]) == (True, True, True)


def test_an_erp_that_sends_production_orders_keeps_the_items_the_erps_and_runs_mrp_here(shop: Shop) -> None:
    slug, logins, ids = shop
    assert _profile(shop, "manufacturing_erp_orders").status_code == 200

    assert _upload(shop, "Planner", "item", _item_file(_item("PART-1", "Renamed"))).status_code == 409
    with Session(routing.engine_for(slug)) as db:
        with pytest.raises(mrp.MrpError) as run:
            mrp.run(db, user(ids["Planner"]))
        assert not isinstance(run.value, mrp.Conflict)  # it got as far as the plan: there is no production order yet
    me = client.get("/api/auth/me", headers=logins["Planner"]).json()
    assert (me["has_erp"], me["mrp_from_erp"]) == (True, False)


def test_standalone_lets_the_planner_change_items_and_no_field_is_the_erps(shop: Shop) -> None:
    slug, logins, ids = shop
    # a new company starts as the default, standalone, with the ERP's rows still seeded: choosing standalone sets them
    assert _owners(shop, "item") == {"erp", "platform"}
    assert _profile(shop, "manufacturing_standalone").status_code == 200

    assert _owners(shop, "item") == {"platform"}
    with Session(routing.engine_for(slug)) as db:
        assert ownership.erp_owned(db, "item") == set()
        # what a sync carries of the other masters is the platform's too: it never overwrites a person's edit
        for spec in MASTERS.values():
            if spec.name != "item":
                assert ownership.platform_owned(db, spec.name), spec.name
        supplier = next(s for s in MASTERS.values() if s.name == "supplier")
        assert "legal_name" not in ownership.connector_fields(db, supplier)
        assert (
            db.execute(
                text("select count(*) from audit_event where action = 'company.field_owner_follows_profile'")
            ).scalar_one()
            == 1
        )
    # the Planner changes an item, and may load nothing else
    changed = _upload(shop, "Planner", "item", _item_file(_item("PART-1", "Renamed by the planner")))
    assert changed.status_code == 200 and changed.json()["changed"] == 1, changed.text
    assert _name(shop) == "Renamed by the planner"
    assert _upload(shop, "Planner", "supplier", b"code,legal_name\n").status_code == 403
    kinds = client.get("/api/masters/imports/kinds", headers=logins["Planner"]).json()
    assert [k["kind"] for k in kinds] == ["item", "bom"]
    # MRP is not refused for being managed by an ERP: it reaches the plan (none yet)
    with Session(routing.engine_for(slug)) as db:
        with pytest.raises(mrp.MrpError) as run:
            mrp.run(db, user(ids["Planner"]))
        assert not isinstance(run.value, mrp.Conflict)
    me = client.get("/api/auth/me", headers=logins["Planner"]).json()
    assert (me["has_erp"], me["manufactures"], me["mrp_from_erp"]) == (False, True, False)

    # and back to an ERP: the item fields are the ERP's again and the seeded platform rows of the others are gone
    assert _profile(shop, "manufacturing_erp_orders").status_code == 200
    assert _owners(shop, "supplier") == set()
    with Session(routing.engine_for(slug)) as db:
        assert ownership.erp_owned(db, "item") == set(ownership.ERP_DEFAULT["item"])


def test_choosing_the_profile_the_company_already_has_is_refused_once_the_items_follow_it(shop: Shop) -> None:
    assert _profile(shop, "manufacturing_standalone").status_code == 200
    again = _profile(shop, "manufacturing_standalone")
    assert again.status_code == 409


def test_a_services_company_has_no_mrp_and_no_bills(shop: Shop) -> None:
    assert _profile(shop, "services_trading").status_code == 200
    me = client.get("/api/auth/me", headers=shop[1]["Planner"]).json()
    assert (me["has_erp"], me["manufactures"]) == (False, False)


def test_a_last_price_paid_counts_for_one_number_of_days_in_both_features(shop: Shop) -> None:
    with Session(routing.engine_for(shop[0])) as db:
        keys = set(db.execute(text("select key from org_setting where key like '%days'")).scalars())
        assert "last_price_paid_days" in keys
        assert not keys & {"cost_recipe_aged_days", "negotiation_last_paid_max_days"}
        assert (cost_suggestion.aged_days(db), negotiation_map.last_paid_max_days(db)) == (90, 90)
        db.execute(text("update org_setting set value = '30' where key = 'last_price_paid_days'"))
        db.commit()
        assert (cost_suggestion.aged_days(db), negotiation_map.last_paid_max_days(db)) == (30, 30)
        assert cost_suggestion.is_aged(db, date(2026, 10, 1), date(2026, 12, 1))  # 61 days
