"""Shared machinery for the blind evals of blocks 9-13 (E144-E183).

Everything here is written from `planning/specs/block9-spec.md` ... `block13-spec.md` and the raw dataset only. The evals
recompute their answers from the CSVs with exact fractions; they never import the services they judge.

Two guards stop a feature that is not built from looking like a broken oracle:

* `interface(out, *endpoints)` reads the app's route table and records **one** high finding naming every documented
  endpoint that is absent, then stops the eval;
* `columns_present(out, db, table, *columns)` does the same for a migration's columns.

A failing eval must be a finding, never a traceback.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time as dtime, timedelta
from datetime import timezone as dtimezone
from decimal import Decimal
from fractions import Fraction
from typing import Any

import lib
from lib import D, rows
from replay import insert
from sqlalchemy import text

F = Fraction
IST = dtimezone(timedelta(hours=5, minutes=30))


# ---- exact arithmetic (the oracle's own) ------------------------------------------------------


def paise(x: Fraction | Decimal | str | int) -> Decimal:
    """Half up to the paisa, from an exact fraction."""
    value = x if isinstance(x, Fraction) else F(x)
    return Decimal((value * 100 + F(1, 2)).__floor__()) / Decimal(100)


def units(x: Fraction | Decimal | str | int) -> Decimal:
    """Half up to 4 places, as the platform keeps quantities."""
    value = x if isinstance(x, Fraction) else F(x)
    return Decimal((value * 10000 + F(1, 2)).__floor__()) / Decimal(10000)


def line_amounts(qty: Any, price: Any, rate: Any, intra: bool = True) -> dict[str, Decimal]:
    """One order line's taxable and tax, the way the spec says (taxable half up to the paisa, each head half up)."""
    taxable = paise(F(D(qty)) * F(D(price)))
    if intra:
        half = paise(F(taxable) * F(D(rate)) / 200)
        return {"taxable": taxable, "cgst": half, "sgst": half, "igst": D(0)}
    return {"taxable": taxable, "cgst": D(0), "sgst": D(0), "igst": paise(F(taxable) * F(D(rate)) / 100)}


def money(x: Any) -> Decimal:
    return D(x).quantize(D("0.01"))


# ---- guard rails ------------------------------------------------------------------------------


def routes() -> set[tuple[str, str]]:
    """Every method and path the app serves, from its OpenAPI document, with path parameters normalised.

    FastAPI keeps routers included with `include_router` as opaque objects (no `.path`), so walking `app.routes` sees
    only a handful of routes. The document is the public contract anyway, and `{id}` and `{excess_id}` are the same
    position, so both sides are reduced to `{}`.
    """
    import re

    from p2p.main import app

    found: set[tuple[str, str]] = set()
    for path, operations in app.openapi().get("paths", {}).items():
        normal = re.sub(r"\{[^}]+\}", "{}", str(path))
        for method in operations:
            found.add((str(method).upper(), normal))
    return found


def normal_path(endpoint: str) -> tuple[str, str]:
    import re

    method, _, path = endpoint.partition(" ")
    return method.upper(), re.sub(r"\{[^}]+\}", "{}", path.strip())


def interface(out: Any, *endpoints: str) -> bool:
    """True when every documented endpoint exists; else one high finding and False."""
    have = routes()
    missing = [e for e in endpoints if normal_path(e) not in have]
    if missing:
        out.find(
            "high",
            "the public interface of blocks 9-13 is not built on this branch: "
            + ", ".join(missing)
            + " (nothing else could be checked)",
        )
        return False
    return True


def columns_present(out: Any, db: Any, table: str, *columns: str) -> bool:
    have = table_columns(db, table)
    missing = [c for c in columns if c not in have]
    if missing:
        out.find("high", f"the migration's columns are missing from {table}: {', '.join(missing)}")
        return False
    return True


def table_columns(db: Any, table: str) -> set[str]:
    return {
        r[0]
        for r in db.execute(
            text("select column_name from information_schema.columns where table_name = :t"), {"t": table}
        )
    }


def table_exists(db: Any, table: str) -> bool:
    return bool(
        db.execute(
            text("select 1 from information_schema.tables where table_name = :t"), {"t": table}
        ).scalar()
    )


# ---- people and logins ------------------------------------------------------------------------


def person(world: Any, role: str) -> dict[str, str]:
    """Headers for a role login, made on first use (the block's own role may not be in the dataset yet)."""
    from p2p.platform import users
    from p2p.platform.tokens import create_access_token

    user_id = world.logins.get(role)
    if user_id is None:
        address = f"{role.lower()}.{uuid.uuid4().hex[:6]}@eval.example"
        user_id = users.create_user(world.slug, address, lib.PASSWORD, f"{role} Tester", role)
        world.logins[role] = user_id
        world.emails[role] = address
        world.db.commit()
    return {"Authorization": f"Bearer {create_access_token(user_id, world.slug, role)}"}


def org_login(world: Any, code: str, role: str = "Approver") -> dict[str, str]:
    """Headers for one of the organisation's own people (U07 the plant head, U11 the inspector, ...)."""
    from p2p.platform import users
    from p2p.platform.tokens import create_access_token

    if code not in world.org_logins:
        address = f"{code.lower()}.{uuid.uuid4().hex[:6]}@eval.example"
        name = code
        if table_exists(world.db, "org_user"):
            row = world.db.execute(text("select name, email from org_user where code = :c"), {"c": code}).first()
            if row is not None:
                name = row[0]
                world.db.execute(text("update org_user set email = :e where code = :c"), {"e": address, "c": code})
        world.org_logins[code] = users.create_user(world.slug, address, lib.PASSWORD, name, role)
        world.db.commit()
    return {"Authorization": f"Bearer {create_access_token(world.org_logins[code], world.slug, role)}"}


def ensure_role(world: Any, role: str, *actions: str) -> None:
    """Grant a role the permissions a block's migration adds (the eval may meet a company built before that migration)."""
    for action in actions:
        world.db.execute(
            text("insert into role_permission (role, action) values (:r, :a) on conflict do nothing"),
            {"r": role, "a": action},
        )
    world.db.commit()


def ensure_org_user(world: Any, code: str, name: str, role: str, department: str = "PRD") -> dict[str, str]:
    """One of the organisation's people, added when the dataset predates the block that introduces them (U11 Quality)."""
    db = world.db
    db.execute(
        text(
            "insert into org_user (code, name, designation, email, department_code, active) "
            "values (:c, :n, :d, :e, :p, true) on conflict (code) do nothing"
        ),
        {"c": code, "n": name, "d": role, "e": f"{code.lower()}.{uuid.uuid4().hex[:6]}@eval.example", "p": department},
    )
    if not db.execute(
        text("select 1 from org_user_role where user_code = :c and role = :r"), {"c": code, "r": role.lower()}
    ).first():
        db.execute(
            text(
                "insert into org_user_role (user_code, role, scope_location, scope_department) "
                "values (:c, :r, 'ANY', 'ANY')"
            ),
            {"c": code, "r": role.lower()},
        )
    if not db.execute(
        text("select 1 from org_user_role where user_code = :c and role = 'requester'"), {"c": code}
    ).first():
        db.execute(
            text(
                "insert into org_user_role (user_code, role, scope_location, scope_department) "
                "values (:c, 'requester', 'ANY', 'ANY')"
            ),
            {"c": code},
        )
    db.commit()
    return org_login(world, code, role)


def hold_id(world: Any, *, item: str, quality: str = "blocked", gr_no: str | None = None) -> int | None:
    """The open hold of that quality (the eval reads `stock_hold`, one of the tables the spec lets it read).

    A manual hold has no receipt, so the lookup is by item and quality unless a receipt is named.
    """
    sql = "select id from stock_hold where item_code = :i and quality = :q and left_qty > 0"
    params: dict[str, Any] = {"i": item, "q": quality}
    if gr_no:
        sql += " and gr_no = :g"
        params["g"] = gr_no
    row = world.db.execute(text(sql + " order by id desc limit 1"), params).first()
    return int(row[0]) if row else None


def block10_data(out: Any, world: Any, dataset: Any = None) -> bool:
    """The data block 10's step 1 generates: the rule table with a bill-enabled category per supplier, CC-ADM or CC-ITO,
    and the `non_po_invoice` approval rows."""
    db = world.db
    missing: list[str] = []
    rules: list[Any] = []
    if not table_exists(db, "non_po_rule"):
        missing.append("table non_po_rule (migration 0170)")
    else:
        rules = all_rows(world, "select category_code, max_value, supporting_doc from non_po_rule where enabled")
        if not rules:
            missing.append("no enabled non_po_rule row")
    categories = {str(r[0]) for r in rules}
    for code in sorted(categories):
        if not any(c["code"] == code for c in master("category", dataset)):
            missing.append(f"category {code}")
    approved = {r["category_code"] for r in master("supplier_category", dataset)}
    for code in sorted(categories):
        if code not in approved:
            missing.append(f"no supplier approved for {code}")
    centres = {"CC-ADM", "CC-ITO"}
    if not any(all_rows(world, "select 1 from cost_centre where code = :c", c=centre) for centre in centres):
        missing.append("cost centre CC-ADM or CC-ITO")
    if not all_rows(world, "select 1 from approval_rule where document = 'non_po_invoice'"):
        missing.append("the non_po_invoice approval rows")
    if missing:
        out.find(
            "high",
            "block 10's data-first step (spec 3.1) is not in this company: " + ", ".join(missing),
        )
        return False
    return True


def block13_data(out: Any, world: Any) -> bool:
    """The data block 13's step 1 generates: as-of-now only the tables and rows it needs."""
    db = world.db
    missing = [
        t
        for t in ("item_standard_price", "price_measure", "gstr2b_import", "period_close", "accounting_export", "ledger_map")
        if not table_exists(db, t)
    ]
    if not all_rows(world, "select 1 from approval_rule where document = 'short_close'"):
        missing.append("the short_close approval rows")
    if missing:
        out.find("high", "block 13's data-first step (spec 3.1) is not in this company: " + ", ".join(missing))
        return False
    return True


def upload(client: Any, world: Any, name: str = "bill.pdf", doc_type: str = "invoice_evidence",
           content: bytes = b"%PDF-1.4\n% evidence\n") -> int | None:
    resp = client.post(
        f"/api/files?doc_type={doc_type}",
        files={"file": (name, content, "application/pdf")},
        headers=person(world, "AP"),
    )
    if resp.status_code not in (200, 201):
        return None
    body = resp.json()
    return int(body.get("id") or body.get("file_id"))


def load_history_orders(world: Any, dataset: Any = None) -> int:
    """The dataset's orders and receipts, so a document read from a page has open order lines to map to."""
    db = world.db
    for r in history("po", dataset):
        insert(db, "po", r)
    for r in history("po_line", dataset):
        insert(db, "po_line", r, {
            "received_qty": 0, "invoiced_qty": 0, "source": "award",
            "request_no": r["po_no"], "request_line_no": int(r["line_no"]),
            "taxable": (D(r["qty"]) * D(r["unit_price"])).quantize(D("0.01")),
        })
    for r in history("po_charge", dataset):
        insert(db, "po_charge", r)
    lines: dict[str, list[dict[str, str]]] = {}
    for r in history("gr_line", dataset):
        lines.setdefault(r["gr_no"], []).append(r)
    count = 0
    for r in history("goods_receipt", dataset):
        insert(db, "goods_receipt", r, {"posted_by": "import"})
        for ln in lines.get(r["no"], []):
            insert(db, "gr_line", ln)
            db.execute(
                text("update po_line set received_qty = received_qty + :q where po_no = :p and line_no = :l"),
                {"q": ln["qty_accepted"], "p": ln["po_no"], "l": ln["po_line_no"]},
            )
        count += 1
    db.commit()
    return count


def load_reference(world: Any) -> int:
    """The reference rows a company gets at creation: the central and state holidays and the bank rate.

    `lib.build_world` creates the tenant with `load_reference=False`, so `ref_holiday` is empty and no calendar can know
    that 25 December is closed. The rows are read from `data/reference/` as the platform's own loader does: the central
    file with scope `central`, the state file with its state code.
    """
    db = world.db
    reference = lib.ROOT / "data"
    added = 0

    def put(when: date, name: str, kind: str, scope: str) -> None:
        nonlocal added
        found = db.execute(
            text("select 1 from ref_holiday where holiday_date = :d and scope = :s"), {"d": when, "s": scope}
        ).first()
        if found is None:
            db.execute(
                text(
                    "insert into ref_holiday (holiday_date, name, kind, scope) "
                    "values (:d, :n, :k, :s)"
                ),
                {"d": when, "n": name, "k": kind, "s": scope},
            )
            added += 1

    for file_name, scope_of in (
        ("holidays_2026_central_gazetted", lambda r: "central"),
        ("holidays_central_2024_2025", lambda r: "central"),
        ("holidays_state_MH_GJ_KA_2024_2026", lambda r: str(r.get("state_code") or "")),
    ):
        try:
            rows_ = lib.rows("reference", file_name, reference)
        except FileNotFoundError:
            continue
        for row in rows_:
            kind = str(row.get("type") or "closed")
            if kind == "working":
                continue
            scope = scope_of(row)
            if scope:
                put(date.fromisoformat(row["date"]), str(row.get("name") or "holiday"), kind, scope)
    try:
        for row in lib.rows("reference", "rbi_bank_rate", reference):
            db.execute(
                text(
                    "insert into ref_rbi_bank_rate (effective_from, rate_pct) values (:d, :r) "
                    "on conflict (effective_from) do nothing"
                ),
                {"d": date.fromisoformat(row["effective_from"]), "r": D(row["rate_pct"])},
            )
    except FileNotFoundError:
        pass
    db.commit()
    return added


def run_cli(*args: str) -> tuple[int, str]:
    """Run a documented CLI command (`python -m p2p.cli ...`) against this run's databases."""
    import os
    import subprocess
    import sys

    env = dict(os.environ)
    env["PYTHONPATH"] = str(lib.ROOT / "backend")
    finished = subprocess.run(
        [sys.executable, "-m", "p2p.cli", *args],
        cwd=str(lib.ROOT / "backend"),
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    return finished.returncode, (finished.stdout or "") + (finished.stderr or "")


def control_db() -> Any:
    """The control database's own connection (the eval may read the `job` rows the spec names)."""
    from p2p.platform import tenants

    return tenants.control_engine().connect()


def sa_text(sql: str) -> Any:
    return text(sql)


def second_company(ctx: Any, dataset: Any = None) -> Any:
    """A second company for the tenant checks: by default the same dataset, or another one when the test needs a company
    that does not carry this one's masters (E159 pits the IT services company against Apex's suppliers)."""
    suffix = "" if dataset is None else ":" + str(dataset).replace("\\", "/").rstrip("/").split("/")[-1]
    key = "second_company" + suffix
    if key not in ctx.cache:
        prefix = "evb" if dataset is None else "evc"
        ctx.cache[key] = lib.build_world(prefix, with_stock=False, dataset=dataset or lib.DATASET)
    return ctx.cache[key]


def tenant_404(out: Any, client: Any, other: Any, path: str, headers: dict[str, str]) -> None:
    """A document of this company is never in the other company: 404 (or 403 when the other login may not read at all)."""
    resp = client.get(path, headers=headers)
    if resp.status_code not in (403, 404):
        out.find("high", f"another company read {path}: {resp.status_code} {resp.text[:120]}")


# ---- the dataset's own facts ------------------------------------------------------------------

BRIGHTWAVE = lib.ROOT / "data" / "datasets" / "brightwave-v1"


def master(name: str, dataset: Any = None) -> list[dict[str, str]]:
    return rows("master", name, dataset) if dataset is not None else rows("master", name)


def history(name: str, dataset: Any = None) -> list[dict[str, str]]:
    return rows("history", name, dataset) if dataset is not None else rows("history", name)


def settings(dataset: Any = None) -> dict[str, str]:
    return {r["key"]: r["value"] for r in master("setting", dataset)}


def setting(key: str, default: str = "", dataset: Any = None) -> str:
    return settings(dataset).get(key, default)


def tolerance(key: str, category: str = "ANY", dataset: Any = None) -> Decimal:
    for r in master("tolerance", dataset):
        if r["key"] == key and r["category_code"] in (category, "ANY"):
            if r["category_code"] == category:
                return D(r["value"])
    for r in master("tolerance", dataset):
        if r["key"] == key and r["category_code"] == "ANY":
            return D(r["value"])
    return D(0)


def supplier(code: str, dataset: Any = None) -> dict[str, str]:
    return next(r for r in master("supplier", dataset) if r["code"] == code)


def item(code: str, dataset: Any = None) -> dict[str, str]:
    return next(r for r in master("item", dataset) if r["code"] == code)


def default_gstin(dataset: Any = None) -> str:
    return next(r["gstin"] for r in master("gst_registration", dataset) if r["is_default"] == "true")


def is_intra(supplier_code: str, dataset: Any = None) -> bool:
    return supplier(supplier_code, dataset)["state_code"] == default_gstin(dataset)[:2]


def audit_rows(world: Any, action: str) -> int:
    return int(
        world.db.execute(
            text("select count(*) from audit_event where action = :a"), {"a": action}
        ).scalar_one()
    )


def one(world: Any, sql: str, **params: Any) -> Any:
    return world.db.execute(text(sql), params).scalar()


def all_rows(world: Any, sql: str, **params: Any) -> list[Any]:
    return list(world.db.execute(text(sql), params).all())


def stock(world: Any, quality: str | None = None) -> dict[tuple[str, str], Decimal]:
    """On hand per item and location, from the stock views (their own columns found, never assumed)."""
    db = world.db
    db.expire_all()
    view = "stock_quality_level" if quality else "stock_level"
    if not table_exists(db, view):
        return {}
    cols = table_columns(db, view)
    qty_col = next((c for c in ("on_hand", "qty", "quantity") if c in cols), None)
    if qty_col is None:
        return {}
    where = " where quality = :q" if quality and "quality" in cols else ""
    got = db.execute(text(f"select item_code, location_code, {qty_col} from {view}{where}"),  # noqa: S608
                     {"q": quality} if where else {}).all()
    return {(r[0], r[1]): D(r[2]) for r in got}


def outbox(world: Any, subject_like: str = "", body_like: str = "") -> list[Any]:
    """Outbound mail the platform queued (the outbox is the one `email_message` row per mail)."""
    sql = "select to_addr, subject, body_text from email_message where direction = 'out'"
    params: dict[str, Any] = {}
    if subject_like:
        sql += " and subject ilike :s"
        params["s"] = f"%{subject_like}%"
    if body_like:
        sql += " and body_text ilike :b"
        params["b"] = f"%{body_like}%"
    return all_rows(world, sql + " order by id", **params)


def proposals(world: Any, action: str) -> list[Any]:
    return all_rows(
        world,
        "select id, status, execution, proposed_for, value, payload from proposal where action = :a order by id",
        a=action,
    )


def exceptions(client: Any, world: Any, role: str = "Admin") -> list[dict[str, Any]]:
    """The exceptions screen's rows (the route answers `{"as_of", "kinds", "rows"}`)."""
    resp = client.get("/api/exceptions", headers=person(world, role))
    if resp.status_code != 200:
        return []
    body = resp.json()
    if isinstance(body, dict):
        return list(body.get("rows") or [])
    return list(body or [])


def approver_person(world: Any, role: str) -> str | None:
    """The person a chain role names: the `approver_role` row (a designation or a code), else the org's own role."""
    for row in all_rows(world, "select role, source, value from approver_role where role = :r", r=role):
        source, value = str(row[1] or ""), str(row[2] or "")
        if source == "designation" and value:
            found = all_rows(world, "select code from org_user where designation = :v order by code limit 1", v=value)
            if found:
                return str(found[0][0])
        elif value:
            return value
    found = all_rows(
        world, "select user_code from org_user_role where role = :r order by user_code limit 1", r=role
    )
    return str(found[0][0]) if found else None


# ---- a live order to receive against ----------------------------------------------------------


def plant_order(
    world: Any,
    *,
    supplier_code: str,
    lines: list[dict[str, Any]],
    no: str | None = None,
    status: str = "sent",
    location: str | None = None,
    terms: str | None = None,
    request_no: str | None = None,
    dataset: Any = None,
) -> str:
    """A sent order with the given lines, built from a dataset order of the same supplier as its template.

    `lines` items: {item, qty, price, rate, uom?, description?}. The amounts are this oracle's own (exact fractions).
    """
    db = world.db
    sup = supplier(supplier_code, dataset)
    template = next(p for p in history("po", dataset) if p["supplier_code"] == supplier_code)
    loc = location or template["ship_to_location"]
    buyer_gstin = default_gstin(dataset)
    for row in master("location", dataset):
        if row["code"] == loc and row.get("gstin"):
            buyer_gstin = row["gstin"]
    intra = sup["state_code"] == buyer_gstin[:2]
    sums = {"taxable": D(0), "cgst": D(0), "sgst": D(0), "igst": D(0)}
    for ln in lines:
        amounts = line_amounts(ln["qty"], ln["price"], ln["rate"], intra)
        for key in sums:
            sums[key] += amounts[key]
    total = sums["taxable"] + sums["cgst"] + sums["sgst"] + sums["igst"]
    po_no = no or "EV-" + uuid.uuid4().hex[:8].upper()
    at = datetime.combine(lib.TODAY, dtime(9), IST)
    insert(
        db,
        "po",
        template,
        {
            "no": po_no,
            "po_type": "standard",
            "supplier_code": supplier_code,
            "supplier_gstin": sup["gstin"] or template["supplier_gstin"],
            "buyer_gstin": buyer_gstin,
            "ship_to_location": loc,
            "buyer": "U03",
            "request_no": request_no or template.get("request_no"),
            "payment_terms_code": terms or sup["payment_terms_code"] or template["payment_terms_code"],
            "created_at": at,
            "approved_at": at,
            "sent_at": at,
            "version": 1,
            "approval_round": 1,
            "taxable": sums["taxable"],
            "cgst": sums["cgst"],
            "sgst": sums["sgst"],
            "igst": sums["igst"],
            "total": total,
            "status": status,
            "hold_reason": None,
            "hold_proposal_id": None,
        },
    )
    for n, ln in enumerate(lines, start=1):
        amounts = line_amounts(ln["qty"], ln["price"], ln["rate"], intra)
        insert(
            db,
            "po_line",
            {
                "po_no": po_no,
                "line_no": n,
                "request_no": request_no or po_no,
                "request_line_no": n,
                "item_code": ln["item"],
                "description": ln.get("description") or item(ln["item"], dataset)["name"],
                "qty": D(ln["qty"]),
                "uom": ln.get("uom") or item(ln["item"], dataset)["base_uom"],
                "base_qty": D(ln["qty"]),
                "unit_price": D(ln["price"]),
                "est_price": D(ln["price"]),
                "gst_rate": D(ln["rate"]),
                "taxable": amounts["taxable"],
                "cgst": amounts["cgst"],
                "sgst": amounts["sgst"],
                "igst": amounts["igst"],
                "received_qty": 0,
                "invoiced_qty": 0,
                "source": "award",
                "status": "open",
            },
        )
    db.commit()
    return po_no


def receive(
    client: Any,
    world: Any,
    po_no: str,
    lines: list[dict[str, Any]],
    *,
    role: str = "Store",
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> Any:
    body: dict[str, Any] = {"lines": []}
    for ln in lines:
        row: dict[str, Any] = {"line_no": ln["line"], "qty_received": str(ln["qty"])}
        if ln.get("rejected"):
            row["qty_rejected"] = str(ln["rejected"])
            row["reject_reason"] = ln.get("reason") or "Damaged in transit"
        if ln.get("refused"):  # delivered above the tolerance and left on the dock, with its reason
            row["qty_refused"] = str(ln["refused"])
            row["refused_reason"] = ln.get("refused_reason") or "Above the order and its tolerance"
        if ln.get("rejected_serials"):
            row["rejected_serials"] = list(ln["rejected_serials"])
        if ln.get("serials"):
            row["serials"] = list(ln["serials"])
        body["lines"].append(row)
    body.update(extra)
    return client.post(
        f"/api/purchase-orders/{po_no}/receive", json=body, headers=headers or person(world, role)
    )


def inspect(
    client: Any,
    world: Any,
    gr_no: str,
    lines: list[dict[str, Any]],
    *,
    role: str = "Quality",
    headers: dict[str, str] | None = None,
) -> Any:
    body: dict[str, Any] = {"lines": []}
    for ln in lines:
        row: dict[str, Any] = {"line_no": ln["line"], "qty_accepted": str(ln["qty"])}
        if ln.get("rejected"):
            row["qty_rejected"] = str(ln["rejected"])
            row["reason"] = ln.get("reason") or "Out of specification"
        if ln.get("refused"):  # delivered above the tolerance and left on the dock, with its reason
            row["qty_refused"] = str(ln["refused"])
            row["refused_reason"] = ln.get("refused_reason") or "Above the order and its tolerance"
        if ln.get("rejected_serials"):
            row["rejected_serials"] = list(ln["rejected_serials"])
        body["lines"].append(row)
    return client.post(
        f"/api/receipts/{gr_no}/inspect", json=body, headers=headers or person(world, role)
    )


def enter_invoice(
    client: Any,
    world: Any,
    *,
    supplier_code: str,
    number: str,
    on: str | date,
    lines: list[dict[str, Any]],
    type_: str = "invoice",
    role: str = "AP",
    supplier_gstin: str | None = None,
    buyer_gstin: str | None = None,
    **extra: Any,
) -> Any:
    """Enter an invoice through the public route.

    The route takes the document's two fields as `number` and `date`; an e-invoice supplier's invoice must carry an IRN
    (block 10 §10.7.1), so one is made from the number and the date when the supplier is registered for e-invoicing.
    """
    supplier_row = supplier(supplier_code)
    gstin = supplier_gstin or supplier_row["gstin"]
    body: dict[str, Any] = {
        "supplier_code": supplier_code,
        "number": number,
        "date": str(on),
        "type": type_,
        "supplier_gstin": gstin,
        "buyer_gstin": buyer_gstin or default_gstin(),
        "lines": [
            {k: (str(v) if not isinstance(v, (list, dict, bool)) else v) for k, v in ln.items()}
            for ln in lines
        ],
    }
    if type_ == "invoice" and supplier_row.get("e_invoice_applicable") == "true" and "irn" not in extra:
        from p2p.invoices import einvoice

        body["irn"] = einvoice.irn_of(gstin, day(on), "INV", number)
    body.update(extra)
    return client.post("/api/invoices", json=body, headers=person(world, role))


def irn_for(supplier_code: str, number: str, on: str | date, type_: str = "INV") -> str | None:
    """The IRN a document of an e-invoice supplier must carry (block 10 §10.7.1); None for the others."""
    row = supplier(supplier_code)
    if row.get("e_invoice_applicable") != "true":
        return None
    from p2p.invoices import einvoice

    return str(einvoice.irn_of(row["gstin"], day(on), type_, number))


def post_statement(client: Any, world: Any, lines: list[dict[str, Any]], *, role: str = "Finance") -> Any:
    """Import a bank statement the way the route takes it: the CSV text in `csv`, columns as the bank writes them."""
    header = "account,value date,amount,utr,reference,narration,matched_payment_no"
    rows_ = [header]
    for ln in lines:
        rows_.append(
            ",".join(
                str(ln.get(k, ""))
                for k in ("account", "value_date", "amount", "utr", "reference", "narration", "matched_payment_no")
            )
        )
    return client.post(
        "/api/payment-runs/statement", json={"csv": "\n".join(rows_) + "\n"}, headers=person(world, role)
    )


def approve_proposal(client: Any, world: Any, proposal_id: int, *, as_code: str | None = None,
                     as_role: str = "Approver") -> Any:
    headers = org_login(world, as_code) if as_code else person(world, as_role)
    return client.post(f"/api/admin/proposals/{proposal_id}/approve", json={}, headers=headers)


def reject_proposal(client: Any, world: Any, proposal_id: int, reason: str, *,
                    as_code: str | None = None, as_role: str = "Approver") -> Any:
    headers = org_login(world, as_code) if as_code else person(world, as_role)
    return client.post(f"/api/admin/proposals/{proposal_id}/reject", json={"reason": reason}, headers=headers)


# ---- dates ------------------------------------------------------------------------------------


def at(value: date) -> None:
    """Pin the business date for this eval (the evals are written around the specs' scenario dates)."""
    from p2p.formulas.calendar import pin_today

    pin_today(value)


def day(value: str | date) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def working_day_before(value: date, holidays: set[date], week: int = 5) -> date:
    """The last working day on or before `value` for a Mon-Fri payment calendar with the given holidays."""
    found = value
    for _ in range(14):
        if found.weekday() < week and found not in holidays:
            return found
        found -= timedelta(days=1)
    return found


def accept_open_checks(out: Any, client: Any, world: Any, period: str) -> bool:
    """The close rule (owner 11 Dec, rule A): a month closes only when every close check is done or accepted by Finance
    with a written reason. Asserts that a close with a check still open is refused (409), then Finance accepts each open
    check with a reason. False when the preview or an acceptance fails (each is a finding)."""
    finance = person(world, "Finance")
    preview = client.get(f"/api/close/periods/{period}", headers=finance)
    if preview.status_code != 200:
        out.find("high", f"the close preview of {period} answered {preview.status_code} {preview.text[:160]}")
        return False
    left = [c for c in preview.json().get("checks") or [] if c.get("status") == "open"]
    out.metrics[f"close checks open before {period} closes"] = [c.get("key") for c in left]
    if left:
        early = client.post(f"/api/close/periods/{period}/close", json={"reason": "checks still open"}, headers=finance)
        if early.status_code != 409:
            out.find("high", f"closing {period} with {len(left)} check(s) open answered {early.status_code}, not 409")
    for check in left:
        got = client.post(
            f"/api/close/periods/{period}/checks/{check['key']}/accept",
            json={"reason": f"Accepted for the eval: {check.get('label') or check['key']}"}, headers=finance,
        )
        if got.status_code != 200:
            out.find("high", f"Finance could not accept the open check {check['key']}: {got.status_code} {got.text[:160]}")
            return False
    return True
