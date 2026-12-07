"""Fill the Veridian demo company (a biscuit plant) with one story from the ERP to the bank, and a few cases left
open for the roles to act on.

    python -m p2p.cli demo reset veridian --mrp && python -m p2p.cli demo populate veridian
    (or `demo populate veridian --reset`, which does both)

The company must be reset with `--mrp`: its master data, recipes (formula bills of materials), stock, open orders and
plan then come from the simulated ERP, so the ERP page shows every entity synced and the plan is the ERP's.

Like the Apex runner, every step is a call to the real API as one of Veridian's own logins and the worker runs the jobs
that follow, so the numbers, audit rows, notifications and emails are the real thing. The only direct database writes
are a temporary setting change for the payment run's approval (put back at once) and nothing else: the business day is
the real day (a pin left by a test is lifted while this runs) so every document and every audit row carries one date.

The chain (one run of the real services, nothing typed twice):

    the ERP plan -> MRP over the recipes -> the store's check -> one requisition (Rs 6,36,239.72) approved by the CFO
    -> three touchless orders on the rate contracts (sugar, maida, palm oil) sent by the rule with no buyer
    -> the packaging RFQ (three suppliers quote, the recommended ones are awarded, orders approved and sent)
    -> the sugar order received by batch with its expiry, a COA verified by a second person, QA release
    -> the sugar invoice, matched at the order price -> a payment run approved by the CFO with a bank file
    -> (when the run's day has come) settled from a synthetic bank statement.

Left open on purpose, each for a named role: a request for the plant head, the raw-material RFQ with three quotes for
the buyer, the maida receipt waiting for QA, a co-packing invoice blocked on its price (and the variance proposal), a
second payment run waiting for the CFO's code, and a new price version of the palm oil contract waiting for the
purchase head. The co-pack service is confirmed by the planner who asked for it and is not invoiced yet.

A payment run must be dated on a working day that is not in the past. Built on a weekend or a holiday the run is dated
the next working day, so it is filed but not settled (a bank statement cannot carry a future date); `demo settle
veridian` settles it once that day has come.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

import p2p.platform.demo as demo
from p2p.erp.base import LEGACY_ENTITIES
from p2p.formulas.calendar import business_today, pin_today, today_is_pinned
from p2p.formulas.orders import current_gst_rate
from p2p.invoices import bank_statement, settlement
from p2p.main import app
from p2p.orders import quotes
from p2p.platform import routing, tenants, users, worker
from p2p.platform.input_policy import PAYMENT_WINDOW_MAX

PLANNER = "Demand and Production Planner"
OPERATOR = "Biscuit Line Operator"
RM_BUYER = "Raw Material Buyer"
PM_BUYER = "Packaging Buyer"
STORE = "Stores Executive (RM and PM)"
QUALITY = "Quality Assurance Manager"
ANALYST = "Quality Analyst"
PURCHASE_HEAD = "Purchase Head"
AP = "AP Executive"
FINANCE = "Finance Controller"
CFO = "Chief Financial Officer"

PLANT = "PLT-BLR"
CO_PACK = "COP-TMK"

# The report's labels. The first seven are the chain (the later ones follow the earlier ones); the settlement is left
# out when the run's day has not come. Then the planning chain's own stage and the cases left open for a role.
STAGES = (
    "sugar: touchless sent order",
    "packaging: RFQ awarded and order sent",
    "sugar receipt: verified COA lot",
    "co-pack: service confirmed by the planner",
    "invoice: matched and approved",
    "payment run: approved and filed",
    "payment run: settled from a synthetic statement",
)
PLAN_STAGE = "ERP plan: MRP, store check, request approved by the CFO"
ERP_SUGAR_STAGE = "ERP order: sugar received, free for the store to move"
OPEN_STAGES = (
    "open: request waiting for the plant head",
    "open: raw-material RFQ with quotes waiting for the buyer",
    "open: maida receipt waiting for QA",
    "open: co-pack invoice blocked on its price",
    "open: payment run waiting for the CFO",
    "open: new contract price waiting for the purchase head",
)


@dataclass
class Populated:
    slug: str
    cases: dict[str, str] = field(default_factory=dict)  # stage -> document number(s)
    low_items_left: list[str] = field(default_factory=list)  # the CLI prints this, as it does for Apex
    stopped: str | None = None  # why a later stage was not made; the earlier ones are in place
    note: str | None = None  # something to tell the person who ran it (a run left to settle on a later day)
    day: date | None = None  # the business day everything was made on


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class _Run:
    """The company's logins and a worker driver. `who`, `call` and `work` are the same plumbing as the Apex runner."""

    def __init__(self, slug: str) -> None:
        self.slug = slug
        self.client = TestClient(app)
        self.db = Session(routing.engine_for(slug))
        self.today = business_today()
        self._tokens: dict[str, dict[str, str]] = {}
        people = self.db.execute(text("select code, designation, email from org_user")).all()
        self._email: dict[str, str] = {str(r[1]): str(r[2]) for r in people}
        self._invoice_seq = 0
        self.request_no = ""  # the requisition the ERP plan made
        self.out = Populated(slug)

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

    def file(self, designation: str, *, name: str, doc_type: str, content: bytes) -> int:
        """Upload a synthetic document the way the app does (the COA is a stored file, never a new document store)."""
        self.db.rollback()
        r = self.client.post(
            f"/api/files?doc_type={doc_type}",
            files={"file": (name, content, "application/pdf")},
            headers=self.who(designation),
        )
        self.db.rollback()
        if r.status_code != 201:
            raise demo.DemoError(f"{designation}: the {name} could not be uploaded: {r.status_code}: {r.text[:120]}")
        return int(r.json()["id"])

    def stage(self, label: str, number: str) -> None:
        self.out.cases[label] = number

    # ---- requests --------------------------------------------------------------------------------------

    def request(
        self,
        item: str,
        qty: int,
        why: str,
        *,
        requester: str = PLANNER,
        location: str = PLANT,
        buy: int | None = None,
    ) -> str:
        made = self.call(
            requester,
            "POST",
            "/api/requisitions",
            {
                "lines": [{"item_code": item, "qty": str(qty)}],
                "need_by": self.day(14),
                "location": location,
                "reason": why,
            },
        )
        no = made["id"] if buy is None else self.confirm_shortfall(made["material_request_nos"], item, buy)
        if not no:
            raise demo.DemoError(f"the demand for {item} did not make a purchase requisition")
        self.call(requester, "POST", f"/api/requisitions/{no}/submit", {"override_reason": "A separate job"})
        return str(no)

    def confirm_shortfall(self, materials: list[str], item: str, qty: int) -> str:
        if len(materials) != 1:
            raise demo.DemoError(f"expected one material request for {item}, got {materials}")
        mr = materials[0]
        checks = self.call(STORE, "GET", f"/api/store-checks?mr_no={mr}")
        if len(checks) != 1:
            raise demo.DemoError(f"expected one proposed store check for {mr}, got {len(checks)}")
        check = checks[0]
        line = next(row for row in check["lines"] if row["item_code"] == item)
        if Decimal(line["uncovered"]) != qty:
            raise demo.DemoError(f"{check['no']} is short {line['uncovered']} {item}; expected {qty}")
        confirmed = self.call(STORE, "POST", f"/api/store-checks/{check['no']}/confirm")
        if len(confirmed["requests"]) != 1:
            raise demo.DemoError(f"confirming {check['no']} did not make one purchase requisition")
        return str(confirmed["requests"][0])

    def waiting_on(self, no: str) -> str | None:
        """The designation of whoever the request waits for, or None."""
        waiting = self.q(
            "select approver from approval_step where request_no = :n and status = 'pending' order by step limit 1",
            n=no,
        )
        if not waiting:
            return None
        row = self.q("select designation from org_user where code = :c", c=waiting[0][0])
        return str(row[0][0]) if row else None

    def approve_request(self, no: str) -> None:
        """Whoever the rules name approves (nothing to do when it approved itself)."""
        while (who := self.waiting_on(no)) is not None:
            self.call(who, "POST", f"/api/requisitions/{no}/approve", {})

    # ---- quotation requests and orders ----------------------------------------------------------------

    def orders_of(self, request_no: str) -> list[str]:
        return [
            str(r[0])
            for r in self.q("select distinct po_no from po_line where request_no = :r order by 1", r=request_no)
        ]

    def rfq_of(self, request_no: str) -> tuple[str, int | None]:
        rows = self.q("select no, proposal_id from rfq where request_no = :r order by no", r=request_no)
        if len(rows) != 1:
            raise demo.DemoError(f"request {request_no} should have one quotation request, has {len(rows)}")
        return str(rows[0][0]), rows[0][1]

    def send_rfq(self, rfq: str, proposal: int | None, buyer: str) -> None:
        if proposal is None:
            raise demo.DemoError(f"{rfq} has no 'send' decision waiting")
        self.call(buyer, "POST", f"/api/admin/proposals/{proposal}/approve", {})
        self.work()

    def invited(self, rfq: str) -> list[str]:
        return [str(r[0]) for r in self.q("select supplier_code from rfq_supplier where rfq_no = :n order by 1", n=rfq)]

    def quote(self, rfq: str, supplier: str, price: str, gst: int, buyer: str) -> None:
        self.call(
            buyer,
            "POST",
            f"/api/rfqs/{rfq}/quotes",
            {
                "supplier_code": supplier,
                "valid_until": self.day(30),
                "freight": "0",
                "lines": [
                    {
                        "rfq_line_no": 1,
                        "unit_price": price,
                        "discount_pct": "0",
                        "gst_rate": str(gst),
                        "delivery_days": 7,
                    }
                ],
            },
        )

    def award(self, rfq: str, supplier: str, buyer: str) -> None:
        self.call(
            buyer,
            "POST",
            f"/api/rfqs/{rfq}/award",
            {"choices": {"1": supplier}, "reason": "The lower total cost of the qualifying quotes"},
        )
        self.work()

    def one_order(self, request_no: str) -> str:
        orders = self.orders_of(request_no)
        if len(orders) != 1:
            raise demo.DemoError(f"request {request_no} should give one order, gave {orders}")
        return orders[0]

    def approve_order(self, po: str) -> None:
        """Purchase Head approves an order that waits; one approved by the rule is done already."""
        if self.q("select status from po where no = :n", n=po)[0][0] == "submitted":
            self.call(PURCHASE_HEAD, "POST", f"/api/purchase-orders/{po}/approve", {"comment": "Approved"})

    def send_order(self, po: str, buyer: str) -> None:
        self.call(buyer, "POST", f"/api/purchase-orders/{po}/send")

    # ---- goods receipt and the certificate ------------------------------------------------------------

    def receive_batch(self, po: str, qty: int, batch_no: str) -> str:
        """The store receives a batch-controlled line, naming its batch, lot and expiry as the server requires."""
        item = self.q("select item_code from po_line where po_no = :n and line_no = 1", n=po)[0][0]
        shelf = self.q("select shelf_life_days from item where code = :i", i=item)[0][0] or 365
        done = self.call(
            STORE,
            "POST",
            f"/api/purchase-orders/{po}/receive",
            {
                "challan": f"DC-{po[-5:]}",
                "vehicle": "KA01AB1234",
                "lines": [
                    {
                        "line_no": 1,
                        "qty_received": str(qty),
                        "batch_no": batch_no,
                        "mfg_date": self.day(-5),
                        "expiry_date": self.day(int(shelf) - 5),
                    }
                ],
            },
        )
        return str(done["receipt"])

    def lot_of(self, batch_no: str, item: str = "RM-SUGAR") -> int:
        rows = self.q(
            "select id from stock_lot where item_code = :i and batch_no = :b order by id desc limit 1",
            i=item,
            b=batch_no,
        )
        if not rows:
            raise demo.DemoError(f"the receipt of batch {batch_no} made no lot")
        return int(rows[0][0])

    def certify(self, lot_id: int, batch_no: str) -> None:
        """A synthetic COA is uploaded by the quality analyst, attached by the same person, then checked by the QA
        manager: the server refuses to let the uploader verify their own document."""
        document_id = self.file(
            ANALYST,
            name=f"coa-{batch_no}.pdf",
            doc_type="lot_certificate",
            content=f"%PDF-1.4\n% synthetic certificate of analysis for {batch_no}\n".encode(),
        )
        self.call(
            ANALYST,
            "POST",
            f"/api/inventory/batches/{lot_id}/certificate",
            {"document_id": document_id, "number": f"COA-{batch_no}"},
        )
        self.call(QUALITY, "POST", f"/api/inventory/batches/{lot_id}/certificate/verify")

    def inspect(self, receipt: str, qty: int) -> None:
        """QA, not the store that received the goods, decides what the inspection accepts."""
        self.call(
            QUALITY,
            "POST",
            f"/api/receipts/{receipt}/inspect",
            {"lines": [{"line_no": 1, "qty_accepted": str(qty), "qty_rejected": "0"}]},
        )

    # ---- services --------------------------------------------------------------------------------------

    def confirm_service(self, po: str) -> str:
        """The planner who asked for the co-packing confirms it; the store never does."""
        done = self.call(
            PLANNER,
            "POST",
            "/api/services/confirm",
            {
                "po_no": po,
                "line_no": 1,
                "basis": "pct",
                "value": "100",
                "period_from": self.day(-30),
                "period_to": self.day(0),
                "remarks": "Co-packing of the glucose family pack, confirmed by the planner",
            },
        )
        return str(done["entry"])

    # ---- invoices and payment -------------------------------------------------------------------------

    def invoice(self, po: str, *, price: Decimal | None = None, expect: str = "approved") -> str:
        """AP enters the supplier's invoice for the order's first line, at the order's price unless `price` says
        otherwise (the supplier billed more); the match must end as `expect`."""
        head = self.q("select supplier_code from po where no = :n", n=po)[0]
        supplier = self.q("select gstin, e_invoice_applicable from supplier where code = :c", c=head[0])[0]
        line = self.q("select line_no, qty, unit_price from po_line where po_no = :n order by line_no limit 1", n=po)[0]
        buyer_gstin = self.q("select gstin from gst_registration limit 1")[0][0]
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
                    "qty": str(line[1]),
                    "unit_price": str(_money(Decimal(line[2]) if price is None else price)),
                }
            ],
        }
        if supplier[1]:
            body["irn"] = hashlib.sha256(f"{head[0]}|{number}".encode()).hexdigest().upper()
        made = self.call(AP, "POST", "/api/invoices", body)
        if made.get("status") != expect:
            raise demo.DemoError(f"the invoice for {po} should be {expect}, is {made.get('status')}: {made}")
        return str(made["invoice"])

    def payment_run(self) -> str:
        from p2p.platform import reference  # noqa: PLC0415 - only the demo seed needs the calendar here

        calendar = reference.calendar_for(self.db)
        day = self.today if calendar.is_working_day(self.today) else calendar.next_working_day(self.today)
        made = self.call(
            FINANCE, "POST", "/api/payment-runs", {"run_date": day.isoformat(), "window_days": PAYMENT_WINDOW_MAX}
        )
        return str(made.get("run") or made.get("id") or made.get("no"))

    def approve_run(self, run: str) -> None:
        """The CFO approves on the run's page. The demo seed has no mailbox to read a code from, so the setting is
        raised for this one approval and put back (the walk-through shows the real code from Mailpit)."""
        self.db.execute(text("update org_setting set value = '999999999.00' where key = 'payment_run_otp_above'"))
        self.db.commit()
        try:
            self.call(CFO, "POST", f"/api/payment-runs/{run}/approve", {"code": None})
        finally:
            self.db.rollback()
            self.db.execute(text("update org_setting set value = '0.00' where key = 'payment_run_otp_above'"))
            self.db.commit()

    def file_run(self, run: str) -> None:
        self.call(FINANCE, "POST", f"/api/payment-runs/{run}/file")

    def settle_run(self, run: str) -> None:
        """Finance records each payment with its bank reference, then the bank's statement settles them. This is the
        same safe helper the Apex runner uses: the writes go through settlement and bank_statement services, both of
        which audit, and the business day is pinned only while the statement is imported."""
        finance = users.user_id_by_email(self.slug, self._email.get(FINANCE, ""))
        if finance is None:
            raise demo.DemoError("the company has no Finance login")
        run_date = self.q("select run_date from payment_run where no = :r", r=run)[0][0]
        was_pinned, earlier = today_is_pinned(), business_today()
        pin_today(run_date)
        try:
            pays = self.q("select no, amount from payment where run_no = :r order by no", r=run)
            rows = ["date,utr,narration,debit,credit"]
            for n, (pay_no, amount) in enumerate(pays, start=1):
                utr = f"HDFC{run_date:%y%m%d}{n:08d}"
                settlement.record(
                    self.db, str(pay_no), finance, utr=utr, value_date=run_date, evidence=None, tenant=self.slug
                )
                rows.append(f"{run_date.isoformat()},{utr},NEFT {pay_no} DEMO,{amount},0.00")
            bank_statement.import_statement(self.db, "\n".join(rows) + "\n", finance, today=run_date, tenant=self.slug)
        finally:
            pin_today(earlier if was_pinned else None)

    # ---- the ERP plan, quotation requests and what is left open --------------------------------------

    def plan_request(self) -> tuple[str, str]:
        """The planner runs MRP over the ERP's plan and recipes and releases the buy items; the store confirms its check
        and the planner submits the requisition it makes. Returns the MRP run and the requisition."""
        mrp = self.call(PLANNER, "POST", "/api/mrp/run", {})["no"]
        released = self.call(PLANNER, "POST", f"/api/mrp/runs/{mrp}/release", {})
        if len(released["checks"]) != 1:
            raise demo.DemoError(f"releasing {mrp} should propose one store check, proposed {released['checks']}")
        confirmed = self.call(STORE, "POST", f"/api/store-checks/{released['checks'][0]}/confirm")
        if len(confirmed["requests"]) != 1:
            raise demo.DemoError(f"confirming {released['checks'][0]} should make one requisition")
        no = str(confirmed["requests"][0])
        self.call(PLANNER, "POST", f"/api/requisitions/{no}/submit", {"override_reason": "A separate job"})
        return str(mrp), no

    def order_of(self, request_no: str, item: str) -> str:
        orders = [
            str(r[0])
            for r in self.q(
                "select distinct po_no from po_line where request_no = :r and item_code = :i order by 1",
                r=request_no,
                i=item,
            )
        ]
        if len(orders) != 1:
            raise demo.DemoError(f"{request_no} should give one order for {item}, gave {orders}")
        return orders[0]

    def rfq_for(self, request_no: str, category: str) -> tuple[str, int | None]:
        rows = self.q(
            "select no, proposal_id from rfq where request_no = :r and category_code = :c order by no",
            r=request_no,
            c=category,
        )
        if len(rows) != 1:
            raise demo.DemoError(f"{request_no} should have one {category} quotation request, has {len(rows)}")
        return str(rows[0][0]), rows[0][1]

    def quote_every_line(self, rfq: str, buyer: str) -> list[str]:
        """Each invited supplier quotes the whole RFQ at the item's standard price, the first one asked a little
        lower than the next (2% steps), the GST the item carries, and a delivery that is in time for its need-by."""
        lines = self.q(
            "select l.line_no, l.need_by, i.standard_price, i.gst_rate_before, i.gst_rate_after, "
            "i.gst_rate_change_date from rfq_line l join item i on i.code = l.item_code "
            "where l.rfq_no = :n order by l.line_no",
            n=rfq,
        )
        asked = self.invited(rfq)
        for rank, supplier in enumerate(asked):
            factor = Decimal(100 + 2 * rank) / 100
            self.call(
                buyer,
                "POST",
                f"/api/rfqs/{rfq}/quotes",
                {
                    "supplier_code": supplier,
                    "valid_until": self.day(30),
                    "freight": "0",
                    "lines": [
                        {
                            "rfq_line_no": no,
                            "unit_price": str(_money(Decimal(price) * factor)),
                            "discount_pct": "0",
                            "gst_rate": str(current_gst_rate(before, after, changed, self.today)),
                            "delivery_days": max(1, min(7, (need - self.today).days - 2)),
                        }
                        for no, need, price, before, after, changed in lines
                    ],
                },
            )
        return asked

    def award_recommended(self, rfq: str, buyer: str) -> None:
        """The buyer takes what the comparison recommends on every line (no reason is needed for that)."""
        found = quotes.comparison(self.db, rfq, self.today)
        self.db.rollback()
        choices = {str(line.rfq_line_no): line.recommended for line in found.lines}
        if not all(choices.values()):
            raise demo.DemoError(f"{rfq} has a line with no recommended supplier: {choices}")
        self.call(buyer, "POST", f"/api/rfqs/{rfq}/award", {"choices": choices})
        self.work()

    def cover_received(self, item: str) -> None:
        """Stock that arrives on what was bought for a material request is proposed back to the store for it (nothing
        is set aside by itself): the store confirms that check, so the request shows covered and nothing is short."""
        for (no,) in self.q(
            "select distinct c.no from stock_check c join stock_check_line l on l.check_id = c.id "
            "where c.status = 'proposed' and l.item_code = :i order by 1",
            i=item,
        ):
            done = self.call(STORE, "POST", f"/api/store-checks/{no}/confirm")
            if done["requests"]:
                raise demo.DemoError(f"confirming {no} for {item} made new requests {done['requests']}")

    def orders_of_rfq(self, rfq: str) -> list[str]:
        return [
            str(r[0])
            for r in self.q(
                "select distinct po_no from po_line where source = 'award' and source_ref like :r order by 1",
                r=f"{rfq}-%",
            )
        ]

    def accept_variance(self, invoice: str) -> int | None:
        """The proposal (if any) that waits to accept the price variance of a blocked invoice."""
        rows = self.q(
            "select id from proposal where status = 'pending' and payload::text like :i order by id desc limit 1",
            i=f"%{invoice}%",
        )
        return int(rows[0][0]) if rows else None


# ---- the cases -----------------------------------------------------------------------------------------


def _sugar(run: _Run) -> str:
    """1,000 KGS of powdered sugar at the CNT-0001 rate (Rs 46/kg, GST 5%: Rs 48,300). The request is approved by
    the plant head, sourcing buys it on the contract, and the rule issues and sends it with no buyer."""
    # The separate populate case uses the reset shelf's 700 KGS before buying the remaining 1,000.
    no = run.request("RM-SUGAR", 1700, "Powdered sugar for the December biscuit plan", buy=1000)
    run.approve_request(no)
    run.work()
    po = run.one_order(no)
    status, touchless, sent_at = run.q("select status, touchless, sent_at from po where no = :n", n=po)[0]
    if not touchless or status != "sent" or sent_at is None:
        raise demo.DemoError(f"{po} should be a touchless, sent order, is status={status}, touchless={touchless}")
    run.stage(STAGES[0], po)
    return po


def _plan(run: _Run) -> dict[str, str]:
    """The ERP's plan reaches orders: MRP over the recipes, the store's check, one requisition the CFO approves, and
    the rule issues and sends the three commodity orders on their rate contracts. Returns item -> order."""
    synced = run.q("select entities from erp_sync_run where finished_at is not null order by id desc limit 1")
    feeds = synced[0][0] if synced else {}
    for entity in LEGACY_ENTITIES:
        feed = feeds.get(entity, {})
        # The synthetic export includes rejected stock rows for the ERP's conflict report.
        if not feed.get("accepted"):
            detail = feed.get("reason") or feed.get("counts") or "no rows accepted"
            raise demo.DemoError(f"the demo ERP sync did not load {entity}: {detail}")
    mrp, no = run.plan_request()
    run.approve_request(no)
    run.work()
    orders = {item: run.order_of(no, item) for item in ("RM-SUGAR", "RM-MAIDA", "RM-PALM")}
    for item, po in orders.items():
        status, touchless, sent_at, contract = run.q(
            "select status, touchless, sent_at, contract_code from po where no = :n", n=po
        )[0]
        if not touchless or status != "sent" or sent_at is None or contract is None:
            raise demo.DemoError(f"{po} ({item}) should be a touchless, sent contract order, is {status}")
    check = run.q("select no from stock_check where status = 'confirmed' order by id desc limit 1")[0][0]
    run.stage(PLAN_STAGE, f"{mrp}, {check}, {no}")
    run.stage(STAGES[0], orders["RM-SUGAR"])
    run.request_no = no
    return orders


def _packaging(run: _Run, request_no: str) -> None:
    """The packaging lines of the plan go to quotation: three approved suppliers quote every line, the buyer takes the
    recommendation, and the order is approved by the Purchase Head if its value needs it and sent by the buyer."""
    rfq, proposal = run.rfq_for(request_no, "PM")
    run.send_rfq(rfq, proposal, PM_BUYER)
    run.quote_every_line(rfq, PM_BUYER)
    run.award_recommended(rfq, PM_BUYER)
    orders = run.orders_of_rfq(rfq)
    if not orders:
        raise demo.DemoError(f"{rfq} was awarded but made no order")
    for po in orders:
        run.approve_order(po)
        run.send_order(po, PM_BUYER)
    run.stage(STAGES[1], ", ".join([rfq, *orders]))


def _receipt(
    run: _Run, po: str, qty: int, batch_no: str, item: str = "RM-SUGAR", stage: str | None = STAGES[2]
) -> None:
    """The store takes in the batch with its number and expiry; QA attaches a synthetic COA and a second person checks
    it before the inspection can release the lot. The order of the steps is the server's: a certificate-verified lot
    is a condition of releasing a raw material that arrives with one."""
    receipt = run.receive_batch(po, qty, batch_no)
    lot_id = run.lot_of(batch_no, item)
    run.call(
        QUALITY,
        "POST",
        f"/api/receipts/{receipt}/inspect",
        {"lines": [{"line_no": 1, "qty_accepted": str(qty), "qty_rejected": "0"}]},
        expect=409,
    )
    if run.q("select status from stock_lot where id = :i", i=lot_id)[0][0] != "quarantine":
        raise demo.DemoError(f"batch {batch_no} should stay in quarantine until its COA is verified")
    run.certify(lot_id, batch_no)
    run.inspect(receipt, qty)
    verified, lot_status = run.q("select certificate_verified_at, status from stock_lot where id = :i", i=lot_id)[0]
    if verified is None or lot_status != "released":
        raise demo.DemoError(f"batch {batch_no} should be verified and released, is {lot_status}")
    if stage:
        run.stage(stage, f"{receipt}, {batch_no}")


def _copack(run: _Run) -> str:
    """A current co-packing service at the co-packer's store. The planner raises it and the planner confirms it: the
    store never confirms a service. Returns its order (invoiced later, wrongly, as a case left for the purchase head)."""
    no = run.request("SV-01", 800, "Co-pack the glucose family pack at Tumakuru", location=CO_PACK)
    run.approve_request(no)
    run.work()
    rfq, proposal = run.rfq_of(no)
    run.send_rfq(rfq, proposal, RM_BUYER)
    run.quote_every_line(rfq, RM_BUYER)
    run.award_recommended(rfq, RM_BUYER)
    po = run.one_order(no)
    run.approve_order(po)
    run.send_order(po, RM_BUYER)
    entry = run.confirm_service(po)
    place = run.q("select ship_to_location from po where no = :n", n=po)[0][0]
    if place != CO_PACK:
        raise demo.DemoError(f"the co-pack order {po} should go to {CO_PACK}, goes to {place}")
    confirmed_by = run.q("select accepted_by from service_entry where no = :n", n=entry)[0][0]
    asked_by_planner = run.q("select code from org_user where designation = :d", d=PLANNER)[0][0]
    if confirmed_by != asked_by_planner:
        raise demo.DemoError(f"the co-pack service {entry} should be confirmed by the planner, is {confirmed_by}")
    run.stage(STAGES[3], f"{po}, {entry}")
    return po


def _money_side(run: _Run, po: str) -> str:
    """An invoice that matches the sugar receipt, a CFO-approved run and its bank file. The run is settled by the
    bank's synthetic statement when its day has come (a run is dated a working day, today or later)."""
    invoice = run.invoice(po)
    run.stage(STAGES[4], invoice)
    filed = run.payment_run()
    run.approve_run(filed)
    run.file_run(filed)
    run.stage(STAGES[5], filed)
    return filed


def _settle(run: _Run, filed: str) -> bool:
    """Settle a filed run from the synthetic statement if its day has come. Returns whether it did."""
    run_date = run.q("select run_date from payment_run where no = :r", r=filed)[0][0]
    if run_date > run.today:
        run.out.note = (
            f"{filed} is dated {run_date:%d %b %Y}, the next working day, so it is filed and not settled yet; "
            f"run `python -m p2p.cli demo settle {run.slug}` on or after that day"
        )
        return False
    run.settle_run(filed)
    run.work()
    run.stage(STAGES[6], filed)
    return True


# ---- what is left open for the roles -------------------------------------------------------------------


def _open_cases(run: _Run, request_no: str, orders: dict[str, str], copack_po: str) -> None:
    """Work left on purpose, one case for each role that has something to decide or do."""
    # the plant head: a pest-control request of Rs 18,000 (the plant head's band is Rs 10,000 to Rs 1,00,000)
    pest = run.request("SV-03", 1, "Quarterly pest control and fumigation of the plant", requester=OPERATOR)
    waiting = run.waiting_on(pest)
    if waiting != "Plant Head":
        raise demo.DemoError(f"{pest} should wait for the Plant Head, waits for {waiting}")
    run.stage(OPEN_STAGES[0], pest)

    # the raw-material buyer: the other materials of the plan are out to quotation and all three suppliers answered
    rfq, proposal = run.rfq_for(request_no, "RM")
    run.send_rfq(rfq, proposal, RM_BUYER)
    asked = run.quote_every_line(rfq, RM_BUYER)
    if run.q("select status from rfq where no = :n", n=rfq)[0][0] != "sent":
        raise demo.DemoError(f"{rfq} should still wait for the buyer's award")
    run.stage(OPEN_STAGES[1], f"{rfq}, {len(asked)} quotes")

    # QA: the maida lot is in the store, quarantined, with no certificate or inspection yet
    po = orders["RM-MAIDA"]
    receipt = run.receive_batch(po, 1000, f"MAI-{run.today:%y%m}-0001")
    run.stage(OPEN_STAGES[2], f"{receipt}, {po}")

    # the purchase head: the co-packer billed Rs 36 a carton for a Rs 34 order, so the invoice is blocked
    bad = run.invoice(copack_po, price=Decimal(36), expect="blocked")
    run.call(AP, "POST", f"/api/invoices/{bad}/release", {"reason": "The co-packer's rate went up from this month"})
    run.stage(OPEN_STAGES[3], bad)

    # the CFO: palm oil received and released like the sugar, invoiced at the order price, its run waiting for a code
    _receipt(run, orders["RM-PALM"], 500, f"PAL-{run.today:%y%m}-0001", "RM-PALM", None)
    run.cover_received("RM-PALM")
    run.invoice(orders["RM-PALM"])
    second = run.payment_run()
    run.stage(OPEN_STAGES[4], second)

    # the purchase head: the supplier's new price from 1 January 2027 is sent for activation by the buyer
    run.call(RM_BUYER, "POST", "/api/contracts/CNT-0002/versions/submit")
    run.stage(OPEN_STAGES[5], "CNT-0002")


def populate(slug: str = "veridian") -> Populated:
    """Make the Veridian cases. Raises DemoError when it is not safe to; a failure in a case is reported in `stopped`
    and leaves everything made so far (as the Apex runner does for its later stages)."""
    demo.require_local_database()
    with tenants.control_session() as control:
        if control.execute(text("select 1 from tenant where slug = :s"), {"s": slug}).first() is None:
            raise demo.DemoError(f"there is no company '{slug}'; make it with `demo reset veridian --mrp` first")
    with Session(routing.engine_for(slug)) as check:
        if check.execute(text("select count(*) from mrp_run")).scalar_one():
            raise demo.DemoError(f"'{slug}' is already populated; use `demo populate {slug} --reset` to start over")

    was_pinned, pinned_day = today_is_pinned(), business_today()
    pin_today(None)  # one real day for every business date and every audit row
    run = _Run(slug)
    run.out.day = run.today
    batch_no = f"SUG-{run.today:%y%m}-0001"  # a synthetic batch, with the expiry the item's shelf life requires
    try:
        orders = _plan(run)
        _packaging(run, run.request_no)
        _receipt(run, orders["RM-SUGAR"], 1000, batch_no)
        run.cover_received("RM-SUGAR")
        # the ERP's own open sugar order arrives as a second verified lot: nothing is set aside for it, so it is free
        erp_sugar = run.q("select po_no from po_line where item_code = 'RM-SUGAR' and source_ref = 'erp:simulated'")[0][
            0
        ]
        _receipt(run, erp_sugar, 500, f"SUG-{run.today:%y%m}-0002", "RM-SUGAR", ERP_SUGAR_STAGE)
        run.cover_received("RM-SUGAR")
        copack = _copack(run)
        filed = _money_side(run, orders["RM-SUGAR"])
        _settle(run, filed)
        _open_cases(run, run.request_no, orders, copack)
    except Exception as exc:  # noqa: BLE001 - each case stands on its own; the report says where the rest stopped
        run.out.stopped = f"{type(exc).__name__}: {exc}"
    finally:
        run.db.rollback()
        run.db.close()
        pin_today(pinned_day if was_pinned else None)
    return run.out


def settle(slug: str = "veridian") -> list[str]:
    """Settle the filed runs whose day has come, from a synthetic bank statement. Returns the runs it settled."""
    demo.require_local_database()
    run = _Run(slug)
    done: list[str] = []
    try:
        for (no,) in run.q("select no from payment_run where status = 'file_generated' order by no"):
            if _settle(run, str(no)):
                done.append(str(no))
    finally:
        run.db.rollback()
        run.db.close()
    return done
