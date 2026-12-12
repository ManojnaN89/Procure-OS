"""A signed link's key never reaches a log: uvicorn's access and WebSocket lines and our own request line show the route
with *** in place of the key, and a WebSocket's sign-in token in the address is masked too. Needs no database."""

import logging

from route_support import all_routes
from uvicorn.logging import AccessFormatter

from p2p.platform import logs

KEY = "eyJ0ZW5hbnQiOiJhcGV4In0.c2lnbmF0dXJlLWtleQ"


def _passed(record: logging.LogRecord) -> logging.LogRecord:
    logger = logging.getLogger(record.name)
    assert any(isinstance(f, logs.MaskLinkKeys) for f in logger.filters), f"{record.name} has no mask"
    assert logger.filter(record)
    return record


def _access_line(method: str, path: str) -> str:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", method, path, "1.1", 200),
        None,
    )
    return AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False).format(
        _passed(record)
    )


def test_every_signed_link_route_is_masked_in_the_access_log() -> None:
    # given every route the app answers with a signed key in its path
    routes = [(r.method, r.path) for r in all_routes() if "{token}" in r.path]
    assert len({p for _, p in routes}) >= 9

    for method, route in routes:
        # when uvicorn logs a request to it, with a query after the key
        path = route.replace("{token}", KEY) + "?do=approve"
        line = _access_line(method, path)
        # then the key is gone and the route is still readable
        assert KEY not in line, line
        assert route.replace("{token}", "***") + "?do=approve" in line, line
        assert KEY not in logs.logged_path(path)


def test_a_websocket_sign_in_token_is_masked() -> None:
    # given uvicorn's WebSocket line, which carries the access token in the address
    record = logging.LogRecord(
        "uvicorn.error",
        logging.INFO,
        __file__,
        0,
        '%s - "WebSocket %s" [accepted]',
        ("127.0.0.1:5000", f"/ws/trail/abc?token={KEY}&x=1"),
        None,
    )
    # when it passes the logger's filter, then only the token is masked
    assert _passed(record).getMessage() == '127.0.0.1:5000 - "WebSocket /ws/trail/abc?token=***&x=1" [accepted]'


def test_other_paths_are_logged_as_they_are() -> None:
    for path in (
        "/api/supplier-portal/orders/PO-1",
        "/api/admin/proposals/5/approve",
        "/supplier-registration.html",
        "/",
    ):
        assert logs.logged_path(path) == path
    assert _access_line("GET", "/api/health").endswith('"GET /api/health HTTP/1.1" 200 OK')
