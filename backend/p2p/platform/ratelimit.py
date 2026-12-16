"""Rate limits kept in the process's own memory (one API process; a second process would need a shared store).

* Failed logins: counted per address and per address-and-account. An address that fails too often is refused for a while
  before any password is checked, so guessing across many accounts, and making the server do password hashing for nothing,
  both stop. (A wrong password five times also locks that one account for 15 minutes; see auth.py.)
* Calls that cost money or time (uploads, and what is answered by a language model): a number per minute per signed-in person.

The numbers are settings (`login_ip_max_failures`, `login_ip_window_seconds`, `upload_max_per_minute`,
`model_calls_max_per_minute`). The address is the one the connection comes from; behind a proxy that must be the proxy's job.
Keys are made from what callers send (an address, an email), so a key whose hits have all left the window is dropped.
"""

import math
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.platform import audit, routing
from p2p.platform.sod import Actor

_lock = threading.Lock()
_hits: dict[str, deque[float]] = defaultdict(deque)
clock: Callable[[], float] = time.monotonic  # replaced in tests
SWEEP_SECONDS = 60.0  # how often every key is looked at for one with nothing left in its window
_swept = 0.0
_longest = 0.0  # the longest window any caller has counted with (callers count before they add)


def reset() -> None:
    global _swept, _longest
    with _lock:
        _hits.clear()
        _swept = _longest = 0.0


def _recent(key: str, window: float, now: float) -> deque[float]:
    """The key's hits inside the window; a key with none left is dropped (call with the lock held)."""
    global _longest
    _longest = max(_longest, window)
    q = _hits.get(key) or deque()
    while q and q[0] <= now - window:
        q.popleft()
    if not q:
        _hits.pop(key, None)
    return q


def _sweep(now: float) -> None:
    """Drop every key whose last hit is older than the longest window in use (call with the lock held)."""
    global _swept
    if now - _swept < SWEEP_SECONDS:
        return
    _swept = now
    oldest = now - max(_longest, _login_window(), 60.0)
    for key in [k for k, q in _hits.items() if not q or q[-1] <= oldest]:
        del _hits[key]


def count(key: str, window: float) -> int:
    with _lock:
        return len(_recent(key, window, clock()))


def add(key: str) -> None:
    with _lock:
        now = clock()
        _sweep(now)
        _hits[key].append(now)


def retry_after(key: str, window: float) -> int:
    """Whole seconds until the oldest counted hit leaves the window."""
    with _lock:
        now = clock()
        q = _recent(key, window, now)
        return max(1, int(q[0] + window - now) + 1) if q else 1


def _refuse(key: str, window: float, what: str) -> HTTPException:
    seconds = retry_after(key, window)
    wait = f"{seconds} {'second' if seconds == 1 else 'seconds'}"
    return HTTPException(429, f"Too many {what}. Try again in {wait}.", headers={"Retry-After": str(seconds)})


# ---- failed logins --------------------------------------------------------------------------------


def _login_window() -> float:
    return float(get_settings().login_ip_window_seconds)


def check_login(address: str) -> None:
    """Refuse a login attempt from an address that has already failed too often."""
    s = get_settings()
    key = f"login-fail:{address}"
    if count(key, _login_window()) >= s.login_ip_max_failures:
        raise _refuse(key, _login_window(), "failed sign-ins from this address")


def login_failed(address: str, email: str) -> None:
    add(f"login-fail:{address}")
    add(f"login-fail:{address}:{email.strip().lower()}")


def login_ok(address: str, email: str) -> None:
    """A good password ends the count for that account from that address (the address's own count stands)."""
    with _lock:
        _hits.pop(f"login-fail:{address}:{email.strip().lower()}", None)


def take_portal_discovery(address: str) -> None:
    """Bound anonymous membership lookups before opening any tenant database."""
    window = _login_window()
    limit = get_settings().login_ip_max_failures
    key = f"portal-discovery:{address}"
    with _lock:
        now = clock()
        if len(_recent(key, window, now)) < limit:
            _sweep(now)
            _hits[key].append(now)
            return
    raise _refuse(key, window, "supplier sign-in requests")


# ---- per person per minute --------------------------------------------------------------------------

LIMITS = {"upload": "upload_max_per_minute", "model": "model_calls_max_per_minute"}
WHAT = {"upload": "uploads", "model": "requests to the assistant"}


def take(bucket: str, who: str) -> None:
    """Count one call by this person and refuse it when they have made too many in the last minute."""
    limit = int(getattr(get_settings(), LIMITS[bucket]))
    key = f"{bucket}:{who}"
    if count(key, 60) >= limit:
        raise _refuse(key, 60, WHAT[bucket])
    add(key)


def limited(bucket: str) -> Any:
    """A route dependency: `dependencies=[ratelimit.limited('upload')]`."""

    def dependency(ctx: Annotated[routing.TenantContext, Depends(routing.tenant_context)]) -> None:
        take(bucket, f"{ctx.slug}:{ctx.user_id}")

    return Depends(dependency)


def take_portal(
    db: Session,
    buckets: list[str],
    limit: int,
    window: int,
    now: datetime,
    actor: Actor,
    revision: int,
    limits: dict[str, int] | None = None,
) -> None:
    """Count a hit in each tenant-local bucket, including attempts that later fail validation. `limits` gives a
    bucket its own limit; every other bucket takes `limit`."""
    from p2p.platform.supplier_portal_auth import PortalError

    oldest = now - timedelta(seconds=window)
    retry = 0
    for bucket in sorted(buckets):
        db.execute(text("select pg_advisory_xact_lock(hashtextextended(:b, 0))"), {"b": bucket})
        hit = db.execute(
            text(
                "select hit_at from supplier_portal_rate_hit "
                "where bucket = :b and hit_at > :old and hit_at <= :now "
                "order by hit_at desc offset :offset limit 1"
            ),
            {"b": bucket, "old": oldest, "now": now, "offset": (limits or {}).get(bucket, limit) - 1},
        ).scalar()
        if hit is not None:
            retry = max(retry, math.ceil((hit - oldest).total_seconds()))
    if retry:
        raise PortalError(429, "rate_limited", "Too many requests", retry_after=retry)
    db.execute(
        text("insert into supplier_portal_rate_hit (bucket, hit_at) values (:b, :n)"),
        [{"b": bucket, "n": now} for bucket in buckets],
    )
    audit.record(
        db, actor, "supplier_portal.rate_hit", "supplier_portal_rate_hit", "portal", rule_version=str(revision)
    )
    db.commit()
