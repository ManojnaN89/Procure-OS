"""Command line for platform administration.

python -m p2p.cli control migrate
python -m p2p.cli tenant create <slug> [--name "Display name"]
python -m p2p.cli tenant migrate-all
python -m p2p.cli user create <tenant> <email> --name NAME --role Admin
        asks for the password; for scripts set P2P_NEW_PASSWORD instead
python -m p2p.cli import masters <tenant> <dataset folder> [--dry-run]
        reads the master data of a dataset into a company and reports every row it left out and why
python -m p2p.cli import stock <tenant> <dataset folder> [--dry-run]
        reads the stock movement history of a dataset (after the masters are in)
python -m p2p.cli import demand <tenant> <dataset folder or file> [--dry-run] [--kind KIND]
        reads the ERP's demand (production orders and their materials, MRP results, sales orders, demand plan,
        joiner kits and the joiner plan);
        rows loaded before are skipped; a changed or cancelled row is applied (requests cut, stock released, cases for
        the buyer or the store) and listed with what it did
python -m p2p.cli material make <tenant>
        makes material requests for imported production orders that have none (the import does this by itself)
python -m p2p.cli material check <tenant> [--no-submit] [--schedule]
        the store check: works out what free stock covers for open material requests, earliest need-by first, and
        proposes a check for the storekeeper to confirm (nothing is set aside or bought until then); prints what is
        short and the cases; --schedule queues the daily 05:30 run
python -m p2p.cli material explain <tenant> <MR-no>
        the planning capability explains the request's short and at-risk lines (only when switched on)
python -m p2p.cli replenish <tenant> [--dry-run] [--no-submit] [--schedule]
        creates purchase requests for stock at its reorder point and sends them for approval; --schedule queues the daily morning run
python -m p2p.cli source <tenant> [--request NO] [--no-send]
        decides how approved requests are bought (contract or quotation request) and sends the quotation requests
python -m p2p.cli remind <tenant> [--dry-run] [--schedule]
        reminds suppliers who have not answered a quotation request; --schedule queues the daily morning run
python -m p2p.cli order <tenant> [--request NO]
        makes purchase orders from the lines that are ready (contract prices and awarded quotations) and sends them for approval
python -m p2p.cli payment-run <tenant> --propose [--on DATE]
        checks the automatic payment run for the date and prepares it for Finance review
python -m p2p.cli confirm-services <tenant> [--dry-run]
        at the end of a period: emails each person who asked for a service still to confirm, one signed link per service
python -m p2p.cli demo reset apex|brightwave|veridian [--dataset DIR]
        drops and makes again a demo company from its profile in datagen/catalog (master data, stock history and the
        ERP's production orders, each with its material request);
        the logins go to .dev-credentials
python -m p2p.cli demo populate [apex|veridian] [--reset]
        fills the demo company with cases at every stage of the flow (needs a company with no requests, or --reset);
        veridian uses its own case set (the ERP plan to the bank, and work left open for each role) and needs a
        company reset with `demo reset veridian --mrp` (`--reset` does that)
python -m p2p.cli demo settle veridian
        settles the filed payment runs whose day has come from a synthetic bank statement (a run built on a weekend
        is dated the next working day and waits for it)
python -m p2p.cli demo reset apex --mrp
        the ERP-to-MRP demo: builds the company from the simulated ERP (items, BOMs, stock, open orders, production
        plan) and leaves it ready for Run MRP, with no file upload in the path
python -m p2p.cli demo reset apex --state setup
        the same, left in setup (test data, archived at cutover) for a go-live rehearsal; a plain reset ends live
python -m p2p.cli company state <slug> [setup --reason R --operator N]
        the company's state and its history; or a company in cutover goes back to setup
python -m p2p.cli company readiness <slug> [--group all|setup|cutover] [--json]
        the readiness checks (exit 1 when a blocker fails)
python -m p2p.cli company cutover <slug> --reason R --operator N [--dry-run]
        setup to cutover: the setup database is kept as an archive and a clean one made with the configuration
python -m p2p.cli company cutover-import <slug> <folder> --as EMAIL [--dry-run]
        loads the open documents of the old system (cutover only); exit 1 when rows are left out or control fails
python -m p2p.cli company suspend <slug> --kind commercial|security --reason R --operator N
python -m p2p.cli company resume <slug> --reason R --operator N
python -m p2p.cli company archives <slug>
python -m p2p.cli user repair <tenant>
        finishes logins a user creation left half made (DF-36)
python -m p2p.cli budget periods <tenant> [--fy 2026-27]
        the months of a financial year: open, locked (by whom, when) or not ended
python -m p2p.cli budget lock <tenant> <YYYY-MM> --as <person code> --reason TEXT
        locks an ended month (every earlier month of its year first); the person holds budget.manage
python -m p2p.cli budget close-year <tenant> <FY> --as <person code> [--note TEXT]
        the year end (from 1 April): locks the year's months and keeps the open commitments carried into the next year
python -m p2p.cli forward-buy <tenant> [--item CODE] [--location LOC] [--dry-run]
        works out forward-buy recommendations for items with a live request (one item, or every item); --dry-run writes
        nothing and prints what the engine finds
python -m p2p.cli erp connect <tenant> --kind sftp --folder DIR
python -m p2p.cli erp connect <tenant> --kind api --config config.json
python -m p2p.cli erp connect <tenant> --kind simulated --dataset DIR
        points the company's one ERP connection at a folder the client's export is dropped in, at their API (the
        config names the token's setting; the token itself is never in the row), or back at the simulated dataset;
        a folder or API connection gets its 05:00 daily run queued
python -m p2p.cli erp schedule <tenant>
        queues the daily sync of every folder-drop and API connection (one job per connection)
python -m p2p.cli erp sync <tenant> [--entity NAME]
        pulls the ERP now, as the system, with the same run log and Retry as the screen's Sync now
python -m p2p.cli worker      runs the job worker (timers, escalations, email, mailbox polling) until stopped
"""

import argparse
import getpass
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_inr
from p2p.formulas.words import count
from p2p.platform import company_cli, db_logins, routing, tenants, users, worker
from p2p.platform.company_state import StateError


def _budget(args: argparse.Namespace) -> int:
    """The budget commands: the same services and audit rows as the budgets panel."""
    from sqlalchemy.orm import Session

    from p2p.approvals import budget_periods
    from p2p.formulas.fy import financial_year
    from p2p.platform import notifications, permissions

    today = business_today()
    with Session(routing.engine_for(args.tenant)) as db:
        try:
            if args.cmd == "periods":
                got = budget_periods.periods(db, args.fy or financial_year(today), today)
                for p in got["periods"]:
                    by = f" by {p['locked_by']} on {p['locked_at'][:10]}: {p['reason']}" if p["locked_by"] else ""
                    print(f"  {p['period']}  {p['status']}{by}")
                print(f"FY {got['fy']}: {'closed' if got['year_closed'] else 'not closed'}")
                return 0
            user_id = notifications.login_of(db, args.tenant, args.person)
            if user_id is None or not permissions.can_anywhere(db, user_id, "budget.manage"):
                print(f"{args.person} has no login that may manage budgets (budget.manage)")
                return 1
            if args.cmd == "lock":
                done = budget_periods.lock(db, args.period, user_id, args.reason, today)
                print(f"{done['period']} locked by {done['locked_by']}")
                return 0
            closed = budget_periods.close_year(db, args.fy, user_id, args.note, today)
        except budget_periods.PeriodError as exc:
            print(f"not done: {exc}")
            return 1
    print(f"FY {closed['fy']} closed; locked {', '.join(closed['locked']) or 'nothing more'}")
    for c in closed["carried"]:
        print(f"  carried {c['gl_code']} {c['cost_centre_code'] or '-'} {c['location_code'] or '-'}: "
              f"requests {c['held_by_requests']}, orders {c['held_by_orders']}")  # fmt: skip
    print(f"carried in all {format_inr(closed['carried_total'])}")
    return 0


def _close(args: argparse.Namespace) -> int:
    """The month-end close: preview, then close as the Finance login given by --as (R7, gate 9)."""
    from sqlalchemy.orm import Session

    from p2p.invoices import period_close
    from p2p.platform import permissions

    with Session(routing.engine_for(args.tenant)) as db:
        user_id = users.user_id_by_email(args.tenant, args.as_) or notifications_login(db, args.tenant, args.as_)
        if user_id is None or not permissions.can_anywhere(db, user_id, "budget.manage"):
            print(f"{args.as_} has no login that may close a month (budget.manage)")
            return 1
        try:
            seen = period_close.preview(db, args.period)
            for line in seen["blocking"]:
                print(f"blocked: {line}")
            for warn in seen["warnings"]:
                print(f"warning: {warn['words']}")
            if seen["blocking"]:
                return 1
            if args.dry_run:
                print(f"{args.period} can close; nothing written")
                return 0
            done = period_close.close(db, args.period, user_id, args.reason or "month-end close")
        except period_close.PeriodCloseError as exc:
            print(f"not done: {exc}")
            return 1
    print(f"{done['period']} closed by {done['locked_by']}; received not invoiced {format_inr(done['grni_total'])}")
    print(f"export: {done['export']['vouchers']} vouchers, debit {format_inr(done['export']['debit'])}")
    return 0


def notifications_login(db: object, tenant: str, person: str) -> int | None:
    from p2p.platform import notifications

    return notifications.login_of(db, tenant, person)  # type: ignore[arg-type]


def _forward_buy(args: argparse.Namespace) -> int:
    """Forward-buy recommendations for one item or every item with a live request."""
    from sqlalchemy.orm import Session

    from p2p.requests import forward_buy

    with Session(routing.engine_for(args.tenant)) as db:
        results = forward_buy.run(
            db, args.tenant, business_today(), item=args.item, location=args.location, dry_run=args.dry_run
        )
    for r in results:
        what = f"recommend {r.qty} {r.uom} more, net saving {format_inr(r.net_saving)}" if r.recommended else r.reason
        print(f"  {r.item_code}@{r.location_code}: {what}" + (f" ({r.outcome})" if r.outcome else ""))
    print(f"{count(len(results), 'item')} evaluated")
    return 0


def _erp(args: argparse.Namespace) -> int:
    """The ERP connection: point it at a folder drop or an API, sync it now, or queue its morning run."""
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from p2p.erp import jobs, sync
    from p2p.erp.sync import ErpError
    from p2p.platform.sod import Actor

    with Session(routing.engine_for(args.tenant)) as db:
        try:
            if args.cmd == "connect":
                config: dict[str, Any] = {}
                if args.config:
                    source = Path(args.config)
                    text_ = source.read_text(encoding="utf-8") if source.is_file() else args.config
                    config = json.loads(text_)
                if args.folder:
                    config["folder"] = args.folder
                if args.dataset:
                    config["dataset"] = args.dataset
                made = sync.set_connection(
                    db, Actor("service", "cli"), tenant=args.tenant, kind=args.kind,
                    name=args.name, system=args.system, config=config,
                )  # fmt: skip
                kind = db.execute(text("select kind from erp_connection where id = :i"), {"i": made}).scalar()
                print(f"connection {made} is now a {kind} ERP one: {json.dumps(config, default=str)}")
                if kind == "simulated":
                    print("a simulated connection syncs only when someone presses Sync now")
                else:
                    print("its first run is queued for 05:00 India time; it runs when the worker is running")
                return 0
            if args.cmd == "schedule":
                ids = list(db.execute(text("select id from erp_connection order by id")).scalars())
                if not ids:
                    print("no ERP connection yet: make one with `erp connect`")
                    return 1
                for connection_id in ids:
                    queued = jobs.schedule(db, args.tenant, int(connection_id))
                    print(
                        f"connection {connection_id}: "
                        + (
                            f"queued as job {queued}"
                            if queued
                            else "nothing to queue: one already waits, or this is the simulated ERP"
                        )
                    )
                return 0
            got = sync.sync(
                db, Actor("service", "cli"), entities=args.entity, trigger="cli"
            )  # fmt: skip
        except (ErpError, json.JSONDecodeError, OSError) as exc:
            print(f"not done: {exc}")
            return 1
    counts = ", ".join(
        f"{entity} {c['loaded']} loaded, {c['updated']} updated, {c['rejected']} rejected"
        for entity, c in got["counts_by_entity"].items()
    )
    print(f"run {got['run_id']} {got['status']}: {counts}")
    return 0


def _capability(args: argparse.Namespace) -> int:
    """List capability switches, switch one off, or record a synthetic evaluation."""
    from fastapi import HTTPException
    from sqlalchemy.orm import Session

    from p2p.agents import capabilities
    from p2p.platform.sod import Actor, user

    with Session(routing.engine_for(args.tenant)) as db:
        if args.cmd == "list":
            for c in capabilities.listing(db, args.tenant):
                work = ", ".join(f"{k} {v}" for k, v in c["open_work"].items() if v) or "nothing open"
                print(f"{c['code']:<11} {'on ' if c['enabled'] else 'off'}  {c['label']} ({work})")
            return 0
        if args.cmd == "record-eval":
            user_id = users.user_id_by_email(args.tenant, args.as_)
            if user_id is None or user_id not in capabilities.active_people(args.tenant):
                print("An active company administrator is required")
                return 1
            try:
                result = capabilities.record_eval_result(
                    db, user(user_id), args.code, eval_id=args.eval_id, score=args.score, fixture_ref=args.fixture_ref
                )
            except HTTPException as exc:
                print(exc.detail)
                return 1
            except capabilities.AIError as exc:
                print(exc)
                return 1
            db.commit()
            print(f"Recorded evaluation {result['eval_id']} for {args.code} with score {result['score']}")
            return 0
        try:
            done = capabilities.switch_off(db, args.tenant, Actor("service", "cli"), args.code, args.reason)
        except HTTPException as exc:
            print(exc.detail)
            return 1
    print(f"{args.code} is off; handed to people: {capabilities.handed_over_words(done)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="p2p")
    sub = p.add_subparsers(dest="group", required=True)
    control = sub.add_parser("control").add_subparsers(dest="cmd", required=True)
    control.add_parser("migrate")
    tenant = sub.add_parser("tenant").add_subparsers(dest="cmd", required=True)
    create = tenant.add_parser("create")
    create.add_argument("slug")
    create.add_argument("--name")
    tenant.add_parser("migrate-all")
    user = sub.add_parser("user").add_subparsers(dest="cmd", required=True)
    ucreate = user.add_parser("create")
    ucreate.add_argument("tenant")
    ucreate.add_argument("email")
    ucreate.add_argument("--name", required=True)
    ucreate.add_argument("--role", default="Requester", choices=users.ROLES)
    urepair = user.add_parser("repair")
    urepair.add_argument("tenant")
    company_cli.add_parsers(sub)
    imp = sub.add_parser("import").add_subparsers(dest="cmd", required=True)
    for name in ("masters", "stock", "demand", "receipts"):
        one = imp.add_parser(name)
        one.add_argument("tenant")
        one.add_argument("dataset")
        one.add_argument("--dry-run", action="store_true")
        if name == "demand":
            one.add_argument("--kind", help="what the file holds, when its name does not say")
    mat = sub.add_parser("material").add_subparsers(dest="cmd", required=True)
    for name in ("make", "check"):
        one = mat.add_parser(name)
        one.add_argument("tenant")
        if name == "check":
            one.add_argument("--no-submit", action="store_true")
            one.add_argument("--schedule", action="store_true")
    explain = mat.add_parser("explain")
    explain.add_argument("tenant")
    explain.add_argument("mr_no")
    rep = sub.add_parser("replenish")
    rep.add_argument("tenant")
    rep.add_argument("--dry-run", action="store_true")
    rep.add_argument("--schedule", action="store_true")
    rep.add_argument("--no-submit", action="store_true")
    src = sub.add_parser("source")
    src.add_argument("tenant")
    src.add_argument("--request")
    src.add_argument("--no-send", action="store_true")
    rem = sub.add_parser("remind")
    rem.add_argument("tenant")
    rem.add_argument("--dry-run", action="store_true")
    rem.add_argument("--schedule", action="store_true")
    rev = sub.add_parser("review")
    rev.add_argument("tenant")
    rev.add_argument("--dry-run", action="store_true")
    ordr = sub.add_parser("order")
    ordr.add_argument("tenant")
    ordr.add_argument("--request")
    payrun = sub.add_parser("payment-run")
    payrun.add_argument("tenant")
    payrun.add_argument("--propose", action="store_true", required=True)
    payrun.add_argument("--on", type=date.fromisoformat, metavar="DATE")
    again = sub.add_parser("approval-email", help="send the approval email again to whoever a document waits for")
    again.add_argument("tenant")
    again.add_argument("no", help="the request or purchase order number")
    ask = sub.add_parser("confirm-services")
    ask.add_argument("tenant")
    ask.add_argument("--dry-run", action="store_true")
    cases = sub.add_parser("cases").add_subparsers(dest="cmd", required=True)
    sweep = cases.add_parser("sweep")
    sweep.add_argument("tenant")
    demo = sub.add_parser("demo").add_subparsers(dest="cmd", required=True)
    reset = demo.add_parser("reset")
    reset.add_argument("name", help="a company with a profile in datagen/catalog (apex, brightwave, veridian)")
    reset.add_argument("--dataset")
    reset.add_argument("--state", choices=("setup", "live"), default="live", help="setup: for a go-live rehearsal")
    reset.add_argument(
        "--with-order", action="store_true", help="also make the order the profile's demo_order describes"
    )
    reset.add_argument(
        "--mrp",
        action="store_true",
        help="build the company from the simulated ERP (items, BOMs, stock, open orders, plan), ready for Run MRP",
    )
    fill = demo.add_parser("populate")
    fill.add_argument("name", nargs="?", default="apex")
    fill.add_argument("--reset", action="store_true")
    demo.add_parser("settle").add_argument("name", nargs="?", default="veridian")
    bud = sub.add_parser("budget").add_subparsers(dest="cmd", required=True)
    bper = bud.add_parser("periods")
    bper.add_argument("tenant")
    bper.add_argument("--fy")
    block = bud.add_parser("lock")
    block.add_argument("tenant")
    block.add_argument("period")
    block.add_argument("--as", dest="person", required=True)
    block.add_argument("--reason", required=True)
    bclose = bud.add_parser("close-year")
    bclose.add_argument("tenant")
    bclose.add_argument("fy")
    bclose.add_argument("--as", dest="person", required=True)
    bclose.add_argument("--note")
    cl = sub.add_parser("close", help="preview or close a month (Finance, budget.manage)")
    cl.add_argument("tenant")
    cl.add_argument("period")
    cl.add_argument("--as", dest="as_", required=True)
    cl.add_argument("--reason")
    cl.add_argument("--dry-run", action="store_true")
    fwd = sub.add_parser("forward-buy")
    fwd.add_argument("tenant")
    fwd.add_argument("--item")
    fwd.add_argument("--location")
    fwd.add_argument("--dry-run", action="store_true")
    sub.add_parser("worker")
    erp = sub.add_parser("erp").add_subparsers(dest="cmd", required=True)
    econn = erp.add_parser("connect", help="point the company's connection at a folder drop or an API")
    econn.add_argument("tenant")
    econn.add_argument("--kind", required=True, choices=("simulated", "sftp", "api"))
    econn.add_argument("--name", help="what people see on the ERP screen")
    econn.add_argument("--system", help="the system behind it, as its supplier calls it")
    econn.add_argument("--folder", help="sftp: the folder the ERP's five export files are dropped in")
    econn.add_argument("--dataset", help="simulated: the dataset folder whose erp/ the connector reads")
    econn.add_argument(
        "--config", help="the connection's config JSON, or a file holding it (api: base_url, auth, entities)"
    )
    esched = erp.add_parser("schedule", help="queue the daily sync a folder-drop or API connection needs")
    esched.add_argument("tenant")
    enow = erp.add_parser("sync", help="pull the ERP now, as the system (what Sync now does on the screen)")
    enow.add_argument("tenant")
    enow.add_argument("--entity", action="append", help="pull only this entity (repeat for more)")
    capab = sub.add_parser("capability").add_subparsers(dest="cmd", required=True)
    capab.add_parser("list").add_argument("tenant")
    off = capab.add_parser("off", help="switch an AI capability off now (switching on needs two administrators)")
    off.add_argument("tenant")
    off.add_argument("code")
    off.add_argument("--reason", required=True)
    record = capab.add_parser("record-eval", help="attest a synthetic evaluation result for a capability")
    record.add_argument("tenant")
    record.add_argument("code")
    record.add_argument("--eval-id", required=True)
    record.add_argument("--score", required=True)
    record.add_argument("--fixture-ref", required=True)
    record.add_argument("--as", dest="as_", metavar="EMAIL", required=True)
    args = p.parse_args(argv)

    if args.group == "company":
        return company_cli.run(args)
    if args.group == "budget":
        return _budget(args)
    if args.group == "close":
        return _close(args)
    if args.group == "forward-buy":
        return _forward_buy(args)
    if args.group == "erp":
        return _erp(args)

    if args.group == "worker":
        print("worker running; stop with Ctrl-C")
        try:
            worker.run_forever()
        except KeyboardInterrupt:
            pass
        return 0
    if args.group == "cases":
        from sqlalchemy.orm import Session

        from p2p.platform import exception_cases

        with Session(routing.engine_for(args.tenant)) as db:
            swept = exception_cases.sweep(db, args.tenant)
        print(
            f"{count(swept['open'], 'case')}: {swept['created']} opened, {swept['moved']} moved on, "
            f"{swept['resolved']} resolved"
            + (f", {swept['skipped']} left for a person (nobody may act)" if swept["skipped"] else "")
        )
        return 0
    if args.group == "demo":
        from p2p.platform.demo import DemoError, company, require_local_database, reset_company

        try:
            require_local_database()  # never in production, only with the control database on this machine
        except DemoError as exc:
            print(f"refused: {exc}")
            return 1
        if args.cmd == "settle":
            from p2p.platform.demo_cases_veridian import settle as veridian_settle

            try:
                done = veridian_settle(args.name)
            except DemoError as exc:
                print(f"not settled: {exc}")
                return 1
            print(f"settled: {', '.join(done) or 'nothing (no filed run is due yet)'}")
            return 0
        if args.cmd == "populate":
            populate: Any  # the two runners return their own Populated dataclass; the CLI only reads common fields
            if args.name == "veridian":
                from p2p.platform.demo_cases_veridian import populate as veridian_populate

                populate = veridian_populate
            else:
                from p2p.platform.demo_cases import populate as standard_populate

                populate = standard_populate
            try:
                if args.reset:
                    reset_company(company(args.name), with_mrp=args.name == "veridian")
                filled = populate(args.name)
            except DemoError as exc:
                print(f"not made: {exc}")
                return 1
            print(f"company '{filled.slug}' now has cases at {len(filled.cases)} stages:")
            for stage, number in filled.cases.items():
                print(f"  {number:<14} {stage}")
            print(f"still low with nothing on the way: {', '.join(filled.low_items_left) or 'none'}")
            if getattr(filled, "note", None):
                print(filled.note)
            if filled.stopped:
                print(f"the later stages stopped here (the earlier ones are in place): {filled.stopped}")
                return 1
            return 0
        try:
            built = reset_company(
                company(args.name),
                Path(args.dataset) if args.dataset else None,
                state=args.state,
                with_order=args.with_order,
                with_mrp=args.mrp,
            )
        except DemoError as exc:
            print(f"not built: {exc}")
            return 1
        loaded = built.report.rows_loaded if built.report else 0
        moves = f", {built.stock.rows_loaded} stock movements" if built.stock else ""
        if built.demand:
            moves += (
                f", {built.demand.rows_loaded} demand rows ({len(built.demand.material_requests)} material requests)"
            )
        if built.sync:
            loaded_now = sum(
                int(counts.get("loaded", 0)) + int(counts.get("updated", 0)) for counts in built.sync["counts"].values()
            )
            moves += f", {loaded_now} rows synced from the simulated ERP"
        print(f"company '{built.slug}' made ({args.state}): {loaded} master rows{moves}, {len(built.logins)} logins")
        if built.order:
            print(f"with the order {built.order} (acknowledged)")
        for email, role, designation in built.logins:
            print(f"  {email}  {role}  ({designation})")
        print(f"passwords are in {built.credentials_file}")
        return 0
    if args.group == "capability":
        return _capability(args)
    if args.group == "material":
        from sqlalchemy.orm import Session

        from p2p.requests import jobs as request_jobs
        from p2p.requests import material

        if args.cmd == "check" and args.schedule:
            request_jobs.schedule_check(args.tenant)
            print(f"daily store check queued for {args.tenant}; it runs when the worker is running")
            return 0
        with Session(routing.engine_for(args.tenant)) as db:
            if args.cmd == "make":
                numbers = material.make_requests(db)
                print(f"{count(len(numbers), 'material request')} made or added to: {', '.join(numbers) or '-'}")
                return 0
            if args.cmd == "explain":
                from p2p.agents import planning
                from p2p.ai_steps.gateway import Gateway

                got = planning.explain(db, args.tenant, None, args.mr_no, Gateway())
                print(f"{args.mr_no}: {got.status}" + (f" ({'; '.join(got.reasons)})" if got.reasons else ""))
                if got.summary:
                    print(got.summary)
                for ln in got.lines or got.facts:
                    print(f"  {json.dumps(ln, default=str)}")
                return 0
            checked = material.store_check(
                db, tenant=args.tenant, submit=False if args.no_submit else None, skip_pending=True
            )
        for c in checked.checks:
            print(
                f"  {c['mr_no']} ({c['order_no']}): {count(int(c['short']), 'line')} short — "
                f"check {c['no']} waits for the storekeeper"
            )
        for case in checked.cases:
            print(f"  late-supply case {case['task_id']} for {case['assignee']}: {case['po_no']} ({case['mr_no']})")
        print(
            f"{count(len(checked.requests), 'material request')} checked, "
            f"{count(len(checked.checks), 'check')} waiting for the storekeeper"
        )
        return 0
    if args.group == "replenish":
        from sqlalchemy.orm import Session

        from p2p.requests import jobs, replenishment

        if args.schedule:
            jobs.schedule(args.tenant)
            print(f"daily replenishment queued for {args.tenant}; it runs when the worker is running")
            return 0
        with Session(routing.engine_for(args.tenant)) as db:
            result = replenishment.run(
                db, as_of=business_today(), dry_run=args.dry_run, tenant=args.tenant, submit=not args.no_submit
            )
        verb = "would create" if args.dry_run else "created"
        print(
            f"{verb} {count(len(result.requests), 'request')} with {count(result.line_count, 'line')}, total {format_inr(result.total_value)}"
        )
        for req in result.requests:
            fate = req.outcome or (f"left as a draft: {req.submit_error}" if req.submit_error else req.route)
            print(
                f"  {req.no or '(no number yet)'}  {req.location_code}  {req.category_code}  {req.priority}  "
                f"{len(req.lines)} lines  {req.total_value}  {fate}"
            )
        for reason, n in replenishment.summary(result)["skipped"].items():
            print(f"  skipped {n}: {reason}")
        return 0
    if args.group == "review":
        from sqlalchemy.orm import Session

        from p2p.sourcing import price_review

        with Session(routing.engine_for(args.tenant)) as db:
            found = price_review.run(db, args.tenant, business_today(), dry_run=args.dry_run)
        for label, rows in (("opened", found.opened), ("joined", found.joined), ("below the thresholds", found.below)):
            for row in rows:
                print(f"{label}: {row}")
        print(f"{len(found.opened)} opened, {len(found.joined)} joined, {len(found.below)} below the thresholds")
        return 0
    if args.group == "remind":
        from sqlalchemy.orm import Session

        from p2p.sourcing import reminders

        if args.schedule:
            reminders.schedule(args.tenant)
            print(f"daily supplier reminders queued for {args.tenant}; they run when the worker is running")
            return 0
        with Session(routing.engine_for(args.tenant)) as db:
            reminded = reminders.run(db, as_of=business_today(), dry_run=args.dry_run)
        if reminded.stopped:
            print(f"no reminders: {reminded.stopped}")
        verb = "would remind" if args.dry_run else "reminded"
        for rfq_no, supplier in reminded.sent:
            print(f"  {verb} {supplier} about {rfq_no}")
        for rfq_no, supplier in reminded.failed:
            print(f"  could not reach {supplier} about {rfq_no}")
        print(count(len(reminded.sent), "reminder"))
        return 0
    if args.group == "payment-run":
        from sqlalchemy.orm import Session

        from p2p.invoices import payment_jobs
        from p2p.invoices.service import InvoiceError
        from p2p.platform import company_state

        if company_state.state_of(args.tenant) in ("cutover", "suspended"):
            print("Payment runs wait until the company is ready to work.")
            return 2
        on = args.on or business_today()
        try:
            with Session(routing.engine_for(args.tenant)) as db:
                payment_run = payment_jobs.propose_on(db, args.tenant, on)
        except InvoiceError as exc:
            print(str(exc))
            return 1
        if payment_run:
            print(f"{payment_run['run']} is ready for Finance review.")
            for line in payment_run["decisions"]:
                print(line)
        else:
            print(f"No automatic payment run proposed for {on:%d %b %Y}.")
        return 0
    if args.group == "approval-email":
        from sqlalchemy.orm import Session

        from p2p.approvals import approval_email

        with Session(routing.engine_for(args.tenant)) as db:
            try:
                to = approval_email.resend(db, args.tenant, args.no)
            except approval_email.ResendError as exc:
                print(f"not sent: {exc}")
                return 1
        print(f"approval email for {args.no} sent to {to}")
        return 0
    if args.group == "confirm-services":
        from sqlalchemy.orm import Session

        from p2p.receiving import service_links

        with Session(routing.engine_for(args.tenant)) as db:
            told = service_links.ask_requesters(db, args.tenant, dry_run=args.dry_run)
        for code, services in told:
            print(f"  {'would ask' if args.dry_run else 'asked'} {code} to confirm {count(services, 'service')}")
        print(count(len(told), "person", "people"))
        return 0
    if args.group == "order":
        from sqlalchemy.orm import Session

        from p2p.orders import service as orders

        today = business_today()
        with Session(routing.engine_for(args.tenant)) as db:
            if args.request:
                ordered = [orders.order_request(db, args.tenant, args.request, as_of=today)]
            else:
                ordered = orders.sweep(db, args.tenant, as_of=today)
        for made in ordered:
            print(
                f"{made.request_no}: orders {', '.join(made.pos) or '-'}; {len(made.approved)} approved on the spot, "
                f"{len(made.waiting)} waiting for approvers, {len(made.held)} held (a check, or the wait before the system issues it)"
            )
            for note in made.skipped:
                print(f"  note: {note}")
        print(f"{count(len(ordered), 'request')} ordered")
        return 0
    if args.group == "source":
        from sqlalchemy.orm import Session

        from p2p.sourcing import service

        today = business_today()
        with Session(routing.engine_for(args.tenant)) as db:
            if args.request:
                sourced = [
                    service.source_request(db, args.tenant, args.request, as_of=today, dispatch=not args.no_send)
                ]
            else:
                sourced = service.sweep(db, args.tenant, as_of=today, dispatch=not args.no_send)
        for sourcing_result in sourced:
            info = service.summary(sourcing_result)
            print(
                f"{info['request']}: {info['contract']} on contract, {info['rfq']} to quote, {info['manual']} for a buyer; "
                f"RFQs {', '.join(info['rfqs']) or '-'}; {info['emails_sent']} emails sent; "
                f"{len(info['proposals'])} waiting for a buyer to approve sending"
            )
            for note in info["notes"]:
                print(f"  note: {note}")
        print(f"{count(len(sourced), 'request')} sourced")
        return 0
    if args.group == "import":
        from sqlalchemy.orm import Session

        from p2p.masters.importer import ImportReport, import_masters
        from p2p.masters.report import update_lines
        from p2p.receiving import erp_receipts
        from p2p.receiving.stock import import_movements
        from p2p.requests import demand

        report: ImportReport
        try:
            with Session(routing.engine_for(args.tenant)) as db:
                if args.cmd == "demand":
                    report = demand.import_demand(
                        db, Path(args.dataset), dry_run=args.dry_run, kind=args.kind, tenant=args.tenant
                    )
                elif args.cmd == "receipts":
                    receipts = erp_receipts.import_receipts(db, args.tenant, Path(args.dataset), dry_run=args.dry_run)
                    verb = "would load" if args.dry_run else "loaded"
                    print(
                        f"{verb} {receipts.loaded.get('goods_receipt', 0)} receipt lines; "
                        f"{receipts.already} already, {len(receipts.changed_rows)} changed, "
                        f"{len(receipts.rejected)} left out, {receipts.reversed} reversed ({receipts.seconds} s)"
                    )
                    for line_change in receipts.changed_rows:
                        print(f"  change    {line_change}")
                    for problem in receipts.rejected[:25]:
                        print(f"  left out  row {problem.line}: {problem.reason}")
                    return 1 if receipts.rejected else 0
                else:
                    load = import_masters if args.cmd == "masters" else import_movements
                    report = load(db, Path(args.dataset), dry_run=args.dry_run)
        except StateError as exc:  # the company's state does not allow this import (D-02)
            print(f"refused: {exc}")
            return 2
        if isinstance(report, demand.DemandReport):
            print(f"{demand.summary(report)} ({report.seconds} s)")
            for kind, n in report.loaded.items():
                print(f"  {kind}: {n} new, {report.changed.get(kind, 0)} changed, {report.already[kind]} loaded before")
            for change in report.changes:
                print(f"  change    {demand.change_line(change.view())}")
        elif report.mode == "update":  # a later masters import: matched by key
            for line in update_lines(report):
                print(line)
            return 1 if report.rejected else 0
        else:
            verb = "would load" if args.dry_run else "loaded"
            print(
                f"{verb} {report.rows_loaded} rows in {report.seconds} s; {len(report.rejected)} left out, {len(report.warnings)} warnings"
            )
        for problem in report.rejected[:25]:
            print(f"  left out  {problem.table} line {problem.line}: {problem.reason}")
        for problem in report.warnings[:10]:
            print(f"  warning   {problem.table}: {problem.reason}")
        return 1 if report.rejected else 0
    if args.group == "control":
        tenants.migrate_control()
        print(f"control database is up to date; app login {db_logins.app_role_name()} is ready")
        return 0
    if args.group == "user" and args.cmd == "repair":
        return company_cli.repair_users(args.tenant)
    if args.group == "user":
        password = os.environ.get("P2P_NEW_PASSWORD") or getpass.getpass("Password: ")
        try:
            uid = users.create_user(args.tenant, args.email, password, args.name, args.role)
        except ValueError as exc:
            print(f"not created: {exc}")
            return 1
        print(f"user {uid} created in tenant {args.tenant}")
        return 0
    if args.cmd == "create":
        try:
            res = tenants.create_tenant(args.slug, args.name)
        except ValueError as exc:
            print(f"not created: {exc}")
            return 1
        if res.ok:
            from sqlalchemy.orm import Session

            from p2p.requests import jobs as request_jobs

            with Session(routing.engine_for(res.slug)) as db:
                request_jobs.queue_daily_check(db, res.slug)
        outcome = f"created, revision {res.revision}" if res.ok else f"FAILED {res.error}"
        print(f"tenant {res.slug}: {outcome}")
        return 0 if res.ok else 1
    results = tenants.migrate_all()
    for r in results:
        print(f"{r.slug}: {'ok, revision ' + str(r.revision) if r.ok else 'FAILED ' + str(r.error)}")
    return 1 if any(not r.ok for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
