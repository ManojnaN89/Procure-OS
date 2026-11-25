"""Display labels (WP1): the company's own words for the things the platform names.

Given a company that calls a location a "Branch" and a purchase request a "Requisition", when a screen or a document
names one, then it shows the company's word; and because no rule reads a label, every figure and every decision stays
exactly as it was.
"""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.main import app
from p2p.orders import document
from p2p.platform import labels, routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
PASSWORD = "correct horse battery"


@pytest.fixture
def company(control_db: str) -> Iterator[tuple[str, Session]]:
    slug = "lab" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    db = Session(routing.engine_for(slug))
    db.execute(
        text("insert into company (code, legal_name, short_name) values ('APX', 'Apex Pumps Private Limited', 'Apex')")
    )
    db.execute(
        text("insert into location (code, name, type, is_stock_location) values ('PLT-A', 'Plant A', 'plant', true)")
    )
    db.commit()
    try:
        yield slug, db
    finally:
        db.close()
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _headers(slug: str, role: str = "Admin") -> dict[str, str]:
    uid = users.create_user(slug, f"{role.lower()}{uuid.uuid4().hex[:6]}@example.com", PASSWORD, f"{role} Person", role)
    return {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


def test_every_canonical_term_has_a_plain_name_until_the_company_changes_it(company: tuple[str, Session]) -> None:
    _, db = company

    assert labels.label(db, "supplier") == "Supplier"
    assert labels.label(db, "supplier", count=3) == "Suppliers"
    assert labels.label(db, "location", count=1) == "Location"
    assert labels.label(db, "request", count=2) == "Purchase requests"
    assert set(labels.all_labels(db)) == set(labels.SEED)


def test_a_place_kind_reads_in_the_company_words_and_an_untyped_place_reads_as_a_place(
    company: tuple[str, Session],
) -> None:
    _, db = company

    assert labels.location_kind_label(db, "plant") == "Plant"
    assert labels.location_kind_label(db, "store") == "Store"
    assert labels.location_kind_label(db, None) == "Location"


def test_the_company_renames_a_thing_and_every_reader_follows(company: tuple[str, Session]) -> None:
    slug, db = company
    admin = _headers(slug)

    answer = client.put(
        "/api/labels/location",
        json={"singular": "Branch", "plural": "Branches", "reason": "we call them branches"},
        headers=admin,
    )

    assert answer.status_code == 200
    assert labels.label(db, "location") == "Branch"
    assert labels.label(db, "location", count=4) == "Branches"
    assert client.get("/api/labels", headers=admin).json()["labels"]["location"] == {
        "singular": "Branch",
        "plural": "Branches",
    }
    history = db.execute(
        text(
            "select actor_type, action, entity, entity_id, after, reason from audit_event where action = 'label.change'"
        )
    ).first()
    assert history is not None
    assert (history[0], history[2], history[3], history[5]) == (
        "user",
        "display_label",
        "location",
        "we call them branches",
    )
    assert history[4]["singular"] == "Branch"


def test_a_label_needs_both_words_and_a_real_term(company: tuple[str, Session]) -> None:
    slug, _ = company
    admin = _headers(slug)

    assert (
        client.put("/api/labels/location", json={"singular": "", "plural": "Branches"}, headers=admin).status_code
        == 422
    )
    assert client.put("/api/labels/wibble", json={"singular": "A", "plural": "Bs"}, headers=admin).status_code == 404


def test_only_an_administrator_renames_a_thing(company: tuple[str, Session]) -> None:
    slug, _ = company

    answer = client.put(
        "/api/labels/location", json={"singular": "Branch", "plural": "Branches"}, headers=_headers(slug, "Requester")
    )

    assert answer.status_code == 403


def test_the_document_title_follows_the_label_and_no_figure_moves(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    """A label is presentation: the same order, in different words, with the same total."""
    from po_versions_support import sent_order
    from test_order_changes import _pdf_text

    po_no, _, _ = sent_order(shop, outbox)
    total = shop.execute(text("select total from po where no = :n"), {"n": po_no}).scalar_one()
    plain = _pdf_text(document.order_document(shop, po_no))

    shop.execute(
        text(
            "update display_label set singular = 'Supply order', plural = 'Supply orders' where term = 'purchase_order'"
        )
    )
    shop.commit()
    renamed = _pdf_text(document.order_document(shop, po_no))

    assert f"PURCHASE ORDER {po_no}" in plain
    assert f"SUPPLY ORDER {po_no}" in renamed
    assert shop.execute(text("select total from po where no = :n"), {"n": po_no}).scalar_one() == total
    assert str(total) in plain.replace(",", "") and str(total) in renamed.replace(",", "")  # the money did not move
