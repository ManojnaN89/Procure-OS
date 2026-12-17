"""Company configuration for AI providers, task routes and usage."""

import re
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from p2p.ai_steps.model_routes import TASKS
from p2p.platform import ai_model_settings, permissions, routing

Provider = Literal["anthropic", "groq", "gemini", "nvidia"]
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(permissions.require("admin.settings"))]

router = APIRouter(prefix="/api/setup/ai-models", tags=["ai-models"])


class Model(BaseModel):
    provider: Provider
    model: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,119}$")


class Route(BaseModel):
    route: list[Model] = Field(min_length=1, max_length=4)


class Budget(BaseModel):
    amount: Decimal | None = Field(ge=0, max_digits=12, decimal_places=6)


@router.get("", dependencies=[Depends(permissions.require("admin.settings"))])
def overview(db: Db) -> dict[str, Any]:
    return ai_model_settings.overview(db)


async def _read_key(request: Request) -> str:
    # A validation response must never include the received key.
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(422, "Enter an API key.") from None
    value = payload.get("key") if isinstance(payload, dict) else None
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{8,1024}", value.strip()):
        raise HTTPException(422, "Enter an API key without spaces.")
    return value.strip()


Key = Annotated[str, Depends(_read_key)]


@router.put("/providers/{provider}")
def provider_key(provider: Provider, db: Db, ctx: Ctx, key: Key) -> dict[str, Any]:
    return ai_model_settings.set_provider(db, ctx, provider, key)


@router.delete("/providers/{provider}")
def remove_key(provider: Provider, db: Db, ctx: Ctx) -> dict[str, Any]:
    return ai_model_settings.set_provider(db, ctx, provider, None)


@router.post("/providers/{provider}/test")
def test_provider(provider: Provider, db: Db, ctx: Ctx) -> dict[str, Any]:
    return ai_model_settings.test_connection(db, provider)


def _task(task: str) -> str:
    if task not in TASKS:
        raise HTTPException(404, "This AI task was not found.")
    return task


@router.put("/tasks/{task}")
def configure_route(task: str, body: Route, db: Db, ctx: Ctx) -> dict[str, Any]:
    entries = [(entry.provider, entry.model) for entry in body.route]
    if len(set(entries)) != len(entries):
        raise HTTPException(422, "Choose each model only once in a route.")
    ai_model_settings.set_route(db, ctx, _task(task), entries)
    return ai_model_settings.overview(db)


@router.delete("/tasks/{task}")
def reset_route(task: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    ai_model_settings.set_route(db, ctx, _task(task), None)
    return ai_model_settings.overview(db)


@router.put("/budget")
def set_budget(body: Budget, db: Db, ctx: Ctx) -> dict[str, Any]:
    return ai_model_settings.set_budget(db, ctx, body.amount)
