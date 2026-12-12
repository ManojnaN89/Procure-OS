"""Work that may fail without stopping the caller still leaves a warning in the log, never a silent nothing."""

import logging
from types import SimpleNamespace
from typing import Any

import pytest

from p2p.platform import outbox, setting_changes, worker
from p2p.requests import forward_buy


def _refuse(*args: Any, **kwargs: Any) -> None:
    raise ConnectionError("queue unreachable")


def test_a_forward_buy_explanation_that_cannot_be_queued_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Given the job queue refuses, when a forward buy's explanation is queued, then the caller goes on and the log says so
    monkeypatch.setattr(worker, "enqueue", _refuse)
    with caplog.at_level(logging.WARNING, logger=forward_buy.__name__):
        forward_buy._queue_explanation("apex", 41)
    assert "forward buy 41" in caplog.text and "ConnectionError" in caplog.text


class FakeDb:
    def execute(self, *args: Any, **kwargs: Any) -> list[tuple[str]]:
        return [("<m1@p2p.example>",)]

    def get_bind(self) -> Any:
        return SimpleNamespace(engine=None)


def test_a_setting_change_email_that_cannot_be_sent_at_once_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(outbox, "send_now", _refuse)
    with caplog.at_level(logging.WARNING, logger=setting_changes.__name__):
        setting_changes.outbox_send(FakeDb(), "apex", [5, 6])  # type: ignore[arg-type]
    assert "[5, 6]" in caplog.text and "ConnectionError" in caplog.text
