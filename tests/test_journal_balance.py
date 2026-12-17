"""Every journal voucher balances: an invoice with TDS, with reverse charge, with a round-off, and each kind of note.

Given the figures of one document, when the voucher is made, then its debits equal its credits and the payables line is
what is really owed (a plug would always balance, so the payable itself is checked)."""

from datetime import date
from decimal import Decimal

import pytest

from p2p.formulas import journal

D = Decimal
ON = date(2026, 11, 30)
MAPS = {
    purpose: journal.Ledger(code, purpose)
    for purpose, code in (
        ("1410", "1410"),
        ("payable_msme", "2110"),
        ("payable_other", "2120"),
        ("gst_input_cgst", "1510"),
        ("gst_input_sgst", "1520"),
        ("gst_input_igst", "1530"),
        ("rcm_payable", "2220"),
        ("tds_payable", "2210"),
        ("freight_inward", "5220"),
        ("round_off", "RO"),
    )
}
NIL = {"cgst": D("0"), "sgst": D("0"), "igst": D("0")}


def _purchase(**kw: object) -> journal.Voucher:
    args: dict[str, object] = {
        "no": "INV-1", "on": ON, "event_period": "2026-11", "supplier": "S1", "supplier_name": "Alpha",
        "gstin": None, "gl_lines": [("1410", D("100000.00"), "Bearing")], "freight": D("0"),
        "tax": {**NIL, "igst": D("18000.00")}, "round_off": D("0"), "tds": D("0"), "msme": False,
        "reverse_charge": False, "maps": MAPS,
    }  # fmt: skip
    return journal.purchase(**(args | kw))  # type: ignore[arg-type]


def _payable(v: journal.Voucher) -> tuple[D, D]:
    line = next(ln for ln in v.lines if ln.ledger_code == "2120")
    return line.debit, line.credit


@pytest.mark.parametrize(
    ("kw", "owed"),
    [
        ({}, D("118000.00")),
        ({"tds": D("2000.00")}, D("116000.00")),  # TDS is held back once, not twice
        ({"tds": D("0.01")}, D("117999.99")),  # the smallest TDS
        ({"reverse_charge": True, "tds": D("2000.00")}, D("98000.00")),  # the GST is ours to pay, not the supplier's
        ({"round_off": D("0.40"), "tds": D("2000.00")}, D("116000.40")),
        ({"round_off": D("-0.40"), "tds": D("2000.00")}, D("115999.60")),
        ({"freight": D("500.00"), "tds": D("1000.00")}, D("117500.00")),
    ],
)
def test_an_invoice_voucher_balances_and_owes_the_right_amount(kw: dict[str, object], owed: D) -> None:
    v = _purchase(**kw)

    assert v.balanced and v.debit == v.credit
    assert _payable(v) == (D("0.00"), owed)
    journal.render([v])  # the export accepts it


def test_tds_equal_to_the_whole_invoice_leaves_nothing_payable_and_still_balances() -> None:
    v = _purchase(tax=NIL, gl_lines=[("1410", D("100.00"), None)], tds=D("100.00"))

    assert v.balanced
    assert not any(ln.ledger_code == "2120" for ln in v.lines)


def _note(kind: str, issuer: str) -> journal.Voucher:
    return journal.note(
        kind=kind, no="N-1", on=ON, event_period="2026-11", supplier="S1", supplier_name="Alpha", gstin=None,
        gl_lines=[("1410", D("1000.00"), "Bearing")], tax={**NIL, "cgst": D("90.00"), "sgst": D("90.00")},
        msme=False, maps=MAPS, issuer=issuer,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("kind", "issuer", "payable"),
    [
        ("credit_note", "supplier", (D("1180.00"), D("0.00"))),  # lowers what we owe
        ("debit_note", "company", (D("1180.00"), D("0.00"))),  # our debit note: money owed back to us
        ("debit_note", "supplier", (D("0.00"), D("1180.00"))),  # the supplier's debit note raises what we owe
    ],
)
def test_every_note_balances_on_the_side_its_issuer_puts_it(kind: str, issuer: str, payable: tuple[D, D]) -> None:
    v = _note(kind, issuer)

    assert v.balanced and v.debit == D("1180.00")
    assert _payable(v) == payable
    journal.render([v])
