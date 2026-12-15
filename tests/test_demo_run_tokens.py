"""A demo populate outlives a login token (15 minutes): the run signs in again instead of stopping on a 401."""

from types import SimpleNamespace
from typing import Any

from p2p.platform import demo_cases


class _Client:
    """A server whose first token expires after one call."""

    def __init__(self) -> None:
        self.logins = 0
        self.calls: list[str] = []

    def post(self, path: str, json: dict[str, Any]) -> Any:
        self.logins += 1
        return SimpleNamespace(status_code=200, json=lambda: {"access_token": f"t{self.logins}"})

    def request(self, method: str, path: str, json: Any = None, headers: dict[str, str] | None = None) -> Any:
        token = (headers or {})["Authorization"]
        self.calls.append(token)
        if token == "Bearer t1" and len(self.calls) > 1:  # t1 worked once, then it ran out
            return SimpleNamespace(status_code=401, json=dict, text="expired")
        return SimpleNamespace(status_code=200, json=lambda: {"ok": True}, text="")


def test_a_populate_that_outlives_its_login_signs_in_again() -> None:
    run = demo_cases._Run.__new__(demo_cases._Run)
    run.client = _Client()  # type: ignore[assignment]
    run.db = SimpleNamespace(rollback=lambda: None)  # type: ignore[assignment]
    run._tokens = {}
    run._email = {"Buyer": "buyer@apexpumps.example"}

    assert run.call("Buyer", "GET", "/api/x") == {"ok": True}  # signs in (t1)
    assert run.call("Buyer", "GET", "/api/x") == {"ok": True}  # t1 has expired: t2, same answer
    assert run.client.calls == ["Bearer t1", "Bearer t1", "Bearer t2"]  # type: ignore[attr-defined]
