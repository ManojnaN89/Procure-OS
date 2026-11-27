"""Fill the Veridian demo company (a biscuit plant) with cases at the main stages of the flow, so a walk-through can
start in the middle.

    python -m p2p.cli demo populate veridian          (after `demo reset veridian`; `--reset` does both)

Like the Apex runner, every step is a call to the real API as one of Veridian's own logins and the worker runs the jobs
that follow, so the numbers, audit rows, notifications and emails are the real thing. The only direct database writes
are the same two the Apex runner makes: a temporary setting change for the payment run's approval (put back at once)
and the business day pinned while the synthetic bank statement is imported. The company must have no requests yet,
and the database must be on this machine.

Apex's runner is deliberately not reused: its designations (Production Manager, Storekeeper, Buyer), its plant
(PLT-CKN) and its MRO cases are not Veridian's, and it turns `po.issue` off while seeding. Veridian's sugar order is
the point of the case set, so its `po.issue: auto` gate is left as the company has it.

What it leaves behind (all document numbers are returned in `Populated.cases`):

    a touchless sugar order on CNT-0001, issued and sent by the rule with no buyer,
    a packaging RFQ sent to approved PM suppliers, quoted twice and awarded, with its order sent,
    a batch-controlled sugar receipt, inspected by QA with its COA attached and verified by a second person,
    a co-pack service order at the co-packer, confirmed by the planner who asked for it,
    an invoice matched against the sugar receipt, a payment run filed with a bank file, and a settlement from a
    synthetic bank statement (the same safe helper the Apex runner uses).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

import p2p.platform.demo as demo
from p2p.formulas.calendar import business_today
from p2p.invoices import bank_statement, settlement
from p2p.main import app
from p2p.platform import routing, tenants, users, worker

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

STAGES = (
    "sugar: touchless sent order",
    "packaging: RFQ awarded and order sent",
    "sugar receipt: verified COA lot",
    "co-pack: service confirmed by the planner",
    "invoice: matched and approved",
    "payment run: approved and filed",
    "payment run: settled from a synthetic statement",
)


@dataclass
class Populated:
    slug: str
    cases: dict[str, str] = field(default_factory=dict)  # stage -> document number(s)
    low_items_left: list[str] = field(default_factory=list)  # the CLI prints this, as it does for Apex
    stopped: str | None = None  # why a later stage was not made; the earlier ones are in place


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
                        "expiry_date": self.day(365),
                    }
                ],
            },
        )
        return str(done["receipt"])

    def lot_of(self, batch_no: str) -> int:
        rows = self.q(
            "select id from stock_lot where item_code = 'RM-SUGAR' and batch_no = :b order by id desc limit 1",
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
            doc_type="coa",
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
                "period_from": self.day(0),
                "period_to": self.day(30),
                "remarks": "Co-packing of the glucose family pack, confirmed by the planner",
            },
        )
        return str(done["entry"])

    # ---- invoices and payment -------------------------------------------------------------------------

    def invoice(self, po: str) -> str:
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
                {"po_no": po, "po_line_no": line[0], "qty": str(line[1]), "unit_price": str(_money(Decimal(line[2])))}
            ],
        }
        if supplier[1]:
            body["irn"] = hashlib.sha256(f"{head[0]}|{number}".encode()).hexdigest().upper()
        made = self.call(AP, "POST", "/api/invoices", body)
        if made.get("status") != "approved":
            raise demo.DemoError(f"the invoice for {po} should match and be approved, is {made.get('status')}: {made}")
        return str(made["invoice"])

    def payment_run(self) -> str:
        from p2p.platform import reference  # noqa: PLC0415 - only the demo seed needs the calendar here

        calendar = reference.calendar_for(self.db)
        day = self.today if calendar.is_working_day(self.today) else calendar.next_working_day(self.today)
        made = self.call(FINANCE, "POST", "/api/payment-runs", {"run_date": day.isoformat(), "window_days": 120})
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
        from p2p.formulas.calendar import pin_today  # noqa: PLC0415 - only the seed's bank day needs it

        finance = users.user_id_by_email(self.slug, self._email.get(FINANCE, ""))
        if finance is None:
            raise demo.DemoError("the company has no Finance login")
        run_date = self.q("select run_date from payment_run where no = :r", r=run)[0][0]
        earlier = business_today()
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
            pin_today(earlier)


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


def _packaging(run: _Run) -> None:
    """A laminate need above the reorder band goes to quotation: two approved PM suppliers quote, the buyer awards,
    and the resulting order is approved by the Purchase Head and sent by the packaging buyer."""
    # The reset shelf covers 100 KGS; the RFQ is for the other 200.
    no = run.request("PK-LAM-CC", 300, "Printed laminate for the choco chip line", requester=OPERATOR, buy=200)
    run.approve_request(no)
    run.work()
    rfq, proposal = run.rfq_of(no)
    run.send_rfq(rfq, proposal, PM_BUYER)
    asked = run.invited(rfq)
    for supplier in asked:
        price = "236" if supplier == "SUP-008" else "240" if supplier in ("SUP-009", "SUP-010") else "242"
        run.quote(rfq, supplier, price, 18, PM_BUYER)
    run.award(rfq, "SUP-008" if "SUP-008" in asked else asked[0], PM_BUYER)
    po = run.one_order(no)
    run.approve_order(po)
    run.send_order(po, PM_BUYER)
    run.stage(STAGES[1], f"{rfq}, {po}")


def _receipt(run: _Run, po: str, qty: int, batch_no: str) -> None:
    """The store takes in the batch with its number and expiry; QA attaches a synthetic COA and a second person checks
    it before the inspection can release the lot. The order of the steps is the server's: a certificate-verified lot
    is a condition of releasing a raw material that arrives with one."""
    receipt = run.receive_batch(po, qty, batch_no)
    lot_id = run.lot_of(batch_no)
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
    run.stage(STAGES[2], f"{receipt}, {batch_no}")


def _copack(run: _Run) -> None:
    """A current co-packing service at the co-packer's store. The planner raises it and the planner confirms it: the
    store never confirms a service."""
    no = run.request("SV-01", 800, "Co-pack the glucose family pack at Tumakuru", location=CO_PACK)
    run.approve_request(no)
    run.work()
    rfq, proposal = run.rfq_of(no)
    run.send_rfq(rfq, proposal, RM_BUYER)
    asked = run.invited(rfq)
    for supplier in asked:
        run.quote(rfq, supplier, "34" if supplier == "SUP-013" else "36", 18, RM_BUYER)
    run.award(rfq, "SUP-013" if "SUP-013" in asked else asked[0], RM_BUYER)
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


def _money_side(run: _Run, po: str) -> None:
    """An invoice that matches the sugar receipt, a CFO-approved run, its bank file, and a settlement the same way the
    Apex runner settles one. Settlement is last: if the bank helper cannot settle, the invoice and the filed run stay."""
    invoice = run.invoice(po)
    run.stage(STAGES[4], invoice)
    filed = run.payment_run()
    run.approve_run(filed)
    run.file_run(filed)
    run.stage(STAGES[5], filed)
    run.settle_run(filed)
    run.work()
    run.stage(STAGES[6], filed)


def populate(slug: str = "veridian") -> Populated:
    """Make the Veridian cases. Raises DemoError when it is not safe to; a failure in a case is reported in `stopped`
    and leaves everything made so far (as the Apex runner does for its later stages)."""
    demo.require_local_database()
    with tenants.control_session() as control:
        if control.execute(text("select 1 from tenant where slug = :s"), {"s": slug}).first() is None:
            raise demo.DemoError(f"there is no company '{slug}'; make it with `demo reset veridian` first")
    with Session(routing.engine_for(slug)) as check:
        if check.execute(text("select count(*) from request")).scalar_one():
            raise demo.DemoError(f"'{slug}' already has requests; use `demo populate {slug} --reset` to start over")

    run = _Run(slug)
    batch_no = f"SUG-{run.today:%y%m}-0001"  # a synthetic batch, with the expiry the item's shelf life requires
    try:
        sugar = _sugar(run)
        _packaging(run)
        _receipt(run, sugar, 1000, batch_no)
        _copack(run)
        _money_side(run, sugar)
    except Exception as exc:  # noqa: BLE001 - each case stands on its own; the report says where the rest stopped
        run.out.stopped = f"{type(exc).__name__}: {exc}"
    finally:
        run.db.rollback()
        run.db.close()
    return run.out
