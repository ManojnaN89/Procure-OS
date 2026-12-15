"""E83: setup to live, end to end (task 7.7; Base WP-7 "a company goes Setup to Live; imports refused after go-live"),
written from the block 0d spec only.

For each demo profile (Apex Pumps, then Brightwave) a fresh company is made in setup and taken through the whole path
as the platform team and the company's own people would: readiness in setup; a short test flow (a request approved and
ordered on a contract price, received and invoiced); `p2p.cli company cutover` (the test documents only in the archive);
the cutover import of `cutover/` (for Apex with one goods supplier's purchases this year raised to Rs 50,00,000.00 in
`supplier_ytd.csv`, so the tax at source threshold is already behind it); the stock history import; go-live by one
administrator, applied at once (first refused while a legacy control change waits: 422 with the blocker); then the first live flow: a request
approved, ordered, received, invoiced and matched, and a payment run that takes the cutover invoices, approved by the
person the `payment_run` rule names (never the proposer). Tax at source on each cutover invoice in the run follows an
oracle written from the plan's numbers (section 194Q: 0.1% of what goes above Rs 50,00,000 in the financial year,
counting the old system's purchases this year), stock history imports are refused after go-live, and a plain demo reset
of both profiles still works and ends live with one `setup -> live` move by the system.

Mutation: the year to date ignored (an oracle that starts the supplier from zero
gives no tax on the planted supplier, which the platform must not match).
"""

from decimal import Decimal
from pathlib import Path
from typing import Any

import block1
import env
import lib
from block0d import (
    LOCK_STOCK_HISTORY,
    Company,
    D,
    check_of,
    copy_folder,
    csv_rows,
    failed,
    has_no,
    header_of,
    master,
    money,
    moves,
    tenant_database,
    test_flow,
    write_csv,
)
from block1 import Checker, js
from lib import Outcome
from sqlalchemy import text

ID = "E83"
TITLE = "A company goes from setup to live and pays its cutover invoices in the first live payment run"
REQUIREMENT = (
    "Task 7.7 (evals: Setup to Live), Base WP-7 (a company goes Setup to Live; imports refused after go-live), D-04, "
    "D-05, D-22 (go-live by two administrators), OP-12 (year-to-date purchases for tax at source), plan acceptance gate 9 "
    "(the pilot client rehearses cutover)"
)
THRESHOLD = Decimal("5000000.00")  # section 194Q: Rs 50 lakh per supplier per financial year
RATE = Decimal("0.001")  # 0.1%
FY = "2026-27"


def run(ctx: lib.Ctx) -> Outcome:
    env.forget_tenants("e83")
    block1.DEMO_AUTOPILOT = False  # written for the person-confirmed flow: the Autopilot of the demo company is off
    try:
        return _run(ctx)
    finally:
        block1.DEMO_AUTOPILOT = True
        env.forget_tenants("e83")


def _run(ctx: lib.Ctx) -> Outcome:
    out = Outcome(True)
    check = Checker(out)
    lib.capture_mail()
    for profile in ("apex", "brightwave"):
        co = Company.make(f"e83{profile[0]}", profile, state="setup")
        try:
            out.metrics[profile] = _walk(co, check, out)
        finally:
            co.drop()
    for profile in ("apex", "brightwave"):  # a plain demo reset still works and ends live
        co = Company.make("e83d", profile, state=None)
        hist = moves(co.slug)
        check(co.state() == "live", f"demo reset {profile} ends {co.state()}, not live")
        check([(m["from_state"], m["to_state"], m["by_kind"]) for m in hist] == [("setup", "live", "system")],
              f"demo reset {profile}: moves {[(m['from_state'], m['to_state'], m['by_kind']) for m in hist]}")  # fmt: skip
        co.drop()
    out.metrics["checks"] = f"{check.done - len(check.failed)} of {check.done} passed"
    return out


def _walk(co: Company, check: Checker, out: Outcome) -> dict[str, Any]:  # noqa: C901 - the whole path, step by step
    name = co.profile
    seen: dict[str, Any] = {}
    check(co.state() == "setup", f"{name}: a new company is in {co.state()}")
    ready = co.readiness("setup")
    check(ready.get("ready") is True, f"{name}: setup readiness blockers {sorted(failed(ready))}")

    wrong: list[str] = []
    setup_docs = test_flow(co, "setup", wrong)
    for w in wrong:
        out.find("medium", f"{name}: {w}")
    code, said = co.cutover()
    check(
        code == 0 and co.state() == "cutover", f"{name}: company cutover exit {code}, state {co.state()}: {said[-200:]}"
    )
    if co.state() != "cutover":
        return seen
    live_db = tenant_database(co.slug)
    archive = next((r["database_name"] for r in _archives(co)), "")
    for kind, no in setup_docs.items():
        table = {"request": "request", "po": "po", "receipt": "goods_receipt", "invoice": "invoice"}[kind]
        check(
            not has_no(live_db, table, no),
            f"{name}: the setup {kind} {no} is in live",
        )
        if archive:
            check(
                has_no(archive, table, no),
                f"{name}: the setup {kind} {no} is not in the archive",
            )

    # the cutover files, with the planted year to date
    folder, planted = _plant_ytd(co)
    seen["planted year to date"] = planted
    code, said = co.cutover_import(folder, "finance")
    check(code == 0, f"{name}: the cutover import exit {code}: {said[-300:]}")
    check(
        check_of(co.readiness("cutover"), "cutover_import").get("ok") is True,
        f"{name}: readiness cutover_import after the import",
    )
    code, said = co.cli("import", "stock", co.slug, str(co.dataset))
    check(code == 0, f"{name}: the stock history import in cutover exit {code}: {said[-200:]}")

    # go-live: refused while a control change waits (a legacy maker-checker row, planted: since D60 no new one is made),
    # then for real, by one administrator at once (the go-live is applied, not proposed)
    waiting = _plant_waiting_change(co)
    blocked = co.go_live()
    check(blocked.status_code == 422 and "pending_changes" in (js(blocked).get("blockers") or []),
          f"{name}: go-live with a waiting control change: {blocked.status_code} {blocked.text[:200]}")  # fmt: skip
    seen["mutation: go-live with a readiness blocker"] = "not applied (a go-live applies at once and cannot be undone)"
    with lib.owner_session(co.slug) as owned:
        owned.execute(text("update proposal set status = 'rejected' where id = :i"), {"i": waiting})
        owned.commit()
    asked = co.go_live()
    check(asked.status_code == 200 and js(asked).get("state") == "live",
          f"{name}: go-live once ready: {asked.status_code} {asked.text[:200]}")  # fmt: skip
    check(co.state() == "live", f"{name}: the company is {co.state()} after the go-live")
    if co.state() != "live":
        return seen

    # the first live flow and the first payment run
    wrong = []
    live_docs = test_flow(co, "live", wrong)
    for w in wrong:
        out.find("medium", f"{name}: first live flow: {w}")
    check(
        str(live_docs.get("request", "")).endswith("00001"),
        f"{name}: the first live request is {live_docs.get('request')}",
    )
    invoice = co.q("select status from invoice where no = :n", n=live_docs.get("invoice", ""))
    check(bool(invoice) and invoice[0]["status"] == "approved", f"{name}: the first live invoice is {invoice}")
    _payment_run(co, check, out, seen, planted)

    code, said = co.cli("import", "stock", co.slug, str(co.dataset))
    check(
        code == 2 and LOCK_STOCK_HISTORY in said, f"{name}: the stock import after go-live: exit {code}: {said[-200:]}"
    )
    seen["first live documents"] = live_docs
    return seen


def _plant_waiting_change(co: Company) -> int:
    """A control change left waiting by the retired maker-checker route (D-22): the readiness check still stops a go-live
    on one. The product no longer makes them, so the row is written as the company's owner."""
    from p2p.platform import setting_changes

    with lib.owner_session(co.slug) as owned:
        pid = owned.execute(
            text(
                "insert into proposal (action, summary, payload, proposed_by_type, proposed_by_id, risk, "
                "required_permission) values (:a, 'E83: a change waiting', cast(:p as jsonb), 'user', '1', 'medium', "
                "'admin.settings') returning id"
            ),
            {"a": setting_changes.ACTION, "p": '{"area": "policy", "key": "combine_window_days"}'},
        ).scalar_one()
        owned.commit()
    return int(pid)


def _archives(co: Company) -> list[dict[str, Any]]:
    from block0d import control

    return control("select a.* from tenant_archive a join tenant t on t.id = a.tenant_id where t.slug = :s", s=co.slug)


def _goods_suppliers(co: Company) -> set[str]:
    return {s["code"] for s in master(co.dataset, "supplier") if s.get("tds_section_default") == "194Q"}


def _plant_ytd(co: Company) -> tuple[Path, dict[str, Any]]:
    """For Apex: the goods supplier with the most open approved invoices gets Rs 50,00,000.00 bought this year in the
    old system. Brightwave's files are used as they are."""
    if co.profile != "apex":
        return co.dataset / "cutover", {}
    folder = copy_folder(co.dataset / "cutover", "e83_")
    invoices = [
        i for i in csv_rows(folder / "invoice.csv") if i.get("status") == "approved" and D(i.get("paid_amount")) <= 0
    ]
    advanced = {a["po_no"] for a in csv_rows(folder / "advance.csv")}
    lines = csv_rows(folder / "invoice_line.csv")
    on_advance = {ln["invoice_no"] for ln in lines if ln["po_no"] in advanced}
    goods = _goods_suppliers(co)
    by_supplier: dict[str, Decimal] = {}
    for i in invoices:
        if i["supplier_code"] in goods and i["no"] not in on_advance:
            by_supplier[i["supplier_code"]] = by_supplier.get(i["supplier_code"], Decimal(0)) + D(i["taxable"])
    if not by_supplier:
        return folder, {}
    chosen = max(sorted(by_supplier), key=lambda s: by_supplier[s])
    path = folder / "supplier_ytd.csv"
    ytd = [r for r in csv_rows(path) if r["supplier_code"] != chosen]
    ytd.append({"supplier_code": chosen, "fy": FY, "taxable": f"{THRESHOLD:.2f}"})
    write_csv(path, ytd, header_of(path) or ["supplier_code", "fy", "taxable"])
    return folder, {"supplier": chosen, "ytd": str(THRESHOLD), "open taxable": str(by_supplier[chosen])}


def tds_oracle(ytd: Decimal, taxable: Decimal, before: Decimal = Decimal(0)) -> Decimal:
    """Section 194Q on one invoice: 0.1% of what goes above Rs 50 lakh, counting what was bought before in the year."""
    cum = ytd + before
    over = max(Decimal(0), cum + taxable - max(THRESHOLD, cum))
    return money(over * RATE)


def _payment_run(co: Company, check: Checker, out: Outcome, seen: dict[str, Any], planted: dict[str, Any]) -> None:  # noqa: C901
    name = co.profile
    cut = {i["no"] for i in csv_rows((co.dataset / "cutover") / "invoice.csv")}
    finance = "finance"
    # block 12: tax at source is proposed per line and section and a run holds an invoice until the tax owner confirms it
    from p2p.invoices import tds

    waiting = [int(x["id"]) for x in co.q("select id from tds_entry where status = 'proposed'")]
    if waiting:
        tds.confirm(co.db, waiting, co.uid(finance))
        co.db.commit()
    r = co.call(finance, "POST", "/api/payment-runs", {"run_date": lib.TODAY.isoformat(), "window_days": 60})
    body = js(r)
    run_no = body.get("run") or body.get("no") or body.get("id")
    check(r.status_code == 200 and bool(run_no), f"{name}: the payment run: {r.status_code} {r.text[:200]}")
    if not run_no:
        return
    paid = co.q(
        "select a.invoice_no, p.supplier_code from payment_allocation a join payment p on p.no = a.payment_no where p.run_no = :r",
        r=run_no,
    )
    in_run = {x["invoice_no"] for x in paid}
    check(bool(in_run & cut), f"{name}: the first live run takes no cutover invoice ({len(in_run)} invoices)")
    seen["first run: cutover invoices"] = len(in_run & cut)

    # who approves: the person the payment_run rule names, never the proposer
    rule = next(r_ for r_ in master(co.dataset, "approval_rule") if r_["document"] == "payment_run")
    role = rule["approver_chain"].lstrip("+").split(">")[0]
    src = co.q("select source, value from approver_role where role = :r", r=role)
    designation = src[0]["value"] if src and src[0]["source"] == "designation" else None
    approver = co.by_designation(designation) if designation else None
    step = co.q("select approver from payment_run_approval where run_no = :r and approved_by is null order by step limit 1",
                r=run_no)  # fmt: skip
    if step:  # the person the run's own first step names
        approver = co.login_of(step[0]["approver"])
    # a run is decided on its page (block 12), step by step by the people its rule names; the eval has no mailbox, so the
    # code limit is raised for the decision
    check(bool(approver), f"{name}: nobody holds the designation {designation} the payment run rule names")
    if approver:
        co.db.execute(
            text(
                "insert into org_setting (key, value, description) values ('payment_run_otp_above', '999999999.00', 'eval: no mailbox') "
                "on conflict (key) do update set value = '999999999.00'"
            )
        )
        co.db.commit()
        try:
            refused = co.call(finance, "POST", f"/api/payment-runs/{run_no}/approve", {})
            check(refused.status_code >= 400, f"{name}: the proposer approved the payment run")
            for _ in range(4):  # every step of the run by the person the rule names (a company may have two)
                step = co.q("select approver from payment_run_approval where run_no = :r and approved_by is null "
                            "order by step limit 1", r=run_no)  # fmt: skip
                if not step:
                    break
                approver = co.login_of(step[0]["approver"])
                done = co.call(approver, "POST", f"/api/payment-runs/{run_no}/approve",
                               {"code": lib.run_code(co.db, run_no, co.uid(approver))})  # fmt: skip
                check(
                    done.status_code == 200,
                    f"{name}: {approver} could not approve the run: {done.status_code} {done.text[:200]}",
                )
        finally:
            co.db.execute(text("update org_setting set value = '0.00' where key = 'payment_run_otp_above'"))
            co.db.commit()
        row = co.q("select approved_by, proposed_by from payment_run where no = :r", r=run_no)
        check(bool(row) and str(row[0]["approved_by"]) in (str(co.uid(approver)), co.people[approver]["code"]),
              f"{name}: the run was approved by {row[0]['approved_by'] if row else '-'}, not {approver}")  # fmt: skip

    # tax at source on the cutover invoices of the run
    ytd = {
        r_["supplier_code"]: D(r_["taxable"])
        for r_ in co.q("select supplier_code, taxable from cutover_supplier_ytd where fy = :f", f=FY)
    }
    applies = (
        next((s["value"] for s in master(co.dataset, "setting") if s["key"] == "tds_applicable_on_goods"), "false")
        == "true"
    )
    goods = _goods_suppliers(co)
    invs = {
        i["no"]: i
        for i in co.q(
            "select no, supplier_code, taxable, advance_taxable_used, tds_amount from invoice where no = any(:n)",
            n=list(in_run & cut),
        )
    }
    per_supplier: dict[str, Decimal] = {}
    for i in invs.values():
        per_supplier[i["supplier_code"]] = (
            per_supplier.get(i["supplier_code"], Decimal(0)) + D(i["taxable"]) - D(i.get("advance_taxable_used"))
        )
    checked, skipped, wrong_rule_differs = 0, 0, False
    for no, i in sorted(invs.items()):
        s = i["supplier_code"]
        base = D(i["taxable"]) - D(i.get("advance_taxable_used"))
        start = ytd.get(s, Decimal(0))
        if not applies or s not in goods:
            want: Decimal | None = Decimal(0) if not applies else None
        elif start >= THRESHOLD:
            want = tds_oracle(start, base)
        elif start + per_supplier[s] <= THRESHOLD:
            want = Decimal(0)
        else:
            want = None  # crosses the threshold inside the run: the order of booking decides; not judged
        if want is None:
            skipped += 1
            continue
        checked += 1
        check(
            abs(D(i["tds_amount"]) - want) <= Decimal("1.00"),
            f"{name}: tax at source on {no} ({s}) is {i['tds_amount']}, the oracle {want}",
        )
        if s == planted.get("supplier"):
            wrong_rule_differs = wrong_rule_differs or tds_oracle(Decimal(0), base) != want
    seen["tax at source: invoices judged / not judged"] = f"{checked} / {skipped}"
    if planted:
        got = [i for i in invs.values() if i["supplier_code"] == planted["supplier"]]
        check(bool(got) and all(D(i["tds_amount"]) > 0 for i in got),
              f"{name}: the supplier past the threshold in the old system pays no tax at source: {[(i['no'], i['tds_amount']) for i in got]}")  # fmt: skip
        m2 = "caught" if (got and wrong_rule_differs and all(D(i["tds_amount"]) > 0 for i in got)) else "NOT caught"
        seen["mutation: year to date ignored"] = m2
        if m2 != "caught":
            out.find("high", f"{name}: mutation 'year to date ignored' is not told apart by the run")
