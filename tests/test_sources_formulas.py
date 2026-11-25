"""Sharing one receipt over the request lines behind a consolidated order line (formulas/sources.py): oldest need
first, never past what a source still needs, and a rejection taken back from the newest need first. Pure: no database."""

from datetime import date
from decimal import Decimal

import pytest

from p2p.formulas.sources import Source, return_of, spread

D = Decimal


def _sources() -> list[Source]:
    """The three sources of the worked example: 60 @ 5 Dec, 50 @ 10 Dec, 100 @ 15 Dec, nothing received yet."""
    return [
        Source("PR-0041", 3, D("60"), D("0"), date(2026, 12, 5)),
        Source("PR-0043", 1, D("50"), D("0"), date(2026, 12, 10)),
        Source("PR-0042", 2, D("100"), D("0"), date(2026, 12, 15)),
    ]


def _shares(sources: list[Source], taken: list[tuple[str, int, Decimal]]) -> dict[str, Decimal]:
    return {
        source.request_no: sum((qty for request, _, qty in taken if request == source.request_no), D("0"))
        for source in sources
    }


def test_e248_a_receipt_of_110_fills_the_earliest_need_first() -> None:
    sources = _sources()

    taken = spread(D("110"), sources)

    assert taken == [("PR-0041", 3, D("60")), ("PR-0043", 1, D("50"))]
    assert _shares(sources, taken) == {"PR-0041": D("60"), "PR-0043": D("50"), "PR-0042": D("0")}


def test_e248_a_receipt_of_210_fills_every_source() -> None:
    sources = _sources()

    taken = spread(D("210"), sources)

    assert taken == [("PR-0041", 3, D("60")), ("PR-0043", 1, D("50")), ("PR-0042", 2, D("100"))]


def test_a_source_already_received_from_is_not_filled_again() -> None:
    sources = [
        Source("PR-0041", 3, D("60"), D("60"), date(2026, 12, 5)),
        Source("PR-0043", 1, D("50"), D("20"), date(2026, 12, 10)),
        Source("PR-0042", 2, D("100"), D("0"), date(2026, 12, 15)),
    ]

    taken = spread(D("100"), sources)

    assert taken == [("PR-0043", 1, D("30")), ("PR-0042", 2, D("70"))]


def test_a_receipt_never_overfills_a_source_or_the_quantity() -> None:
    sources = _sources()

    taken = spread(D("500"), sources)

    assert sum((qty for _, _, qty in taken), D("0")) == D("210")
    for request, line, qty in taken:
        source = next(s for s in sources if (s.request_no, s.line_no) == (request, line))
        assert qty <= source.remaining


@pytest.mark.parametrize("qty", ["0", "1", "59", "60", "61", "110", "109", "209", "210", "211"])
def test_the_quantity_shared_is_never_more_than_what_is_still_needed(qty: str) -> None:
    sources = _sources()

    taken = spread(D(qty), sources)

    assert sum((share for _, _, share in taken), D("0")) == min(D(qty), D("210"))
    assert all(share > 0 for _, _, share in taken)


def test_an_empty_receipt_shares_nothing_and_a_negative_one_is_refused() -> None:
    sources = _sources()

    assert spread(D("0"), sources) == []
    with pytest.raises(ValueError):
        spread(D("-1"), sources)


def test_a_rejection_is_taken_back_from_the_latest_need_first() -> None:
    sources = [
        Source("PR-0041", 3, D("60"), D("60"), date(2026, 12, 5)),
        Source("PR-0043", 1, D("50"), D("50"), date(2026, 12, 10)),
        Source("PR-0042", 2, D("100"), D("100"), date(2026, 12, 15)),
    ]

    assert return_of(D("30"), sources) == [("PR-0042", 2, D("30"))]
    assert return_of(D("130"), sources) == [("PR-0042", 2, D("100")), ("PR-0043", 1, D("30"))]
    assert return_of(D("210"), sources) == [
        ("PR-0042", 2, D("100")),
        ("PR-0043", 1, D("50")),
        ("PR-0041", 3, D("60")),
    ]


def test_a_rejection_takes_back_only_what_a_source_has_received_and_no_more() -> None:
    sources = [
        Source("PR-0041", 3, D("60"), D("60"), date(2026, 12, 5)),
        Source("PR-0043", 1, D("50"), D("10"), date(2026, 12, 10)),
    ]

    taken = return_of(D("100"), sources)

    assert taken == [("PR-0043", 1, D("10")), ("PR-0041", 3, D("60"))]
    assert sum((qty for _, _, qty in taken), D("0")) == D("70")


def test_sources_needed_on_the_same_day_keep_their_request_and_line_order() -> None:
    sources = [
        Source("PR-0002", 1, D("10"), D("0"), date(2026, 12, 5)),
        Source("PR-0001", 2, D("10"), D("0"), date(2026, 12, 5)),
        Source("PR-0001", 1, D("10"), D("0"), date(2026, 12, 5)),
    ]

    assert spread(D("20"), sources) == [("PR-0001", 1, D("10")), ("PR-0001", 2, D("10"))]


def test_the_other_order_reads_the_dates_backwards() -> None:
    sources = _sources()

    assert spread(D("60"), sources, order="latest") == [("PR-0042", 2, D("60"))]
    with pytest.raises(ValueError):
        spread(D("60"), sources, order="nearest")


def test_a_source_cannot_have_received_more_than_it_was_ordered() -> None:
    sources = [Source("PR-0041", 3, D("60"), D("61"), date(2026, 12, 5))]

    with pytest.raises(ValueError):
        spread(D("1"), sources)
    with pytest.raises(ValueError):
        return_of(D("1"), sources)


def test_no_sources_share_nothing() -> None:
    assert spread(D("10"), []) == []
    assert return_of(D("10"), []) == []
