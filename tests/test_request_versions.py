"""A request's versions and the stage its lines are at: what an approver was given, what makes that stale, and the
derived `open` / `sourcing` / `ordered` / `cancelled` that used to be stored by whoever remembered to update it."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import TODAY, _make_logins, _org, _request

from p2p.approvals import workflow
from p2p.platform import files, routing, sod, tenants
from p2p.requests import structure, versions

D = Decimal


@dataclass
class Shop:
    slug: str
    db: Session
    keeper: int  # U4, a Requester who raises the requests
    stores: int  # U3, the stores head: the manager of U4
    director: int  # U1


@pytest.fixture(scope="module")
def shop(control_db: str) -> Iterator[Shop]:
    slug = "a9v" + uuid.uuid4().hex[:6]
    assert tenants.create_tenant(slug, load_reference=False).ok
    db = Session(routing.engine_for(slug))
    sfx = uuid.uuid4().hex[:6]
    _org(db, sfx)
    # the company itself, so the one legal entity every document names exists (WP1, migration 0220)
    db.execute(
        text(
            "insert into company (code, legal_name, pan, cin, registered_address, currency, fy_start_month) values "
            "('ACP', 'Apex Pumps Private Limited', 'AAAAA0000A', 'U00000MH2020PTC000000', 'Chakan, Pune', 'INR', 4)"
        )
    )
    db.execute(
        text(
            "insert into location (code, name, is_stock_location) values ('WH-BLR', 'Store', true), ('HO', 'Office', false)"
        )
    )
    db.execute(text("insert into gl_account (code, name) values ('G1', 'Materials')"))
    db.execute(text("insert into cost_centre (code, name, location_code, department_code, active) values ('CC1', 'Production', 'WH-BLR', 'LOG', true), ('CC2', 'Packing', 'WH-BLR', 'LOG', true)"))  # fmt: skip
    db.execute(text("insert into supplier (code, legal_name, status, state_code) values ('S1', 'Bearing Co', 'active', '27')"))  # fmt: skip
    db.execute(text("insert into item_category (code, name) values ('BRG', 'Bearings')"))
    db.execute(
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price, "
            "gst_rate_before, gst_rate_after) values ('IT-1', 'Bearing', 'BRG', 'NOS', 'NOS', true, true, 100, 18, 18)"
        )
    )
    db.commit()
    logins = _make_logins(slug, sfx)
    yield Shop(slug, db, logins.keeper, logins.stores, logins.director)
    db.close()
    routing.clear_engine_cache()


def _draft(shop: Shop, no: str, value: str = "20000", *, qty: str = "10", price: str = "100") -> str:
    """A draft request for one line of `IT-1`, raised by the keeper with a value that needs a person to approve it."""
    _request(shop.db, no, value, requester="U4", kind="goods")
    shop.db.execute(
        text(
            "update request_line set item_code = 'IT-1', qty = :q, est_price = :p, gl_code = 'G1', "
            "cost_centre_code = 'CC1', uom = 'NOS', need_by = '2026-12-01' where request_no = :n"
        ),
        {"q": D(qty), "p": D(price), "n": no},
    )
    shop.db.commit()
    return no


def _submit(shop: Shop, no: str) -> workflow.Submitted:
    return workflow.submit(shop.db, shop.slug, no, sod.user(shop.keeper), today=TODAY)


def _steps(shop: Shop, no: str) -> list[dict]:
    """Every approval step of the request, in order, across rounds."""
    return [
        dict(r)
        for r in shop.db.execute(
            text(
                "select step, approver, status, request_version from approval_step where request_no = :n "
                "order by round, step"
            ),
            {"n": no},
        ).mappings()
    ]


def _pending(shop: Shop, no: str) -> dict | None:
    return next((s for s in _steps(shop, no) if s["status"] == "pending"), None)


# ---- the version an approver was given --------------------------------------------------------


def test_submitting_keeps_the_request_as_it_is_and_binds_the_first_step_to_it(
    shop: Shop,
) -> None:
    no = _draft(shop, "VER-1")

    result = _submit(shop, no)

    assert result.approvers == ["U3"]
    kept = versions.get(shop.db, no, 1)
    assert (kept["status"], kept["rule_code"], int(kept["total_value"])) == (
        "submitted",
        "REQ-02",
        20000,
    )
    assert kept["snapshot"]["lines"][0]["qty"] == "10.0000"
    assert shop.db.execute(text("select version from request where no = :n"), {"n": no}).scalar_one() == 1
    assert _pending(shop, no)["request_version"] == 1  # type: ignore[index]


def test_the_request_is_approved_on_the_version_it_was_submitted_as(shop: Shop) -> None:
    no = _draft(shop, "VER-2")
    _submit(shop, no)

    assert workflow.approve(shop.db, shop.slug, no, shop.stores, "looks right") == "approved"

    assert versions.get(shop.db, no, 1)["status"] == "approved"
    assert shop.db.execute(text("select status from request where no = :n"), {"n": no}).scalar_one() == "approved"
    event = shop.db.execute(
        text("select after from audit_event where action = 'request.approved' and entity_id = :n"),
        {"n": no},
    ).one()
    assert event[0]["version"] == 1


def test_a_line_that_moves_after_submission_makes_the_approval_stale_and_the_request_goes_back(
    shop: Shop,
) -> None:
    # given a submitted request, and the ERP moves a need-by on it (demand_changes writes exactly this)
    no = _draft(shop, "VER-3")
    _submit(shop, no)
    shop.db.execute(
        text("update request_line set need_by = '2026-12-20' where request_no = :n and line_no = 1"),
        {"n": no},
    )
    shop.db.commit()

    # when the approver decides it
    with pytest.raises(workflow.ApprovalError, match="It changed after it was given to you"):
        workflow.approve(shop.db, shop.slug, no, shop.stores, "fine by me")

    # then nothing was approved, the request is back with its requester, and the audit says what moved
    row = shop.db.execute(text("select status, decision_reason from request where no = :n"), {"n": no}).one()
    assert row[0] == "returned" and "need-by date moved from 01 Dec 2026 to 20 Dec 2026" in row[1]
    assert versions.get(shop.db, no, 1)["status"] == "superseded"
    stale = shop.db.execute(
        text("select before, after from audit_event where action = 'request.approval_stale' and entity_id = :n"),
        {"n": no},
    ).one()
    assert stale[0] == {"version": 1} and len(stale[1]["changes"]) == 1
    assert (
        shop.db.execute(
            text("select count(*) from approval_step where request_no = :n and status = 'pending'"),
            {"n": no},
        ).scalar_one()
        == 0
    )


def test_submitting_it_again_makes_version_two_which_can_be_approved(
    shop: Shop,
) -> None:
    no = _draft(shop, "VER-4")
    _submit(shop, no)
    shop.db.execute(
        text("update request_line set need_by = '2026-12-20' where request_no = :n and line_no = 1"),
        {"n": no},
    )
    shop.db.commit()
    with pytest.raises(workflow.ApprovalError):
        workflow.approve(shop.db, shop.slug, no, shop.stores)

    _submit(shop, no)  # the requester sends it again, with the date as it now is
    assert workflow.approve(shop.db, shop.slug, no, shop.stores) == "approved"

    assert versions.get(shop.db, no, 2)["status"] == "approved"
    assert versions.get(shop.db, no, 1)["status"] == "superseded"
    assert _pending(shop, no) is None  # the chain is done
    assert _steps(shop, no)[-1]["request_version"] == 2
    assert versions.history(shop.db, no).versions[0]["version"] == 2


def test_a_returned_request_comes_back_as_a_new_version(shop: Shop) -> None:
    no = _draft(shop, "VER-5", "50000", qty="500")
    _submit(shop, no)

    workflow.return_for_changes(shop.db, no, shop.stores, "400 will do", tenant=shop.slug)
    assert versions.get(shop.db, no, 1)["status"] == "returned"
    shop.db.execute(text("update request_line set qty = 400 where request_no = :n and line_no = 1"), {"n": no})
    shop.db.execute(text("update request set total_value = 40000 where no = :n"), {"n": no})
    shop.db.commit()

    _submit(shop, no)

    assert versions.get(shop.db, no, 2)["snapshot"]["lines"][0]["qty"] == "400.0000"
    assert versions.get(shop.db, no, 1)["status"] == "returned"
    assert versions.get(shop.db, no, 2)["status"] == "submitted"
    assert _pending(shop, no)["request_version"] == 2  # type: ignore[index]


def test_an_approver_who_lowers_a_quantity_decides_on_a_new_version_and_the_next_person_gets_that_one(
    shop: Shop,
) -> None:
    # 6,00,000 needs the manager and then the director (REQ-04)
    no = _draft(shop, "VER-6", "600000", qty="6000", price="100")
    assert _submit(shop, no).approvers == ["U3", "U1"]

    workflow.approve(
        shop.db,
        shop.slug,
        no,
        shop.stores,
        "only 5,000 are needed",
        quantities={1: D("5000")},
    )

    assert versions.get(shop.db, no, 2)["snapshot"]["lines"][0]["qty"] == "5000.0000"
    assert versions.get(shop.db, no, 1)["status"] == "superseded"
    # the director is given the version the quantities ended at, and the request's value followed
    assert _pending(shop, no)["request_version"] == 2  # type: ignore[index]
    assert shop.db.execute(text("select total_value from request where no = :n"), {"n": no}).scalar_one() == D("500000.00")  # fmt: skip
    assert workflow.approve(shop.db, shop.slug, no, shop.director, "agreed") == "approved"


def test_lowering_a_quantity_keeps_a_split_line_adding_up_to_it(shop: Shop) -> None:
    no = _draft(shop, "VER-7", "600000", qty="6000", price="100")
    structure.set_line(
        shop.db,
        shop.slug,
        no,
        1,
        [
            structure.Split(cost_centre_code="CC1", gl_code="G1", pct=D("60")),
            structure.Split(cost_centre_code="CC2", gl_code="G1", pct=D("40")),
        ],
        sod.user(shop.keeper),
    )
    _submit(shop, no)

    workflow.approve(
        shop.db,
        shop.slug,
        no,
        shop.stores,
        "5,000 is enough",
        quantities={1: D("5000")},
    )

    parts = structure.allocations(shop.db, no, 1)
    assert [p["amount"] for p in parts] == [D("300000.00"), D("200000.00")]
    assert sum(p["amount"] for p in parts) == D("500000.00")  # the line as it now stands, to the paisa
    assert versions.get(shop.db, no, 2)["snapshot"]["lines"][0]["allocations"][0]["amount"] == "300000.00"


def test_the_same_facts_give_the_same_digest_and_a_changed_one_does_not(
    shop: Shop,
) -> None:
    no = _draft(shop, "VER-8")
    first = versions.digest(versions.snapshot(shop.db, no))
    assert first == versions.digest(versions.snapshot(shop.db, no))

    shop.db.execute(
        text("update request_line set need_by = '2026-12-24' where request_no = :n"),
        {"n": no},
    )
    shop.db.commit()
    assert versions.digest(versions.snapshot(shop.db, no)) != first


def test_a_cancelled_line_is_a_difference_an_approver_never_saw(shop: Shop) -> None:
    no = _draft(shop, "VER-9")
    _submit(shop, no)
    shop.db.execute(
        text("update request_line set status = 'cancelled' where request_no = :n"),
        {"n": no},
    )
    shop.db.commit()

    with pytest.raises(workflow.ApprovalError, match="line 1 was removed or cancelled"):
        workflow.approve(shop.db, shop.slug, no, shop.stores)


# ---- the stage of a line is derived ----------------------------------------------------------


def _stage(shop: Shop, no: str) -> tuple[str, str]:
    row = shop.db.execute(
        text(
            "select l.status, r.status from request_line l join request r on r.no = l.request_no "
            "where l.request_no = :n and l.line_no = 1"
        ),
        {"n": no},
    ).one()
    return str(row[0]), str(row[1])


def _approved(shop: Shop, no: str) -> str:
    """An approved, unsourced request with one line."""
    _draft(shop, no, "1000")
    shop.db.execute(text("update request set status = 'approved' where no = :n"), {"n": no})
    shop.db.commit()
    return no


def test_the_stage_follows_the_facts_open_then_sourcing_then_ordered_then_closed(
    shop: Shop,
) -> None:
    no = _approved(shop, "STG-1")
    assert _stage(shop, no) == ("open", "approved")

    # a sourcing decision is made for the line
    shop.db.execute(
        text(
            "insert into sourcing_decision (request_no, line_no, method, reason) values (:n, 1, 'rfq', 'no contract')"
        ),
        {"n": no},
    )
    shop.db.commit()
    assert _stage(shop, no) == ("sourcing", "approved")

    # an order line is made for it
    shop.db.execute(text("insert into po (no, po_type, supplier_code, ship_to_location, status) values ('PO-1', 'standard', 'S1', 'WH-BLR', 'approved')"))  # fmt: skip
    shop.db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, qty, uom, unit_price, "
            "gst_rate, taxable, status, source) values ('PO-1', 1, :n, 1, 'IT-1', 10, 'NOS', 100, 18, 0, 'open', 'award')"
        ),
        {"n": no},
    )
    shop.db.commit()
    assert _stage(shop, no) == (
        "ordered",
        "closed",
    )  # every line is ordered: the request closes itself

    # the order is cancelled: the line is back with the buyer and the request is open again
    shop.db.execute(text("update po_line set status = 'cancelled' where po_no = 'PO-1'"))
    shop.db.commit()
    assert _stage(shop, no) == ("sourcing", "approved")


def test_cancelling_the_last_open_line_cancels_the_line_and_closes_the_request(
    shop: Shop,
) -> None:
    no = _approved(shop, "STG-2")

    shop.db.execute(
        text("update request_line set status = 'cancelled' where request_no = :n"),
        {"n": no},
    )
    shop.db.commit()

    assert _stage(shop, no) == ("cancelled", "closed")
    assert (
        shop.db.execute(
            text("select count(*) from request_line where request_no = :n and cancelled_at is not null"),
            {"n": no},
        ).scalar_one()
        == 1
    )


def test_a_line_that_arrived_already_with_a_buyer_keeps_its_stage(shop: Shop) -> None:
    # a receipt without an order writes its line as 'sourcing' (receiving/unordered.py), and a migrated line as
    # 'ordered': the stage a writer declares is kept as the fact it is, not recomputed away
    _draft(shop, "STG-3", "1000")
    shop.db.execute(text("update request_line set status = 'sourcing' where request_no = 'STG-3'"))
    shop.db.commit()

    assert (
        shop.db.execute(text("select status from request_line where request_no = 'STG-3'")).scalar_one() == "sourcing"
    )
    assert (
        shop.db.execute(text("select state_declared from request_line where request_no = 'STG-3'")).scalar_one()
        == "sourcing"
    )


def test_a_line_that_arrived_ordered_from_another_system_stays_ordered(
    shop: Shop,
) -> None:
    # the cut-over import writes historical lines as 'ordered' with no order row behind them: the word is kept
    no = _approved(shop, "STG-4")
    shop.db.execute(
        text("update request_line set status = 'ordered' where request_no = :n"),
        {"n": no},
    )
    shop.db.commit()

    assert _stage(shop, no)[0] == "ordered"


def test_asking_for_the_stage_again_reads_it_from_the_facts(shop: Shop) -> None:
    # a writer can put a stage on a line, but it cannot leave one behind that the facts contradict: asking for
    # 'open' drops the declared word and the derivation takes over
    no = _approved(shop, "STG-5")
    shop.db.execute(
        text("update request_line set status = 'ordered' where request_no = :n"),
        {"n": no},
    )
    shop.db.execute(text("update request_line set status = 'open' where request_no = :n"), {"n": no})
    shop.db.commit()

    assert _stage(shop, no) == ("open", "approved")


# ---- the legal entity and the files that come with it ----------------------------------------


def test_a_request_names_the_company_s_legal_entity(shop: Shop) -> None:
    no = _draft(shop, "ENT-1")

    entity = shop.db.execute(text("select legal_entity_code from request where no = :n"), {"n": no}).scalar_one()

    assert entity is not None and entity == shop.db.execute(text("select code from legal_entity")).scalar_one()


def test_a_file_can_be_attached_to_a_request_and_is_listed_with_it(shop: Shop) -> None:
    no = _draft(shop, "ENT-2")
    uploaded = files.save_file(
        shop.db,
        shop.slug,
        b"the drawing the supplier must follow",
        filename="bearing drawing.pdf",
        content_type="application/pdf",
        doc_type="attachment",
        uploaded_by=None,
        commit=True,
    )

    structure.attach(shop.db, no, uploaded.id, sod.user(shop.keeper))

    assert [f["filename"] for f in structure.attachments(shop.db, no)] == ["bearing drawing.pdf"]
    assert shop.db.execute(
        text("select linked_type, linked_id from document where id = :i"),
        {"i": uploaded.id},
    ).one() == ("request", no)
    assert (
        shop.db.execute(
            text("select count(*) from audit_event where action = 'request.attach' and entity_id = :n"),
            {"n": no},
        ).scalar_one()
        == 1
    )


def test_a_file_that_belongs_to_something_else_is_not_taken(shop: Shop) -> None:
    no = _draft(shop, "ENT-3")
    uploaded = files.save_file(
        shop.db,
        shop.slug,
        b"an invoice scan",
        filename="scan.pdf",
        content_type="application/pdf",
        doc_type="invoice_document",
        uploaded_by=None,
        linked_type="invoice",
        linked_id="INV-1",
        commit=True,
    )

    with pytest.raises(structure.StructureError, match="already belongs to invoice"):
        structure.attach(shop.db, no, uploaded.id)


def test_the_dates_in_a_change_are_read_the_indian_way(shop: Shop) -> None:
    # the sentence an approver reads names the day and month, not the database's 2026-12-01
    no = _draft(shop, "ENT-4")
    _submit(shop, no)
    shop.db.execute(
        text("update request_line set need_by = '2026-11-20' where request_no = :n"),
        {"n": no},
    )
    shop.db.commit()

    (change,) = versions.stale_for(shop.db, no, 1)

    assert change == "line 1's need-by date moved from 01 Dec 2026 to 20 Nov 2026"
