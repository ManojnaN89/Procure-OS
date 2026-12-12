"""A proposal's guard: the action's own refusal is a 403, a database error or a bug is not hidden behind one."""

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from p2p.platform import permissions, proposals
from p2p.platform.sod import Actor

APPROVER = Actor("user", "7")


class FakeDb:
    def __init__(self) -> None:
        self.rolled_back = 0

    def rollback(self) -> None:
        self.rolled_back += 1


def _run_guard(monkeypatch: pytest.MonkeyPatch, error: Exception) -> FakeDb:
    def check(db: Session, payload: dict[str, Any], approver: Actor) -> None:
        raise error

    monkeypatch.setitem(proposals.GUARDS, "test.guarded", check)
    db = FakeDb()
    proposal = SimpleNamespace(action="test.guarded", payload={})
    try:
        proposals._guard(db, proposal, APPROVER)  # type: ignore[arg-type]
    finally:
        assert db.rolled_back == 1
    return db


class AreaRefusal(Exception):
    """An area's own error, like ApprovalError or InvoiceError."""


@pytest.mark.parametrize("refusal", [AreaRefusal("the maker cannot approve"), PermissionError("not the manager")])
def test_an_areas_refusal_is_still_a_permission_denied(monkeypatch: pytest.MonkeyPatch, refusal: Exception) -> None:
    # Given a guard that refuses with its area's error, when the approver is checked, then the person sees a 403
    with pytest.raises(permissions.PermissionDenied, match=str(refusal)):
        _run_guard(monkeypatch, refusal)


def test_a_stale_proposal_stays_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(proposals.StaleError):
        _run_guard(monkeypatch, proposals.StaleError("the order changed"))


def test_a_database_error_in_a_guard_is_not_turned_into_a_403(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a guard whose query fails at the database
    fault = OperationalError("select 1", {}, Exception("server closed the connection"))
    # When the approver is checked, then the database error surfaces as itself (a 500), not as "permission denied"
    with pytest.raises(OperationalError):
        _run_guard(monkeypatch, fault)


@pytest.mark.parametrize("bug", [KeyError("approver"), TypeError("bad operand"), AttributeError("no attribute")])
def test_a_bug_in_a_guard_is_not_turned_into_a_403(monkeypatch: pytest.MonkeyPatch, bug: Exception) -> None:
    with pytest.raises(type(bug)):
        _run_guard(monkeypatch, bug)
