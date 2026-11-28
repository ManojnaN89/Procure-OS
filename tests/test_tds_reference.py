"""The tax-at-source sections, rates, thresholds and labels are data in `ref_tds_section` (rule 8), not code.

Given, when and then in each test. The table is the one a new company gets from `data/reference/tds_sections.csv`.
"""

import csv
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import payment as rules
from p2p.invoices import tds
from p2p.platform import reference, routing, tenants

D = Decimal
NEW_ACT_DAY = date(2026, 4, 1)
DAY_BEFORE = date(2026, 3, 31)


@pytest.fixture(scope="module")
def tenant_db(control_db: str) -> Iterator[Session]:
    slug = "t" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug).ok  # loads the reference data
    db = Session(routing.engine_for(slug))
    yield db
    db.close()


@pytest.fixture(autouse=True)
def _clean(tenant_db: Session) -> Iterator[None]:
    yield
    tenant_db.rollback()


# ---- the label comes from the row's act and reference -------------------------------------------


def test_a_row_of_the_old_act_is_quoted_by_its_section_alone() -> None:
    assert rules.section_label("194C", "1961", "s.393(1) Table Sl. 6(i)(a)") == "194C"


def test_a_row_of_the_new_act_is_quoted_by_its_reference_with_the_section_in_brackets() -> None:
    assert rules.section_label("194H", "2025", "s.393(1) Table Sl. 1(ii)") == "s.393(1) Table Sl. 1(ii) [194H]"


@pytest.mark.parametrize("empty", [None, ""])
def test_a_new_act_row_without_a_reference_says_it_is_not_yet_set(empty: str | None) -> None:
    assert rules.section_label("194H", "2025", empty) == "194H (new-Act reference not yet set)"


@pytest.mark.parametrize(
    ("code", "before", "after"),
    [
        ("194Q", "194Q", "s.393(1) Table Sl. 8(ii) [194Q]"),
        ("194H", "194H", "s.393(1) Table Sl. 1(ii) [194H]"),
        ("194-I(b)", "194-I(b)", "s.393(1) Table Sl. 2(ii)(b) [194-I(b)]"),
        ("194-I(a)", "194-I(a)", "s.393(1) Table Sl. 2(ii)(a) [194-I(a)]"),
        ("194J(b)", "194J(b)", "s.393(1) Table Sl. 6(iii) rate (b) [194J(b)]"),
    ],
)
def test_the_label_changes_on_1_april_2026_from_the_data_for_every_section(
    tenant_db: Session, code: str, before: str, after: str
) -> None:
    # given the reference file, when a section is looked up the day before and on 1 April 2026,
    # then the old form and the Act 2025 form come from the two rows in force, not from code
    assert tds.section_row(tenant_db, code, DAY_BEFORE).label == before
    assert tds.section_row(tenant_db, code, NEW_ACT_DAY).label == after


def test_the_row_in_force_travels_with_the_rule_so_a_booking_keeps_its_version(tenant_db: Session) -> None:
    old = tds.section_row(tenant_db, "194Q", DAY_BEFORE)
    new = tds.section_row(tenant_db, "194Q", NEW_ACT_DAY)
    assert (old.act, old.effective_from) == ("1961", date(2021, 7, 1))
    assert (new.act, new.effective_from, new.new_act_ref) == ("2025", NEW_ACT_DAY, "s.393(1) Table Sl. 8(ii)")
    assert old.id != new.id


def test_194c_takes_the_rate_of_the_payee_kind_from_the_data(tenant_db: Session) -> None:
    individual = tds.section_row(tenant_db, "194C", NEW_ACT_DAY, pan="ABCPD0000P")
    company = tds.section_row(tenant_db, "194C", NEW_ACT_DAY, pan="ABCCC0000C")
    assert (individual.rate_pct, company.rate_pct) == (D("1.000"), D("2.000"))
    assert tds.section_row(tenant_db, "194H", NEW_ACT_DAY, pan="ABCPD0000P").rate_pct == D("2.000")  # any payee


def test_a_date_with_no_row_is_refused_not_guessed(tenant_db: Session) -> None:
    with pytest.raises(tds.TdsError, match="no row for section 194Q"):
        tds.section_row(tenant_db, "194Q", date(2001, 1, 1))


# ---- the figures come from the row, with the boundaries at the threshold -------------------------


def test_194q_at_the_threshold_holds_nothing_and_above_it_the_rate_from_the_row(tenant_db: Session) -> None:
    row = tds.section_row(tenant_db, "194Q", NEW_ACT_DAY)
    assert (row.threshold_annual, row.base_rule) == (D("5000000.00"), rules.EXCESS_BASIS)
    assert rules.tds_for(row, D("0.01"), D("4999999.99"), D(0)).amount == D("0.00")  # exactly at 50 lakh
    assert rules.tds_for(row, D("100000"), D("5000000"), D(0)).amount == D("100.00")  # 0.1% of the part above
    assert rules.tds_for(row, D("100000"), D("5000000"), D(0), pan_inoperative=True).amount == D("5000.00")


def test_194h_charges_the_whole_sum_above_twenty_thousand_and_rounds_to_paise(tenant_db: Session) -> None:
    row = tds.section_row(tenant_db, "194H", NEW_ACT_DAY)
    assert (row.threshold_annual, row.base_rule) == (D("20000.00"), rules.ENTIRE_BASIS)
    assert rules.tds_for(row, D("20000"), D(0), D(0)).amount == D("0")  # at the threshold
    assert rules.tds_for(row, D("20000.01"), D(0), D(0)).amount == D("400.00")  # 400.0002 rounds to 400.00
    assert rules.tds_for(row, D("20000.01"), D(0), D(0)).section.endswith("[194H]")
    j = tds.section_row(tenant_db, "194J(b)", NEW_ACT_DAY)
    assert rules.tds_for(j, D("50000.05"), D("0.01"), D(0)).amount == D("5000.01")  # 5000.005 rounds half up


def test_194_i_thresholds_come_from_the_row_in_force(tenant_db: Session) -> None:
    old = tds.section_row(tenant_db, "194-I(b)", DAY_BEFORE)
    new = tds.section_row(tenant_db, "194-I(b)", NEW_ACT_DAY)
    assert (old.threshold_annual, old.threshold_single) == (None, D("50000.00"))  # the 2025-26 row: 50,000 a month
    assert (new.threshold_annual, new.threshold_single) == (None, D("50000.00"))
    assert (old.rate_pct, new.rate_pct) == (D("10.000"), D("10.000"))


# ---- a change in the data changes the result with no change in code -----------------------------


def test_a_changed_row_changes_the_rate_and_the_label_without_any_code_change(tenant_db: Session) -> None:
    # given the 194H row of the new Act edited in the table (a rate of 3% and no reference),
    tenant_db.execute(
        text(
            "update ref_tds_section set rate_pct = 3, new_act_ref = null "
            "where section = '194H' and act = '2025' and effective_from = :d"
        ),
        {"d": NEW_ACT_DAY},
    )
    row = tds.section_row(tenant_db, "194H", NEW_ACT_DAY)
    # then the same formula gives the new amount and the label marks the missing reference
    assert rules.tds_for(row, D("100000"), D(0), D(0)).amount == D("3000.00")
    assert row.label == "194H (new-Act reference not yet set)"


def test_the_goods_section_is_a_setting_not_a_constant(tenant_db: Session) -> None:
    assert tds.goods_section(tenant_db) == "194Q"
    tenant_db.execute(text("insert into org_setting (key, value) values ('tds_goods_section', '194C')"))
    assert tds.goods_section(tenant_db) == "194C"


def test_a_new_version_of_the_file_changes_the_labels_from_its_date_and_keeps_the_rows_booked_against(
    tenant_db: Session, tmp_path: Path
) -> None:
    # given a copy of the reference files where the 194H row of the new Act is closed on 31 March 2027 and a new one
    # starts on 1 April 2027 with another reference,
    copy = tmp_path / "reference"
    shutil.copytree(reference.reference_dir(), copy)
    path = copy / "tds_sections.csv"
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    fields = list(rows[0].keys())
    extra = []
    for r in rows:
        if r["section"] == "194H" and r["act"] == "2025":
            extra = [{**r, "new_act_ref": "s.393(1) Table Sl. 1(ii) (revised)", "effective_from": "2027-04-01"}]
            r["effective_to"] = "2027-03-31"
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows + extra)
    keyed = "select id, section, act, effective_from from ref_tds_section"
    ids = {(r.section, r.act, r.effective_from): r.id for r in tenant_db.execute(text(keyed))}
    # when it is loaded,
    reference.load_reference(tenant_db, copy)
    # then the labels follow the dates, and a row that stayed keeps its id (a booked entry still points at it)
    assert tds.section_row(tenant_db, "194H", date(2027, 3, 31)).label == "s.393(1) Table Sl. 1(ii) [194H]"
    assert tds.section_row(tenant_db, "194H", date(2027, 4, 1)).label == "s.393(1) Table Sl. 1(ii) (revised) [194H]"
    after = {(r.section, r.act, r.effective_from): r.id for r in tenant_db.execute(text(keyed))}
    assert all(after[k] == v for k, v in ids.items())
    # and loading the original file again puts it back, without the added row
    reference.load_reference(tenant_db)
    assert tds.section_row(tenant_db, "194H", date(2027, 4, 1)).label == "s.393(1) Table Sl. 1(ii) [194H]"
