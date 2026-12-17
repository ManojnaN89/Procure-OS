"""The screens of the first part of the flow, in a real browser: a requester raises, submits, withdraws, cancels and copies a request,
a list is exported as a file, and the store issues stock and corrects it after a count."""

import csv
import re
import uuid
from typing import Any

from playwright.sync_api import Locator, Page, Response, expect
from sqlalchemy import text
from test_main_ui import (
    LAPTOP,
    clear_stock_and_approvals,
    open_app,
    pick_request_item,
    record_rows,
    seed_stock_and_approvals,
    sign_in,
)
from test_web_shell import PASSWORD, URL, Company, browser, company, server  # noqa: F401 - fixtures


def _person(company: Company) -> None:
    """The requester as a person of the company (the request is raised in this name), under the stores head."""
    company.db.execute(
        text(
            "insert into org_user (code, name, designation, department_code, manager_code, location_code, email, active) "
            "values ('U4', 'Requester Person', 'Engineer', 'LOG', 'U3', 'WH-BLR', :e, true)"
        ),
        {"e": company.emails["Requester"]},
    )
    company.db.commit()


def _non_stock(company: Company) -> None:
    """A5 sends a stocked need to Material requests; these screens test a directly bought item's request lifecycle."""
    company.db.execute(text("update item set stocked = false where code = 'A'"))
    company.db.commit()


def _status(page: Page) -> Locator:
    return page.locator(".rec-std-title .rec-std-status")


def _request_action(page: Page, name: str) -> None:
    action = page.get_by_role("button", name=name, exact=True)
    overflow = page.locator(".rec-std-head .suite-overflow")
    if overflow.count() and not action.is_visible():
        overflow.get_by_text("More", exact=True).click()
    action.click()


def _post(page: Page, path: str, button: Locator, *, status: int = 200) -> Response:
    with page.expect_response(
        lambda response: response.url.endswith(path) and response.request.method == "POST"
    ) as sent:
        button.click()
    response = sent.value
    assert response.status == status, response.text()
    return response


def test_a_requester_raises_withdraws_cancels_and_copies_a_request_and_exports_the_list(
    company: Company, browser: Any
) -> None:  # noqa: F811
    seed_stock_and_approvals(
        company, price=100
    )  # 200 x 100 = 20,000: above the automatic band, so the stores head decides
    _non_stock(company)  # A5: a stocked item would be a material request, not this purchase-request lifecycle
    _person(company)
    try:
        page = open_app(browser, LAPTOP)
        sign_in(page, company.emails["Requester"])

        # raise it on the form: saved as a draft
        page.goto(f"{URL}/#/requisitions")
        page.locator('#reqTabs [data-filter-key="waiting"]').click()
        page.get_by_role("link", name="New request").click()
        pick_request_item(page, "A")
        page.get_by_label("Quantity", exact=True).fill("200")
        saved = _post(page, "/api/requisitions", page.locator("#reqSave")).json()
        request_no = saved["id"]
        expect(page.locator("#appContent h1")).to_contain_text("Bearing")
        expect(page.get_by_role("table", name="Items")).to_contain_text("Bearing")
        expect(_status(page)).to_contain_text(re.compile("draft", re.I))
        expect(page.locator("#withdrawBtn")).to_have_count(0)  # nothing to take back from approval yet
        expect(page.locator("#cancelReqBtn")).to_have_count(1)
        expect(page.locator("#copyBtn")).to_have_count(1)
        saved_link = page.locator(f"#toastHost a[href='#/requisitions?highlight={request_no}']")
        expect(saved_link).to_contain_text("Saved")
        saved_link.click()
        for label in ("Drafts", "Waiting for approval", "Approved", "All"):
            expect(page.locator("#reqTabs").get_by_role("button", name=re.compile(rf"^{label}\b"))).to_be_visible()
        expect(page.locator('#reqTabs [data-filter-key="all"]')).to_have_attribute("aria-pressed", "true")
        draft = record_rows(page, "Purchase requisitions").and_(page.locator(f'[data-row-key="{request_no}"]'))
        expect(draft).to_have_attribute("aria-current", "true")
        page.goto(f"{URL}/#/requisitions")
        expect(draft).to_be_visible()
        draft.get_by_role("button", name=re.compile(r"Bearing")).click()  # opens the full page, never a panel
        expect(page).to_have_url(re.compile(rf"#/requisitions/{re.escape(request_no)}$"))
        expect(page.locator("#reqTrail")).to_contain_text("to submit")

        # submit, change your mind, take it back, submit again
        page.locator("#submitBtn").click()
        expect(_status(page)).to_contain_text(re.compile(r"Pending|Submitted|Waiting"))
        expect(page.locator("#withdrawBtn")).to_have_count(1)
        expect(page.locator("#submitBtn")).to_have_count(0)
        _request_action(page, "Withdraw")
        expect(_status(page)).to_contain_text(re.compile("draft", re.I))
        page.locator("#submitBtn").click()
        expect(_status(page)).to_contain_text(re.compile(r"Pending|Submitted|Waiting"))

        # the stores head sees the decision waiting, and sees no way to withdraw or cancel someone else's request
        head = open_app(browser, LAPTOP)
        sign_in(head, company.emails["Approver"])
        head.goto(f"{URL}/#/requisitions")
        record_rows(head, "Purchase requisitions").get_by_role("button", name=re.compile(r"Bearing")).click()
        review = head.locator("#appContent")
        expect(review.get_by_role("button", name="Approve", exact=True)).to_be_visible()
        expect(review.locator("#withdrawBtn")).to_have_count(0)
        expect(review.locator("#cancelReqBtn")).to_have_count(0)

        # cancel it with a reason (asked for, not optional)
        _request_action(page, "Cancel request")
        page.locator("#reasonOk").click()
        expect(page.locator("#actionNote")).to_contain_text("reason")
        page.locator("#reasonText").fill("Needed no more")
        page.locator("#reasonOk").click()
        expect(_status(page)).to_contain_text(re.compile("cancelled", re.I))
        expect(page.locator("#cancelReqBtn")).to_have_count(0)

        # copy it: a new draft with the same lines
        _request_action(page, "Copy request")
        expect(page).to_have_url(re.compile(rf"#/requisitions/(?!{re.escape(request_no)}$)PR-[^/?]+$"))
        copy_no = page.url.rsplit("/", 1)[1]
        expect(page.locator("#appContent h1")).to_contain_text("Bearing")
        expect(page.get_by_role("table", name="Items")).to_contain_text("Bearing")
        expect(_status(page)).to_contain_text(re.compile("draft", re.I))
        expect(page.locator("#appContent")).to_contain_text("Copy of")
        expect(page.get_by_role("table", name="Items", exact=True).get_by_role("cell", name="200 pcs")).to_be_visible()

        # the list can be exported: a file with a name, a header and both requests, as exact text
        page.goto(f"{URL}/#/requisitions")
        expect(draft).to_be_visible()
        with page.expect_download() as download:
            page.locator("[data-export='requests']").click()
        exported = download.value
        assert re.fullmatch(r"requests-\d{4}-\d{2}-\d{2}\.csv", exported.suggested_filename)
        with open(exported.path(), encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            assert (reader.fieldnames or [])[:5] == ["id", "title", "reason", "items", "amount"]
            exported_rows = {row["id"]: row for row in reader}
        assert exported_rows[request_no]["status"] == "cancelled"
        assert exported_rows[copy_no]["status"] == "draft"
        assert exported_rows[copy_no]["amount"] == "20000.00"
        # the one refusal allowed is the cancel without a reason above (the browser reports it twice)
        assert [p for p in page.problems if "409" not in p] == []  # type: ignore[attr-defined]
        assert head.problems == []  # type: ignore[attr-defined]
    finally:
        company.db.rollback()
        clear_stock_and_approvals(company)
        company.db.execute(text("delete from demand_import"))
        company.db.commit()


def test_the_store_issues_stock_and_corrects_it_after_a_count_and_nobody_else_is_offered_it(
    company: Company, browser: Any
) -> None:  # noqa: F811
    seed_stock_and_approvals(company, price=100)  # 5 on hand of item A
    try:
        store = open_app(browser, LAPTOP)
        sign_in(store, company.emails["Store"])
        store.goto(f"{URL}/#/inventory")
        row = record_rows(store, "Stock by place")
        expect(row).to_contain_text("5")

        # issue 2: the books say 3
        stock_item = row.locator('[data-column="item"] button')
        preview = store.locator("#stock-preview")
        stock_item.click()
        preview.get_by_role("button", name="Issue", exact=True).click()
        store.locator("#stockSave").click()  # "Issue to" is a required field (3cc4480): the form is not sent
        expect(store.locator("#stockWhy:invalid")).to_have_count(1)
        expect(store.locator("#stockNote")).to_have_text("")
        store.locator("#stockWhy").fill("Press 3 repair")
        store.locator("#stockSave").click()
        expect(store.locator("#stockNote")).to_contain_text("must be a number")  # no quantity entered
        store.locator("#stockQty").fill("9")
        store.locator("#stockSave").click()
        expect(store.locator("#stockNote")).to_contain_text("only 5 is on the shelf")  # never below zero
        store.locator("#stockQty").fill("2")
        store.locator("#stockSave").click()
        expect(store.locator("#stockAction")).to_contain_text("Stock issued")
        expect(row.locator('[data-column="on_hand"]')).to_have_text("3 pcs")

        # count the shelf: 7 on it, the books are made to say 7 and the reason is kept
        stock_item.click()
        preview.get_by_role("button", name="Count", exact=True).click()
        store.locator("#stockQty").fill("7")
        store.locator("#stockSave").click()  # the reason is a required field: the form is not sent without it
        expect(store.locator("#stockWhy:invalid")).to_have_count(1)
        expect(store.locator("#stockNote")).to_have_text("")
        store.locator("#stockWhy").fill("Found a box behind the rack")
        store.locator("#stockSave").click()
        expect(store.locator("#stockAction")).to_contain_text("Stock count posted")
        expect(row.locator('[data-column="on_hand"]')).to_have_text("7 pcs")
        company.db.rollback()
        # the audit reason says how the difference was judged, then the person's own words
        assert (
            company.db.execute(text("select reason from audit_event where action = 'stock.adjust'"))
            .scalar_one()
            .endswith("Found a box behind the rack")
        )

        # a requester can see the stock but is not offered the buttons
        requester = open_app(browser, LAPTOP)
        sign_in(requester, company.emails["Requester"])
        requester.goto(f"{URL}/#/inventory")
        requester_row = record_rows(requester, "Stock by place")
        expect(requester_row.locator('[data-column="on_hand"]')).to_have_text("7 pcs")
        expect(
            requester_row.get_by_role("button", name=re.compile(r"^Actions for"), include_hidden=True)
        ).to_have_count(0)
        requester_row.locator('[data-column="item"] button').click()
        expect(
            requester.locator("#stock-preview").get_by_role("button", name=re.compile(r"^(Issue|Count)$"))
        ).to_have_count(0)
        # the refusals allowed are the ones provoked above: nothing entered, too much, no reason (reported twice each)
        assert [p for p in store.problems if "409" not in p and "422" not in p] == [] and requester.problems == []  # type: ignore[attr-defined]
    finally:
        company.db.rollback()
        company.db.execute(text("delete from stock_movement"))
        company.db.commit()
        clear_stock_and_approvals(company)


def test_a_planner_can_open_the_upload_with_a_stale_sign_in_profile(company: Company, browser: Any) -> None:
    page = open_app(browser, LAPTOP)
    sign_in(page, company.emails["Planner"])
    # the planning pages are listed flat under their heading (nav.js), so the link is in the menu itself
    page.wait_for_load_state("networkidle")  # the menu is drawn again once the profile is read
    imports = page.get_by_role("navigation", name="Main menu", exact=True).get_by_role(
        "link", name="Demand imports", exact=True
    )
    expect(imports).to_be_visible()
    page.evaluate("Auth.me.permissions = Auth.me.permissions.filter((action) => action !== 'demand.import')")
    imports.click()

    page.get_by_role("tab", name="Load from the ERP", exact=True).click()
    page.locator('#dmBody select[name="kind"]').select_option("production_order")
    page.locator("#dmContinue").click()
    expect(page.locator("#dmFile")).to_be_visible()


def test_the_store_checks_a_production_order_buys_the_shortfall_and_issues_the_rest(
    company: Company, browser: Any, tmp_path: Any
) -> None:  # noqa: F811
    from p2p.platform import users

    seed_stock_and_approvals(company, price=100)  # 5 on hand of item A
    company.emails["Store2"] = f"store2{uuid.uuid4().hex[:5]}@example.com"
    users.create_user(company.slug, company.emails["Store2"], PASSWORD, "Second Storekeeper", "Store")
    # no safety stock here, so all 5 are free to set aside (C4 keeps safety stock back; it has its own tests)
    company.db.execute(text("update item_location set safety_stock = null where item_code = 'A'"))
    company.db.execute(  # a production order needs a product marked Make (the ERP's plan says what the plant makes)
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, pack_size, moq, standard_price, "
            "default_lead_days, active, stocked, make_or_buy) "
            "values ('FG-01', 'Finished pump', 'C1', 'NOS', 'NOS', 1, 1, 100, 3, true, false, 'make')"
        )
    )
    company.db.commit()
    (tmp_path / "production_order.csv").write_text("order_no,product_code,qty,need_by\nMO-1,FG-01,8,2027-03-05\n")
    (tmp_path / "production_order_line.csv").write_text("order_no,item_code,qty\nMO-1,A,8\n")
    (tmp_path / "bad_lines.csv").write_text("order_no,item_code,qty\nMO-9,A,8\n")
    try:
        # the store loads the ERP's files on the screen (step 1); a line for an order it does not know is left out
        store = open_app(browser, LAPTOP)
        sign_in(store, company.emails["Store"])

        def check_file(kind: str, name: str) -> None:
            store.goto(f"{URL}/#/material-requests")
            store.get_by_role("link", name="Load from the ERP", exact=True).click()
            store.locator('#dmBody select[name="kind"]').select_option(kind)
            store.locator("#dmContinue").click()
            store.set_input_files("#dmFile", str(tmp_path / name))
            store.locator("#dmCheck").click()

        for kind, name in (
            ("production_order", "production_order.csv"),
            ("production_order_line", "production_order_line.csv"),
        ):
            check_file(kind, name)
            store.locator("#dmLoad").click()
            expect(store.locator("#dmResult")).to_contain_text("File processed")
        expect(store.locator("#dmResult")).to_contain_text("MR-BLR-")  # its Documents row names the material request
        check_file("production_order_line", "bad_lines.csv")
        expect(store.locator("#dmErr")).to_contain_text("Every row was left out")
        company.db.rollback()
        assert company.db.execute(text("select count(*) from production_order")).scalar_one() == 1

        # A8: the check is only a proposal. Nothing is reserved or bought until the storekeeper confirms it.
        store.goto(f"{URL}/#/material-requests")
        store.locator("#mrCheck").click()
        expect(store.locator("#mrNote")).to_contain_text(
            "Nothing is set aside and nothing is bought until the storekeeper confirms it"
        )
        expect(store.locator("#mrNote")).to_contain_text("1 line short")
        check_link = store.locator("#mrNote a[href^='#/store-check/']")
        expect(check_link).to_have_count(1)
        expect(check_link).to_have_attribute(
            "title", "Stock check"
        )  # the link reads SC-..., its title names the document
        check_no = check_link.locator(".doc-no").inner_text()
        company.db.rollback()
        status, material_no = company.db.execute(
            text("select status, mr_no from stock_check where no = :n"), {"n": check_no}
        ).one()
        assert status == "proposed"
        assert (
            company.db.execute(
                text("select reserved_qty from material_request_line where item_code = 'A'")
            ).scalar_one()
            == 0
        )
        assert company.db.execute(text("select count(*) from request")).scalar_one() == 0
        row = record_rows(store, "Material requests").and_(store.locator(f'[data-row-key="{material_no}"]'))
        expect(row).to_be_visible()
        expect(row.locator('[data-column="short"]')).to_have_attribute(
            "data-value", "1"
        )  # a dash on screen until confirmed

        # A8 segregation of duties: the storekeeper who imported the demand cannot confirm its own check.
        confirmer = open_app(browser, LAPTOP)
        sign_in(confirmer, company.emails["Store2"])
        confirmer.goto(f"{URL}/#/store-check/{check_no}")
        check = confirmer.locator("#scBody")
        confirm = check.get_by_role("button", name="Confirm and set aside", exact=True)
        expect(confirm).to_be_visible()
        expect(check.get_by_role("columnheader", name="Set aside", exact=True)).to_be_visible()
        expect(check.get_by_role("columnheader", name="Short", exact=True)).to_be_visible()
        confirm.click()
        confirm_dialog = confirmer.get_by_role("dialog", name=f"Confirm stock check {check_no}?", exact=True)
        confirmed = _post(
            confirmer,
            f"/api/store-checks/{check_no}/confirm",
            confirm_dialog.get_by_role("button", name="Confirm and set aside", exact=True),
        ).json()
        (request_no,) = confirmed["requests"]
        expect(check.locator(".rec-std-head").get_by_text("Confirmed", exact=True)).to_be_visible()
        expect(check.locator(".rec-std-head").get_by_text(check_no, exact=True)).to_be_visible()
        expect(confirmer.locator("#scNote")).to_contain_text("Stock set aside")
        expect(confirmer.locator("#scNote")).to_contain_text("5 pcs")
        expect(confirmer.locator("#scNote")).to_contain_text("3 pcs")
        draft = confirmed["draft_handoffs"][request_no]
        next_step = f"Waiting for {draft['owner']} to submit" if draft["owner"] else "A requester needs to be assigned"
        expect(confirmer.locator("#scNote")).to_contain_text(next_step)
        toast = confirmer.locator(f"#toastHost a[href='#/requisitions?highlight={request_no}']")
        expect(toast).to_contain_text("Set aside 1 item")
        expect(toast).to_contain_text(next_step)
        draft_link = confirmer.locator("#scNote").get_by_role("link", name=request_no, exact=True)
        expect(draft_link).to_have_attribute("href", f"#/requisitions/{request_no}")
        company.db.rollback()
        assert company.db.execute(text("select status from request where no = :n"), {"n": request_no}).scalar_one() == (
            "draft"
        )

        # A buyer submits the planning draft; the Approver role has no request.submit. Rs 300 then approves itself.
        submitter = open_app(browser, LAPTOP)
        sign_in(submitter, company.emails["Buyer"])
        submitter.goto(f"{URL}/#/requisitions/{request_no}")
        expect(_status(submitter)).to_contain_text(re.compile("draft", re.I))
        expect(submitter.locator("#appContent")).to_contain_text(check_no)
        expect(submitter.get_by_role("table", name="Items", exact=True)).to_contain_text(
            "Estimate"
        )  # the basis is no longer written out
        submitter.locator("#submitBtn").click()
        expect(_status(submitter)).to_contain_text(re.compile("approved", re.I))

        # confirmation sets the 5 on the shelf aside and asks for the 3 missing
        store.goto(f"{URL}/#/material-requests/{material_no}")
        row = store.locator("[data-mr-item]").first
        expect(row.locator("td").nth(2)).to_have_text("5")
        # SHORT is what nothing covers (block 2); the request raised for the 3 covers them
        expect(row.locator("td").nth(4)).to_have_text("—")
        asked_for = row.locator("td").nth(6)
        expect(asked_for).to_contain_text("3 on")
        expect(asked_for.get_by_role("link", name=request_no, exact=True)).to_be_visible()

        # production starts: the 5 are issued
        store.get_by_role("button", name="Issue for production", exact=True).click()
        store.locator("#mrSave").click()
        issue_dialog = store.get_by_role("dialog", name="Issue stock to MO-1?", exact=True)
        issued = _post(
            store,
            f"/api/material-requests/{material_no}/issue",
            issue_dialog.get_by_role("button", name="Issue stock", exact=True),
        ).json()
        assert issued["issued"] == {"A": "5"}
        expect(store.locator("#mrNote")).to_contain_text("Issued: A 5")
        expect(store.locator("[data-mr-item]").first.locator("td").nth(3)).to_have_text("5")

        # the ERP cuts MO-1 to 4 after 5 were issued: the request is cut, the store gets a case and closes it
        (tmp_path / "cut.csv").write_text("order_no,item_code,qty\nMO-1,A,4\n")
        check_file("production_order_line", "cut.csv")
        store.locator("#dmLoad").click()
        expect(store.locator("#dmResult")).to_contain_text(re.compile(r"Changed\s*1(?!\d)"))
        expect(store.locator("#dmResult")).to_contain_text("Changes applied")
        store.goto(f"{URL}/#/exceptions")
        row = store.get_by_role("row").filter(has_text="issued too many")
        expect(row).to_contain_text("issued too many")
        row.get_by_role("button", name="Review change", exact=True).click()
        case = store.locator("#excRecord")
        close = case.locator('[data-case-action="close"]')
        outcome = case.get_by_label("Outcome", exact=True)
        close.click()
        expect(outcome).to_be_visible()
        case.get_by_role("button", name="Cancel", exact=True).click()
        expect(outcome).to_have_count(0)
        close.click()
        outcome.select_option("returned_to_stock")
        case.locator('footer button[form="excActionForm"]').click()
        expect(row).to_have_count(0)
        company.db.rollback()
        assert company.db.execute(text("select outcome from demand_change_case")).scalar_one() == "returned_to_stock"
        assert store.problems == [] and confirmer.problems == [] and submitter.problems == []  # type: ignore[attr-defined]

        # a requester has no material requests in the menu
        requester = open_app(browser, LAPTOP)
        sign_in(requester, company.emails["Requester"])
        expect(requester.locator('.nav-item[data-route="material-requests"]')).to_be_hidden()
    finally:
        company.db.rollback()
        company.db.execute(text("delete from demand_change_case"))
        company.db.execute(text("delete from task where kind = 'demand_change'"))
        company.db.execute(text("delete from demand_change"))
        # A8: checks, pegs and reservation advice belong to the material lines and must go first.
        for table in (
            "stock_count_proposal",
            "stock_check_line",
            "stock_check",
            "supply_peg",
            "reservation_post",
            "material_request_buy",
            "material_request_line",
            "material_request",
            "material_requirement",
        ):
            company.db.execute(text(f"delete from {table}"))  # noqa: S608
        for table in ("production_order", "demand_import", "stock_movement"):
            company.db.execute(text(f"delete from {table}"))  # noqa: S608
        company.db.commit()
        clear_stock_and_approvals(company)


def test_the_requester_reminds_the_approver_who_approves_less_and_then_several_at_once(
    company: Company, browser: Any
) -> None:  # noqa: F811
    from p2p.approvals import workflow
    from p2p.platform import sod

    seed_stock_and_approvals(company, price=100)
    _non_stock(company)  # A5: keep the approval-screen scenario on a directly bought item
    _person(company)
    try:
        # Three requests of 20,000 wait for the stores head. Raise one on the form and prepare two for bulk approval.
        page = open_app(browser, LAPTOP)
        sign_in(page, company.emails["Requester"])
        page.goto(f"{URL}/#/requisitions")
        page.get_by_role("link", name="New request", exact=True).click()
        pick_request_item(page, "A")
        page.get_by_label("Quantity", exact=True).fill("200")
        first = _post(page, "/api/requisitions", page.locator("#reqSave")).json()["id"]
        _post(page, f"/api/requisitions/{first}/submit", page.locator("#submitBtn"))
        expect(_status(page)).to_contain_text(re.compile(r"Pending|Submitted|Waiting"))
        bulk_requests = [{"no": "R-2", "item": "Spanner set"}, {"no": "R-3", "item": "Hand drill"}]
        company.db.execute(
            text(
                "insert into request (no, requester, department_code, ship_to_location, type, channel, status, total_value) "
                "values (:no, 'U4', 'LOG', 'WH-BLR', 'goods', 'form', 'draft', 20000)"
            ),
            bulk_requests,
        )
        company.db.execute(
            text(
                "insert into request_line (request_no, line_no, free_text, qty, est_price, status) "
                "values (:no, 1, :item, 10, 2000, 'open')"
            ),
            bulk_requests,
        )
        company.db.commit()
        bulk_nos = [request["no"] for request in bulk_requests]
        for no in bulk_nos:
            assert (
                workflow.submit(company.db, company.slug, no, sod.user(company.ids["Requester"])).status == "submitted"
            )

        # the requester nudges the approver: once is fine, again straight away is refused kindly
        expect(page.locator("#remindBtn")).to_have_count(1)
        _request_action(page, "Remind")
        expect(page.locator("#actionNote")).to_contain_text("has been reminded")
        reminder = page.locator(f"#toastHost a[href='#/requisitions/{first}']").filter(has_text="Reminder sent")
        expect(reminder).to_be_visible()
        _request_action(page, "Remind")
        expect(page.locator("#actionNote")).to_contain_text("reminded in the last")

        # the stores head approves less: a reason is asked for, then the value follows the quantity
        head = open_app(browser, LAPTOP)
        sign_in(head, company.emails["Approver"])
        head.goto(f"{URL}/#/requisitions/{first}")
        expect(head.locator("#lowerBtn")).to_be_visible()  # the request is on screen
        expect(head.locator("#remindBtn")).to_have_count(0)  # the approver is not reminded of their own turn
        head.locator("#lowerBtn").click()
        head.locator(".lowerQty").fill("120")
        approval = f"/api/requisitions/{first}/approve"
        head.locator("#lowerOk").click()  # no reason: asked for on the screen, nothing is sent
        expect(head.locator("#lowerBox")).to_contain_text("Give a reason")
        head.locator("#lowerReason").fill("We still hold stock")
        _post(head, approval, head.locator("#lowerOk"))
        expect(_status(head)).to_contain_text(re.compile("approved", re.I))
        expect(head.locator(".rec-std-head .rec-std-value")).to_have_text(
            re.compile(r"^₹12,000(?:\.00)?$")
        )  # the header's value

        # Select the other two in the inbox and confirm the bulk action there. Only a request priced from a contract or the
        # last price paid is safe in bulk (a standard price needs a look), so these two are priced from the last paid.
        company.db.execute(
            text("update request_line set est_source = 'last price paid on PO-1' where request_no = any(:nos)"),
            {"nos": list(bulk_nos)},
        )
        company.db.commit()
        head.goto(f"{URL}/#/approvals/decisions")
        # tick boxes only on a kind that can be approved in bulk, never on All (owner 11 Dec, 9e16d14)
        head.locator('#apprFilter [data-filter-key="requisition"]').click()
        inbox = head.get_by_role("table", name="Approvals", exact=True)
        pending = [record_rows(head, "Approvals").filter(has_text=no) for no in bulk_nos]
        bar = head.locator(".apr-list .suite-bulk")
        bulk = bar.get_by_role("button", name="Approve selected", exact=True)
        expect(bulk).to_be_hidden()
        for row in pending:
            expect(row).to_be_visible()
            row.get_by_role("checkbox").check()
        expect(bar.get_by_role("status")).to_have_text("2 selected")
        bulk.click()
        confirm = bar.get_by_role("group", name=re.compile(r"^Approve "))
        approved = _post(
            head, "/api/requisitions/bulk-approve", confirm.get_by_role("button", name="Confirm", exact=True)
        ).json()
        assert set(approved["approved"]) == set(bulk_nos)
        toast = head.locator("#toastHost .toast").filter(has_text="2 decisions approved")
        for no in bulk_nos:
            expect(toast).to_contain_text(no)
        expect(toast).to_contain_text("Goes to sourcing")
        for row in pending:
            expect(row).to_have_count(0)
        expect(inbox.get_by_role("checkbox")).to_have_count(0)
        company.db.rollback()
        assert company.db.execute(
            text("select status from request where no = any(:nos) order by no"), {"nos": bulk_nos}
        ).scalars().all() == ["approved", "approved"]
        assert [p for p in page.problems if "409" not in p] == []  # type: ignore[attr-defined]
        assert [p for p in head.problems if "409" not in p] == []  # type: ignore[attr-defined]
    finally:
        company.db.rollback()
        clear_stock_and_approvals(company)
        company.db.execute(text("delete from demand_import"))
        company.db.commit()
