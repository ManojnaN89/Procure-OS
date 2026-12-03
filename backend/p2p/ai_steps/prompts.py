"""Shared formatting and validation for model prompts and answers."""

import json
import re
from datetime import date, datetime
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict


class ModelOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def _iso_date(value: Any) -> date | str:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return value
    raise ValueError("Use a calendar date in YYYY-MM-DD format.")


ModelDate = Annotated[date, BeforeValidator(_iso_date)]


def canonical_json(value: Any) -> str:
    """Sort mapping keys while retaining the order of rows and messages."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
