"""Administrator changes to AI model settings and the company budget."""

import json
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps import costs, model_config, model_routes
from p2p.ai_steps.adapters import ModelError
from p2p.ai_steps.gateway import Gateway, build_adapter, load_routes
from p2p.formulas.calendar import business_now
from p2p.platform import crypto, setting_changes
from p2p.platform.routing import TenantContext
from p2p.platform.sod import user


def _lock(db: Session, key: str) -> None:
    db.execute(text("select pg_advisory_xact_lock(hashtext(:key))"), {"key": key})


def _record(db: Session, ctx: TenantContext, key: str, old: Any, new: Any, reason: str) -> None:
    change_id = setting_changes.record_applied(
        db,
        user(ctx.user_id),
        tenant=ctx.slug,
        area="ai_models",
        key=key,
        old=old,
        new=new,
        reason=reason,
    )
    db.commit()
    setting_changes.outbox_send(db, ctx.slug, [change_id])


def _provider(db: Session, name: str) -> dict[str, Any]:
    suffix = db.execute(
        text("select key_suffix from ai_model_config where kind = 'provider' and name = :name"),
        {"name": name},
    ).scalar()
    return {
        "id": name,
        "label": model_routes.PROVIDERS[name],
        "key_set": suffix is not None,
        "key_suffix": suffix,
        "development_key": suffix is None and bool(model_routes.model_key(name)),
        "test_model": model_routes.DEFAULT_MODELS[name],
    }


def set_provider(db: Session, ctx: TenantContext, name: str, key: str | None) -> dict[str, Any]:
    _lock(db, f"ai:provider:{name}")
    previous = _provider(db, name)
    if key is not None:
        db.execute(
            text("""
                insert into ai_model_config (kind, name, credential, key_suffix)
                values ('provider', :name, :credential, :suffix)
                on conflict (kind, name) do update set credential = excluded.credential, key_suffix = excluded.key_suffix
            """),
            {"name": name, "credential": crypto.encrypt(key), "suffix": key[-4:]},
        )
    elif previous["key_set"]:
        db.execute(text("delete from ai_model_config where kind = 'provider' and name = :name"), {"name": name})
    else:
        return previous
    # Keep both the key and its suffix out of the change history and the email.
    _record(
        db,
        ctx,
        model_routes.PROVIDERS[name],
        "Key set" if previous["key_set"] else "Key absent",
        "Key set" if key is not None else "Key removed",
        "API key replaced"
        if key is not None and previous["key_set"]
        else "API key saved"
        if key is not None
        else "API key removed",
    )
    return _provider(db, name)


def _route_data(route: Sequence[tuple[Any, ...]]) -> list[dict[str, str]]:
    return [{"provider": entry[0], "model": entry[1]} for entry in route]


def set_route(
    db: Session,
    ctx: TenantContext,
    task: str,
    route: Sequence[tuple[str, str]] | None,
) -> None:
    _lock(db, f"ai:route:{task}")
    previous = model_config.configured_route(db, task)
    if (list(route) if route is not None else None) == previous:
        return
    if route is None:
        db.execute(text("delete from ai_model_config where kind = 'route' and name = :name"), {"name": task})
    else:
        db.execute(
            text("""
                insert into ai_model_config (kind, name, route) values ('route', :name, cast(:route as jsonb))
                on conflict (kind, name) do update set route = excluded.route
            """),
            {"name": task, "route": json.dumps(route)},
        )
    default = model_routes.environment_route(task, load_routes())
    _record(
        db,
        ctx,
        model_routes.TASKS[task],
        _route_data(previous or default),
        _route_data(route or default),
        "Model route updated" if route else "Default model route restored",
    )


def set_budget(db: Session, ctx: TenantContext, amount: Decimal | None) -> dict[str, Any]:
    _lock(db, costs.CAP_KEY)
    previous = costs.cap(db)
    if previous != amount:
        db.execute(
            text("""
                insert into org_setting (key, value) values (:key, :value)
                on conflict (key) do update set value = excluded.value
            """),
            {"key": costs.CAP_KEY, "value": str(amount) if amount is not None else ""},
        )
        _record(
            db,
            ctx,
            "Monthly budget",
            str(previous) if previous is not None else "No budget",
            str(amount) if amount is not None else "No budget",
            "Monthly AI budget updated",
        )
    return usage(db)


def usage(db: Session) -> dict[str, Any]:
    at = business_now()
    start, end = costs.month_bounds(at)
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    done = db.execute(
        text("""
            with this_month as (
                select * from model_call where at >= :start and at < :end
            ), calls as (
                select a.key as provider, m.step, a.value::integer as calls,
                       case when m.provider = a.key then m.cost_usd else 0 end as spend
                from this_month m cross join lateral jsonb_each_text(m.provider_attempts) a
                union all
                select provider, step, 1, cost_usd from this_month
                where provider_attempts is null and provider is not null and outcome in ('ok', 'refusal')
            )
            select provider, step, sum(calls) as calls, sum(spend) as spend
            from calls group by provider, step order by provider, step
        """),
        {"start": start, "end": end},
    )
    for row in done:
        task = (
            "Connection test" if row.step == "connection_test" else model_routes.TASKS[model_routes.task_of(row.step)]
        )
        group = grouped.setdefault((row.provider, task), {"calls": 0, "cost_usd": Decimal(0)})
        group["calls"] += row.calls
        group["cost_usd"] += row.spend
    items = [
        {"provider": provider, "task": task, **values, "cost_usd": str(values["cost_usd"])}
        for (provider, task), values in grouped.items()
    ]
    spent = sum((values["cost_usd"] for values in grouped.values()), Decimal(0))
    limit, warning_at = costs.cap(db), costs.warn_pct(db)
    return {
        "month": start.date().isoformat(),
        "budget_usd": str(limit) if limit is not None else None,
        "spent_usd": str(spent),
        "warning_at": warning_at,
        "stopped": limit is not None and spent >= limit,
        "warning": limit is not None and limit > 0 and spent * 100 >= limit * warning_at,
        "items": items,
    }


def overview(db: Session) -> dict[str, Any]:
    routes = load_routes()
    last_used: dict[str, dict[str, str]] = {}
    for row in db.execute(
        text("""
        select step, provider, model from (
            select distinct on (step) step, provider, model, at, id
            from model_call
            where outcome = 'ok' and step <> 'connection_test' and provider is not null and model is not null
            order by step, at desc, id desc
        ) latest order by at desc, id desc
    """)
    ):
        last_used.setdefault(model_routes.task_of(row.step), {"provider": row.provider, "model": row.model})
    tasks = []
    for task, label in model_routes.TASKS.items():
        default = model_routes.environment_route(task, routes)
        company = model_config.configured_route(db, task)
        tasks.append(
            {
                "id": task,
                "label": label,
                "route": _route_data(company or default),
                "default": _route_data(default),
                "custom": company is not None,
                "last_used": last_used.get(task),
                "step_routes": [
                    {"label": step.replace("_", " ").capitalize(), "route": _route_data(entries)}
                    for step, entries in routes.items()
                    if company is None
                    and step in model_routes.STEPS
                    and model_routes.task_of(step) == task
                    and _route_data(entries) != _route_data(default)
                ],
            }
        )
    return {"providers": [_provider(db, name) for name in model_routes.PROVIDERS], "tasks": tasks, "usage": usage(db)}


def test_connection(db: Session, provider: str) -> dict[str, Any]:
    try:
        key = model_config.company_key(db, provider) or model_routes.model_key(provider)
    except ModelError as exc:
        return {"ok": False, "message": str(exc)}
    if not key:
        return {"ok": False, "message": "Save an API key before testing this provider."}
    model = model_routes.DEFAULT_MODELS[provider]
    adapter = build_adapter(provider, key, timeout=12.0)
    try:
        Gateway(
            {provider: adapter},
            {"default": [(provider, model)]},
            max_wait=0,
            max_retries=0,
            sleep=lambda _: None,
        ).complete(
            "connection_test",
            [{"role": "user", "content": "Reply OK."}],
            db=db,
            max_tokens=32,
            use_cache=False,
        )
    except ModelError as exc:
        return {"ok": False, "message": str(exc)}
    finally:
        adapter.close()
    return {"ok": True, "message": f"{model_routes.PROVIDERS[provider]} connected."}
