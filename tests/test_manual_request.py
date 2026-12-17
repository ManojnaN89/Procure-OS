"""A person's manual request (WP5): the form and the plain-words intake make the same material request for what the store
can supply, and a purchase request for what it cannot; the cost centre and account are derived from the masters (or chosen)
and reach the purchase request the store check raises; files attached to the request are kept on it.

Worked on the main demo company, Apex Pumps, where Production (PRD) has two cost centres at the Chakan plant.
"""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from stock_check_support import confirm_all
from test_intake_agent import gateway, reading
from test_material_requests import Apex, _orders, apex, company  # noqa: F401 - fixtures

from p2p.agents import intake
from p2p.approvals import workflow
from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.platform import audit, demo, routing, tenants, users
from p2p.platform.sod import user
from p2p.platform.tokens import create_access_token
from p2p.receiving.stock import post_count
from p2p.requests import demand, demand_sources, material, stock_check

client = TestClient(app)
D = Decimal
PLANT = "PLT-CKN"
NEED = date(2026, 12, 20)


# Operations is requester and storekeeper in the four-role demo, and nobody confirms the check on their own request
# (segregation of duties): the Manager, who also holds material.manage, confirms the checks of a manual request.


def _material_requests(apex: Apex) -> list[dict[str, object]]:
    return [
        dict(r)
        for r in apex.db.execute(
            text(
                "select no, source_kind, requested_by, department_code, location_code, need_by, priority, reason, "
                "cost_centre_code, gl_code from material_request order by no"
            )
        ).mappings()
    ]


def _asked(apex: Apex, mr_no: str) -> dict[str, object]:
    return dict(
        apex.db.execute(
            text(
                "select l.item_code, l.need_qty, l.uom, r.requirement_kind, r.source_kind, r.demand_key "
                "from material_request_line l join material_requirement r on r.id = l.requirement_id where l.mr_no = :n"
            ),
            {"n": mr_no},
        )
        .mappings()
        .one()
    )


def _bought(apex: Apex) -> list[dict[str, object]]:
    """The purchase request lines the store check raised for a manual request, with where they are charged."""
    return [
        dict(r)
        for r in apex.db.execute(
            text(
                "select l.item_code, l.qty, l.cost_centre_code, l.gl_code, r.no as request_no, r.status "
                "from request_line l join request r on r.no = l.request_no order by l.item_code"
            )
        ).mappings()
    ]


def test_a_mixed_request_makes_one_material_request_and_one_purchase_request(apex: Apex) -> None:
    made = intake.create_from_form(
        apex.db,
        apex.uid("production"),
        [("RM-01", D(5)), ("SV-01", D(1))],
        NEED,
        PLANT,
        "Calibration after the overhaul",
        today=business_today(),
    )

    assert made.status == "drafted" and len(made.material_request_nos) == 1 and len(made.request_nos) == 1
    (mr,) = made.material_request_nos
    (no,) = made.request_nos
    assert _asked(apex, mr)["item_code"] == "RM-01"  # the store is asked for the good
    (line,) = apex.db.execute(
        text("select item_code, free_text, qty from request_line where request_no = :n"), {"n": no}
    ).all()
    assert (line.item_code, line.free_text, line.qty) == ("SV-01", None, D(1))  # the service is bought
    assert "material request" in made.message and no in made.message


def test_the_form_and_the_plain_words_intake_make_the_same_material_request(apex: Apex) -> None:
    typed = intake.create_from_form(
        apex.db, apex.uid("production"), [("RM-06", D(12))], NEED, PLANT, "spares", today=business_today()
    )
    gw, _ = gateway(reading([("RM-06", 12)], need_by=NEED.isoformat()))
    said = intake.handle(apex.db, apex.slug, apex.uid("production"), f"need 12 RM-06 by 20 Dec 2026 at {PLANT}", gw)

    assert said.status == "drafted" and len(said.material_request_nos) == 1
    heads = _material_requests(apex)
    assert len(heads) == 2
    same = ("source_kind", "requested_by", "department_code", "location_code", "need_by")
    assert {tuple(h[k] for k in same) for h in heads} == {("manual", "U01", "PRD", PLANT, NEED)}
    assert {_asked(apex, str(h["no"]))["item_code"] for h in heads} == {"RM-06"}
    assert len(typed.material_request_nos) == len(said.material_request_nos) == 1


def test_my_material_requests_show_only_owned_manual_needs_in_entered_units(apex: Apex) -> None:
    actor = user(apex.uid("production"))
    today = business_today()

    def make(*lines: demand_sources.ManualLine) -> str:
        return demand_sources.manual(
            apex.db, actor, person_code="U01", department_code="PRD", location_code=PLANT, need_by=NEED,
            lines=list(lines), source="Requester history test", today=today,
        ).no  # fmt: skip

    bearing = demand_sources.ManualLine("RM-06", D("1"), "NOS", D("1"))
    first = make(demand_sources.ManualLine("PK-01", D("2.5"), "BOX", D("25")), bearing)
    newest = make(bearing)
    legacy = make(bearing)
    apex.db.execute(text("update material_request set requested_by = null where no = :n"), {"n": legacy})
    apex.db.commit()
    material.cancel(apex.db, apex.uid("store"), first, "No longer needed", tenant=apex.slug)
    apex.db.execute(
        text(
            "insert into stock_check (no, mr_no, as_of, status, created_at) values "
            "('SC-TEST-1', :n, :d, 'confirmed', '2026-11-26 00:00Z'), "
            "('SC-TEST-2', :n, :d, 'superseded', '2026-11-25 00:00Z')"
        ),
        {"n": first, "d": today},
    )
    apex.db.commit()

    url = "/api/material-requests/mine"
    owner = client.get(url, headers=apex.headers("production", "Requester"))
    assert owner.status_code == 200
    bearing_line = {"line_no": 1, "item_code": "RM-06", "item_name": "Ball bearing 6204", "qty": "1", "uom": "NOS"}
    assert owner.json() == {
        "requests": [
            {"no": newest, "status": "open", "store_check_status": None, "lines": [bearing_line]},
            {
                "no": first,
                "status": "cancelled",
                "store_check_status": "superseded",
                "lines": [
                    {"line_no": 1, "item_code": "PK-01", "item_name": "Export carton", "qty": "2.5", "uom": "BOX"},
                    {**bearing_line, "line_no": 2},
                ],
            },
        ],
    }
    other_email = "other-requester@apexpumps.example"
    other_id = users.create_user(apex.slug, other_email, demo.DEV_PASSWORD, "Other requester", "Requester")
    apex.db.execute(
        text("insert into org_user (code, name, email, active) values ('OTHER', 'Other requester', :e, true)"),
        {"e": other_email},
    )
    apex.db.commit()
    other_headers = {"Authorization": f"Bearer {create_access_token(other_id, apex.slug, 'Requester')}"}
    other = client.get(url, params={"requested_by": "U01"}, headers=other_headers)
    assert other.status_code == 200 and other.json() == {"requests": []}
    assert client.get(url, headers=apex.headers("quality", "Quality")).status_code == 403

    slug = "mine" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        email = f"{slug}@purchasing.example"
        requester = users.create_user(slug, email, demo.DEV_PASSWORD, "Other requester", "Requester")
        headers = {"Authorization": f"Bearer {create_access_token(requester, slug, 'Requester')}"}
        unmapped = client.get(url, headers=headers)
        assert unmapped.status_code == 200 and unmapped.json() == {"requests": []}
        with Session(routing.engine_for(slug)) as db:
            db.execute(
                text("insert into org_user (code, name, email, active) values ('U01', 'Other requester', :e, true)"),
                {"e": email},
            )
            db.commit()
        cross_tenant = client.get(url, headers=headers)
        assert cross_tenant.status_code == 200 and cross_tenant.json() == {"requests": []}
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def test_the_cost_centre_and_account_reach_the_purchase_request(apex: Apex) -> None:
    made = intake.create_from_form(
        apex.db, apex.uid("production"), [("RM-01", D(5))], NEED, PLANT, "castings", today=business_today()
    )

    # the department's own cost centre at the plant, and the item's account, are on the material request
    (head,) = _material_requests(apex)
    assert (head["cost_centre_code"], head["gl_code"]) == ("CC-PRD", None)
    confirm_all(apex.db, user(apex.uid("director")), tenant=apex.slug)
    (line,) = _bought(apex)
    assert (line["item_code"], line["cost_centre_code"], line["gl_code"]) == ("RM-01", "CC-PRD", "1410")
    assert made.material_request_nos == [head["no"]]


@pytest.mark.parametrize(("setting", "expected"), [("true", "approved"), ("false", "draft")])
def test_manual_shortfall_follows_store_check_submit_and_notifies_the_requester(
    apex: Apex, setting: str, expected: str
) -> None:
    today = business_today()
    requester, store = apex.uid("production"), apex.uid("store")
    for key, value in (("store_check_submit", setting), (material.AUTO_SUBMIT_STOCK_CHECK_REQUESTS, "false")):
        apex.db.execute(
            text(
                "insert into org_setting (key, value) values (:key, :value) on conflict (key) do update set value = :value"
            ),
            {"key": key, "value": value},
        )
    apex.db.commit()
    post_count(apex.db, store, "RM-07", PLANT, D(0), "No seals on the shelf")
    made = intake.create_from_form(
        apex.db, requester, [("RM-07", D(20))], today + timedelta(days=7), PLANT, "Seals for repairs", today=today
    )
    (mr,) = made.material_request_nos
    assert _bought(apex) == []

    confirm_all(apex.db, user(apex.uid("director")), tenant=apex.slug)

    (bought,) = _bought(apex)
    no = bought["request_no"]
    assert bought["status"] == expected
    title = apex.db.scalar(
        text("select title from notification where user_id = :uid and kind = 'stock_check_request' and link = :link"),
        {"uid": requester, "link": f"#/requisitions/{no}"},
    )
    assert title and no in title
    owner = apex.headers("production", "Requester")
    (need,) = client.get("/api/material-requests/mine?worklist=true", headers=owner).json()["requests"]
    (linked,) = need["purchases"]
    assert need["no"] == mr and (linked["id"], linked["status"], linked["can_open"]) == (no, expected, True)


def test_a_manual_stock_check_leaves_confirmed_production_reservations_alone(apex: Apex) -> None:
    today = business_today()
    need = today + timedelta(days=7)
    store = apex.uid("store")
    apex.db.execute(
        text("update item_location set safety_stock = 0 where item_code = 'RM-07' and location_code = :l"), {"l": PLANT}
    )
    apex.db.commit()
    post_count(apex.db, store, "RM-07", PLANT, D(50), "Usable seals")
    _orders(apex, {"PROD-STOCK": (need.isoformat(), [("RM-07", "20")])})
    material.store_check(apex.db, user(store), tenant=apex.slug)
    confirm_all(apex.db, user(store), tenant=apex.slug)

    made = intake.create_from_form(
        apex.db, apex.uid("production"), [("RM-07", D(40))], need, PLANT, "Seals for repairs", today=today
    )
    (mr,) = made.material_request_nos
    (check,) = stock_check.pending(apex.db, mr_no=mr)
    (line,) = check["lines"]

    assert line["basis"] != "net"
    assert [D(line[key]) for key in ("usable", "free", "from_stock", "uncovered")] == [D(50), D(30), D(30), D(10)]


def test_the_requester_can_open_and_track_a_purchase_automatically_approved_for_their_material_need(apex: Apex) -> None:
    today = business_today()
    requester = apex.uid("production")
    store = apex.uid("store")
    post_count(apex.db, store, "RM-07", PLANT, D(0), "No seals on the shelf")
    made = intake.create_from_form(
        apex.db, requester, [("RM-07", D(20))], today + timedelta(days=7), PLANT, "Seals for repairs", today=today
    )
    (mr,) = made.material_request_nos
    confirm_all(apex.db, user(apex.uid("director")))
    (bought,) = _bought(apex)
    no = str(bought["request_no"])
    assert workflow.submit(apex.db, apex.slug, no, audit.SYSTEM, today=today).status == "approved"

    owner = apex.headers("production", "Requester")
    worklist = client.get("/api/requisitions?mine=true", headers=owner)
    assert worklist.status_code == 200
    (purchase,) = worklist.json()
    assert (purchase["id"], purchase["status"], purchase["stage"]) == (no, "approved", "sourcing")
    assert "Mechanical seal" in purchase["title"]
    assert purchase["personal_shortfall"] is True

    material_worklist = client.get("/api/material-requests/mine?worklist=true", headers=owner)
    (need,) = material_worklist.json()["requests"]
    assert need["no"] == mr
    (linked,) = need["purchases"]
    assert (linked["id"], linked["status"], linked["can_open"]) == (no, "approved", True)

    material_detail = client.get(f"/api/material-requests/mine/{mr}", headers=owner)
    assert material_detail.status_code == 200
    assert material_detail.json()["amount"] == need["amount"]
    (line,) = material_detail.json()["lines"]
    assert (line["entered_qty"], line["reserved_qty"], line["buy_qty"]) == ("20", "0", "20")
    assert line["stock"]["on_hand"] == "0"
    assert line["price_bases"]
    purchase_detail = client.get(f"/api/requisitions/{no}", headers=owner)
    assert purchase_detail.status_code == 200 and purchase_detail.json()["approved_by"] == "policy"
    track = client.get("/api/track", params={"no": no}, headers=owner)
    assert track.status_code == 200

    other_email = "material-worklist-requester@apexpumps.example"
    other_id = users.create_user(apex.slug, other_email, demo.DEV_PASSWORD, "Other requester", "Requester")
    apex.db.execute(
        text("insert into org_user (code, name, email, active) values ('WORKLIST-OTHER', 'Other requester', :e, true)"),
        {"e": other_email},
    )
    apex.db.commit()
    other = {"Authorization": f"Bearer {create_access_token(other_id, apex.slug, 'Requester')}"}
    assert client.get("/api/requisitions?mine=true", headers=other).json() == []
    assert client.get(f"/api/material-requests/mine/{mr}", headers=other).status_code == 404
    assert client.get("/api/track", params={"no": no}, headers=other).status_code == 404


@pytest.mark.parametrize("submitter", ["production", "buyer"])
def test_the_request_owner_or_a_role_with_the_submit_grant_can_submit_a_stock_shortfall(
    apex: Apex, submitter: str
) -> None:
    today = business_today()
    store = apex.uid("store")
    post_count(apex.db, store, "RM-07", PLANT, D(0), "No seals on the shelf")
    intake.create_from_form(
        apex.db,
        apex.uid("production"),
        [("RM-07", D(20))],
        today + timedelta(days=7),
        PLANT,
        "Seals for repairs",
        today=today,
    )
    confirm_all(apex.db, user(apex.uid("director")))
    (bought,) = _bought(apex)
    path = f"/api/requisitions/{bought['request_no']}"
    apex.db.execute(text("delete from role_permission where role = 'Requester' and action = 'request.submit'"))
    apex.db.commit()
    try:
        stranger = users.create_user(
            apex.slug,
            f"stranger-{uuid.uuid4().hex}@apexpumps.example",
            demo.DEV_PASSWORD,
            "Other requester",
            "Requester",
        )
        other = {"Authorization": f"Bearer {create_access_token(stranger, apex.slug, 'Requester')}"}
        refused = client.post(f"{path}/submit", headers=other)
        assert refused.status_code == 403 and refused.json()["permission"] == "request.submit"

        headers = apex.headers(submitter, "Requester" if submitter == "production" else "Buyer")
        detail = client.get(path, headers=headers)
        assert detail.status_code == 200 and detail.json()["approval"]["can_submit"] is True
        submitted = client.post(f"{path}/submit", headers=headers, json={"override_reason": "Separate repair"})
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["status"] == "approved"
    finally:
        apex.db.execute(
            text(
                "insert into role_permission (role, action) values ('Requester', 'request.submit') on conflict do nothing"
            )
        )
        apex.db.commit()


def test_a_chosen_cost_centre_overrides_the_derived_one_and_a_wrong_one_is_refused(apex: Apex) -> None:
    with pytest.raises(intake.FormError, match="no active cost centre"):
        intake.create_from_form(
            apex.db, apex.uid("production"), [("RM-01", D(5))], NEED, PLANT, None,
            today=business_today(), cost_centre="CC-NOPE",
        )  # fmt: skip
    made = intake.create_from_form(
        apex.db, apex.uid("production"), [("RM-01", D(5))], NEED, PLANT, None,
        today=business_today(), cost_centre="CC-MNT",
    )  # fmt: skip

    (head,) = _material_requests(apex)
    assert head["cost_centre_code"] == "CC-MNT"
    confirm_all(apex.db, user(apex.uid("director")), tenant=apex.slug)
    (line,) = _bought(apex)
    assert line["cost_centre_code"] == "CC-MNT" and made.material_request_nos


def test_a_department_with_several_cost_centres_is_asked_which_one(apex: Apex) -> None:
    # PRD has its own cost centre (CC-PRD) at the plant: with it gone, the two that remain are nobody's own
    apex.db.execute(text("update cost_centre set active = false where code = 'CC-PRD'"))
    apex.db.execute(
        text(
            "insert into cost_centre (code, name, department_code, location_code, active) values "
            "('CC-PLANT', 'Plant overheads', 'PRD', :l, true), ('CC-TOOL', 'Tool room', 'PRD', :l, true)"
        ),
        {"l": PLANT},
    )
    apex.db.commit()
    try:
        gw, _ = gateway(reading([("RM-01", 3)], need_by="2026-12-20"), reading([("RM-01", 3)], need_by="2026-12-20"))

        asked = intake.handle(apex.db, apex.slug, apex.uid("production"), f"need 3 RM-01 by 20 Dec 2026 at {PLANT}", gw)
        assert (asked.status, asked.asked) == ("question", "cost_centre"), asked.message
        assert "CC-PLANT" in asked.message and "CC-TOOL" in asked.message and _material_requests(apex) == []
        done = intake.handle(apex.db, apex.slug, apex.uid("production"), "the tool room one", gw)

        assert done.status == "drafted"
        (head,) = _material_requests(apex)
        assert head["cost_centre_code"] == "CC-TOOL" and head["department_code"] == "PRD"
    finally:  # the company's own cost centres come back for the tests after this one
        apex.db.rollback()
        apex.db.execute(text("delete from cost_centre where code in ('CC-PLANT', 'CC-TOOL')"))
        apex.db.execute(text("update cost_centre set active = true where code = 'CC-PRD'"))
        apex.db.commit()


def test_a_date_written_as_words_is_asked_to_be_made_firm(apex: Apex) -> None:
    gw, _ = gateway(reading([("RM-01", 2)], need_by="2026-12-14"), reading([("RM-01", 2)], need_by="2026-12-20"))

    asked = intake.handle(apex.db, apex.slug, apex.uid("production"), f"need 2 RM-01 next week at {PLANT}", gw)
    assert (asked.status, asked.asked) == ("question", "firm_date")
    assert "next week" in asked.message and _material_requests(apex) == []
    done = intake.handle(apex.db, apex.slug, apex.uid("production"), "by 20 Dec 2026", gw)

    assert done.status == "drafted"
    (head,) = _material_requests(apex)
    assert head["need_by"] == date(2026, 12, 20)


def test_a_service_request_records_its_need_as_raised_and_asks_nothing_of_the_store(apex: Apex) -> None:
    made = intake.create_from_form(
        apex.db, apex.uid("production"), [("SV-01", D(2))], NEED, PLANT, "calibration after the overhaul",
        today=business_today(),
    )  # fmt: skip

    # the service is bought now, and its need is in the one demand table, raised: the store will never meet it
    assert made.request_nos and made.material_request_nos == []
    (no,) = made.request_nos
    (need,) = demand.requirement_links(apex.db, source_kind="manual")
    assert (need.requirement_kind, need.status, need.item_code) == ("service", "raised", "SV-01")
    assert (need.source_doc_no, str(need.need_by), need.location_code) == (no, NEED.isoformat(), PLANT)
    assert D(need.qty) == D(2) and D(need.base_qty) == D(2)
    key = apex.db.execute(
        text("select demand_key from material_requirement where id = :i"), {"i": need.id}
    ).scalar_one()
    assert key == f"manual:{no}:SV-01"
    # nothing of it is on a material request, and the reader the store works from does not offer it
    assert apex.db.execute(text("select count(*) from material_request")).scalar_one() == 0
    assert demand.open_requirements(apex.db) == []


def test_a_service_named_in_plain_words_records_the_same_raised_need(apex: Apex) -> None:
    gw, _ = gateway(reading([("Test bench calibration", 2)], need_by=NEED.isoformat()))

    made = intake.handle(
        apex.db, apex.slug, apex.uid("production"), f"need 2 test bench calibration by 20 Dec 2026 at {PLANT}", gw
    )

    assert made.status == "drafted" and made.request_nos and made.material_request_nos == [], made.message
    (need,) = demand.requirement_links(apex.db, source_kind="manual")
    assert (need.requirement_kind, need.status, need.item_code, need.source_doc_no) == (
        "service", "raised", "SV-01", made.request_nos[0],
    )  # fmt: skip
    assert D(need.qty) == D(2)


def test_a_mixed_request_records_a_stock_need_and_the_raised_needs_beside_it(apex: Apex) -> None:
    # a bought item the store does not keep (a pump made in-house is refused: Planning asks for it)
    apex.db.execute(text("update item set stocked = false where code = 'SP-03'"))
    apex.db.commit()
    made = intake.create_from_form(
        apex.db,
        apex.uid("production"),
        [("RM-01", D(5)), ("SV-01", D(1)), ("SP-03", D(1))],
        NEED,
        PLANT,
        "eval: the overhaul",
        today=business_today(),
    )

    # one material request for what the store can supply, purchase requests for the rest
    assert len(made.material_request_nos) == 1 and len(made.request_nos) == 2
    kinds = {(need.requirement_kind, need.item_code) for need in demand.requirement_links(apex.db)}
    assert kinds == {("stock", "RM-01"), ("service", "SV-01"), ("non_stock", "SP-03")}
    # only the stock need reaches the store's own reader; the two bought ones are raised and never covered
    assert {need.item_code for need in demand.open_requirements(apex.db)} == {"RM-01"}
    asked = {str(r[0]) for r in apex.db.execute(text("select item_code from material_request_line"))}
    assert asked == {"RM-01"}
    # the stock need's key names the material request, the other two name the purchase request that bought them
    keys = {
        need.item_code: apex.db.execute(
            text("select demand_key from material_requirement where id = :i"), {"i": need.id}
        ).scalar_one()
        for need in demand.requirement_links(apex.db)
    }  # fmt: skip
    assert keys["RM-01"] == f"manual:{made.material_request_nos[0]}:RM-01"
    assert sorted(keys) == ["RM-01", "SP-03", "SV-01"]
    assert len(set(keys.values())) == 3


def test_a_file_uploaded_with_the_request_is_kept_on_what_the_store_was_asked(apex: Apex) -> None:
    headers = apex.headers("production", "Requester")
    drawn = client.post(
        "/api/files",
        files={"file": ("drawing.pdf", b"%PDF-1.4 a drawing", "application/pdf")},
        headers=headers,
    )
    assert drawn.status_code == 201
    file_id = drawn.json()["id"]

    saved = client.post(
        "/api/requisitions",
        json={
            "lines": [{"item_code": "RM-01", "qty": "5"}],
            "need_by": NEED.isoformat(),
            "location": PLANT,
            "attachment_ids": [file_id],
        },
        headers=headers,
    )

    assert saved.status_code == 200 and saved.json()["material_request_nos"]
    (mr,) = saved.json()["material_request_nos"]
    apex.db.rollback()
    assert apex.db.execute(text("select linked_type, linked_id from document where id = :i"), {"i": file_id}).one() == (
        "material_request",
        mr,
    )
    # a file already on another document may not be attached to a second one
    again = client.post(
        "/api/requisitions",
        json={
            "lines": [{"item_code": "RM-01", "qty": "1"}],
            "need_by": NEED.isoformat(),
            "location": PLANT,
            "attachment_ids": [file_id],
        },
        headers=headers,
    )
    assert again.status_code == 422 and "not one of your files" in again.json()["detail"]


def test_a_manual_request_is_submitted_at_once_when_autopilot_is_on(apex: Apex) -> None:
    # given Autopilot on (it plans ERP demand, not a person's typed request), when a person asks for material,
    # then it is submitted at once (need check, stock set aside, shortfall bought), not left waiting for nobody
    apex.db.execute(
        text("update autopilot_policy_version set enabled = true, trial_mode = false, request_mode = 'local'")
    )
    apex.db.commit()
    today = business_today()
    made = intake.create_from_form(
        apex.db,
        apex.uid("production"),
        [("RM-07", D(2))],
        today + timedelta(days=7),
        PLANT,
        "Seals",
        today=today,
        tenant=apex.slug,
    )
    (mr,) = made.material_request_nos

    status = apex.db.scalar(
        text("select status from autopilot_demand_line where source_ref = :n and source_kind = 'manual'"), {"n": mr}
    )
    assert status in ("submitted", "held")
