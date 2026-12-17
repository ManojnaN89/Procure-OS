"""Activity and line cover for the documents the Track reader can show."""

from collections import defaultdict
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from p2p.agents import ai_feed, autopilot, autopilot_visibility
from p2p.platform import audit
from p2p.platform.rows import rows

if TYPE_CHECKING:
    from p2p.invoices.track import Reader


def _audit(reader: "Reader", kind: str, ref: str, no: str, details: bool) -> list[dict[str, Any]]:
    activity: list[dict[str, Any]] = []
    after = 0
    while True:
        page = audit.activity(reader.db, kind, ref, after_id=after, limit=100, include_reason=details)
        for entry in page["items"]:
            # The decision itself supplies the check results below.
            if entry["action"] == "autopilot.decision":
                continue
            activity.append({**entry, "no": no, "changes": entry["changes"] if details else []})
        if (after := page["next_after_id"]) is None:
            return activity


def _material(reader: "Reader", documents: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not documents:
        return [], []
    lines = rows(
        reader.db,
        """
        select m.no, m.order_no, ml.id, ml.need_qty, ml.uom, ml.reserved_qty, ml.issued_qty, ml.status,
               coalesce(i.name, ml.item_code) as item, d.id as demand_id, d.status as demand_status,
               stop.reason_code, stop.reason_text, q.import_id, p.import_id as header_import_id,
               exists (select 1 from material_request_buy b join request r on r.no = b.request_no
                       join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no
                       where b.mr_line_id = ml.id and r.status not in ('cancelled', 'rejected')
                         and rl.status <> 'cancelled') as buying
        from material_request m join material_request_line ml on ml.mr_no = m.no
        join material_requirement q on q.id = ml.requirement_id
        left join production_order p on p.id = q.production_order_id
        left join item i on i.code = ml.item_code
        left join lateral (
            select dl.demand_id from autopilot_demand_link dl join autopilot_demand_line source on source.id = dl.demand_id
            where dl.document_type = 'material_request' and dl.document_ref = m.no
              and dl.document_line = ml.line_no::text and dl.role = 'origin'
              and (exists (select 1 from autopilot_demand_link o where o.demand_id = dl.demand_id
                   and o.document_type = 'requirement' and o.document_ref = ml.requirement_id::text and o.role = 'origin')
                   or (source.source_kind in ('manual', 'plain_words') and source.first_seen_at >= m.created_at))
            order by dl.demand_id desc limit 1
        ) linked on true
        left join autopilot_demand_line d on d.id = linked.demand_id
        left join lateral (
            select l.reason_code, l.reason_text from autopilot_log l
            where l.decision = 'stop' and l.task_id is not distinct from d.task_id
              and ((l.subject_type = 'autopilot_demand_line' and l.subject_ref = d.id::text)
                   or (l.subject_type = 'request' and l.task_id is not null))
            order by l.id desc limit 1
        ) stop on d.status = 'held'
        where m.no = any(:documents) order by m.no, ml.line_no
        """,
        documents=documents,
    )
    imports: dict[int, str] = {}
    origins: dict[str, dict[str, Any]] = {}
    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for line in lines:
        if line["demand_id"] is not None:
            origins[str(line["demand_id"])] = line
        if line["header_import_id"]:
            imports[line["header_import_id"]] = line["order_no"]
        imports[line["import_id"]] = line["order_no"]
        state, reason = _line_state(line)
        grouped[line["no"], line["order_no"], state, reason].append(
            {
                "item": line["item"],
                "qty": line["need_qty"],
                "uom": line["uom"],
                "stock": line["reserved_qty"] + line["issued_qty"],
            }
        )
    timeline = [entry for ref, no in imports.items() for entry in _audit(reader, "demand_import", str(ref), no, False)]
    decisions = rows(
        reader.db,
        """
        select l.*, u.display_name as owner from autopilot_log l
        left join user_profile u on u.user_id = l.assignee_id
        where l.subject_type = 'autopilot_demand_line' and l.subject_ref = any(:ids) and l.phase = 'decision'
        """,
        ids=list(origins),
    )
    for entry in decisions:
        line = origins[entry["subject_ref"]]
        timeline.append(_decision(line["order_no"], {**entry, "at": entry["occurred_at"],
            "version": entry["subject_version"]}, item=line["item"], details=False))  # fmt: skip
    return [
        {"no": no, "order_no": order, "state": state, "reason": reason, "lines": items}
        for (no, order, state, reason), items in grouped.items()
    ], timeline


def _public_reason(code: str | None) -> str:
    return {"stale_data": autopilot.STALE_ERP_REASON, "duplicate": "Open demand needs review", "autopilot_off": "Autopilot is off",
            "work_held": "Owner review needed", "unclear_rule": "Rule needs review", "allowed": "Applicable checks passed",
            "stage_external": "The ERP owns this step", "stage_off": "This step is off", "trial_mode": "Trial"}.get(
        code or "", "Needs review"
    )  # fmt: skip


def _line_state(line: dict[str, Any]) -> tuple[str, str]:
    if line["status"] == "cancelled":
        return "Cancelled", ""
    if line["demand_status"] == "held":
        return "Held", _public_reason(line["reason_code"])
    if line["reserved_qty"] + line["issued_qty"] >= line["need_qty"]:
        return "Covered by stock", ""
    return ("Being bought" if line["buying"] else "Waiting for stock check"), ""


def _decision(no: str, row: dict[str, Any], *, item: str | None = None, details: bool) -> dict[str, Any]:
    decision = {
        key: row.get(key)
        for key in (
            "action",
            "decision",
            "checks",
            "at",
            "version",
            "reason",
            "policy_revision",
            "owner",
            "trial_outcome",
        )
    }
    if not details:
        decision["reason"] = _public_reason(row["reason_code"])
        decision["checks"] = [
            {"code": c["code"], "status": c["status"], "evidence": c["evidence"] if c["code"] == "stale_data" else {}}
            for c in row["checks"]
        ]
    return {"id": row["id"], "no": no, "at": row["at"], "actor": "Autopilot", "decision": decision, "item": item}


def build(reader: "Reader", stages: list[dict[str, Any]]) -> dict[str, Any]:
    activity: list[dict[str, Any]] = []
    groups, material_activity = _material(
        reader, [item["no"] for stage in stages if stage["stage"] == "material_request" for item in stage["items"]]
    )
    activity.extend(material_activity)
    releases = []
    for stage in stages:
        kind = stage["stage"]
        for item in stage["items"]:
            no = item["no"]
            details = reader.can_read_amount(kind, no)
            activity.extend(_audit(reader, kind, no, no, details))
            if kind in {"request", "po", "rfq"}:
                checks_visible = details and ai_feed.can_read(reader.db, reader.user_id, {"type": kind, "ref": no})
                activity.extend(
                    _decision(no, row, details=checks_visible)
                    for row in autopilot_visibility.decisions(reader.db, kind, no)
                )
            if kind == "po" and reader.has(kind, no, "po.create", "po.send"):
                releases.extend(
                    rows(
                        reader.db,
                        """
                    select p.no, r.available_at, coalesce(s.trade_name, s.legal_name) as supplier
                    from autopilot_po_release r join po p on p.no = r.po_no and p.version = r.version
                    join supplier s on s.code = p.supplier_code
                    where p.no = :no and r.state = 'held'
                """,
                        no=no,
                    )
                )
    for release in releases:
        release["href"] = f"#/purchase-orders/{quote(release['no'], safe='')}"
    return {
        "line_groups": groups,
        "activity": sorted(activity, key=lambda row: (row["at"], row["id"])),
        "releases": releases,
    }
