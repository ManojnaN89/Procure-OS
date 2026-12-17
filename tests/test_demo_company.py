"""The main demo company (Apex Pumps, `apex`): made from nothing by one command, with its logins, and the first action
works. The shape of its master data and history is checked in test_company_datasets.py."""

import csv
import importlib.util
import json
import sys
import uuid
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from p2p.agents import autopilot_policy
from p2p.formulas.calendar import business_today, pin_today
from p2p.main import app
from p2p.platform import demo, routing, settings, tenants, users
from p2p.platform.sod import user
from p2p.requests import jobs as request_jobs
from p2p.requests import replenishment
from p2p.sourcing import documents

pytestmark = pytest.mark.shipped_demo  # the company as `demo reset` leaves it

client = TestClient(app)
TODAY = date(2026, 11, 6)
LOGINS = ["admin", "buyer", "finance", "manager", "operations"]


@dataclass
class Apex:
    slug: str
    db: Session
    credentials: Path
    dataset: Path


@pytest.fixture(scope="module")
def apex(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Apex]:
    folder = tmp_path_factory.mktemp("apex")
    slug = "apext" + uuid.uuid4().hex[:8]
    credentials = folder / "credentials"
    dataset = folder / "dataset"
    # built before the per-test date pin, so pin the same day the tests use while the company is made
    pin_today(date(2026, 11, 6))
    try:
        demo.reset_company(demo.company("apex"), dataset, credentials=credentials, slug=slug)
    finally:
        pin_today(None)
    with Session(routing.engine_for(slug)) as session:
        yield Apex(slug, session, credentials, dataset)
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


def _logins(path: Path) -> dict[str, tuple[str, str]]:
    """email -> (password, role) from the credentials file."""
    found: dict[str, tuple[str, str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        email, password, _, rest = line.split(None, 3)
        found[email] = (password, rest[rest.rindex("(") + 1 : rest.rindex(")")])
    return found


def test_the_main_demo_company_is_apex() -> None:
    assert demo.MAIN == "apex" and demo.profiled_companies() == ["apex", "brightwave", "narmada", "veridian"]
    with pytest.raises(demo.DemoError, match="no demo company 'flow'"):
        demo.company("flow")


def test_each_of_the_five_people_signs_in_with_the_role_the_script_names(apex: Apex) -> None:
    logins = _logins(apex.credentials)

    assert sorted(email.split("@")[0] for email in logins) == LOGINS
    assert all(email.endswith("@apexpumps.example") for email in logins)
    roles = sorted(role for _, role in logins.values())
    assert roles == ["Admin", "Buyer", "Finance", "Manager", "Operations"]
    for email, (password, role) in logins.items():
        signed_in = client.post("/api/auth/login", json={"email": email, "password": password})
        assert signed_in.status_code == 200, email
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {signed_in.json()['access_token']}"}).json()
        assert me["role"] == role


def test_apex_logins_get_their_dashboard_role_and_location_scope(apex: Apex) -> None:
    logins = _logins(apex.credentials)
    for login, designation, role, approver_roles, locations in (
        ("manager", "Manager", "manager", ["manager"], list[str]()),
        ("operations", "Operations", "operations", list[str](), list[str]()),
        ("buyer", "Buyer", "buyer", ["buyer"], []),
    ):
        email = f"{login}@apexpumps.example"
        signed_in = client.post("/api/auth/login", json={"email": email, "password": logins[email][0]})
        assert signed_in.status_code == 200, login

        response = client.get("/api/auth/me", headers={"Authorization": f"Bearer {signed_in.json()['access_token']}"})

        assert response.status_code == 200, login
        me = response.json()
        assert (me["designation"], me["primary_role_key"], me["approver_roles"], me["locations"]) == (
            designation,
            role,
            approver_roles,
            locations,
        ), login


def test_every_login_has_the_same_throwaway_development_password_and_it_passes_the_platform_rules(apex: Apex) -> None:
    logins = _logins(apex.credentials)

    assert {password for password, _ in logins.values()} == {demo.DEV_PASSWORD}
    assert len(demo.DEV_PASSWORD) >= users.MIN_PASSWORD_LENGTH


def test_six_suppliers_can_all_be_used_one_is_a_micro_enterprise_and_one_has_the_castings_contract(apex: Apex) -> None:
    db = apex.db

    codes = [r[0] for r in db.execute(text("select code from supplier where status = 'active' order by code"))]
    assert codes == [*(f"SUP-00{n}" for n in range(1, 7)), "SUP-010", "SUP-011"]
    others = db.execute(text("select code, status from supplier where status <> 'active' order by code")).all()
    assert [tuple(r) for r in others] == [("SUP-007", "blocked"), ("SUP-008", "prospect"), ("SUP-009", "prospect")]
    for code in codes:
        assert documents.check_supplier(db, code, TODAY).ok, code
    micro = db.execute(
        text(
            "select msme_category, msme_agreement, agreed_payment_days, state_code from supplier where code = 'SUP-002'"
        )
    ).one()
    assert tuple(micro) == ("micro", True, 45, "24")  # in Gujarat: IGST
    contracts = db.execute(text("select code, supplier_code, status from contract")).all()
    assert [tuple(c) for c in contracts] == [("CNT-0001", "SUP-001", "active")]
    by_status = {
        str(status): int(n)
        for status, n in db.execute(
            text("select status, count(*) from price_record where contract_code = 'CNT-0001' group by status")
        )
    }
    assert by_status == {"active": 5, "draft": 2}  # the castings' revised rates from 1 Jan wait for a second person


def test_nothing_is_open_yet_and_the_settings_are_in_place(apex: Apex) -> None:
    db = apex.db

    for table in ("request", "rfq", "po", "invoice", "payment_run", "goods_receipt"):
        assert db.execute(text(f"select count(*) from {table}")).scalar_one() == 0, table  # noqa: S608
    # the ERP's demand is loaded but waits for the daily run: Autopilot does not plan it while the company is made
    waiting = set(db.execute(text("select status from autopilot_demand_line")).scalars())
    assert waiting == {"pending"}
    assert (
        db.execute(text("select value from app_setting where key = 'replenishment_department'")).scalar_one() == "PRD"
    )
    assert {r[0] for r in db.execute(text("select role from approver_role"))} == {"buyer", "finance", "manager"}
    policy = autopilot_policy.policy_in_force(db, business_today())
    assert policy.enabled and not policy.trial_mode
    assert policy.autopilot_limit == Decimal("50000.00")
    assert set(policy.person_actions) == {"quote.read", "receipt.reconcile", "rfq.award"}  # MRP runs by itself
    assert db.scalar(text("select count(*) from autopilot_policy_version")) == 2
    assert settings.value(db, "auto_store_check", "false") == "true"
    auto = (
        db.execute(text("select decision_type from autonomy_setting where level = 'auto' order by 1")).scalars().all()
    )
    assert auto == ["planning.trigger", "po.issue"]


def test_check_stock_levels_makes_one_request_for_the_v_belts_and_it_approves_itself(apex: Apex) -> None:
    result = replenishment.run(apex.db, as_of=business_today(), tenant=apex.slug, submit=True)

    [request] = result.requests
    assert request.category_code == "MRO"
    assert apex.db.scalar(text("select status from request where no = :n"), {"n": request.no}) == "approved"
    (line,) = result.requests[0].lines
    assert (line.item_code, line.qty, result.requests[0].total_value) == ("SP-01", Decimal("11"), Decimal("2310.00"))
    assert not any(r.submit_error for r in result.requests)


def test_the_credentials_file_keeps_other_companies_and_replaces_only_its_own(tmp_path: Path) -> None:
    path = tmp_path / "credentials"
    path.write_text("# local logins for tenant 'other' (git-ignored)\na@other.example  pw1\n\n", encoding="utf-8")

    demo._write_credentials(path, "apex", [("x@apexpumps.example", "secret-1", "Buyer", "Buyer")])
    demo._write_credentials(path, "apex", [("x@apexpumps.example", "secret-2", "Buyer", "Buyer")])

    content = path.read_text(encoding="utf-8")
    assert "a@other.example  pw1" in content and "secret-1" not in content and content.count("tenant 'apex'") == 1
    assert "x@apexpumps.example  secret-2" in content


def test_making_the_company_twice_leaves_one_company_and_one_set_of_logins(apex: Apex) -> None:
    apex.db.close()  # its database is about to be dropped and made again
    again = demo.reset_company(demo.company("apex"), apex.dataset, credentials=apex.credentials, slug=apex.slug)

    assert len(again.logins) == 5 and again.report is not None and again.report.rejected == []
    assert len(_logins(apex.credentials)) == 5
    with Session(routing.engine_for(apex.slug)) as fresh:
        assert fresh.execute(text("select count(*) from request")).scalar_one() == 0  # the earlier requests are gone
    with Session(tenants.control_engine()) as control:
        assert control.execute(text("select count(*) from tenant where slug = :s"), {"s": apex.slug}).scalar_one() == 1
        assert (
            control.scalar(
                text("select count(*) from job where tenant_slug = :t and kind = :k"),
                {"t": apex.slug, "k": request_jobs.CHECK_JOB},
            )
            == 0
        )


@pytest.mark.parametrize("host", ["db.example.com", "10.0.0.5", "192.168.1.20", "prod-db"])
def test_the_company_is_not_made_on_a_database_that_is_not_on_this_machine(
    host: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tenants, "control_url", lambda: make_url(f"postgresql+psycopg://u:p@{host}:5432/control"))

    with pytest.raises(demo.DemoError, match="only made on this machine"):
        demo.reset_company(
            demo.company("apex"), tmp_path / "dataset", credentials=tmp_path / "credentials", slug="apexremote"
        )

    assert not (tmp_path / "credentials").exists() and not (tmp_path / "dataset").exists()  # nothing was touched


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_a_local_database_is_accepted(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tenants, "control_url", lambda: make_url(f"postgresql+psycopg://u:p@{host}:5440/control"))

    demo.require_local_database()


def test_the_demo_order_confirms_the_stock_proposal_and_leaves_an_approved_request_and_rfq(apex: Apex) -> None:
    # Reuse the module's tenant: demo emails are unique across the control database.
    apex.db.close()
    result = demo.reset_company(
        demo.company("apex"), apex.dataset, credentials=apex.credentials, slug=apex.slug, with_order=True
    )
    assert result.order is not None
    with Session(routing.engine_for(apex.slug)) as db:
        material = db.execute(
            text(
                "select m.no, m.requested_by, l.need_qty, l.reserved_qty from material_request m "
                "join material_request_line l on l.mr_no = m.no where l.item_code = 'RM-07'"
            )
        ).one()
        assert material[1] == "U01"
        assert (material[2], material[3]) == (Decimal("30"), Decimal("5"))
        check = db.execute(
            text("select status, confirmed_by from stock_check where mr_no = :m and status = 'confirmed'"),
            {"m": material[0]},
        ).one()
        manager = users.user_id_by_email(apex.slug, "manager@apexpumps.example")
        assert manager is not None
        assert check == ("confirmed", f"user:{manager}")
        request = db.execute(
            text(
                "select r.no, r.status, r.decision_reason, sum(l.qty) from request r "
                "join material_request_buy b on b.request_no = r.no "
                "join request_line l on l.request_no = r.no and l.line_no = b.request_line_no "
                "where b.mr_line_id = (select id from material_request_line where mr_no = :m and item_code = 'RM-07') "
                "group by r.no, r.status, r.decision_reason"
            ),
            {"m": material[0]},
        ).one()
        assert (
            request[1] == "closed" and "No approval needed" in request[2]
        )  # made by the system from a stock check: no approval (9 Dec)
        assert request[3] == Decimal("25")
        assert (
            db.execute(
                text("select count(*) from audit_event where action = 'request.auto_approve' and entity_id = :r"),
                {"r": request[0]},
            ).scalar_one()
            == 1
        )
        rfq = db.execute(
            text(
                "select r.no, r.status, r.sent_at from rfq r join rfq_line l on l.rfq_no = r.no where l.request_no = :r"
            ),
            {"r": request[0]},
        ).one()
        assert rfq[1] == "awarded" and rfq[2] is not None
        assert db.execute(text("select status from po where no = :p"), {"p": result.order}).scalar_one() == (
            "acknowledged"
        )
        confirmation = db.execute(
            text(
                "select actor_type, actor_id from audit_event where action = 'stock_check.confirm' and entity_id = :m"
            ),
            {"m": material[0]},
        ).one()
        assert confirmation == ("user", str(manager))
        assert db.scalar(text("select count(*) from autopilot_policy_version")) == 2


def test_veridian_has_a_year_of_stock_history_and_qa_states(tmp_path: Path) -> None:
    """The FMCG dataset is not just its opening stock and two held rows: it buys and consumes across the year."""
    generator = Path(__file__).resolve().parents[1] / "datagen" / "generator"
    spec = importlib.util.spec_from_file_location("company_profile", generator / "company_profile.py")
    assert spec and spec.loader
    profile_module = importlib.util.module_from_spec(spec)
    sys.modules["company_profile"] = profile_module
    spec.loader.exec_module(profile_module)

    out = tmp_path / "veridian"
    profile_module.build(profile_module.CompanyProfile.named("veridian"), out)

    def rows(folder: str, name: str) -> list[dict[str, str]]:
        with (out / folder / f"{name}.csv").open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["history"] == {"start": "2025-11-01", "cutoff": "2026-10-31"}

    movements = rows("history", "stock_movement")
    kinds = Counter(m["type"] for m in movements)
    assert len(movements) > 1000 and kinds["receipt"] > 100 and kinds["issue"] > 100
    assert min(m["date"] for m in movements)[:7] == "2025-11"
    assert max(m["date"] for m in movements) == "2026-10-31"
    for prefix in ("RM-", "PK-"):
        assert {m["type"] for m in movements if m["item_code"].startswith(prefix)} == {"receipt", "issue"}

    held = rows("history", "stock_held")
    assert {h["quality"] for h in held} == {"quarantine", "blocked"}
    lots = rows("history", "stock_lots")
    assert {lot["state"] for lot in lots} >= {"released", "quarantine"}
    assert any(lot["expiry_date"] for lot in lots)  # batch/expiry cases
    scenarios = json.loads((out / "truth" / "stock_scenarios.json").read_text(encoding="utf-8"))
    assert any(step["do"] == "decide_hold" for scenario in scenarios for step in scenario["steps"])
    assert any(line["item_code"] == "SV-01" for line in rows("history", "po_line"))  # the co-packer's job work


@pytest.mark.scenario
def test_new_tenants_issue_pr_and_pyr_while_legacy_tenant_series_still_parse(control_db: str) -> None:
    from p2p.platform import numbering

    slug = "series" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with Session(routing.engine_for(slug)) as db:
            assert numbering.next_number(db, "request", TODAY, location_code="PLT-CKN") == "PR-CKN-2627-00001"
            assert numbering.next_number(db, "payment_run", TODAY) == "PYR-2627-0001"
            db.execute(text("update number_series set prefix = 'REQ' where document_type = 'request'"))
            db.execute(text("update number_series set prefix = 'PR' where document_type = 'payment_run'"))
            assert numbering.next_number(db, "request", TODAY, location_code="PLT-CKN") == "REQ-CKN-2627-00002"
            assert numbering.keep_above(db, "payment_run", "PR-2627-0042")
            assert numbering.next_number(db, "payment_run", TODAY) == "PR-2627-0043"
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _write_csv(path: Path, header: str, *rows: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")


def test_a_shifted_copy_moves_the_month_the_order_by_day_and_survives_an_extra_cell(tmp_path: Path) -> None:
    """Given demand files with a plan month, the worked answer and a row with an extra cell, when the dates move 100 days,
    then the month, need_date and order_by move, the extra cell is dropped and the source is left as it was."""
    source = tmp_path / "ds"
    _write_csv(
        source / "inputs" / "demand_plan.csv", "plan_no,qty,period", "DP-1,5,2026-12", "DP-2,6,2027-01,stray cell"
    )
    _write_csv(source / "erp" / "mrp_expected.csv", "item_code,need_date,order_by", "X,2026-12-10,2026-12-04")
    _write_csv(source / "erp" / "production_plan.csv", "order_no,need_by", "MO-1,2026-12-10")

    shifted = demo._shifted_dataset(source, 100, "t")

    def read(root: Path, name: str) -> list[dict[str, str]]:
        with (root / name).open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    assert [r["period"] for r in read(shifted, "inputs/demand_plan.csv")] == ["2027-03", "2027-04"]
    assert read(shifted, "erp/mrp_expected.csv") == [
        {"item_code": "X", "need_date": "2027-03-20", "order_by": "2027-03-14"}
    ]
    assert read(shifted, "erp/production_plan.csv")[0]["need_by"] == "2027-03-20"
    assert read(source, "inputs/demand_plan.csv")[0]["period"] == "2026-12"
    assert shifted.parent == tmp_path / ".shifted-t"


def test_a_failed_shift_leaves_no_folder_behind(tmp_path: Path) -> None:
    """Given a dataset whose file cannot be rewritten, when the copy is made, then the error shows and nothing is left."""
    source = tmp_path / "ds"
    _write_csv(source / "inputs" / "demand_plan.csv", "plan_no,qty,period", "DP-1,5,2026-12")
    (source / "inputs" / "bad.csv").write_bytes(b"\xff\xfe\x00bad")  # not text: reading it fails

    with pytest.raises(UnicodeDecodeError):
        demo._shifted_dataset(source, 10, "t")

    assert not (tmp_path / ".shifted-t").exists()


def test_a_reset_after_the_story_days_loads_shifted_demand_under_the_datasets_name(
    control_db: str, tmp_path: Path
) -> None:
    """Given the real day is long past the plan's days, when the company is reset, then the import is named after the
    dataset, its rows load and no temporary copy is left."""
    slug = "bwdem" + uuid.uuid4().hex[:8]
    pin_today(date(2027, 3, 1))
    try:
        demo.reset_company(demo.company("brightwave"), tmp_path / "bw-stale", credentials=None, slug=slug)
        with Session(routing.engine_for(slug)) as db:
            assert db.scalar(text("select source from demand_import order by id desc limit 1")) == "bw-stale"
            assert db.scalar(text("select loaded from demand_import order by id desc limit 1")) > 0
        assert not (tmp_path / f".shifted-{slug}").exists()
    finally:
        pin_today(None)
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def test_the_erp_connection_keeps_a_folder_of_shifted_files_so_a_later_sync_still_reads_them(
    control_db: str, tmp_path: Path
) -> None:
    """Given the plan's days have passed, when Brightwave is reset from the ERP, then the connection's folder exists, holds
    dates from today and a second Sync now finds its files."""
    from p2p.erp import sync as erp_sync  # noqa: PLC0415

    slug = "bwshf" + uuid.uuid4().hex[:8]
    dataset = tmp_path / "bw-stale"
    pin_today(date(2027, 3, 1))
    try:
        demo.reset_company(demo.company("brightwave"), dataset, credentials=None, slug=slug, with_mrp=True)
        with Session(routing.engine_for(slug)) as db:
            config = db.scalar(text("select config from erp_connection order by id limit 1"))
            folder = Path(config["dataset"])
            assert folder.is_dir() and folder != dataset
            with (folder / "erp" / "production_plan.csv").open(encoding="utf-8", newline="") as f:
                plan_days = {r["need_by"] for r in csv.DictReader(f)}
            assert plan_days and min(plan_days) > "2026-12-31"  # moved on from December 2026
            with (folder / "erp" / "mrp_expected.csv").open(encoding="utf-8", newline="") as f:
                expected = list(csv.DictReader(f))
            assert expected and all(r["order_by"] <= r["need_date"] and r["need_date"] > "2026-12-31" for r in expected)
            actor = user(demo._person(db, slug, "admin"))
            again = erp_sync.sync(
                db, actor, connection_id=int(db.scalar(text("select id from erp_connection"))), trigger="test"
            )
            assert again["status"] != "failed", {k: again[k] for k in ("status", "note", "outcome_counts")}
    finally:
        pin_today(None)
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)
