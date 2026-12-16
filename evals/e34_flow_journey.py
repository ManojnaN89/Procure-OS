"""E34: the whole application, as a person meets it: the main demo company (Apex Pumps, `apex`), its eleven logins, a real
browser, the demo script followed to the letter from "Check stock levels" to a paid invoice, then every role guide followed as a brand-new
user, and every screen of every role swept for errors, overflow and raw codes at laptop and phone width.

What is checked is what a person would notice: the right work shows up for the right person, the screens say what the guide
says they say, every figure the decisions used equals an independent calculation from the dataset's own files, the people
who must differ do differ, and nothing the browser reports is left over.
"""

import json
import os
import re
import sys
import tempfile
import traceback
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import block1
import demo_ui
import env
import lib
import roster
import yaml
from lib import Outcome
from sqlalchemy import text

sys.path.insert(0, str(lib.ROOT / "tests"))
import invoice_documents as docs  # noqa: E402

ID = "E34"
# Block 13 (spec 10.1): orders wait for the bank and close on settlement, with closed_at and closed lines (D-12).
TITLE = (
    "The whole application for a real user: the demo script from low stock to a paid invoice in a browser, every role "
    "guide followed as a new user, and every screen swept for errors, overflow and raw codes"
)
REQUIREMENT = (
    "Phase 1 acceptance: the flow works end to end for real people at real screens; a new user completes their first task "
    "from the guide; no screen shows an error, a blank panel, a raw code or sideways scrolling"
)

TODAY = date(2026, 11, 6)
PAY_DAY = date(2026, 12, 21)  # after every invoice of the run is due
CENT = Decimal("0.01")
RESULTS = lib.ROOT / "evals" / "results" / "journeys"
GUIDES = lib.ROOT / "docs" / "guides"
DOMAIN = "apexpumps.example"
EMAILS = {  # key -> login; the key is the part before the @
    key: f"{key}@{DOMAIN}"
    for key in (
        "production", "operations", "planthead", "director", "purchasemanager", "buyer", "store", "quality", "ap", "finance", "admin",
    )
}  # fmt: skip
NAMES = {
    "production": "Production Manager",
    "operations": "Operations",
    "planthead": "Plant Head",
    "director": "Director",
    "purchasemanager": "Purchase Manager",
    "buyer": "Buyer",
    "store": "Storekeeper",
    "quality": "Quality Inspector",
    "ap": "AP Executive",
    "finance": "Finance Manager",
    "admin": "System Administrator",
}
GUIDE_OF = {  # key -> (guide, the heading of the first task that role does from it); the director only uses a link
    "production": ("requester", ""),
    "planthead": ("approver", "Approve a request"),
    "purchasemanager": ("approver", "Approve an order"),
    "buyer": ("buyer", ""),
    "store": ("store", ""),
    "quality": ("quality", ""),
    "ap": ("ap-clerk", ""),
    "finance": ("finance", ""),
    "admin": ("admin", ""),
}
WANTED = [  # the production need on the form: it includes the shelf stock the store will set aside first
    ("RM-08", 170, "Winding wire for the December pumps"),
    ("RM-07", 590, "Seals for the 1 HP pumps"),
    ("RM-03", 290, "Impellers for the 1 HP pumps"),
]
# Requests of Rs 50,000 or less approve themselves (REQ-01 v2, owner 9 Dec), so the seals and the impellers are asked for in
# quantities that put each request above it (530 seals at 95.00, 230 impellers at 220.00, after the 60 each on the shelf):
# the plant head decides them. What is bought of each item, filled in when the requests are raised:
BOUGHT: dict[str, Decimal] = {}


def first_delivery() -> Decimal:
    """The impellers arrive in two deliveries: about 60 percent first, the rest after."""
    return (BOUGHT["RM-03"] * Decimal("0.6")).to_integral_value()

BELT_REPLY = ("SUP-006", "205")  # the only spares supplier answers the V-belt quotation request by email
SEAL_QUOTES = {"SUP-002": "94", "SUP-001": "99", "SUP-003": "97"}  # typed in by the buyer
COPPER_QUOTES = {"SUP-003": "860", "SUP-005": "915", "SUP-001": "930"}
ASKED = 3  # suppliers asked for a quotation (the platform's default `rfq_supplier_count`)
BANK_CHARGE = ("CHG000001", "NEFT CHARGES INCL GST", Decimal("17.70"))  # on the bank statement; no payment fits it
STATEMENT_EXTRA = Decimal("1180")  # the impeller supplier's statement carries freight of 1,000 plus GST we never booked
PROFILE = yaml.safe_load((lib.ROOT / "datagen" / "catalog" / "apex" / "company.yaml").read_text(encoding="utf-8"))


def money(value: Decimal | int | str) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def on_screen(value: Decimal) -> str:
    """An amount as the main interface writes it (formatCurrency): whole rupees without paise, else two decimals."""
    shown = rupees(value)
    return shown[:-3] if shown.endswith(".00") else shown


def rupees(value: Decimal) -> str:
    """How an amount is written on the screens: Indian digit grouping, two decimals (the part that matters here: the digits)."""
    whole, _, frac = f"{money(value):f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", head)
    return f"{head + ',' if head else ''}{tail}.{frac}"


class Queue:
    """A scripted model for the assistant: each turn is the next answer in the line. Never a real model."""

    def __init__(self, *turns: str) -> None:
        self.turns = list(turns)

    def chat(
        self, model: str, messages: Any, *, temperature: float, max_tokens: int, json_output: bool, **kw: Any
    ) -> Any:
        from p2p.ai_steps.adapters import RawResponse

        return RawResponse(self.turns.pop(0), 100, 20, "stop")


class Journey(demo_ui.Demo):
    """A demo run that also remembers which words each role has seen on its screens (to hold the guides to account)."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.seen_words: dict[str, set[str]] = {}

    def step(self, key: str, what: str) -> Any:  # type: ignore[override]
        parent = super().step(key, what)
        outer = self

        class Wrapped:
            def __enter__(self) -> Any:
                return parent.__enter__()

            def __exit__(self, *exc: Any) -> Any:
                try:
                    outer.collect(key)
                finally:
                    return parent.__exit__(*exc)

        return Wrapped()

    SEEN_JS = r"""() => { if (window.__seen) return; window.__seen = new Set();
      const norm = (t) => (t || "").replace(/\s+/g, " ").trim().toLowerCase();
      const grab = () => {
        document.querySelectorAll("button, a, .btn, .tab, th, h1, h2, h3, .panel-title, label, .badge, .sidebar-label").forEach((e) => {
          const t = norm(e.innerText); if (t && t.length < 120) window.__seen.add(t); });
        // and every line of text the screen shows: a state such as 'blocked' is read in a pill or a sentence, not clicked
        const area = document.querySelector("#appContent, main");
        if (area) area.innerText.split("\n").forEach((l) => { const t = norm(l); if (t && t.length < 400) window.__seen.add(t); });
      };
      const start = () => { grab(); new MutationObserver(grab).observe(document.documentElement, { childList: true, subtree: true, characterData: true }); };
      if (document.documentElement) start(); else document.addEventListener("DOMContentLoaded", start); }"""

    def sign_in(self, key: str, email: str, who: str) -> Any:
        page = super().sign_in(key, email, who)
        self.contexts[key].add_init_script("(" + self.SEEN_JS + ")()")
        page.evaluate(self.SEEN_JS)
        return page

    def collect(self, key: str) -> None:
        page = self.pages.get(key)
        if page is None:
            return
        try:
            words = page.evaluate("() => Array.from(window.__seen || [])")
        except Exception:  # noqa: BLE001 - a page that is gone has nothing to add
            return
        self.seen_words.setdefault(key, set()).update(str(w) for w in words)


def demo_ui_live_day(db: Any) -> date:
    from p2p.platform import tenants  # noqa: PLC0415

    slug = tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    with tenants.control_engine().connect() as c:
        return c.execute(
            text(
                "select s.at::date from tenant_state_change s join tenant t on t.id = s.tenant_id "
                "where t.slug = :s and s.to_state = 'live' order by s.at limit 1"
            ),
            {"s": slug},
        ).scalar_one()


def guide_labels(slug: str, hint: str = "") -> tuple[str, list[str]]:
    """The first task of a role guide (or the section whose heading starts with `hint`): the heading, and every bold name in
    its steps, as the guide writes them."""
    source = (GUIDES / f"{slug}.md").read_text(encoding="utf-8")
    sections = re.split(r"^## ", source, flags=re.M)[1:]
    for section in sections:
        heading, _, body = section.partition(chr(10))
        if hint and not heading.strip().lower().startswith(hint.lower()):
            continue
        if not hint and heading.strip().lower().startswith("what you see"):
            continue
        return heading.strip(), [m.strip(" …").rstrip(".") for m in re.findall(r"\*\*(.+?)\*\*", body)]
    return "", []


def run(ctx: Any) -> Outcome:
    env.forget_tenants("e34")  # left by an earlier run that stopped half way
    try:
        return _run(ctx)
    finally:
        env.forget_tenants("e34")


def _run(ctx: Any) -> Outcome:
    import logging

    import httpx
    from playwright.sync_api import expect, sync_playwright
    from sqlalchemy.orm import Session

    from p2p.ai_steps.gateway import Gateway
    from p2p.config import get_settings
    from p2p.formulas.calendar import pin_today
    from p2p.platform import demo, emails, mailbox, routing, ui_api, worker
    from p2p.sourcing import replies

    logging.getLogger("asyncio").setLevel(logging.CRITICAL)
    expect.set_options(timeout=20_000)
    out = Outcome(True)

    from e30_demo_runs import (
        MODEL,
        RoundedSpec,
        click_post,
        decide_in_approvals,
        invoice_answer,
        model_gateway,
        script_the_explainer,
    )

    from p2p.platform import tenants

    with tenants.control_engine().begin() as conn:  # jobs the evals before this one left queued are not ours to run
        conn.execute(text("delete from job"))
    os.environ["PUBLIC_BASE_URL"] = demo_ui.URL  # the links in emails point at the app this eval serves
    get_settings.cache_clear()
    demo_ui.RESULTS = RESULTS
    demo_ui.lib.PASSWORD = demo.DEV_PASSWORD
    pin_today(TODAY)

    folder = Path(tempfile.mkdtemp(prefix="e34_"))
    slug = env.slug("e34")
    demo.ensure_dataset(folder / "dataset", demo.company("apex"))
    roster.patch(folder / "dataset")  # the journey acts as ten people; the four-role Apex has five
    made = demo.reset_company(roster.company(demo), folder / "dataset", credentials=None, slug=slug)
    out.metrics["people / master rows loaded"] = f"{len(made.logins)} / {made.report.rows_loaded if made.report else 0}"
    dataset = folder / "dataset"
    db = Session(routing.engine_for(slug))
    box = lib.capture_mail()
    world = SimpleNamespace(db=db, slug=slug)
    c = demo_ui_checks(out)

    items = {r["code"]: r for r in lib.rows("master", "item", dataset)}
    suppliers = {r["code"]: r for r in lib.rows("master", "supplier", dataset)}
    contacts = {
        r["supplier_code"]: r["email"]
        for r in lib.rows("master", "supplier_contact", dataset)
        if r["is_primary"] == "true"
    }
    plant_gstin = lib.rows("master", "gst_registration", dataset)[0]["gstin"]
    prices = lib.rows("master", "price_record", dataset)
    rules = lib.rows("master", "approval_rule", dataset)
    names_by_designation = {u["designation"]: u["name"] for u in lib.rows("master", "user", dataset)}
    approved_for = lib.rows("master", "supplier_category", dataset)
    plan = {r["item_code"]: r for r in lib.rows("master", "item_location", dataset)}
    on_hand = {r["item_code"]: Decimal(r["qty"]) for r in lib.rows("master", "stock_opening", dataset)}
    for m in lib.rows("history", "stock_movement", dataset):  # the stock history, replayed
        sign = 1 if m["type"] in ("receipt", "transfer_in", "adjust") else -1
        on_hand[m["item_code"]] = on_hand.get(m["item_code"], Decimal(0)) + sign * Decimal(m["qty"])
    belts_qty = Decimal(plan["SP-01"]["max_qty"]) - on_hand["SP-01"]  # up to the maximum

    def chain(document: str, value: Decimal) -> str:
        for r in rules:
            if r["document"] == document and Decimal(r["min_value"]) <= value <= Decimal(r["max_value"]):
                return r["approver_chain"]
        return "?"

    def rate(item: str) -> Decimal:
        it = items[item]
        changed = it["gst_rate_change_date"] and date.fromisoformat(it["gst_rate_change_date"]) <= TODAY
        return Decimal(it["gst_rate_after"] if changed else it["gst_rate_before"])

    def asked_for(category: str, codes: list[str]) -> list[str]:
        """Suppliers approved for the category, those with prices for the items first, then by code."""
        approved = sorted(s["supplier_code"] for s in approved_for if s["category_code"] == category)
        priced = {s: sum(1 for p in prices if p["supplier_code"] == s and p["item_code"] in codes) for s in approved}
        return sorted(sorted(approved, key=lambda s: (-priced[s], s))[:ASKED])

    def q(sql: str, **params: Any) -> list[Any]:
        db.rollback()
        rows = list(db.execute(text(sql), params).all())
        db.rollback()  # never leave a transaction open while the app under test is working
        return rows

    def one(sql: str, **params: Any) -> Any:
        return q(sql, **params)[0][0]

    tokens: dict[str, dict[str, str]] = {}

    def person(key: str) -> str:
        """The name of the person of the organisation behind a login, as the screens write it."""
        return str(one("select name from org_user where email = :e", e=EMAILS[key]))

    def token(key: str) -> dict[str, str]:
        if key not in tokens:
            r = httpx.post(
                f"{demo_ui.URL}/api/auth/login", json={"email": EMAILS[key], "password": demo.DEV_PASSWORD}, timeout=30
            )
            tokens[key] = {"Authorization": "Bearer " + r.json()["access_token"]}
        return tokens[key]

    def refused(key: str, method: str, path: str, body: dict[str, Any] | None = None) -> None:
        r = demo_ui.api(method, path, token(key), json=body or {})
        c.true(f"{NAMES[key]} is refused {method} {path} ({r.status_code})", r.status_code in (403, 409, 422))

    def work() -> None:
        db.commit()
        for _ in range(60):
            if not worker.run_once():
                break
        db.rollback()

    def supplier_mails(**where: str) -> list[dict[str, Any]]:
        known = {v.lower() for v in contacts.values()}
        return [m for m in box.sent if m["to"].lower() in known and all(v in m[k] for k, v in where.items())]

    def mails_to(key: str, **where: str) -> list[dict[str, Any]]:
        return [m for m in box.sent if m["to"].lower() == EMAILS[key] and all(v in m[k] for k, v in where.items())]

    verdict = "passed"
    steps_total = 0
    with demo_ui.Site(), sync_playwright() as p:
        browser = p.chromium.launch()
        d = Journey("journey", TITLE, world, box, browser)
        ui_api.use_gateway(model_gateway())
        try:
            for key in EMAILS:
                d.sign_in(
                    key, EMAILS[key], f"{names_by_designation.get(NAMES[key], NAMES[key])}, {NAMES[key]} ({key}@)"
                )

            # ---------------------------------------------------------------- 1. the buyer checks the stock levels
            with d.step("buyer", "opens Requests: nothing yet, and says what to do next") as page:
                d.go("buyer", "requisitions")
                expect(page.locator("#tableWrap")).to_contain_text("No requests yet")
                expect(page.locator("#replenishBtn")).to_be_visible()  # what to do next: Check stock levels (no explanatory text since the redesign)
            belts_value = money(belts_qty * Decimal(items["SP-01"]["standard_price"]))
            with d.step("buyer", "clicks Check stock levels: a preview, nothing is created yet") as page:
                page.locator("#replenishBtn").click()
                panel = page.locator("#replenishPanel")
                expect(panel).to_contain_text(
                    re.compile(
                        rf"1 item at or below their reorder point would become\s+1 request, about ₹{rupees(belts_value)[:-3]}"
                    )
                )
                expect(panel).to_contain_text("1 approves automatically")
            c.same("no request exists after the preview", one("select count(*) from request"), 0)
            with d.step("buyer", "clicks Create and submit") as page:
                page.locator("#createDraftsBtn").click()
                expect(page.locator("#replenishPanel")).to_contain_text(
                    "1 approved automatically, 0 waiting for approval"
                )
            r_belts, belts_status, belts_total = q("select no, status, total_value from request")[0]
            c.same(
                f"the V-belt request is {belts_qty} up to the maximum at the item price, and approves itself (under Rs 10,000)",
                (money(belts_total), belts_status),
                (belts_value, "approved"),
            )

            # ---------------------------------------------------------------- 2. the production manager raises three requests on the form
            made: dict[str, str] = {}
            for item, qty, why in WANTED:
                name = items[item]["name"]
                bought_qty = max(Decimal(qty) - on_hand.get(item, Decimal(0)), Decimal(0))
                bought_qty = max(bought_qty, Decimal(items[item]["moq"] or 0)) if bought_qty > 0 else Decimal(0)
                BOUGHT[item] = bought_qty
                value = money(bought_qty * Decimal(items[item]["standard_price"]))
                waits = names_by_designation["Director" if value > 100000 else "Plant Head"]
                with d.step("production", "opens Requests and clicks New request") as page:
                    d.go("production", "requisitions")
                    page.get_by_role("link", name="New request").click()
                    expect(page.get_by_role("heading", name="New request")).to_be_visible()
                with d.step("production", f"chooses {name}, {qty}, and clicks Save as draft") as page:
                    line = page.locator(".req-line").first
                    line.get_by_role("combobox", name="Item", exact=True).fill(item)  # a type-ahead, not a select
                    line.get_by_role("option").filter(has_text=item).first.click()
                    page.locator(".req-qty").first.fill(str(qty))
                    page.locator("#reqWhy").fill(why)
                    with page.expect_response(
                        lambda response: (
                            response.request.method == "POST" and response.url.endswith("/api/requisitions")
                        )
                    ) as saved_response:
                        page.locator("#reqSave").click()
                    response = saved_response.value
                    assert response.ok, f"{item}: requisition save returned {response.status}"
                    saved = response.json()
                    numbers = saved["material_request_nos"]
                    assert len(numbers) == 1 and not saved["request_nos"], f"{item}: expected only one material need"
                    mr_no = numbers[0]
                    expect(page.locator("#appContent")).to_contain_text(mr_no)  # the app opens the saved need itself
                    expect(page.locator("#appContent")).not_to_contain_text("Loading material request")
                with d.step("production", f"reloads Requests and reads saved need {mr_no}") as page:
                    d.go("production", "requisitions")
                    need = page.get_by_role("row").filter(has_text=mr_no)  # a material need is a row of the request list
                    expect(need).to_be_visible()
                    expect(need).to_contain_text(name)
                    expect(need).to_contain_text(re.compile(rf"\b{qty}\b"))
                    expect(need).to_contain_text("Open")
                d.sync()
                check_no = one("select no from stock_check where mr_no = :m and status = 'proposed'", m=mr_no)
                c.same(
                    f"the stocked {name} need first asks the store: nothing is set aside",
                    one("select coalesce(sum(reserved_qty), 0) from material_request_line where mr_no = :m", m=mr_no),
                    Decimal(0),
                )
                c.same(
                    f"the stocked {name} need raises no purchase request before confirmation",
                    one("select count(*) from request where source_ref = :m", m=mr_no),
                    0,
                )
                demo_ui.confirm_stock_check(d, "store", check_no)
                with d.step("production", f"sees that the store checked {mr_no}") as page:
                    d.go("production", "requisitions")
                    expect(page.get_by_role("row").filter(has_text=mr_no)).to_be_visible()
                made[item] = one(
                    "select b.request_no from material_request_buy b join material_request_line l "
                    "on l.id = b.mr_line_id where l.mr_no = :m limit 1",
                    m=mr_no,
                )
                c.same(
                    f"the store confirmation raises {made[item]} as a draft of {name}",
                    q("select status from request where no = :n", n=made[item])[0][0],
                    "draft",
                )
                if item == WANTED[0][0]:
                    with d.step(
                        "production", f"finds the draft {made[item]} raised for them in Drafts to submit"
                    ) as page:
                        d.go("production", "my-work")
                        expect(page.locator("#myWorkPane")).to_contain_text("Drafts to submit")
                        expect(page.locator("#myWorkPane")).to_contain_text(made[item])
                        d.go("production", f"requisitions/{made[item]}")
                        expect(page.get_by_role("button", name="Submit", exact=True)).to_be_visible()
                demo_ui.submit_request(d, "buyer", made[item])
                c.same(
                    f"{made[item]} of {value} waits for {waits} (the dataset's rule for that value)",
                    q("select status, total_value from request where no = :n", n=made[item])[0],
                    ("submitted", value),
                )
            r_copper, r_seal, r_imp = made["RM-08"], made["RM-07"], made["RM-03"]
            for who in ("production", "buyer", "admin", "director", "purchasemanager"):
                refused(who, "POST", f"/api/requisitions/{r_seal}/approve", {})
            work()

            # ---------------------------------------------------------------- 3. the plant head approves two at once; the director by emailed link
            with d.step("planthead", "opens My work: Requests waiting for my approval lists both") as page:
                d.go("planthead", "my-work")
                expect(page.locator("#myWorkPane")).to_contain_text("Requests waiting for my approval")
                for no in (r_seal, r_imp):
                    expect(page.locator("#myWorkPane")).to_contain_text(no)
            with d.step(
                "planthead",
                f"clicks {r_seal} in My work: Approve, Approve less, Return for changes and Reject are offered",
            ) as page:
                page.locator("#myWorkPane a", has_text=r_seal).first.click()
                page.wait_for_load_state("networkidle")
                for label in ("Approve", "Approve less", "Send back", "Reject"):
                    expect(page.get_by_role("button", name=re.compile(label)).first).to_be_visible()
            with d.step(
                "planthead", "opens Requests, Needs my decision, ticks both and clicks Approve selected"
            ) as page:
                d.go("planthead", "requisitions")
                page.locator('[data-filter-key="needs_me"]').click()
                for no in (r_seal, r_imp):
                    page.locator(f'[data-row-key="{no}"] [data-check-row]').check()
                expect(page.locator("[data-req-bulk]")).to_contain_text("Approve selected")
                page.locator("[data-req-bulk]").click()
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/requisitions/bulk-approve")):
                    page.get_by_role("group", name="Approve 2 requests?").get_by_role("button", name="Confirm", exact=True).click()
            d.sync()
            c.same(
                "both selected requests are approved by the plant head",
                sorted(r[0] for r in q("select status from request where no in (:a, :b)", a=r_seal, b=r_imp)),
                ["approved", "approved"],
            )
            c.same(
                "the copper wire request is still waiting for the director",
                q("select status from request where no = :n", n=r_copper)[0][0],
                "submitted",
            )
            link = next(
                (m for m in mails_to("director") if "/approve/" in m["body"] and r_copper in m["body"] + m["subject"]),
                None,
            )
            c.true(
                "the director was emailed a link to approve the copper wire request",
                link is not None,
                str([m["subject"] for m in mails_to("director")]),
            )
            if link:
                url = re.search(r"https?://\S+/approve/[\w.\-]+", link["body"]).group(0)  # type: ignore[union-attr]
                with d.step(
                    "director", "opens the link in the email: it shows the request and decides nothing yet"
                ) as page:
                    page.goto(url)
                    expect(page.locator("body")).to_contain_text(items["RM-08"]["name"])
                    expect(page.get_by_role("button", name="Approve")).to_be_visible()
                d.sync()
                c.same(
                    "opening the link decided nothing",
                    q("select status from request where no = :n", n=r_copper)[0][0],
                    "submitted",
                )
                # D-07 (block 4): every decision from an email link needs a one-time code, emailed to the director
                with d.step(
                    "director", "clicks Email me a code, types the code from the email and clicks Approve"
                ) as page:
                    page.get_by_role("button", name="Email me a code").click()
                    expect(page.locator("body")).to_contain_text("A code was sent to")
                    coded = [m for m in mails_to("director") if "code is " in m["body"]]
                    page.locator("input[name=code]").fill(coded[-1]["body"].split("code is ")[1][:6] if coded else "")
                    page.get_by_role("button", name="Approve").click()
                    expect(page.locator("body")).to_contain_text("Approved")
                d.sync()
                c.same(
                    "the link approved the request, once",
                    q("select status from request where no = :n", n=r_copper)[0][0],
                    "approved",
                )
                c.same(
                    "the audit log says it came by an emailed link",
                    one(
                        "select count(*) from audit_event where action = 'request.approve' and entity_id = :n and coalesce(reason, '') || coalesce(after::text, '') ilike '%emailed link%'",
                        n=r_copper,
                    ),
                    1,
                )
                page2 = d.contexts["director"].new_page()
                page2.goto(url)
                c.true(
                    "the same link does not work a second time",
                    "no longer" in page2.locator("body").inner_text().lower()
                    or "not" in page2.locator("body").inner_text().lower(),
                )
                page2.close()
            with d.step("buyer", f"opens the approved request {r_seal} and chooses how to buy it") as page:
                d.go("buyer", f"requisitions/{r_seal}")
                page.locator("#appContent [data-line-step=source]").first.click()  # the buying rules decide each line's route
                dialog = page.get_by_role("dialog", name=f"Choose how to buy {r_seal}?")
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/api/requisitions/{r_seal}/source")):
                    dialog.locator(".btn-primary").click()
            d.sync()
            c.same(
                "choosing how to buy made a quotation request for the seals",
                one("select count(*) from rfq where request_no = :n", n=r_seal),
                1,
            )
            # the buyer chooses how to buy the other approved requests in the same way (auto_source_requests is off)
            block1.cli("source", slug)
            block1.cli("order", slug)
            work()
            approval_title = f"Request {r_copper} approved"
            with d.step("production", "sees in the notifications that the copper wire request was approved") as page:
                d.go("production", "my-work")
                page.locator("#notificationBellBtn").click()
                expect(page.locator(".notif-row", has_text=approval_title).first).to_be_visible()
            captured = [message for message in mails_to("production") if message["subject"] == approval_title]
            outbox_states = q(
                "select lower(to_addr) = :expected, status from email_message "
                "where direction = 'out' and subject = :subject",
                expected=EMAILS["production"],
                subject=approval_title,
            )
            c.true(
                "the production manager received the copper request approval email",
                len(captured) == 1,
                f"{len(captured)} captured; outbox (intended recipient, status): {outbox_states}",
            )

            # ---------------------------------------------------------------- 4. the assistant says where the request is
            status_now = q("select status from request where no = :n", n=r_copper)[0][0]
            fake = Queue(
                json.dumps({"confidence": 0.9, "tool": "find_requests", "args": {}}),
                json.dumps(
                    {
                        "confidence": 0.9,
                        "final": f"Your request {r_copper} is {status_now}; the buyer takes it from here.",
                    }
                ),
            )
            ui_api.use_gateway(
                Gateway({"fake": fake}, {k: [("fake", "m")] for k in ("agent", "default")}, sleep=lambda s: None)
            )
            with d.step("production", "asks the Assistant: where is my request?") as page:
                d.go("production", "assistant")
                page.locator("#assistantInput").fill("Where is my request?")
                page.locator("#assistantSendBtn").click()
                expect(page.locator("#assistantThread")).to_contain_text(r_copper)
                expect(page.locator("#assistantThread")).to_contain_text(status_now)
            ui_api.use_gateway(model_gateway())

            # ---------------------------------------------------------------- 5. sourcing: a contract order, three quotation requests
            rfq_of = {r[1]: r[0] for r in q("select no, request_no from rfq order by no")}
            c.same(
                "three quotation requests (V-belts, seals, copper wire), none sent before a buyer approves",
                sorted(rfq_of),
                sorted([r_belts, r_seal, r_copper]),
            )
            belts_rfq, seal_rfq, copper_rfq = rfq_of.get(r_belts, ""), rfq_of.get(r_seal, ""), rfq_of.get(r_copper, "")
            contract = next(p for p in prices if p["item_code"] == "RM-03" and p["contract_code"])
            contract_taxable = money(BOUGHT["RM-03"] * Decimal(contract["price"]))
            # touchless (D35): the profile turns po.issue on, so a contract order the rule approves goes out with no buyer
            touchless_on = (PROFILE.get("autonomy") or {}).get("po.issue") == "auto"
            contract_alone = touchless_on and chain("po", contract_taxable) == "auto"
            contract_pos = q(
                "select no, supplier_code, taxable, status, touchless from po where contract_code is not null"
            )
            c.same(
                "the impellers went straight to an order on the castings contract, approved by the rule (under "
                f"Rs 1,00,000){' and sent to the supplier touchless' if contract_alone else ''}",
                [(r[1], money(r[2]), r[3], r[4]) for r in contract_pos],
                [
                    (
                        contract["supplier_code"],
                        contract_taxable,
                        "sent" if contract_alone else "approved",
                        contract_alone,
                    )
                ],
            )
            imp_po = contract_pos[0][0] if contract_pos else ""
            c.same(
                "no quotation request was mailed yet; the only supplier mail is the touchless order, to its supplier",
                sorted((m["to"].lower(), imp_po in m["subject"]) for m in supplier_mails()),
                [(contacts[contract["supplier_code"]].lower(), True)] if contract_alone else [],
            )
            if contract_alone:
                with d.step(
                    "buyer",
                    f"opens My work: Sent orders waiting for the supplier's acknowledgement includes {imp_po}; opens it",
                ) as page:
                    d.go("buyer", "my-work")
                    expect(page.locator("#myWorkPane")).to_contain_text(
                        "Sent orders waiting for the supplier's acknowledgement"
                    )
                    page.locator("#myWorkPane a", has_text=imp_po).first.click()
                    page.wait_for_load_state("networkidle")
                with d.step("buyer", f"sees {imp_po} marked Touchless, with why, and sent with no buyer") as page:
                    content = page.locator("#appContent")
                    expect(content).to_contain_text("Issued by")  # the header names who issued it: the system, not a buyer
                    expect(content).to_contain_text("Autopilot")
                    expect(content).to_contain_text("PO approval")
                    expect(content).to_contain_text("Sent")
                    expect(page.locator("#poSend")).to_have_count(0)
            # D42 (block 5): the buyer confirms each new RFQ as buyer.md says, one from its page ("Confirm and send")
            # and the others together from the list ("Confirm and send selected")
            with d.step("buyer", f"opens My work: RFQs waiting to be sent includes {belts_rfq}") as page:
                d.go("buyer", "my-work")
                expect(page.locator("#myWorkPane")).to_contain_text("RFQs waiting to be sent")
                page.locator("#myWorkPane a", has_text=belts_rfq).first.click()
                page.wait_for_load_state("networkidle")
            with d.step("buyer", f"opens {belts_rfq} and clicks Confirm and send") as page:
                d.go("buyer", f"rfqs/{belts_rfq}")
                page.locator("#confirmOne").click()
                dialog = page.get_by_role("dialog", name=f"Send {belts_rfq}?")  # the app's confirmation
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/rfqs/confirm-send")):
                    dialog.get_by_role("button", name="Confirm and send", exact=True).click()
            d.sync()
            work()
            with d.step(
                "buyer", f"ticks {seal_rfq} and {copper_rfq} on Quotations and clicks Confirm and send selected"
            ) as page:
                d.go("buyer", "rfqs")
                for rfq_no in (seal_rfq, copper_rfq):
                    page.locator(f'[data-row-key="{rfq_no}"] [data-check-row]').check()
                page.locator("#confirmSelected").click()  # Send selected
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/rfqs/confirm-send")):
                    page.get_by_role("dialog").get_by_role("button", name="Confirm and send", exact=True).click()
            d.sync()
            work()
            invited = {
                r: sorted(x[0] for x in q("select supplier_code from rfq_supplier where rfq_no = :n", n=r))
                for r in (belts_rfq, seal_rfq, copper_rfq)
            }
            for rfq_no, category, wanted in (
                (belts_rfq, "MRO", ["SP-01"]),
                (seal_rfq, "RAW", ["RM-07"]),
                (copper_rfq, "RAW", ["RM-08"]),
            ):
                c.same(f"{rfq_no} asked the suppliers the dataset gives", invited[rfq_no], asked_for(category, wanted))
            c.same(
                "one quotation email per supplier asked",
                sorted(m["to"].lower() for m in supplier_mails(subject=seal_rfq)),
                sorted(contacts[s].lower() for s in invited[seal_rfq]),
            )

            # ---------------------------------------------------------------- 6. quotes: the belts by email, the rest typed in
            belts_line = q("select description from rfq_line where rfq_no = :n", n=belts_rfq)[0][0]
            belt_supplier, belt_price = BELT_REPLY
            from email.message import EmailMessage

            from p2p.platform.emails import plus_address

            msg = EmailMessage()
            msg["From"] = contacts[belt_supplier]
            msg["To"] = plus_address("rfq", belts_rfq)
            msg["Subject"] = f"Re: Request for quotation {belts_rfq}"
            msg["Message-ID"] = f"<{belts_rfq}.{belt_supplier}@mail.supplier.example>"
            msg.set_content(
                "Dear Sir / Madam,\n\n"
                f"Thank you for your enquiry {belts_rfq}. Our quotation is below.\n\n"
                f"1. {belts_line} (SP-01) - {belts_qty} nos\n   Rate: Rs {belt_price} per nos\n   GST: 18%\n"
                "   Delivery: 5 days from the order\n\n"
                "This quotation is valid until 2026-12-31.\n\nRegards,\n"
                + suppliers[belt_supplier]["trade_name"]
                + "\n"
            )
            email_id = emails.ingest(db, slug, mailbox.parse_rfc822(msg.as_bytes()))
            assert email_id is not None
            with tenants.control_engine().begin() as conn:
                conn.execute(
                    text("delete from job where tenant_slug = :t and kind = 'read_supplier_reply'"), {"t": slug}
                )
            MODEL.answer = json.dumps(
                {
                    "intent": "quote",
                    "lines": [
                        {
                            "item": "SP-01",
                            "unit_price": belt_price,
                            "discount_pct": None,
                            "gst_rate": "18",
                            "delivery_days": 5,
                            "price_includes_gst": False,
                        }
                    ],
                    "valid_until": "2026-12-31",
                    "confidence": 0.95,
                }
            )
            replies.read_reply(db, slug, email_id, model_gateway(), as_of=TODAY)
            d.sync()
            d.event(
                f"{suppliers[belt_supplier]['trade_name']} (supplier)",
                f"replies to {belts_rfq} by email: {belt_price} a belt",
                "The mail is stored with the quotation request and read into a draft quote that waits for the buyer.",
            )
            with d.step("buyer", f"opens {belts_rfq}: the reply read from email is waiting as a draft") as page:
                d.go("buyer", f"rfqs/{belts_rfq}")
                expect(page.locator("#appContent")).to_contain_text("Replies read from email")
                reply_card = page.locator("#appContent .panel").filter(has=page.locator(".draftConfirm"))
                expect(reply_card).to_contain_text("1 reply to check")
                expect(reply_card.locator(".draftConfirm")).to_have_count(1)
            with d.step("buyer", "checks the reply against the email and confirms the quote") as page:
                reply_card = page.locator("#appContent .panel").filter(has=page.locator(".draftConfirm"))
                reply_card.locator(".draftConfirm").click()
                expect(reply_card.locator(".draftConfirm")).to_have_count(0)
                expect(page.locator("#appContent")).to_contain_text("Quotes")
            d.sync()
            c.same(
                "the emailed quote became a quote, with the supplier's own price",
                [
                    money(r[0])
                    for r in q(
                        "select l.unit_price from quote q join quote_line l on l.quote_no = q.no where q.rfq_no = :r",
                        r=belts_rfq,
                    )
                ],
                [money(belt_price)],
            )
            with d.step(
                "buyer",
                "sees one quote where two are wanted: writes the reason and clicks Award",
            ) as page:
                page.locator("[data-award-supplier]").first.click()  # "Award all to this supplier" of the only quote
                if page.locator('.rfq-award-dialog input[name="award-code"]').count():  # a listed reason, when one is asked
                    page.locator('.rfq-award-dialog input[name="award-code"]').first.check()
                page.locator(".rfq-award-dialog [data-award-note-text]").fill(
                    "The only approved supplier of spares; the line needs the belts"
                )
                page.locator(".rfq-award-dialog [data-confirm]").click()
                expect(page.locator("#appContent")).to_contain_text("Awarded")
            d.sync()
            c.same(
                "V-belt quotation request awarded",
                q("select status from rfq where no = :n", n=belts_rfq)[0][0],
                "awarded",
            )

            winners: dict[str, str] = {}
            for rfq_no, offers in ((seal_rfq, SEAL_QUOTES), (copper_rfq, COPPER_QUOTES)):
                item = "RM-07" if rfq_no == seal_rfq else "RM-08"
                for supplier, price in offers.items():
                    with d.step(
                        "buyer",
                        f"clicks Enter a quote for {suppliers[supplier]['trade_name']}: {price}, and Save the quote",
                    ) as page:
                        d.go("buyer", f"rfqs/{rfq_no}")
                        page.locator("#addQuoteBtn").click()
                        page.locator("#qSupplier").select_option(supplier)
                        row = page.locator("#quoteForm tbody tr").first
                        row.locator(".qPrice").fill(price)
                        row.locator(".qDisc").fill("0")
                        row.locator(".qGst").fill(str(rate(item)))
                        row.locator(".qDays").fill((TODAY + timedelta(days=7)).isoformat())  # delivery in 7 days, as a date
                        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/api/rfqs/{rfq_no}/quotes")):
                            page.locator("#saveQuote").click()
                        expect(page.locator("#quoteForm")).to_be_hidden()
                    d.sync()
                cheapest = min(offers, key=lambda s: Decimal(offers[s]))
                with d.step("buyer", "sees the recommended supplier and clicks Award") as page:
                    d.go("buyer", f"rfqs/{rfq_no}")
                    expect(page.locator("#appContent")).to_contain_text("Recommended: ")
                    shown = re.search(r"Recommended: ([^\n]+)", page.locator("#appContent").inner_text())
                    # the seals rank on lowest total cost, the copper wire on the weighted score of the category's rule
                    # (a rule version in the company's data): the screen says which supplier the rule picked
                    winners[rfq_no] = next(s for s in offers if suppliers[s]["trade_name"] == shown.group(1).strip())  # type: ignore[union-attr]
                    if rfq_no == seal_rfq:
                        c.same("the seals' recommended supplier is the lowest quote", winners[rfq_no], cheapest)
                    page.locator("#awardSelected").click()  # the header's Award as selected: the recommended supplier is picked
                    page.locator(".rfq-award-dialog [data-confirm]").click()
                    expect(page.locator("#appContent")).to_contain_text("Awarded")
                d.mark(6)
                d.sync()
                c.same(f"{rfq_no} awarded", q("select status from rfq where no = :n", n=rfq_no)[0][0], "awarded")
            work()

            # ---------------------------------------------------------------- 7. orders: GST by state, the purchase manager approves the large one
            pos = {
                r[0]: r
                for r in q("select no, supplier_code, status, taxable, cgst, sgst, igst, total from po order by no")
            }
            by_supplier: dict[str, list[str]] = {}
            for no, row in pos.items():
                by_supplier.setdefault(row[1], []).append(no)
            seal_winner, copper_winner = winners[seal_rfq], winners[copper_rfq]
            expected = {
                contract["supplier_code"]: ("RM-03", BOUGHT["RM-03"], Decimal(contract["price"])),
                belt_supplier: ("SP-01", belts_qty, Decimal(belt_price)),
                seal_winner: ("RM-07", BOUGHT["RM-07"], Decimal(SEAL_QUOTES[seal_winner])),
                copper_winner: ("RM-08", BOUGHT["RM-08"], Decimal(COPPER_QUOTES[copper_winner])),
            }
            c.same("one order per supplier awarded", sorted(by_supplier), sorted(expected))
            for supplier, (_item, qty, price) in expected.items():
                taxable = money(qty * price)
                c.same(
                    f"{suppliers[supplier]['trade_name']}: {qty} x {price} before tax",
                    sum((Decimal(pos[n][3]) for n in by_supplier.get(supplier, [])), Decimal(0)),
                    taxable,
                )
                for n in by_supplier.get(supplier, []):
                    alone = contract_alone and n == imp_po
                    c.same(
                        f"{n} of {taxable}: {'sent touchless' if alone else 'waits for the purchase manager'}",
                        pos[n][2],
                        "sent" if alone else "submitted",
                    )
            for no, row in pos.items():
                inter = suppliers[row[1]]["state_code"] != plant_gstin[:2]
                c.true(
                    f"{no}: {'IGST only' if inter else 'CGST and SGST'} (supplier in state {suppliers[row[1]]['state_code']}, plant in {plant_gstin[:2]})",
                    (Decimal(row[6]) > 0) == inter and (Decimal(row[4]) > 0) == (not inter),
                )
            for no in [n for n, row in pos.items() if row[2] == "submitted"]:
                refused("buyer", "POST", f"/api/purchase-orders/{no}/approve", {})
                with d.step("purchasemanager", f"opens Approvals: the order {no} is waiting for the purchase manager") as page:
                    d.go("purchasemanager", "approvals")
                    expect(page.locator("#appContent")).to_contain_text(no)
                    d.go("purchasemanager", f"purchase-orders/{no}")
                    page.wait_for_load_state("networkidle")
                with d.step("purchasemanager", f"checks {no} and clicks Approve") as page:
                    expect(page.locator("#poApprove")).to_be_visible()  # the order is open for its approver (its PDF is in the More menu)
                    page.locator("#poApprove").click()
                    dialog = page.get_by_role("dialog").filter(has_text="Approve the order to")  # the app's confirmation
                    dialog.get_by_role("button", name="Confirm", exact=True).click()
                    expect(page.locator("#appContent")).to_contain_text(re.compile("Approved|PO approval"))
                d.mark(7)
                d.sync()
            c.same(
                "every order is approved (the touchless one already sent)",
                sorted((r[0], r[1]) for r in q("select no, status from po")),
                sorted((n, "sent" if contract_alone and n == imp_po else "approved") for n in pos),
            )
            pdf = demo_ui.api("GET", f"/api/purchase-orders/{next(iter(pos))}/pdf", token("buyer"))
            c.true("the order document is a real PDF", pdf.status_code == 200 and pdf.content[:4] == b"%PDF")
            seal_po = by_supplier[seal_winner][0]
            new_date = TODAY + timedelta(days=10)

            def order_link(no: str) -> str:
                mail = next(m for m in reversed(supplier_mails(subject=no)) if "/supplier/" in m["body"])
                return re.search(r"https?://\S+/supplier/[\w.\-]+", mail["body"]).group(0)  # type: ignore[union-attr]

            def code_for(no: str, page: Any) -> str:
                """D53: the supplier presses Email me a code, reads the code in its mailbox and types it in the form it
                answers with (block 8)."""
                before = len(box.sent)
                page.get_by_role("button", name="Email me a code").first.click()
                expect(page.locator("body")).to_contain_text("Code sent to")
                mail = next(
                    m for m in reversed(box.sent[before:]) if no in m["subject"] and "one-time code" in m["body"]
                )
                found = re.search(r"one-time code is (\d{6})", mail["body"])
                assert found and mail["to"].lower() in {v.lower() for v in contacts.values()}
                page.get_by_label("Email code").fill(found.group(1))
                page.get_by_role("button", name="Open order").click()  # the portal opens that order only
                return found.group(1)

            def supplier_answers(no: str, promised: date) -> None:
                """Step 8: Deccan accepts its touchless order by the link, with the code from its mail and each line on the
                date ordered; Gujarat asks to deliver the seals later, with its code, and the buyer accepts the change on
                the order (version 2, the requester told)."""
                code = q("select supplier_code from po where no = :n", n=no)[0][0]
                key = f"supplier-{code}"
                if key not in d.pages:
                    d.visitor(key, f"{suppliers[code]['trade_name']} (supplier, no login)")
                if no != seal_po:
                    with d.step(
                        key,
                        f"opens the link in the email for {no}, clicks Email me a code, types the code from its mail "
                        "and clicks Accept the order (each line on the date ordered)",
                    ) as page:
                        page.goto(order_link(no))
                        code = code_for(no, page)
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
                        expect(page.locator("body")).to_contain_text(re.compile("Order confirmed|Already accepted"))
                    d.sync()
                    c.same(
                        f"{no} is acknowledged by the supplier's link",
                        q("select status from po where no = :n", n=no)[0][0],
                        "acknowledged",
                    )
                    return
                with d.step(
                    key, f"opens the link for {no} and asks to deliver on {new_date}: Send the change to the buyer"
                ) as page:
                    page.goto(order_link(no))
                    code = code_for(no, page)
                    page.get_by_role("button", name="Ask change", exact=True).click()
                    dialog = page.get_by_role("dialog", name=f"Ask change on {no}")
                    expect(dialog).to_be_visible()
                    dialog.locator("[name=delivery_on-1]").fill(f"{new_date.day} {new_date:%b %Y}")
                    dialog.locator("[name=reason]").fill("The seals are in our next lot")
                    dialog.get_by_role("button", name="Send", exact=True).click()
                    expect(page.locator("body")).to_contain_text(re.compile("Change sent|Already asked for a change"))
                d.sync()
                c.same(
                    "the change waits for the buyer: the order is unchanged",
                    q("select version, status from po where no = :n", n=no)[0],
                    (1, "sent"),
                )
                with d.step("buyer", f"opens {no}: Supplier's answer shows the new date; clicks Accept") as page:
                    d.go("buyer", f"purchase-orders/{no}")
                    box = page.locator("#poAnswerBox")
                    expect(box).to_contain_text("Supplier's change")  # the card sits above the tabs while a change waits
                    expect(box).to_contain_text(f"{new_date:%d %b %Y}")
                    with page.expect_response(lambda r: r.request.method == "POST" and "/api/supplier-changes/" in r.url):
                        box.locator(".chg-yes").first.click()
                d.mark(8)
                d.sync()
                c.same(
                    f"{no} is version 2 with the new date, and acknowledged by accepting the change",
                    q(
                        "select p.version, p.status, l.need_by from po p join po_line l on l.po_no = p.no where p.no = :n",
                        n=no,
                    )[0],
                    (2, "acknowledged", new_date),
                )
                c.true(
                    "the requester and the buyer were told of the change",
                    one("select count(distinct user_id) from notification where title like :t", t=f"%{no} changed%")
                    == 2,
                )

            for no in pos:
                if contract_alone and no == imp_po:  # sent with no buyer; the buyer only records the acknowledgement
                    with d.step("buyer", f"opens the touchless order {no}, already sent to the supplier") as page:
                        d.go("buyer", f"purchase-orders/{no}")
                        expect(page.locator("#appContent")).to_contain_text("Sent")
                        expect(page.locator("#poSend")).to_have_count(0)
                else:
                    # po_send_requires_confirmation is false: an approved order goes to the supplier by itself (the send job)
                    with d.step("buyer", f"opens the approved order {no}: it is being sent to the supplier") as page:
                        d.go("buyer", f"purchase-orders/{no}")
                        expect(page.locator("#appContent")).to_contain_text(re.compile("Sending to supplier|Sent"))
                d.sync()
                work()
                promised = TODAY + timedelta(days=6)
                if no in (imp_po, seal_po):  # step 8: these two suppliers answer through the link in their order email
                    supplier_answers(no, promised)
                    continue
                with d.step(
                    "buyer",
                    "clicks Record acknowledgement: each line on the date ordered, a note of how the supplier "
                    "confirmed",
                ) as page:
                    page.locator("#poAckOpen").click()  # the header's Confirm opens the supplier confirmation
                    page.locator("#poAckNote").fill("Confirmed by phone with the sales desk")  # the dates stay as ordered
                    page.locator("#poAck").click()
                    dialog = page.get_by_role("dialog", name="Record the supplier confirmation?")
                    with page.expect_response(
                        lambda r: r.request.method == "POST" and r.url.endswith(f"/api/purchase-orders/{no}/acknowledge")
                    ):
                        dialog.locator(".btn-primary").click()
                d.sync()
            c.same("every order is acknowledged", sorted({r[0] for r in q("select status from po")}), ["acknowledged"])
            c.true(
                "every supplier was mailed its order with the PDF attached",
                all(any(po in m["subject"] for m in supplier_mails()) for po in pos),
            )

            # ---------------------------------------------------------------- 8. goods receipt: a part delivery, then the rest; the seals are inspected
            imp_po = by_supplier[contract["supplier_code"]][0]
            seal_po = by_supplier[seal_winner][0]

            def receive(po: str, qtys: list[Decimal], challan: str) -> None:
                with d.step(
                    "store",
                    f"opens Goods receipt, clicks Receive goods on {po}, enters {', '.join(str(x) for x in qtys)} and clicks Post receipt",
                ) as page:
                    d.go("store", "my-work")
                    expect(page.locator("#myWorkPane")).to_contain_text("Orders with goods to come")
                    d.go("store", "goods-receipt/inbound")
                    row = page.locator("#waitingWrap").get_by_role("row").filter(has_text=po)
                    expect(row).to_have_count(1)
                    row.get_by_role("link", name="Receive", exact=True).click()
                    entry = page.locator("[data-receive-entry]")
                    for i, qty in enumerate(qtys):
                        entry.get_by_label(re.compile(r"^Received now:")).nth(i).fill(str(qty))
                    entry.get_by_role("tab", name="Delivery details", exact=True).click()  # the references are on their own tab
                    entry.get_by_label("Delivery challan", exact=True).fill(challan)
                    entry.locator("#recvPost").click()
                    page.locator("dialog.suite-confirm").get_by_role("button", name="Confirm", exact=True).click()
                    expect(page.locator("#appContent")).to_contain_text("GRN-")
                d.sync()

            for _supplier, nos in sorted(by_supplier.items()):
                for po in nos:
                    lines = q("select qty from po_line where po_no = :n order by line_no", n=po)
                    for who in ("buyer", "ap"):
                        refused(
                            who,
                            "POST",
                            f"/api/purchase-orders/{po}/receive",
                            {"challan": "X", "lines": [{"line_no": 1, "qty_received": "1"}]},
                        )
                    if po == imp_po:
                        receive(po, [first_delivery()], "DC/2611/0001")
                        c.same(
                            f"after {first_delivery()} of {BOUGHT['RM-03']} the order is still open for the rest",
                            q("select status from po where no = :n", n=po)[0][0],
                            "part_received",
                        )
                        c.same(
                            "stock of the impellers: what the books had plus the first delivery that arrived",
                            Decimal(q("select on_hand from stock_level where item_code = 'RM-03'")[0][0]),
                            on_hand["RM-03"] + first_delivery(),
                        )
                        with d.step("buyer", "is told in the app that part of the goods arrived") as page:
                            d.go("buyer", "my-work")
                            page.locator("#notificationBellBtn").click()
                            expect(page.locator(".notif-row", has_text=f"Goods arrived for {po}").first).to_be_visible()
                        receive(po, [BOUGHT["RM-03"] - first_delivery()], "DC/2611/0002")
                    else:
                        receive(po, [Decimal(r[0]) for r in lines], f"DC/2611/{po[-4:]}")
                    if po == seal_po:
                        c.same(
                            "the seals wait for inspection: nothing counts yet",
                            q("select status from po where no = :n", n=po)[0][0],
                            "acknowledged",
                        )
                        seal_gr = one("select no from goods_receipt where po_no = :p order by no limit 1", p=po)
                        with d.step(
                            "quality",
                            "sees the receipt waiting for inspection; keeps every seal and clicks Record inspection",
                        ) as page:  # block 9 (spec 9.1, 10.1): quality@ inspects, never the receiver
                            d.go("quality", f"receiving/{seal_gr}")
                            expect(page.locator("#appContent")).to_contain_text("To inspect")
                            page.locator("#inspectNow").click()  # the inspection form keeps every unit accepted
                            page.locator("#inspectConfirm").click()
                            with page.expect_response(
                                lambda r: r.request.method == "POST" and r.url.endswith(f"/api/receipts/{seal_gr}/inspect")
                            ):
                                page.locator("dialog.suite-confirm").get_by_role("button", name="Confirm", exact=True).click()
                        d.mark(9)
                        d.sync()
                    c.same(f"{po} is fully received", q("select status from po where no = :n", n=po)[0][0], "received")
            # the shortfall requests the store check raised are in Operations' name (the system's requester), who is told
            with d.step("operations", "is told in the app that the goods for the requests it raised arrived") as page:
                d.go("operations", "my-work")
                page.locator("#notificationBellBtn").click()
                page.wait_for_timeout(800)
                expect(page.locator(".notif-row", has_text=re.compile(r"Goods arrived for")).first).to_be_visible()
            stock_now = {r[0]: Decimal(r[1]) for r in q("select item_code, on_hand from stock_level")}
            c.same(
                "stock after all receipts: what the books had plus what each order brought",
                {i: stock_now[i] for i, _, _ in expected.values()},
                {i: on_hand[i] + qty for i, qty, _ in expected.values()},
            )

            # ---------------------------------------------------------------- 9. invoices: QR upload, typed, and one blocked
            def invoice_pdf(po: str, number: str, qr: bool) -> Path:
                head = q("select supplier_code, buyer_gstin from po where no = :n", n=po)[0]
                sup = suppliers[head[0]]
                lines = q(
                    "select line_no, description, gst_rate, qty, unit_price from po_line where po_no = :n order by line_no",
                    n=po,
                )
                spec = RoundedSpec(
                    supplier_name=sup["legal_name"],
                    gstin=sup["gstin"],
                    buyer_gstin=head[1],
                    number=number,
                    on=TODAY,
                    po_no=po,
                    rows=[
                        docs.Row(r[1], Decimal(r[3]), Decimal(r[4]), Decimal(r[2]), po_ref=f"{po}/{r[0]}")
                        for r in lines
                    ],
                )
                pdf_lines = docs.text_lines(spec, irn=spec.irn_value)
                at = next(i for i, t in enumerate(pdf_lines) if t.startswith("Total "))
                pdf_lines.insert(at, f"Round off {docs.money(spec.total - docs.Spec.total.fget(spec))}")  # type: ignore[attr-defined]
                code = docs.qr_array(docs.qr_text(spec)) if qr else None
                RESULTS.mkdir(parents=True, exist_ok=True)
                path = folder / f"{re.sub('[^A-Za-z0-9]+', '-', number)}.pdf"
                path.write_bytes(docs.pdf(pdf_lines, code))
                MODEL.answer = json.dumps(invoice_answer(spec, sup)) if len(lines) == 1 else "{}"
                return path

            e_invoicing = [s for s in by_supplier if suppliers[s]["e_invoice_applicable"] == "true"]
            c.true("one supplier awarded issues e-invoices", len(e_invoicing) == 1, str(e_invoicing))
            for n, po in enumerate(by_supplier[e_invoicing[0]] if e_invoicing else [], start=1):
                number = f"SW/26-27/{1100 + n}"
                path = invoice_pdf(po, number, qr=True)
                calls = MODEL.calls
                with d.step(
                    "ap",
                    f"opens My work (goods waiting for an invoice), then Invoices: Upload an invoice, {path.name} with its e-invoice QR code",
                ) as page:
                    d.go("ap", "my-work")
                    expect(page.locator("#myWorkPane")).to_contain_text("Goods received, waiting for an invoice")
                    d.go("ap", "invoices")
                    page.set_input_files("#invFile", str(path))
                    # the upload opens the draft's own page: what was read, beside the document
                    expect(page.locator("#appContent")).to_contain_text("Check what was read")
                    expect(page.locator("#draftReviewForm")).to_contain_text("Read from QR")
                    expect(page.locator("#draftReviewForm #drNumber")).to_have_value(number)
                d.sync()
                c.same("the e-invoice was read by code alone: no model call", MODEL.calls - calls, 0)
                draft_id = one("select id from invoice_draft order by id desc limit 1")
                with d.step("ap", "checks what was read against the invoice and clicks Enter invoice") as page:
                    page.locator("#draftConfirm").click()
                    entered = click_post(
                        page,
                        page.locator("dialog.suite-confirm").get_by_role("button", name="Confirm", exact=True),
                        f"/api/invoice-drafts/{draft_id}/confirm",
                    )
                    expect(page).to_have_url(re.compile(rf"#/invoices/{re.escape(entered.json()['invoice'])}$"))
                    expect(page.locator("#appContent")).to_contain_text(number)
                    expect(page.locator("#appContent")).to_contain_text("Approved for payment")
                d.mark(10)
                d.sync()
                c.same(
                    "the QR-read invoice was entered, matched and approved for payment",
                    q("select status from invoice where supplier_invoice_no = :n", n=number)[0][0],
                    "approved",
                )

            def type_invoice(supplier: str, po: str, number: str, qty: Decimal, price: Decimal) -> None:
                with d.step(
                    "ap", f"opens Invoices, clicks Enter an invoice: {number}, {qty} at {price}, and Enter and match"
                ) as page:
                    d.go("ap", "invoices/new")
                    page.locator("#invSupplierPick").fill(supplier)  # the supplier is a type-ahead over the hidden select
                    page.locator("#invNo").fill(number)
                    page.locator("#invDate").fill(TODAY.isoformat())
                    row = page.locator("#invLines tr[data-po]").first
                    row.locator(".il-qty").fill(str(qty))
                    row.locator(".il-price").fill(str(price))
                    page.locator("#invSave").click()
                    expect(page.locator("#appContent")).to_contain_text("Taxable")
                d.sync()

            type_invoice(contract["supplier_code"], imp_po, "DC/2611/0207", BOUGHT["RM-03"], Decimal(contract["price"]))
            type_invoice(belt_supplier, by_supplier[belt_supplier][0], "WIS/2611/0031", belts_qty, Decimal(belt_price))
            markup = (Decimal(SEAL_QUOTES[seal_winner]) * Decimal("1.12")).quantize(CENT)
            type_invoice(seal_winner, seal_po, "GBS/2611/0418", BOUGHT["RM-07"], markup)
            inv_rows = {
                r[1]: r for r in q("select no, supplier_code, status, entered_by, due_date from invoice order by no")
            }
            for supplier in (contract["supplier_code"], belt_supplier, *e_invoicing):
                c.same(
                    f"invoice of {supplier} matched the order and the receipt: approved for payment",
                    inv_rows[supplier][2],
                    "approved",
                )
            c.same(
                f"the {seal_winner} invoice, 12% above the order price, is blocked", inv_rows[seal_winner][2], "blocked"
            )
            seal_inv = inv_rows[seal_winner][0]
            micro = suppliers[seal_winner]
            c.true(
                "the micro supplier is due within the days agreed in writing (at most 45 from acceptance)",
                inv_rows[seal_winner][4] is None
                or inv_rows[seal_winner][4] <= TODAY + timedelta(days=min(45, int(micro["agreed_payment_days"] or 45))),
                str(inv_rows[seal_winner][4]),
            )

            def tower() -> dict[str, int]:
                body = demo_ui.api("GET", "/api/control-tower", token("director")).json()
                return {x["stage"]: int(x["count"]) for x in body["stages"]}

            now = tower()
            out.notes.append(f"control tower with the seal invoice blocked: {now}")
            c.same("control tower: one invoice is blocked", now.get("invoice_blocked"), 1)
            c.same("control tower: the invoices that matched wait for payment", now.get("awaiting_payment"), 3)
            with d.step(
                "ap", "opens the blocked invoice: on hold, the reason and who it waits for; nothing on the price is theirs"
            ) as page:
                d.go("ap", f"invoices/{seal_inv}")
                expect(page.locator("#appContent")).to_contain_text("On hold")
                expect(page.locator("#appContent")).to_contain_text("Price above the order price")
                expect(page.locator("#appContent")).to_contain_text(f"with {person('buyer')}")
                for control in ("#invPriceAccept", "#invRelease", "#invExplain"):
                    expect(page.locator(control)).to_have_count(0)
            explanation = script_the_explainer(d, seal_inv, seal_po, seal_winner)
            asked = demo_ui.api("POST", f"/api/invoices/{seal_inv}/explain", token("ap"))
            c.same("the explanation of the hold is asked for", asked.status_code, 200)
            with d.step("ap", "opens the invoice again: the page shows the explanation in one line") as page:
                d.go("ap", f"invoices/{seal_inv}")
                expect(page.locator("#invAiLine")).to_contain_text(re.split(r"(?<=[.!?])\s", explanation.strip())[0])
            d.mark(11)
            ui_api.use_gateway(model_gateway())
            reason = "The supplier raised its price from 1 November; the line needs these seals this month."
            # every supplier price change is the buyer's to decide (owner 9 and 11 Dec)
            with d.step("buyer", "opens the held invoice, clicks Accept under Ways to clear the hold and gives the reason") as page:
                d.go("buyer", f"invoices/{seal_inv}")
                expect(page.locator("#appContent")).to_contain_text("Ways to clear the hold")
                page.locator("#invPriceAccept").click()
                dialog = page.locator("dialog.suite-confirm")
                dialog.locator("textarea").fill(reason)
                click_post(
                    page,
                    dialog.get_by_role("button", name="Confirm", exact=True),
                    f"/api/invoices/{seal_inv}/price-decision",
                )
                expect(page.locator("#appContent")).to_contain_text(f"with {person('purchasemanager')}")
            d.sync()
            pid = int(one("select id from proposal where action = 'invoice.release_block' and status = 'pending'"))
            c.same(
                "the invoice stays blocked until the purchase manager decides",
                q("select status from invoice where no = :n", n=seal_inv)[0][0],
                "blocked",
            )
            c.same(
                "the clerk who entered it cannot release it (refused)",
                demo_ui.api("POST", f"/api/admin/proposals/{pid}/approve", token("ap"), json={}).status_code,
                403,
            )
            what = f"reads the reason and approves paying {seal_inv}"
            decide_in_approvals(
                d, "purchasemanager", "Blocked invoices to release", "Release blocked invoice", what=what, reads=seal_inv
            )
            now = tower()
            c.same(
                "control tower after the release: nothing blocked, every invoice waits for payment",
                (now.get("invoice_blocked"), now.get("awaiting_payment")),
                (0, 4),
            )
            c.same(
                "the released invoice is approved for payment",
                q("select status from invoice where no = :n", n=seal_inv)[0][0],
                "approved",
            )
            c.true(
                "the match result names a releaser who is not the person who entered the invoice",
                str(
                    q("select resolved_by from match_result where invoice_no = :n and result = 'blocked'", n=seal_inv)[
                        0
                    ][0]
                )
                != str(inv_rows[seal_winner][3]),
            )

            # ---------------------------------------------------------------- 10. payment run: finance plans, the director approves, bank file, statement
            pin_today(PAY_DAY)
            d.sync()
            for page in d.pages.values():  # a page learns the business date when it loads: on the payment day it is opened afresh
                if page.locator("#appContent").count():  # the app's own pages, not the answer page of a one-time link
                    page.reload()
                    page.wait_for_load_state("networkidle")
            small_suppliers(d, c, token, expect, by_supplier, suppliers, inv_rows)
            # the run Finance picks by hand keeps the order picked; what the platform proposes to pay puts small suppliers first
            due = demo_ui.api("GET", f"/api/payment-runs/due?on={PAY_DAY}", token("finance")).json()["due"]
            c.same("the micro supplier comes first in what a run would pay", due[0]["supplier_code"], seal_winner)
            with d.step("finance", "opens Payments, adds every invoice due to a run and proposes it") as page:
                d.go("finance", "payments")
                table = page.get_by_role("table", name="Invoices to pay")
                for no in [r[0] for r in q("select no from invoice where status = 'approved' order by no")]:
                    table.locator("tbody tr").filter(has_text=no).get_by_role("button", name="Add to run", exact=True).click()
                page.locator("[data-propose-run]").click()
                dialog = page.get_by_role("dialog", name="Propose payment run")
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/payment-runs")):
                    dialog.get_by_role("button", name="Propose run", exact=True).click()
            d.sync()
            run_no = one("select no from payment_run")
            pay_rows = q(
                "select no, supplier_code, amount from payment where run_no = :r order by supplier_code", r=run_no
            )
            c.same("one payment per supplier", [r[1] for r in pay_rows], sorted(by_supplier))
            # the company's payment approval rule has one signer, Finance, who signs with the code emailed to it
            c.same(
                "the run is not signed without the emailed code (refused)",
                demo_ui.api("POST", f"/api/payment-runs/{run_no}/approve", token("finance"), json={}).status_code,
                409,
            )
            c.same(
                "no bank file before the run is signed",
                demo_ui.api("POST", f"/api/payment-runs/{run_no}/file", token("finance"), json={}).status_code,
                409,
            )
            with d.step("finance", "opens the run, emails itself a code and signs it") as page:
                d.go("finance", f"payments/{run_no}")
                page.locator("#sendCode").click()
                expect(page.locator("#runNote")).to_contain_text(
                    "The code went to"
                )  # the mail is queued before this shows
                found = re.search(
                    r"Your one-time code is (\d{6})",
                    str([m for m in mails_to("finance") if "payment run" in m["subject"]][-1]["body"]),
                )
                assert found, "no code was mailed to the run's signer"
                page.locator("#code").fill(found.group(1))
                page.locator("#approveRun").click()
                expect(page.locator("#appContent .rec-std-status")).to_contain_text("Approved")
            d.sync()
            c.same("the run is approved", q("select status from payment_run where no = :n", n=run_no)[0][0], "approved")
            with d.step(
                "finance",
                "opens My work: Approved runs: make the bank file; clicks Make the bank file and Show the bank file",
            ) as page:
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
                    r[0] == "received" and r[1] is None
                    for r in q("select status, closed_at from po where status <> 'cancelled'")
                ),
            )
            lines = one("select file_text from payment_run where no = :n", n=run_no).strip().splitlines()
            c.same("the bank file has a header and one line per supplier", len(lines), 1 + len(by_supplier))
            statement = folder / "statement.csv"
            statement.write_text(
                "date,utr,narration,debit,credit\n"
                + "".join(
                    f"{PAY_DAY.isoformat()},UTR{n:06d},NEFT {r[0]} APEX PUMPS,{money(r[2])},0.00\n"
                    for n, r in enumerate(pay_rows, start=1)
                )
                + f"{PAY_DAY.isoformat()},{BANK_CHARGE[0]},{BANK_CHARGE[1]},{BANK_CHARGE[2]},0.00\n",
                encoding="utf-8",
            )
            with d.step("finance", "chooses the bank's statement and clicks Import the bank statement") as page:
                page.locator("#stmtFile").set_input_files(str(statement))
                click_post(page, page.locator("#importStmt"), "/api/payment-runs/statement")
                last = page.locator("#appContent .fin-trail-card .rec-train > li").last  # the run's last stage: Paid, done
                expect(last).to_contain_text("Paid")
                expect(last).to_have_class(re.compile(r"\bis-done\b"))
            d.sync()
            c.same("every invoice is paid", sorted({r[0] for r in q("select status from invoice")}), ["paid"])
            c.same("every order is closed", sorted({r[0] for r in q("select status from po")}), ["closed"])
            c.true(
                "every order carries its closure date and its lines closed (block 13 R2.4)",
                all(r[0] is not None for r in q("select closed_at from po"))
                and sorted({r[0] for r in q("select status from po_line where status <> 'cancelled'")}) == ["closed"],
            )
            c.true("every payment carries the bank's reference", all(r[0] for r in q("select utr from payment")))
            advice = {m["subject"]: m for m in supplier_mails() if m["subject"].startswith("Payment advice")}
            c.same(
                "each supplier paid got one payment advice with the bank's own reference for that payment (the UTR)",
                sorted((s, m["to"].lower(), re.search(r"UTR: (\w+)\.", m["body"]).group(1)) for s, m in advice.items()),  # type: ignore[union-attr]
                sorted((f"Payment advice {r[0]}", contacts[r[1]].lower(), f"UTR{n:06d}") for n, r in enumerate(pay_rows, start=1)),
            )
            with d.step("buyer", "sees in the notifications that the orders are paid and closed") as page:
                d.go("buyer", "my-work")
                page.locator("#notificationBellBtn").click()
                expect(page.locator(".notif-row", has_text="paid and closed").first).to_be_visible()
            d.mark(13)
            reconcile(d, c, q, token, expect, folder, r_imp, imp_po, inv_rows, pay_rows, contract, rate,
                      suppliers[contract["supplier_code"]]["state_code"] != plant_gstin[:2])  # fmt: skip

            # ---------------------------------------------------------------- 11. the control tower and the dashboard agree with what happened
            end_tower = tower()
            c.same("control tower at the end: nothing is left in any stage", sum(end_tower.values()), 0)
            cycle = demo_ui.api("GET", "/api/kpis", token("director")).json()["cycle_time"]
            c.same(
                "KPIs: every stage of the cycle counted the four requests",
                sorted({int(v["cases"]) for v in cycle.values() if isinstance(v, dict) and "cases" in v}),
                [4],
            )
            out.notes.append(
                "kpis at the end: " + json.dumps(demo_ui.api("GET", "/api/kpis", token("director")).json())[:700]
            )
            with d.step("director", "opens the Control tower: everything has moved to its last stage") as page:
                d.go("director", "control-tower")
                expect(page.locator("#ctTower")).to_be_visible()
                expect(page.locator("#ctKpis")).to_be_visible()
            with d.step("director", "opens the Dashboard") as page:
                d.go("director", "dashboard")
                expect(page.get_by_role("region", name="Key figures")).to_be_visible()

            # ---------------------------------------------------------------- 12. the admin changes a policy with a reason; the audit shows it
            reason_text = "Suppliers asked for a day more to quote"
            with d.step(
                "admin", "opens Configuration, Policies; changes 'Days suppliers get to quote' with a reason"
            ) as page:
                d.go("admin", "configuration/policies")
                row = page.get_by_role("row").filter(has_text="Days suppliers get to quote")
                row.get_by_role("button", name="Change", exact=True).click()
                editor = page.locator("#configuration-editor")
                editor.locator('[name="value"]').fill("6")
                editor.get_by_label("Reason", exact=True).fill(reason_text)
                editor.get_by_role("button", name="Save change", exact=True).click()
                expect(row).to_contain_text("6 working days")  # a change applies at once (D60)
                expect(page.get_by_text("Changes waiting for a second administrator")).to_have_count(0)
            c.same(
                "nothing waits for a second administrator (D60)",
                demo_ui.api("GET", "/api/setup/pending", token("admin")).json(),
                [],
            )
            with d.step("admin", "opens the policy's History: the change is there with its reason") as page:
                row.get_by_role("button", name="History", exact=True).click()
                expect(page.locator("#policyHistory")).to_contain_text(reason_text)
                page.locator("#policyHistory").get_by_role("button", name="Close panel", exact=True).click()
            with d.step("admin", "opens Audit log for policy changes: the change is there") as page:
                d.go("admin", "audit-jobs/audit?action=setup.policy")
                expect(page.get_by_role("combobox", name="Action", exact=True)).to_have_value("setup.policy")
                events = page.get_by_role("table", name="Audit events", exact=True).locator("tbody tr[data-row-key]")
                expect(events.first).to_be_visible()
            for who in ("production", "buyer", "store", "ap", "finance"):
                refused(who, "PUT", "/api/setup/policies/default_rfq_response_days", {"value": "9", "reason": "no"})

            # ---------------------------------------------------------------- 13. who did what: nobody did two jobs of one case
            def actors(*actions: str) -> set[str]:
                return {
                    str(r[0])
                    for r in q(
                        "select distinct actor_id from audit_event where action = any(:a) and actor_type = 'user'",
                        a=list(actions),
                    )
                }

            parts = {
                "approved the requests": actors("request.approve"),
                "approved the orders": actors("po.approve"),
                "received the goods": actors("grn.post"),
                "entered the invoices": actors("invoice.enter", "invoice.book"),
                "released the block": actors("invoice.release_block"),
                "planned the run": actors("payment_run.propose"),
                "approved the run": actors("payment_run.approve"),
            }
            out.metrics["people per step (audit log)"] = {k: len(v) for k, v in parts.items()}
            c.true(
                "the audit log names who did each step",
                all(parts.values()),
                str({k: v for k, v in parts.items() if not v}),
            )
            # one Finance person plans and signs a run (owner, 15 Dec: payment_run_single_signer); the receiver, the clerk who
            # entered the invoices and the payer are three different people
            c.true(
                "receiver, AP clerk and payer are three different people (Finance plans and signs the run)",
                parts["planned the run"] == parts["approved the run"]
                and len({*parts["received the goods"], *parts["entered the invoices"], *parts["planned the run"]})
                == sum(len(parts[k]) for k in ("received the goods", "entered the invoices", "planned the run")),
                str({k: sorted(v) for k, v in parts.items()}),
            )
            c.true(
                "the person who entered the invoices did not release the block",
                not (parts["entered the invoices"] & parts["released the block"]),
            )
            c.true(
                "the person who received the goods did not enter an invoice",
                not (parts["received the goods"] & parts["entered the invoices"]),
            )
            unaudited = {
                t: [
                    str(r[0])
                    for r in q(
                        f"select t.{k} from {t} t where not exists (select 1 from audit_event a where a.entity_id = t.{k}) limit 3"
                    )
                ]
                for t, k in (
                    ("request", "no"),
                    ("rfq", "no"),
                    ("po", "no"),
                    ("goods_receipt", "no"),
                    ("invoice", "no"),
                    ("payment_run", "no"),
                )
            }  # noqa: S608
            c.true(
                "every document the journey made has an audit row",
                not any(unaudited.values()),
                str({t: v for t, v in unaudited.items() if v}),
            )

            production_orders(d, c, q, work, mails_to, folder, dataset, on_hand, expected, expect)
            sweep(d, c, out, EMAILS, expect)
            guide_walk(d, c, out)
        except Exception as exc:  # noqa: BLE001 - a failed step is a finding with the step it stopped at
            verdict = "stopped"
            last = d.steps[-1]["did"] if d.steps else "the start"
            out.find(
                "high",
                f"journey: stopped after '{last}': {type(exc).__name__}: {str(exc).splitlines()[0][:300] if str(exc) else ''}",
            )
            out.notes.append(traceback.format_exc(limit=5))
        serious = [x for x in d.problems if " 5" in x[:14] or "page error" in x or "console error" in x]
        if serious:
            out.find(
                "medium",
                f"journey: the browser reported: {serious[:4]}; every refused request: {[x for x in d.problems if x not in serious][:6]}",
            )
        elif d.problems:
            out.find("low", f"journey: the browser saw refused requests: {d.problems[:4]}")
        if c.failed and verdict == "passed":
            verdict = "FAILED"
        steps_total = len(d.steps)
        d.write_transcript(c.facts, verdict)
        out.metrics["steps taken at screens"] = steps_total
        out.metrics["checks passed / failed"] = f"{c.passed} / {c.failed}"
        d.close()
        browser.close()
    ui_api.use_gateway(None)
    pin_today(TODAY)
    out.metrics["transcript and screenshots"] = "evals/results/journeys/"
    out.passed = out.passed and not any(f.severity in ("high", "medium") for f in out.findings)
    db.close()
    return out


# ---- step 13: reconciliation ------------------------------------------------------------------------------------


def small_suppliers(
    d: Journey, c: Any, token: Any, expect: Any, by_supplier: dict[str, list[str]], suppliers: dict[str, Any],
    inv_rows: dict[str, Any],
) -> None:  # fmt: skip
    """On the payment day, before the run: finance sees which small suppliers the law says must be paid, and by when."""
    from p2p.formulas.words import count

    small = [s for s in by_supplier if suppliers[s]["msme_category"] in ("micro", "small")]
    limit = {
        s: min(45, int(suppliers[s]["agreed_payment_days"] or 45)) if suppliers[s]["msme_agreement"] == "true" else 15
        for s in small
    }
    # the goods were accepted the day they came (the seals passed inspection that day): the deadline counts from then
    deadlines = sorted((inv_rows[s][0], TODAY + timedelta(days=limit[s])) for s in small)
    with d.step(
        "finance", "opens Reconciliation, Small suppliers: the micro supplier's invoice and its legal deadline"
    ) as page:
        d.go("finance", "reconciliation")
        page.get_by_role("tab", name=re.compile(r"^Small supplier payments")).click()
        for no, deadline in deadlines:
            left = (deadline - PAY_DAY).days
            words = "Due today" if left == 0 else f"{count(abs(left), 'day')} {'left' if left > 0 else 'late'}"
            expect(page.locator("#msmeBox tr", has_text=no)).to_contain_text(words)
    d.keep(13, "small suppliers")
    msme = demo_ui.api("GET", "/api/reconciliation/msme", token("finance")).json()
    c.same(
        "small suppliers: each unpaid invoice of a micro or small supplier, due the agreed days (at most 45) after acceptance",
        sorted((i["invoice"], date.fromisoformat(i["deadline"])) for i in msme["invoices"]),
        deadlines,
    )


def reconcile(
    d: Journey, c: Any, q: Any, token: Any, expect: Any, folder: Path, r_imp: str, imp_po: str,
    inv_rows: dict[str, Any], pay_rows: list[Any], contract: dict[str, str],
    rate: Any, inter: bool,
) -> None:  # fmt: skip
    """Once everything is paid, finance and AP open Reconciliation: the trace of the contract order, what was received
    and not invoiced, the bank line no payment fits, and a supplier's statement with one planted difference. Every
    figure is worked out here from what the journey did, not read from the platform's answer."""
    supplier = contract["supplier_code"]
    imp_inv = inv_rows[supplier][0]
    imp_pay = next(r for r in pay_rows if r[1] == supplier)
    receipts = [r[0] for r in q("select no from goods_receipt where po_no = :p order by no", p=imp_po)]
    mrs = [
        r[0]
        for r in q(
            "select distinct l.mr_no from material_request_buy b join material_request_line l on l.id = b.mr_line_id "
            "where b.request_no = :r order by 1",
            r=r_imp,
        )
    ]
    with d.step(
        "finance", f"opens Reconciliation, Order trace; traces {imp_po} from the request to the payment"
    ) as page:
        d.go("finance", "reconciliation/trace")  # tracing one document has its own page
        page.locator("#traceNo").fill(imp_po)
        page.locator("#traceGo").click()
        box = page.locator("#traceBox")
        expect(box).to_contain_text(imp_po)
        expect(box).to_contain_text("Restricted")  # Finance does not read the purchase request itself
        for no in (imp_po, *receipts, imp_inv, imp_pay[0]):
            expect(box).to_contain_text(no)
    d.keep(13, "order trace")
    chain = demo_ui.api("GET", f"/api/trace/{imp_po}", token("finance")).json()
    traced = {s["stage"]: [i["no"] for i in s["items"] if i.get("no")] for s in chain["stages"]}  # the request is restricted
    wanted_stages = {
        **({"material_request": []} if mrs else {}),  # the stock request that asked: Finance does not read it either
        "request": [],
        "po": [imp_po],
        "goods_receipt": receipts,
        "invoice": [imp_inv],
        "payment": [imp_pay[0]],
    }
    c.same(
        f"the trace of {imp_po}: its request (restricted), the order, both deliveries, the invoice and the payment "
        "(the trace also names the approval, the acknowledgement and the run)",
        {k: traced.get(k) for k in wanted_stages},
        wanted_stages,
    )
    hidden = {s["stage"]: s.get("restricted") for s in chain["stages"]}
    c.true(
        "the trace says which stages Finance may not read (it does not call them empty)",
        hidden.get("request") is True and (not mrs or hidden.get("material_request") is True),
        str(hidden),
    )
    c.same("the contract order came in two deliveries", len(receipts), 2)

    # goods against invoices: every quantity received is invoiced. Both sides count at the order price, so the seals' higher
    # price, which the buyer accepted on the invoice, is not goods missing
    with d.step(
        "ap", f"opens Reconciliation, Goods vs invoices as of {PAY_DAY:%d %b %Y}: nothing is left open"
    ) as page:
        d.go("ap", "reconciliation")
        page.get_by_role("tab", name=re.compile(r"^Goods vs invoices")).click()  # as of the business day, which is PAY_DAY
        expect(page.locator("#grniBox")).to_contain_text("Every received line is invoiced, and every invoice is received.")
    d.keep(13, "received not invoiced")
    grni = demo_ui.api("GET", f"/api/reconciliation/received-not-invoiced?as_of={PAY_DAY}", token("ap")).json()
    c.same(
        "received not invoiced and invoiced not received: both nothing",
        (Decimal(grni["not_invoiced"]), Decimal(grni["not_received"]), grni["lines"]),
        (Decimal(0), Decimal(0), []),
    )

    # the bank's charge on the statement: no payment fits it, so it waits for a person
    with d.step("finance", "opens Reconciliation, Bank lines: the bank's charge, which no payment fits") as page:
        d.go("finance", "reconciliation")
        page.get_by_role("tab", name=re.compile(r"^Bank lines")).click()
        expect(page.locator("#bankBox")).to_contain_text(BANK_CHARGE[1])
        # the line's status says why it is open when the pointer rests on it
        why = page.locator("#bankBox tr", has_text=BANK_CHARGE[1]).get_by_text("Not matched", exact=True)
        expect(why).to_have_attribute("title", "no payment has this reference")
    d.keep(13, "bank lines")
    open_lines = demo_ui.api("GET", "/api/reconciliation/bank-lines", token("finance")).json()
    c.same(
        "bank lines left open: only the charge; every payment's line matched",
        [(x["utr"], Decimal(x["amount"])) for x in open_lines],
        [(BANK_CHARGE[0], BANK_CHARGE[2])],
    )

    # the impeller supplier's statement: our invoice with freight we never booked, and our payment
    taxable = money(BOUGHT["RM-03"] * Decimal(contract["price"]))
    gst = money(taxable * rate("RM-03") / 100) if inter else 2 * money(taxable * rate("RM-03") / 200)
    ours = taxable + gst
    utr = str(q("select utr from payment where no = :n", n=imp_pay[0])[0][0])
    statement = folder / "deccan-statement.csv"
    # the platform's clock is real: the company went live today, and a statement line before that is "before our
    # records start" (R3.1), so the supplier's invoice line is dated on or after the go-live day
    live_day = demo_ui_live_day(d.db)
    invoice_on = max(TODAY, live_day)
    statement.write_text(
        "date,type,document_no,amount,reference\n"
        f"{invoice_on},invoice,DC/2611/0207,{ours + STATEMENT_EXTRA},Impellers {BOUGHT['RM-03']:f} nos and freight\n"
        f"{PAY_DAY},payment,{utr},{money(imp_pay[2])},NEFT {utr}\n",
        encoding="utf-8",
    )
    with d.step(
        "ap", "opens Reconciliation, Supplier statements; chooses the supplier and its statement; Import and match"
    ) as page:
        d.go("ap", "reconciliation")
        page.get_by_role("tab", name=re.compile(r"^Supplier statements")).click()
        page.locator("#stmtOpen").click()  # the header's Import opens the form
        page.locator("#stmtSupplierPick").fill(supplier)  # a type-ahead over the hidden select
        page.set_input_files("#stmtFile", str(statement))
        page.locator("#stmtGo").click()
        invoice_row = page.locator("#stmtResult tr", has_text="DC/2611/0207")
        expect(invoice_row).to_contain_text("Amount differs")
        expect(invoice_row).to_contain_text(on_screen(STATEMENT_EXTRA))
        expect(page.locator("#stmtResult tr", has_text=utr)).to_contain_text("Matched")
    d.keep(13, "supplier statement")
    kept = demo_ui.api("GET", "/api/reconciliation/vendor-statements", token("ap")).json()
    c.same(
        "the statement: the payment matched, the invoice differs, nothing only on one side",
        [(x["matched"], x["amount_differs"], x["only_theirs"], x["only_ours"]) for x in kept],
        [(1, 1, 0, 0)],
    )
    found = demo_ui.api("GET", f"/api/reconciliation/vendor-statements/{kept[0]['id']}", token("ap")).json()
    c.same(
        f"the invoice on it: ours {ours} ({BOUGHT['RM-03']} at {contract['price']} plus GST), the difference the planted {STATEMENT_EXTRA}",
        [
            (x["our_ref"], Decimal(x["our_amount"]), Decimal(x["difference"]))
            for x in found["results"]
            if x["outcome"] == "amount_differs"
        ],
        [(imp_inv, ours, STATEMENT_EXTRA)],
    )


# ---- steps 1 to 5 from the ERP's production orders -------------------------------------------------------------

MO3 = (
    "PRO-CKN-2627-00003",
    "FG-01",
    20,
    date(2027, 1, 20),
)  # loaded by the store on screen; far from PRO-CKN-2627-00002, so never combined with it


def shows_order(page: Any, expect: Any, q: Any, order: str) -> None:
    """The list names a request by its own number, so the store looks a production order up in the search box: one row, its request."""
    page.locator('#mrList [data-filter-key="all"]').click()  # the list opens on what the store can act on
    page.locator("#mrSearch").fill(order)
    rows = page.locator("#mrList tr[data-row-key]")
    expect(rows).to_have_count(1)
    expect(rows.first).to_have_attribute("data-row-key", q("select no from material_request where order_no = :o", o=order)[0][0])


def production_orders(
    d: Journey, c: Any, q: Any, work: Any, mails_to: Any, folder: Path, dataset: Path,
    on_hand: dict[str, Decimal], bought: dict[str, tuple[str, Decimal, Decimal]], expect: Any,
) -> None:  # fmt: skip
    """The store loads one more production order from the ERP, runs the store check (PRO-CKN-2627-00001 and PRO-CKN-2627-00002 came with the company),
    issues what PRO-CKN-2627-00001 holds; PRO-CKN-2627-00001's shortfall request, made by the system, needs no approval; the buyer
    sees each line's buying route. The oracle: the stock the journey left (the books plus what it received), each
    order's bill of materials, earliest need-by first; prices from the contract, else the journey's own last price
    paid, else the standard price in force."""
    items = {r["code"]: r for r in lib.rows("master", "item", dataset)}
    bom: dict[str, list[dict[str, str]]] = {}
    for r in lib.rows("inputs", "bom", dataset):
        bom.setdefault(r["product_code"], []).append(r)
    orders = [
        (r["order_no"], r["product_code"], D_(r["qty"]), date.fromisoformat(r["need_by"]))
        for r in lib.rows("inputs", "production_order", dataset)
    ]
    orders.append((MO3[0], MO3[1], Decimal(MO3[2]), MO3[3]))
    # the ERP's MRP results come with the company too: one material request per plan and location (block 1, task 6.4),
    # its materials as the MRP rows give them
    for r in lib.rows("inputs", "mrp_result", dataset):
        no = f"{r['plan_no']}/{r['location_code']}"
        if no not in bom:
            orders.append((no, no, Decimal(1), date.fromisoformat(r["need_by"])))
        bom.setdefault(no, []).append({"item_code": r["item_code"], "qty": r["qty"], "unit": r["unit"]})
    contract = {
        p["item_code"]: Decimal(p["price"])
        for p in lib.rows("master", "price_record", dataset)
        if p["contract_code"] and p["valid_from"] <= PAY_DAY.isoformat() <= (p["valid_to"] or "9999")
    }
    # the standard price is the version in force on the business day (copper wire's price list rose on 1 December)
    standard = {
        r["item_code"]: Decimal(r["price"])
        for r in lib.rows("master", "item_standard_price", dataset)
        if r["status"] == "active" and r["effective_from"] <= PAY_DAY.isoformat() <= (r["effective_to"] or "9999")
    }
    last_paid = {item: price for item, _, price in bought.values()}
    stock = dict(on_hand)
    for item, qty, _ in bought.values():
        stock[item] = stock.get(item, Decimal(0)) + qty
    # what the journey's own material needs already hold is not free for the orders (the checks of the three needs were
    # confirmed and read on screen above)
    for item, held_qty in q(
        "select l.item_code, sum(l.reserved_qty) from material_request_line l join material_request m on m.no = l.mr_no "
        "where m.order_no <> all(:o) group by l.item_code",
        o=[o[0] for o in orders],
    ):
        stock[item] = stock.get(item, Decimal(0)) - Decimal(held_qty)
    held: dict[str, dict[str, Decimal]] = {}
    buy: dict[str, dict[str, tuple[Decimal, Decimal]]] = {}
    for no, product, qty, _ in sorted(orders, key=lambda o: o[3]):
        held[no], buy[no] = {}, {}
        for part in bom[product]:
            item, need = part["item_code"], Decimal(part["qty"]) * qty
            take = min(need, max(stock.get(item, Decimal(0)), Decimal(0)))
            stock[item] = stock.get(item, Decimal(0)) - take
            held[no][item] = take
            if need > take:
                price = contract.get(item) or last_paid.get(item) or standard[item]
                buy[no][item] = (max(need - take, Decimal(items[item]["moq"] or 0)), price)

    # step 1: the ERP's production order and its component lines, loaded on the Material requests screen
    files = {
        "production_order": f"order_no,product_code,qty,need_by,reason\n{MO3[0]},{MO3[1]},{MO3[2]},{MO3[3]},SO-1107\n",
        "production_order_line": "order_no,item_code,qty,unit,need_by\n"
        + "".join(
            f"{MO3[0]},{p['item_code']},{Decimal(p['qty']) * MO3[2]},{p['unit']},{MO3[3]}\n" for p in bom[MO3[1]]
        ),
    }
    with d.step(
        "store",
        "opens Material requests: PRO-CKN-2627-00001 and PRO-CKN-2627-00002 from the ERP, nothing set aside yet",
    ) as page:
        d.go("store", "material-requests")
        for no in ("PRO-CKN-2627-00001", "PRO-CKN-2627-00002"):
            shows_order(page, expect, q, no)
    # the ERP's file arrives by the nightly load (the system), not from the storekeeper: the person who raised a
    # material need cannot confirm its stock check (G13), and the storekeeper is the only one who confirms
    from e30_demo_runs import click_post
    from p2p.platform import audit, tenants  # noqa: PLC0415
    from p2p.requests import demand  # noqa: PLC0415

    for kind, body in files.items():
        path = folder / f"{kind}.csv"
        path.write_text(body, encoding="utf-8")
        report = demand.import_demand(
            d.db, path, actor=audit.SYSTEM, kind=kind, tenant=tenants.slug_of(str(d.db.get_bind().engine.url.database))
        )
        d.db.commit()
        c.true(f"the ERP load of {path.name} loaded its rows", report.rows_loaded > 0, demand.summary(report))
    with d.step("store", f"opens Material requests: {MO3[0]} has come in from the ERP") as page:
        d.go("store", "material-requests")
        shows_order(page, expect, q, MO3[0])
    d.mark(1)
    d.sync()
    by_order = {
        r[0]: r[1] for r in q("select order_no, no from material_request where order_no <> no")
    }  # not the needs people typed in
    c.same(
        "one material request per production order, PRO-CKN-2627-00003 loaded on screen",
        sorted(by_order),
        sorted(o[0] for o in orders),
    )

    # step 2: the store check is proposed, then the storekeeper confirms each material request
    work()  # the jobs of the needs typed in earlier set their stock aside first, so the proposals below start from true figures
    d.sync()
    with d.step("store", "clicks Run store check: proposals wait for the storekeeper") as page:
        page.locator("#mrCheck").click()
        expect(page.locator("#mrNote")).to_contain_text(
            "Nothing is set aside and nothing is bought until the storekeeper confirms it"
        )
    d.mark(2)
    d.sync()
    c.same(
        "the proposed checks set nothing aside",
        [
            r[0]
            for r in q(
                "select sum(l.reserved_qty) from material_request_line l where l.mr_no = any(:n) group by l.mr_no",
                n=list(by_order.values()),
            )
            if Decimal(r[0]) != 0
        ],
        [],
    )
    c.same(
        "the proposed checks raise no shortfall draft",
        q("select count(*) from request where source_ref = any(:n)", n=list(by_order.values()))[0][0],
        0,
    )
    check_nos = [
        r[0]
        for r in q(
            "select no from stock_check where status = 'proposed' and mr_no = any(:n) order by no",
            n=list(by_order.values()),
        )
    ]
    lines_sql = (
        "select c.no, c.status, l.item_code, l.need_qty, l.reserved_qty, l.from_stock, l.uncovered, l.free, l.from_incoming "
        "from stock_check c join stock_check_line l on l.check_id = c.id where c.mr_no = any(:n) order by c.no, l.item_code"
    )
    c.facts.append("stock checks as proposed: " + str(q(lines_sql, n=list(by_order.values()))))
    # The storekeeper confirms the check of the earliest need-by first, so it gets the shelf stock (the oracle below). Each
    # confirmation moves stock, so every other open check is replaced by a fresh one the next time it is confirmed
    # (stock_check.py: two confirmations never set the same stock aside twice): about n(n+1)/2 presses for n orders.
    pending_sql = (
        "select c.no from stock_check c join material_request m on m.no = c.mr_no "
        "where c.status = 'proposed' and c.mr_no = any(:n) order by m.need_by, m.no, c.no"
    )
    for _ in range(40):
        pending = [r[0] for r in q(pending_sql, n=list(by_order.values()))]
        if not pending:
            break
        before = len(d.problems)
        try:
            demo_ui.confirm_stock_check(d, "store", pending[0])
        except AssertionError as exc:
            if "Stock changed for" not in str(exc):
                raise
            # the refusal is the designed answer, and the browser logs it as a 409 console error: not a finding
            d.problems[before:] = [x for x in d.problems[before:] if "409" not in x]
            c.facts.append(f"replaced before it could be confirmed: {str(exc)[:200]}")
    shortfalls = [
        r[0]
        for r in q(
            "select distinct r.no from request r where r.source_ref = any(:n) order by r.no",
            n=list(by_order.values()),
        )
    ]
    for request_no in shortfalls:
        demo_ui.submit_request(d, "buyer", request_no)
    work()  # the approval emails go out from the job worker
    got = {}
    for order, item, reserved in q(
        "select m.order_no, l.item_code, l.reserved_qty from material_request_line l join material_request m on m.no = l.mr_no"
    ):
        got.setdefault(order, {})[item] = Decimal(reserved)
    c.same(
        "each line sets aside what the oracle says (earliest need-by first, after the journey's receipts)",
        {no: lines for no, lines in got.items() if no in held},  # the journey's own needs were checked on their screens
        held,
    )
    requests: dict[str, str] = {}
    for order, want in buy.items():
        rows = q(
            "select distinct r.no from request r join request_line l on l.request_no = r.no "
            "where l.reason like :o and r.status <> 'cancelled'",
            o=f"Short for {order} (%",
        )
        if not want:
            c.same(f"{order} lacks nothing and buys nothing", rows, [])
            continue
        requests[order] = rows[0][0] if rows else ""
        lines = {
            r[0]: (Decimal(r[1]), Decimal(r[2]))
            for r in q("select item_code, qty, est_price from request_line where request_no = :n", n=requests[order])
        }
        c.same(
            f"{order}: its request buys the shortfall at contract, else last price paid, else standard price",
            lines,
            want,
        )

    # step 3: the requisition the system made from the store check (owner rule 9 Dec: a request the system makes is
    # approved when it is made, at any value, so nobody is asked to approve it)
    first = min((o for o in orders if buy[o[0]]), key=lambda o: o[3])[0]
    r_no = requests[first]
    value = money(sum((qty * price for qty, price in buy[first].values()), Decimal(0)))
    with d.step("buyer", f"opens {r_no} for {first}: the shortfall lines, the estimate, and in History that it needs no approval") as page:
        d.go("buyer", f"requisitions/{r_no}")
        expect(page.locator("#appContent")).to_contain_text(f"Short for {first}")
        expect(page.locator("#appContent")).to_contain_text("Store check")
        expect(page.locator("#appContent")).to_contain_text(rupees(value)[:-3])
        page.get_by_role("tab", name="History").click()
        expect(page.locator("#appContent")).to_contain_text("No approval needed: made by the system from a stock check")
    d.mark(3)
    # the request page does not show the budget check, so the check made when the request was submitted is read from the record
    c.same(
        f"{r_no} was checked against the budget and is within it",
        sorted({str(r[0]) for r in q("select jsonb_array_elements(budget_check)->>'status' from request where no = :n", n=r_no)}),
        ["ok"],
    )
    c.same(
        f"{r_no} (Rs {value}) is approved when it is made: the system made it from a stock check",
        q("select status, total_value from request where no = :n", n=r_no)[0],
        ("approved", value),
    )

    # the store issues what PRO-CKN-2627-00001 holds at production start
    before = {r[0]: Decimal(r[1]) for r in q("select item_code, on_hand from stock_level")}
    with d.step("store", "clicks Issue for production on PRO-CKN-2627-00001, then Issue what is set aside") as page:
        d.go("store", f"material-requests/{by_order['PRO-CKN-2627-00001']}")
        page.get_by_role("button", name="Issue for production", exact=True).click()
        page.locator("#mrSave").click()
        dialog = page.get_by_role("dialog").filter(has_text="Issue stock to PRO-CKN-2627-00001?")  # the app's own confirmation
        dialog.get_by_role("button", name="Issue stock", exact=True).click()
        expect(page.locator("#mrNote")).to_contain_text("Issued")
    d.sync()
    after = {r[0]: Decimal(r[1]) for r in q("select item_code, on_hand from stock_level")}
    c.same(
        "the issue moved exactly what PRO-CKN-2627-00001 held",
        {i: before[i] - after[i] for i in before if before[i] != after[i]},
        {i: x for i, x in held["PRO-CKN-2627-00001"].items() if x},
    )

    # step 4: no approval, so no link: nobody is emailed one, and the audit log says the system's own request approved itself
    # (the emailed link and its code are walked through above, for the copper wire request a person raised)
    asked = [
        key
        for key in ("planthead", "director", "purchasemanager")
        if any("/approve/" in m["body"] and r_no in m["body"] + m["subject"] for m in mails_to(key))
    ]
    c.same(f"nobody is emailed an approval link for {r_no}", asked, [])
    c.same(
        f"the audit log says {r_no} approved itself, made by the system from a stock check",
        sorted(  # the request may hold the ERP's MRP lines as well
            "a stock check" in str(r[0]).split(", ")
            for r in q(
                "select after->>'system_request' from audit_event where entity = 'request' and entity_id = :n "
                "and action = 'request.auto_approve'",
                n=r_no,
            )
        ),
        [True],
    )
    d.mark(4)

    # step 5: the buying route of each line: the buyer chooses how to buy the approved request (auto_source_requests is off
    # and the worker only sources a company that has it on)
    with d.step("buyer", f"opens the approved request {r_no} and chooses how to buy it") as page:
        d.go("buyer", f"requisitions/{r_no}")
        page.locator("#appContent [data-line-step=source]").first.click()  # the buying rules decide each line's route
        dialog = page.get_by_role("dialog", name=f"Choose how to buy {r_no}?")
        click_post(page, dialog.locator(".btn-primary"), f"/api/requisitions/{r_no}/source")
    d.sync()
    work()
    routes = {r[0]: (r[1], r[2]) for r in q(
        "select l.item_code, s.route, s.route_rule from sourcing_decision s join request_line l "
        "on l.request_no = s.request_no and l.line_no = s.line_no where s.request_no = :n", n=r_no)}  # fmt: skip
    c.true(
        f"every line of {r_no} has a buying route and its rule",
        set(routes) == set(buy[first]) and all(r and v for r, v in routes.values()),
        str(routes),
    )
    on_contract = sorted(i for i in buy[first] if i in contract)
    c.same(
        "the lines with a contract take the contract route",
        sorted(i for i, (r, _) in routes.items() if r == "contract"),
        on_contract,
    )
    c.facts.append(f"buying routes of {r_no}: {routes}")
    with d.step("buyer", f"opens {r_no}: each line shows its buying route and why") as page:
        d.go("buyer", f"requisitions/{r_no}")
        expect(page.locator("#appContent")).to_contain_text("Contract")
    d.mark(5)
    contract_po = q("select status, touchless from po where request_no = :n and contract_code is not null", n=r_no)
    c.true(f"the contract lines of {r_no} became an order at once", bool(contract_po), str(contract_po))


def D_(value: str) -> Decimal:
    return Decimal(value)


def demo_ui_checks(out: Outcome) -> Any:
    from e30_demo_runs import Checks

    return Checks(out, "journey")


# ---- every screen of every role, at laptop and phone width ---------------------------------------------------

BAD_WORDS = re.compile(
    r"Couldn.t load|Could not load|\[object Object\]|\bundefined\b|\bNaN\b|\{\"|Traceback|Internal Server Error"
)
CODE_LIKE = re.compile(r"\b(?:admin|request|po|rfq|invoice|payment|grn|supplier|contract|stock)\.[a-z_]+\b")


SCREENS_AT_LEAST = {  # fewer screens than this in a role's side menu means the sweep no longer finds the menu (a sweep that visits nothing must fail)
    "production": 3, "operations": 15, "planthead": 6, "director": 6, "purchasemanager": 6, "buyer": 7,
    "store": 12, "quality": 5, "ap": 8, "finance": 7, "admin": 10,
}  # fmt: skip


def menu_routes(page: Any) -> list[tuple[str, str]]:
    """Every screen the side menu of the signed-in person leads to: the pages folded under an area's heading are links in the
    menu too (hidden until the heading is opened), so every link is read, shown or not."""
    links = page.locator("#navList a.nav-item[href^='#/']").evaluate_all(
        "els => els.map(e => [e.getAttribute('href').slice(2), e.textContent.trim().replace(/\\s+/g, ' ')])"
    )
    return list(dict(links).items())


def sweep(d: Journey, c: Any, out: Outcome, emails: dict[str, str], expect: Any) -> None:
    """Every screen a role can open: no browser error, no blank panel, no 'couldn't load', no raw JSON or code, no sideways scroll."""
    viewports = (("laptop 1440x900", {"width": 1440, "height": 900}), ("phone 390x844", {"width": 390, "height": 844}))
    visited = 0
    listed: dict[str, int] = {}
    for key in emails:
        page = d.pages[key]
        d.go(key, "my-work")
        routes = menu_routes(page)
        listed[key] = len(routes)
        c.true(
            f"{NAMES[key]}: the side menu leads to {len(routes)} screens (at least {SCREENS_AT_LEAST[key]}, with the Dashboard)",
            len(routes) >= SCREENS_AT_LEAST[key] and any(r == "dashboard" for r, _ in routes),
            ", ".join(r for r, _ in routes),
        )
        for label, size in viewports:
            page.set_viewport_size(size)
            for route, title in routes:
                d.go(key, route)
                page.wait_for_timeout(250)
                technical = route.startswith("audit-jobs")  # the logs name actions by their codes, on purpose
                judge(d, c, f"{NAMES[key]}: {title} ({route}) at {label}", page, "#appContent", technical=technical)
                d.collect(key)
                visited += 1
        page.set_viewport_size(demo_ui.LAPTOP)
    out.metrics["screens swept (role x screen x width)"] = visited
    out.metrics["screens in each role's menu"] = ", ".join(f"{k} {n}" for k, n in listed.items())


def judge(d: Journey, c: Any, what: str, page: Any, area: str, *, technical: bool = False) -> None:
    box = page.locator(area).first
    try:  # a screen that is still loading is not blank: give it a few seconds on a busy machine
        page.wait_for_function(
            "a => { const e = document.querySelector(a); return !!e && e.innerText.trim().length >= 15; }",
            arg=area,
            timeout=5000,
        )
    except Exception:  # noqa: BLE001, S110 - what is on screen is judged below
        pass
    shown = box.inner_text() if box.count() else page.locator("body").inner_text()
    wide = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    problems = []
    if len(shown.strip()) < 15:
        problems.append("blank")
    if BAD_WORDS.search(shown):
        problems.append(f"error or raw text: {BAD_WORDS.search(shown).group(0)!r}")  # type: ignore[union-attr]
    if CODE_LIKE.search(shown) and not technical:
        problems.append(f"a raw code: {CODE_LIKE.search(shown).group(0)!r}")  # type: ignore[union-attr]
    if wide > 2:
        problems.append(f"the page scrolls sideways by {wide}px")
    c.true(f"{what}: no blank panel, error, raw code or sideways scroll", not problems, "; ".join(problems))


# ---- the guides, followed as a new user -----------------------------------------------------------------------


def guide_visits(d: Journey, c: Any) -> None:
    """The screens the guides send a person to that the journey itself never opens, opened as that person would and closed
    again: nothing is saved, nothing is loaded (a file is only checked, which writes nothing)."""
    from playwright.sync_api import expect

    watched = (
        "audit_event", "production_order", "demand_import", "demand_change", "material_request", "invoice", "org_user", "user_role",
    )  # fmt: skip

    def counts() -> dict[str, int]:
        d.db.rollback()
        found = {t: int(d.db.execute(text(f"select count(*) from {t}")).scalar_one()) for t in watched}
        d.db.rollback()
        return found

    before = counts()

    def look(page: Any) -> None:
        # the recorder reads the screen whenever the page changes; opening a menu only restyles it, so ask it to look again
        page.evaluate("() => document.body.append(document.createComment(''))")

    with d.step("store", "opens Stock checks, opens a check to confirm and looks at Lower a quantity, then closes it") as page:
        d.go("store", "store-check")
        page.locator("#appContent tbody tr").get_by_role("button", name="Confirm", exact=True).first.click()
        panel = page.locator("dialog[open]")
        panel.get_by_role("button", name="Lower a quantity").click()
        expect(panel.get_by_role("button", name="Save correction")).to_be_visible()
        page.locator("#scCorrectionCancel").click()
        expect(panel.get_by_role("button", name="Confirm and set aside")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("dialog[open]")).to_have_count(0)
    with d.step("store", "opens a material request from Issue: the issue form, then Cancel request under More; nothing is saved") as page:
        d.go("store", "material-requests")
        expect(page.locator("#appContent tbody tr").first).to_be_visible()  # the list has loaded
        issue = page.locator("#appContent").get_by_role("link", name="Issue")
        if issue.count():
            issue.first.click()  # the list's next step opens the issue form
            expect(page.locator("#mrSave")).to_have_text("Issue what is set aside")
            page.locator("#mrBack").click()
        else:
            page.locator("#appContent tbody tr").first.click()
        page.get_by_role("button", name="More").first.click()
        look(page)
        page.get_by_role("button", name="Cancel request").click()  # the form asks for a reason; nothing is cancelled
        expect(page.locator("#mrWhy")).to_be_visible()
        look(page)
        page.locator("#mrBack").click()
    d.db.rollback()
    product = d.db.execute(text("select parent_item_code from bom where status = 'active' order by parent_item_code limit 1")).scalar_one()
    d.db.rollback()
    one_order = f"order_no,product_code,qty,need_by,reason\nPRO-GUIDE-CHECK,{product},1,2027-01-15,Checked only\n"
    with d.step("store", "opens Demand imports, checks a file (nothing is loaded) and opens Import history") as page:
        d.go("store", "demand")
        expect(page.get_by_role("tab", name="Load from the ERP")).to_be_visible()
        page.get_by_role("button", name="Continue").click()
        page.locator("#dmFile").set_input_files({"name": "check-only.csv", "mimeType": "text/csv", "buffer": one_order.encode()})
        page.get_by_role("button", name="Check file").click()
        expect(page.get_by_role("button", name="Load file")).to_be_visible()  # the check is done; Load file is not pressed
        page.get_by_role("tab", name="Import history").click()
        expect(page.locator("#appContent")).to_contain_text("Earlier imports")
        page.get_by_role("tab", name="Changes and cases").click()
        expect(page.locator("#appContent")).to_contain_text(re.compile("No open cases|Next step"))
    with d.step("ap", "opens Enter manually and sets the invoice basis to a bill with no purchase order") as page:
        d.go("ap", "invoices")
        page.get_by_role("link", name="Enter manually").click()
        page.get_by_label("Invoice basis").select_option(value="non_po")
        expect(page.get_by_role("button", name="Enter the bill")).to_be_visible()  # not pressed
        d.go("ap", "invoices")
    with d.step("admin", "opens Users and roles: Add person, a person's Other changes, Role permissions") as page:
        page.locator("#navGroups").get_by_role("link", name="Users and roles").click()
        page.get_by_role("button", name="Add person").click()
        expect(page.locator("dialog[open]").get_by_role("button", name="Send invite")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("dialog[open]")).to_have_count(0)
        page.get_by_role("button", name="Change").first.click()
        panel = page.locator("dialog[open]")
        panel.locator("summary", has_text="Other changes").click()
        picker = panel.locator("select[name=change]")
        for option in picker.locator("option").all_inner_texts():  # Set approval limit, Change manager, ...
            picker.select_option(label=option)
        page.keyboard.press("Escape")
        page.locator("dialog.suite-confirm[open]").get_by_role("button", name="Discard").click()  # nothing was saved
        expect(page.locator("dialog[open]")).to_have_count(0)
        page.get_by_role("tab", name="Role permissions").click()
        expect(page.locator("#appContent")).to_contain_text("Search permissions")
    with d.step("admin", "opens Rules and settings: Approvers, Test approvals, then Buying rules and each of its parts") as page:
        page.locator("#navGroups").get_by_role("link", name="Rules and settings").click()
        for tab in ("Approvers", "Test approvals"):
            page.get_by_role("tab", name=tab).click()
            expect(page.get_by_role("tab", name=tab)).to_have_attribute("aria-selected", "true")
        page.get_by_role("link", name="Buying rules").first.click()
        for part in ("Buying route", "Supplier selection", "Touchless orders", "Price thresholds", "Single-source items", "Bills without a PO"):
            page.locator("#appContent").get_by_text(part, exact=True).first.click()
            expect(page.locator("#appContent")).to_contain_text(part)
            if part != "Bills without a PO":
                expect(page.get_by_role("button", name=re.compile("New version|Add item"))).to_be_visible()
    c.same("looking at these screens saved nothing (rows of the main tables before and after)", counts(), before)


# Names a guide gives for a state this journey never reaches: a contract price that needs a review (E124 proves the review
# itself). They are looked for as a button in the screen's own file instead, and the walk says so.
NOT_REACHED = {("buyer", "Ask for quotes"): "requisitions.js", ("buyer", "Buy on contract"): "requisitions.js"}


def guide_walk(d: Journey, c: Any, out: Outcome) -> None:
    """The first task of each role's guide: every name the guide tells the person to click or read was on a screen of that role
    during the journey, with the same words. The screens the journey does not open itself are opened first (`guide_visits`)."""
    guide_visits(d, c)
    for key, (slug, hint) in GUIDE_OF.items():
        heading, labels = guide_labels(slug, hint)
        pool = d.seen_words.get(key, set())
        # approvers' first task is in two parts: the manager follows the request steps, the plant head the order steps
        missing = [lb for lb in labels if not any(lb.lower().replace("…", "") in w for w in pool)]
        for label in [lb for lb in missing if (key, lb) in NOT_REACHED]:
            source = (lib.ROOT / "ui" / "js" / "views" / NOT_REACHED[key, label]).read_text(encoding="utf-8")
            c.true(
                f"{NAMES[key]}: '{label}' is a button of {NOT_REACHED[key, label]} (the journey has no contract price to review, so "
                "it was not seen on a screen)",
                f">{label}</button>" in source,
            )
            missing.remove(label)
        c.true(
            f"{NAMES[key]} can do '{heading}' exactly as {slug}.md says: every name it uses was on their screens ({len(labels)} names)",
            not missing,
            f"not seen: {missing}",
        )
