"""Production-safe startup: the P2P_ENV flag and what it turns off (config.py, dev_switch.py, demo.py, cli.py).

Given P2P_ENV=production, when anything asks for the development super admin or a demo company, then it is refused,
whatever the database host; given the default (dev), everything works as before. No database is needed.
"""

from collections.abc import Iterator

import pytest

from p2p import cli
from p2p.config import get_settings, is_production
from p2p.platform import demo, dev_switch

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
