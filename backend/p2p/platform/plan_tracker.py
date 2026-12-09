"""The plan-to-RFQ chain, read once and shown everywhere.

One row per open production plan line, with the seven stages the demo walks: ERP sync, MRP run, store check,
shortages, purchase request, approval, RFQ. Each stage says whether it is done, waiting on a named person, not
started or blocked, with the record it produced and when. The same read builds the trace of one record (back to the
plan line, forward to the RFQ) and the plain sentence of what happens next.

Nothing here writes: it only reads. A whole plan is a fixed handful of queries, never one per line per stage. The
links are the ones the path already keeps: `production_order` ; `mrp_line.pegged_order_no` / `mrp_run_id` ;
`material_request` ; `stock_check` ; `material_request_buy` ; `request` ; `rfq` / `rfq_line`. The ERP sync record is
`erp_sync_record` (entity `production_plan`, key the order number), and where no sync ran the plan line's own import
is shown instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.boards import RISK_HORIZON_DAYS
from p2p.formulas.money import format_qty
from p2p.formulas.words import count
from p2p.platform import notifications

# The stage names and order are the ones `ui/js/badges.js` renders (PLAN_STAGES), so a screen and a sentence agree.
STAGES: tuple[tuple[str, str], ...] = (
    ("erp", "ERP sync"),
    ("mrp", "MRP run"),
    ("check", "Store check"),
    ("shortage", "Shortages"),
    ("request", "Purchase request"),
    ("approval", "Approval"),
    ("rfq", "RFQ"),
)
STAGE_NAMES = dict(STAGES)
SCREENS = {
    "plan": "#/plan-tracker",
    "erp": "#/erp",
    "mrp": "#/mrp",
    "check": "#/store-check",
    "shortage": "#/shortages",
    "request": "#/requisitions",
    "approval": "#/requisitions",
    "rfq": "#/rfqs",
}


class NotInChain(Exception):
    """No record of that kind carries that number (the API answers with a plain sentence)."""


def _stage(
    key: str,
    state: str,
    *,
    no: str | None = None,
    at: datetime | date | None = None,
    who: str | None = None,
    detail: str = "",
    action: str = "",
    href: str | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "name": STAGE_NAMES[key],
        "state": state,
        "no": no,
        "label": label or STAGE_NAMES[key],
        "detail": detail,
        "action": action,
        "at": at.isoformat() if at is not None else None,
        "who": who,
        "href": href or SCREENS[key],
    }


def _short_date(value: date | None) -> str:
    return value.strftime("%d %b").lstrip("0") if value else ""


class _Chain:
    """Every plan line (or one) with the records of its stages, loaded in a fixed number of queries."""

    def __init__(self, db: Session, plan_no: str | None = None, focus: tuple[str, str] | None = None) -> None:
        self.db = db
        self.plan_no = plan_no
        self.focus = focus
        self._org_names: dict[str, str] = {}
        self._user_names: dict[int, str | None] = {}
        self.orders = self._orders()
        order_ids = [int(o["id"]) for o in self.orders]
        order_nos = [str(o["order_no"]) for o in self.orders]
        self.erp = self._erp(order_nos)
        self.runs = self._runs(order_nos, [str(o["product_code"]) for o in self.orders])
        run_ids = list(self._known_runs)
        self.mrs = self._material_requests(order_ids, run_ids)
        checks = self._load_checks([str(m["mr_no"]) for m in self.mrs])
        self.requests, req_by_mr = self._requests_by_material_request([str(m["mr_no"]) for m in self.mrs])
        self.rfqs = self._rfqs([no for no in self.requests])
        self._req_by_mr = req_by_mr
        self.check_of = checks
        self._names_for_people()

    # ---- loading ---------------------------------------------------------------------------------

    def _orders(self) -> list[dict[str, Any]]:
        rows = self.db.execute(
            text(
                "select p.id, p.order_no, p.product_code, coalesce(i.name, p.product_code) as item_name, "
                "coalesce(i.base_uom, 'nos') as uom, p.qty, p.need_by, p.location_code, p.status, p.created_at, "
                "d.imported_at, d.source "
                "from production_order p left join item i on i.code = p.product_code "
                "left join demand_import d on d.id = p.import_id "
                "where p.status = 'open' and (cast(:plan as text) is null or p.order_no = :plan) "
                "order by p.need_by, p.order_no"
            ),
            {"plan": self.plan_no},
        ).mappings()
        return [dict(r) for r in rows]

    def _erp(self, order_nos: list[str]) -> dict[str, dict[str, Any]]:
        if not order_nos:
            return {}
        rows = self.db.execute(
            text(
                "select r.key as order_no, s.id as run_id, s.started_at, s.finished_at, s.status, s.ran_by "
                "from erp_sync_record r join erp_sync_run s on s.id = r.run_id "
                "where r.entity = 'production_plan' and r.key = any(:orders) "
                "order by s.started_at desc"
            ),
            {"orders": order_nos},
        ).mappings()
        first: dict[str, dict[str, Any]] = {}
        for row in rows:
            first.setdefault(str(row["order_no"]), dict(row))
        return first

    def _runs(self, order_nos: list[str], products: list[str]) -> dict[str, dict[str, Any]]:
        """The latest run per order, plus older runs that may have produced its material requests."""
        runs: dict[str, dict[str, Any]] = {}
        self._known_runs: dict[int, dict[str, Any]] = {}
        self._run_ids_by_order: dict[str, set[int]] = {}
        self._run_heads: dict[int, dict[str, Any]] = {}
        if order_nos:
            rows = self.db.execute(
                text(
                    "select distinct l.pegged_order_no as order_no, r.id as run_id, r.no, "
                    "r.run_at, r.status, r.run_by, r.released_at, r.plan_no "
                    "from mrp_line l join mrp_run r on r.id = l.run_id "
                    "where l.pegged_order_no = any(:orders) "
                    "order by l.pegged_order_no, r.run_at desc, r.id desc"
                ),
                {"orders": order_nos},
            ).mappings()
            for row in rows:
                no, run_id = str(row["order_no"]), int(row["run_id"])
                self._known_runs[run_id] = dict(row)
                self._run_ids_by_order.setdefault(no, set()).add(run_id)
                runs.setdefault(no, self._known_runs[run_id])
        missing = [no for no in order_nos if no not in runs]
        if missing and products:
            rows = self.db.execute(
                text(
                    "select distinct l.item_code as product_code, r.id as run_id, r.no, r.run_at, "
                    "r.status, r.run_by, r.released_at, r.plan_no "
                    "from mrp_line l join mrp_run r on r.id = l.run_id "
                    "where l.level = 0 and l.item_code = any(:products) "
                    "order by l.item_code, r.run_at desc, r.id desc"
                ),
                {"products": products},
            ).mappings()
            by_product: dict[str, list[int]] = {}
            for row in rows:
                run_id = int(row["run_id"])
                self._known_runs[run_id] = dict(row)
                by_product.setdefault(str(row["product_code"]), []).append(run_id)
            for order in self.orders:
                no = str(order["order_no"])
                candidates = by_product.get(str(order["product_code"]))
                if no not in runs and candidates:
                    self._run_ids_by_order[no] = set(candidates)
                    runs[no] = self._known_runs[candidates[0]]
        if runs:
            counts = self.db.execute(
                text(
                    "select run_id, count(*) as line_count, "
                    "count(*) filter (where make_or_buy = 'buy') as buy_lines, "
                    "count(*) filter (where make_or_buy = 'make') as make_lines, "
                    "coalesce(sum(planned_qty) filter (where make_or_buy = 'buy'), 0) as buy_qty "
                    "from mrp_line where run_id = any(:runs) group by run_id"
                ),
                {"runs": list(self._known_runs)},
            ).mappings()
            for row in counts:
                self._run_heads[int(row["run_id"])] = dict(row)
        return runs

    def _material_requests(self, order_ids: list[int], run_ids: list[int]) -> list[dict[str, Any]]:
        if not order_ids and not run_ids:
            return []
        rows = self.db.execute(
            text(
                "select m.no as mr_no, m.order_no, m.status, m.created_at, m.need_by, m.production_order_id, "
                "m.location_code, q.mrp_run_id, q.mrp_demand_ref, q.source_kind, count(l.id) as line_count "
                "from material_request m "
                "join material_request_line l on l.mr_no = m.no "
                "join material_requirement q on q.id = l.requirement_id "
                "where m.production_order_id = any(:orders) or q.mrp_run_id = any(:runs) "
                "group by m.no, m.order_no, m.status, m.created_at, m.need_by, m.production_order_id, "
                "q.mrp_run_id, q.mrp_demand_ref, q.source_kind "
                "order by m.created_at desc, m.no desc"
            ),
            {"orders": order_ids or [-1], "runs": run_ids or [-1]},
        ).mappings()
        return [dict(r) for r in rows]

    def _load_checks(self, mr_nos: list[str]) -> dict[str, list[dict[str, Any]]]:
        if not mr_nos:
            return {}
        rows = self.db.execute(
            text(
                "select c.id, c.no, c.mr_no, c.as_of, c.status, c.trigger, c.created_at, c.confirmed_by, "
                "c.confirmed_at, count(l.id) as line_count, "
                "count(l.id) filter (where l.uncovered > 0) as short_lines, "
                "coalesce(sum(l.uncovered), 0) as short_qty "
                "from stock_check c left join stock_check_line l on l.check_id = c.id "
                "where c.mr_no = any(:mrs) and c.status <> 'superseded' "
                "group by c.id, c.no, c.mr_no, c.as_of, c.status, c.trigger, c.created_at, c.confirmed_by, "
                "c.confirmed_at "
                "order by c.created_at desc, c.id desc"
            ),
            {"mrs": mr_nos},
        ).mappings()
        checks: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            checks.setdefault(str(row["mr_no"]), []).append(dict(row))
        return checks

    def _requests_by_material_request(
        self, mr_nos: list[str]
    ) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
        by_mr: dict[str, list[str]] = {}
        if mr_nos:
            for row in self.db.execute(
                text(
                    "select b.request_no, l.mr_no from material_request_buy b "
                    "join material_request_line l on l.id = b.mr_line_id "
                    "where l.mr_no = any(:mrs) order by b.id"
                ),
                {"mrs": mr_nos},
            ):
                by_mr.setdefault(str(row[1]), []).append(str(row[0]))
            for row in self.db.execute(
                text(
                    "select no, source_ref from request "
                    "where source_ref = any(:mrs) and source_ref is not null order by created_at"
                ),
                {"mrs": mr_nos},
            ):
                by_mr.setdefault(str(row[1]), []).append(str(row[0]))
        heads: dict[str, dict[str, Any]] = {}
        nos = sorted({n for names in by_mr.values() for n in names})
        if nos:
            rows = self.db.execute(
                text(
                    "select r.no, r.status, r.requester, r.owner_code, r.created_at, r.submitted_at, r.decided_at, "
                    "r.total_value, r.approval_round, count(l.line_no) as line_count, "
                    "min(s.approver) as approver, min(s.delegate) as delegate "
                    "from request r "
                    "left join approval_step s on s.request_no = r.no and s.status = 'pending' "
                    "and s.round = r.approval_round "
                    "left join request_line l on l.request_no = r.no and l.status <> 'cancelled' "
                    "where r.no = any(:nos) group by r.no"
                ),
                {"nos": nos},
            ).mappings()
            heads = {str(r["no"]): dict(r) for r in rows}
        return heads, by_mr

    def _rfqs(self, request_nos: list[str]) -> dict[str, dict[str, Any]]:
        if not request_nos:
            return {}
        rows = self.db.execute(
            text(
                "select f.no, f.request_no, f.status, f.created_at, f.sent_at, f.due_date, f.buyer, "
                "(select count(*) from rfq_supplier s where s.rfq_no = f.no) as suppliers, "
                "(select count(*) from rfq_line l where l.rfq_no = f.no) as item_lines, "
                "(select count(*) from quote q where q.rfq_no = f.no) as quotes "
                "from rfq f where f.request_no = any(:nos) "
                "or exists (select 1 from rfq_line l where l.rfq_no = f.no and l.request_no = any(:nos)) "
                "order by (select count(*) from rfq_line l where l.rfq_no = f.no) desc, f.created_at, f.no"
            ),
            {"nos": request_nos},
        ).mappings()
        # which request each RFQ answers, through its lines when its head names none of ours
        lines = {
            (str(a), str(b))
            for a, b in self.db.execute(
                text("select rfq_no, request_no from rfq_line where request_no = any(:nos)"),
                {"nos": request_nos},
            )
        }
        by_request: dict[str, dict[str, Any]] = {}
        for row in rows:
            head = str(row["request_no"]) if row["request_no"] else None
            answered = [head] if head in request_nos else [b for a, b in lines if a == str(row["no"])]
            for no in answered:
                if no:
                    by_request.setdefault(no, dict(row))
        return by_request

    def _names_for_people(self) -> None:
        codes = {str(r["approver"]) for r in self.requests.values() if r["approver"]} | {
            str(r["delegate"]) for r in self.requests.values() if r["delegate"]
        }
        codes |= {str(r["owner_code"]) for r in self.requests.values() if r["owner_code"]}
        codes |= {str(r["confirmed_by"]) for checks in self.check_of.values() for r in checks if r["confirmed_by"]}
        codes = {c for c in codes if "@" not in c}
        if codes:
            for row in self.db.execute(
                text("select code, name from org_user where code = any(:codes)"), {"codes": sorted(codes)}
            ):
                self._org_names[str(row[0])] = str(row[1])

    def name(self, code_or_email: str | None) -> str | None:
        if not code_or_email:
            return None
        text_value = str(code_or_email)
        if text_value.startswith("user:") and text_value[5:].isdigit():  # an audit identity, not a person's code
            return self.user_name(int(text_value[5:]))
        if text_value in self._org_names:
            return self._org_names[text_value]
        if "@" in text_value:
            row = self.db.execute(
                text("select name from org_user where lower(email) = :e"), {"e": text_value.lower()}
            ).first()
            if row:
                return str(row[0])
        row = self.db.execute(text("select name from org_user where code = :c"), {"c": text_value}).first()
        if row:  # an organisation code the chain has not read yet (the buyer on the RFQ, say)
            self._org_names[text_value] = str(row[0])
            return str(row[0])
        return text_value

    def user_name(self, user_id: int | None) -> str | None:
        if not user_id:
            return None
        if user_id in self._user_names:
            return self._user_names[user_id]
        email = notifications.email_of(user_id)
        found = self.name(email) if email else None
        self._user_names[user_id] = found
        return found

    def role_holder(self, role: str, location: str | None = None) -> dict[str, Any] | None:
        """The person who holds a role, the one at that place first; the first by code when none is there."""
        row = (
            self.db.execute(
                text(
                    "select o.code, o.name from org_user_role r join org_user o on o.code = r.user_code "
                    "where lower(r.role) = lower(:role) and coalesce(o.active, true) "
                    "order by (o.location_code is not distinct from :loc) desc, o.code limit 1"
                ),
                {"role": role, "loc": location},
            )
            .mappings()
            .first()
        )
        return dict(row) if row else None

    # ---- the rows --------------------------------------------------------------------------------

    def _run_for(self, order_no: str) -> dict[str, Any] | None:
        return self.runs.get(order_no)

    def _mrs_for(self, order: dict[str, Any]) -> list[dict[str, Any]]:
        run_ids = self._run_ids_by_order.get(str(order["order_no"]), set())
        return [
            m
            for m in self.mrs
            if int(m["production_order_id"] or 0) == int(order["id"])
            or (
                m["production_order_id"] is None
                and m["mrp_run_id"] in run_ids
                and m["location_code"] == order["location_code"]
                and m["mrp_demand_ref"] in (None, order["order_no"])
            )
        ]

    def _main_mr(self, mrs: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not mrs:
            return None
        open_mrs = [m for m in mrs if m["status"] == "open"]
        return (open_mrs or mrs)[0]

    def _request_for(self, mrs: list[dict[str, Any]]) -> dict[str, Any] | None:
        nos = [no for m in mrs for no in self._req_by_mr.get(str(m["mr_no"]), [])]
        if not nos:
            return None
        if self.focus and self.focus[0] in {"request", "approval"} and self.focus[1] in nos:
            return self.requests.get(self.focus[1])
        heads = [self.requests[n] for n in nos if n in self.requests]
        if not heads:
            return None
        return sorted(heads, key=lambda r: (r["created_at"], str(r["no"])), reverse=True)[0]

    def _rfq_for(self, request_no: str) -> dict[str, Any] | None:
        if self.focus and self.focus[0] == "rfq" and self.focus[1] in {r["no"] for r in self.rfqs.values()}:
            for rfq in self.rfqs.values():
                if rfq["no"] == self.focus[1]:
                    return rfq
        return self.rfqs.get(request_no)

    def stages(self, order: dict[str, Any]) -> list[dict[str, Any]]:
        run = self._run_for(str(order["order_no"]))
        mrs = self._mrs_for(order)
        request = self._request_for(mrs)
        if request:
            mrs = [m for m in mrs if request["no"] in self._req_by_mr.get(str(m["mr_no"]), [])]
        mr = self._main_mr(mrs)
        if mr and mr["mrp_run_id"] is not None:
            run = self._known_runs.get(int(mr["mrp_run_id"]), run)
        elif mr and run and run["status"] not in {"released", "superseded"}:
            # Component demand from the ERP already reached Stores. A draft run is a separate planning attempt.
            run = None
        checks = self.check_of.get(str(mr["mr_no"]), []) if mr else []
        if request:
            check = next(
                (
                    c
                    for c in checks
                    if c["status"] in {"confirmed", "corrected"} and c["created_at"] <= request["created_at"]
                ),
                None,
            )
        else:
            check = checks[0] if checks else None
        rfq = self._rfq_for(str(request["no"])) if request else None
        location = str(order["location_code"])
        out = [self._erp_stage(order)]

        # MRP run
        if (
            mr is not None
            and mr["source_kind"] == "production_order"
            and (run is None or run["status"] not in {"released", "superseded"})
        ):
            out.append(_stage("mrp", "done", detail="component demand supplied by the ERP"))
        elif run is None:
            planner = self.role_holder("Planner", location)
            out.append(
                _stage(
                    "mrp",
                    "waiting",
                    who=(planner or {}).get("name"),
                    detail="the plan line is in; the planner runs MRP to explode it",
                    action="a planner runs MRP",
                    href="#/mrp",
                )
            )
        else:
            head = self._run_heads.get(int(run["run_id"]), {})
            released = run["status"] == "released"
            superseded = run["status"] == "superseded"
            detail = (
                f"{count(int(head.get('buy_lines') or 0), 'item')} to buy"
                + (f", {count(int(head.get('make_lines') or 0), 'item')} to make" if head.get("make_lines") else "")
                + ("" if released else "" if superseded else "; not released to the store yet")
            )
            planner = self.role_holder("Planner", location) if not released and not superseded else None
            out.append(
                _stage(
                    "mrp",
                    "done" if released or superseded else "waiting",
                    no=str(run["no"]),
                    at=run["released_at"] or run["run_at"],
                    who=self.user_name(run["run_by"]) if released or superseded else (planner or {}).get("name"),
                    detail=("replaced by a newer run" if superseded else detail),
                    action="" if released or superseded else "a planner releases the buy items to the store check",
                    href=f"#/mrp/{run['no']}",
                    label=f"MRP run {run['no']}",
                )
            )

        # store check
        if check is None and request is not None:
            out.append(_stage("check", "done", detail="stock was assessed before the purchase request was raised"))
        elif check is None:
            ready = mr is not None or (run is not None and run["status"] == "released")
            store = self.role_holder("Store", location) if ready else None
            out.append(
                _stage(
                    "check",
                    "waiting" if ready else "todo",
                    who=(store or {}).get("name"),
                    detail=(
                        "the stock check needs to be proposed" if ready else "proposed after the MRP run is released"
                    ),
                    action=(f"{(store or {}).get('name') or 'the storekeeper'} runs the store check" if ready else ""),
                    href="#/store-check",
                )
            )
        else:
            proposed = check["status"] in {"proposed", "confirming"}
            store = self.role_holder("Store", location) if proposed else None
            short = int(check["short_lines"])
            out.append(
                _stage(
                    "check",
                    "waiting" if proposed else "done",
                    no=str(check["no"]),
                    at=check["confirmed_at"] or check["created_at"],
                    who=self.name(str(check["confirmed_by"])) if check["confirmed_by"] else (store or {}).get("name"),
                    detail=(
                        "waiting for the storekeeper to confirm"
                        if proposed
                        else f"confirmed {_short_date(check['confirmed_at'])} · "
                        + (f"{count(short, 'line')} short" if short else "stock covers every line")
                    ),
                    action=(f"{(store or {}).get('name') or 'the storekeeper'} confirms it" if proposed else ""),
                    href=f"#/store-check/{check['no']}",
                    label=f"Store check {check['no']}",
                )
            )

        # shortages
        confirmed = check is not None and check["status"] in {"confirmed", "corrected"}
        short = int(check["short_lines"]) if confirmed and check is not None else 0
        if request is not None and not confirmed and mr is not None:
            out.append(
                _stage(
                    "shortage",
                    "done",
                    no=str(mr["mr_no"]),
                    at=request["created_at"],
                    detail=f"shortfall raised on {request['no']}",
                    href="#/shortages",
                    label=f"Shortage on {mr['mr_no']}",
                )  # fmt: skip
            )
        elif check is None or not confirmed:
            out.append(_stage("shortage", "todo", detail="after the store confirms the check", href="#/shortages"))
        elif short == 0:
            out.append(_stage("shortage", "done", detail="nothing short: stock covers it all", href="#/shortages"))
        elif request is None:
            buyer = self.role_holder("Buyer", location)
            out.append(
                _stage(
                    "shortage",
                    "waiting",
                    no=str(mr["mr_no"]) if mr else None,
                    who=(buyer or {}).get("name"),
                    detail=f"{count(short, 'line')} short with no price",
                    action="a buyer prices what is short",
                    href="#/shortages",
                    label=f"Shortage on {mr['mr_no']}" if mr else "Shortages",
                )
            )
        else:
            out.append(
                _stage(
                    "shortage",
                    "done",
                    no=str(mr["mr_no"]) if mr else None,
                    at=check["confirmed_at"],
                    detail=f"{count(short, 'line')} short",
                    href="#/shortages",
                    label=f"Shortage on {mr['mr_no']}" if mr else "Shortages",
                )
            )

        # purchase request
        if request is None:
            if confirmed and short == 0:
                out.append(_stage("request", "done", detail="nothing to buy", href="#/requisitions"))
            else:
                out.append(_stage("request", "todo", detail="raised when the store confirms what is short"))
        else:
            status = str(request["status"])
            owner = self.name(str(request["owner_code"])) or self.name(str(request["requester"]))
            state = (
                "blocked"
                if status in {"rejected", "cancelled"}
                else "waiting"
                if status in {"draft", "returned"}
                else "done"
            )
            words = {
                "draft": "a draft",
                "returned": "sent back for changes",
                "submitted": "waiting for approval",
                "pending": "waiting for approval",
                "approved": "approved",
                "rejected": "rejected",
                "cancelled": "cancelled",
                "closed": "closed",
            }.get(status, status.replace("_", " "))
            out.append(
                _stage(
                    "request",
                    state,
                    no=str(request["no"]),
                    at=request["submitted_at"] or request["created_at"],
                    who=(owner if state == "waiting" else None),
                    detail=f"{count(int(request['line_count']), 'line')} · {words}",
                    action=f"{owner or 'its owner'} submits it for approval" if status == "draft" else "",
                    href=f"#/requisitions/{request['no']}",
                    label=f"Request {request['no']}",
                )
            )

        # approval
        if request is None:
            if confirmed and not short:
                out.append(_stage("approval", "done", detail="stock covers the demand"))
            else:
                out.append(_stage("approval", "todo", detail="after the request is submitted", href="#/requisitions"))
        else:
            status = str(request["status"])
            approver = self.name(str(request["delegate"] or request["approver"]))
            if status in {"draft", "returned"}:
                out.append(
                    _stage("approval", "todo", detail="not submitted yet", href=f"#/requisitions/{request['no']}")
                )
            elif status in {"submitted", "pending"}:
                out.append(
                    _stage(
                        "approval",
                        "waiting",
                        no=str(request["no"]),
                        at=request["submitted_at"],
                        who=approver,
                        detail=f"waiting for {approver or 'an approver'} to approve",
                        action=f"{approver or 'an approver'} approves it",
                        href=f"#/requisitions/{request['no']}",
                        label=f"Approval of {request['no']}",
                    )
                )
            elif status in {"rejected", "cancelled"}:
                out.append(
                    _stage(
                        "approval",
                        "blocked",
                        no=str(request["no"]),
                        at=request["decided_at"],
                        detail=f"{status}: nothing will be bought from this request",
                        href=f"#/requisitions/{request['no']}",
                        label=f"Approval of {request['no']}",
                    )
                )
            else:
                out.append(
                    _stage(
                        "approval",
                        "done",
                        no=str(request["no"]),
                        at=request["decided_at"],
                        detail=f"approved {_short_date(request['decided_at'])}".strip(),
                        href=f"#/requisitions/{request['no']}",
                        label=f"Approval of {request['no']}",
                    )
                )

        # RFQ
        if rfq is None:
            out.append(
                _stage(
                    "rfq",
                    "done" if confirmed and not short and request is None else "todo",
                    detail="stock covers the demand"
                    if confirmed and not short and request is None
                    else "the buyer sources the approved request",
                    href="#/rfqs",
                )
            )
        else:
            status = str(rfq["status"])
            suppliers = count(int(rfq["suppliers"]), "supplier")
            if status in (
                "draft",
                "waiting_to_send",
            ):  # a prepared RFQ is the buyer's to confirm, whichever state it sits in
                buyer_name = self.name(str(rfq["buyer"])) if rfq["buyer"] else None
                out.append(
                    _stage(
                        "rfq",
                        "waiting",
                        no=str(rfq["no"]),
                        at=rfq["created_at"],
                        who=buyer_name,
                        detail=f"prepared for {suppliers}: {buyer_name or 'a buyer'} confirms sending",
                        action=f"{buyer_name or 'a buyer'} confirms sending it to {suppliers}",
                        href=f"#/rfqs/{rfq['no']}",
                        label=f"RFQ {rfq['no']}",
                    )
                )
            elif status == "sent":
                out.append(
                    _stage(
                        "rfq",
                        "done",
                        no=str(rfq["no"]),
                        at=rfq["sent_at"],
                        detail=f"sent to {suppliers}: waiting for their quotations",
                        action="Suppliers reply to the quotation request. The buyer then compares quotes and selects suppliers.",
                        href=f"#/rfqs/{rfq['no']}",
                        label=f"RFQ {rfq['no']}",
                    )
                )
            elif status in {"cancelled"}:
                out.append(
                    _stage(
                        "rfq",
                        "blocked",
                        no=str(rfq["no"]),
                        at=rfq["created_at"],
                        detail="cancelled",
                        href=f"#/rfqs/{rfq['no']}",
                        label=f"RFQ {rfq['no']}",
                    )
                )
            else:
                out.append(
                    _stage(
                        "rfq",
                        "done",
                        no=str(rfq["no"]),
                        at=rfq["sent_at"] or rfq["created_at"],
                        detail=f"{status}: {count(int(rfq['quotes']), 'quote')} in",
                        href=f"#/rfqs/{rfq['no']}",
                        label=f"RFQ {rfq['no']}",
                    )
                )
        return out

    def _erp_stage(self, order: dict[str, Any]) -> dict[str, Any]:
        sync = self.erp.get(str(order["order_no"]))
        if sync is not None:
            return _stage(
                "erp",
                "done",
                no=str(sync["run_id"]),
                at=sync["finished_at"] or sync["started_at"],
                who=self.user_name(sync["ran_by"]),
                detail=f"the plan line came from the ERP sync ({sync['status']})",
                href="#/erp",
                label="ERP sync",
            )
        return _stage(
            "erp",
            "done",
            no=None,
            at=order["imported_at"] or order["created_at"],
            detail=f"imported into the plan ({order['source'] or 'ERP'})",
            href="#/erp",
            label="ERP sync",
        )

    def components(self, order: dict[str, Any]) -> list[dict[str, Any]]:
        """Follow each component's own store check and purchase line."""
        no = str(order["order_no"])
        run = self._run_for(no)
        params = {"id": order["id"], "no": no, "run": run["run_id"] if run else None}
        rows = (
            self.db.execute(
                text("""
            select q.item_code, coalesce(i.name, q.item_code) as item_name, q.qty, q.unit as uom, q.need_by,
                   m.mr_no, m.status as material_status, m.issued_qty, m.reserved_qty, m.need_qty,
                   c.no as check_no, c.status as check_status, c.uncovered, r.no as request_no,
                   r.status as request_status, f.no as rfq_no, f.status as rfq_status,
                   order_line.no as po_no, order_line.status as po_status, held.status as autopilot_status
            from material_requirement q
            left join item i on i.code = q.item_code
            left join material_request_line m on m.requirement_id = q.id and m.status <> 'cancelled'
            left join lateral (
                select sc.no, sc.status, sl.uncovered from stock_check_line sl
                join stock_check sc on sc.id = sl.check_id
                where sl.mr_line_id = m.id and sc.status <> 'superseded'
                order by sc.id desc limit 1
            ) c on true
            left join material_request_buy b on b.mr_line_id = m.id and b.qty > 0
            left join request r on r.no = b.request_no
            left join lateral (
                select rfq.no, rfq.status from rfq_line l join rfq on rfq.no = l.rfq_no
                where l.request_no = b.request_no and l.request_line_no = b.request_line_no
                  and rfq.status <> 'cancelled'
                order by rfq.created_at desc, rfq.no desc limit 1
            ) f on true
            left join lateral (
                select p.no, p.status from po p join (
                    select s.po_no from po_line_source s
                    where s.request_no = b.request_no and s.request_line_no = b.request_line_no
                      and s.status <> 'cancelled'
                    union
                    select l.po_no from po_line l
                    where l.request_no = b.request_no and l.request_line_no = b.request_line_no
                      and l.status <> 'cancelled'
                ) refs on refs.po_no = p.no
                where p.status not in ('cancelled', 'rejected')
                order by p.no desc limit 1
            ) order_line on true
            left join lateral (
                select d.status from autopilot_demand_link origin
                join autopilot_demand_line d on d.id = origin.demand_id and d.status = 'held'
                where origin.document_type = 'requirement' and origin.role = 'origin'
                  and origin.document_ref = cast(q.id as text)
                limit 1
            ) held on true
            where (q.production_order_id = :id
                or (q.mrp_run_id = :run and q.mrp_demand_ref = :no)) and q.status <> 'cancelled'
            order by q.need_by, q.item_code, q.id, b.id
            """),
                params,
            )
            .mappings()
            .all()
        )
        components = [
            {
                "item": row["item_name"],
                "item_code": row["item_code"],
                "qty": format_qty(row["qty"]),
                "uom": row["uom"],
                "need_by": row["need_by"].isoformat(),
                **_component_stage(dict(row)),
            }  # fmt: skip
            for row in rows
        ]
        if not run:
            return components
        # Released buy lines above carry their own downstream state. Keep showing the run's other components.
        planned = self.db.execute(
            text("""
            select l.item_code, coalesce(l.item_name, l.item_code) as item_name,
                   coalesce(claim.qty, peg.qty, l.gross) as qty, l.uom,
                   coalesce(claim.need_on, l.need_date) as need_date, claim.parent_due,
                   claim.parent_lead_days, claim.parent,
                   case when l.planning_result ? 'claims' then coalesce(peg.qty, 0) else l.net end as net,
                   l.make_or_buy
            from mrp_line l
            left join lateral (
                select sum(cast(p.entry->>'qty' as numeric)) over () as qty,
                       cast(p.entry->>'need_on' as date) as need_on,
                       cast(p.entry->>'parent_due' as date) as parent_due,
                       cast(p.entry->>'parent_lead_days' as integer) as parent_lead_days,
                       p.entry->>'parent' as parent
                from jsonb_array_elements(l.planning_result->'claims') p(entry)
                where p.entry->>'demand_ref' = :no order by need_on, parent limit 1
            ) claim on true
            left join lateral (
                select sum(cast(p.entry->>'qty' as numeric)) as qty
                from jsonb_array_elements(l.planning_result->'pegs') p(entry)
                where p.entry->>'demand_ref' = :no
            ) peg on true
            where l.run_id = :run and l.level > 0 and (
                claim.qty is not null or (not coalesce(l.planning_result ? 'claims', false)
                and (peg.qty is not null or l.pegged_order_no = :no)))
            order by l.level, l.item_code
            """),
            params,
        ).mappings()
        released_items = {row["item_code"] for row in rows}
        components.extend(
            {
                "item": row["item_name"],
                "item_code": row["item_code"],
                "qty": format_qty(row["qty"]),
                "uom": row["uom"],
                "need_by": row["need_date"].isoformat(),
                "parent_due": row["parent_due"].isoformat() if row["parent_due"] else None,
                "parent_lead_days": row["parent_lead_days"],
                "parent": row["parent"],
                "no": run["no"],
                "href": f"#/mrp/{run['no']}",
                "stage": (
                    "Covered by stock or supply"
                    if row["net"] == 0
                    else "Planned to make"
                    if row["make_or_buy"] == "make"
                    else "Planned to buy"
                ),
                "state": "done" if row["net"] == 0 else "waiting",
            }  # fmt: skip
            for row in planned
            if row["item_code"] not in released_items
        )
        return components

    def rows(self, *, include_components: bool = False) -> list[dict[str, Any]]:
        out = []
        for order in self.orders:
            stages = self.stages(order)
            current = next((s for s in stages if s["state"] in {"waiting", "blocked"}), None)
            if current is None:  # nothing is waiting on a person, but a step is still not started
                current = next((s for s in stages if s["state"] == "todo"), None)
            done = all(s["state"] == "done" for s in stages)
            out.append(
                {
                    "no": str(order["order_no"]),
                    "plan_no": str(order["order_no"]),
                    "order_no": str(order["order_no"]),
                    "item_code": str(order["product_code"]),
                    "item_name": str(order["item_name"]),
                    "qty": format_qty(order["qty"]),
                    "uom": str(order["uom"]),
                    "need_by": order["need_by"].isoformat() if order["need_by"] else None,
                    "location_code": str(order["location_code"]),
                    "state": (
                        "done"
                        if done
                        else "blocked"
                        if current and current["state"] == "blocked"
                        else "waiting"
                        if current and current["state"] == "waiting"
                        else "todo"
                    ),
                    "stage": current["key"] if current else "done",
                    "stage_name": current["name"] if current else "Done",
                    "waiting_on": (current or {}).get("who"),
                    "stages": stages,
                    **({"components": self.components(order)} if include_components else {}),
                }
            )
        return out


def lines(db: Session, *, plan_no: str | None = None) -> list[dict[str, Any]]:
    """One row per open plan line with its seven stages; `plan_no` narrows it to one line."""
    return _Chain(db, plan_no).rows(include_components=plan_no is not None)


@dataclass
class ProductionCover:
    no: str
    location: str
    need_by: date
    planned: bool
    product_code: str
    in_stock: int = 0
    on_way: int = 0
    on_order: int = 0
    short: int = 0
    store: int = 0
    store_checks: set[str] = field(default_factory=set)

    def at_risk(self, today: date) -> bool:
        covered = self.planned and not self.short and not self.store and self.on_way == self.on_order
        return not covered and self.need_by <= today + timedelta(days=RISK_HORIZON_DAYS)

    def add_part(self, part: dict[str, Any]) -> None:
        stage = part["stage"]
        if stage in {"Issued", "Ready to issue", "Covered by stock or supply", "Received"}:
            self.in_stock += 1
        elif stage in {"Confirm stock check", "Awaiting stock check", "Waiting for Stores"}:
            self.store += 1
            if stage == "Confirm stock check":
                self.store_checks.add(str(part["no"]))
        elif part["state"] == "blocked":
            self.short += 1
        else:
            self.on_way += 1
            self.on_order += stage == "On order"


def lines_and_cover(
    db: Session, today: date, *, plan_no: str | None = None
) -> tuple[list[dict[str, Any]], list[ProductionCover]]:
    chain = _Chain(db, plan_no)
    rows = chain.rows(include_components=plan_no is not None)
    orders = {str(order["order_no"]): order for order in chain.orders}
    covers = []
    for row in rows:
        order = orders[row["plan_no"]]
        planned = any(stage["key"] == "mrp" and stage["state"] == "done" for stage in row["stages"])
        cover = ProductionCover(
            row["plan_no"], row["location_code"], order["need_by"] or today, planned, row["item_code"]
        )
        if planned:
            for part in row["components"] if plan_no is not None else chain.components(order):
                cover.add_part(part)
        covers.append(cover)
    return rows, covers


def _component_stage(row: dict[str, Any]) -> dict[str, Any]:
    if row["material_status"] == "issued":
        return {"stage": "Issued", "state": "done", "no": row["mr_no"], "href": f"#/material-requests/{row['mr_no']}"}
    if row["po_no"]:
        stage, state = {
            "draft": ("Draft order", "waiting"),
            "submitted": ("Order awaiting approval", "waiting"),
            "approved": ("Order ready to send", "waiting"),
            "received": ("Received", "done"),
            "closed": ("Received", "done"),
        }.get(row["po_status"], ("On order", "done"))
        return {"stage": stage, "state": state, "no": row["po_no"], "href": f"#/purchase-orders/{row['po_no']}"}
    if row["rfq_no"]:
        draft = row["rfq_status"] == "draft"
        return {
            "stage": "RFQ ready to send" if draft else "RFQ in progress", "state": "waiting" if draft else "done",
            "no": row["rfq_no"], "href": f"#/rfqs/{row['rfq_no']}",
        }  # fmt: skip
    if row["request_no"]:
        stage, state = {
            "submitted": ("Waiting for approval", "waiting"),
            "approved": ("Ready for sourcing", "waiting"),
            "returned": ("Sent back", "blocked"),
            "rejected": ("Request rejected", "blocked"),
            "cancelled": ("Request cancelled", "blocked"),
        }.get(row["request_status"], ("Draft request", "waiting"))
        return {"stage": stage, "state": state, "no": row["request_no"], "href": f"#/requisitions/{row['request_no']}"}
    if row["autopilot_status"] == "held":
        return {
            "stage": "Held by an automated action",
            "state": "blocked",
            "no": row["mr_no"],
            "href": f"#/material-requests/{row['mr_no']}" if row["mr_no"] else "",
        }
    if row["check_status"] == "proposed":
        return {
            "stage": "Confirm stock check", "state": "waiting", "no": row["check_no"],
            "href": f"#/store-check/{row['check_no']}",
        }  # fmt: skip
    if row["mr_no"]:
        if row["reserved_qty"] and row["reserved_qty"] + row["issued_qty"] >= row["need_qty"]:
            stage, state = "Ready to issue", "done"
        elif row["check_status"] in {"confirmed", "corrected"}:
            stage, state = ("Shortage", "blocked") if row["uncovered"] > 0 else ("Awaiting supply", "waiting")
        else:
            stage, state = "Awaiting stock check", "waiting"
        return {"stage": stage, "state": state, "no": row["mr_no"], "href": f"#/material-requests/{row['mr_no']}"}
    return {"stage": "Waiting for Stores", "state": "waiting"}


def _plan_of(db: Session, kind: str, no: str) -> str | None:
    """The plan line a record belongs to, following the links the path keeps; None when it is not tied to one."""
    if kind == "plan":
        found = db.execute(text("select order_no from production_order where order_no = :n"), {"n": no}).scalar()
        if found is None:
            raise NotInChain(f"There is no plan line {no}.")
        return str(found)
    mr_no: str | None = None
    if kind == "mrp":
        row = db.execute(
            text(
                "select l.pegged_order_no, r.plan_no from mrp_run r left join mrp_line l on l.run_id = r.id "
                "where r.no = :n order by (l.pegged_order_no is null), l.level, l.line_no limit 1"
            ),
            {"n": no},
        ).first()
        if row is None:
            raise NotInChain(f"There is no MRP run {no}.")
        if row[0]:
            return str(row[0])
        if (
            row[1]
            and db.execute(
                text("select 1 from production_order where order_no = :n and status = 'open'"), {"n": str(row[1])}
            ).first()
        ):
            return str(row[1])
        # the run planned a top-level product: the plan line that asked for it
        found = db.execute(
            text(
                "select p.order_no from mrp_run r join mrp_line l on l.run_id = r.id and l.level = 0 "
                "join production_order p on p.product_code = l.item_code and p.status = 'open' "
                "where r.no = :n order by p.need_by, p.order_no limit 1"
            ),
            {"n": no},
        ).scalar()
        return str(found) if found else None
    if kind == "check":
        mr_no = db.execute(text("select mr_no from stock_check where no = :n"), {"n": no}).scalar()
        if mr_no is None:
            raise NotInChain(f"There is no store check {no}.")
    elif kind == "shortage":
        found = db.execute(text("select no from material_request where no = :n"), {"n": no}).scalar()
        if found is None:
            raise NotInChain(f"There is no material request {no}.")
        mr_no = str(found)
    elif kind in {"request", "approval"}:
        row = db.execute(
            text(
                "select l.mr_no from material_request_buy b join material_request_line l on l.id = b.mr_line_id "
                "where b.request_no = :n order by b.id limit 1"
            ),
            {"n": no},
        ).first()
        if row is None:
            row = db.execute(text("select source_ref from request where no = :n"), {"n": no}).first()
        if row is None:
            raise NotInChain(f"There is no request {no}.")
        mr_no = str(row[0]) if row[0] else None
    elif kind == "rfq":
        row = db.execute(
            text(
                "select coalesce(f.request_no, (select min(request_no) from rfq_line where rfq_no = f.no)) as req "
                "from rfq f where f.no = :n"
            ),
            {"n": no},
        ).first()
        if row is None or row[0] is None:
            if db.execute(text("select 1 from rfq where no = :n"), {"n": no}).first() is None:
                raise NotInChain(f"There is no RFQ {no}.")
            return None
        mr_no = db.execute(
            text(
                "select l.mr_no from material_request_buy b join material_request_line l on l.id = b.mr_line_id "
                "where b.request_no = :n order by b.id limit 1"
            ),
            {"n": str(row[0])},
        ).scalar()
        if mr_no is None:
            mr_no = db.execute(text("select source_ref from request where no = :n"), {"n": str(row[0])}).scalar()
    else:
        raise NotInChain(f"There is no record of that kind ({kind}).")
    if not mr_no:
        return None
    row2 = db.execute(
        text(
            "select coalesce(p.order_no, demand.order_no, ml.pegged_order_no) from material_request m "
            "join material_request_line l on l.mr_no = m.no "
            "join material_requirement q on q.id = l.requirement_id "
            "left join production_order p on p.id = m.production_order_id "
            "left join production_order demand on demand.order_no = q.mrp_demand_ref "
            "left join mrp_line ml on ml.run_id = q.mrp_run_id and ml.line_no = q.mrp_line_no "
            "where m.no = :n order by (p.order_no is null), (demand.order_no is null), ml.level, l.line_no limit 1"
        ),
        {"n": str(mr_no)},
    ).scalar()
    if row2:
        return str(row2)
    # an MRP plan's request has no production order of its own: its run planned the top-level product
    run_id = db.execute(
        text(
            "select q.mrp_run_id from material_request_line l join material_requirement q on q.id = l.requirement_id "
            "where l.mr_no = :n and q.mrp_run_id is not null order by l.line_no limit 1"
        ),
        {"n": str(mr_no)},
    ).scalar()
    if run_id is None:
        return None
    found = db.execute(
        text(
            "select p.order_no from mrp_line l join production_order p on p.product_code = l.item_code "
            "and p.status = 'open' where l.run_id = :r and l.level = 0 order by p.need_by, p.order_no limit 1"
        ),
        {"r": int(run_id)},
    ).scalar()
    return str(found) if found else None


def chain(db: Session, kind: str, no: str) -> dict[str, Any]:
    """The trace of one record: the plan line it came from, every stage it reached, and where it stands."""
    if kind not in SCREENS:
        raise NotInChain(f"There is no trace of that kind ({kind}).")
    plan_no = _plan_of(db, kind, no)
    if plan_no is None:
        raise NotInChain(
            f"{STAGE_NAMES.get(kind, kind)} {no} is not on a plan line yet, so it has no Plan tracker history."
        )
    rows = [r for r in _Chain(db, plan_no, focus=(kind, no)).rows() if r["no"] == plan_no]
    if not rows:
        raise NotInChain(f"There is no {STAGE_NAMES.get(kind, kind).lower()} {no} in an open plan line.")
    line = rows[0]
    trace = []
    for st in line["stages"]:
        trace.append(
            {
                "kind": st["key"],
                "no": st["no"],
                "label": st["label"],
                "status": st["state"],
                "at": st["at"],
                "href": st["href"],
                "who": st["who"],
                "current": bool(
                    (kind == "plan" and st["key"] == line["stage"]) or (st["key"] == kind and str(st["no"] or "") == no)
                ),
            }
        )
    return {
        "kind": kind,
        "no": no,
        "plan_no": line["no"],
        "stage": line["stage"],
        "title": f"{line['item_name']} · {line['qty']} {line['uom']} needed by {line['need_by'] or '—'}",
        "screen": SCREENS[kind],
        "rows": trace,
    }


def next_step(db: Session, kind: str, no: str) -> dict[str, Any]:
    """What happens next for that record, in one plain sentence, and the screen the person opens."""
    if kind not in SCREENS:
        raise NotInChain(f"There is no trace of that kind ({kind}).")
    plan_no = _plan_of(db, kind, no)
    if plan_no is None:
        raise NotInChain(f"{STAGE_NAMES.get(kind, kind)} {no} is not on a plan line yet, so there is nothing after it.")
    rows = [r for r in _Chain(db, plan_no, focus=(kind, no)).rows() if r["no"] == plan_no]
    if not rows:
        raise NotInChain(f"There is no {STAGE_NAMES.get(kind, kind).lower()} {no} in an open plan line.")
    line = rows[0]
    stages = line["stages"]
    if kind in {"check", "shortage", "request", "approval", "rfq"}:
        start = next(i for i, (key, _) in enumerate(STAGES) if key == kind)
        stages = stages[start:]
    rfq = stages[-1]
    if rfq["state"] == "done" and rfq["action"]:
        return {
            "message": rfq["action"],
            "screen": rfq["href"],
            "label": _screen_label("rfq"),
            "stage": "rfq",
            "state": "waiting",
        }
    current = next((s for s in stages if s["state"] in {"waiting", "blocked"}), None)
    if current is None:
        current = next((s for s in stages if s["state"] == "todo"), None)
    if current is None:
        if rfq["no"] is None:
            return {
                "message": "Stock covers the demand. Stores issue the material when it is needed.",
                "screen": "#/material-requests",
                "label": "Open material requests",
                "stage": "done",
                "state": "done",
            }
        return {
            "message": f"{line['item_name']} ({line['no']}): the flow is complete, the quotation request is out.",
            "screen": "#/plan-tracker",
            "label": "Open Plan tracker",
            "stage": "done",
            "state": "done",
        }
    return {
        "message": _sentence(line, current),
        "screen": current["href"],
        "label": _screen_label(current["key"]),
        "stage": current["key"],
        "state": current["state"],
    }


def _screen_label(key: str) -> str:
    return {
        "erp": "Open the ERP connection",
        "mrp": "Open the MRP run",
        "check": "Open the store check",
        "shortage": "Open the shortages",
        "request": "Open the request",
        "approval": "Open the request",
        "rfq": "Open the quotation request",
    }[key]


def _sentence(line: dict[str, Any], stage: dict[str, Any]) -> str:
    """One plain sentence: what just happened, and who acts next (the stage says it in words already)."""
    plan = f"{line['qty']} {line['uom']} of {line['item_code']} ({line['no']}, needed by {line['need_by'] or '—'})"
    who = stage.get("who")
    action = stage.get("action") or stage.get("detail")
    if stage["state"] == "blocked":
        return f"{stage['label']} stopped: {stage['detail']}. Nothing more happens for this plan line."
    if stage["state"] == "todo":
        return f"{plan}: the next step is {stage['name'].lower()} — {action}."
    if stage["key"] == "mrp":
        if stage["no"]:
            return f"{stage['label']} done: {stage['detail']}." + (f" Next: {action}." if action else "")
        return f"Plan line {plan} is in. Next: {action}."
    if stage["key"] == "check":
        if stage["no"]:
            return (
                f"{stage['label']} is waiting: {who or 'the storekeeper'} confirms it, then the shortages and the "
                "purchase request follow."
            )
        return f"{str(action or 'Stores run the stock check').rstrip('.').capitalize()}."
    if stage["key"] == "shortage":
        return f"{stage['label']} confirmed: {stage['detail']}." + (f" Next: {action}." if action else "")
    if stage["key"] == "request":
        if stage["no"]:
            return f"{stage['label']} is {stage['detail'].split(' · ')[-1]}." + (f" Next: {action}." if action else "")
        return f"Plan line {plan}: the store has not raised a purchase request yet."
    if stage["key"] == "approval":
        if stage["no"]:
            return f"{stage['label']}: {stage['detail']}, then a buyer prepares the quotation request."
        return f"Plan line {plan}: the request is not submitted for approval yet."
    if stage["key"] == "rfq":
        if stage["no"]:
            return f"{stage['label']} is prepared for {stage['detail'].split(':')[0].replace('prepared for ', '')}; waiting for {who or 'a buyer'} to confirm sending."
        return f"Plan line {plan}: a buyer prepares the quotation request after approval."
    return f"Plan line {plan}: {action or stage['detail'] or 'waiting'}."
