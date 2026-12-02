"""Fill the main demo company (Apex Pumps) with cases at every stage of the flow, so a walk-through can start in the
middle.

    python -m p2p.cli demo populate apex          (after `demo reset apex`; `--reset` does both)

The API and its services make the documents under the role logins. The company must have no requests yet, and the
database must be on this machine. Apex also gets twelve months of settled purchases after the live cases are made.

What it leaves behind (dates are relative to today):

    a quotation request from the stock check waiting to be sent,
    a draft, a request the store's check found short waiting for the plant head, one waiting for the director,
    a quotation request sent with quotes in and waiting for an award,
    an order made from an award and waiting for the purchase manager, an approved order waiting to be sent,
    a sent and acknowledged order at version 2 (its delivery terms changed: the versions can be compared), a
    part-received order, a fully received order waiting for an invoice,
    an invoice approved and not due yet, a blocked invoice waiting for release,
    a payment run waiting for the director, an approved run with its bank file made, and one case paid and closed,
    a period RFQ whose award waits for the director, a quotation request with a negotiation brief (block 6), and one
    that closed with too few quotes and is a case for the buyer.

Two spares are used up and left without any request, so "Check stock levels" still has something to suggest.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

import p2p.platform.demo as demo
from p2p.agents import autonomy
from p2p.approvals import workflow as request_workflow
from p2p.formulas import material as material_rules
from p2p.formulas.calendar import IST, business_now, business_today, pin_today, today_is_pinned
from p2p.formulas.orders import current_gst_rate
from p2p.invoices import bank_statement, einvoice, price_measures, runs, settlement
from p2p.main import app
from p2p.orders import quotes
from p2p.orders import service as ordering
from p2p.orders.document import Pdf
from p2p.platform import audit, reference, routing, settings, tenants, users, worker
from p2p.platform.sod import Actor, user
from p2p.receiving import goods
from p2p.receiving import stock as stock_service
from p2p.requests import drafts, estimates, forward_buy, replenishment
from p2p.sourcing import autopilot_buying, benchmarks, closing, negotiations
from p2p.sourcing import service as sourcing

REQUESTER, STORE, BUYER = "Production Manager", "Storekeeper", "Buyer"
AP, FINANCE = "AP Executive", "Finance Manager"
PAYMENT_PREPARER = "Finance Executive"
PURCHASE_MANAGER, DIRECTOR = "Purchase Manager", "Director"
LOCATION = "PLT-CKN"
GAP = 14  # an order of the same item a fortnight apart is not taken for a repeat

# Stages in the order they are made; the key is the label shown in the report and checked by the test. The first
# group is what a walk-through of the start of the flow needs; the later stages are made after it and a failure there
# leaves the first group in place.
EARLY = (
    "stock check: quotation request waiting to be sent",
    "new request: draft",
    "new request: waiting for the plant head",
    "new request: waiting for the director",
    "quotation request sent, quotes in, waiting for an award",
)
LATER = (
    "order from an award, waiting for the purchase manager",
    "approved order, waiting to be sent",
    "order sent and acknowledged",
    "order part received",
    "order received, waiting for an invoice",
    "invoice approved, not due yet",
    "invoice blocked, waiting for release",
    "payment run waiting for the director",
    "payment run approved, bank file made",
    "paid and closed",
    "period RFQ: award waiting for the director",
    "quotation request with a negotiation brief",
    "quotation request closed short, a case for the buyer",
    "goods above an order, waiting for the buyer",
    "bill without an order, waiting for authorisation",
    "order short-closed, supply done and money open",
)
STAGES = EARLY + LATER


@dataclass
class Populated:
    slug: str
    cases: dict[str, str] = field(default_factory=dict)  # stage -> document number
    low_items_left: list[str] = field(default_factory=list)
    stopped: str | None = None  # why the later stages were not all made (the early ones are in place)


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class _Run:
    def __init__(self, slug: str) -> None:
        self.slug = slug
        self.client = TestClient(app)
        self.db = Session(routing.engine_for(slug))
        self.today = business_today()
        self._tokens: dict[str, dict[str, str]] = {}
        people = self.db.execute(text("select code, designation, email from org_user")).all()
        self._email: dict[str, str] = {r[1]: r[2] for r in people}
        self._designation: dict[str, str] = {r[0]: r[1] for r in people}
        self._invoice_seq = 0
        self._used: dict[str, int] = {}
        self.out = Populated(slug)

    @property
    def payer(self) -> str:
        return PAYMENT_PREPARER if PAYMENT_PREPARER in self._email else FINANCE

    # ---- plumbing -------------------------------------------------------------------------------------

    def who(self, designation: str) -> dict[str, str]:
        if designation not in self._tokens:
            email = self._email.get(designation)
            if email is None:
                raise demo.DemoError(f"the company has nobody with the designation '{designation}'")
            r = self.client.post("/api/auth/login", json={"email": email, "password": demo.DEV_PASSWORD})
            if r.status_code != 200:
                raise demo.DemoError(f"{email} cannot sign in with the demo password (run `demo reset` first)")
            self._tokens[designation] = {"Authorization": "Bearer " + r.json()["access_token"]}
        return self._tokens[designation]

    def login(self, designation: str) -> int:
        found = users.user_id_by_email(self.slug, self._email.get(designation, ""))
        if found is None:
            raise demo.DemoError(f"the company has no {designation} login")
        return found

    def call(
        self, designation: str, method: str, path: str, body: dict[str, Any] | None = None, *, expect: int = 200
    ) -> Any:
        self.db.rollback()
        r = self.client.request(method, path, json=body, headers=self.who(designation))
        self.db.rollback()
        if r.status_code != expect:
            raise demo.DemoError(f"{designation}: {method} {path} gave {r.status_code}: {r.text[:200]}")
        return r.json()

    def q(self, sql: str, **params: Any) -> list[Any]:
        self.db.rollback()
        return list(self.db.execute(text(sql), params).all())

    def work(self) -> None:
        """Let the worker run this company's jobs until none are left (sourcing, ordering, emails)."""
        self.db.commit()
        for _ in range(80):
            if not worker.run_once(tenant=self.slug):
                break
        self.db.rollback()

    def day(self, plus: int = 0) -> str:
        return (self.today + timedelta(days=plus)).isoformat()

    # ---- requests -------------------------------------------------------------------------------------

    def free_stock(self, item: str) -> Decimal:
        """What the store can set aside of an item at the plant now: the figure a check works from (usable stock less what
        other open material requests hold, less the safety stock)."""
        found = stock_service.stock_levels(self.db, location=LOCATION, item=item)
        if not found:
            return Decimal(0)
        level = found[0]
        return max(material_rules.free_stock(level.on_hand, level.reserved, level.safety_stock), Decimal(0))

    def stocked_request(self, lines: list[tuple[str, int]], why: str, *, submit: bool = True, gap: int = 0) -> str:
        """A request for stocked items, made the way the people make it: the production manager asks the store (a material
        request and the check it proposes), a storekeeper confirms what is in stock, and the draft request for the rest is
        submitted. `lines` is what is to be bought: the store is asked for that much more than it holds, so its check
        leaves exactly that to buy. Returns the request number."""
        wanted = [(code, qty + int(self.free_stock(code))) for code, qty in lines]
        made = self.call(
            REQUESTER,
            "POST",
            "/api/requisitions",
            {
                "lines": [{"item_code": code, "qty": str(qty)} for code, qty in wanted],
                "need_by": self.day(7 + gap * GAP),
                "location": LOCATION,
                "reason": why,
            },
        )
        asked = list(made.get("material_request_nos") or [])
        if len(asked) != 1:
            raise demo.DemoError(f"{why} should ask the store for one material request, asked {asked}")
        checks = self.call(STORE, "GET", f"/api/store-checks?mr_no={asked[0]}")
        if len(checks) != 1:
            raise demo.DemoError(f"{asked[0]} should have one stock check waiting, has {len(checks)}")
        confirmed = self.call(STORE, "POST", f"/api/store-checks/{checks[0]['no']}/confirm", {})
        left = list(confirmed.get("requests") or [])
        if len(left) != 1:
            raise demo.DemoError(f"the store check on {asked[0]} should leave one draft request, left {left}")
        no = str(left[0])
        bought = {
            str(row[0]): int(Decimal(row[1]))
            for row in self.q("select item_code, qty from request_line where request_no = :n", n=no)
        }
        if bought != dict(lines):
            raise demo.DemoError(f"the store check on {asked[0]} should leave {lines} to buy, left {bought}")
        if submit:
            self.call(REQUESTER, "POST", f"/api/requisitions/{no}/submit", {"override_reason": "A separate job"})
        return no

    def waiting_on(self, no: str) -> str | None:
        """The designation of whoever the request waits for, or None."""
        waiting = self.q(
            "select approver from approval_step where request_no = :n and status = 'pending' order by step limit 1",
            n=no,
        )
        return self._designation[waiting[0][0]] if waiting else None

    def approve_request(self, no: str) -> None:
        """Whoever the rules name for it approves (nothing to do when it approved itself)."""
        while (who := self.waiting_on(no)) is not None:
            self.call(who, "POST", f"/api/requisitions/{no}/approve", {})

    def orders_of(self, request_no: str) -> list[str]:
        return [
            r[0] for r in self.q("select distinct po_no from po_line where request_no = :r order by 1", r=request_no)
        ]

    def contract_order(self, item: str, qty: int, why: str) -> tuple[str, str]:
        """A request for a contract item, approved, and the order the worker makes from the contract price. A later
        request for an item already used is dated a fortnight further on, so it is not taken for a repeat."""
        self._used[item] = self._used.get(item, -1) + 1
        no = self.stocked_request([(item, qty)], why, gap=self._used[item])
        self.approve_request(no)
        self.work()
        orders = self.orders_of(no)
        if len(orders) != 1:
            raise demo.DemoError(f"request {no} for {item} should give one order from the contract, gave {orders}")
        return no, orders[0]

    # ---- quotation requests ---------------------------------------------------------------------------

    def rfq_of(self, request_no: str) -> tuple[str, int | None]:
        rows = self.q("select no, proposal_id from rfq where request_no = :r order by no", r=request_no)
        if len(rows) != 1:
            raise demo.DemoError(f"request {request_no} should have one quotation request, has {len(rows)}")
        return str(rows[0][0]), rows[0][1]

    def send_rfq(self, rfq: str, proposal: int | None) -> None:
        if proposal is None:
            raise demo.DemoError(f"{rfq} has no 'send' decision waiting")
        self.call(BUYER, "POST", f"/api/admin/proposals/{proposal}/approve", {})
        self.work()

    def invited(self, rfq: str) -> list[str]:
        return [r[0] for r in self.q("select supplier_code from rfq_supplier where rfq_no = :n order by 1", n=rfq)]

    def quote(self, rfq: str, supplier: str, prices: dict[int, str], gst: int) -> None:
        self.call(
            BUYER,
            "POST",
            f"/api/rfqs/{rfq}/quotes",
            {
                "supplier_code": supplier,
                "valid_until": self.day(30),
                "freight": "0",
                "lines": [
                    {
                        "rfq_line_no": n,
                        "unit_price": price,
                        "discount_pct": "0",
                        "gst_rate": str(gst),
                        "delivery_days": 7,
                    }
                    for n, price in prices.items()
                ],
            },
        )

    # ---- orders ---------------------------------------------------------------------------------------

    def approve_order(self, po: str) -> None:
        """The person named by the order's rule approves each step."""
        while pending := self.q(
            "select coalesce(delegate, approver) from po_approval_step where po_no = :n and status = 'pending' "
            "order by round desc, step limit 1",
            n=po,
        ):
            self.call(
                self._designation[pending[0][0]], "POST", f"/api/purchase-orders/{po}/approve", {"comment": "Approved"}
            )

    def send_order(self, po: str, *, acknowledge: bool = True) -> None:
        self.call(BUYER, "POST", f"/api/purchase-orders/{po}/send")
        if acknowledge:
            self.acknowledge(po)

    def acknowledge(self, po: str) -> None:
        """The buyer records the supplier's acknowledgement of the version it was sent, by phone: each line on the date
        ordered (a date per line, block 8)."""
        version = int(self.q("select version from po where no = :n", n=po)[0][0])
        lines = {
            str(n): (promised or need_by).isoformat()
            for n, promised, need_by in self.q(
                "select line_no, promised_date, need_by from po_line where po_no = :n and status = 'open' "
                "and coalesce(promised_date, need_by) is not null order by line_no",
                n=po,
            )
        }
        self.call(
            BUYER, "POST", f"/api/purchase-orders/{po}/acknowledge",
            {"version": version, "lines": lines, "note": "Confirmed by phone with the supplier's sales desk"},
        )  # fmt: skip

    def receive(self, po: str, fraction: Decimal = Decimal(1)) -> None:
        lines = self.q("select line_no, qty from po_line where po_no = :n order by line_no", n=po)
        self.call(
            STORE,
            "POST",
            f"/api/purchase-orders/{po}/receive",
            {
                "challan": f"DC-{po[-5:]}",
                "vehicle": "MH12AB1234",
                "lines": [
                    {"line_no": ln[0], "qty_received": str((Decimal(ln[1]) * fraction).to_integral_value())}
                    for ln in lines
                ],
            },
        )

    def received_order(self, item: str, qty: int, why: str) -> str:
        _, po = self.contract_order(item, qty, why)
        self.approve_order(po)
        self.send_order(po)
        self.receive(po)
        return po

    def close_balance(self, po: str, reason: str) -> None:
        """The buyer closes what is still to come. Supply is often still needed by a production order, so the rules name a
        person and the purchase manager approves it; the balance must end closed, not waiting for someone."""
        asked = self.call(BUYER, "POST", f"/api/purchase-orders/{po}/close-balance", {"reason": reason})
        if asked.get("status") == "waiting_approval":
            self.call(PURCHASE_MANAGER, "POST", f"/api/admin/proposals/{asked['proposal_id']}/approve", {})
        closed = self.q("select status from po_short_close where po_no = :p order by id desc limit 1", p=po)
        if not closed or closed[0][0] != "closed":
            raise demo.DemoError(f"the balance of {po} should close, is {closed}")

    # ---- invoices and payment ---------------------------------------------------------------------------

    def invoice(self, po: str, *, price_factor: Decimal = Decimal(1), qty: Decimal | None = None) -> dict[str, Any]:
        head = self.q("select supplier_code from po where no = :n", n=po)[0]
        supplier = self.q("select gstin, e_invoice_applicable from supplier where code = :c", c=head[0])[0]
        line = self.q("select line_no, qty, unit_price from po_line where po_no = :n order by line_no limit 1", n=po)[0]
        buyer_gstin = self.q("select buyer_gstin from po where no = :n", n=po)[0][0]
        self._invoice_seq += 1
        number = f"INV-{self.today:%y%m}-{self._invoice_seq:03d}"
        body: dict[str, Any] = {
            "supplier_code": head[0],
            "number": number,
            "date": self.today.isoformat(),
            "supplier_gstin": supplier[0],
            "buyer_gstin": buyer_gstin,
            "lines": [
                {
                    "po_no": po,
                    "po_line_no": line[0],
                    "qty": str(qty if qty is not None else line[1]),
                    "unit_price": str(_money(Decimal(line[2]) * price_factor)),
                }
            ],
        }
        if supplier[1]:
            body["irn"] = einvoice.irn_of(str(supplier[0]), self.today, "INV", number)
        return dict(self.call(AP, "POST", "/api/invoices", body))

    def bill(self, *, professional_fee: str | None = None) -> dict[str, Any]:
        """A bill without an order, with the record and its supporting document on file."""
        self._invoice_seq += 1
        supplier, category, prefix, description, price = (
            ("SUP-011", "PRF", "MG", "Monthly GST and accounts review", professional_fee)
            if professional_fee
            else ("SUP-010", "UTL", "SNL", "Internet lease line, 100 Mbps", "15000.00")
        )
        number = f"{prefix}/{self.today:%y%m}/{self._invoice_seq:04d}"
        gstin, e_invoice, name = self.q(
            "select gstin, e_invoice_applicable, legal_name from supplier where code = :s", s=supplier
        )[0]
        documents = [{"id": self.invoice_file(name, number, f"{description} · INR {price} before GST"), "kind": "copy"}]
        if professional_fee:
            documents.append(
                {
                    "id": self.invoice_file(
                        name, "Engagement letter", "Monthly GST return and accounts review for Apex Pumps."
                    ),
                    "kind": "supporting",
                }
            )
        body: dict[str, Any] = {
            "supplier_code": supplier,
            "kind": "non_po",
            "category_code": category,
            "cost_centre_code": "CC-ADM",
            "number": number,
            "date": self.today.isoformat(),
            "documents": documents,
            "lines": [{"description": description, "qty": "1", "unit_price": price, "gst_rate": "18"}],
        }
        if e_invoice:
            body["irn"] = einvoice.irn_of(str(gstin), self.today, "INV", number)
        return dict(self.call(AP, "POST", "/api/invoices", body))

    def invoice_file(self, supplier: str, title: str, description: str) -> int:
        pdf = Pdf(self.db)
        pdf.add(pdf.p(supplier, pdf.heading), pdf.p(title, pdf.bold), pdf.p(self.today.isoformat()), pdf.p(description))
        content = pdf.build(title)
        self.db.rollback()
        uploaded = self.client.post(
            "/api/files?doc_type=invoice_evidence",
            files={"file": (title.replace("/", "-") + ".pdf", content, "application/pdf")},
            headers=self.who(AP),
        )
        if uploaded.status_code != 201:
            raise demo.DemoError(f"{AP}: {title} could not be uploaded: {uploaded.status_code}")
        return int(uploaded.json()["id"])

    def payment_run(self) -> str:
        """Finance plans a run of what is due, on the next working day of the payment calendar."""
        calendar = reference.calendar_for(self.db)
        day = self.today if calendar.is_working_day(self.today) else calendar.next_working_day(self.today)
        made = self.call(self.payer, "POST", "/api/payment-runs", {"run_date": day.isoformat(), "window_days": 120})
        return str(made.get("run") or made.get("id") or made.get("no"))

    def approve_run(self, run: str) -> None:
        """The director approves on the run's page. The demo seed has no mailbox to read a code from, so the setting is
        raised for this one approval and put back (the walk-through shows the real code from Mailpit)."""
        key = "payment_run_otp_above"
        previous = settings.value(self.db, key, "0.00")
        _configure_demo_setting(self.db, key, "999999999.00")
        try:
            self.call(DIRECTOR, "POST", f"/api/payment-runs/{run}/approve", {"code": None})
        finally:
            self.db.rollback()
            _configure_demo_setting(self.db, key, previous)

    def settle_run(self, run_no: str) -> None:
        """Finance records each payment with its bank reference, then the bank's statement settles them."""
        finance = self.login(self.payer)
        run_date = self.q("select run_date from payment_run where no = :r", r=run_no)[0][0]
        earlier = business_today() if today_is_pinned() else None
        pin_today(run_date)
        try:
            pays = self.q("select no, amount from payment where run_no = :r order by no", r=run_no)
            rows = ["date,utr,narration,debit,credit"]
            for n, (pay_no, amount) in enumerate(pays, start=1):
                utr = f"HDFC{run_date:%y%m%d}{n:08d}"
                settlement.record(
                    self.db, str(pay_no), finance, utr=utr, value_date=run_date, evidence=None, tenant=self.slug
                )
                rows.append(f"{run_date.isoformat()},{utr},Transfer {pay_no},{amount},0.00")
            bank_statement.import_statement(self.db, "\n".join(rows) + "\n", finance, today=run_date, tenant=self.slug)
        finally:
            pin_today(earlier)


def _stage(run: _Run, label: str, number: str) -> None:
    run.out.cases[label] = number


def populate(slug: str = demo.MAIN) -> Populated:
    """Make the cases. Raises DemoError when it is not safe to, or when the first group of stages cannot be made; a
    failure in the later stages is reported in `stopped` and leaves everything made so far."""
    demo.require_local_database()
    with tenants.control_session() as control:
        if control.execute(text("select 1 from tenant where slug = :s"), {"s": slug}).first() is None:
            raise demo.DemoError(f"there is no company '{slug}'; make it with `demo reset` first")
    with Session(routing.engine_for(slug)) as check:
        if check.execute(text("select count(*) from request")).scalar_one():
            raise demo.DemoError(f"'{slug}' already has requests; use `demo populate {slug} --reset` to start over")

    run = _Run(slug)
    # Touchless orders (po.issue) would send the contract orders before they reach the stages named above, so they
    # are off while the cases are made and set back as the company had them afterwards.
    level = run.db.execute(text("select level from autonomy_setting where decision_type = 'po.issue'")).scalar()
    autonomy.configure(run.db, audit.SYSTEM, "po.issue", level="propose")
    send_policy = run.db.execute(
        text("select value from org_setting where key = 'po_send_requires_confirmation'")
    ).scalar()
    if send_policy == "false":
        _configure_demo_setting(run.db, "po_send_requires_confirmation", "true")
    try:
        _early(run)
        try:
            _later(run)
            run.work()
            if run._email.get(BUYER) == "buyer@apexpumps.example":
                _History(run).populate()
        except Exception as exc:  # noqa: BLE001 - the early stages stand; the report says where the rest stopped
            run.out.stopped = f"{type(exc).__name__}: {exc}"
        price_measures.record(run.db, business_today())
        run.out.low_items_left = _still_low(run)
    finally:
        run.db.rollback()
        if send_policy == "false":
            _configure_demo_setting(run.db, "po_send_requires_confirmation", send_policy)
        autonomy.configure(run.db, audit.SYSTEM, "po.issue", level=str(level or "propose"))
        run.db.close()
    return run.out


def _configure_demo_setting(db: Session, key: str, value: str) -> None:
    """Record a temporary setting for a demo walkthrough and its restoration."""
    db.execute(text("update org_setting set value = :v where key = :k"), {"k": key, "v": value})
    audit.record(db, audit.SYSTEM, "demo.configure", "org_setting", key, after={"value": value})
    db.commit()


def _early(run: _Run) -> None:
    """Stock check, new requests, approvals and quotation requests."""
    # "Check stock levels": the buyer's click. The V-belts are below their reorder point; the request is small and
    # approves itself, and its quotation request waits for a buyer to send it.
    made = run.call(BUYER, "POST", "/api/replenishment/run", {"dry_run": False})["requests"]
    if [r["category"] for r in made] != ["MRO"]:
        raise demo.DemoError(f"the stock check should make one request for spares (MRO), made {made}")
    run.work()
    belts_rfq, _ = run.rfq_of(made[0]["no"])
    _stage(run, EARLY[0], belts_rfq)

    # Two spares people have used up since, left alone so "Check stock levels" still has something to suggest.
    for item in ("SP-02", "SP-03"):
        run.call(
            STORE,
            "POST",
            "/api/inventory/issue",
            {"item_code": item, "location": LOCATION, "qty": "22", "reference": "Used on the line"},
        )

    # New requests by the production manager, each checked by the store: what its check finds short waits as the store
    # leaves it (a draft), for the plant head, and for the director
    _stage(run, EARLY[1], run.stocked_request([("RM-06", 100)], "Bearings for the 1 HP pumps", submit=False))
    _stage(run, EARLY[2], run.stocked_request([("RM-08", 20)], "Winding wire for the rewinding job"))
    _stage(run, EARLY[3], run.stocked_request([("RM-01", 200)], "Motor bodies for the next quarter"))

    # A small request approves itself; its quotation request is sent, suppliers answer, nobody has awarded it yet
    no = run.stocked_request([("RM-09", 50)], "Capacitors for the 1 HP pumps")
    run.work()
    rfq, proposal = run.rfq_of(no)
    run.send_rfq(rfq, proposal)
    for supplier, price in zip(run.invited(rfq), ("86", "84", "88"), strict=False):
        run.quote(rfq, supplier, {1: price}, 18)
    _stage(run, EARLY[4], rfq)


def _later(run: _Run) -> None:
    # Copper wire: a large request the director approves, a quotation request sent, quotes from the suppliers asked,
    # one awarded; the order is above the purchase manager's threshold and waits for her
    no = run.stocked_request([("RM-08", 120)], "Winding wire for the December production")
    run.approve_request(no)
    run.work()
    rfq, proposal = run.rfq_of(no)
    run.send_rfq(rfq, proposal)
    asked = run.invited(rfq)
    for supplier, price in zip(asked, ("925", "910", "918"), strict=False):
        run.quote(rfq, supplier, {1: price}, 18)
    run.call(BUYER, "POST", f"/api/rfqs/{rfq}/award", {"choices": {"1": asked[1]}})
    run.work()
    orders = run.orders_of(no)
    if len(orders) != 1:
        raise demo.DemoError(f"the awarded quotation request should give one order, gave {orders}")
    _stage(run, LATER[0], orders[0])

    # Orders on the castings rate contract, each one step further along (small enough to need no approval)
    _, po = run.contract_order("RM-05", 10, "Shafts for the 0.5 HP pumps")
    run.approve_order(po)
    _stage(run, LATER[1], po)

    _, po = run.contract_order("RM-03", 20, "Impellers for the 1 HP pumps")
    run.approve_order(po)
    run.send_order(po)
    # the plant collects from the foundry: a minor change, so the approval carries and the supplier answers version 2
    run.call(
        BUYER, "POST", f"/api/purchase-orders/{po}/revise",
        {"reason": "We collect from the foundry this time", "version": 1, "header": {"delivery_terms": "ex_works"}},
    )  # fmt: skip
    run.acknowledge(po)  # version 2
    _stage(run, LATER[2], po)

    _, po = run.contract_order("RM-04", 20, "Impellers for the 0.5 HP pumps")
    run.approve_order(po)
    run.send_order(po)
    run.receive(po, Decimal("0.5"))
    _stage(run, LATER[3], po)

    po = run.received_order("RM-05", 10, "Shafts for the spares stock")
    _stage(run, LATER[4], po)

    # Three invoices, each planned into its own payment run straight away, so each run holds one
    po = run.received_order("RM-03", 10, "Impellers for a customer's spares")
    first = run.invoice(po)
    _expect(first, "approved", "the first invoice")
    paid_run = run.payment_run()
    run.approve_run(paid_run)
    run.call(run.payer, "POST", f"/api/payment-runs/{paid_run}/file")
    run.settle_run(paid_run)
    run.work()
    _stage(run, LATER[9], first["invoice"])

    # Block 13: a part-delivered contract order whose balance the buyer closes (the purchase manager approves it, since
    # the production order still needs it); supply is complete and the money is still open, so the order waits for its
    # invoice and settlement
    _, po = run.contract_order("RM-05", 10, "Shafts for the January service kits")
    run.approve_order(po)
    run.send_order(po)
    run.receive(po, Decimal("0.5"))
    run.close_balance(po, "The supplier cannot make the rest this quarter")
    po = run.received_order("RM-04", 10, "Impellers for the service centre")
    _expect(run.invoice(po), "approved", "the invoice of the second run")
    filed_run = run.payment_run()
    run.approve_run(filed_run)
    run.call(run.payer, "POST", f"/api/payment-runs/{filed_run}/file")
    _stage(run, LATER[8], filed_run)

    po = run.received_order("RM-05", 5, "Shafts for the test bench")
    _expect(run.invoice(po), "approved", "the invoice of the third run")
    _stage(run, LATER[7], run.payment_run())

    # An invoice that is fine and not due yet, and one billed 12% above the order (beyond the tolerances), which is blocked
    po = run.received_order("RM-03", 5, "Impellers for the stores")
    good = run.invoice(po)
    _expect(good, "approved", "the invoice that is not due yet")
    _stage(run, LATER[5], good["invoice"])

    po = run.received_order("RM-04", 50, "Impellers for the rework")
    blocked = run.invoice(po, price_factor=Decimal("1.12"))
    if blocked.get("status") != "blocked":
        raise demo.DemoError(f"the invoice billed above the order should be blocked, is {blocked.get('status')}")
    reason = "The supplier's price rose and the stock is needed"
    run.call(AP, "POST", f"/api/invoices/{blocked['invoice']}/release", {"reason": reason})
    _stage(run, LATER[6], blocked["invoice"])
    bill = run.bill()
    if bill.get("status") != "awaiting_authorisation":
        raise demo.DemoError(f"the bill without an order should wait for its authoriser, is {bill.get('status')}")
    _stage(run, LATER[14], bill["invoice"])
    _period(run)
    _quotes(run)

    # Goods above an order: the store takes in two more than ordered and they wait for the buyer (block 9)
    _, po = run.contract_order("RM-02", 10, "Bearings for the fitters")
    run.approve_order(po)
    run.send_order(po)
    run.call(
        STORE, "POST", f"/api/purchase-orders/{po}/receive",
        {"challan": f"DC-{po[-5:]}", "vehicle": "MH12AB1234",
         "lines": [{"line_no": 1, "qty_received": "12"}]},
    )  # fmt: skip
    waiting = run.q("select id from receipt_excess where po_no = :p and status = 'waiting'", p=po)
    if not waiting:
        raise demo.DemoError(f"the two bearings above {po} should wait for the buyer")
    _stage(run, LATER[13], po)

    # A short-closed order: part came, the balance closed (the purchase manager approves it, since the production order
    # still needs it), and the invoice for what came waits unpaid: supply done, money open (block 13)
    _, po = run.contract_order("RM-05", 10, "Seals for the service team")
    run.approve_order(po)
    run.send_order(po)
    run.receive(po, Decimal("0.6"))
    run.close_balance(po, "The supplier stopped making the rest")
    if run.invoice(po, qty=Decimal("6")).get("status") != "approved":
        raise demo.DemoError(f"the invoice for the part received on {po} should be approved")
    _stage(run, LATER[15], po)


def _period(run: _Run) -> None:
    """Strategic sourcing (block 5): copper wire for next quarter priced with no request, three quotes in, the award
    proposed by the buyer and waiting for the director (it is above Rs 5 lakh with GST)."""
    start = (run.today.replace(day=1) + timedelta(days=62)).replace(day=1)  # the first day of the month after next
    end = (start + timedelta(days=92)).replace(day=1) - timedelta(days=1)  # three calendar months
    made = run.call(
        BUYER, "POST", "/api/rfqs/period",
        {"location_code": LOCATION, "period_from": start.isoformat(), "period_to": end.isoformat(),
         "lines": [{"item_code": "RM-08", "qty": "900"}], "note": "Copper wire for the next quarter"},
        expect=201,
    )  # fmt: skip
    rfq = str(made["rfq_no"])
    run.call(BUYER, "POST", "/api/rfqs/confirm-send", {"rfqs": [rfq]})
    for supplier, price in zip(made["invited"], ("895", "880", "910"), strict=False):
        run.quote(rfq, supplier, {1: price}, 18)
    run.call(BUYER, "POST", f"/api/rfqs/{rfq}/award", {"choices": {"1": made["invited"][1]}}, expect=202)
    _stage(run, LATER[10], rfq)


def _quotes(run: _Run) -> None:
    """Block 6: copper wire quoted above the last price paid (a negotiation brief for the buyer), and a quotation
    request sent a fortnight ago that closed with one quote of three (the morning job's case for the buyer)."""
    no = run.stocked_request([("RM-08", 500)], "Winding wire for the January production", gap=2)
    run.approve_request(no)
    run.work()
    rfq, proposal = run.rfq_of(no)
    run.send_rfq(rfq, proposal)
    prices = {"SUP-005": "990", "SUP-003": "1005", "SUP-001": "1020"}  # above the 910 paid earlier in this run
    for supplier in run.invited(rfq):
        run.quote(rfq, supplier, {1: prices.get(supplier, "1025")}, 18)
    if not run.q("select 1 from recommendation where kind = 'negotiation_brief' and business_key = :k "
                 "and status = 'proposed'", k=f"{rfq}/1"):  # fmt: skip
        raise demo.DemoError(f"{rfq} should have a negotiation brief")
    _stage(run, LATER[11], rfq)

    # A request sourced and sent two weeks ago (the business date set back while it is made), one quote in by its date
    was = business_today() if today_is_pinned() else None
    pin_today(run.today - timedelta(days=14))
    try:
        short = run.stocked_request([("RM-08", 100)], "Winding wire for the export order", gap=3)
        run.approve_request(short)
        # Source on the simulated approval day. The worker's clock is already past the RFQ's intended close.
        with Session(routing.engine_for(run.slug)) as db:
            autopilot_buying.advance_buying(db, run.slug, short, now=business_now(), attempt_key="demo:closed-rfq")
        rfq, proposal = run.rfq_of(short)
        run.send_rfq(rfq, proposal)
        run.quote(rfq, run.invited(rfq)[0], {1: "915"}, 18)
    finally:
        pin_today(was)
    with Session(routing.engine_for(run.slug)) as db:
        closing.run(db, run.slug, business_today())  # what the morning reminder job does
    if not run.q("select 1 from task where kind = 'rfq_no_response' and payload->>'rfq_no' = :n", n=rfq):
        raise demo.DemoError(f"{rfq} should have closed short with a case for the buyer")
    _stage(run, LATER[12], rfq)


def _expect(result: dict[str, Any], status: str, what: str) -> None:
    if result.get("status") != status:
        raise demo.DemoError(f"{what} should be {status}, is {result.get('status')}: {result}")


def _still_low(run: _Run) -> list[str]:
    """Items at or below their reorder point with nothing already on the way: what 'Check stock levels' would raise."""
    run.db.rollback()
    planned, _ = replenishment.plan(run.db, run.today)
    return sorted({line.item_code for req in planned for line in req.lines if line.item_code})


# These headers use database timestamps even on a pinned business date. Keep the dated document trail aligned with
# the services that already take an explicit business date (quotes, PO versions, receipts, booking and settlement).
_HISTORY_DATES = {
    "request": ("no", {"created_at", "submitted_at", "decided_at"}),
    "rfq": ("no", {"created_at", "confirmed_at", "sent_at"}),
    "rfq_supplier": ("rfq_no", {"invited_at"}),
    "award": ("rfq_no", {"at"}),
    "po": ("no", {"created_at", "approved_at", "sent_at", "acknowledged_at", "closed_at"}),
    "goods_receipt": ("no", {"inspected_at"}),
    "invoice": ("no", {"received_at"}),
}


def _record_history_dates(db: Session, table: str, no: str, **dates: datetime) -> None:
    """Store the occurrence dates of a replayed transaction, retaining the actual import time in audit."""
    key, allowed = _HISTORY_DATES[table]
    if not dates or dates.keys() - allowed:
        raise demo.DemoError(f"unexpected historical date fields for {table}")
    fields = ", ".join(dates)
    assignments = ", ".join(f"{name} = :{name}" for name in dates)
    previous = db.execute(
        text(f"select {fields} from {table} where {key} = :no for update"),  # noqa: S608 - fixed allowlist
        {"no": no},
    ).mappings()
    before = [dict(row) for row in previous]
    if not before:
        raise demo.DemoError(f"{table} {no} has no historical transaction to date")
    db.execute(text(f"update {table} set {assignments} where {key} = :no"), {"no": no, **dates})  # noqa: S608
    audit.record(db, audit.SYSTEM, "demo.history_date", table, no, before=before, after=dates)
    db.commit()


def _month(day: date, shift: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + shift, 12)
    return date(year, month + 1, 1)


def _at(day: date, hour: int) -> datetime:
    return datetime.combine(day, time(hour), IST)


class _History:
    """Replay the Apex catalogue's purchases on business dates through the same role logins and services."""

    def __init__(self, run: _Run) -> None:
        self.run, self.db = run, run.db
        self.profile = demo.company(demo.MAIN).data["walkthrough_history"]
        self.calendar = reference.calendar_for_location(self.db, LOCATION)
        self.bank_calendar = reference.calendar_for(self.db)
        self.buyer = user(run.login(BUYER))
        self.manager = run.login(PURCHASE_MANAGER)
        self.requester = user(run.login(REQUESTER))
        self.store = run.login(STORE)
        self.quality = run.login("Quality Inspector")

    def on(self, day: date) -> None:
        self.run.today = day
        pin_today(day)

    def populate(self) -> None:
        today = self.run.today
        pinned = today_is_pinned()
        purchases = self.profile["purchases"]
        try:
            for offset, purchase in enumerate(purchases, start=-len(purchases)):
                month = _month(today, offset)
                self.month(month, purchase, self.profile.get("professional_fees", {}).get(str(offset)))
            self.on(today)
            price_measures.market_gap(self.db, _month(today, 0) - timedelta(days=1))
            self.forward_buys()
        except Exception as exc:
            raise demo.DemoError(f"Apex history on {self.run.today}: {exc}") from exc
        finally:
            self.run.today = today
            pin_today(today if pinned else None)

    def month(self, month: date, purchase: dict[str, Any], professional_fee: str | None) -> None:
        need = self.calendar.on_or_before(month.replace(day=21))
        invoices = [self.purchase(month, need, purchase)]
        month_key = str(month.month)
        contract = self.profile["contract_orders"].get(month_key)
        companion = self.profile["maintenance_orders"].get(month_key) or self.profile["fastener_order"]
        if contract and sourcing.contract_options(self.db, contract["item"], "NOS", month, LOCATION):
            companion = contract
        for plan in (self.profile["packaging_order"], companion):
            quantities = plan.get("monthly_qty")
            extra = dict(plan, qty=quantities[month.month - 1]) if quantities else plan
            invoices.append(self.purchase(month, need, extra))
        if professional_fee is not None:
            self.on(self.calendar.on_or_before(month.replace(day=8)))
            bill = self.run.bill(professional_fee=professional_fee)
            _expect(bill, "awaiting_authorisation", "the professional fees invoice")
            no = str(bill["invoice"])
            result = self.run.call(
                self.run._designation[bill["authoriser"]], "POST", f"/api/invoices/{no}/authorise", {}
            )
            _expect(result, "approved", no)
            _record_history_dates(self.db, "invoice", no, received_at=_at(self.run.today, 10))
            invoices.append(no)
        month_end = _month(month, 1) - timedelta(days=1)
        self.on(self.bank_calendar.on_or_before(month_end))
        self.pay(invoices)
        if observation := self.profile["market_observations"].get(purchase["item"]):
            self.observe(purchase["item"], observation)

    def request(
        self, item_code: str, qty: Decimal, need: date, reason: str, *,
        cost_centre: str = "CC-PRD", approve: bool = True,
    ) -> str:  # fmt: skip
        today = self.run.today
        item = drafts.item_info(self.db, [item_code])[item_code]
        unit, factor = drafts.purchase_unit(item)
        estimate = estimates.for_item(self.db, item_code, unit, qty, today, item["standard_price"], LOCATION)
        if estimate is None:
            raise demo.DemoError(f"{item_code} has no estimate on {today}")
        line = drafts.DraftLine(
            item_code, item["name"], qty, unit, qty * factor, estimate.price, _money(qty * estimate.price),
            need, item["gl"], reason, category_code=item["category_code"], stock_qty=qty * factor,
            est_source=estimate.source, cost_centre_code=cost_centre,
        )  # fmt: skip
        request = drafts.DraftRequest(
            LOCATION, item["category_code"], "normal", [line], department="PRD", requester="U01"
        )
        no = drafts.write(
            self.db,
            self.requester,
            request,
            as_of=today,
            source_ref=f"Production plan {need:%b %Y}",
            justification=reason,
        )
        request_workflow.submit(self.db, self.run.slug, no, self.requester, today=today, now=_at(today, 10))
        if approve:
            self.run.approve_request(no)
            _record_history_dates(
                self.db, "request", no, created_at=_at(today, 9), submitted_at=_at(today, 10), decided_at=_at(today, 11)
            )
        return no

    def purchase(self, month: date, need: date, purchase: dict[str, Any]) -> str:
        order_day = self.calendar.next_working_day(month - timedelta(days=1))
        self.on(order_day)
        item, qty = str(purchase["item"]), Decimal(purchase["qty"])
        request = self.request(item, qty, need, purchase["reason"], cost_centre=purchase.get("cost_centre", "CC-PRD"))
        direct_supplier = purchase.get("direct_supplier")
        sourced = sourcing.source_request(
            self.db, self.run.slug, request, self.buyer, as_of=order_day,
            dispatch=not direct_supplier, queue_orders=False,
        )  # fmt: skip
        if purchase.get("suppliers"):
            self.rfq(request, item, purchase, sourced.rfqs)
        if direct_supplier:
            self.direct(request, purchase, sourced)
        ordered_on = self.run.today
        result = ordering.order_request(
            self.db, self.run.slug, request, self.buyer, as_of=ordered_on, consolidate=False, now=business_now()
        )
        # Approval can queue the same ordering service. Its return lists only the orders this call inserted.
        orders = self.run.orders_of(request)
        if len(orders) != 1:
            decisions = self.run.q(
                "select l.status, d.route, d.reason from request_line l left join sourcing_decision d "
                "on d.request_no = l.request_no and d.line_no = l.line_no where l.request_no = :n",
                n=request,
            )
            raise demo.DemoError(
                f"{request} ({item}) should have exactly one order, found {orders}. "
                f"Sourcing: {decisions}. Ordering: {result.skipped}"
            )
        po = orders[0]
        self.run.approve_order(po)
        self.run.send_order(po, acknowledge=False)
        acknowledgement = self.calendar.next_working_day(ordered_on)
        self.on(acknowledgement)
        self.run.acknowledge(po)
        _record_history_dates(
            self.db, "po", po, created_at=_at(ordered_on, 13), approved_at=_at(ordered_on, 14),
            sent_at=_at(ordered_on, 15), acknowledged_at=_at(acknowledgement, 9),
        )  # fmt: skip
        self.receive(po, item, qty, purchase)
        invoice = self.run.invoice(po, price_factor=Decimal("1.06") if purchase.get("variance") else Decimal(1))
        no = str(invoice["invoice"])
        if purchase.get("variance"):
            _expect(invoice, "blocked", no)
            release = self.run.call(
                AP,
                "POST",
                f"/api/invoices/{no}/release",
                {"reason": "The supplier charged a copper surcharge on this cable lot after the order was placed."},
            )
            self.approve_proposal(self.run._designation[release["approver"]], release["proposal_id"])
        else:
            _expect(invoice, "approved", no)
        _record_history_dates(self.db, "invoice", no, received_at=_at(self.run.today, 14))
        return no

    def approve_proposal(self, approver: str, proposal: int) -> None:
        approved = self.run.call(approver, "POST", f"/api/admin/proposals/{proposal}/approve", {})
        if approved["execution"] != "ok":
            raise demo.DemoError(f"proposal {proposal} did not execute: {approved['result']}")

    def direct(self, request: str, purchase: dict[str, Any], sourced: sourcing.SourcingResult) -> None:
        supplier, price = purchase["direct_supplier"], Decimal(purchase["price"])
        # A safe reorder at the agreed rate can already proceed through the normal ordering step.
        if any(
            line.method == "direct" and line.supplier_code == supplier and line.price == price
            and not line.needs_agreement
            for line in sourced.lines
        ):  # fmt: skip
            return
        day = self.run.today
        changed = sourcing.change_route(
            self.db, self.run.slug, request, 1, "direct", self.buyer, as_of=day,
            reason=purchase["direct_reason"], supplier_code=supplier, price=price,
        )  # fmt: skip
        self.approve_proposal(PURCHASE_MANAGER, changed["proposal_id"])
        for cancelled in sourced.rfqs:
            _record_history_dates(self.db, "rfq", cancelled, created_at=_at(day, 12))

    def rfq(self, request: str, item: str, purchase: dict[str, Any], rfqs: list[str]) -> None:
        sent = self.run.today
        if not rfqs:
            changed = sourcing.change_route(
                self.db, self.run.slug, request, 1, "rfq", self.buyer, as_of=sent,
                reason="Compare delivered prices for the next production batch",
            )  # fmt: skip
            rfqs = [changed["rfq_no"]]
        rfq, suppliers = rfqs[0], list(purchase["suppliers"])
        if set(self.run.invited(rfq)) != set(suppliers):
            sourcing.edit_invitees(self.db, rfq, suppliers, int(self.buyer.id), sent)
        confirmed = sourcing.confirm_many(self.db, [rfq], int(self.buyer.id))[0]
        if confirmed.status != "sent" or confirmed.sent != len(suppliers):
            raise demo.DemoError(f"{rfq} was not sent to all suppliers: {confirmed.reason}")
        _record_history_dates(
            self.db, "rfq", rfq, created_at=_at(sent, 12), confirmed_at=_at(sent, 13), sent_at=_at(sent, 14)
        )
        _record_history_dates(self.db, "rfq_supplier", rfq, invited_at=_at(sent, 14))
        self.on(self.calendar.next_working_day(sent))
        tax = self.run.q(
            "select gst_rate_before, gst_rate_after, gst_rate_change_date from item where code = :c", c=item
        )[0]
        rate = current_gst_rate(Decimal(tax[0]), Decimal(tax[1]), tax[2], self.run.today)
        if rate is None:
            raise demo.DemoError(f"{item} has no GST rate on {self.run.today}")
        price = Decimal(purchase["price"])
        for rank, supplier in enumerate(suppliers):
            # Price differences are supplier offers. The comparison engine ranks them and calculates any saving.
            offered = _money(price * (1 + Decimal(rank * 3 + int(bool(purchase.get("revise")))) / 100))
            quotes.enter_quote(
                self.db, rfq,
                quotes.QuoteInput(
                    supplier, [quotes.QuoteLineInput(1, offered, rate, delivery_days=7 + rank)],
                    valid_until=self.run.today + timedelta(days=30), delivery_terms="for_destination", channel="entered",
                ),
                self.buyer, now=_at(self.run.today, 10 + rank), after_quote=rank == len(suppliers) - 1,
            )  # fmt: skip
        self.on(self.calendar.next_working_day(self.run.today))
        if purchase.get("revise"):
            self.negotiate(rfq, suppliers[0], price)
        line = quotes.comparison(self.db, rfq, self.run.today).lines[0]
        supplier = line.cheapest or line.recommended
        if supplier is None:
            raise demo.DemoError(f"{rfq} has no qualifying supplier: {line.why}")
        award = quotes.award(
            self.db, rfq, {1: supplier}, self.buyer, as_of=self.run.today, tenant=self.run.slug,
            reason=purchase.get("award_reason", "Selected the lowest qualifying delivered price for the production batch."),
        )  # fmt: skip
        if award.proposal_id:
            self.approve_proposal(PURCHASE_MANAGER, award.proposal_id)
        _record_history_dates(self.db, "award", rfq, at=_at(self.run.today, 12))

    def negotiate(self, rfq: str, supplier: str, price: Decimal) -> None:
        reply = self.calendar.next_working_day(self.run.today)
        self.run.call(
            BUYER, "POST", f"/api/rfqs/{rfq}/counter-offers",
            {"suppliers": [supplier], "targets": {"1": str(price)}, "reply_by": reply.isoformat(),
             "note": "Please confirm the revised unit price for the full production lot."},
        )  # fmt: skip
        self.on(reply)
        offer, email, contact = self.run.q(
            "select o.id, i.email, c.id from rfq_counter_offer o "
            "join rfq_supplier i on i.rfq_no = o.rfq_no and i.supplier_code = o.supplier_code "
            "join supplier_contact c on c.supplier_code = i.supplier_code and lower(c.email) = lower(i.email) "
            "where o.rfq_no = :n and o.supplier_code = :s order by c.id limit 1", n=rfq, s=supplier,
        )[0]  # fmt: skip
        negotiations.respond(
            self.db,
            rfq,
            supplier,
            offer,
            negotiations.Answer(action="accept"),
            Actor("service", f"contact:{email}"),
            _at(reply, 10),
            address=email,
            contact=contact,
        )
        self.db.commit()

    def receive(self, po: str, item: str, qty: Decimal, purchase: dict[str, Any]) -> None:
        promised, base_qty = self.run.q("select promised_date, base_qty from po_line where po_no = :n", n=po)[0]
        rejected = Decimal(purchase.get("gate_rejection", 0))
        first = (qty // 2) if purchase.get("partial") else qty - rejected
        due = self.calendar.on_or_before(promised)
        if purchase.get("late"):
            due = self.calendar.next_working_day(promised)
        self.on(due)
        self.delivery(po, first, 1, rejected)
        if first < qty:
            self.on(self.calendar.next_working_day(self.run.today))
            self.delivery(po, qty - first, 2)
        # The lots were consumed on the line. Leave the existing walkthrough's available stock in place.
        issue = min(Decimal(base_qty), self.run.free_stock(item))
        if issue > 0:
            stock_service.post_issue(
                self.db,
                self.store,
                item,
                LOCATION,
                issue,
                reference=f"Production consumption against {po}",
                today=self.run.today,
            )

    def delivery(self, po: str, qty: Decimal, lot: int, rejected: Decimal = Decimal(0)) -> None:
        today = self.run.today
        posted = goods.post_receipt(
            self.db, po, [goods.LineIn(1, qty + rejected, rejected, "Crushed crate on arrival" if rejected else None)],
            goods.Header(challan=f"DC-{today:%y%m}-{po[-5:]}-{lot}", remarks="Received against the supplier's packing list"),
            self.store, as_of=today, tenant=self.run.slug,
        )  # fmt: skip
        if posted.pending_inspection:
            goods.inspect(
                self.db,
                posted.no,
                [goods.Decision(1, qty, Decimal(0))],
                self.quality,
                as_of=today,
                tenant=self.run.slug,
            )
            _record_history_dates(self.db, "goods_receipt", posted.no, inspected_at=_at(today, 12))

    def pay(self, invoices: list[str]) -> None:
        tds = self.run.q("select id from tds_entry where invoice_no = any(:inv) and status = 'proposed'", inv=invoices)
        if tds:
            self.run.call(FINANCE, "POST", "/api/tds/confirm", {"ids": [row[0] for row in tds]})
        due = self.run.q("select max(pay_by) from invoice where no = any(:inv)", inv=invoices)[0][0]
        window = max(0, (due - self.run.today).days)
        eligible = {r["no"] for r in runs.due_invoices(self.db, self.run.today, window)}
        if eligible != set(invoices):
            raise demo.DemoError(f"the historical run should pay only {', '.join(invoices)}, found {sorted(eligible)}")
        run = self.run.call(
            self.run.payer, "POST", "/api/payment-runs",
            {"run_date": self.run.today.isoformat(), "window_days": window, "include_advances": False},
        )["run"]  # fmt: skip
        self.run.approve_run(run)
        self.run.call(self.run.payer, "POST", f"/api/payment-runs/{run}/file")
        self.run.settle_run(run)
        if self.run.q("select status from payment_run where no = :r", r=run)[0][0] != "paid":
            raise demo.DemoError(f"{run} was filed but did not reconcile to the bank statement")
        for po, status in self.run.q(
            "select distinct p.no, p.status from po p join invoice_line l on l.po_no = p.no "
            "where l.invoice_no = any(:inv)",
            inv=invoices,
        ):
            if status != "closed":
                raise demo.DemoError(f"{po} is {status} after bank settlement")
            _record_history_dates(self.db, "po", po, closed_at=_at(self.run.today, 17))

    def observe(self, item: str, data: dict[str, str]) -> None:
        day = self.run.today
        benchmark = benchmarks.add(
            self.db,
            {
                "item_code": item, "uom": data["uom"], "price": Decimal(data["price"]), "basis": "delivered",
                "effective_date": day, "region_code": "MH", "source_kind": "market_survey",
                "source_name": data["source"], "source_ref": f"Delivered offer {day:%Y-%m}",
            },
            int(self.buyer.id), today=day,
        )  # fmt: skip
        benchmarks.verify(self.db, benchmark, self.manager, "Checked the supplier's delivered offer for Chakan.")

    def forward_buys(self) -> None:
        today = self.run.today
        for item, data in self.profile["forward_buys"].items():
            if data.get("request_qty"):
                self.request(
                    item,
                    Decimal(data["request_qty"]),
                    today + timedelta(days=21),
                    data["reason"],
                    approve=False,
                )
            # Existing monthly observations supply the trend. The current delivered offer is a separate observation.
            self.observe(item, data)
            if minimum := data.get("min_net_saving"):
                forward_buy.save_rule(
                    self.db,
                    audit.SYSTEM,
                    {"item_code": item, "min_net_saving_inr": minimum},
                    effective_from=today,
                    note="Minimum saving for stocked components",
                )
            self.db.commit()
            forward_buy.run(self.db, self.run.slug, today, item=item, location=LOCATION, actor=self.buyer)
