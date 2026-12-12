"""The ERP's answers over the REST connection keep their numbers exact: a decimal is read as Decimal, never float."""

import io
from decimal import Decimal
from typing import Any

import pytest

from p2p.erp import rest


class Answer(io.BytesIO):
    def __enter__(self) -> "Answer":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def test_the_answer_to_a_posted_document_reads_decimals_exactly(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given an ERP that answers a POST with a decimal amount, when the answer is read, then the amount is exact
    monkeypatch.setattr(rest, "urlopen", lambda request, timeout: Answer(b'{"document_no": "5100", "amount": 0.1}'))
    erp = rest.RestErp({"base_url": "https://erp.example/api", "auth": {"header": "X-Api-Key"}}, token="t")
    answer = erp._send_json("https://erp.example/api/po", {"number": "PO-1"})
    assert answer == {"document_no": "5100", "amount": Decimal("0.1")}
    assert isinstance(answer["amount"], Decimal)
