"""Acceptance: drive a fresh simulated ERP plan to a purchase order in Chromium."""

import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from shutil import copytree
from typing import Any
from urllib.parse import urlsplit

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

pytest.importorskip("playwright")

from playwright.sync_api import Browser, Locator, Page, Request, expect
from test_web_shell import LAPTOP, URL, browser, open_page, serve  # noqa: F401 - pytest fixture

from p2p.erp.sync import ensure_connection
from p2p.formulas.calendar import business_now, business_today
from p2p.platform import demo, routing, tenants, users, worker
from p2p.platform.sod import user

SLUG = "veridian"
MAIDA = "RM-MAIDA"


@pytest.fixture
def veridian(control_db: str, tmp_path: Path) -> Iterator[Session]:
    profile = demo.company(SLUG)
    export = demo.ensure_dataset(tmp_path / "export", profile)
    # Reset masters and opening balances, but leave the production plan at the ERP until the browser syncs it.
    for folder in ("master", "history"):
        copytree(export / folder, tmp_path / folder)
    try:
        demo.reset_company(profile, dataset=tmp_path, credentials=None)
        with Session(routing.engine_for(SLUG)) as db:
            admin = users.user_id_by_email(SLUG, "admin@veridian.example")
            assert admin is not None
            ensure_connection(  # the export is stamped with the pinned day, as `demo reset` stamps its own: never in the future
                db,
                user(admin),
                dataset=export,
                name=profile.erp_name,
                system=profile.erp_system,
                exported_at=business_now(),
            )
            with serve(business_day=business_today().isoformat()):
                yield db
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(SLUG)


def sign_in(browser: Browser, role: str, writes: list[tuple[str, str]]) -> Page:
    page = open_page(browser, LAPTOP)

    def watch(request: Request) -> None:
        path = urlsplit(request.url).path
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not path.startswith("/api/auth/"):
            writes.append((path, request.headers.get("content-type", "")))

    page.on("request", watch)
    page.goto(URL)
    page.locator("#loginEmail").fill(f"{role}@veridian.example")
    page.locator("#loginPassword").fill(demo.DEV_PASSWORD)
    page.locator("#loginButton").click()
    expect(page.locator("#loginOverlay")).to_be_hidden()
    return page


def click_post(page: Page, button: str | Locator, path: str) -> dict[str, Any]:
    if isinstance(button, str):
        button = page.get_by_role("button", name=button, exact=True)
    with page.expect_response(
        lambda response: response.request.method == "POST" and urlsplit(response.url).path == path
    ) as received:
        button.click()
    response = received.value
    assert response.ok, (response.status, response.text())
    return response.json()


def assert_plan(db: Session, sync_id: int, mrp: str) -> None:
    orders = {
        "MO-2627-0001": ("FG-CC-75", Decimal(900), "2026-12-10"),
        "MO-2627-0002": ("FG-BT-150", Decimal(520), "2026-12-14"),
        "MO-2627-0003": ("FG-GL-250", Decimal(640), "2026-12-17"),
        "MO-2627-0004": ("FG-CS-100", Decimal(360), "2026-12-21"),
    }
    record = db.execute(
        text(
            "select o.order_no, o.product_code, o.qty, o.need_by, d.source from production_order o "
            "join demand_import d on d.id = o.import_id "
            "join erp_sync_record e on e.key = o.order_no and e.entity = 'production_plan' and e.outcome = 'loaded' "
            "where e.run_id = :sync"
        ),
        {"sync": sync_id},
    )
    assert {  # the import is named by the connection's system (erp:simulated)
        no: (sku, qty, day.isoformat()) for no, sku, qty, day, source in record if source == "ERP:erp:simulated"
    } == orders
    plan = db.execute(text("select parameters from mrp_run where no = :no"), {"no": mrp}).scalar_one()
    assert {o["order_no"]: (o["product_code"], Decimal(o["qty"]), o["need_by"]) for o in plan["orders"]} == orders
    assert plan["location"] == "PLT-BLR"


def assert_maida_order(db: Session, mrp: str, mr: str, check: str, pr: str) -> str:
    order = (
        db.execute(
            text("""
            select p.no, p.supplier_code, p.contract_code, p.status, p.total, p.touchless, p.rule_code,
                p.touchless_checks, p.touchless_rule, p.sent_at, pl.source, pl.unit_price, pl.qty, rl.qty as pr_qty,
                b.qty as pegged, sl.from_stock, sl.uncovered, mrq.basis
            from mrp_run m
            join material_requirement mrq on mrq.mrp_run_id = m.id
            join material_request_line ml on ml.requirement_id = mrq.id
            join stock_check sc on sc.mr_no = ml.mr_no and sc.status = 'confirmed'
            join stock_check_line sl on sl.check_id = sc.id and sl.mr_line_id = ml.id
            join material_request_buy b on b.mr_line_id = ml.id
            join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no
            join po_line pl on pl.request_no = rl.request_no and pl.request_line_no = rl.line_no
            join po p on p.no = pl.po_no and p.request_no = rl.request_no
            where m.no = :mrp and ml.mr_no = :mr and sc.no = :sc and rl.request_no = :pr and pl.item_code = :item
            """),
            {"mrp": mrp, "mr": mr, "sc": check, "pr": pr, "item": MAIDA},
        )
        .mappings()
        .all()
    )
    # one order line for the request line of 1,000; the material request now has more than one maida line set
    # against it (156 and 844 today), so the figures are summed over them
    assert len({row["no"] for row in order}) == 1
    pegged = sum((row["pegged"] for row in order), Decimal(0))
    uncovered = sum((row["uncovered"] for row in order), Decimal(0))
    order = order[0]
    assert (order["supplier_code"], order["source"], order["contract_code"]) == ("SUP-001", "contract", "CNT-0003")
    assert (order["qty"], order["pr_qty"], pegged, uncovered) == (Decimal(1000),) * 4
    assert (order["basis"], order["from_stock"]) == ("net", Decimal(0))
    assert (order["unit_price"], order["total"]) == (Decimal("38.50"), Decimal("40425.00"))
    assert (order["status"], order["touchless"], order["rule_code"]) == ("sent", True, "PO-01")
    assert order["sent_at"] and order["touchless_rule"] == "touchless_po v1"
    checks = {c["test"]: c["passed"] for c in order["touchless_checks"]}
    assert {
        "touchless.tier",
        "touchless.value",
        "touchless.supplier",
        "touchless.route",
        "touchless.contract",
        "touchless.budget",
        "touchless.price",
        "touchless.gate",
    } <= checks.keys()
    assert all(checks.values())
    assert db.execute(
        text(
            "select actor_type, before->>'status', after->>'status' from audit_event "
            "where entity_id = :po and action = 'po.send'"
        ),
        {"po": order["no"]},
    ).one() == ("rule", "approved", "sent")
    return str(order["no"])


def test_veridian_erp_plan_reaches_purchase_order(browser: Browser, veridian: Session) -> None:
    db = veridian
    assert not db.execute(text("select 1 from production_order limit 1")).first()
    assert not db.execute(text("select 1 from request limit 1")).first()
    assert not db.execute(text("select 1 from erp_sync_run limit 1")).first()
    writes: list[tuple[str, str]] = []

    admin = sign_in(browser, "admin", writes)
    menu = admin.get_by_role("navigation", name="Main menu")
    integrations = menu.get_by_role("link", name="Integrations", exact=True)  # one page, so one link and no submenu
    integrations.click()
    expect(integrations).to_have_attribute("aria-current", "page")
    check = click_post(admin, "Test connection", "/api/erp/connections/1/test")
    assert check["ok"] and check["system"] == "SAP S/4HANA (simulated)"
    admin.get_by_role("link", name=re.compile(r"^ERP connection verified\b")).click()
    admin.get_by_role("button", name="SAP S/4HANA: Working", exact=True).click()
    sync = click_post(admin, "Sync now", "/api/erp/sync")
    # the two planted stock rows are refused, so the run is partial (30 Nov, e0f5fcd); every other row loads
    assert sync["status"] == "partial", (
        f"The simulated ERP sync must load all but the planted rows after a successful connection test. "
        f"Run {sync['run_id']} was {sync['status']}. {sync.get('note') or ''} "
        f"{ {k: (v.get('status'), v.get('reason'), v.get('counts')) for k, v in (sync.get('entities') or {}).items()} }"
    )
    assert {e: tuple(counts[k] for k in ("loaded", "updated", "rejected")) for e, counts in sync["counts"].items()} == {
        "item_master": (0, 44, 0),
        "bom": (84, 0, 0),
        "stock": (0, 32, 2),
        "open_po": (3, 0, 0),
        "production_plan": (4, 0, 0),
    }
    expect(admin.locator("#toastHost")).to_contain_text("ERP sync finished")
    admin.get_by_role("link", name="Open the run", exact=True).click()
    records = admin.get_by_role("table").filter(has=admin.get_by_role("columnheader", name="Record", exact=True))
    expect(records.get_by_role("row").filter(has_text="qty must not be negative")).to_contain_text("RM-SUGAR@PLT-BLR")
    expect(records.get_by_role("row").filter(has_text="MTS")).to_contain_text("RM-MAIDA@PLT-BLR")

    planner = sign_in(browser, "planner", writes)
    planner.goto(f"{URL}/#/mrp")
    planner.get_by_role("button", name="Run MRP", exact=True).click()  # asks what to plan: the place by default
    run = click_post(planner, planner.locator("#mrpRunDialog button[type=submit]"), "/api/mrp/run")
    no = run["no"]
    assert_plan(db, sync["run_id"], no)
    maida = next(line for line in run["lines"] if line["item_code"] == MAIDA)
    assert maida["uom"] == "KGS"
    assert tuple(Decimal(maida[k]) for k in ("gross", "on_hand", "incoming", "net", "planned_qty")) == (
        Decimal(3156),
        Decimal(2000),
        Decimal(1000),
        Decimal(156),
        Decimal(1000),
    )
    planner.get_by_role("button", name=re.compile(r"^Release \d+ parts? to buy$")).click()
    release = planner.locator("#mrpReleaseGo")  # the release dialog's confirm button
    released = click_post(planner, release, f"/api/mrp/runs/{no}/release")
    (mr,) = released["material_requests"]
    (store_check,) = released["checks"]

    store = sign_in(browser, "store", writes)
    store.goto(f"{URL}/#/store-check/{store_check}")
    expect(store.locator("#scBody")).to_contain_text(mr)  # the page is titled by the product (728e52d)
    store.locator("#scBody").get_by_role("button", name="Confirm and set aside", exact=True).click()
    dialog = store.get_by_role("dialog", name=f"Confirm stock check {store_check}?", exact=True)
    confirm = dialog.get_by_role("button", name="Confirm and set aside", exact=True)
    confirmed = click_post(store, confirm, f"/api/store-checks/{store_check}/confirm")
    (pr,) = confirmed["requests"]
    assert confirmed["status"] == "confirmed" and not confirmed["set_aside"] and not confirmed["incoming_pegged"]
    request = store.locator("#scNote").get_by_role("link", name=pr, exact=True)
    expect(request).to_be_visible()
    expect(request).to_have_attribute("href", f"#/requisitions/{pr}")
    expect(store.locator("#toastHost")).to_contain_text(f"Request {pr} created as a draft")

    # the draft is the Plant Head's, who handles requests for Production and Planning, so the Plant Head submits it
    head = sign_in(browser, "planthead", writes)
    head.goto(f"{URL}/#/requisitions/{pr}")
    submitted = click_post(head, head.locator("#submitBtn"), f"/api/requisitions/{pr}/submit")
    assert submitted["status"] == "submitted"
    cfo = sign_in(browser, "cfo", writes)
    cfo.goto(f"{URL}/#/requisitions/{pr}")
    cfo.get_by_role("button", name="Approve", exact=True).click()  # asks "Are you sure?" in place
    approve = cfo.get_by_role("group", name=re.compile(rf"^Approve {re.escape(pr)}\b")).get_by_role(
        "button", name="Confirm"
    )
    approved = click_post(cfo, approve, f"/api/requisitions/{pr}/approve")
    assert approved["status"] == "approved"

    amount = db.execute(text("select total_value from request where no = :pr"), {"pr": pr}).scalar_one()
    assert amount > Decimal(100000)  # the CFO approves the whole requisition; PO-01 tests the supplier order alone
    assert not db.execute(text("select 1 from po where request_no = :pr"), {"pr": pr}).first()
    for _ in range(80):
        if not worker.run_once(tenant=SLUG):
            break
    db.rollback()
    po = assert_maida_order(db, no, mr, store_check, pr)
    buyer = sign_in(browser, "rmbuyer", writes)
    buyer.goto(f"{URL}/#/purchase-orders/{po}")
    heading = buyer.get_by_role(
        "heading", name=re.compile(rf"^{re.escape(po)}\b"), level=1
    )  # the number heads the record
    expect(heading).to_be_visible()
    order_header = buyer.locator(".po-head")
    expect(order_header.get_by_text("Issued by", exact=True)).to_be_visible()  # a term, then the system that issued it
    expect(order_header.get_by_role("link", name="Autopilot", exact=True)).to_be_visible()
    totals = buyer.get_by_role("tabpanel", name=re.compile(r"^Items\b")).locator(".totals")  # the tab counts its lines
    expect(totals.locator("dd.grand")).to_have_text("₹40,425.00")
    # the screens' AI cards refresh themselves by POST (fc89274): that writes no business record
    assert [path for path, _ in writes if not path.startswith("/api/ai/cards/")] == [
        "/api/erp/connections/1/test",
        "/api/erp/sync",
        "/api/mrp/run",
        f"/api/mrp/runs/{no}/release",
        f"/api/store-checks/{store_check}/confirm",
        f"/api/requisitions/{pr}/submit",
        f"/api/requisitions/{pr}/approve",
    ]
    assert all("multipart/" not in content_type for _, content_type in writes)
    print(f"ERP run {sync['run_id']} -> {no} -> {mr} -> {store_check} -> {pr} ({amount}) -> {po} (RM-MAIDA, 1,000 KGS)")
