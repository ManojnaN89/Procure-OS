"""The demo companies, made again from nothing with one command.

    python -m p2p.cli demo reset apex          # the main demo company, described by datagen/catalog/apex/company.yaml
    python -m p2p.cli demo reset brightwave    # the second one
    python -m p2p.cli demo reset veridian      # the FMCG company: a biscuit plant with recipe bills of materials

Drops the company (if it is there), makes it again, loads its generated dataset (the master data, then the stock
history), sets who approves what, gives each person a login with the same throwaway development password, and loads the
ERP's demand last: the import proposes the store check by itself (D-3), for the storekeeper to confirm.

`demo reset apex --with-order` is the walk-through's company: it also brings the opening stock to the brief's figures
(the profile's `demo_stock`: a counted shelf as the store person, the lots in quarantine and blocked, the safety stock)
and makes the one order the profile's `demo_order` describes (its quotation, the buyer's selection, the order approved as
its band says, sent, the supplier's promise recorded), so the check proposal shows the brief's figures. The components
come from the company's catalogue folder `demo_inputs/` (no paint, no double bearings); a plain `demo reset` leaves the
dataset's own stock and components, and no documents, which is what the tests and the evals want.

`demo reset apex --mrp` is the ERP-to-MRP demo: instead of loading the dataset's demand files, it syncs the company from
the simulated ERP (item master, bills of materials, stock on hand, open orders and the production plan) and leaves it
ready for the planner's **Run MRP** - no file upload anywhere in that path.

The logins are written to `.dev-credentials` (git-ignored). It refuses to run against any database that is not on this
machine. Running it twice leaves one company and one set of logins.
"""

import csv
import importlib.util
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy, autopilot_policy, intake
from p2p.approvals import workflow as approvals
from p2p.config import REPO_ROOT, is_production
from p2p.formulas.calendar import business_now, business_today, today_is_pinned
from p2p.formulas.orders import current_gst_rate
from p2p.formulas.words import count
from p2p.masters.bom_import import import_bom
from p2p.masters.importer import ImportReport, import_masters
from p2p.masters.supplier_status import ACTIVATION_ROLE
from p2p.orders import dispatch, quotes
from p2p.orders import service as ordering
from p2p.orders import workflow as order_workflow
from p2p.platform import (
    audit,
    company_state,
    erp_mode,
    permissions,
    readiness,
    routing,
    settings,
    small_rules,
    sod_rules,
    tenants,
    users,
)
from p2p.platform.sod import user
from p2p.receiving import quality, stock
from p2p.requests import demand_list, demand_sources, drafts, material, stock_check
from p2p.requests import jobs as request_jobs
from p2p.requests.demand import DemandReport, import_demand
from p2p.requests.demand_files import KINDS as DEMAND_KINDS
from p2p.sourcing import order_history
from p2p.sourcing import service as sourcing

# A throwaway DEVELOPMENT password for the synthetic demo company only (fake people, fake suppliers, fake data). It is
# the same for every login so a walk-through is quick. The platform needs at least 10 characters, which is why it
# is not shorter. `reset_company` refuses to run unless the control database is on this machine, so these accounts can
# never be created on a real server.
DEV_PASSWORD = "flow123456"  # noqa: S105 - deliberate: see the comment above
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")

MAIN = "apex"  # the main demo company; `brightwave` and `veridian` (FMCG) are the others
CREDENTIALS = REPO_ROOT / ".dev-credentials"
GENERATORS = REPO_ROOT / "datagen" / "generator"
CATALOG = REPO_ROOT / "datagen" / "catalog"
DATASETS = REPO_ROOT / "data" / "datasets"


class DemoError(Exception):
    pass


@dataclass
class DemoResult:
    slug: str
    logins: list[tuple[str, str, str]] = field(default_factory=list)  # email, role, designation (no passwords)
    report: ImportReport | None = None
    stock: ImportReport | None = None  # the stock history, when the dataset has one
    demand: DemandReport | None = None  # the ERP's demand (production orders), when the dataset has it
    order: str | None = None  # the order the company starts with (`with_order`)
    sync: dict[str, Any] | None = None  # the simulated ERP's sync (`with_mrp`): what it loaded, by entity
    credentials_file: Path | None = None


@dataclass(frozen=True)
class DemoCompany:
    """A demo company: its tenant, its dataset and how to write it, the settings that are not master data, and the stock
    and the order the company starts with (the profile's `demo_stock` and `demo_order`)."""

    slug: str
    name: str
    dataset: Path
    approver_roles: list[tuple[str, str, str | None]]
    replenishment_department: str
    build: Callable[[Path], list[str]]  # writes the dataset into a folder and returns what is wrong with it
    autonomy: dict[str, str] = field(default_factory=dict)  # decision type -> level of the autonomy gate
    demo_inputs: Path | None = None  # the ERP files the walk-through uploads (catalogue `demo_inputs/`)
    demo_stock: dict[str, Any] | None = None  # the stock the demo starts with
    demo_order: dict[str, Any] | None = None  # the one order the demo starts with
    short_name: str = ""  # the company in a few words, for labels such as its ERP connection
    operating_profile: str = "manufacturing_standalone"  # what it must set up before go-live (WP2)
    data: dict[str, Any] = field(default_factory=dict)  # the profile itself, for its own sections (`erp`, `autonomy`)
    no_cutover: bool = False  # starts on the platform: the open-documents load of go-live does not apply

    @property
    def erp_name(self) -> str:
        """What the demo calls its own ERP: the profile's `erp.name`, else the company's own name (never a product default)."""
        named = str((self.data.get("erp") or {}).get("name") or "").strip()
        return named or f"{self.short_name or self.name} ERP"

    @property
    def erp_system(self) -> str | None:
        """The system behind the demo's ERP, from its profile: "SAP S/4HANA (simulated)" for a demo, nothing otherwise."""
        return str((self.data.get("erp") or {}).get("system") or "").strip() or None


def _generator(path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None:
        raise DemoError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def profiled_companies() -> list[str]:
    """The companies described by a profile file in the catalogue."""
    return sorted(p.parent.name for p in CATALOG.glob("*/company.yaml"))


def company(name: str) -> DemoCompany:
    """A company with a profile file datagen/catalog/<name>/company.yaml."""
    if name not in profiled_companies():
        raise DemoError(f"no demo company '{name}'; there are {', '.join(profiled_companies())}")
    gen = _generator(GENERATORS / "company_profile.py")
    profile = gen.CompanyProfile.named(name)

    def build(folder: Path) -> list[str]:
        gen.build(profile, folder)
        problems: list[str] = gen.check(folder, profile)
        return problems

    inputs = CATALOG / name / "demo_inputs"
    return DemoCompany(
        slug=profile.tenant,
        name=profile["company"]["legal_name"],
        dataset=DATASETS / profile.dataset,
        approver_roles=profile.approver_roles,
        replenishment_department=profile["replenishment_department"],
        build=build,
        autonomy={str(k): str(v) for k, v in (profile.data.get("autonomy") or {}).items()},
        demo_inputs=inputs if inputs.is_dir() and any(inputs.glob("*.csv")) else None,
        demo_stock=profile.data.get("demo_stock"),
        demo_order=profile.data.get("demo_order"),
        short_name=str(profile["company"]["short_name"]),
        operating_profile=str(profile.data.get("operating_profile") or "manufacturing_standalone"),
        no_cutover=bool(profile.data.get("no_cutover")),
        data=dict(profile.data),
    )


def dataset_for(tenant: str) -> Path | None:
    """The demo dataset of this tenant, or None when no profile describes a company with that tenant."""
    gen = _generator(GENERATORS / "company_profile.py")
    for name in profiled_companies():
        profile = gen.CompanyProfile.named(name)
        if profile.tenant == tenant:
            return DATASETS / str(profile.dataset)
    return None


def ensure_dataset(dataset: Path, demo: DemoCompany) -> Path:
    """Build a missing dataset or refresh a built-in dataset missing current catalogue records."""
    people_file = dataset / "master" / "user.csv"
    rebuild = not people_file.is_file()
    if not rebuild and dataset == demo.dataset:
        with people_file.open(encoding="utf-8-sig", newline="") as file:
            present = {row["code"] for row in csv.DictReader(file)}
        rebuild = present != {person["code"] for person in demo.data.get("people", [])}
        series_file = dataset / "master" / "number_series.csv"
        if not rebuild and series_file.is_file():
            with series_file.open(encoding="utf-8-sig", newline="") as file:
                series = {r["document_type"]: r["prefix"] for r in csv.DictReader(file)}
            rebuild = series.get("request") != "PR" or series.get("payment_run") != "PYR"
        elif not series_file.is_file():
            rebuild = True
        if not rebuild:  # a job added to or taken from a person in the profile reaches the dataset
            with (dataset / "master" / "user_role.csv").open(encoding="utf-8-sig", newline="") as file:
                held = {(row["user_code"], row["role"]) for row in csv.DictReader(file)}
            wanted_roles = {(p["code"], str(r)) for p in demo.data.get("people", []) for r in p.get("roles", [])}
            rebuild = not wanted_roles <= held
        if not rebuild and demo.data.get("demo_stock_checks"):
            with (dataset / "master" / "department.csv").open(encoding="utf-8-sig", newline="") as file:
                heads = {row["code"]: row["head_user"] for row in csv.DictReader(file)}
            rebuild = heads != {code: str(head or "") for code, _, head in demo.data["departments"]}
        if not rebuild and demo.data.get("approval_rules"):  # a new rule row in the profile reaches the dataset
            with (dataset / "master" / "approval_rule.csv").open(encoding="utf-8-sig", newline="") as file:
                built = {(r["rule_code"], r["document"], r["version"]) for r in csv.DictReader(file)}
            wanted = csv.DictReader(str(demo.data["approval_rules"]).strip().splitlines())
            rebuild = built != {(r["rule_code"], r["document"], r["version"]) for r in wanted}
        if not rebuild and demo.data.get("settings"):  # a setting added or changed in the profile reaches the dataset
            with (dataset / "master" / "setting.csv").open(encoding="utf-8-sig", newline="") as file:
                built_settings = {row["key"]: row["value"] for row in csv.DictReader(file)}
            rebuild = any(built_settings.get(str(k)) != str(v) for k, v, *_ in demo.data["settings"])
        if not rebuild and demo.data.get("autopilot_policy"):
            with (dataset / "master" / "setting.csv").open(encoding="utf-8-sig", newline="") as file:
                rebuild = not any(
                    row["key"] == "auto_store_check" and row["value"] == "true" for row in csv.DictReader(file)
                )
        if demo.data.get("mrp", {}).get("use_input_boms") and not rebuild:
            bom_file = dataset / "erp" / "bom.csv"
            if bom_file.is_file():
                with bom_file.open(encoding="utf-8-sig", newline="") as file:
                    parents = {row["parent_item_code"] for row in csv.DictReader(file)}
                rebuild = any(row[0] not in parents for row in demo.data["inputs"]["bom"]["rows"])
            else:
                rebuild = True
    if rebuild:
        problems = demo.build(dataset)
        if problems:
            raise DemoError("the generated dataset is not as designed: " + "; ".join(problems))
    return dataset


# The login role of a person: the most specific job they hold in the organisation's own table.
ROLE_ORDER = (
    ("admin", "Admin"),
    ("manager", "Manager"),
    ("operations", "Operations"),
    ("finance", "Finance"),
    ("payment_preparer", users.PAYMENT_PREPARER),
    ("ap", "AP"),
    ("buyer", "Buyer"),
    ("store", "Store"),
    ("quality", "Quality"),
    ("approver", "Approver"),
    ("planner", "Planner"),  # the ERP-to-MRP demo's planner: Run MRP and release, and the master data it reads
)


# A job that only adds a role next to the person's own (it never becomes their login role): the top approver, who alone
# reviews the monthly list in a company with no Manager (owner, 12 Dec).
ADD_ON_ROLES = {"top_approver": "Top approver"}


def login_role(held: set[str]) -> str:
    return next((login for org, login in ROLE_ORDER if org in held), "Requester")


def extra_roles(held: set[str], *, combined: bool = False) -> list[str]:
    """The other login roles of a person who holds several jobs (a small team: one person plans, stores and inspects),
    or of anyone in a company whose profile says `combined_jobs` (every job held is a role, requester included). A
    person with one job besides requester elsewhere keeps today's single role, so the larger demo companies do not
    change."""
    jobs = [login for org, login in ROLE_ORDER if org in held]
    if not jobs or (len(jobs) < 2 and not combined):
        return []
    return jobs[1:] + (["Requester"] if "requester" in held else [])


def configure_payment_preparer(db: Session) -> None:
    actions = ("payment.view", "payment.propose", "payment.record")
    db.execute(
        text("insert into role_permission (role, action) values (:role, :action) on conflict do nothing"),
        [{"role": users.PAYMENT_PREPARER, "action": action} for action in actions],
    )
    audit.record(
        db, audit.SYSTEM, "demo.configure", "role_permission", users.PAYMENT_PREPARER, after={"actions": actions}
    )


def configure(db: Session, demo: DemoCompany, slug: str) -> None:
    """The settings the flow needs that are not master data: who the chain roles are, and who approves planned requests."""
    db.execute(text("delete from approver_role"))
    for role, source, value in demo.approver_roles:
        db.execute(
            text("insert into approver_role (role, source, value) values (:r, :s, :v)"),
            {"r": role, "s": source, "v": value},
        )
    audit.record(
        db,
        audit.SYSTEM,
        "demo.configure",
        "approver_role",
        slug,
        after={"roles": [r for r, _, _ in demo.approver_roles]},
    )
    db.execute(
        text(
            "insert into app_setting (key, value) values ('replenishment_department', :d) on conflict (key) do update set value = :d"
        ),
        {"d": demo.replenishment_department},
    )
    audit.record(
        db,
        audit.SYSTEM,
        "demo.configure",
        "app_setting",
        "replenishment_department",
        after={"value": demo.replenishment_department},
    )
    if activation_role := demo.data.get(ACTIVATION_ROLE):
        db.execute(
            text(
                "insert into org_setting (key, value) values (:key, :role) "
                "on conflict (key) do update set value = excluded.value"
            ),
            {"key": ACTIVATION_ROLE, "role": activation_role},
        )
        audit.record(
            db, audit.SYSTEM, "demo.configure", "org_setting", ACTIVATION_ROLE, after={"value": activation_role}
        )
    for role, templates in (demo.data.get("role_templates") or {}).items():
        db.execute(
            text(
                "insert into role_permission (role, action) "
                "select distinct :role, action from role_permission where role = any(:templates) on conflict do nothing"
            ),
            {"role": role, "templates": templates},
        )
        audit.record(db, audit.SYSTEM, "demo.configure", "role_permission", role, after={"templates": templates})
    for role, actions in sorted((demo.data.get("role_permissions") or {}).items()):
        # a small team's extra permissions (the buyer who books a receipt when the store person may not), as data
        db.execute(
            text("insert into role_permission (role, action) values (:role, :action) on conflict do nothing"),
            [{"role": role, "action": action} for action in actions],
        )
        audit.record(db, audit.SYSTEM, "demo.configure", "role_permission", role, after={"actions": list(actions)})
    for role, actions in sorted((demo.data.get("role_permissions_revoked") or {}).items()):
        # and what a role must not do there (an administrator who takes no part in a purchase)
        db.execute(
            text("delete from role_permission where role = :role and action = any(:actions)"),
            {"role": role, "actions": list(actions)},
        )
        audit.record(db, audit.SYSTEM, "demo.configure", "role_permission", role, before={"actions": list(actions)})
    if rule := demo.data.get("touchless_rule"):  # the company's own touchless limit, from the profile's start date
        from p2p.orders import touchless  # noqa: PLC0415 - only a profile that sets it needs it

        touchless.save_rule(
            db, audit.SYSTEM, effective_from=date.fromisoformat(str(rule["effective_from"])),
            value_limit=Decimal(str(rule["value_limit"])), price_pct=Decimal(str(rule.get("price_pct", "2"))),
            note=rule.get("note"),
        )  # fmt: skip
    if rows := demo.data.get("sod_rules"):  # the company's own segregation pairs replace the platform's (owner, 12 Dec)
        sod_rules.replace_all(
            db, audit.SYSTEM, csv.DictReader(str(rows).strip().splitlines()), note=f"{demo.name}: company.yaml"
        )
    if rows := demo.data.get(
        "small_decision_rules"
    ):  # what a person may decide alone below the Manager (owner, 12 Dec)
        small_rules.replace_all(db, audit.SYSTEM, rows, note=f"{demo.name}: company.yaml")
    if selection := demo.data.get("supplier_selection"):
        from p2p.formulas.selection import Weights
        from p2p.orders import selection_rule

        selection_rule.save_rule(
            db,
            audit.SYSTEM,
            effective_from=date.fromisoformat(str(selection["effective_from"])),
            method="weighted",
            weights=Weights(**{key: Decimal(value) for key, value in selection["weights"].items()}),
            note="Apex supplier selection",
        )
    from p2p.formulas import selection as sel  # noqa: PLC0415
    from p2p.orders import selection_rule as split_rule  # noqa: PLC0415

    split_rule.save_rule(  # owner decision 9 Dec: one supplier by default; the versions before keep their own numbers
        db, audit.SYSTEM, effective_from=business_today(), split_min_saving_pct=sel.SPLIT_MIN_SAVING_PCT,
        max_suppliers=sel.MAX_SUPPLIERS, note="One supplier by default: split only if it saves 2%, at most 3 suppliers",
    )  # fmt: skip
    _buyer_band(db, slug)
    # the operating profile decides what this company must set up before go-live (WP2); the master data import does not
    # carry it, because it is a control the company chooses, not a master row
    db.execute(
        text("update company set operating_profile = :p where operating_profile is distinct from :p"),
        {"p": demo.operating_profile},
    )
    audit.record(
        db, audit.SYSTEM, "demo.configure", "company", "operating_profile", after={"value": demo.operating_profile}
    )
    # who owns the items follows the profile: the ERP's with an ERP, no field locked standalone (platform/erp_mode.py)
    erp_mode.follow_ownership(db, audit.SYSTEM, demo.operating_profile, reason="demo company configured")
    if demo.no_cutover:  # only a demo profile sets this: the setting is not on any settings screen
        db.execute(
            text(
                "insert into app_setting (key, value) values ('cutover_not_applicable', 'true') "
                "on conflict (key) do update set value = 'true'"
            )
        )
        audit.record(
            db, audit.SYSTEM, "demo.configure", "app_setting", "cutover_not_applicable", after={"value": "true"}
        )
    db.commit()


def configure_autonomy(db: Session, demo: DemoCompany) -> None:
    """What the demo company lets happen without a person (its profile's `autonomy`), e.g. touchless orders (po.issue)."""
    for decision_type, level in sorted(demo.autonomy.items()):
        autonomy.configure(db, audit.SYSTEM, decision_type, level=level)


def _write_credentials(path: Path, slug: str, rows: list[tuple[str, str, str, str]]) -> None:
    """Replace the section of this company in the credentials file (other companies' sections stay as they are)."""
    header = f"# local logins for tenant '{slug}' (a demo company; git-ignored)"
    kept: list[str] = []
    if path.is_file():
        skipping = False
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# local logins for tenant"):
                skipping = f"tenant '{slug}'" in line
            elif skipping and not line.strip():
                skipping = False
                continue
            if not skipping:
                kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    block = [header] + [
        f"{email}  {password}   # {designation} ({role})" for email, password, role, designation in rows
    ]
    path.write_text("\n".join(kept + ([""] if kept else []) + block) + "\n", encoding="utf-8")


def require_local_database() -> None:
    """Demo companies (and the development super admin) only on a development machine: never in production, and only
    with the control database on this machine."""
    if is_production():
        raise DemoError("the demo companies are not made in production (P2P_ENV=production)")
    host = tenants.control_url().host or ""
    if host not in LOCAL_HOSTS:
        raise DemoError(
            f"the demo company has a published development password, so it is only made on this machine; "
            f"the control database is at '{host}'"
        )


def _buyer_band(db: Session, slug: str) -> None:
    """As migration 0269 does for a company that existed before it: the lowest automatic order band in force becomes the
    buyer's from the reset day, a new version with the same limits and scope (the dataset's history keeps version 1).
    Also supports an older generated dataset that still has an automatic lowest band."""
    today = business_today()
    rows = (
        db.execute(
            text(
                "select * from approval_rule where document = 'po' and approver_chain = 'auto' and effective_from <= :d "
                "and effective_to is null and min_value = (select min(min_value) from approval_rule "
                "x where x.document = 'po' and x.effective_from <= :d and (x.effective_to is null or x.effective_to >= :d))"
            ),
            {"d": today},
        )
        .mappings()
        .all()
    )
    for r in rows:
        db.execute(
            text("update approval_rule set effective_to = :e where id = :i"),
            {"e": today - timedelta(days=1), "i": r["id"]},
        )
        version = db.execute(
            text("select max(version) + 1 from approval_rule where rule_code = :c"), {"c": r["rule_code"]}
        ).scalar_one()
        db.execute(
            text(
                "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
                "spend_type, approver_chain, version, effective_from, location_code) values (:rc, 'po', :lo, :hi, :cat, "
                ":dep, :sp, 'buyer', :v, :d, :loc)"
            ),
            {
                "rc": r["rule_code"], "lo": r["min_value"], "hi": r["max_value"], "cat": r["category_code"],
                "dep": r["department_code"], "sp": r["spend_type"], "v": version, "d": today, "loc": r["location_code"],
            },
        )  # fmt: skip
        audit.record(
            db, audit.SYSTEM, "demo.configure", "approval_rule", r["rule_code"],
            after={"approver_chain": "buyer", "version": version, "from": today}, reason=f"{slug}: the buyer's band",
        )  # fmt: skip


# the days a demand file asks goods by; a profile writes them for its own story's days (below)
DEMAND_DATE_COLUMNS = ("need_by", "need_date", "start_date", "promised_date")
# also moved, in the copy a reset loads: the demand plan's month, and the worked answer's order-by day
SHIFTED_ALSO = ("period", "order_by")


def _story_reset_day(demo: DemoCompany) -> date | None:
    """The day the profile's story starts: its base stock scenario's reset step. The profile's demand days count from it."""
    for scenario in demo.data.get("stock_scenarios") or []:
        if scenario.get("base") is not None:
            continue
        for step in scenario.get("steps") or []:
            if step.get("do") == "reset":
                # YAML 1.1 reads a bare `on` key as true
                return date.fromisoformat(str(step["on"] if "on" in step else step[True]))
    return None


def _earliest_demand_day(folder: Path, *, include_erp: bool) -> date | None:
    """The earliest day the files this reset loads ask goods by (inputs/, and the ERP plan when syncing from the ERP)."""
    paths = sorted((folder / "inputs").glob("*.csv"))
    if include_erp:
        paths += [folder / "erp" / "production_plan.csv", folder / "erp" / "open_pos.csv"]
    found: list[date] = []
    for path in paths:
        if not path.is_file():
            continue
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                if str(row.get("status") or "") == "cancelled":
                    continue
                for column in DEMAND_DATE_COLUMNS:
                    value = (row.get(column) or "").strip()
                    if value:
                        try:
                            found.append(date.fromisoformat(value))
                        except ValueError:
                            pass
    return min(found) if found else None


def _later(value: str, days: int, column: str) -> str:
    """One demand cell moved `days` later: a day by the days, a month like 2026-12 to the month its first day lands in."""
    try:
        if column == "period":
            return (date.fromisoformat(f"{value}-01") + timedelta(days=days)).strftime("%Y-%m")
        return (date.fromisoformat(value) + timedelta(days=days)).isoformat()
    except ValueError:
        return value


def _shift_file(path: Path, days: int) -> None:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    columns = [column for column in (*DEMAND_DATE_COLUMNS, *SHIFTED_ALSO) if column in fields]
    if not columns:
        return
    for row in rows:
        for column in columns:
            if value := (row.get(column) or "").strip():
                row[column] = _later(value, days, column)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _shifted_dataset(folder: Path, days: int, slug: str) -> Path:
    """The ERP's files (`erp/`, `inputs/`) with every demand day moved `days` later, so the story keeps its gaps from
    today. It lives beside the dataset (a git-ignored folder), made again at each reset of the company: with the ERP
    connection pointing at it, a later Sync now reads the same dates."""
    target = folder.parent / f".shifted-{slug}" / folder.name
    shutil.rmtree(target.parent, ignore_errors=True)
    try:
        for part in ("erp", "inputs"):
            if (folder / part).is_dir():
                shutil.copytree(folder / part, target / part)
        paths = sorted((target / "inputs").glob("*.csv"))
        paths += [target / "erp" / name for name in ("production_plan.csv", "open_pos.csv", "mrp_expected.csv")]
        for path in paths:
            if path.is_file():
                _shift_file(path, days)
    except BaseException:
        shutil.rmtree(target.parent, ignore_errors=True)
        raise
    return target


def reset_company(
    demo: DemoCompany,
    dataset: Path | None = None,
    *,
    credentials: Path | None = CREDENTIALS,
    slug: str | None = None,
    state: str = "live",
    with_order: bool = False,
    with_mrp: bool = False,
) -> DemoResult:
    """Make a demo company from nothing. Raises DemoError if the dataset does not load cleanly. It ends live, once
    readiness finds no blocker (a demo company is a running company); `state="setup"` leaves it in setup for a go-live
    rehearsal.

    The ERP's demand files are loaded last, from the company's catalogue folder when it has one (`demo_inputs/`: the
    brief's components, no paint, no double bearings): the import proposes the store check on the stock as it then is.
    With `with_order=True` the company also starts with the profile's `demo_stock` and `demo_order` (the brief's stock and
    an acknowledged order), so the proposal shows the brief's figures. A plain reset leaves the dataset's own stock and no
    documents: what the tests and the evals want.
    """
    if state not in ("setup", "live"):
        raise DemoError("a demo company is made in setup or live")
    require_local_database()
    slug = slug or demo.slug
    folder = ensure_dataset(dataset or demo.dataset, demo)
    tenants.drop_tenant(slug)
    created = tenants.create_tenant(slug, demo.name)
    if not created.ok:
        raise DemoError(f"the company could not be created: {created.error}")
    result = DemoResult(slug)
    with Session(routing.engine_for(slug)) as db:
        result.report = import_masters(db, folder)
        if result.report.rejected:
            first = result.report.rejected[0]
            raise DemoError(
                f"{count(len(result.report.rejected), 'row')} left out; first: {first.table} line {first.line}: {first.reason}"
            )
        if (folder / "history" / "stock_movement.csv").is_file():
            result.stock = stock.import_movements(db, folder)
            if result.stock.rejected:
                first = result.stock.rejected[0]
                raise DemoError(
                    f"{count(len(result.stock.rejected), 'stock movement')} left out; first: line {first.line}: {first.reason}"
                )
            order_history.import_orders(db, folder)  # the old system's orders: a period RFQ's suggested quantity
            db.commit()
        people = db.execute(text("select code, name, designation, email from org_user order by code")).all()
        held: dict[str, set[str]] = {}
        for code, role in db.execute(text("select user_code, role from org_user_role")):
            held.setdefault(code, set()).add(role)
    written: list[tuple[str, str, str, str]] = []
    for code, name, designation, email in people:
        jobs = held.get(code, set())
        role = login_role(jobs)
        password = DEV_PASSWORD
        user_id = users.create_user(slug, email, password, name, role)
        extras = extra_roles(jobs, combined=bool(demo.data.get("combined_jobs")))
        if role in ("Planner", users.PAYMENT_PREPARER) and "requester" in jobs and not extras:
            users.grant_role(slug, user_id, "Requester")
        for extra in extras + [ADD_ON_ROLES[job] for job in sorted(jobs) if job in ADD_ON_ROLES]:
            users.grant_role(slug, user_id, extra)
        written.append((email, password, role, designation))
        result.logins.append((email, role, designation))
    with Session(routing.engine_for(slug)) as db:
        if any("payment_preparer" in jobs for jobs in held.values()):
            configure_payment_preparer(db)
        if demo.data.get("supplier_portal"):
            register_supplier_contacts(db, _person(db, slug, "buyer"))
        if with_order or with_mrp:  # the demo's own opening stock, before the import proposes the check on it
            set_stock(db, demo, slug)  # after the logins: the count is the store person's
        configure(db, demo, slug)
        configure_autonomy(db, demo)
        # Populate schedules the first sweep for an empty review company after its cases are in place.
        if not demo.data.get("autopilot_policy") or with_order or with_mrp:
            request_jobs.queue_daily_check(db, slug)
        from p2p.platform import exception_cases  # noqa: PLC0415 - cases build on the platform

        exception_cases.schedule(slug)
        from p2p.agents import triggers  # noqa: PLC0415 - WP11's daily plan signals keep themselves going once started

        triggers.schedule(slug)
        from p2p.invoices import payment_jobs  # noqa: PLC0415 - block 12 schedules the daily run lapse

        payment_jobs.schedule(slug, payment_jobs.next_run(datetime.now(UTC)))
        from p2p.invoices import rematch_jobs  # noqa: PLC0415 - the nightly check of held invoices

        rematch_jobs.schedule(slug)
        from p2p.platform import emails  # noqa: PLC0415 - supplier replies are read from the first day

        emails.schedule_poll(slug)
        from p2p.invoices import price_measures  # noqa: PLC0415 - block 13's daily job
        from p2p.orders import closure  # noqa: PLC0415

        closure.schedule(slug)
        price_measures.record(db, business_today())  # the measures of what the dataset already holds
        price_measures.schedule(slug)
        if with_order or with_mrp:  # the acknowledged order is coming supply when the import proposes the check
            result.order = start_order(db, demo, slug)
        # The profile's demand days are written for its story's reset day; once the real day has passed them (less the
        # import's own grace for recently overdue rows) the import would refuse them, so load a copy dated from today,
        # every gap kept, as start_order promises from today. The dataset itself is left as generated.
        demand_folder = folder
        shifted: Path | None = None
        if with_mrp or not with_order:
            today = business_today()
            grace = int(settings.number(db, "import_need_by_warning_days", "7"))
            earliest = _earliest_demand_day(folder, include_erp=with_mrp)
            if earliest is not None and earliest < today - timedelta(days=grace):
                reset_day = _story_reset_day(demo)
                days = (today - reset_day).days if reset_day and today > reset_day else (today - earliest).days
                shifted = _shifted_dataset(folder, days, slug)
                demand_folder = shifted
        try:
            if with_mrp:
                # the ERP-MRP demo: the company is built from the simulated ERP (item master, BOMs, stock, open POs and
                # the production plan), and is left ready for the planner's Run MRP. The plan is the ERP's, not a file
                # upload.
                result.sync = sync_from_erp(db, slug, demand_folder, erp_name=demo.erp_name, erp_system=demo.erp_system)
            elif demo.data.get("mrp", {}).get("use_input_boms"):
                with (demand_folder / "erp" / "bom.csv").open(encoding="utf-8-sig", newline="") as handle:
                    bills = import_bom(db, audit.SYSTEM, list(csv.DictReader(handle)))
                if problem := next((reason for _, status, reason in bills.rows if status == "rejected"), None):
                    raise DemoError(f"The demo bill of materials could not be loaded: {problem}")
            if (
                not with_mrp
                and not with_order
                and any((demand_folder / "inputs" / f"{kind}.csv").is_file() for kind in DEMAND_KINDS)
            ):
                result.demand = import_demand(db, demand_folder, tenant=slug, source_name=folder.name)
                if result.demand.rejected:
                    first = result.demand.rejected[0]
                    raise DemoError(
                        f"{count(len(result.demand.rejected), 'demand row')} left out; first: "
                        f"{first.table} line {first.line}: {first.reason}"
                    )
        except BaseException:
            if shifted is not None:
                shutil.rmtree(shifted.parent, ignore_errors=True)
            raise
        finally:
            if shifted is not None and not with_mrp:  # the ERP connection keeps reading the copy it was made from
                shutil.rmtree(shifted.parent, ignore_errors=True)
    if credentials is not None:
        _write_credentials(credentials, slug, written)
        result.credentials_file = credentials
    if state == "live":
        go_live(slug, since=_history_start(demo))
    if demo.data.get("autopilot_policy"):
        with Session(routing.engine_for(slug)) as db:
            _publish_demo_policy(db, demo, slug)
    return result


def register_supplier_contacts(db: Session, buyer: int) -> None:
    """Provision one portal membership from each active demo supplier's primary contact."""
    from p2p.suppliers import portal  # noqa: PLC0415 - use the audited membership service

    contacts = db.execute(
        text("""
        select s.code, c.email from supplier s
        left join lateral (
            select email from supplier_contact c where c.supplier_code = s.code and c.is_primary
              and nullif(trim(c.email), '') is not null
            order by c.id limit 1
        ) c on true
        where s.status = 'active' order by s.code
    """)
    ).all()
    for supplier, email in contacts:
        if not email or not email.lower().endswith(".example"):
            raise DemoError(f"{supplier} needs a primary .example contact for the demo portal")
    now = business_now()
    for supplier, email in contacts:
        portal.set_membership(
            db, supplier, buyer, email, True, None, "Demo supplier portal", f"demo-portal-{supplier}", now
        )


def sync_from_erp(
    db: Session, slug: str, folder: Path, *, erp_name: str | None = None, erp_system: str | None = None
) -> dict[str, Any]:
    """Build the company's master data, stock, open orders and production plan from the simulated ERP.

    The ERP's own export lives in the dataset's `erp/` folder; the connector reads it and every write it makes is
    audited, exactly as a later `Sync now` on the ERP connection screen would do. Nothing is reserved and no material
    request is made here: the company is left ready for the planner's Run MRP.
    """
    from p2p.erp import sync as erp_sync  # noqa: PLC0415 - the connector package is loaded only when the demo uses it

    actor = user(_person(db, slug, "admin"))
    connection = erp_sync.ensure_connection(
        db,
        actor,
        dataset=folder,
        name=erp_name,
        system=erp_system,
        exported_at=business_now() if today_is_pinned() else None,
    )
    return erp_sync.sync(db, actor, connection_id=connection, trigger="demo reset")


def _person(db: Session, slug: str, role: str) -> int:
    """The login of the person who holds a role (the store, the buyer, a requester)."""
    code = db.execute(
        text("select user_code from org_user_role where role = :r order by user_code limit 1"),
        {
            "r": "operations"
            if role in {"store", "requester", "planner"}
            and db.execute(text("select 1 from org_user_role where role = 'operations' limit 1")).scalar()
            else role
        },
    ).scalar()
    email = db.execute(text("select email from org_user where code = :c"), {"c": code}).scalar() if code else None
    found = users.user_id_by_email(slug, str(email)) if email else None
    if found is None:
        raise DemoError(f"nobody in the company holds the {role} role")
    return found


def set_stock(db: Session, demo: DemoCompany, slug: str) -> None:
    """The stock the demo starts with (the profile's `demo_stock`), as the store person would leave it: a count of the
    shelf, then the lots held in quarantine and blocked, then the safety stock. Every step is a service, and audited."""
    block = demo.demo_stock
    if not block:
        return
    place, store = str(block["location"]), _person(db, slug, "store")
    wanted = {kind: {k: Decimal(v) for k, v in (block.get(kind) or {}).items()} for kind in ("quarantine", "blocked")}
    totals = {item: Decimal(qty) for item, qty in block["items"].items()}
    # the block is the truth for these items: a lot it does not keep goes back to usable before the shelf is counted
    for item in sorted(totals):
        for held in quality.holds(db, item=item, location=place):
            if Decimal(held["left_qty"]) > 0:
                quality.decide(
                    db, slug, store, int(held["id"]), Decimal(held["left_qty"]), Decimal(0),
                    "demo opening count: the lot is back on the shelf",
                )  # fmt: skip
    for item, total in sorted(totals.items()):
        stock.post_count(db, store, item, place, total, "demo opening count")
        for kind in ("quarantine", "blocked"):
            qty = wanted[kind].get(item, Decimal(0))
            if qty > 0:
                quality.hold(db, slug, store, item, place, qty, kind, f"demo opening count: {kind} at the plant")
    safety = {item: Decimal(qty) for item, qty in (block.get("safety") or {}).items()}
    for item, qty in sorted(safety.items()):
        db.execute(
            text(
                "insert into item_location (item_code, location_code, safety_stock) values (:i, :l, :s) "
                "on conflict (item_code, location_code) do update set safety_stock = :s"
            ),
            {"i": item, "l": place, "s": qty},
        )
    if safety:
        audit.record(
            db, audit.SYSTEM, "demo.configure", "item_location", place,
            after={"safety_stock": {item: str(qty) for item, qty in sorted(safety.items())}},
            reason="the safety stock the demo starts with",
        )  # fmt: skip
    db.commit()


def start_order(db: Session, demo: DemoCompany, slug: str) -> str | None:
    """The one order the demo starts with (the profile's `demo_order`), bought the way the rules say: a request, the
    buying route's quotation, the buyer's selection, the order approved by its band, sent, and the supplier's promise
    recorded. Returns the order's number."""
    block = demo.demo_order
    if not block:
        return None
    today = business_today()
    item, qty = str(block["item"]), Decimal(block["qty"])
    requester = _user(db, slug, str(block["requester"])) if "requester" in block else _person(db, slug, "requester")
    buyer = _person(db, slug, "buyer")
    need_by = date.fromisoformat(block["need_by"])
    location = str(block["location"])
    reason = block.get("reason") or ""
    no: str | None = None
    mr_no: str | None = None
    if demo.data.get("autopilot_policy"):
        mr_no = seed_material_request(db, requester, [(item, qty)], location=location, need_by=need_by, reason=reason)
    else:
        made = intake.create_from_form(
            db, requester, [(item, qty)], need_by, location, reason, today=today, tenant=slug
        )
        if len(made.request_nos) == 1 and not made.material_request_nos:
            no = made.request_nos[0]
        elif len(made.material_request_nos) == 1 and not made.request_nos:
            mr_no = made.material_request_nos[0]
    if mr_no:
        confirmed = confirm_seed_stock_check(db, demo, slug, mr_no, today)
        requests = confirmed["requests"]
        if len(requests) != 1:
            raise DemoError(f"{mr_no} made {count(len(requests), 'draft request')}; the demo order needs one")
        no = str(requests[0])
    if no is None:
        raise DemoError(f"{item} did not make exactly one request for the demo opening order")
    approved = approvals.submit(db, slug, no, user(requester), today=today)
    if approved.status != "approved":
        raise DemoError(f"{no} waits for an approver; the demo order needs an approved request")
    rfqs = [rfq for result in sourcing.sweep(db, slug, as_of=today) for rfq in result.rfqs]
    if not rfqs:
        raise DemoError(f"{no} was not sent to quotation: the demo order needs a quotation")
    rfq_no = rfqs[0]
    sourcing.confirm_many(db, [rfq_no], buyer)  # the buyer confirms sending it (D42)
    line_no = int(db.execute(text("select line_no from rfq_line where rfq_no = :r"), {"r": rfq_no}).scalar_one())
    before, after, change = db.execute(
        text("select gst_rate_before, gst_rate_after, gst_rate_change_date from item where code = :c"), {"c": item}
    ).one()
    rate = current_gst_rate(Decimal(before), Decimal(after), change, today)
    if rate is None:
        raise DemoError(f"{item} has no GST rate on {today}, so the demo order cannot be quoted")
    for supplier, (price, days) in sorted(block["quotes"].items()):
        quotes.enter_quote(
            db, rfq_no,
            quotes.QuoteInput(
                supplier_code=str(supplier),
                lines=[quotes.QuoteLineInput(rfq_line_no=line_no, unit_price=Decimal(str(price)), gst_rate=rate,
                                            delivery_days=int(days))],
                valid_until=date.fromisoformat(block["valid_until"]),
                channel="entered",
            ),
            user(buyer),
        )  # fmt: skip
    quotes.award(
        db,
        rfq_no,
        {line_no: str(block["supplier"])},
        user(buyer),
        as_of=today,
        tenant=slug,
        reason=block.get("note") or "Opening order for the December build",
    )
    ordered = ordering.order_request(db, slug, no, user(buyer), as_of=today)
    if not ordered.pos:
        raise DemoError(f"the demo order was not made: {'; '.join(ordered.skipped) or 'no ready line'}")
    po_no = ordered.pos[0]
    # approved by the person its band names (never the buyer who made it), sent, and the supplier's promise recorded
    approver = db.execute(
        text(
            "select coalesce(delegate, approver) from po_approval_step where po_no = :p and status = 'pending' "
            "order by step limit 1"
        ),
        {"p": po_no},
    ).scalar()
    if approver is None:
        raise DemoError(f"{po_no} was approved without a person, and the demo order needs one to approve it")
    order_workflow.approve(db, slug, po_no, _user(db, slug, str(approver)))
    dispatch.send_po(db, po_no, user(buyer), tenant=slug)
    lines = db.execute(
        text("select line_no from po_line where po_no = :p and status in ('open', 'part_received')"), {"p": po_no}
    ).scalars()
    # the profile's date is a day in the past once the real day has passed it: the supplier then promises today
    promised = max(date.fromisoformat(block["promised"]), today)
    dispatch.acknowledge(
        db, po_no, user(buyer), promised={int(n): promised for n in lines},
        note=block.get("note"), today=today, tenant=slug, via="app",
    )  # fmt: skip
    return po_no


def _publish_demo_policy(db: Session, demo: DemoCompany, slug: str) -> None:
    if not (configured := demo.data.get("autopilot_policy")):
        return
    now = business_now()
    current = autopilot_policy.policy_in_force(db, now.date())
    values = {**current.model_dump(include=set(autopilot_policy.PolicyValues.model_fields)), **configured}
    autopilot_policy.publish(
        db,
        slug,
        audit.SYSTEM,
        autopilot_policy.PolicyEdit(
            **values,
            expected_revision=current.revision,
            effective_from=now.date(),
            reason="Initial Apex Autopilot policy",
        ),
        now=now,
    )
    db.commit()
    if configured.get("enabled"):  # the demand loaded before the policy was on is planned now
        demand_list.resume_waiting(db, slug, now=now)


def seed_material_request(
    db: Session,
    requester: int,
    lines: list[tuple[str, Decimal]],
    *,
    location: str,
    need_by: date,
    reason: str,
) -> str:
    """Record known stock demand for the demo through the same service that intake uses."""
    code = approvals.org_code_of(db, requester)
    if code is None:
        raise DemoError("The demo requester needs an organisation profile")
    department = db.scalar(text("select department_code from org_user where code = :c"), {"c": code})
    permissions.need(db, requester, "request.create", department=department, location=location)
    items = drafts.item_info(db, [item for item, _ in lines])
    demand = []
    for item, qty in lines:
        unit, factor = drafts.purchase_unit(items[item])
        demand.append(demand_sources.ManualLine(item, qty, unit, qty * factor))
    made = demand_sources.manual(
        db,
        user(requester),
        person_code=code,
        department_code=department,
        location_code=location,
        need_by=need_by,
        lines=demand,
        source="Apex demo material request",
        today=business_today(),
        reason=reason,
    )
    db.commit()
    return made.no


def confirm_seed_stock_check(db: Session, demo: DemoCompany, slug: str, mr_no: str, today: date) -> dict[str, Any]:
    """Read the latest effective check, running the standard store check once if needed."""
    latest = text(
        "select id, no, status from stock_check where mr_no = :m and status in ('proposed', 'confirmed', 'corrected') "
        "order by id desc limit 1"
    )
    row = db.execute(latest, {"m": mr_no}).first()
    if demo.data.get("autopilot_policy") and (row is None or row.status == "proposed"):
        material.store_check(db, tenant=slug, only_mr=mr_no, today=today, submit=False)
        row = db.execute(latest, {"m": mr_no}).first()
    if row is None:
        raise DemoError(f"{mr_no} has no current stock check")
    check_id, check_no, status = row
    if status == "proposed":
        role = demo.data.get("demo_stock_checks", {}).get("confirmer", "store")
        try:
            return stock_check.confirm(
                db, user(_person(db, slug, role)), check_id, tenant=slug, today=today, submit=False
            )
        except (stock_check.Stale, stock_check.StockCheckError) as exc:
            raise DemoError(f"{check_no} could not be confirmed: {exc}") from exc
    check = stock_check.detail(db, check_no)
    if check and (result := check.get("result")):
        return dict(result)
    raise DemoError(f"{check_no} has no confirmation result")


def _user(db: Session, slug: str, code: str) -> int:
    email = db.execute(text("select email from org_user where code = :c"), {"c": code}).scalar()
    found = users.user_id_by_email(slug, str(email)) if email else None
    if found is None:
        raise DemoError(f"{code} has no login in the company")
    return found


def _history_start(demo: DemoCompany) -> date | None:
    """The first day of the profile's history: the demo company's books start there, so its documents are on them."""
    start = (demo.data.get("history") or {}).get("start")
    return date.fromisoformat(str(start)) if start else None


def go_live(slug: str, since: date | None = None) -> None:
    """A demo company made from its profile goes straight to live, when its setup is ready (D-04). `since` dates the
    go-live back to where its history starts (a supplier statement of that year then reconciles, not "before our
    records")."""
    with Session(routing.engine_for(slug)) as db:
        found = readiness.check(db, slug, group="setup")
    if not found.ready:
        raise DemoError(f"not ready: {', '.join(found.blockers)}")
    at = datetime.combine(since, time(12), tzinfo=UTC) if since else None
    company_state.move(
        slug, "live", actor=audit.SYSTEM, reason="demo company made from its profile", path="demo", at=at
    )
