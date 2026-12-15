"""D-4 intake helpers: stocked lines ask the store before any purchase request exists."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import text


def material_lines(db: Any, mr_nos: list[str]) -> list[dict[str, Any]]:
    """The stocked lines of the material requests an intake result names."""
    if not mr_nos:
        return []
    return [
        dict(r)
        for r in db.execute(
            text(
                "select l.mr_no, l.item_code, l.need_qty, l.need_by, l.location_code, l.reserved_qty, l.status "
                "from material_request_line l where l.mr_no = any(:n) order by l.mr_no, l.line_no"
            ),
            {"n": mr_nos},
        ).mappings()
    ]


def draft_lines(
    db: Any, request_nos: list[str], material_request_nos: list[str]
) -> list[dict[str, Any]]:
    """Union purchase-request lines (service/capex/non-stock) with the store's material-request lines."""
    rows = [
        dict(r)
        for r in db.execute(
            text(
                "select l.item_code, l.qty, l.need_by, l.delivery_location, r.status, 'request' as kind "
                "from request_line l join request r on r.no = l.request_no where r.no = any(:n)"
            ),
            {"n": request_nos},
        ).mappings()
    ]
    rows += [
        dict(r)
        for r in db.execute(
            text(
                "select l.item_code, l.need_qty as qty, l.need_by, l.location_code as delivery_location, "
                "m.status, 'material_request' as kind from material_request_line l "
                "join material_request m on m.no = l.mr_no where m.no = any(:n)"
            ),
            {"n": material_request_nos},
        ).mappings()
    ]
    return sorted(rows, key=lambda r: (str(r["item_code"] or ""), str(r["kind"])))


def pending(db: Any, mr_nos: list[str] | None = None) -> tuple[dict[str, int], list[str]]:
    """The one proposed check for each named material request (or every request when none are named)."""
    checks: dict[str, int] = {}
    problems: list[str] = []
    params: dict[str, Any] = {}
    if mr_nos is None:
        sql = "select mr_no, id, no, status from stock_check order by id"
    else:
        if not mr_nos:
            return {}, []
        sql = "select mr_no, id, no, status from stock_check where mr_no = any(:n) order by id"
        params["n"] = mr_nos
    rows = db.execute(text(sql), params).all()
    proposed: dict[str, list[Any]] = defaultdict(list)
    for mr_no, check_id, no, status in rows:
        if status == "proposed":
            proposed[str(mr_no)].append((int(check_id), no))
    for mr_no, found in proposed.items():
        if len(found) != 1:
            problems.append(f"{mr_no} has {len(found)} proposed stock checks, one is wanted")
        else:
            checks[mr_no] = found[0][0]
    if mr_nos is not None:
        for mr_no in mr_nos:
            if mr_no not in proposed:
                problems.append(f"{mr_no} has no proposed stock check")
    return checks, problems


_SECOND_STORE: dict[str, int] = {}


def _second_store(db: Any, slug: str, store_user_id: int, mr_nos: list[str]) -> int:
    """A second storekeeper when the same person imported the demand: D-4 forbids self-confirmation."""
    if not mr_nos:
        return store_user_id
    creators = {
        str(r[0])
        for r in db.execute(
            text("select distinct created_by from material_request where no = any(:n)"),
            {"n": mr_nos},
        )
    }
    if not ({f"user:{store_user_id}", str(store_user_id)} & creators):
        return store_user_id
    if slug in _SECOND_STORE:
        return _SECOND_STORE[slug]
    from p2p.platform import users

    import lib

    email = f"store2.{slug}@eval.example"
    found = users.user_id_by_email(slug, email)
    _SECOND_STORE[slug] = int(found or users.create_user(slug, email, lib.PASSWORD, "Second Storekeeper", "Store"))
    return _SECOND_STORE[slug]


def confirm_intake(
    db: Any, slug: str, store_user_id: int, mr_nos: list[str]
) -> tuple[list[str], list[str]]:
    """Confirm a fresh intake's proposals and return the shortfall drafts they raise."""
    checks, problems = proposed(db, mr_nos)
    if problems:
        return [], problems
    return _confirm(db, slug, _second_store(db, slug, store_user_id, mr_nos), checks)


def confirm_pending(
    db: Any, slug: str, store_user_id: int, mr_nos: list[str] | None = None
) -> tuple[list[str], list[str]]:
    """Confirm every currently proposed check, including one raised later by a stock or demand event."""
    checks, problems = pending(db, mr_nos)
    if problems:
        return [], problems
    return _confirm(db, slug, _second_store(db, slug, store_user_id, list(checks)), checks)


def _confirm(
    db: Any, slug: str, store_user_id: int, checks: dict[str, int]
) -> tuple[list[str], list[str]]:
    from p2p.platform.sod import user
    from p2p.requests import stock_check

    requests: list[str] = []
    problems: list[str] = []
    # A confirmation sets stock aside for its own request and replaces the other open checks (stock_check.py), so who
    # gets scarce stock depends on the order of confirming: earliest need-by first, ties in the order made.
    need = {
        str(r[0]): (r[1], r[2])
        for r in db.execute(
            text("select no, need_by, created_at from material_request where no = any(:n)"), {"n": list(checks)}
        )
    }
    for mr_no, first_id in sorted(checks.items(), key=lambda kv: (need[kv[0]][0], need[kv[0]][1], kv[0])):
        check_id = first_id
        done: dict[str, Any] | None = None
        for _ in range(60):
            try:
                done = stock_check.confirm(db, user(store_user_id), check_id, tenant=slug)
                break
            except stock_check.Stale as exc:
                # by design a confirmation replaces the other open checks (stock_check.py), so the next one is
                # proposed afresh and the storekeeper answers that
                db.rollback()
                fresh = db.execute(
                    text("select id from stock_check where mr_no = :m and status = 'proposed' order by id desc"),
                    {"m": mr_no},
                ).scalar()
                if fresh is None:
                    problems.append(f"the store could not confirm {mr_no}: {exc}")
                    break
                check_id = int(fresh)
            except stock_check.StockCheckError as exc:
                problems.append(f"the store could not confirm {mr_no}: {exc}")
                break
        if done is None:
            continue
        made = [str(no) for no in done["requests"]]
        requests += made
        if done["status"] not in ("confirmed", "corrected"):
            problems.append(f"the store check for {mr_no} is {done['status']}, not confirmed")
        new = done.get("created_requests", made)  # a line combined into an earlier request touches it, makes nothing new
        if len(new) > 1:
            problems.append(f"confirming {mr_no} raised {new}, more than one shortfall request")
    return requests, problems


def proposed(db: Any, mr_nos: list[str]) -> tuple[dict[str, int], list[str]]:
    """Each material request has one proposed check, nothing reserved and no purchase request yet."""
    if not mr_nos:
        return {}, []
    checks, problems = pending(db, mr_nos)
    reserved = db.execute(
        text(
            "select coalesce(sum(reserved_qty), 0) from material_request_line where mr_no = any(:n)"
        ),
        {"n": mr_nos},
    ).scalar_one()
    if reserved != 0:
        problems.append(f"{reserved} was reserved before the store confirmed")
    bought = db.execute(
        text("select count(*) from request where source_ref = any(:n)"), {"n": mr_nos}
    ).scalar_one()
    if bought:
        problems.append(
            f"{bought} purchase request(s) exist before the store confirmed"
        )
    return checks, problems


def submit_drafts(
    db: Any, slug: str, request_nos: list[str], actor_user_id: int
) -> list[str]:
    """Send confirmed shortfall drafts through approval as the buyer, never as their approver."""
    from p2p.approvals import workflow
    from p2p.platform.sod import user

    problems: list[str] = []
    for no in request_nos:
        status = db.execute(text("select status from request where no = :n"), {"n": no}).scalar()
        if status not in ("draft", "returned"):  # the system sent it itself (a request it makes needs no approval)
            continue
        try:
            workflow.submit(db, slug, no, user(actor_user_id))
        except Exception as exc:  # noqa: BLE001 - the eval reports the service's refusal
            problems.append(f"the buyer could not submit {no}: {exc}")
    return problems


def confirm_one(
    db: Any, slug: str, store_user_id: int, mr_no: str
) -> tuple[list[str], list[str]]:
    """Confirm one proposed material-request check and return the shortfall request it raises."""
    from p2p.platform.sod import user
    from p2p.requests import stock_check

    checks, problems = proposed(db, [mr_no])
    if problems:
        return [], problems
    try:
        done = stock_check.confirm(db, user(store_user_id), checks[mr_no], tenant=slug)
    except stock_check.StockCheckError as exc:
        return [], [f"the store could not confirm {mr_no}: {exc}"]
    requests = [str(no) for no in done["requests"]]
    if done["status"] != "confirmed":
        problems.append(
            f"the store check for {mr_no} is {done['status']}, not confirmed"
        )
    new = done.get("created_requests", requests)  # a line combined into an earlier request makes nothing new
    if len(new) > 1:
        problems.append(
            f"confirming {mr_no} raised {new}, more than one shortfall request"
        )
    return requests, problems


def confirm_shortfall(
    db: Any, slug: str, store_user_id: int, made: Any
) -> tuple[list[str], list[str]]:
    """Confirm a manual intake's one check and return the shortfall request it raises."""
    mr_nos = list(made.material_request_nos)
    if len(mr_nos) != 1:
        return [], [f"the stocked intake made {mr_nos}, not one material request"]
    if made.request_nos:
        return [], [
            f"the stocked intake also made purchase request(s) before confirmation: {made.request_nos}"
        ]
    requests, problems = confirm_one(db, slug, store_user_id, mr_nos[0])
    if not problems and len(requests) != 1:
        problems.append(
            f"confirming {mr_nos[0]} raised {requests}, not one shortfall request"
        )
    return requests, problems
