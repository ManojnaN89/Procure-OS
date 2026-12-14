"""The Admin board (configuration only): what blocks go-live, failed background jobs, logins not set up, imports that
left rows out, and the AI calls of the day against the free tier's limit. No business figures."""

import re
from datetime import datetime, time, timedelta
from typing import Any

from p2p.ai_steps.gateway import DEFAULT_LIMITS
from p2p.formulas import boards as rules
from p2p.formulas.calendar import IST
from p2p.formulas.words import count
from p2p.invoices.trace import People
from p2p.platform import checklist, exceptions, invites
from p2p.platform.boards.common import Env, Row, as_date, day, kpi, rec
from p2p.platform.rows import rows as _rows

GO_LIVE = "#/configuration/go-live"
IMPORT_DAYS = 7
IMPORTS_HREF = "#/integrations/erp?imports=attention"


def blockers_figure(view: dict[str, Any]) -> tuple[dict[str, str], list[dict[str, Any]]]:
    failing = [
        {**c, "problems": [re.sub(r" \(SEP-\d+\)", "", problem) for problem in c.get("problems", [])]}
        for a in view["areas"]
        for c in a["checks"]
        if not c["ok"] and c["severity"] == "blocker"
    ]
    live = view["state"] == "live"
    label = "Setup checks failing" if live else "Go-live blockers"
    sub = failing[0]["title"] if failing else ("every setup check passes" if live else "ready to go live")
    return kpi("blockers", label, str(len(failing)), sub, rules.RED if failing else "", GO_LIVE), failing


def failed_jobs(env: Env) -> list[dict[str, Any]]:
    return exceptions.for_user(env.db, env.uid, env.today, env.calendar, kind="job_failed")


def jobs_figure(rows: list[dict[str, Any]]) -> dict[str, str]:
    sub = (
        str(rows[0].get("title") or rows[0].get("kind_title") or "Background job")
        if rows
        else "email, timers, mailbox and ERP sync ran"
    )
    return kpi(
        "jobs", "Failed background jobs", str(len(rows)), sub, rules.RED if rows else "", "#/audit-jobs/failed-jobs"
    )


def logins_figure(env: Env) -> dict[str, str]:
    states = list(invites.statuses(env.ctx.slug).values())
    invited, expired = states.count("Invited"), states.count("Expired")
    waiting = invited + expired
    sub = f"{invited} invited, {expired} expired" if waiting else "No active logins waiting for setup"
    return kpi("logins", "Logins not set up", str(waiting), sub, rules.AMBER if expired else "",
               "#/configuration/people-roles?people=setup")  # fmt: skip


def imports(env: Env) -> list[dict[str, Any]]:
    """Recent demand imports and master uploads that left rows out, and failed ERP syncs."""
    since = env.today - timedelta(days=IMPORT_DAYS)
    if not env.can("admin.settings"):
        return []
    people = People(env.db)
    rows = _rows(
        env.db,
        """
        select 'Demand import ' || id as title, imported_at as at, rejected as left_out, imported_by as owner, id, 'demand' as kind from demand_import
        where imported_at >= :s and rejected > 0
        union all
        select 'ERP sync ' || id, started_at, null, null, id, 'erp' from erp_sync_run where started_at >= :s and status = 'failed'
        union all
        select 'Master upload · ' || entity_id, at, (after->>'rejected')::int, actor_id, id, 'master'
        from audit_event where at >= :s and action = 'masters.import' and (after->>'rejected')::int > 0
        order by 2 desc
        """,
        s=since,
    )
    return [
        {
            **row,
            "record": row["title"],
            "reason": f"{count(row['left_out'], 'row')} left out" if row["left_out"] else "Sync failed",
            "due": as_date(row["at"]),
            "owner": people.display(people(row["owner"])),
            "nextStep": "Check the rejected rows and correct the source file"
            if row["left_out"]
            else "Review the sync log before retrying",
            "href": f"#/demand?tab=loaded&import={row['id']}"
            if row["kind"] == "demand" and env.can("demand.import")
            else f"#/erp/{row['id']}"
            if row["kind"] == "erp"
            else "#/integrations/erp?tab=master-data"
            if row["kind"] == "master"
            else "",
            "action": "Open sync" if row["kind"] == "erp" else "Open import",
        }
        for row in rows
    ]


def imports_figure(env: Env, rows: list[dict[str, Any]]) -> dict[str, str]:
    if rows:
        first = rows[0]
        left = f" · {count(int(first['left_out']), 'row')} left out" if first["left_out"] else " · failed"
        sub = f"{first['title']}, {day(as_date(first['at']), env.today)}{left}"
    else:
        sub = f"every import of the last {IMPORT_DAYS} days loaded cleanly"
    # one import to look at opens its own left-out rows; several open the list of them
    href = rows[0]["href"] if len(rows) == 1 and rows[0]["href"] else IMPORTS_HREF
    return kpi("imports", "Imports needing attention", str(len(rows)), sub, rules.AMBER if rows else "",
               href)  # fmt: skip


def own_rows(env: Env, failing: list[dict[str, Any]], jobs: list[dict[str, Any]]) -> list[Row]:
    out = [
        Row(title=c["title"], detail="; ".join(c.get("problems") or [])[:160], reason="Go-live check", tone=rules.RED,
            href=c.get("link") or GO_LIVE, action="Fix", icon="list-check")
        for c in failing
    ]  # fmt: skip
    out += [
        Row(title=str(j.get("title") or j.get("kind_title") or "Background job"), record=str(j.get("ref") or ""), href=str(j.get("link") or "#/audit-jobs/failed-jobs"),
            detail=str(j.get("reason") or ""), reason="Background job", tone=rules.RED, action="Review", icon="clock",
            since=as_date(j.get("since")))
        for j in jobs
    ]  # fmt: skip
    return out


def ai_calls(env: Env) -> list[dict[str, Any]]:
    start = datetime.combine(env.today, time(0), IST)
    return _rows(
        env.db,
        "select provider, model, count(*) as calls, max(at) as last_at from model_call where at >= :s "
        "and provider is not null group by 1, 2 order by 3 desc",
        s=start,
    )


def ai_chart(calls: list[dict[str, Any]]) -> dict[str, Any]:
    bars = []
    for c in calls:
        key = f"{c['provider']}/{c['model']}"
        limit = DEFAULT_LIMITS.get(key) or DEFAULT_LIMITS.get(str(c["provider"]))
        rpd = limit.rpd if limit else None
        bars.append({"label": key, "value": int(c["calls"]), "limit": rpd,
                     "tone": rules.RED if rpd and c["calls"] >= rpd else ""})  # fmt: skip
    return {
        "key": "ai", "kind": "bullets", "title": "AI calls today", "sub": "against each free tier's daily limit",
        "series": [
            {"key": "ok", "label": "within limit", "color": "#0F6F6B"},
            {"key": "over", "label": "limit reached", "color": "#B42318"},
        ],
        "bars": bars, "empty": "" if bars else "No AI call yet today.",
    }  # fmt: skip


def recommendations(view: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    out = []
    counts = view["counts"]
    open_areas = [a for a in view["areas"] if not a["ok"]]
    if open_areas:
        nxt = open_areas[0]
        out.append(rec("Onboarding", f"{counts['done']} of {counts['areas']} areas done", f"Next: {nxt['title']}.",
                       "Open Company onboarding", "#/company-setup"))  # fmt: skip
    if rows:
        out.append(rec("Master data", f"{count(len(rows), 'import')} to review",
                       f"{rows[0]['title']} needs a look: rows were left out or the run failed.", "Open the import log",
                       IMPORTS_HREF))  # fmt: skip
    return out


def board(env: Env) -> dict[str, Any]:
    view = checklist.view(env.db, env.ctx.slug)
    blockers, failing = blockers_figure(view)
    jobs = failed_jobs(env) if env.can("audit.view") else []
    rows = imports(env)
    figures = [blockers, jobs_figure(jobs), logins_figure(env) if env.can("admin.users") else
               kpi("logins", "Logins not set up", "0", "", "", "#/configuration/people-roles"), imports_figure(env, rows)]  # fmt: skip
    if failing:
        title = f"{count(len(failing), 'go-live blocker')} left: {failing[0]['title'].rstrip('.')}."
    else:
        title = "Setup is complete." if view["state"] == "live" else "Ready to go live."
    if jobs:
        title += f" {count(len(jobs), 'background job')} failed."
    return {
        "headline": title,
        "action": {"label": "Open Go-live", "href": GO_LIVE},
        "kpis": figures,
        "rows": own_rows(env, failing, jobs),
        "recommendations": recommendations(view, rows),
        "charts": [ai_chart(ai_calls(env))],
    }
