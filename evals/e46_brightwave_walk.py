"""E46: the second demo company (Brightwave Technologies, IT services) through the plan's 13 steps in a real browser.

The same harness as E34 (evals/demo_ui.py): `demo reset brightwave`, each person signs in on the login screen in their own
window and does their own step, the worker runs between steps, mail goes to a fake outbox. Brightwave buys services and
IT goods, so the journey is: a laptop (serialised, on the rate contract), headsets by quotation and the monthly
housekeeping (a service contract, above the buyer's tier: the CFO approves the order); the requests approved in the app
and by the emailed link; the orders sent by the buyer (Brightwave has no touchless orders); the laptop supplier accepts
by its link; the store receives the laptop with its serial number; an invoice for the housekeeping before anyone
confirmed it is held, the requester confirms the service (the two-way match) and it is matched; the laptop and headsets
are matched three ways; finance plans one run, the CFO approves it, the bank file and the statement pay everything and
close the orders. Every figure is compared with the dataset's own files; who did what is read back from the audit log.
"""

import hashlib
import re
import tempfile
import time
import traceback
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import demo_ui
import env
import lib
from e34_flow_journey import Journey, demo_ui_checks, money, rupees
from lib import Outcome
from sqlalchemy import text

ID = "E46"
# Block 13 (spec 10.1): orders wait for the bank and close on settlement, with closed_at and closed lines (D-12).
TITLE = "The IT services company (Brightwave) through all 13 steps in a browser: services, a serialised laptop, two-way match"
REQUIREMENT = (
    "Phase 1 done-when: both demo companies run through all 13 steps in the browser; services are confirmed by the "
    "requester and matched two ways; a serialised item is received with its serial; each step by its own person"
)

TODAY = date(2026, 11, 6)
PAY_DAY = date(2026, 12, 21)
DOMAIN = "brightwave.example"
KEYS = ("employee", "facilities", "itsupport", "buyer", "ap", "finance", "depthead", "ithead", "cfo")
CODE_OF = {
    "U01": "employee", "U02": "facilities", "U03": "buyer", "U04": "ap", "U05": "finance",
    "U07": "depthead", "U08": "ithead", "U09": "cfo", "U11": "itsupport",
}  # fmt: skip
HEADSET_QUOTES = {"SUP-002": "2350", "SUP-001": "2450"}  # typed in by the buyer
SERIAL = "BW-LP01-0001"


def run(ctx: Any) -> Outcome:
    env.forget_tenants("e46")
    try:
        return _run(ctx)
    finally:
        env.forget_tenants("e46")


def _run(ctx: Any) -> Outcome:  # noqa: C901 - one story, step by step
    import httpx
    from e30_demo_runs import send_rfq
    from p2p.config import get_settings
    from p2p.formulas.calendar import pin_today
    from p2p.platform import demo, routing, tenants, worker
    from playwright.sync_api import expect, sync_playwright
    from sqlalchemy.orm import Session

    expect.set_options(timeout=20_000)
    out = Outcome(True)
    with tenants.control_engine().begin() as conn:
        conn.execute(text("delete from job"))
    import os

    os.environ["PUBLIC_BASE_URL"] = demo_ui.URL
    get_settings.cache_clear()
    demo_ui.RESULTS = lib.ROOT / "evals" / "results" / "journeys"
    demo_ui.lib.PASSWORD = demo.DEV_PASSWORD
    pin_today(TODAY)

    folder = Path(tempfile.mkdtemp(prefix="e46_"))
    slug = env.slug("e46")
    demo.reset_company(demo.company("brightwave"), folder / "dataset", credentials=None, slug=slug)
    dataset = folder / "dataset"
    db = Session(routing.engine_for(slug))
    box = lib.capture_mail()
    c = demo_ui_checks(out)
    c.run = "brightwave"

    items = {r["code"]: r for r in lib.rows("master", "item", dataset)}
    suppliers = {r["code"]: r for r in lib.rows("master", "supplier", dataset)}
    people = {r["code"]: r for r in lib.rows("master", "user", dataset)}
    contacts = {
        r["supplier_code"]: r["email"].lower()
        for r in lib.rows("master", "supplier_contact", dataset)
        if r["is_primary"] == "true"
    }
    contract = {
        p["item_code"]: (p["supplier_code"], Decimal(p["price"]))
        for p in lib.rows("master", "price_record", dataset)
        if p["contract_code"]
    }
    rules = lib.rows("master", "approval_rule", dataset)

    def estimate(item: str) -> Decimal:
        """Plan step 3: the contract price, else the last price paid (no order exists yet), else the standard price."""
        return contract[item][1] if item in contract else Decimal(items[item]["standard_price"])

    def band(document: str, value: Decimal) -> str:
        return next(
            (
                r["approver_chain"]
                for r in rules
                if r["document"] == document
                and r["category_code"] == "ANY"
                and r["spend_type"] == "ANY"
                and Decimal(r["min_value"]) <= value <= Decimal(r["max_value"])
            ),
            "?",
        )

    def q(sql: str, **params: Any) -> list[Any]:
        db.rollback()
        got = list(db.execute(text(sql), params).all())
        db.rollback()
        return got

    def one(sql: str, **params: Any) -> Any:
        return q(sql, **params)[0][0]

    def work() -> None:
        db.commit()
        for _ in range(60):
            if not worker.run_once():
                break
        db.rollback()

    tokens: dict[str, dict[str, str]] = {}

    def token(key: str) -> dict[str, str]:
        if key not in tokens:
            r = httpx.post(
                f"{demo_ui.URL}/api/auth/login",
                json={"email": f"{key}@{DOMAIN}", "password": demo.DEV_PASSWORD},
                timeout=30,
            )
            tokens[key] = {"Authorization": "Bearer " + r.json()["access_token"]}
        return tokens[key]

    def mails_to(address: str) -> list[dict[str, Any]]:
        return [m for m in box.sent if m["to"].lower() == address.lower()]

    verdict = "passed"
    with demo_ui.Site(), sync_playwright() as p:
        browser = p.chromium.launch()
        d = Journey("brightwave", TITLE, SimpleNamespace(db=db, slug=slug), box, browser)
        try:
            for key in KEYS:
                code = next(k for k, v in CODE_OF.items() if v == key)
                who, designation = people[code]["name"], people[code]["designation"]
                d.sign_in(key, f"{key}@{DOMAIN}", f"{who}, {designation} ({key}@)")
            who, designation = people["U02"]["name"], people["U02"]["designation"]
            d.sign_in("store", f"facilities@{DOMAIN}", f"{who}, {designation} (store@)")

            # ---------------------------------------------------------------- 1-3. requests on the form
            def raise_request(key: str, item: str, qty: int, why: str) -> str:
                with d.step(key, f"opens Requests, New request: {items[item]['name']}, {qty}; Save as draft") as page:
                    d.go(key, "requisitions/new")
                    expect(page.get_by_role("heading", name="New request")).to_be_visible()
                    line = page.locator(".req-line").first
                    line.get_by_role("combobox", name="Item", exact=True).fill(item)  # a type-ahead, not a select
                    line.get_by_role("option").filter(has_text=item).first.click()
                    page.locator(".req-qty").first.fill(str(qty))
                    page.locator("#reqWhy").fill(why)
                    with page.expect_response(
                        lambda response: response.request.method == "POST"
                        and response.url.endswith("/api/requisitions")
                    ) as saved_response:
                        page.locator("#reqSave").click()
                    response = saved_response.value
                    c.same(f"{item}: requisition save succeeded", response.status, 200)
                    saved = response.json()
                d.sync()
                # the app opens the saved request itself; read it once it has drawn, not mid-way
                expect(d.pages[key].locator("#appContent")).to_contain_text(items[item]["name"])
                expect(d.pages[key].locator("#appContent")).not_to_contain_text("New request")  # the form has gone
                expect(d.pages[key].locator("#appContent")).not_to_contain_text("Loading material request")
                shown = d.seen(d.pages[key])
                c.true(
                    f"{item}: the saved need is readable to the person who raised it",
                    items[item]["name"] in shown and "Couldn't load" not in shown,
                    shown[:180],
                )
                mr_nos = [str(no) for no in saved.get("material_request_nos") or []]
                request_nos = [str(no) for no in saved.get("request_nos") or []]
                stocked = item in ("LP-01", "HS-01")
                if stocked and mr_nos:
                    mr_no = mr_nos[0]
                    with d.step(key, f"reloads Requests and reads saved material need {mr_no}") as page:
                        d.go(key, "requisitions")
                        need = page.get_by_role("row").filter(has_text=mr_no)  # a material need is a row of the list
                        expect(need).to_be_visible()
                        expect(need).to_contain_text(items[item]["name"])
                        expect(need).to_contain_text(re.compile(rf"\b{qty}\b"))
                        expect(need).to_contain_text("Open")
                    d.sync()
                c.same(
                    f"{item}: save returns exactly the expected document branch",
                    (len(mr_nos), len(request_nos)),
                    (1, 0) if stocked else (0, 1),
                )
                if stocked and mr_nos:
                    mr_no = mr_nos[0]
                    check_no = one("select no from stock_check where mr_no = :m and status = 'proposed'", m=mr_no)
                    c.true(f"{item}: the stocked need has a proposed store check", bool(check_no), str(check_no))
                    c.same(
                        f"{item}: nothing is set aside before the store confirms",
                        one("select coalesce(sum(reserved_qty), 0) from material_request_line where mr_no = :m", m=mr_no),
                        Decimal(0),
                    )
                    c.same(
                        f"{item}: no purchase request exists before the store confirms",
                        one("select count(*) from request where source_ref = :m", m=mr_no),
                        0,
                    )
                    demo_ui.confirm_stock_check(d, "store", check_no)
                    with d.step(key, f"sees that the store checked {mr_no}") as page:
                        d.go(key, "requisitions")
                        need = page.get_by_role("row").filter(has_text=mr_no)
                        expect(need).to_be_visible()
                    d.sync()
                    buys = q(
                        "select b.request_no from material_request_buy b join material_request_line l "
                        "on l.id = b.mr_line_id where l.mr_no = :m", m=mr_no
                    )
                    c.same(f"{item}: store confirmation creates one linked shortfall request", len(buys), 1)
                    no = buys[0][0]
                    c.same(f"{item}: confirmation raises a shortfall draft", one("select status from request where no = :n", n=no), "draft")
                    demo_ui.submit_request(d, "buyer", no)
                    return no
                no = request_nos[0] if request_nos else ""
                with d.step(key, f"checks {no} and clicks Submit for approval") as page:
                    page.get_by_role("button", name="Submit", exact=True).click()
                    expect(page.locator("#appContent")).to_contain_text("Waiting for")
                d.sync()
                return no

            # four laptops needed, three already on the shelf: the store sets those aside and only one is bought
            r_laptop = raise_request("employee", "LP-01", 4, "Laptops for the new engineer and three replacements")
            d.mark(1)
            with d.step("depthead", f"opens {r_laptop}: the stock check, the estimate and the budget") as page:
                d.go("depthead", f"requisitions/{r_laptop}")
                expect(page.locator("#appContent")).to_contain_text("Store check")  # the source: the check that raised it
                expect(page.locator("#appContent")).to_contain_text(rupees(estimate("LP-01"))[:-3])
                if "LP-01" in contract:  # the item's route says where its estimate came from
                    expect(page.locator("#appContent")).to_contain_text("Contract")
            d.mark(3)
            r_head = raise_request("employee", "HS-01", 10, "Headsets for the support desk and five spares")
            r_house = raise_request("employee", "SV-01", 1, "Housekeeping for the engineering floor in December")
            values = {
                n: Decimal(one("select total_value from request where no = :n", n=n))
                for n in (r_laptop, r_head, r_house)
            }
            c.same(
                "each request is valued at the estimate: the contract price, else the standard price (nothing paid yet)",
                values,
                {
                    r_laptop: money(estimate("LP-01")),
                    r_head: money(5 * estimate("HS-01")),
                    r_house: money(estimate("SV-01")),
                },
            )
            with d.step(
                "buyer", "clicks Check stock levels on Requests: the office supplies against their reorder points"
            ) as page:
                d.go("buyer", "requisitions")
                page.locator("#replenishBtn").click()
                expect(page.locator("#replenishPanel")).to_contain_text(
                    re.compile("reorder point|Nothing needs ordering")
                )
                page.locator("#closeReplenishBtn").click()
            d.mark(2)
            work()

            # ---------------------------------------------------------------- 4. approvals: in the app, the last one by its emailed link
            def approve_all(no: str) -> list[str]:
                who_approved: list[str] = []
                for _ in range(5):
                    pending = q(
                        "select coalesce(s.delegate, s.approver) from approval_step s join request r on r.no = s.request_no "
                        "and s.round = r.approval_round where s.request_no = :n and s.status = 'pending'",
                        n=no,
                    )
                    if not pending:
                        break
                    key = CODE_OF[pending[0][0]]
                    later = one(
                        "select count(*) from approval_step s join request r on r.no = s.request_no and s.round = "
                        "r.approval_round where s.request_no = :n and s.status = 'waiting'",
                        n=no,
                    )
                    link = next(
                        (
                            m
                            for m in reversed(mails_to(f"{key}@{DOMAIN}"))
                            if "/approve/" in m["body"] and no in m["body"] + m["subject"]
                        ),
                        None,
                    )
                    if later == 0 and link:
                        url = re.search(r"https?://\S+/approve/[\w.\-]+", link["body"]).group(0)  # type: ignore[union-attr]
                        # D-07 (block 4): a decision from an email link needs the one-time code emailed to that person
                        with d.step(
                            key, f"opens the emailed link for {no}, asks for a code, types it and clicks Approve"
                        ) as page:
                            page.goto(url)
                            page.get_by_role("button", name="Email me a code").click()
                            expect(page.locator("body")).to_contain_text("A code was sent to")
                            coded = [m for m in mails_to(f"{key}@{DOMAIN}") if "code is " in m["body"]]
                            page.locator("input[name=code]").fill(
                                coded[-1]["body"].split("code is ")[1][:6] if coded else ""
                            )
                            page.get_by_role("button", name="Approve").click()
                            expect(page.locator("body")).to_contain_text("Approved")
                        d.mark(4)
                    else:
                        with d.step(key, f"opens {no} from My work and clicks Approve") as page:
                            d.go(key, "my-work")
                            expect(page.locator("#myWorkPane")).to_contain_text(no)
                            d.go(key, f"requisitions/{no}")
                            page.locator("#approveBtn").click()
                            page.locator("#approveBtnYes").click()  # the inline "Are you sure?" answer
                            page.wait_for_load_state("networkidle")
                            # wait until the click is saved before looking up the next approver (bounded)
                            for _ in range(40):
                                if (
                                    one(
                                        "select count(*) from approval_step s join request r on r.no = s.request_no "
                                        "and s.round = r.approval_round where s.request_no = :n and s.status = 'pending' "
                                        "and coalesce(s.delegate, s.approver) = :who",
                                        n=no,
                                        who=pending[0][0],
                                    )
                                    == 0
                                ):
                                    break
                                time.sleep(0.5)
                    who_approved.append(key)
                    d.sync()
                    work()
                return who_approved

            chains = {no: approve_all(no) for no in (r_laptop, r_head, r_house)}
            out.metrics["approvers per request"] = chains
            for no in (r_laptop, r_head, r_house):
                status = one("select status from request where no = :n", n=no)
                c.true(f"{no} approved (closed once all of it is ordered)", status in ("approved", "closed"), status)
            c.true("the laptop (IT hardware) went through the IT head", "ithead" in chains[r_laptop], str(chains))
            c.true(
                "nobody approved their own request",
                all("employee" not in v and "facilities" not in v for v in chains.values()),
            )

            # ---------------------------------------------------------------- 5. buying route: contracts and a quotation
            routes = {r[0]: r[1] for r in q("select request_no, method from sourcing_decision")}
            c.same(
                "the laptop and the housekeeping are bought on their contracts, the headsets by quotation",
                (routes.get(r_laptop), routes.get(r_house), routes.get(r_head)),
                ("contract", "contract", "rfq"),
            )
            with d.step("buyer", f"opens {r_head}: the line's buying route and why") as page:
                d.go("buyer", f"requisitions/{r_head}")
                expect(page.locator("#appContent")).to_contain_text("quotes")
            d.mark(5)

            # ---------------------------------------------------------------- 6. quotation: send, two quotes, select
            rfq_no = one("select no from rfq where request_no = :n", n=r_head)
            send_rfq(d, rfq_no, what=f"opens {rfq_no} and confirms sending it")
            expect(d.pages["buyer"].locator("#appContent")).not_to_contain_text("rfq.send")
            work()
            asked = sorted(r[0] for r in q("select supplier_code from rfq_supplier where rfq_no = :n", n=rfq_no))
            approved_ith = sorted(
                r["supplier_code"]
                for r in lib.rows("master", "supplier_category", dataset)
                if r["category_code"] == "ITH"
            )
            c.same(f"{rfq_no} asked the suppliers approved for IT hardware", asked, approved_ith)
            for supplier, price in HEADSET_QUOTES.items():
                if supplier not in asked:
                    continue
                with d.step(
                    "buyer", f"Enter a quote for {suppliers[supplier]['trade_name']}: {price} a headset"
                ) as page:
                    d.go("buyer", f"rfqs/{rfq_no}")
                    page.locator("#addQuoteBtn").click()
                    page.locator("#qSupplier").select_option(supplier)
                    row = page.locator("#quoteForm tbody tr").first
                    row.locator(".qPrice").fill(price)
                    row.locator(".qDisc").fill("0")
                    row.locator(".qGst").fill(items["HS-01"]["gst_rate_before"])
                    row.locator(".qDays").fill((TODAY + timedelta(days=5)).isoformat())  # delivery in 5 days, as a date
                    page.locator("#saveQuote").click()
                    expect(page.locator("#appContent")).to_contain_text("Quotes")
                d.sync()
            cheapest = min((s for s in HEADSET_QUOTES if s in asked), key=lambda s: Decimal(HEADSET_QUOTES[s]))
            with d.step(
                "buyer", f"sees {suppliers[cheapest]['trade_name']} recommended and clicks Award"
            ) as page:
                d.go("buyer", f"rfqs/{rfq_no}")
                expect(page.locator("#appContent")).to_contain_text(f"Recommended: {suppliers[cheapest]['trade_name']}")
                page.locator("#awardSelected").click()  # the header's Award as selected: the recommended supplier is picked
                if page.locator('.rfq-award-dialog input[name="award-code"]').count():  # a listed reason, when one is asked
                    page.locator('.rfq-award-dialog input[name="award-code"]').first.check()
                if page.locator(".rfq-award-dialog [data-award-note-text]").count():
                    page.locator(".rfq-award-dialog [data-award-note-text]").fill("Two quotes; the cheaper one")
                page.locator(".rfq-award-dialog [data-confirm]").click()
                expect(page.locator("#appContent")).to_contain_text("Awarded")
            d.mark(6)
            d.sync()
            work()

            # ---------------------------------------------------------------- 7. orders: the CFO approves the large one; the buyer sends
            pos = {
                r[0]: r
                for r in q(
                    "select no, supplier_code, status, taxable, total, touchless, request_no from po order by no"
                )
            }
            by_request = {r[6]: no for no, r in pos.items()}
            c.same("one order per request", sorted(by_request), sorted([r_laptop, r_head, r_house]))
            want = {
                r_laptop: (contract["LP-01"][0], contract["LP-01"][1]),
                r_house: (contract["SV-01"][0], contract["SV-01"][1]),
                r_head: (cheapest, 5 * Decimal(HEADSET_QUOTES[cheapest])),
            }
            for req, (supplier, taxable) in want.items():
                row = pos.get(by_request.get(req, ""), None)
                c.same(
                    f"{req}: ordered from {supplier} at {taxable} before tax",
                    (row[1], money(row[3])) if row else None,
                    (supplier, money(taxable)),
                )
            c.true(
                "no order went out touchless (Brightwave issues every order by a buyer)",
                not any(r[5] for r in pos.values()),
            )
            for no, row in pos.items():
                c.same(
                    f"{no} of {money(row[4])}: waits for the cfo (not touchless; never the buyer)",
                    row[2],
                    "submitted",
                )
                if row[2] != "submitted":
                    continue
                c.true(
                    "the buyer cannot approve it",
                    demo_ui.api("POST", f"/api/purchase-orders/{no}/approve", token("buyer"), json={}).status_code
                    in (403, 409, 422),
                )
                with d.step("cfo", f"opens {no} from My work: Orders waiting for my approval; clicks Approve") as page:
                    d.go("cfo", "my-work")
                    expect(page.locator("#myWorkPane")).to_contain_text(no)
                    d.go("cfo", f"purchase-orders/{no}")
                    if page.locator("#poCodeAsk").count():  # above Rs 5,00,000 approving needs a code (block 4)
                        page.locator("#poCodeAsk").click()
                        expect(page.locator("#poCodeSent")).to_contain_text("Sent to")
                        coded = [m for m in mails_to(f"cfo@{DOMAIN}") if "code is " in m["body"]]
                        page.locator("#poCode").fill(coded[-1]["body"].split("code is ")[1][:6] if coded else "")
                    page.locator("#poApprove").click()
                    dialog = page.get_by_role("dialog").filter(has_text="Approve the order to")  # the app's confirmation
                    dialog.get_by_role("button", name="Confirm", exact=True).click()
                    expect(page.locator("#appContent")).to_contain_text(re.compile("Approved|PO approval"))
                d.mark(7)
                d.sync()
            for no in pos:
                with d.step(
                    "buyer", f"opens {no}: why it was not touchless, in plain words; clicks Send to supplier"
                ) as page:
                    d.go("buyer", f"purchase-orders/{no}")
                    content = page.locator("#appContent")
                    expect(content).not_to_contain_text("po.issue")
                    expect(content).not_to_contain_text("autonomy gate")
                    page.locator("#poSend").click()
                    dialog = page.get_by_role("dialog").filter(has_text="to the supplier?")  # the app's confirmation
                    dialog.get_by_role("button", name="Confirm", exact=True).click()
                    expect(content).to_contain_text(re.compile("Sent|Waiting for supplier"))
                d.sync()

            # ---------------------------------------------------------------- 8. the laptop supplier accepts by its link; the buyer records the others
            laptop_po, head_po, house_po = by_request[r_laptop], by_request[r_head], by_request[r_house]
            promised = TODAY + timedelta(days=5)
            for no in pos:
                supplier = pos[no][1]
                if no == laptop_po:
                    mail = next(
                        m
                        for m in reversed(box.sent)
                        if m["to"].lower() == contacts[supplier] and no in m["subject"] and "/supplier/" in m["body"]
                    )
                    url = re.search(r"https?://\S+/supplier/[\w.\-]+", mail["body"]).group(0)  # type: ignore[union-attr]
                    d.visitor("supplier", f"{suppliers[supplier]['trade_name']} (supplier, no login)")
                    with d.step(
                        "supplier",
                        f"opens the link in the order email for {no}, clicks Email me a code, types the code from its "
                        "mail and clicks Accept the order (each line on the date ordered)",
                    ) as page:
                        page.goto(url)
                        before = len(box.sent)
                        page.get_by_role("button", name="Email me a code").first.click()
                        expect(page.locator("body")).to_contain_text("Code sent to")
                        coded = [  # D53: the code goes only to the address the order went to
                            m for m in box.sent[before:] if no in m["subject"] and "one-time code is " in m["body"]
                        ]
                        c.true(
                            f"{no}: the code went to the order's contact",
                            [m["to"].lower() for m in coded] == [contacts[supplier]],
                        )
                        page.get_by_label("Email code").fill(coded[-1]["body"].split("code is ")[1][:6] if coded else "")
                        page.get_by_role("button", name="Open order").click()
                        page.get_by_role("button", name="Confirm", exact=True).click()  # the portal's own confirmation
                        dialog = page.get_by_role("dialog", name=f"Confirm {no}")
                        expect(dialog).to_be_visible()
                        expect(dialog.get_by_role("textbox", name="Payment terms")).to_be_visible()  # drawn in full
                        for field, value in (("acceptor_name", "Sales Desk"), ("acceptor_designation", "Sales")):
                            if dialog.locator(f"[name={field}]").count():  # asked only when the contact has none on file
                                dialog.locator(f"[name={field}]").fill(value)
                        if dialog.locator("[name=msme_agreement]").count():
                            dialog.locator("[name=msme_agreement]").check()
                        dialog.get_by_role("button", name="Confirm", exact=True).click()
                        expect(page.locator("body")).to_contain_text(re.compile("Order confirmed|Already accepted"))  # the toast, or the page it ends on
                    d.mark(8)
                else:
                    with d.step(
                        "buyer",
                        f"clicks Record acknowledgement on {no}: each line on the date ordered, and how the "
                        "supplier confirmed",
                    ) as page:
                        d.go("buyer", f"purchase-orders/{no}")
                        page.locator("#poAckOpen").click()  # the header's Confirm opens the supplier confirmation
                        page.locator("#poAckNote").fill(f"Confirmed by phone, {promised:%d %b}")  # the dates stay as ordered
                        page.locator("#poAck").click()
                        dialog = page.get_by_role("dialog", name="Record the supplier confirmation?")
                        with page.expect_response(
                            lambda r: r.request.method == "POST" and r.url.endswith(f"/api/purchase-orders/{no}/acknowledge")
                        ):
                            dialog.locator(".btn-primary").click()
                d.sync()
            c.same("every order is acknowledged", sorted({r[0] for r in q("select status from po")}), ["acknowledged"])

            # ---------------------------------------------------------------- 9. receipt: the laptop with its serial, the headsets;
            # the headsets need inspection and quality@ (U11) decides it, never the receiver (block 9, spec 9.1 and 10.1)
            db.execute(text("update item set inspection_required = true where code = 'HS-01'"))
            db.commit()
            for no, qty in ((laptop_po, 1), (head_po, 5)):
                with d.step(
                    "facilities",
                    f"opens Goods receipt, Receive goods on {no}: {qty}"
                    + (f", serial {SERIAL}" if no == laptop_po else ""),
                ) as page:
                    d.go("facilities", "goods-receipt/inbound")
                    row = page.locator("#waitingWrap").get_by_role("row").filter(has_text=no)
                    expect(row).to_have_count(1)
                    row.get_by_role("link", name="Receive", exact=True).click()
                    entry = page.locator("[data-receive-entry]")
                    entry.get_by_label(re.compile(r"^Received now:")).first.fill(str(qty))
                    if no == laptop_po:
                        entry.locator(".recv-serials").first.fill(SERIAL)
                    entry.get_by_role("tab", name="Delivery details", exact=True).click()  # the references are on their own tab
                    entry.get_by_label("Delivery challan", exact=True).fill(f"DC/{no[-4:]}")
                    entry.locator("#recvPost").click()
                    page.locator("dialog.suite-confirm").get_by_role("button", name="Confirm", exact=True).click()
                    expect(page.locator("#appContent")).to_contain_text("GRN-")
                if no == head_po:
                    c.same(
                        "the headsets wait for inspection: nothing counts yet",
                        q("select inspection_status from goods_receipt where po_no = :p", p=no)[0][0],
                        "pending",
                    )
                    head_gr = one("select no from goods_receipt where po_no = :p", p=no)
                    with d.step("itsupport", f"opens {head_gr} waiting for inspection and records it") as page:
                        d.go("itsupport", f"receiving/{head_gr}")
                        expect(page.locator("#appContent")).to_contain_text("To inspect")
                        page.locator("#inspectNow").click()  # the inspection form keeps every unit accepted
                        page.locator("#inspectConfirm").click()
                        dialog = page.locator("dialog.suite-confirm")
                        with page.expect_response(
                            lambda r: r.request.method == "POST" and r.url.endswith(f"/api/receipts/{head_gr}/inspect")
                        ):
                            dialog.get_by_role("button", name="Confirm", exact=True).click()
                if no == laptop_po:
                    d.mark(9)
                d.sync()
            c.same(
                "the laptop is in stock under its serial",
                q("select serial, item_code from serial_number"),
                [(SERIAL, "LP-01")],
            )

            # ---------------------------------------------------------------- 10-11. invoices: the service held until confirmed, then two-way; goods three-way
            def enter_invoice(supplier: str, number: str, qty: Decimal, price: Decimal, po: str) -> str:
                with d.step(
                    "ap", f"Enter an invoice: {suppliers[supplier]['trade_name']} {number}, {qty} at {price}"
                ) as page:
                    d.go("ap", "invoices/new")
                    page.locator("#invSupplierPick").fill(supplier)  # the supplier is a type-ahead over the hidden select
                    page.locator("#invNo").fill(number)
                    page.locator("#invDate").fill(TODAY.isoformat())
                    if suppliers[supplier]["e_invoice_applicable"] == "true":  # its invoice carries the IRN
                        page.locator("#invIrn").fill(hashlib.sha256(number.encode()).hexdigest())
                    row = page.locator(f"#invLines tr[data-po='{po}']").first
                    row.locator(".il-qty").fill(str(qty))
                    row.locator(".il-price").fill(str(price))
                    page.locator("#invSave").click()
                    expect(page.locator("#appContent")).to_contain_text("Taxable")
                d.sync()
                return str(one("select no from invoice where supplier_invoice_no = :n", n=number))

            house_supplier, house_price = contract["SV-01"]
            inv_house = enter_invoice(house_supplier, "CSF/2611/0091", Decimal(1), house_price, house_po)
            d.mark(10)
            c.same(
                "the housekeeping invoice, before anyone confirmed the service, is held",
                one("select status from invoice where no = :n", n=inv_house),
                "blocked",
            )
            with d.step("ap", f"opens {inv_house}: held because the service is not confirmed") as page:
                d.go("ap", f"invoices/{inv_house}")
                expect(page.locator("#appContent")).to_contain_text(re.compile("not confirmed", re.I))
            with d.step("employee", "opens Service confirmations: the housekeeping line; Confirm; 100 percent") as page:
                d.go("employee", "services")
                page.locator(f"[data-svc-open^='{house_po}-']").first.click()  # the row's Confirm opens a side panel
                card = page.locator(f"[data-po='{house_po}']").first
                card.locator(".svc-basis").select_option("pct")
                card.locator(".svc-value").fill("100")
                card.locator(".svc-send").click()
                page.get_by_role("tab", name="Your confirmations").click()
                expect(page.locator("#svcDone")).to_contain_text(house_po)
            d.sync()
            work()
            with d.step(
                "ap", f"opens {inv_house} again: matched two ways (order and confirmation) and approved"
            ) as page:
                d.go("ap", f"invoices/{inv_house}")
                expect(page.locator("#appContent")).not_to_contain_text("Blocked")
            d.mark(11)
            c.same(
                "the confirmation freed the housekeeping invoice",
                one("select status from invoice where no = :n", n=inv_house),
                "approved",
            )
            enter_invoice(contract["LP-01"][0], "BITD/2611/2201", Decimal(1), contract["LP-01"][1], laptop_po)
            enter_invoice(cheapest, "HDS/2611/0042", Decimal(5), Decimal(HEADSET_QUOTES[cheapest]), head_po)
            c.same(
                "every invoice is approved for payment",
                sorted({r[0] for r in q("select status from invoice")}),
                ["approved"],
            ) or out.notes.append(str(q("select no, status, block_reason from invoice")))

            # ---------------------------------------------------------------- 12. payment: finance plans, the CFO approves, bank file
            pin_today(PAY_DAY)
            d.sync()
            # the housekeeping invoice carries tax at source (194C): finance confirms it before the invoice can enter a run
            c.same(
                "the housekeeping invoice has its tax at source proposed, waiting for finance",
                q("select i.supplier_code, t.status from tds_entry t join invoice i on i.no = t.invoice_no where t.status = 'proposed'"),
                [(house_supplier, "proposed")],
            )
            with d.step("finance", "opens Payments, TDS to confirm, ticks the housekeeping invoice and clicks Confirm selected") as page:
                d.go("finance", "payments")
                page.get_by_role("tab", name=re.compile(r"^Tax at source")).click()
                page.locator("[data-tds-table] tbody input[type=checkbox]").first.check()
                page.locator("[data-tds-confirm]").click()
                expect(page.locator("[data-tds-confirm]")).to_have_count(0)  # nothing is left to confirm
            d.sync()
            with d.step("finance", "opens Payments, adds every invoice due to a run and proposes it") as page:
                d.go("finance", "payments")
                table = page.get_by_role("table", name="Invoices to pay")
                for no in [r[0] for r in q("select no from invoice order by no")]:
                    table.locator("tbody tr").filter(has_text=no).get_by_role("button", name="Add to run", exact=True).click()
                page.locator("[data-propose-run]").click()
                dialog = page.get_by_role("dialog", name="Propose payment run")
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/payment-runs")):
                    dialog.get_by_role("button", name="Propose run", exact=True).click()
            d.sync()
            run_no = one("select no from payment_run")
            # Brightwave's data has setting payment_run_single_signer=true and approval rule PAY-01 v2 (from 1 Nov 2026): runs up to
            # Rs 5,00,000 are signed by the Finance Manager alone (the CFO signs above it, PAY-02); this run is Rs 1,85,625, and Finance
            # signs with the code emailed to it
            c.same(
                "the run is not signed without the emailed code (refused)",
                demo_ui.api("POST", f"/api/payment-runs/{run_no}/approve", token("finance"), json={}).status_code,
                409,
            )
            with d.step("finance", "opens the run, emails itself a code and signs it") as page:
                d.go("finance", f"payments/{run_no}")
                before = len(box.sent)
                page.locator("#sendCode").click()
                expect(page.locator("#runNote")).to_contain_text("The code went to")  # the mail is queued before this shows
                coded = [m for m in box.sent[before:] if "one-time code is " in m["body"]]
                assert coded, "no code was mailed to the CFO"
                found = re.search(r"one-time code is (\d{6})", coded[-1]["body"])
                page.locator("#code").fill(found.group(1))
                page.locator("#approveRun").click()
                expect(page.locator("#appContent .rec-std-status")).to_contain_text("Approved")
            d.sync()
            with d.step("finance", f"opens {run_no}: Make the bank file, open its File tab") as page:
                d.go("finance", f"payments/{run_no}")
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/api/payment-runs/{run_no}/file")):
                    page.locator("#makeFile").click()
                page.locator("#runTabs-tab-file").click()  # the file reads as a table (account numbers masked)
                expect(page.locator("[data-run-file]")).to_contain_text("Payment no.")
            d.mark(12)
            d.sync()
            c.true(
                "orders wait for the bank before closing (block 13 R2)",
                all(
                    r[0] not in ("closed", "cancelled") and r[1] is None
                    for r in q("select status, closed_at from po")
                ),
            )
            pays = q("select no, supplier_code, amount from payment where run_no = :r order by no", r=run_no)
            c.same("one payment per supplier", sorted(r[1] for r in pays), sorted({r[1] for r in pos.values()}))
            out.notes.append("invoices: " + str(q("select no, supplier_code, status, invoice_date, due_date, paid_on from invoice order by no")))

            # ---------------------------------------------------------------- 13. the bank statement: paid, closed
            statement = folder / "statement.csv"
            statement.write_text(
                "date,utr,narration,debit,credit\n"
                + "".join(
                    f"{PAY_DAY},UTR{n:06d},NEFT {r[0]} BRIGHTWAVE,{money(r[2])},0.00\n" for n, r in enumerate(pays, 1)
                ),
                encoding="utf-8",
            )
            with d.step("finance", "chooses the bank's statement and clicks Import the bank statement") as page:
                page.locator("#stmtFile").set_input_files(str(statement))
                page.locator("#importStmt").click()
                last = page.locator("#appContent .fin-trail-card .rec-train > li").last  # the run's last stage reads Paid
                expect(last).to_contain_text("Paid")
            d.sync()
            with d.step("employee", "sees in the notifications that the orders are paid and closed") as page:
                d.go("employee", "my-work")
                page.locator("#notificationBellBtn").click()
                expect(page.locator(".notif-row", has_text="paid and closed").first).to_be_visible()
            d.mark(13)
            c.same("every invoice is paid", sorted({r[0] for r in q("select status from invoice")}), ["paid"])
            c.same("every order is closed", sorted({r[0] for r in q("select status from po")}), ["closed"])
            c.true(
                "every order carries its closure date and its lines closed (block 13 R2.4)",
                all(r[0] is not None for r in q("select closed_at from po"))
                and sorted({r[0] for r in q("select status from po_line where status <> 'cancelled'")}) == ["closed"],
            )

            # ---------------------------------------------------------------- 13. reconciliation: the service order's trace, nothing left open
            entries = [r[0] for r in q("select no from service_entry where po_no = :p order by no", p=house_po)]
            house_pay = [r[0] for r in pays if r[1] == house_supplier]
            with d.step(
                "finance", f"opens Reconciliation, Order trace; traces {house_po}: the service from request to payment"
            ) as page:
                d.go("finance", "reconciliation/trace")  # tracing one document has its own page
                page.locator("#traceNo").fill(house_po)
                page.locator("#traceGo").click()
                box = page.locator("#traceBox")
                expect(box).to_contain_text("Service entries")
                expect(box).to_contain_text("Restricted")  # Finance does not read the purchase request itself
                for no in (house_po, *entries, inv_house, *house_pay):
                    expect(box).to_contain_text(no)
            d.keep(13, "order trace")
            chain = demo_ui.api("GET", f"/api/trace/{house_po}", token("finance")).json()
            traced = {s["stage"]: [i["no"] for i in s["items"] if i.get("no")] for s in chain["stages"]}  # the request is restricted
            wanted_stages = {"request": [], "po": [house_po], "service_entry": entries, "invoice": [inv_house], "payment": house_pay}
            c.same(
                f"the trace of {house_po}: the request, the order, the requester's confirmation, the invoice, the payment "
                "(the trace also names the order's approval and acknowledgement and the payment run)",
                {k: traced.get(k) for k in wanted_stages},
                wanted_stages,
            )
            with d.step(
                "finance", f"opens Received not invoiced as of {PAY_DAY:%d %b %Y}: nothing is left open"
            ) as page:
                d.go("finance", "reconciliation")
                page.get_by_role("tab", name=re.compile(r"^Goods vs invoices")).click()  # as of the business day, which is PAY_DAY
                expect(page.locator("#grniBox")).to_contain_text("Every received line is invoiced, and every invoice is received.")
            d.keep(13, "received not invoiced")
            grni = demo_ui.api(
                "GET", f"/api/reconciliation/received-not-invoiced?as_of={PAY_DAY}", token("finance")
            ).json()
            # each line was invoiced at its order price for what was received: the laptop, five headsets, the service
            c.same(
                "received not invoiced and invoiced not received: both nothing",
                (Decimal(grni["not_invoiced"]), Decimal(grni["not_received"]), grni["lines"]),
                (Decimal(0), Decimal(0), []),
            )

            # ---------------------------------------------------------------- who did what
            def actors(*actions: str) -> set[str]:
                return {
                    str(r[0])
                    for r in q(
                        "select distinct actor_id from audit_event where action = any(:a) and actor_type = 'user'",
                        a=list(actions),
                    )
                }

            parts = {
                "received the goods": actors("grn.post"),
                "entered the invoices": actors("invoice.enter", "invoice.book"),
                "planned the run": actors("payment_run.propose"),
                "approved the run": actors("payment_run.approve"),
            }
            c.true("the audit log names who did each step", all(parts.values()), str(parts))
            # setting payment_run_single_signer=true and rule PAY-01 v2: a run up to Rs 5,00,000 is planned and signed by the
            # Finance Manager alone, so the run's planner and approver are one person; the receiver, the AP clerk and the payer
            # are three different people
            c.true(
                "receiver, AP clerk and payer are three different people (Finance plans and signs the run)",
                len({*parts["received the goods"], *parts["entered the invoices"], *parts["planned the run"]}) == 3
                and parts["planned the run"] == parts["approved the run"],
                str(parts),
            )
        except Exception as exc:  # noqa: BLE001 - a failed step is a finding with the step it stopped at
            verdict = "stopped"
            last = d.steps[-1]["did"] if d.steps else "the start"
            first_line = str(exc).splitlines()[0][:300] if str(exc) else ""
            out.find("high", f"brightwave: stopped after '{last}': {type(exc).__name__}: {first_line}")
            out.notes.append(traceback.format_exc(limit=5))
            for who, shown_page in d.pages.items():  # what each person's screen showed when it stopped
                try:
                    out.notes.append(f"{who} was looking at {shown_page.url}: {d.seen(shown_page)[:300]}")
                except Exception:  # noqa: BLE001, S110 - a closed page has nothing to show
                    pass
        serious = [x for x in d.problems if " 5" in x[:24] or "page error" in x or "console error" in x]
        if serious:
            out.find("medium", f"brightwave: the browser reported: {serious[:4]}; every refused request: {[x for x in d.problems if x not in serious][:6]}")
        if c.failed and verdict == "passed":
            verdict = "FAILED"
        d.write_transcript(c.facts, verdict)
        out.metrics["steps taken at screens"] = len(d.steps)
        out.metrics["plan steps shown"] = f"{len(d.flow)} of 13"
        out.metrics["checks passed / failed"] = f"{c.passed} / {c.failed}"
        d.close()
        browser.close()
    pin_today(TODAY)
    out.metrics["transcript and screenshots"] = "evals/results/journeys/brightwave.md"
    out.passed = out.passed and not any(f.severity in ("high", "medium") for f in out.findings)
    db.close()
    return out
