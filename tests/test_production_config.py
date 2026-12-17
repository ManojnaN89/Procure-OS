"""Production-safe startup: the P2P_ENV flag and what it turns off (config.py, dev_switch.py, demo.py, cli.py).

Given P2P_ENV=production, when anything asks for the development super admin or a demo company, then it is refused,
whatever the database host; when the API or the worker starts without real secrets, it refuses to start (dev only
warns). Given the default (dev), everything works as before. No database is needed.
"""

import json
import logging
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from p2p import cli
from p2p.config import check_startup, extra_modules, get_settings, is_production, startup_problems
from p2p.platform import demo, dev_switch, logs, ratelimit, signing, tokens, worker

LOCAL_URL = "postgresql+psycopg://p2p:local-only@127.0.0.1:5440/p2p_control"


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """Settings from the environment the test sets; the cache is cleared before and after so nothing leaks."""
    monkeypatch.setenv("CONTROL_DATABASE_URL", LOCAL_URL)  # on this machine: only the flag decides
    monkeypatch.setenv("DEV_SUPERADMIN", "true")
    monkeypatch.setenv("SUPERADMIN_EMAIL", "sa@p2p.example")
    monkeypatch.setenv("SUPERADMIN_PASSWORD", "a-long-enough-password")
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def _set(mp: pytest.MonkeyPatch, name: str, value: str) -> None:
    mp.setenv(name, value)
    get_settings.cache_clear()


def test_the_default_is_dev_and_everything_works_as_before(env: pytest.MonkeyPatch) -> None:
    env.delenv("P2P_ENV", raising=False)
    get_settings.cache_clear()
    assert get_settings().p2p_env == "dev" and not is_production()
    demo.require_local_database()  # a local database: allowed
    assert dev_switch.enabled()


def test_production_turns_the_super_admin_off_even_with_a_local_database(env: pytest.MonkeyPatch) -> None:
    _set(env, "P2P_ENV", "production")
    assert is_production()
    assert not dev_switch.enabled()


def test_production_refuses_the_demo_companies_even_with_a_local_database(env: pytest.MonkeyPatch) -> None:
    _set(env, "P2P_ENV", "production")
    with pytest.raises(demo.DemoError, match="production"):
        demo.require_local_database()


@pytest.mark.parametrize("argv", [["demo", "reset", "apex"], ["demo", "populate", "apex"], ["demo", "settle"]])
def test_production_refuses_every_demo_command_before_it_does_anything(
    env: pytest.MonkeyPatch, argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    _set(env, "P2P_ENV", "production")
    assert cli.main(argv) == 1
    assert "refused" in capsys.readouterr().out


def test_a_misspelt_environment_is_an_error_not_dev(env: pytest.MonkeyPatch) -> None:
    _set(env, "P2P_ENV", "prod")
    with pytest.raises(ValueError, match="p2p_env"):
        get_settings()


# ---- startup validation ----------------------------------------------------------------------------------------------

GOOD_SECRET = "x" * 32


def _good(mp: pytest.MonkeyPatch) -> None:
    mp.setenv("JWT_SECRET", GOOD_SECRET)
    mp.setenv("TENANT_SECRET_KEY", "a-tenant-key")
    mp.setenv("APP_DATABASE_PASSWORD", "an-app-password")
    get_settings.cache_clear()


def test_production_starts_with_real_secrets(env: pytest.MonkeyPatch) -> None:
    _good(env)
    _set(env, "P2P_ENV", "production")
    assert startup_problems(get_settings()) == []
    check_startup()
    worker.start()


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("JWT_SECRET", "", "JWT_SECRET is empty"),
        ("JWT_SECRET", "y" * 31, "JWT_SECRET is shorter than 32"),
        ("TENANT_SECRET_KEY", "", "TENANT_SECRET_KEY is empty"),
        ("APP_DATABASE_PASSWORD", "", "APP_DATABASE_PASSWORD is empty"),
        ("CONTROL_DATABASE_URL", "postgresql+psycopg://p2p:change-me@db.internal:5432/p2p", "default password"),
    ],
)
def test_production_refuses_to_start_without_real_secrets_and_never_shows_them(
    env: pytest.MonkeyPatch, name: str, value: str, problem: str
) -> None:
    _good(env)
    _set(env, name, value)
    _set(env, "P2P_ENV", "production")
    with pytest.raises(RuntimeError, match=problem) as refused:
        check_startup()
    assert GOOD_SECRET not in str(refused.value) and "db.internal" not in str(refused.value)
    with pytest.raises(RuntimeError, match=problem):
        worker.start()


def test_dev_only_warns_about_the_same_problems(env: pytest.MonkeyPatch) -> None:
    _set(env, "JWT_SECRET", "y" * 20)
    _set(env, "CONTROL_DATABASE_URL", "postgresql+psycopg://p2p:change-me@127.0.0.1:5440/p2p_control")
    seen: list[str] = []
    handler = logging.Handler()
    handler.emit = lambda record: seen.append(record.getMessage())  # type: ignore[method-assign]
    logger = logging.getLogger("p2p")  # does not pass records on to the root logger, so caplog would not see them
    logger.addHandler(handler)
    try:
        check_startup()  # no exception
    finally:
        logger.removeHandler(handler)
    assert any("JWT_SECRET is shorter than 32" in m for m in seen)
    assert any("default password" in m for m in seen)


def test_a_signed_link_needs_the_same_minimum_secret_as_a_token(env: pytest.MonkeyPatch) -> None:
    _set(env, "JWT_SECRET", "z" * (tokens.MIN_SECRET_LENGTH - 1))
    with pytest.raises(signing.SignatureError, match="too short"):
        signing.Signer("test").sign([1])
    _set(env, "JWT_SECRET", "z" * tokens.MIN_SECRET_LENGTH)
    signer = signing.Signer("test")
    assert signer.read(signer.sign([1])) == [1]


# ---- EXTRA_MODULES ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("module", ["p2p.agents.demo", "p2p.agents.demo.tools", "web_test_support", "os", "p2p"])
def test_production_refuses_a_module_outside_the_platform_and_the_demo_toolset(
    env: pytest.MonkeyPatch, module: str
) -> None:
    _set(env, "EXTRA_MODULES", f"p2p.agents.intake, {module}")
    _set(env, "P2P_ENV", "production")
    with pytest.raises(RuntimeError, match=module):
        extra_modules(get_settings())


def test_production_loads_the_platforms_own_modules_and_dev_loads_any(env: pytest.MonkeyPatch) -> None:
    _set(env, "EXTRA_MODULES", "p2p.agents.intake , p2p.agents.demographics")
    _set(env, "P2P_ENV", "production")
    assert extra_modules(get_settings()) == ["p2p.agents.intake", "p2p.agents.demographics"]
    _set(env, "EXTRA_MODULES", "web_test_support,p2p.agents.demo,")
    _set(env, "P2P_ENV", "dev")
    assert extra_modules(get_settings()) == ["web_test_support", "p2p.agents.demo"]  # as before in development


# ---- the worker's logs -----------------------------------------------------------------------------------------------


def test_the_worker_logs_info_as_json_lines_like_the_api(env: pytest.MonkeyPatch) -> None:
    logger = logging.getLogger("p2p")
    before = (list(logger.handlers), logger.level, logger.propagate)
    for handler in before[0]:
        logger.removeHandler(handler)
    logger.setLevel(logging.NOTSET)  # as in a fresh worker process: nothing configured, so info would be dropped
    try:
        worker.start()
        ours = [h for h in logger.handlers if isinstance(h.formatter, logs.JsonFormatter)]
        assert ours and logging.getLogger("p2p.platform.worker").isEnabledFor(logging.INFO)
        assert any(isinstance(f, logs.MaskLinkKeys) for f in logging.getLogger("uvicorn.error").filters)
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
        for handler in before[0]:
            logger.addHandler(handler)
        logger.setLevel(before[1])
        logger.propagate = before[2]


# ---- the request line of a request that fails ------------------------------------------------------------------------


def test_a_request_that_raises_is_still_logged_with_its_id_and_status_500() -> None:
    app = FastAPI()
    logs.install(app)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("broken")

    @app.get("/fine")
    def fine() -> dict[str, str]:
        return {"ok": "yes"}

    lines: list[dict[str, object]] = []
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(json.loads(logs.JsonFormatter().format(record)))  # type: ignore[method-assign]
    logger = logging.getLogger("p2p")
    logger.addHandler(handler)
    try:
        client = TestClient(app, raise_server_exceptions=False)
        assert client.get("/boom", headers={"X-Request-ID": "failing-1"}).status_code == 500
        assert client.get("/fine", headers={"X-Request-ID": "fine-1"}).headers["X-Request-ID"] == "fine-1"
    finally:
        logger.removeHandler(handler)
    requests = {line["request_id"]: line for line in lines if line["msg"] == "request"}
    assert requests["failing-1"]["status"] == 500 and requests["failing-1"]["path"] == "/boom"
    assert requests["fine-1"]["status"] == 200


# ---- rate limits keep no key whose window is empty -------------------------------------------------------------------


def test_rate_limit_keys_made_of_what_callers_send_do_not_pile_up(monkeypatch: pytest.MonkeyPatch) -> None:
    ratelimit.reset()
    now = [1000.0]
    monkeypatch.setattr(ratelimit, "clock", lambda: now[0])
    window = float(get_settings().login_ip_window_seconds)
    for n in range(500):  # one address guessing a different email each time: a new key every time
        ratelimit.login_failed("203.0.113.9", f"guess{n}@example.com")
    ratelimit.check_login("198.51.100.7")  # only asking about an address keeps nothing
    assert len(ratelimit._hits) == 501
    assert ratelimit.count("login-fail:203.0.113.9", window) == 500  # counting still works while in the window

    now[0] += window + ratelimit.SWEEP_SECONDS  # every hit has left the longest window
    ratelimit.add("upload:t1:1")
    assert list(ratelimit._hits) == ["upload:t1:1"]
    ratelimit.reset()


def test_a_key_read_after_its_window_is_dropped_and_counting_starts_again(monkeypatch: pytest.MonkeyPatch) -> None:
    ratelimit.reset()
    now = [1000.0]
    monkeypatch.setattr(ratelimit, "clock", lambda: now[0])
    ratelimit.take("upload", "t1:1")
    assert ratelimit.count("upload:t1:1", 60) == 1
    now[0] += 61
    assert ratelimit.count("upload:t1:1", 60) == 0 and "upload:t1:1" not in ratelimit._hits
    ratelimit.take_portal_discovery("203.0.113.9")  # counted in the store, not in a deque that was let go
    assert ratelimit.count("portal-discovery:203.0.113.9", 60) == 1
    ratelimit.reset()


def test_a_key_counted_over_a_longer_window_than_sign_in_survives_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    ratelimit.reset()
    monkeypatch.setattr(get_settings(), "login_ip_window_seconds", 120, raising=False)  # shorter than a link's window
    now = [1000.0]
    monkeypatch.setattr(ratelimit, "clock", lambda: now[0])
    assert ratelimit.count("link-bad:203.0.113.9", 600) == 0  # a link page counts bad tries over 10 minutes
    ratelimit.add("link-bad:203.0.113.9")
    now[0] += 300  # past the sign-in window, inside the link's
    ratelimit.add("upload:t1:1")  # a sweep runs
    assert ratelimit.count("link-bad:203.0.113.9", 600) == 1
    ratelimit.reset()
