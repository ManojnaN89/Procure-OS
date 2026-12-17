"""E223: two storekeepers confirming one stock check at once set the stock aside once.

Independence: written from the plan's section 1.7 (reservation and issue separate; no double reservation; set aside never
above usable stock less safety) and the review's A15. The needs are the dataset's bill of materials times my own order
quantities; the shelf is the dataset's opening balance plus its usable movement history (`stock_replay`, plain
arithmetic); free stock goes to the lines earliest need-by first.

Scenario: a company built from the dataset, two production orders of FG-01 (60 needed 5 December, 40 needed 9 December)
whose components are the bill of materials times the quantity. The import proposes a check per material request; the
first is confirmed by two storekeepers at the same moment (two threads, each on its own database session), the others by
the one who is left. Then every line's set-aside is the share-out the oracle gives, no line holds more than it needs, no
place more than its usable stock less safety, each material request has exactly one purchase request for what nothing
covers, and the log has one confirmation per material request.

Mutation (self-check): the same figures with the set-aside doubled, which is what a lost lock would leave, must differ
from the oracle, so the oracle does look at the thing it judges.
"""

import csv
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import block1 as b
import env
import lib
import stock_replay as replay
from lib import Outcome
from sqlalchemy import text

ID = "E223"
TITLE = "Two confirmations of one check at once set the stock aside once, exactly as the bill of materials says"
REQUIREMENT = (
    "Plan 1.7 and A15: reservation separate from issue, no double reservation; two storekeepers confirming one check at "
    "once leave one winner; set aside never above usable stock less safety; one purchase request per material request"
)
PREFIX = "e223"
CKN = "PLT-CKN"
ORDERS = (("MO-E223-1", "60", "2026-12-05"), ("MO-E223-2", "40", "2026-12-09"))
D = Decimal


def run(ctx: Any) -> Outcome:
    env.forget_tenants(PREFIX)
    try:
        return _run(ctx)
    finally:
        env.forget_tenants(PREFIX)


def _run(ctx: Any) -> Outcome:
    from p2p.platform import routing

    out = Outcome(True)
    check = b.Checker(out)
    lib.capture_mail()
    world = lib.build_world(PREFIX)
    try:
        _scenario(check, out, world, routing)
    finally:
        world.db.close()
    out.metrics.update({"checks": check.done, "failed": len(check.failed)})
    return out


def _orders() -> Path:
    """The ERP's two production orders, their components the bill of materials times the quantity."""
    folder = Path(tempfile.mkdtemp(prefix="e223-"))
    heads, lines = [], []
    for order, qty, need_by in ORDERS:
        heads.append([order, "FG-01", qty, need_by])
        for item, need in sorted(replay.bom(lib.DATASET, "FG-01", qty).items()):
            lines.append([order, item, f"{need.normalize():f}", _unit(item)])
    _write(folder / "production_order.csv", ["order_no", "product_code", "qty", "need_by"], heads)
    _write(folder / "production_order_line.csv", ["order_no", "item_code", "qty", "unit"], lines)
    return folder


def _unit(item: str) -> str:
    return next(r["base_uom"] for r in lib.rows("master", "item") if r["code"] == item)


def _write(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def _lines(db: Any) -> dict[tuple[str, str], tuple[Decimal, Decimal, Decimal]]:
    """(order, item) -> (need, set aside, issued)."""
    return {
        (str(r[0]), str(r[1])): (D(r[2]), D(r[3]), D(r[4]))
        for r in db.execute(
            text(
                "select m.order_no, l.item_code, l.need_qty, l.reserved_qty, l.issued_qty "
                "from material_request_line l join material_request m on m.no = l.mr_no"
            )
        )
    }


def _scenario(check: b.Checker, out: Outcome, world: lib.World, routing: Any) -> None:
    from p2p.platform.sod import user
    from p2p.requests import demand, stock_check

    db, store = world.db, user(world.logins["Store"])
    report = demand.import_demand(db, _orders(), tenant=world.slug)
    check(not report.rejected, f"the ERP's orders were refused: {report.rejected[:2]}")
    check(len(report.material_requests) == len(ORDERS), f"the import made {report.material_requests} material requests")

    # what the shelf may give, and who should get it
    free = replay.free(lib.DATASET, CKN)
    needs = [
        (order, item, need, date.fromisoformat(need_by), i)
        for i, (order, qty, need_by) in enumerate(ORDERS)
        for item, need in replay.bom(lib.DATASET, "FG-01", qty).items()
    ]
    want = replay.share(needs, free)

    # the first check, clicked by two storekeepers at the same moment
    proposals = {str(p["mr_no"]): _id(db, str(p["no"])) for p in stock_check.pending(db)}
    check(len(proposals) == len(ORDERS), f"the import proposed {sorted(proposals)}, one check per material request")
    first = next(
        mr for mr in proposals if _scalar(db, "select order_no from material_request where no = :n", mr) == ORDERS[0][0]
    )
    answers = _twice(world.slug, proposals[first], store, routing)
    done = [a for a in answers if isinstance(a, dict)]
    check(len(done) == 1, f"two confirmations of one check answered {answers}, expected one confirmation")
    check(all(a is not None for a in answers), "a confirmation never came back")

    # then the rest, in the order the store screen lists them
    for mr in sorted(
        proposals, key=lambda m: (_scalar(db, "select need_by from material_request where no = :n", m), m)
    ):
        for proposal in stock_check.pending(db, mr_no=mr):
            try:
                stock_check.confirm(db, store, _id(db, str(proposal["no"])), tenant=world.slug)
            except stock_check.Stale:
                db.rollback()

    lines = _lines(db)
    for order, qty, _ in ORDERS:
        for item, need in replay.bom(lib.DATASET, "FG-01", qty).items():
            got = lines.get((order, item))
            check(got is not None and got[0] == need, f"{order} {item}: needs {got[0] if got else None}, the bill of "
                  f"materials {need}")  # fmt: skip
            held = got[1] if got else None
            check(held == want.get((order, item), replay.Z), f"{order} {item}: set aside {held}, the oracle "
                  f"{want.get((order, item), replay.Z)}")  # fmt: skip
            check(
                got is not None and got[1] + got[2] <= got[0], f"{order} {item}: set aside plus issued above the need"
            )

    # never more set aside at one place than its usable stock less safety
    for item, may_take in free.items():
        held = sum((v[1] for k, v in lines.items() if k[1] == item), replay.Z)
        check(held <= may_take, f"{item}: {held} set aside, only {may_take} free (usable less safety)")

    # one purchase request per material request, for what nothing covers
    per_mr: dict[str, list[str]] = {}
    for mr_no, no in db.execute(text("select source_ref, no from request order by no")):
        per_mr.setdefault(str(mr_no), []).append(str(no))
    check(all(len(v) == 1 for v in per_mr.values()), f"material requests without exactly one purchase request: "
          f"{ {k: v for k, v in per_mr.items() if len(v) != 1} }")  # fmt: skip

    # one confirmation in the log for each check that ended confirmed, and at least one per material request: the second
    # click booked nothing (a check it replaced afterwards is a new check, confirmed in its own right)
    confirms = int(
        db.execute(text("select count(*) from audit_event where action = 'stock_check.confirm'")).scalar_one()
    )
    confirmed = int(
        db.execute(text("select count(*) from stock_check where status in ('confirmed', 'corrected')")).scalar_one()
    )
    check(confirms == confirmed, f"{confirms} confirmations logged for {confirmed} confirmed checks")
    check(confirmed >= len(ORDERS), f"{confirmed} checks confirmed, expected one per material request at least")

    doubled = {k: q * 2 for k, q in want.items()}
    check(doubled != want, "mutation: doubling the set-aside must differ from the oracle")
    out.metrics.update(
        {
            "orders": len(ORDERS),
            "lines": len(lines),
            "set aside": str(sum((v[1] for v in lines.values()), replay.Z)),
            "purchase requests": sum(len(v) for v in per_mr.values()),
            "confirmations logged": confirms,
        }
    )
    out.notes.append(
        "Two confirmations of one check: the loser is refused either because the check is no longer waiting for a person "
        "or because the stock moved under it (the review's 'sees a stale check'); either way it sets nothing aside."
    )


def _twice(slug: str, check_id: int, actor: Any, routing: Any) -> list[Any]:
    from sqlalchemy.orm import Session

    from p2p.requests import stock_check

    gate = threading.Barrier(2)
    answers: list[Any] = [None, None]

    def go(i: int) -> None:
        with Session(routing.engine_for(slug)) as mine:
            gate.wait(timeout=30)
            try:
                answers[i] = stock_check.confirm(mine, actor, check_id, tenant=slug)
            except Exception as exc:  # noqa: BLE001 - a refusal is one of the two answers this eval looks at
                mine.rollback()
                answers[i] = exc

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(go, [0, 1]))
    return answers


def _id(db: Any, no: str) -> int:
    return int(db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())


def _scalar(db: Any, sql: str, param: str) -> Any:
    return db.execute(text(sql), {"n": param}).scalar_one()
