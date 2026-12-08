"""The requisition list's quantity: the total of the unit most lines use, then each other unit's total, as exact text."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_sourcing import PASSWORD, _headers, _request, db  # noqa: F401 - the same small company

from p2p.formulas.quantities import unit_totals
from p2p.main import app
from p2p.platform import users

client = TestClient(app)


def _units(db: Session, no: str, units: list[tuple[str, str]]) -> None:
    """A request with one line for each (unit, quantity)."""
    _request(db, no, [("A", q, None, "C1") for _, q in units])
    for line, (unit, _) in enumerate(units, start=1):
        db.execute(
            text("update request_line set uom = :u where request_no = :r and line_no = :l"),
            {"u": unit, "r": no, "l": line},
        )
    db.commit()


def test_the_list_gives_the_unit_most_lines_use_first_and_every_unit_total_as_exact_text(db: Session) -> None:  # noqa: F811
    slug, sfx = db.info["slug"], db.info["sfx"]
    buyer = _headers(slug, users.create_user(slug, f"b{sfx}@x.example", PASSWORD, "Buyer", "Buyer"), "Buyer")
    # Given a requisition of three lines in pieces (60 + 100 + 120) and one in litres, the litres line first
    _units(db, "R-MAJ", [("LTR", "12.5"), ("NOS", "60"), ("NOS", "100"), ("NOS", "120")])
    # and one split evenly, so the first line's unit leads; one in a single unit; one with fractions that add up
    _units(db, "R-TIE", [("LTR", "5"), ("NOS", "7"), ("LTR", "1.25"), ("NOS", "3")])
    _units(db, "R-ONE", [("NOS", "370")])
    _units(db, "R-FRAC", [("KGS", "0.1"), ("KGS", "0.2")])

    # When the buyer opens the list
    rows = {r["id"]: r["unit_totals"] for r in client.get("/api/requisitions?buying=true", headers=buyer).json()}

    # Then the majority unit leads, a tie goes to the first line's unit, and no total passes through a float
    assert rows["R-MAJ"] == [{"uom": "NOS", "qty": "280"}, {"uom": "LTR", "qty": "12.5"}]
    assert rows["R-TIE"] == [{"uom": "LTR", "qty": "6.25"}, {"uom": "NOS", "qty": "10"}]
    assert rows["R-ONE"] == [{"uom": "NOS", "qty": "370"}]
    assert rows["R-FRAC"] == [{"uom": "KGS", "qty": "0.3"}]


def test_a_document_without_lines_has_no_totals_and_a_tie_goes_to_the_first_unit() -> None:
    assert unit_totals([]) == []
    assert unit_totals([("NOS", Decimal("1")), ("LTR", Decimal("2"))]) == [
        {"uom": "NOS", "qty": "1"},
        {"uom": "LTR", "qty": "2"},
    ]
    assert unit_totals([("LTR", Decimal("2")), ("NOS", Decimal("1")), ("NOS", Decimal("1"))])[0]["uom"] == "NOS"
