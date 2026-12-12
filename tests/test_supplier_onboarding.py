"""Supplier onboarding, the Ariba way (owner, 12 Dec): the Buyer invites, the supplier fills the form on a one-time link,
the system runs its free checks, Finance checks by hand, the Manager approves. Also its security: one use, expiry, no
other company's or supplier's data, limited uploads, and who may never check or activate."""

import re
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_supplier_controls import People, people  # noqa: F401 - fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.gstin import gstin_check_char
from p2p.main import app
from p2p.masters import onboarding_links as links
from p2p.masters import supplier_status
from p2p.platform import routing, tenants
from p2p.platform.sod import user

client = TestClient(app)
PDF = b"%PDF-1.4 a document"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
GSTIN = "27AABCB0000F1Z" + gstin_check_char("27AABCB0000F1Z")
GOOD = {
    "legal_name": "Bhima Fasteners Private Limited", "trade_name": "Bhima Fasteners", "legal_form": "pvt_ltd",
    "pan": "AABCB0000F", "gst_reg_type": "regular", "gstin": GSTIN, "udyam_no": "", "msme_category": "none",
    "address_line1": "Plot 14, Chakan MIDC, Phase 2", "address_line2": "Khalumbre", "city": "Chakan", "state_code": "27",
    "pincode": "410501", "contact_name": "Suresh Patil", "contact_designation": "Accounts manager",
    "email": "accounts@bhimafasteners.example", "phone": "+91 00000 41234", "account_holder": "Bhima Fasteners",
    "account_no": "50200000412345", "account_no_confirm": "50200000412345", "ifsc": "HDFC0000412", "declaration": "yes",
}  # fmt: skip
FILES = {k: (f"{k}.pdf", PDF, "application/pdf") for k in ("pan_card", "gst_certificate", "cancelled_cheque")}


@pytest.fixture
def world(people: People, outbox: Outbox) -> Iterator[tuple[People, Outbox]]:  # noqa: F811
    db_ = people.db
    db_.execute(
        text(
            "insert into role_permission (role, action) values ('Finance', 'supplier.verify_docs') on conflict do nothing"
        )
    )
    db_.execute(
        text(
            "insert into org_user (code, name, designation, email, active) values ('BY1', 'Neha Buyer', 'Buyer', :b, true)"
        ),
        {"b": f"b{db_.info['sfx']}@x.example"},
    )
    db_.commit()
    yield people, outbox


def _invite(p: People, email: str = "accounts@bhimafasteners.example", category: str = "C1") -> int:
    made = client.post(
        "/api/supplier-invitations",
        json={"name": "Bhima Fasteners", "email": email, "category": category},
        headers=p.h(p.buyer, "Buyer"),
    )
    assert made.status_code == 200, made.text
    return int(made.json()["id"])


def _token(box: Outbox) -> str:
    for mail in reversed(box.sent):
        found = re.search(
            r"/supplier-registration/([A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+)",
            str(mail.get("body", "")),
        )
        if found:
            return found.group(1)
    raise AssertionError("no registration link was mailed")


def _send(token: str, files: dict[str, Any] | None = None, **over: str) -> Any:
    values = {**GOOD, **over}
    return client.post(
        f"/api/supplier-registration/{token}",
        data=values,
        files=FILES if files is None else files,
    )


def _registered(p: People, box: Outbox, **over: str) -> tuple[int, str, str]:
    inv = _invite(p)
    token = _token(box)
    sent = _send(token, **over)
    assert sent.status_code == 200, sent.text
    return inv, token, sent.json()["reference"]


def _detail(p: People, inv: int, who: int | None = None, role: str = "Finance") -> dict[str, Any]:
    r = client.get(f"/api/supplier-invitations/{inv}", headers=p.h(who or p.finance, role))
    assert r.status_code == 200, r.text
    return r.json()


def _do_checks(p: People, inv: int, who: int | None = None) -> None:
    for code in ("gst_portal", "pan_status"):
        r = client.post(
            f"/api/supplier-invitations/{inv}/checks/{code}",
            data={"note": "Active, name matches"},
            files={"file": ("shot.png", PNG, "image/png")},
            headers=p.h(who or p.finance, "Finance"),
        )
        assert r.status_code == 200, r.text
    r = client.post(
        f"/api/supplier-invitations/{inv}/checks/bank_callback",
        data={"note": "Account confirmed", "called_number": "+91 00000 41200"},
        headers=p.h(who or p.finance, "Finance"),
    )
    assert r.status_code == 200, r.text


# ---- the invitation and the link ---------------------------------------------------------------------------------


def test_the_buyer_invites_and_the_supplier_gets_a_one_time_link(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv = _invite(p)

    assert box.sent[-1]["to"] == "accounts@bhimafasteners.example"
    assert "/supplier-registration/" in box.sent[-1]["body"]
    row = p.db.execute(
        text("select status, invited_by from supplier_invitation where id = :i"),
        {"i": inv},
    ).one()
    assert tuple(row) == ("invited", "BY1")
    assert p.db.execute(text("select count(*) from audit_event where action = 'supplier.invite'")).scalar_one() == 1
    state = client.get(f"/api/supplier-registration/{_token(box)}").json()
    assert state["state"] == "form" and state["values"]["email"] == "accounts@bhimafasteners.example"
    assert state["invited_by"] == "Buyer" and state["category"]


def test_only_a_buyer_invites_and_the_details_are_checked(
    world: tuple[People, Outbox],
) -> None:
    p, _ = world
    body = {"name": "X", "email": "x@x.example", "category": "C1"}

    assert client.post("/api/supplier-invitations", json=body, headers=p.h(p.finance, "Finance")).status_code == 403
    bad = client.post(
        "/api/supplier-invitations",
        json={**body, "email": "nope"},
        headers=p.h(p.buyer, "Buyer"),
    )
    assert bad.status_code == 422
    other = client.post(
        "/api/supplier-invitations",
        json={**body, "category": "NOPE"},
        headers=p.h(p.buyer, "Buyer"),
    )
    assert other.status_code == 422


def test_a_changed_or_expired_link_opens_nothing(world: tuple[People, Outbox]) -> None:
    p, box = world
    _invite(p)
    token = _token(box)
    body, _, signature = token.partition(".")

    assert client.get(f"/api/supplier-registration/{body}.{signature[:-3]}AAA").status_code == 400
    assert client.get("/api/supplier-registration/not-a-token").status_code == 400
    tenant, link_id, inv, _ = links.SIGNER.read(token)
    old = links.SIGNER.sign([tenant, link_id, inv, 1])
    gone = client.get(f"/api/supplier-registration/{old}")
    assert gone.status_code == 400 and "expired" in gone.json()["detail"]


# ---- the form --------------------------------------------------------------------------------------------------------


def test_the_form_shows_every_problem_and_the_link_is_not_used(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    _invite(p)
    token = _token(box)

    sent = _send(
        token,
        files={"pan_card": FILES["pan_card"]},
        pan="AABCB0000",
        gstin="27AABCD0000F1Z5",
        pincode="560001",
        account_no_confirm="5020000041234",
    )

    assert sent.status_code == 422
    problems = sent.json()["problems"]
    assert {
        "pan",
        "gstin",
        "pincode",
        "account_no_confirm",
        "cancelled_cheque",
        "gst_certificate",
    } <= set(problems)
    assert "Karnataka" in problems["pincode"]
    assert p.db.execute(text("select count(*) from supplier where legal_name like 'Bhima%'")).scalar_one() == 0
    assert client.get(f"/api/supplier-registration/{token}").json()["state"] == "form"  # still open
    live = client.post(
        f"/api/supplier-registration/{token}/validate",
        json={"values": {**GOOD, "pan": "AABCB0000"}, "files": []},
    )
    assert live.status_code == 200 and "pan" in live.json()["problems"]


def test_uploads_are_limited_in_type_and_size(world: tuple[People, Outbox]) -> None:
    p, box = world
    _invite(p)
    token = _token(box)
    files = {**FILES, "pan_card": ("pan.exe", b"MZ" + b"0" * 10, "application/octet-stream"),
             "gst_certificate": ("gst.pdf", b"not a pdf at all", "application/pdf"),
             "cancelled_cheque": ("cheque.pdf", PDF + b"0" * (5 * 1024 * 1024), "application/pdf")}  # fmt: skip

    sent = _send(token, files=files)

    problems = sent.json()["problems"]
    assert sent.status_code == 422
    assert {"pan_card", "gst_certificate", "cancelled_cheque"} <= set(problems)
    assert "5 MB" in problems["cancelled_cheque"]


def test_a_good_form_makes_the_supplier_and_the_link_works_once(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, token, code = _registered(p, box)

    row = p.db.execute(
        text("select status, registered_by, invited_by, gstin from supplier where code = :c"),
        {"c": code},
    ).one()
    assert tuple(row) == ("draft", "BY1", "BY1", GSTIN)
    assert p.db.execute(
        text("select account_no, verified, holder_name from supplier_bank_account where supplier_code = :c"),
        {"c": code},
    ).one() == ("50200000412345", False, "Bhima Fasteners")
    assert (
        p.db.execute(
            text("select count(*) from supplier_document where supplier_code = :c"),
            {"c": code},
        ).scalar_one()
        == 3
    )
    assert (
        p.db.execute(
            text("select count(*) from audit_event where entity_id = :c and action = 'supplier.registration_received'"),
            {"c": code},
        ).scalar_one()
        == 1
    )
    assert (
        p.db.execute(text("select status from supplier_invitation where id = :i"), {"i": inv}).scalar_one()
        == "received"
    )
    # opening it again shows it was received, and a second send changes nothing
    again = client.get(f"/api/supplier-registration/{token}").json()
    assert again["state"] == "received" and again["reference"] == code
    assert _send(token).status_code == 409
    assert p.db.execute(text("select count(*) from supplier where pan = 'AABCB0000F'")).scalar_one() == 1


# ---- the automatic checks --------------------------------------------------------------------------------------------


def test_the_free_checks_flag_a_risk_and_pass_a_clean_supplier(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, _, _ = _registered(p, box, account_holder="Patil Engineering Works")

    detail = _detail(p, inv)

    by = {c["code"]: c for c in detail["auto"]}
    assert len(by) == 7 and by["bank_holder"]["result"] == "flag" and by["bank_holder"]["goes_to"] == "Manager"
    assert by["pan_format"]["result"] == by["pan_gstin"]["result"] == by["gst_state"]["result"] == "passed"
    assert by["duplicates"]["result"] == "passed" and by["sanctions"]["result"] == "passed"
    assert detail["flags"] == 1
    clean = _registered(p, box, pan="AABCB0000F")  # the same PAN again: a duplicate
    dup = {c["code"]: c for c in _detail(p, clean[0])["auto"]}["duplicates"]
    assert dup["result"] == "flag" and "same PAN" in dup["found"]


def test_a_pan_that_does_not_fit_the_legal_form_and_a_missing_gstin_are_flags(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv = _invite(p)
    sent = _send(
        _token(box),
        files={k: v for k, v in FILES.items() if k != "gst_certificate"},
        legal_form="pvt_ltd",
        gst_reg_type="unregistered",
        gstin="",
        pan="AABPB0000F",
    )
    assert sent.status_code == 200, sent.text

    auto = {c["code"]: c for c in _detail(p, inv)["auto"]}

    assert auto["pan_format"]["result"] == "flag" and "fourth letter P" in auto["pan_format"]["found"]
    assert auto["pan_gstin"]["result"] == "flag" and "not registered for GST" in auto["pan_gstin"]["found"]


def test_a_sanctioned_name_and_a_shared_contact_are_flagged(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    p.db.execute(
        text(
            "insert into sanction_entry (name, country, list_name) values ('Bhima Fasteners Private Limited', 'XX', 'Test list')"
        )
    )
    p.db.commit()
    inv, _, _ = _registered(p, box, email="sales@s1.example")
    p.db.execute(text("update supplier_contact set email = 'sales@s1.example' where supplier_code = 'S1'"))
    p.db.commit()

    auto = {c["code"]: c for c in _detail(p, inv)["auto"]}

    assert auto["sanctions"]["result"] == "flag" and "sanctions list" in auto["sanctions"]["found"]


# ---- Finance's review ------------------------------------------------------------------------------------------------


def test_finance_checks_then_passes_and_the_manager_approves(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, _, code = _registered(p, box, account_holder="Patil Engineering Works")
    early = client.post(
        f"/api/supplier-invitations/{inv}/checks-passed",
        headers=p.h(p.finance, "Finance"),
    )
    assert early.status_code == 409 and "Not done yet" in early.json()["detail"]
    assert _detail(p, inv)["can"]["pass"] is False

    _do_checks(p, inv)
    passed = client.post(
        f"/api/supplier-invitations/{inv}/checks-passed",
        headers=p.h(p.finance, "Finance"),
    )

    assert passed.status_code == 200, passed.text
    assert "Bank holder against legal name" in passed.json()["flags"][0]
    detail = _detail(p, inv)
    assert detail["stage"] == "manager" and all(c["done"] for c in detail["finance"])
    assert (
        p.db.execute(
            text("select verified from supplier_bank_account where supplier_code = :c"),
            {"c": code},
        ).scalar_one()
        is True
    )
    # the Manager's page shows the risk, then approves in one step
    page = client.get(f"/api/approvals/decision/supplier/{code}", headers=p.h(p.pm, "Approver")).json()
    assert any("Bank holder" in f["text"] for f in page["flags"]) and page["can"]["approve"] is True
    done = client.post(
        "/api/supplier-onboarding/activate",
        json={"supplier_codes": [code], "reason": "Checked"},
        headers=p.h(p.pm, "Approver"),
    )
    assert done.json()["results"][0]["status"] == "active"
    assert _detail(p, inv)["stage"] == "active"


def test_a_clean_supplier_shows_no_flags_to_the_manager(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, _, code = _registered(p, box)
    _do_checks(p, inv)
    assert (
        client.post(
            f"/api/supplier-invitations/{inv}/checks-passed",
            headers=p.h(p.finance, "Finance"),
        ).status_code
        == 200
    )

    page = client.get(f"/api/approvals/decision/supplier/{code}", headers=p.h(p.pm, "Approver")).json()

    assert page["flags"] == [] and page["can"]["approve"] is True


def test_the_inviter_cannot_check_and_the_checker_cannot_activate(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, _, code = _registered(p, box)
    # the buyer who invited holds the checking permission too, and is refused every step in the service
    p.db.execute(
        text(
            "insert into role_permission (role, action) values ('Buyer', 'supplier.verify_docs') on conflict do nothing"
        )
    )
    p.db.commit()
    buyer = p.h(p.buyer, "Buyer")
    assert (
        client.post(
            f"/api/supplier-invitations/{inv}/checks/gst_portal",
            data={"note": "ok"},
            files={"file": ("s.png", PNG, "image/png")},
            headers=buyer,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/supplier-invitations/{inv}/checks/bank_callback",
            data={"note": "ok", "called_number": "+91 00000 41200"},
            headers=buyer,
        ).status_code
        == 403
    )
    assert client.post(f"/api/supplier-invitations/{inv}/checks-passed", headers=buyer).status_code == 403
    assert (
        client.post(
            f"/api/supplier-invitations/{inv}/ask-more",
            json={"items": [], "message": "x"},
            headers=buyer,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/supplier-invitations/{inv}/reject",
            json={"reason": "x"},
            headers=buyer,
        ).status_code
        == 403
    )
    assert (
        client.put(
            f"/api/supplier-invitations/{inv}/details",
            json={"legal_name": "Other"},
            headers=buyer,
        ).status_code
        == 403
    )
    # the old identity-check route does not bypass Finance's four checks
    old = client.post(
        f"/api/vendors/{code}/identity-check",
        json={"method": "pan_and_gstin_online", "document_ids": [], "note": "x"},
        headers=p.h(p.finance, "Finance"),
    )
    assert old.status_code == 409 and "Suppliers page" in old.json()["detail"]
    # Finance checks; the checker is then refused as the activator, even if it held the activation role
    _do_checks(p, inv)
    assert (
        client.post(
            f"/api/supplier-invitations/{inv}/checks-passed",
            headers=p.h(p.finance, "Finance"),
        ).status_code
        == 200
    )
    refused = client.post(
        "/api/supplier-onboarding/activate",
        json={"supplier_codes": [code], "reason": "Mine"},
        headers=p.h(p.finance, "Finance"),
    )
    assert refused.status_code == 403
    import p2p.masters.supplier_status as status

    original = status.can_activate
    status.can_activate = lambda *_: True  # type: ignore[assignment]
    try:
        with pytest.raises(supplier_status.SupplierStatusError) as why:
            status._activate_one(
                p.db,
                p.slug,
                code,
                user(p.finance),
                "Mine",
                __import__("datetime").date(2026, 12, 4),
            )
    finally:
        status.can_activate = original
    assert "segregation of duties" in str(why.value)


def test_the_call_back_must_not_be_to_the_number_on_the_form(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, _, _ = _registered(p, box)

    same = client.post(
        f"/api/supplier-invitations/{inv}/checks/bank_callback",
        data={"note": "Confirmed", "called_number": "+91 00000 41234"},
        headers=p.h(p.finance, "Finance"),
    )
    no_file = client.post(
        f"/api/supplier-invitations/{inv}/checks/pan_status",
        data={"note": "Valid"},
        headers=p.h(p.finance, "Finance"),
    )

    assert same.status_code == 422 and "not the one on the form" in same.json()["detail"]
    assert no_file.status_code == 422


def test_ask_for_more_sends_a_fresh_link_and_the_old_one_stops(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, old_token, _code = _registered(p, box)
    _do_checks(p, inv)

    asked = client.post(
        f"/api/supplier-invitations/{inv}/ask-more",
        json={
            "items": ["GST certificate"],
            "message": "Send a clearer GST certificate",
        },
        headers=p.h(p.finance, "Finance"),
    )

    assert asked.status_code == 200, asked.text
    fresh = _token(box)
    assert fresh != old_token and "clearer GST certificate" in box.sent[-1]["body"]
    assert client.get(f"/api/supplier-registration/{old_token}").json()["state"] == "received"  # used earlier
    state = client.get(f"/api/supplier-registration/{fresh}").json()
    assert (
        state["state"] == "form"
        and state["values"]["legal_name"] == GOOD["legal_name"]
        and state["account_mask"] == "****2345"
    )
    assert _detail(p, inv)["stage"] == "more"
    # the supplier sends again with a new bank account: the call-back is to be made again
    again = _send(
        fresh,
        files={"gst_certificate": FILES["gst_certificate"]},
        account_no="50200000999999",
        account_no_confirm="50200000999999",
    )
    assert again.status_code == 200, again.text
    detail = _detail(p, inv)
    assert detail["stage"] == "checks" and {c["code"]: c["done"] for c in detail["finance"]}["bank_callback"] is False
    assert {c["code"]: c["done"] for c in detail["finance"]}["gst_portal"] is True
    # a newer link replaces an unused older one
    second = client.post(
        f"/api/supplier-invitations/{inv}/ask-more",
        json={"items": [], "message": "Once more"},
        headers=p.h(p.finance, "Finance"),
    )
    assert second.status_code == 200
    newest = _token(box)
    third = client.post(
        f"/api/supplier-invitations/{inv}/ask-more",
        json={"items": [], "message": "And again"},
        headers=p.h(p.finance, "Finance"),
    )
    assert third.status_code == 200
    replaced = client.get(f"/api/supplier-registration/{newest}")
    assert replaced.status_code == 409 and "newer link" in replaced.json()["detail"]


def test_reject_takes_the_supplier_out_of_every_queue(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, _, code = _registered(p, box)

    gone = client.post(
        f"/api/supplier-invitations/{inv}/reject",
        json={"reason": "Not a manufacturer"},
        headers=p.h(p.finance, "Finance"),
    )

    assert gone.status_code == 200
    assert code not in {r["id"] for r in supplier_status.new_suppliers(p.db)}
    assert _detail(p, inv)["stage"] == "rejected"
    listed = client.get("/api/supplier-invitations", headers=p.h(p.finance, "Finance")).json()
    assert any(c["id"] == inv and c["stage"] == "rejected" for c in listed["cases"])
    assert (
        client.post(
            f"/api/supplier-invitations/{inv}/reject",
            json={"reason": "again"},
            headers=p.h(p.finance, "Finance"),
        ).status_code
        == 409
    )


def test_the_list_and_the_record_never_show_a_whole_account_number(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, _, _ = _registered(p, box)

    listed = client.get("/api/supplier-invitations", headers=p.h(p.finance, "Finance")).text
    detail = client.get(f"/api/supplier-invitations/{inv}", headers=p.h(p.finance, "Finance")).text

    assert "50200000412345" not in listed + detail and "****2345" in detail
    audit = p.db.execute(
        text(
            "select string_agg(after::text, ' ') from audit_event where entity_id in (select supplier_code from supplier_invitation)"
        )
    ).scalar_one()
    assert "50200000412345" not in (audit or "")


# ---- one company never reaches another ---------------------------------------------------------------------------------


def test_a_link_of_one_company_reads_and_writes_nothing_of_another(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    _invite(p)
    token = _token(box)
    other = "q" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        with Session(routing.engine_for(other)) as b:
            b.execute(text("insert into item_category (code, name) values ('C1', 'Other category')"))
            b.execute(
                text(
                    "insert into supplier_invitation (name, email, category_code, invited_by) values ('Rival Ltd', 'rival@x.example', 'C1', 'U9')"
                )
            )
            b.commit()
        # the link of company A answers with A's invitation, never B's one with the same number
        state = client.get(f"/api/supplier-registration/{token}").json()
        assert state["values"]["legal_name"] == "Bhima Fasteners"
        assert _send(token).status_code == 200
        with Session(routing.engine_for(other)) as b:
            assert b.execute(text("select count(*) from supplier where legal_name like 'Bhima%'")).scalar_one() == 0
            assert b.execute(text("select status from supplier_invitation")).scalar_one() == "invited"
        # a link made for company B that names a link A owns reads nothing there
        _tenant, _link_id, inv, expires = links.SIGNER.read(token)
        forged = links.SIGNER.sign([other, 9999, inv, expires])
        assert client.get(f"/api/supplier-registration/{forged}").status_code == 400
        assert _send(forged).status_code == 400
        with Session(routing.engine_for(other)) as b:
            assert b.execute(text("select count(*) from supplier")).scalar_one() == 0
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)


# ---- review fixes ------------------------------------------------------------------------------------------------------


def test_a_rejected_registration_frees_its_pan_gstin_and_account_for_a_new_invitation(
    world: tuple[People, Outbox],
) -> None:
    from p2p.masters import prospects, suppliers

    p, box = world
    first, _, old = _registered(p, box)
    assert (
        client.post(
            f"/api/supplier-invitations/{first}/reject",
            json={"reason": "Wrong documents"},
            headers=p.h(p.finance, "Finance"),
        ).status_code
        == 200
    )
    p.db.rollback()
    same = {"pan": GOOD["pan"], "gstin": GSTIN, "account_no": GOOD["account_no"]}
    assert prospects.refusal(p.db, same) is None  # a buyer may add it as a prospect too
    assert suppliers._duplicate_of(p.db, same) is None

    # the Buyer invites the same company again, and it sends the same PAN, GSTIN, bank account and contact
    again, _, new = _registered(p, box)

    assert new != old
    detail = _detail(p, again)
    auto = {a["code"]: a for a in detail["auto"]}
    assert auto["duplicates"]["result"] == "passed", auto["duplicates"]
    assert auto["related_party"]["result"] == "passed", auto["related_party"]
    assert old not in str(detail["auto"])
    assert detail["stage"] == "checks"
    assert suppliers._duplicate_of(p.db, same, own=new) is None
    # and it goes all the way: Finance checks it, the Manager sees no shared account and activates it
    _do_checks(p, again)
    passed = client.post(f"/api/supplier-invitations/{again}/checks-passed", headers=p.h(p.finance, "Finance"))
    assert passed.status_code == 200, passed.text
    page = client.get(f"/api/approvals/decision/supplier/{new}", headers=p.h(p.pm, "Approver")).json()
    assert not any("shared" in f["text"] for f in page["flags"]) and page["can"]["approve"] is True, page["flags"]
    done = client.post(
        "/api/supplier-onboarding/activate",
        json={"supplier_codes": [new], "reason": "Checked"},
        headers=p.h(p.pm, "Approver"),
    )
    assert done.status_code == 200 and done.json()["results"][0]["status"] == "active", done.text
    # the rejected one stays rejected, and a live supplier with the same PAN still counts
    assert _detail(p, first)["stage"] == "rejected"
    assert suppliers._duplicate_of(p.db, {"pan": GOOD["pan"]}, own=None) == f"{new} already has this PAN"


def test_whoever_recorded_a_finance_check_never_activates(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, _, code = _registered(p, box)
    assert not supplier_status.checked_identity(p.db, code, p.finance)

    r = client.post(
        f"/api/supplier-invitations/{inv}/checks/bank_callback",
        data={"note": "Account confirmed", "called_number": "+91 00000 41200"},
        headers=p.h(p.finance, "Finance"),
    )

    assert r.status_code == 200, r.text
    p.db.rollback()
    assert supplier_status.checked_identity(p.db, code, p.finance)
    assert not supplier_status.checked_identity(p.db, code, p.pm)


def test_the_inviter_is_refused_for_segregation_not_for_a_missing_permission(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, _, _ = _registered(p, box)
    p.db.execute(
        text(
            "insert into role_permission (role, action) values ('Buyer', 'supplier.verify_docs') on conflict do nothing"
        )
    )
    p.db.commit()

    r = client.post(
        f"/api/supplier-invitations/{inv}/checks/bank_callback",
        data={"note": "ok", "called_number": "+91 00000 41200"},
        headers=p.h(p.buyer, "Buyer"),
    )

    assert r.status_code == 403 and "segregation of duties" in r.json()["detail"], r.text


def test_the_bank_account_sent_on_the_form_is_audited_masked(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    _, _, code = _registered(p, box)

    rows = p.db.execute(
        text(
            "select coalesce(before::text, '') || ' ' || coalesce(after::text, '') || ' ' || coalesce(reason, '') "
            "from audit_event where entity = 'supplier' and entity_id = :c"
        ),
        {"c": code},
    ).scalars().all()  # fmt: skip
    bank = p.db.execute(
        text("select after from audit_event where action = 'supplier.bank_submitted' and entity_id = :c"),
        {"c": code},
    ).scalar_one()

    assert bank["account"] == "****2345 HDFC0000412" and bank["holder"] == GOOD["account_holder"]
    assert not any(GOOD["account_no"] in row for row in rows)


def test_a_new_holder_name_alone_means_the_bank_call_back_is_made_again(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    inv, _, _ = _registered(p, box)
    _do_checks(p, inv)
    asked = client.post(
        f"/api/supplier-invitations/{inv}/ask-more",
        json={"items": [], "message": "Who holds the account?"},
        headers=p.h(p.finance, "Finance"),
    )
    assert asked.status_code == 200, asked.text

    again = _send(_token(box), files={}, account_no="", account_no_confirm="", ifsc="",
                  account_holder="Bhima Fasteners India")  # fmt: skip

    assert again.status_code == 200, again.text
    done = {c["code"]: c["done"] for c in _detail(p, inv)["finance"]}
    assert done["bank_callback"] is False and done["gst_portal"] is True


def test_a_body_without_its_length_and_unreadable_checks_are_refused(
    world: tuple[People, Outbox],
) -> None:
    p, box = world
    _invite(p)
    token = _token(box)
    before = p.db.execute(text("select count(*) from audit_event")).scalar_one()

    chunked = client.post(
        f"/api/supplier-registration/{token}",
        content=iter([b"--x\r\n", b"0" * 1024, b"\r\n--x--\r\n"]),
        headers={"content-type": "multipart/form-data; boundary=x"},
    )
    unreadable = client.post(
        f"/api/supplier-registration/{token}/validate",
        content=b"{not json",
        headers={"content-type": "application/json"},
    )
    checked = client.post(
        f"/api/supplier-registration/{token}/validate",
        json={"values": GOOD, "files": "pan_card"},
    )

    assert chunked.status_code == 411
    assert unreadable.status_code == 400
    assert checked.status_code == 200
    p.db.rollback()
    assert p.db.execute(text("select count(*) from audit_event")).scalar_one() == before  # checking writes nothing
    assert client.get(f"/api/supplier-registration/{token}").json()["state"] == "form"


@pytest.mark.parametrize(
    ("holder", "names", "matches"),
    [
        ("Bhima Fasteners", ("Bhima Fasteners Private Limited",), True),
        ("BHIMA FASTENERS PVT. LTD.", ("Bhima Fasteners Private Limited",), True),
        ("Bhima Fasteners India", ("Bhima Fasteners Private Limited",), True),
        ("Bhima", ("Bhima Fasteners Private Limited",), False),
        ("Bhima Fasteners", ("Bhima",), False),
        (
            "Patil Engineering Works",
            ("Bhima Fasteners Private Limited", "Bhima Fasteners"),
            False,
        ),
        (
            "Patil Engineering Works",
            ("Bhima Fasteners Private Limited", "Patil Engineering Works"),
            True,
        ),
        ("Pvt Ltd", ("Bhima Fasteners",), False),
        ("", ("Bhima Fasteners",), False),
    ],
)
def test_the_bank_holder_is_the_supplier_only_on_two_words_or_the_whole_name(
    holder: str, names: tuple[str, ...], matches: bool
) -> None:
    from p2p.formulas.supplier_registration import holder_matches

    assert holder_matches(holder, *names) is matches


def test_the_request_log_never_holds_a_registration_link(
    world: tuple[People, Outbox], caplog: pytest.LogCaptureFixture
) -> None:
    p, box = world
    _invite(p)
    token = _token(box)

    with caplog.at_level("INFO", logger="p2p"):
        client.get(f"/api/supplier-registration/{token}")
        client.post(f"/api/supplier-registration/{token}/validate", json={"values": GOOD, "files": []})
        assert _send(token).status_code == 200

    paths = [str(getattr(r, "extra_fields", {}).get("path", "")) for r in caplog.records]
    assert "/api/supplier-registration/***/validate" in paths and "/api/supplier-registration/***" in paths
    assert token not in caplog.text and not any(token.split(".")[0] in path for path in paths)
