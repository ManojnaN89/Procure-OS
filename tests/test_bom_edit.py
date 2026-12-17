"""A bill of materials changed on the screen (no file sent again): the change is the next version from a date, the
version before stays for history, the next MRP run explodes through the new quantity, a plan made before it can no
longer be released, a loop is refused, the ERP's bills and a person without `master.edit` are refused, and every change
leaves its audit row with the reason. One company never sees another's bills."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from stock_check_support import copy_demo_with_login_domain

from p2p.main import app
from p2p.masters import bom_edit
from p2p.mrp import service as mrp
from p2p.platform import audit, demo, erp_mode, routing, tenants, users
from p2p.platform.sod import user
from p2p.platform.tokens import create_access_token

ROOT = Path(__file__).resolve().parents[1]
APEX = ROOT / "data" / "datasets" / "apex-v1"
D = Decimal
TODAY = date(2026, 11, 6)  # the tests' business day (conftest)
ORDER = "MO-BOM-EDIT"
client = TestClient(app)


@dataclass
class World:
    slug: str
    db: Session
    domain: str

    def uid(self, login: str) -> int:
        found = users.user_id_by_email(self.slug, f"{login}@{self.domain}")
        assert found is not None, login
        return found

    def headers(self, login: str) -> dict[str, str]:
        role = self.db.execute(
            text("select role from user_profile where user_id = :u"),
            {"u": self.uid(login)},
        ).scalar()
        return {"Authorization": f"Bearer {create_access_token(self.uid(login), self.slug, str(role))}"}


def make_world(tmp: Path) -> World:
    slug = "be" + uuid.uuid4().hex[:8]
    profile = demo.company("apex")
    domain = copy_demo_with_login_domain(profile, APEX, tmp / "apex", slug)
    demo.reset_company(profile, tmp / "apex", credentials=None, slug=slug)
    return World(slug, Session(routing.engine_for(slug)), domain)


def set_profile(db: Session, profile: str) -> None:
    """The company's operating profile, and the ownership matrix that follows it."""
    db.rollback()
    db.execute(text("update company set operating_profile = :p"), {"p": profile})
    erp_mode.follow_ownership(db, audit.SYSTEM, profile, reason="test")
    db.commit()


@pytest.fixture(scope="module")
def world(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    w = make_world(tmp_path_factory.mktemp("bom"))
    set_profile(w.db, "manufacturing_standalone")  # Apex's ERP keeps its bills; standalone, the Planner does
    try:
        yield w
    finally:
        w.db.close()
        routing.clear_engine_cache()
        tenants.drop_tenant(w.slug)


def lines_of(db: Session, parent: str, version: int) -> dict[str, tuple[Decimal, Decimal]]:
    rows = db.execute(
        text(
            "select l.component_item_code, l.qty_per, l.scrap_pct from bom_line l join bom b on b.id = l.bom_id "
            "where b.parent_item_code = :p and b.version = :v"
        ),
        {"p": parent, "v": version},
    ).all()
    return {r[0]: (r[1], r[2]) for r in rows}


def current_version(db: Session, parent: str) -> int:
    db.rollback()
    return int(
        db.execute(
            text("select max(version) from bom where parent_item_code = :p"),
            {"p": parent},
        ).scalar_one()
    )


def edited(
    db: Session,
    parent: str,
    changes: dict[str, str | None],
    add: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """The lines in force with these quantities changed (None takes the component off) and these added."""
    tree = db.execute(
        text(
            "select l.line_no, l.component_item_code, l.qty_per, l.scrap_pct from bom_line l join bom b on b.id = l.bom_id "
            "where b.parent_item_code = :p and b.version = (select max(version) from bom where parent_item_code = :p) "
            "order by l.line_no"
        ),
        {"p": parent},
    ).all()
    out = []
    for no, code, qty, scrap in tree:
        if code in changes and changes[code] is None:
            continue
        out.append({"line_no": no, "component_item_code": code, "qty_per": changes.get(code) or str(qty),
                    "scrap_pct": str(scrap)})  # fmt: skip
    out += [{"component_item_code": c, "qty_per": q} for c, q in (add or {}).items()]
    return out


def gross(result: dict[str, object], item: str) -> Decimal:
    lines = result["lines"]
    assert isinstance(lines, list)
    return sum((D(str(ln["gross"])) for ln in lines if ln["item_code"] == item), D(0))


def test_copper_wire_up_to_20_kg_is_a_new_version_and_the_next_mrp_run_needs_20_kg_per_pump(
    world: World,
) -> None:
    # given Apex planned here, FG-01 taking 1.8 kg of copper wire (RM-08), and an open order for 10 pumps planned on it
    w = world
    old = current_version(w.db, "FG-01")
    assert lines_of(w.db, "FG-01", old)["RM-08"][0] == D("1.8")
    w.db.execute(
        text(
            "insert into production_order (order_no, product_code, qty, need_by, location_code, status, source) "
            "values (:o, 'FG-01', 10, :d, 'PLT-CKN', 'open', 'erp')"
        ),
        {"o": ORDER, "d": date(2026, 12, 21)},
    )
    w.db.commit()
    planner = user(w.uid("planner"))
    before = mrp.run(w.db, planner, plan=ORDER)
    assert gross(before, "RM-08") == D("18")

    # when the Planner sets it to 20 kg from today, with a reason
    response = client.put(
        "/api/bom/FG-01",
        json={
            "lines": edited(w.db, "FG-01", {"RM-08": "20"}),
            "reason": "New winding: thicker coil",
        },
        headers=w.headers("planner"),
    )

    # then a new version in force from today; the old one is still there as it was
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["version"], body["previous_version"], body["effective_from"]) == (
        old + 1,
        old,
        TODAY.isoformat(),
    )
    assert lines_of(w.db, "FG-01", old + 1)["RM-08"] == (D("20.0000"), D("0.0000"))
    assert lines_of(w.db, "FG-01", old)["RM-08"][0] == D("1.8")
    assert len(lines_of(w.db, "FG-01", old + 1)) == len(lines_of(w.db, "FG-01", old))
    shown = client.get("/api/bom/FG-01", headers=w.headers("planner")).json()
    assert shown["version"] == old + 1 and shown["editable"] is True
    rm08 = next(ln for ln in shown["lines"] if ln["component_item_code"] == "RM-08")
    assert rm08["qty_per"] == "20.0000"
    history = client.get("/api/bom/FG-01/versions", headers=w.headers("planner")).json()
    assert [v["version"] for v in history][:2] == [old + 1, old]
    assert history[0]["source"] == "platform" and history[0]["reason"] == "New winding: thicker coil"
    # the order it reaches is named, and the plan made before it can no longer be released
    assert ORDER in [o["order_no"] for o in body["orders"]] and before["no"] in body["stale_runs"]
    with pytest.raises(mrp.Conflict) as refused:
        mrp.release(w.db, str(before["no"]), planner)
    assert refused.value.code == "stale_run"
    w.db.rollback()
    # and the next MRP run needs 20 kg per pump
    after = mrp.run(w.db, planner, plan=ORDER)
    assert gross(after, "RM-08") == D("200")

    # the audit row says who, before, after and why
    row = w.db.execute(
        text(
            "select actor_id, before, after, reason from audit_event where action = 'bom.edit' order by id desc limit 1"
        )
    ).one()
    assert row.actor_id == str(w.uid("planner")) and row.reason == "New winding: thicker coil"
    was = {ln["component_item_code"]: ln["qty_per"] for ln in row.before["lines"]}
    now = {ln["component_item_code"]: ln["qty_per"] for ln in row.after["lines"]}
    assert (was["RM-08"], now["RM-08"], row.after["version"]) == ("1.8", "20", old + 1)


def test_adding_and_taking_off_a_component_and_scrap_make_one_more_version(
    world: World,
) -> None:
    w = world
    old = current_version(w.db, "FG-02")
    first = sorted(lines_of(w.db, "FG-02", old))[0]
    lines = edited(w.db, "FG-02", {first: None}, add={"RM-01": "0.5"})
    lines[0]["scrap_pct"] = "2.5"
    done = bom_edit.save_version(w.db, user(w.uid("planner")), "FG-02", lines, reason="Redesign")
    new = lines_of(w.db, "FG-02", done["version"])
    assert done["version"] == old + 1 and first not in new and new["RM-01"] == (D("0.5000"), D("0.0000"))
    assert new[lines[0]["component_item_code"]][1] == D("2.5000")
    assert first in lines_of(w.db, "FG-02", old)  # the old version is unchanged


def test_a_change_from_a_later_date_leaves_today_on_the_old_version(
    world: World,
) -> None:
    w = world
    old = current_version(w.db, "FG-02")
    starts = date(2026, 12, 1)
    done = bom_edit.save_version(
        w.db, user(w.uid("planner")), "FG-02", edited(w.db, "FG-02", {}, add={"RM-03": "3"}),
        effective_from=starts, reason="From December",
    )  # fmt: skip
    assert done["effective_from"] == starts.isoformat()
    shown = client.get("/api/bom/FG-02", headers=w.headers("planner")).json()
    assert shown["version"] == old  # today still reads the version before
    with pytest.raises(bom_edit.BomEditError, match="today or later"):
        bom_edit.save_version(
            w.db, user(w.uid("planner")), "FG-02", edited(w.db, "FG-02", {}, add={"RM-10": "1"}),
            effective_from=date(2026, 11, 1), reason="Backdated",
        )  # fmt: skip


def test_a_loop_is_refused_and_nothing_is_written(world: World) -> None:
    w = world
    versions = w.db.execute(text("select count(*) from bom")).scalar_one()
    # RM-08 made of FG-01, which is made with RM-08
    response = client.put(
        "/api/bom/RM-08",
        json={
            "lines": [{"component_item_code": "FG-01", "qty_per": "1"}],
            "reason": "Loop",
        },
        headers=w.headers("planner"),
    )
    assert response.status_code == 422 and "loops" in response.json()["detail"]
    assert "RM-08" in response.json()["detail"] and "FG-01" in response.json()["detail"]
    itself = client.put(
        "/api/bom/FG-01",
        json={
            "lines": [
                *edited(w.db, "FG-01", {}),
                {"component_item_code": "FG-01", "qty_per": "1"},
            ],
            "reason": "x",
        },
        headers=w.headers("planner"),
    )
    assert itself.status_code == 422 and "loops" in itself.json()["detail"]
    assert w.db.execute(text("select count(*) from bom")).scalar_one() == versions


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"lines": [], "reason": "x"}, "at least one component"),
        (
            {
                "lines": [{"component_item_code": "RM-08", "qty_per": "0"}],
                "reason": "x",
            },
            "above zero",
        ),
        (
            {"lines": [{"component_item_code": "NOPE", "qty_per": "1"}], "reason": "x"},
            "not an item",
        ),
        (
            {
                "lines": [{"component_item_code": "RM-08", "qty_per": "1", "scrap_pct": "100"}],
                "reason": "x",
            },
            "Scrap",
        ),
        (
            {
                "lines": [{"component_item_code": "RM-08", "qty_per": "1"}] * 2,
                "reason": "x",
            },
            "listed twice",
        ),
        (
            {
                "lines": [{"component_item_code": "RM-08", "qty_per": "1"}],
                "reason": " ",
            },
            "Say why",
        ),
    ],
)
def test_a_wrong_change_is_refused_with_the_reason(world: World, change: dict[str, object], says: str) -> None:
    response = client.put("/api/bom/FG-02", json=change, headers=world.headers("planner"))
    assert response.status_code == 422 and says in response.json()["detail"]


def test_an_unchanged_bill_is_not_a_new_version(world: World) -> None:
    w = world
    old = current_version(w.db, "FG-01")
    response = client.put(
        "/api/bom/FG-01",
        json={"lines": edited(w.db, "FG-01", {}), "reason": "same"},
        headers=w.headers("planner"),
    )
    assert response.status_code == 422 and "Nothing changed" in response.json()["detail"]
    assert current_version(w.db, "FG-01") == old


def test_without_master_edit_the_change_is_refused(world: World) -> None:
    w = world
    response = client.put(
        "/api/bom/FG-01",
        json={"lines": edited(w.db, "FG-01", {"RM-08": "3"}), "reason": "Buyer tries"},
        headers=w.headers("buyer"),
    )
    assert response.status_code == 403
    shown = client.get("/api/bom/FG-01", headers=w.headers("buyer"))
    if shown.status_code == 200:  # a person who may read the bill sees why it is read only
        assert shown.json()["editable"] is False


def test_the_erps_bills_are_read_only_here(world: World) -> None:
    w = world
    set_profile(w.db, "manufacturing_erp_orders")
    try:
        old = current_version(w.db, "FG-01")
        response = client.put(
            "/api/bom/FG-01",
            json={
                "lines": edited(w.db, "FG-01", {"RM-08": "3"}),
                "reason": "ERP keeps it",
            },
            headers=w.headers("planner"),
        )
        assert response.status_code == 409 and "kept by the ERP" in response.json()["detail"]
        assert current_version(w.db, "FG-01") == old
        shown = client.get("/api/bom/FG-01", headers=w.headers("planner")).json()
        assert shown["editable"] is False and "ERP" in shown["read_only_reason"]
    finally:
        set_profile(w.db, "manufacturing_standalone")


def test_one_company_never_changes_or_reads_anothers_bill(world: World, tmp_path: Path) -> None:
    other = make_world(tmp_path)
    try:
        set_profile(other.db, "manufacturing_standalone")
        theirs = current_version(other.db, "FG-01")
        mine = current_version(world.db, "FG-01")
        response = client.put(
            "/api/bom/FG-01",
            json={
                "lines": edited(world.db, "FG-01", {"RM-08": "7"}),
                "reason": "Mine only",
            },
            headers=world.headers("planner"),
        )
        assert response.status_code == 200
        assert current_version(other.db, "FG-01") == theirs and current_version(world.db, "FG-01") == mine + 1
        assert lines_of(other.db, "FG-01", theirs)["RM-08"][0] == D("1.8")
        history = client.get("/api/bom/FG-01/versions", headers=other.headers("planner")).json()
        assert "Mine only" not in [v["reason"] for v in history]
        # a token of one company on another's bill is refused before any read
        forged = {"Authorization": f"Bearer {create_access_token(world.uid('planner'), other.slug, 'Planner')}"}
        assert client.put("/api/bom/FG-01", json={"lines": [], "reason": "x"}, headers=forged).status_code in (401, 403)
    finally:
        other.db.close()
        routing.clear_engine_cache()
        tenants.drop_tenant(other.slug)
