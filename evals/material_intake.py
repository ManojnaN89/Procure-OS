"""D-4 intake helpers: stocked lines ask the store before any purchase request exists."""

from __future__ import annotations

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


def proposed(db: Any, mr_nos: list[str]) -> tuple[dict[str, int], list[str]]:
    """Each material request has one proposed check, nothing reserved and no purchase request yet."""
    if not mr_nos:
        return {}, []
    checks: dict[str, int] = {}
    problems: list[str] = []
    for mr_no in mr_nos:
        rows = db.execute(
            text("select id, no, status from stock_check where mr_no = :m order by id"),
            {"m": mr_no},
        ).all()
        waiting = [r for r in rows if r[2] == "proposed"]
        if len(waiting) != 1:
            problems.append(
                f"{mr_no} has {len(waiting)} proposed stock checks, one is wanted"
            )
        else:
            checks[mr_no] = int(waiting[0][0])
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
    if len(requests) > 1:
        problems.append(
            f"confirming {mr_no} raised {requests}, more than one shortfall request"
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
