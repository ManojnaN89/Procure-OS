"""Structured logs: one JSON object per line, with the request id, tenant and user where known."""

import json
import logging
import re
import time
import uuid
from contextvars import ContextVar
from typing import Any

from fastapi import FastAPI, Request, Response

request_id: ContextVar[str] = ContextVar("request_id", default="")
tenant_ctx: ContextVar[str] = ContextVar("tenant", default="")
user_ctx: ContextVar[str] = ContextVar("user", default="")

log = logging.getLogger("p2p")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, var in (("request_id", request_id), ("tenant", tenant_ctx), ("user", user_ctx)):
            if value := var.get():
                data[key] = value
        data.update(getattr(record, "extra_fields", {}))
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, default=str)


def configure(level: int = logging.INFO) -> None:
    root = logging.getLogger("p2p")
    if any(getattr(h, "_p2p", False) for h in root.handlers):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler._p2p = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(level)
    root.propagate = False


# paths whose next segment is a signed link that works without a login: the log keeps the route, never the key
SECRET_PATHS = (
    "/approve/",
    "/approve-order/",
    "/supplier/",
    "/contract/",
    "/bank-details/",
    "/confirm-service/",
    "/supplier-registration/",
    "/api/supplier-registration/",
    "/api/supplier-portal/counter-offer/",
)
_SECRET_SEGMENT = re.compile("^(" + "|".join(map(re.escape, SECRET_PATHS)) + ")[^/?#]+")
_SECRET_QUERY = re.compile(r"([?&]token=)[^&#]*")  # a WebSocket carries the sign-in token in its address


def logged_path(path: str) -> str:
    """The path (with its query, if any) as a log may show it: link keys and tokens become ***."""
    return _SECRET_QUERY.sub(r"\1***", _SECRET_SEGMENT.sub(r"\1***", path))


class MaskLinkKeys(logging.Filter):
    """Uvicorn's access and WebSocket lines print the full path and query; pass their arguments through logged_path."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(logged_path(a) if isinstance(a, str) else a for a in record.args)
        return True


def mask_server_logs() -> None:
    for name in ("uvicorn.access", "uvicorn.error"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, MaskLinkKeys) for f in logger.filters):
            logger.addFilter(MaskLinkKeys())


def install(app: FastAPI) -> None:
    """Give every request an id (also returned in X-Request-ID) and log one line when it finishes, also when it fails."""
    configure()
    mask_server_logs()

    @app.middleware("http")
    async def _log_requests(request: Request, call_next: Any) -> Response:
        rid = (
            "".join(c for c in request.headers.get("x-request-id", "")[:64] if c.isalnum() or c in "-_.")
            or uuid.uuid4().hex[:12]
        )
        request_id.set(rid)
        started = time.monotonic()
        status = 500  # what the caller gets when the route raises; the error goes on up after the line is written
        try:
            response: Response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = rid
            return response
        finally:
            log.info(
                "request",
                extra={
                    "extra_fields": {
                        "method": request.method,
                        "path": logged_path(request.url.path),
                        "status": status,
                        "ms": int((time.monotonic() - started) * 1000),
                    }
                },
            )
