"""Exercise the supplier portal in Chromium with synthetic, intercepted responses.

Run from the worktree with python ui/js/portal/render-check.py.
Requires Playwright and its Chromium browser. No server or database is used.
"""

import re
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Page, Route, expect, sync_playwright

UI_ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "https://portal.test"
PREFIX = "/api/supplier-portal"
EMAIL = "portal@supplier.example"
TOKEN = "synthetic-supplier-session"  # noqa: S105 - intercepted browser fixture

RFQ_LINE = {
    "line_no": 1, "item_code": "ITEM-01", "description": "Valve body",
    "qty": "8.0000", "uom": "each", "need_by": "2026-12-12",
}
OPEN_RFQ = {
    "id": 1, "no": "RFQ-101", "revision": 1, "status": "open",
    "quote_cutoff_at": "2026-12-04T18:30:00+00:00", "lines": [RFQ_LINE],
}
PAST_RFQ = {**OPEN_RFQ, "id": 2, "no": "RFQ-90", "status": "closed"}
FILE_RFQ = {**OPEN_RFQ, "id": 3, "no": "RFQ-102"}

PO_LINE = {
    "line_no": 1, "item_code": "ITEM-01", "qty": "8.0000", "uom": "each",
    "unit_price": "80.50", "currency": "INR", "delivery_on": "2026-12-12",
}
ORDER = {"id": 1, "no": "PO-101", "version": 2, "status": "sent", "answer_status": "unanswered", "lines": [PO_LINE]}
PAYMENT = {
    "id": 1, "invoice_no": "INV-033", "status": "part_paid", "invoice_date": "2026-11-28",
    "gross_amount": "1200.00", "tds_deducted": "100.00", "currency": "INR", "net_paid": "500.00",
    "due_date": "2026-12-28", "paid_date": "2026-12-02",
    "payments": [{
        "transfer_amount": "500.00", "transfer_tds": "100.00", "net_paid": "500.00",
        "paid_date": "2026-12-02", "bank_reference": "SYNTHETIC-UTR", "currency": "INR",
    }],
}
PROFILE = {
    "supplier_code": "SUP-TEST",
    "name": "Synthetic Valve Works",
    "company_name": "Sample Buying Company",
    "contact_name": "Sample Contact",
    "contacts": [{"name": "Sample Contact", "role": "Accounts", "email": "p****@supplier.example", "phone": "555-0100"}],
    "bank": {"live_masked_account": "••••1234", "pending": None},
    "documents": [{"id": 1, "document_type": "pan", "expires_on": None, "verified": True}],
}


DASHBOARD_LISTS = {
    "quotes": {"id": 1, "no": "RFQ-101", "due_at": "2026-12-04T18:30:00+00:00"},
    "confirmations": {"id": 1, "no": "PO-101", "due_at": "2026-12-01", "status": "unanswered"},
    "changes": {"id": 2, "no": "PO-102", "due_at": "2026-12-01", "status": "unanswered"},
    "deliveries": {"id": 1, "no": "PO-101", "due_at": "2026-12-01", "lines": [
        {"line_no": 1, "item": "Valve body", "qty": "8.0000", "uom": "each", "due_at": "2026-12-01"},
    ]},
    "due": {"id": 1, "no": "INV-033", "due_at": "2026-12-01", "amount": "125500.25", "paid_amount": "500.00",
            "status": "part_paid"},
    "paid": {"id": 2, "no": "INV-034", "due_at": "2026-12-01", "amount": "500.00", "status": "paid"},
    "documents": {"id": 1, "document_type": "iso", "due_at": "2026-12-01", "status": "verified"},
    "bank": {"id": 1, "status": "pending", "submitted_at": "2026-12-01T04:00:00+00:00"},
}


def json_reply(route: Route, body: object, status: int = 200, headers: dict[str, str] | None = None) -> None:
    route.fulfill(status=status, json=body, headers={"Cache-Control": "no-store", **(headers or {})})


def page_of(*items: dict, next_after_id: int | None = None) -> dict:
    return {"items": items, "next_after_id": next_after_id}


class SyntheticPortal:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.drafts: dict[int, dict] = {}
        self.answers: dict[str, str] = {}
        self.write_key = ""
        self.rfq_unavailable = True
        self.empty = False
        self.expired = False
        self.company = None

    def respond(self, route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        if not path.startswith(PREFIX + "/"):
            asset = (UI_ROOT / path.lstrip("/")).resolve()
            if not asset.is_relative_to(UI_ROOT) or not asset.is_file():
                route.fulfill(status=404)
                return
            media = {".js": "text/javascript", ".css": "text/css"}.get(asset.suffix, guess_type(asset)[0])
            route.fulfill(path=asset, content_type=media)
            return

        path = path.removeprefix(PREFIX)
        method = request.method
        headers = request.all_headers()
        body = request.post_data_json if "application/json" in headers.get("content-type", "") else {}
        key = headers.get("idempotency-key")
        self.requests.append((method, path))
        if path in {"/auth/code", "/auth/verify"}:
            assert headers.get("authorization") is None
            assert {field: value for field, value in body.items() if field != "code"} == {
                "email": EMAIL, **({"company": self.company} if self.company else {}),
            }
            if path == "/auth/code":
                return json_reply(route, {"status": "accepted"}, 202)
            if body["code"] == "222222":
                return json_reply(route, {"detail": "Too many attempts", "code": "rate_limited"}, 429, {"Retry-After": "30"})
            if body["code"] != "123456":
                return json_reply(route, {"detail": "Invalid or expired code", "code": "invalid_code"}, 401)
            return json_reply(route, {"token": TOKEN, "expires_at": "2026-12-09T09:00:00+00:00"})

        assert headers.get("authorization") == f"Bearer {TOKEN}", (method, path)
        if method != "GET" and not path.endswith(("/viewed", "/read", "/search", "/quote-preview")):
            assert key, (method, path)
        if self.expired:
            return json_reply(route, {"detail": "Invalid or expired supplier session", "code": "invalid_session"}, 401)
        if path == "/auth/logout":
            route.fulfill(status=204)
        elif path == "/dashboard":
            actions = ("quotes", "confirmations", "changes", "deliveries", "documents")
            json_reply(route, {
                "supplier_name": PROFILE["name"], "as_of": "2026-12-01",
                "counts": dict.fromkeys(DASHBOARD_LISTS, 0 if self.empty else 1),
                "amounts": {"due": "0.00" if self.empty else "125500.25", "paid": "0.00" if self.empty else "500.00"},
                "bank_status": None if self.empty else "pending",
                "needs": [] if self.empty else [{"section": key, **DASHBOARD_LISTS[key]} for key in actions],
            })
        elif path.startswith("/dashboard/"):
            item = DASHBOARD_LISTS[path.removeprefix("/dashboard/")]
            json_reply(route, page_of() if self.empty else page_of(item))
        elif path == "/rfqs":
            if self.rfq_unavailable:
                self.rfq_unavailable = False
                return json_reply(route, {"detail": "Try again", "code": "unavailable"}, 503)
            if self.empty:
                return json_reply(route, page_of())
            if parse_qs(url.query).get("after_id") == ["1"]:
                return json_reply(route, page_of(PAST_RFQ, FILE_RFQ))
            return json_reply(route, page_of(OPEN_RFQ, next_after_id=1))
        elif path.endswith("/viewed"):
            route.fulfill(status=204)
        elif path in {"/rfqs/RFQ-101", "/rfqs/RFQ-90", "/rfqs/RFQ-102"}:
            rfq = {"/rfqs/RFQ-101": OPEN_RFQ, "/rfqs/RFQ-90": PAST_RFQ, "/rfqs/RFQ-102": FILE_RFQ}[path]
            quote = next((draft for draft in self.drafts.values() if draft["rfq_no"] == rfq["no"]), None)
            json_reply(route, {
                **rfq, "quote": quote,
                "delivery_place": {"name": "Sample Plant", "address": "1 Test Street"},
                "terms": {"quote_by": "2026-12-04", "payment": "Net 30", "delivery": "To Gate 2"},
            })
        elif path.endswith("/quote-preview"):
            prices = [line for line in body["lines"] if line["unit_price"] and line["gst_rate"] is not None
                      and line["price_includes_gst"] is not None]
            amounts = {"81.50": ("652.00", "117.36", "769.36"), "79.25": ("634.00", "114.12", "748.12")}
            base, gst, total = amounts.get(prices[0]["unit_price"], (None, None, None)) if prices else (None, None, None)
            json_reply(route, {"lines": [{"line_no": 1, "amount": base}] if base else [],
                               "taxable": base, "gst": gst, "total": total})
        elif path == "/rfqs/RFQ-101/quotes":
            assert body == {"rfq_revision": 1, "lines": [{
                "line_no": 1, "qty": "8", "unit_price": "81.50", "currency": "INR",
                "gst_rate": "18", "price_includes_gst": False, "delivery_on": "2026-12-10",
            }], "valid_until": "2026-12-31", "remarks": "Packed in crates."}
            if not self.write_key:
                self.write_key = key
                self.drafts[51] = self.make_draft(51, "RFQ-101", body["lines"])
                self.drafts[51].update(valid_until=body["valid_until"], remarks=body["remarks"])
                return json_reply(route, {"detail": "The connection was interrupted", "code": "unavailable"}, 503)
            assert self.write_key == key, "A retry with the same fields must reuse the write key"
            json_reply(route, self.drafts[51], 201)
        elif path == "/rfqs/RFQ-102/quotes":
            self.check_upload(route, [("rfq_revision", "1"), ("remarks", "File quote.")])
            self.drafts[52] = {
                **self.make_draft(52, "RFQ-102", [{
                    "line_no": 1, "qty": "8", "unit_price": "81.50", "currency": "INR", "gst_rate": "18",
                    "price_includes_gst": False, "delivery_on": None,
                }]),
                "remarks": "File quote.",
                "evidence": [{"line_no": 1, "field": "unit_price", "token": "81.50", "locator": "page 1"}],
            }
            json_reply(route, self.drafts[52], 201)
        elif path in {"/quotes/51", "/quotes/52"}:
            draft = self.drafts[int(path.split("/")[-1])]
            if method == "PUT":
                assert body["revision"] == draft["revision"]
                assert body["lines"][0]["unit_price"] == "79.25"
                assert body["valid_until"] == "2027-01-05" and body["remarks"] == "Crates included."
                draft.update(revision=draft["revision"] + 1, lines=body["lines"],
                             valid_until=body["valid_until"], remarks=body["remarks"])
            json_reply(route, draft)
        elif path == "/quotes/51/submit":
            assert body == {"revision": 2}
            self.drafts[51].update(revision=3, status="submitted", quote_id="QT-501")
            json_reply(route, {
                "quote_id": "QT-501", "rfq_no": "RFQ-101", "status": "submitted",
                "valid_until": "2027-01-05", "remarks": "Crates included.",
                "lines": [{"line_no": 1, "qty": "8.0000", "unit_price_ex_gst": "79.25", "currency": "INR"}],
            })
        elif path == "/orders":
            json_reply(route, page_of() if self.empty else page_of(*(self.order(n) for n in range(101, 104))))
        elif path == "/orders/PO-101/versions/2/pdf":
            assert headers["accept"] == "application/pdf"
            route.fulfill(body=b"%PDF-1.4\nissued fixture\n%%EOF", content_type="application/pdf")
        elif path.startswith("/orders/"):
            number = int(path.split("/")[2].removeprefix("PO-"))
            order = self.order(number)
            if method == "GET":
                json_reply(route, order)
            else:
                self.answer(route, order, number, body)
        elif path == "/payments":
            json_reply(route, page_of() if self.empty else page_of(PAYMENT))
        elif path == "/payments/summary":
            json_reply(route, {"fy": "2026-27", "on_hold": 0, "next_date": None,
                               "next_amount": None, "paid_this_year": "500.00"})
        elif path == "/messages/1/thread":
            json_reply(route, [])
        elif path == "/messages":
            json_reply(route, {"items": [{
                "id": 1, "subject": "Order PO-101", "from_addr": "buyer@company.example",
                "sent_at": "2026-12-01T09:00:00+05:30", "unread": False, "attachment_count": 0,
            }], "next_before_id": None})
        elif path == "/messages/1":
            json_reply(route, {
                "id": 1, "subject": "Order PO-101", "from_addr": "buyer@company.example",
                "sent_at": "2026-12-01T09:00:00+05:30", "unread": False, "recipients": [EMAIL],
                "linked_type": "po", "linked_id": "PO-101",
                "body_text": "Delivery instructions are on your order.", "attachments": [],
            })
        elif path == "/details":
            json_reply(route, PROFILE)
        elif path == "/details/bank":
            self.check_upload(route, [("account_no", "000008765432"), ("ifsc", "TEST0000123"), ("proof_type", "bank_letter")])
            json_reply(route, self.submission("bank", 10), 201)
        elif path == "/details/documents":
            self.check_upload(route, [("document_type", "iso"), ("expires_on", "2027-03-31")])
            submission = {**self.submission("document", 11), "document_type": "iso", "expires_on": "2027-03-31"}
            json_reply(route, submission, 201)
        else:
            raise AssertionError(f"Unexpected API request {method} {path}")

    @staticmethod
    def make_draft(identity: int, rfq: str, lines: list[dict]) -> dict:
        return {
            "id": identity, "rfq_no": rfq, "rfq_revision": 1, "revision": 1,
            "status": "needs_review", "lines": lines, "issues": [], "evidence": [],
            "quote_id": None, "valid_until": None, "remarks": None,
        }

    @staticmethod
    def submission(kind: str, identity: int) -> dict:
        return {"id": identity, "kind": kind, "revision": 1, "status": "pending", "submitted_at": "2026-12-01T08:00:00+00:00"}

    @staticmethod
    def check_upload(route: Route, fields: list[tuple[str, str]]) -> None:
        request = route.request
        assert request.headers["content-type"].startswith("multipart/form-data;")
        content = request.post_data_buffer
        assert b"filename=\"sample.pdf\"" in content
        for name, value in fields:
            assert f'name="{name}"\r\n\r\n{value}\r\n'.encode() in content

    def order(self, number: int) -> dict:
        no = f"PO-{number}"
        return {
            **ORDER, "id": number, "no": no, "answer_status": self.answers.get(no, "unanswered"),
            "pdf_url": f"{PREFIX}/orders/{no}/versions/2/pdf" if number == 101 else None,
        }

    def answer(self, route: Route, order: dict, number: int, body: dict) -> None:
        expected_answer = {101: "change", 102: "accept", 103: "decline"}[number]
        assert body["po_version"] == 2
        assert body["answer"] == expected_answer
        assert body["reason"] == {101: "New schedule", 102: None, 103: "Out of stock"}[number]
        changes = body["changes"]
        assert changes == ([
            {"line_no": 1, "field": "delivery_on", "value": "2026-12-14"},
            {"line_no": 1, "field": "qty", "value": "7.50"},
            {"line_no": 1, "field": "unit_price", "value": "82.00"},
        ] if number == 101 else [])
        status = {101: "change_pending", 102: "accepted", 103: "declined"}[number]
        self.answers[order["no"]] = status
        json_reply(route, {"po_no": order["no"], "po_version": 2, "status": status, "case_id": 3 if number == 101 else None})


def no_sideways_scroll(page: Page) -> None:
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def sign_in(page: Page) -> None:
    expect(page.locator("#portalSignIn input")).to_have_count(1)
    page.get_by_label("Email", exact=True).fill(EMAIL)
    page.get_by_role("button", name="Send code").click()
    expect(page.get_by_role("heading", name="Enter your code")).to_be_visible()
    for code, message in (("000000", "wrong or has expired"), ("222222", "Try again in 30 seconds")):
        page.get_by_label("Email code").fill(code)
        page.get_by_role("button", name="Sign in", exact=True).click()
        expect(page.get_by_text(message, exact=False)).to_be_visible()
    page.get_by_label("Email code").fill("123456")
    page.get_by_role("button", name="Sign in", exact=True).click()
    expect(page.get_by_role("navigation", name="Supplier portal")).to_be_visible()
    expect(page.get_by_role("heading", name="Welcome, Sample")).to_be_visible()
    expect(page.locator("#portalCompany")).to_have_text(PROFILE["company_name"])


def exercise_dashboard(page: Page) -> None:
    expect(page.get_by_role("heading", name="Needs your attention")).to_be_visible()
    expect(page.get_by_role("link", name="Quote RFQ-101")).to_have_attribute("href", "#/rfqs/RFQ-101")
    expect(page.get_by_role("link", name="Review changes PO-102")).to_have_attribute("href", "#/orders/PO-102")
    expect(page.get_by_text("₹1,25,500", exact=False)).to_be_visible()
    for section, reference in zip(DASHBOARD_LISTS, (
        "RFQ-101", "PO-101", "PO-102", "PO-101", "INV-033", "INV-034", "ISO certificate", "Bank details",
    ), strict=True):
        page.locator(f'[data-dashboard] a[href="#/dashboard/{section}"]').click()
        expect(page.get_by_text(reference, exact=section != "deliveries")).to_be_visible()
        if section == "due":
            expect(page.get_by_text("1 Dec 2026", exact=True)).to_be_visible()
        no_sideways_scroll(page)
        page.get_by_role("navigation").get_by_role("link", name="Dashboard", exact=True).click()
    page.get_by_role("navigation").get_by_role("link", name="RFQs", exact=True).click()


def exercise_rfqs(page: Page, upload: dict) -> None:
    expect(page.get_by_text("Could not load RFQs")).to_be_visible()
    page.get_by_role("button", name="Try again").click()
    rfq = page.get_by_role("button", name=re.compile(r"RFQ-101$"))
    expect(rfq).to_be_visible()
    page.get_by_role("button", name="Load more").click()
    expect(page.get_by_role("button", name=re.compile(r"RFQ-102$"))).to_be_visible()
    page.locator('[data-rfq-filter="closed"]').click()
    expect(page.get_by_role("button", name=re.compile(r"RFQ-90$"))).to_be_visible()
    page.locator('[data-rfq-filter="open"]').click()
    rfq.click()
    expect(page).to_have_url(ORIGIN + "/portal.html#/rfqs/RFQ-101")
    expect(page.get_by_role("button", name="Prepare quote")).to_be_visible()
    expect(page.get_by_text("Quote cutoff", exact=False)).to_be_visible()
    expect(page.get_by_text("Valve body", exact=False).first).to_be_visible()
    for term in ("Net 30", "To Gate 2", "12 Dec 2026"):
        expect(page.get_by_text(term, exact=True)).to_be_visible()
    expect(page.get_by_text("Sample Plant", exact=False)).to_be_visible()
    page.get_by_label("Unit price (₹)", exact=True).fill("81.50")
    page.get_by_label("GST rate (%)", exact=True).fill("18")
    page.get_by_label("Price includes GST").select_option("no")
    page.get_by_label("Delivery date", exact=True).fill("2026-12-10")
    page.get_by_label("Valid until").fill("2026-12-31")
    page.get_by_label("Remarks").fill("Packed in crates.")
    expect(page.locator("[data-quote-total]")).to_contain_text("₹769.36")
    no_sideways_scroll(page)
    page.get_by_role("button", name="Save draft").click()
    expect(page.get_by_text("The connection was interrupted")).to_be_visible()
    page.get_by_role("button", name="Save draft").click()
    expect(page.get_by_text("Draft saved.", exact=True)).to_be_visible()
    page.reload()
    expect(page.get_by_label("Remarks")).to_have_value("Packed in crates.")
    page.get_by_label("Unit price (₹)", exact=True).fill("79.25")
    page.get_by_label("Valid until").fill("2027-01-05")
    page.get_by_label("Remarks").fill("Crates included.")
    page.get_by_role("button", name="Save draft").click()
    expect(page.get_by_text("Draft saved.", exact=True)).to_be_visible()
    page.get_by_role("button", name="Submit quote").click()
    expect(page.get_by_text("Quote QT-501 was sent to the buyer.")).to_be_visible()
    expect(page.get_by_text("₹79.25")).to_be_visible()
    no_sideways_scroll(page)
    page.reload()
    expect(page.get_by_text("Quote QT-501 was sent to the buyer.")).to_be_visible()
    expect(page.get_by_text("Crates included.")).to_be_visible()
    page.goto(ORIGIN + "/portal.html#/rfqs/RFQ-102")
    page.get_by_text("Read a quote file", exact=True).click()
    page.get_by_label("Quote file", exact=False).set_input_files(upload)
    page.get_by_label("Remarks").fill("File quote.")
    page.get_by_role("button", name="Read file into a draft").click()
    expect(page.get_by_text("Draft ready. Check the values from the file.")).to_be_visible()
    expect(page.get_by_label("Unit price (₹)", exact=True)).to_have_value("81.50")
    page.get_by_text("Values read from the file").click()
    expect(page.get_by_text("page 1", exact=True)).to_be_visible()


def exercise_orders(page: Page) -> None:
    page.get_by_role("navigation").get_by_role("link", name="Purchase Orders").click()
    expect(page.get_by_role("heading", name="Purchase Orders")).to_be_visible()
    for number, answer, status in ((101, "change", "Change under review"), (102, "accept", "Accepted"), (103, "decline", "Declined")):
        page.get_by_role("button", name=re.compile(f"PO-{number}$")).click()
        page.get_by_role("link", name="Open full page").click()
        expect(page.get_by_role("heading", name="Delivery Schedule")).to_be_visible()
        if number == 101:
            with page.expect_download() as downloaded:
                page.get_by_role("button", name="Download order PDF").click()
            assert downloaded.value.suggested_filename == "PO-101-v2.pdf"
        page.get_by_label("Answer", exact=True).select_option(answer)
        if answer == "change":
            page.get_by_label("New delivery date").fill("2026-12-14")
            page.get_by_label("New quantity").fill("7.50")
            page.get_by_label("New unit price", exact=False).fill("82.00")
            page.get_by_label("Reason").fill("New schedule")
        elif answer == "decline":
            page.get_by_label("Reason").fill("Out of stock")
        page.get_by_role("button", name="Send answer").click()
        expect(page.locator("#toastHost")).to_contain_text("response sent")
        expect(page.get_by_text(status, exact=True).first).to_be_visible()
        no_sideways_scroll(page)
        page.get_by_role("navigation").get_by_role("link", name="Purchase Orders").click()


def exercise_account(page: Page, upload: dict) -> None:
    page.get_by_role("link", name="Payment Status").click()
    expect(page.get_by_text("INV-033")).to_be_visible()
    expect(page.get_by_text("Part paid")).to_be_visible()
    expect(page.get_by_text("₹1,200", exact=True)).to_be_visible()
    page.locator('[data-payment-list] [data-row-open]').filter(has_text="INV-033").click()
    expect(page.get_by_role("dialog").get_by_text("₹1,200", exact=True)).to_be_visible()
    expect(page.get_by_role("dialog").get_by_text("SYNTHETIC-UTR", exact=True)).to_be_visible()
    page.get_by_role("link", name="Open full page").click()
    expect(page.get_by_text("SYNTHETIC-UTR", exact=True)).to_be_visible()
    no_sideways_scroll(page)
    page.get_by_role("link", name="Supplier Profile").click()
    expect(page.get_by_role("heading", name="Synthetic Valve Works")).to_be_visible()
    expect(page.get_by_text("••••1234", exact=True)).to_be_visible()
    expect(page.get_by_text("p****@supplier.example", exact=True)).to_be_visible()
    page.get_by_text("Submit new bank details", exact=True).click()
    page.get_by_label("New account number").fill("000008765432")
    page.get_by_label("IFSC", exact=True).fill("test0000123")
    page.get_by_label("Proof type").select_option("bank_letter")
    page.get_by_label("Proof file", exact=False).set_input_files(upload)
    page.get_by_role("button", name="Send for verification").click()
    expect(page.get_by_text("Bank details sent for review.")).to_be_visible()
    expect(page.get_by_text("••••1234", exact=True)).to_be_visible()
    expect(page.get_by_label("New account number")).to_have_value("")
    page.get_by_text("Submit a document", exact=True).click()
    page.get_by_label("Document type").select_option("iso")
    page.get_by_label("Expiry date", exact=False).fill("2027-03-31")
    page.get_by_label("Document file", exact=False).set_input_files(upload)
    page.get_by_role("button", name="Send for review").click()
    expect(page.get_by_text("Document sent for review.")).to_be_visible()
    expect(page.get_by_text("ISO certificate", exact=True).first).to_be_visible()
    expect(page.get_by_text("31 Mar 2027", exact=True)).to_be_visible()
    no_sideways_scroll(page)


def exercise_messages(page: Page) -> None:
    page.get_by_role("navigation").get_by_role("link", name="Messages").click()
    page.get_by_role("button", name=re.compile(r"PO-101")).click()
    if page.viewport_size["width"] <= 800:
        panel = page.get_by_role("dialog")
        expect(panel.get_by_text("Delivery instructions are on your order.")).to_be_visible()
        panel.get_by_role("link", name="Open full page").click()
    else:
        expect(page.locator("[data-inbox-record]").get_by_text("Delivery instructions are on your order.")).to_be_visible()
        expect(page.locator('[data-email="1"][aria-current="true"]')).to_be_visible()
    expect(page).to_have_url(ORIGIN + "/portal.html#/messages/1")
    expect(page.locator('[data-inbox-record] a[href="#/orders/PO-101"]')).to_be_visible()
    expect(page.get_by_role("link", name="Back to messages")).to_be_visible()
    page.get_by_role("link", name="Back to messages").click()
    expect(page.get_by_role("heading", name="Messages")).to_be_visible()
    no_sideways_scroll(page)


def exercise(browser, width: int, theme: str) -> None:
    api = SyntheticPortal()
    upload = {"name": "sample.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4\nsynthetic fixture"}
    page = browser.new_page(viewport={"width": width, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/*", lambda route: api.respond(route) if route.request.url.startswith(ORIGIN + "/") else route.abort())
    page.add_init_script("sessionStorage.setItem('p2p.access', 'synthetic-employee-session')")
    page.add_init_script(f"if (!localStorage.getItem('procureos_theme')) localStorage.setItem('procureos_theme', '{theme}')")
    page.goto(ORIGIN + "/portal.html")
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    opposite = "light" if theme == "dark" else "dark"
    page.get_by_role("button", name=f"Switch to {opposite} theme").click()
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", opposite)
    page.get_by_role("button", name=f"Switch to {theme} theme").click()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    expect(page.get_by_role("navigation")).to_be_hidden()
    expect(page.get_by_role("link", name="Staff sign-in")).to_have_attribute("href", "/")
    no_sideways_scroll(page)
    sign_in(page)
    exercise_dashboard(page)
    exercise_rfqs(page, upload)
    exercise_orders(page)
    exercise_account(page, upload)
    exercise_messages(page)

    api.empty = True
    for menu, text in (("RFQs", "No open RFQs"), ("Purchase Orders", "No purchase orders yet"),
                       ("Payment Status", "No payment updates yet")):
        page.get_by_role("navigation").get_by_role("link", name=menu, exact=True).click()
        expect(page.get_by_text(text, exact=True)).to_be_visible()
    page.get_by_role("button", name="Sign out").click()
    expect(page.get_by_role("navigation")).to_be_hidden()
    expect(page.get_by_text("You’re signed out.")).to_be_visible()
    assert ("POST", "/auth/logout") in api.requests

    api.company = "apex"
    page.goto(ORIGIN + "/portal.html?company=apex")
    sign_in(page)
    expect(page.get_by_text("No action needed", exact=True)).to_be_visible()
    api.expired = True
    page.get_by_role("link", name="Supplier Profile").click()
    expect(page.get_by_text("Your session has ended.", exact=False)).to_be_visible()
    expect(page.get_by_role("navigation")).to_be_hidden()
    assert errors == [], errors

    page.close()


def main() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for theme in ("light", "dark"):
            for width in (390, 1440):
                exercise(browser, width, theme)
        browser.close()
    print("Supplier portal synthetic render checks passed in light and dark at 390 px and 1440 px.")


if __name__ == "__main__":
    main()
