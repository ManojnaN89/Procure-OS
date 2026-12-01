"""Company model configuration.

A Session carries the tenant database. Credentials are resolved for that Session on each call.
"""

from typing import Any

from cryptography.fernet import InvalidToken
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps.adapters import BadRequest
from p2p.platform import crypto


def configured_route(db: Session, task: str) -> list[tuple[Any, ...]] | None:
    route = db.execute(
        text("select route from ai_model_config where kind = 'route' and name = :name"), {"name": task}
    ).scalar()
    return [tuple(entry) for entry in route] if route else None


def company_key(db: Session, provider: str) -> str | None:
    token = db.execute(
        text("select credential from ai_model_config where kind = 'provider' and name = :name"), {"name": provider}
    ).scalar()
    if not token:
        return None
    try:
        return crypto.decrypt(token)
    except (InvalidToken, RuntimeError):
        raise BadRequest("The saved API key could not be read. Replace it in AI Models.") from None
