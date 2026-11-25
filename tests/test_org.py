"""The organisation model (WP1): one legal entity that documents carry, the unit tree over places, departments and cost
centres, and the store inside a stock location.

Given a company with a plant, an office, a department and a cost centre, when the masters are written (as the ERP
import writes them), then each row gets its unit and its store in the same transaction, a document written by any
service carries the company's entity, and a place's kind is one of plant, office or store -- never a display label.
"""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from p2p.main import app
from p2p.masters import org, org_external
from p2p.platform import routing, tenants, users
from p2p.platform.sod import user
from p2p.platform.tokens import create_access_token

client = TestClient(app)
PASSWORD = "correct horse battery"


@dataclass
class Company:
    slug: str
    db: Session


@pytest.fixture
def company(control_db: str) -> Iterator[Company]:
    """A company with a plant that holds stock, an office that does not, a department and a cost centre."""
    slug = "org" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    db = Session(routing.engine_for(slug))
    db.execute(
        text(
            "insert into company (code, legal_name, short_name, pan, currency, fy_start_month) "
            "values ('APX', 'Apex Pumps Private Limited', 'Apex Pumps', '27APXCA0000P1ZL', 'INR', 4)"
        )  # fmt: skip
    )
    db.execute(
        text(
            "insert into location (code, name, type, is_stock_location, state_code) values "
            "('PLT-CKN', 'Plant, Chakan', 'plant', true, '27'), "
            "('OFF-BLR', 'Office, Bengaluru', 'office', false, '29')"
        )  # fmt: skip
    )
    db.execute(text("insert into department (code, name) values ('PUR', 'Purchasing'), ('PROD', 'Production')"))
    db.execute(
        text(
            "insert into cost_centre (code, name, department_code, location_code) "
            "values ('CC-PUR-CKN', 'Purchasing at Chakan', 'PUR', 'PLT-CKN')"
        )  # fmt: skip
    )
    db.execute(text("insert into supplier (code, legal_name, status) values ('S1', 'Bearing House', 'active')"))
    db.commit()
    try:
        yield Company(slug, db)
    finally:
        db.close()
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _document(db: Session) -> dict[str, str]:
    """One row in each document table, written the way a service writes it: without naming the entity."""
    today, fy = date(2026, 11, 6), "2026-27"
    db.execute(
        text("insert into request (no, ship_to_location, type, channel) values ('PR-1', 'PLT-CKN', 'goods', 'form')")
    )
    db.execute(text("insert into rfq (no, due_date) values ('RFQ-1', :d)"), {"d": today})
    db.execute(text("insert into po (no, supplier_code, ship_to_location) values ('PO-1', 'S1', 'PLT-CKN')"))
    db.execute(
        text(
            "insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, received_on, "
            "taxable, total) values ('INV-1', 'S1', 'BH-7', 'bh-7', :d, :fy, :d, 0, 0)"
        ),  # fmt: skip
        {"d": today, "fy": fy},
    )
    db.execute(
        text("insert into payment_run (no, run_date, proposed_by) values ('RUN-1', :d, 'someone')"), {"d": today}
    )
    db.execute(text("insert into payment (no, run_no, supplier_code, amount) values ('PAY-1', 'RUN-1', 'S1', 0)"))
    db.commit()
    no = {"request": "PR-1", "rfq": "RFQ-1", "po": "PO-1", "invoice": "INV-1", "payment": "PAY-1"}
    return {table: str(org.entity_of(db, table, number)) for table, number in no.items()}


def _headers(slug: str, role: str) -> dict[str, str]:
    uid = users.create_user(slug, f"{role.lower()}{uuid.uuid4().hex[:6]}@example.com", PASSWORD, f"{role} Person", role)
    return {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


# ---- the legal entity ----------------------------------------------------------------------------


def test_one_entity_per_company_kept_from_the_company_master(company: Company) -> None:
    entity = org.legal_entity(company.db)

    assert entity is not None
    assert (entity["code"], entity["legal_name"], entity["pan"]) == (
        "APX",
        "Apex Pumps Private Limited",
        "27APXCA0000P1ZL",
    )
    assert entity["currency"] == "INR"
    assert entity["fy_start_month"] == 4


def test_a_second_legal_entity_is_refused_in_phase_one(company: Company) -> None:
    with pytest.raises(IntegrityError):
        company.db.execute(text("insert into legal_entity (code, legal_name) values ('APX-2', 'Second Entity')"))
        company.db.commit()
    company.db.rollback()


def test_every_document_carries_the_entity_even_when_its_writer_does_not_name_one(company: Company) -> None:
    found = _document(company.db)

    assert found == {"request": "APX", "rfq": "APX", "po": "APX", "invoice": "APX", "payment": "APX"}


def test_the_entity_follows_the_company_master(company: Company) -> None:
    company.db.execute(text("update company set legal_name = 'Apex Pumps Limited'"))
    company.db.commit()

    entity = org.legal_entity(company.db)
    assert entity is not None and entity["legal_name"] == "Apex Pumps Limited"


def test_entity_of_refuses_a_table_that_is_not_a_document(company: Company) -> None:
    with pytest.raises(ValueError):
        org.entity_of(company.db, "item", "RM-06")


# ---- the unit tree -------------------------------------------------------------------------------


def test_every_place_department_and_cost_centre_has_one_unit_linked_to_it(company: Company) -> None:
    units = {u["code"]: u for u in org.units(company.db)}

    assert units["ORG"]["type"] == "company" and units["ORG"]["parent_code"] is None
    assert units["LOC-PLT-CKN"]["type"] == "plant"
    assert units["LOC-PLT-CKN"]["location_code"] == "PLT-CKN"
    assert units["LOC-OFF-BLR"]["type"] == "office"
    assert units["DEPT-PUR"]["type"] == "department" and units["DEPT-PUR"]["department_code"] == "PUR"
    assert units["COST-CC-PUR-CKN"]["type"] == "cost_centre"
    assert units["COST-CC-PUR-CKN"]["cost_centre_code"] == "CC-PUR-CKN"
    assert all(u["parent_code"] == "ORG" for code, u in units.items() if code != "ORG")


def test_the_tree_nests_and_no_unit_is_lost(company: Company) -> None:
    roots = org.tree(company.db)

    assert [r["code"] for r in roots] == ["ORG"]
    assert {c["code"] for c in roots[0]["children"]} == {
        "LOC-PLT-CKN",
        "LOC-OFF-BLR",
        "DEPT-PUR",
        "DEPT-PROD",
        "COST-CC-PUR-CKN",
    }


def test_a_department_unit_may_not_carry_a_place(company: Company) -> None:
    """A place and a set of people are different things: the database refuses a unit that is both."""
    with pytest.raises(IntegrityError):
        company.db.execute(
            text(
                "insert into org_unit (code, name, type, department_code, location_code) "
                "values ('MIXED', 'Both', 'department', 'PUR', 'PLT-CKN')"
            )  # fmt: skip
        )
        company.db.commit()
    company.db.rollback()


def test_a_place_kind_is_one_of_three_and_not_free_text(company: Company) -> None:
    with pytest.raises(IntegrityError):
        company.db.execute(text("insert into location (code, name, type) values ('X1', 'Odd place', 'branch')"))
        company.db.commit()
    company.db.rollback()


def test_moving_a_unit_is_audited_and_a_place_can_go_under_a_place(company: Company) -> None:
    org.move(company.db, "LOC-OFF-BLR", "LOC-PLT-CKN", user(1), "the office staff moved to the plant")

    moved = next(u for u in org.units(company.db) if u["code"] == "LOC-OFF-BLR")
    assert moved["parent_code"] == "LOC-PLT-CKN"
    audit_row = company.db.execute(
        text("select actor_type, action, entity, entity_id, reason from audit_event where action = 'org_unit.move'")
    ).first()
    assert audit_row is not None
    assert tuple(audit_row) == (
        "user",
        "org_unit.move",
        "org_unit",
        "LOC-OFF-BLR",
        "the office staff moved to the plant",
    )


def test_a_unit_cannot_go_under_itself_or_under_its_own_child(company: Company) -> None:
    org.move(company.db, "LOC-OFF-BLR", "LOC-PLT-CKN", user(1))

    with pytest.raises(ValueError, match="already above it"):
        org.move(company.db, "LOC-PLT-CKN", "LOC-OFF-BLR", user(1))
    with pytest.raises(ValueError, match="already above it"):
        org.move(company.db, "LOC-PLT-CKN", "LOC-PLT-CKN", user(1))


def test_the_company_is_the_root_and_cannot_be_moved(company: Company) -> None:
    with pytest.raises(ValueError, match="root"):
        org.move(company.db, "ORG", "LOC-PLT-CKN", user(1))


# ---- stores --------------------------------------------------------------------------------------


def test_a_store_exists_under_every_stock_location_and_only_there(company: Company) -> None:
    found = org.stores(company.db)

    assert [(s["code"], s["location_code"], s["is_default"]) for s in found] == [("ST-PLT-CKN", "PLT-CKN", True)]
    assert org.default_store(company.db, "PLT-CKN") is not None
    assert org.default_store(company.db, "OFF-BLR") is None


def test_the_stock_flag_still_decides_and_a_new_stock_location_gets_its_store(company: Company) -> None:
    company.db.execute(text("update location set is_stock_location = true where code = 'OFF-BLR'"))
    company.db.commit()

    assert [s["code"] for s in org.stores(company.db, location="OFF-BLR")] == ["ST-OFF-BLR"]


def test_a_place_cannot_have_two_default_stores(company: Company) -> None:
    with pytest.raises(IntegrityError):
        company.db.execute(
            text("insert into store (code, name, location_code, is_default) values ('ST-2', 'Second', 'PLT-CKN', true)")
        )
        company.db.commit()
    company.db.rollback()


# ---- external ids and ownership ------------------------------------------------------------------


def test_the_erp_key_and_the_owner_are_kept_beside_our_code(company: Company) -> None:
    assert org_external.owner_of(company.db, "location", "PLT-CKN") == "platform"

    org_external.link(company.db, "location", "PLT-CKN", system="erp", external_key="PLANT-001", actor=user(1))

    assert org_external.owner_of(company.db, "location", "PLT-CKN") == "erp"
    assert org_external.internal_id_of(company.db, "location", "erp", "PLANT-001") == "PLT-CKN"
    assert [r["external_key"] for r in org_external.refs(company.db, "location", "PLT-CKN")] == ["PLANT-001"]
    audit_row = company.db.execute(
        text("select action, entity, entity_id from audit_event where action = 'external_ref.link'")
    ).first()
    assert audit_row is not None and tuple(audit_row) == ("external_ref.link", "location", "PLT-CKN")


def test_a_table_without_a_declared_owner_is_refused(company: Company) -> None:
    with pytest.raises(ValueError):
        org_external.owner_of(company.db, "request", "PR-1")


# ---- the API -------------------------------------------------------------------------------------


def test_the_organisation_screen_reads_units_stores_and_the_entity(company: Company) -> None:
    reader = _headers(company.slug, "Buyer")

    units = client.get("/api/org/units", headers=reader).json()
    stores = client.get("/api/org/stores", headers=reader).json()
    entity = client.get("/api/org/entity", headers=reader).json()

    assert units["kinds"][:3] == ["company", "division", "plant"]
    assert units["tree"][0]["code"] == "ORG"
    assert any(u["code"] == "DEPT-PUR" for u in units["units"])
    assert [s["location_code"] for s in stores] == ["PLT-CKN"]
    assert entity["legal_name"] == "Apex Pumps Private Limited"


def test_reading_units_needs_a_login() -> None:
    assert client.get("/api/org/units").status_code in (401, 403)


def test_only_an_administrator_moves_a_unit(company: Company) -> None:
    refused = client.put(
        "/api/org/units/LOC-OFF-BLR/parent",
        json={"parent_code": "LOC-PLT-CKN"},
        headers=_headers(company.slug, "Buyer"),
    )
    allowed = client.put(
        "/api/org/units/LOC-OFF-BLR/parent",
        json={"parent_code": "LOC-PLT-CKN", "reason": "moved"},
        headers=_headers(company.slug, "Admin"),
    )

    assert refused.status_code == 403
    assert allowed.status_code == 200 and allowed.json()["parent_code"] == "LOC-PLT-CKN"


def test_moving_a_unit_to_a_place_that_does_not_exist_is_refused_in_words(company: Company) -> None:
    answer = client.put(
        "/api/org/units/LOC-OFF-BLR/parent",
        json={"parent_code": "NOWHERE"},
        headers=_headers(company.slug, "Admin"),
    )

    assert answer.status_code == 422
    assert "is not an organisation unit" in answer.json()["detail"]
