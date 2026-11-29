"""The screens of the first part of the flow, in a real browser: a requester raises, submits, withdraws, cancels and copies a request,
a list is exported as a file, and the store issues stock and corrects it after a count."""

import re
import uuid
from typing import Any

from playwright.sync_api import expect
from sqlalchemy import text
from test_main_ui import LAPTOP, clear_stock_and_approvals, open_app, seed_stock_and_approvals, sign_in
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


def _status(page: Any) -> Any:
    return page.locator("#appContent .page-header p.u-row")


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
        page.get_by_role("link", name="New request").click()
        page.locator(".req-item").select_option("A")
        page.locator(".req-qty").fill("200")
        page.locator("#reqSave").click()
        expect(page.locator("#appContent h1")).to_contain_text("Bearing")
        expect(_status(page)).to_contain_text(re.compile("draft", re.I))
        expect(page.locator("#withdrawBtn")).to_have_count(0)  # nothing to take back from approval yet
        expect(page.locator("#cancelReqBtn")).to_have_count(1)
        expect(page.locator("#copyBtn")).to_have_count(1)

        # submit, change your mind, take it back, submit again
        page.locator("#submitBtn").click()
        expect(_status(page)).to_contain_text(re.compile("pending", re.I))
        expect(page.locator("#withdrawBtn")).to_have_count(1)
        expect(page.locator("#submitBtn")).to_have_count(0)
        page.locator("#withdrawBtn").click()
        expect(_status(page)).to_contain_text(re.compile("draft", re.I))
        page.locator("#submitBtn").click()
        expect(_status(page)).to_contain_text(re.compile("pending", re.I))

        # the stores head sees the decision waiting, and sees no way to withdraw or cancel someone else's request
        head = open_app(browser, LAPTOP)
        sign_in(head, company.emails["Approver"])
        head.goto(f"{URL}/#/requisitions")
        head.locator("#tableWrap tbody tr").first.click()
        expect(head.locator("#approveBtn")).to_have_count(1)
        expect(head.locator("#withdrawBtn")).to_have_count(0)
        expect(head.locator("#cancelReqBtn")).to_have_count(0)

        # cancel it with a reason (asked for, not optional)
        page.locator("#cancelReqBtn").click()
        page.locator("#reasonOk").click()
        expect(page.locator("#actionNote")).to_contain_text("reason")
        page.locator("#reasonText").fill("Needed no more")
        page.locator("#reasonOk").click()
        expect(_status(page)).to_contain_text(re.compile("cancelled", re.I))
        expect(page.locator("#cancelReqBtn")).to_have_count(0)

        # copy it: a new draft with the same lines
        page.locator("#copyBtn").click()
        expect(page.locator("#appContent h1")).to_contain_text("Bearing")
        expect(_status(page)).to_contain_text(re.compile("draft", re.I))
        expect(page.locator("#appContent")).to_contain_text("Copy of")
        expect(page.locator("#appContent")).to_contain_text("200")

        # the list can be exported: a file with a name, a header and both requests, as exact text
        page.goto(f"{URL}/#/requisitions")
        page.locator("#tableWrap tbody tr").first.wait_for()
        with page.expect_download() as download:
            page.locator("[data-export='requests']").click()
        saved = download.value
        assert re.fullmatch(r"requests-\d{4}-\d{2}-\d{2}\.csv", saved.suggested_filename)
        body = open(saved.path(), encoding="utf-8-sig").read()
        assert body.splitlines()[0].startswith("id,title,reason,items,amount")
        assert body.count("\n") >= 3 and "20000.00" in body and "cancelled" in body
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
        row = store.locator("#tableWrap tbody tr").first
        expect(row).to_contain_text("5")

        # issue 2: the books say 3
        row.get_by_role("button", name="Actions").click()  # one quiet action per row opens its choices
        store.locator("#tableWrap .row-actions-row").get_by_text("Issue", exact=True).click()
        store.locator("#stockSave").click()
        expect(store.locator("#stockNote")).to_contain_text("must be a number")  # nothing entered
        store.locator("#stockQty").fill("9")
        store.locator("#stockSave").click()
        expect(store.locator("#stockNote")).to_contain_text("only 5 is on the shelf")  # never below zero
        store.locator("#stockQty").fill("2")
        store.locator("#stockWhy").fill("Press 3 repair")
        store.locator("#stockSave").click()
        expect(store.locator("#stockAction")).to_contain_text("Stock issued")
        expect(store.locator("#tableWrap tbody tr").first.locator("td").nth(2)).to_contain_text("3")

        # count the shelf: 7 on it, the books are made to say 7 and the reason is kept
        store.locator("#tableWrap tbody tr").first.get_by_role("button", name="Actions").click()
        store.locator("#tableWrap .row-actions-row").get_by_text("Count", exact=True).click()
        store.locator("#stockQty").fill("7")
        store.locator("#stockSave").click()
        expect(store.locator("#stockNote")).to_contain_text("say why")
        store.locator("#stockWhy").fill("Found a box behind the rack")
        store.locator("#stockSave").click()
        expect(store.locator("#stockAction")).to_contain_text("now match the count")
        expect(store.locator("#tableWrap tbody tr").first.locator("td").nth(2)).to_contain_text("7")
        company.db.rollback()
        assert (
            company.db.execute(text("select reason from audit_event where action = 'stock.adjust'")).scalar_one()
            == "Found a box behind the rack"
        )

        # a requester can see the stock but is not offered the buttons
        requester = open_app(browser, LAPTOP)
        sign_in(requester, company.emails["Requester"])
        requester.goto(f"{URL}/#/inventory")
        expect(requester.locator("#tableWrap tbody tr").first).to_contain_text("7")
        expect(requester.locator("[data-stock]")).to_have_count(0)
        # the refusals allowed are the ones provoked above: nothing entered, too much, no reason (reported twice each)
        assert [p for p in store.problems if "409" not in p and "422" not in p] == [] and requester.problems == []  # type: ignore[attr-defined]
    finally:
        company.db.rollback()
        company.db.execute(text("delete from stock_movement"))
        company.db.commit()
        clear_stock_and_approvals(company)


def test_the_store_checks_a_production_order_buys_the_shortfall_and_issues_the_rest(
    company: Company, browser: Any, tmp_path: Any
) -> None:  # noqa: F811
    from p2p.platform import users

    seed_stock_and_approvals(company, price=100)  # 5 on hand of item A
    company.emails["Store2"] = f"store2{uuid.uuid4().hex[:5]}@example.com"
    users.create_user(company.slug, company.emails["Store2"], PASSWORD, "Second Storekeeper", "Store")
    # no safety stock here, so all 5 are free to set aside (C4 keeps safety stock back; it has its own tests)
    company.db.execute(text("update item_location set safety_stock = null where item_code = 'A'"))
    company.db.commit()
    (tmp_path / "production_order.csv").write_text("order_no,product_code,qty,need_by\nMO-1,FG-01,8,2026-12-05\n")
    (tmp_path / "production_order_line.csv").write_text("order_no,item_code,qty\nMO-1,A,8\n")
    (tmp_path / "bad_lines.csv").write_text("order_no,item_code,qty\nMO-9,A,8\n")
    try:
        # the store loads the ERP's files on the screen (step 1); a line for an order it does not know is left out
        store = open_app(browser, LAPTOP)
        sign_in(store, company.emails["Store"])
        store.goto(f"{URL}/#/material-requests")
        expect(store.locator("#mrList")).to_contain_text("Load from the ERP")
        for kind, name in (
            ("production_order", "production_order.csv"),
            ("production_order_line", "production_order_line.csv"),
        ):
            store.locator("#mrLoad").click()
            store.locator("#mrKind").select_option(kind)
            store.set_input_files("#mrFile", str(tmp_path / name))
            store.locator("#mrLoadGo").click()
            expect(store.locator("#mrNote")).to_contain_text("Loaded 1 row;")
        expect(store.locator("#mrNote")).to_contain_text("New material requests: MR-")
        expect(store.locator("#mrList")).to_contain_text("MO-1")
        store.locator("#mrLoad").click()
        store.locator("#mrKind").select_option("production_order_line")
        store.set_input_files("#mrFile", str(tmp_path / "bad_lines.csv"))
        store.locator("#mrLoadGo").click()
        expect(store.locator("#mrNote")).to_contain_text("Left out: line")
        company.db.rollback()
        assert company.db.execute(text("select count(*) from production_order")).scalar_one() == 1

        # A8: the check is only a proposal. Nothing is reserved or bought until the storekeeper confirms it.
        store.locator("#mrCheck").click()
        expect(store.locator("#mrNote")).to_contain_text(
            "Nothing is set aside and nothing is bought until the storekeeper confirms it"
        )
        expect(store.locator("#mrNote")).to_contain_text("1 line short")
        check_link = store.locator("#mrNote a[href^='#/store-check/']")
        expect(check_link).to_have_count(1)
        expect(check_link).to_have_text(re.compile(r"^SC-\d+$"))
        check_no = check_link.inner_text()
        company.db.rollback()
        assert company.db.execute(
            text("select status from stock_check where no = :n"), {"n": check_no}
        ).scalar_one() == ("proposed")
        assert (
            company.db.execute(
                text("select reserved_qty from material_request_line where item_code = 'A'")
            ).scalar_one()
            == 0
        )
        assert company.db.execute(text("select count(*) from request")).scalar_one() == 0
        row = store.locator("#mrList tbody tr").first
        expect(row.locator("td").nth(2)).to_have_text("0")
        expect(row.locator("td").nth(4)).to_have_text("8")
        expect(row.locator("td").nth(5)).to_have_text("—")

        # A8 segregation of duties: the storekeeper who imported the demand cannot confirm its own check.
        confirmer = open_app(browser, LAPTOP)
        sign_in(confirmer, company.emails["Store2"])
        confirmer.goto(f"{URL}/#/store-check/{check_no}")
        expect(confirmer.locator("#scBody")).to_contain_text("Confirm: set this aside")
        expect(confirmer.locator("#scBody")).to_contain_text("From stock")
        expect(confirmer.locator("#scBody")).to_contain_text("Short")
        confirmer.once("dialog", lambda d: d.accept())
        confirmer.locator("#scConfirm").click()
        expect(confirmer.locator("#scNote")).to_contain_text(f"Confirmed {check_no}")
        expect(confirmer.locator("#scNote")).to_contain_text("Stock set aside: 5 A.")
        expect(confirmer.locator("#scNote")).to_contain_text("Draft request: REQ-")
        draft_link = confirmer.locator("#scNote a[href^='#/requisitions/']")
        expect(draft_link).to_have_count(1)
        request_no = draft_link.inner_text()
        company.db.rollback()
        assert company.db.execute(text("select status from request where no = :n"), {"n": request_no}).scalar_one() == (
            "draft"
        )

        # A buyer submits the planning draft; the Approver role has no request.submit. Rs 300 then approves itself.
        submitter = open_app(browser, LAPTOP)
        sign_in(submitter, company.emails["Buyer"])
        submitter.goto(f"{URL}/{draft_link.get_attribute('href')}")
        expect(_status(submitter)).to_contain_text(re.compile("draft", re.I))
        submitter.locator("#submitBtn").click()
        expect(_status(submitter)).to_contain_text(re.compile("approved", re.I))

        # confirmation sets the 5 on the shelf aside and asks for the 3 missing
        store.goto(f"{URL}/#/material-requests")
        store.reload(wait_until="domcontentloaded")
        row = store.locator("#mrList tbody tr").first
        expect(row.locator("td").nth(2)).to_have_text("5")
        # SHORT is what nothing covers (block 2); the request raised for the 3 covers them
        expect(row.locator("td").nth(4)).to_have_text("0")
        expect(row.locator("td").nth(5)).to_contain_text(f"3 on {request_no}")

        # production starts: the 5 are issued
        store.get_by_text("Issue for production", exact=True).click()
        store.once("dialog", lambda d: d.accept())
        store.locator("#mrSave").click()
        expect(store.locator("#mrNote")).to_contain_text("Issued: A 5")
        expect(store.locator("#mrList tbody tr").first.locator("td").nth(3)).to_have_text("5")

        # the ERP cuts MO-1 to 4 after 5 were issued: the request is cut, the store gets a case and closes it
        (tmp_path / "cut.csv").write_text("order_no,item_code,qty\nMO-1,A,4\n")
        store.locator("#mrLoad").click()
        store.locator("#mrKind").select_option("production_order_line")
        store.set_input_files("#mrFile", str(tmp_path / "cut.csv"))
        store.locator("#mrLoadGo").click()
        expect(store.locator("#mrNote")).to_contain_text("Changed: 1")
        expect(store.locator("#mrNote")).to_contain_text("MO-1 A: 8 -> 4")
        expect(store.locator("#mrList")).to_contain_text("Changed on")
        store.goto(f"{URL}/#/exceptions")
        row = store.locator(".exc-row[data-kind='demand']")
        expect(row).to_contain_text("issued too many")
        row.get_by_role("button", name="Close the case").click()
        store.locator("#excOutcome").select_option("returned_to_stock")
        store.locator("#excSave").click()
        expect(store.locator(".exc-row[data-kind='demand']")).to_have_count(0)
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
        # two requests of 20,000 are waiting for the stores head: one raised on the form, one made ready here
        page = open_app(browser, LAPTOP)
        sign_in(page, company.emails["Requester"])
        page.goto(f"{URL}/#/requisitions")
        page.get_by_role("link", name="New request", exact=True).click()
        page.locator(".req-item").select_option("A")
        page.locator(".req-qty").fill("200")
        page.locator("#reqSave").click()
        page.locator("#submitBtn").click()
        expect(_status(page)).to_contain_text(re.compile("pending", re.I))
        first = page.url.rsplit("/", 1)[1]
        company.db.execute(
            text(
                "insert into request (no, requester, department_code, ship_to_location, type, channel, status, total_value) "
                "values ('R-2', 'U4', 'LOG', 'WH-BLR', 'goods', 'form', 'draft', 20000)"
            )
        )
        company.db.execute(
            text(
                "insert into request_line (request_no, line_no, free_text, qty, est_price, status) "
                "values ('R-2', 1, 'Spanner set', 10, 2000, 'open')"
            )
        )
        company.db.commit()
        assert workflow.submit(company.db, company.slug, "R-2", sod.user(1)).status == "submitted"

        # the requester nudges the approver: once is fine, again straight away is refused kindly
        expect(page.locator("#remindBtn")).to_have_count(1)
        page.locator("#remindBtn").click()
        expect(page.locator("#actionNote")).to_contain_text("has been reminded")
        page.locator("#remindBtn").click()
        expect(page.locator("#actionNote")).to_contain_text("reminded in the last")

        # the stores head approves less: a reason is asked for, then the value follows the quantity
        head = open_app(browser, LAPTOP)
        sign_in(head, company.emails["Approver"])
        head.goto(f"{URL}/#/requisitions/{first}")
        expect(head.locator("#lowerBtn")).to_be_visible()  # the request is on screen
        expect(head.locator("#remindBtn")).to_have_count(0)  # the approver is not reminded of their own turn
        head.locator("#lowerBtn").click()
        head.locator(".lowerQty").fill("120")
        head.locator("#lowerOk").click()
        expect(head.locator("#actionNote")).to_contain_text("reason")
        head.locator("#lowerReason").fill("We still hold stock")
        head.locator("#lowerOk").click()
        expect(_status(head)).to_contain_text(re.compile("approved", re.I))
        expect(_status(head)).to_contain_text("12,000")

        # the other one is approved from the inbox with its box ticked
        head.goto(f"{URL}/#/requisitions")
        head.locator(".pickReq").first.check()
        expect(head.locator("#bulkApprove")).to_contain_text("Approve selected (1)")
        head.locator("#bulkApprove").click()
        head.locator("#bulkApproveYes").click()  # the inline "Are you sure?" answer
        # the list is drawn again once the approval is done: no more boxes to tick, nothing waiting for a decision
        expect(head.locator(".pickReq")).to_have_count(0)
        expect(head.locator("#reqTabs .tab").first).to_be_visible()
        expect(head.locator("#reqTabs")).not_to_contain_text("Needs my decision")
        company.db.rollback()
        assert company.db.execute(text("select status from request where no = 'R-2'")).scalar_one() == "approved"
        assert [p for p in page.problems if "409" not in p] == []  # type: ignore[attr-defined]
        assert [p for p in head.problems if "409" not in p] == []  # type: ignore[attr-defined]
    finally:
        company.db.rollback()
        clear_stock_and_approvals(company)
        company.db.execute(text("delete from demand_import"))
        company.db.commit()
