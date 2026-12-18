"""Apex's manager review. Business transactions use the normal services under the five demo logins."""

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from email.message import EmailMessage
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

import p2p.platform.demo as demo
from p2p.ai_steps.gateway import Gateway
from p2p.formulas import material as material_rules
from p2p.formulas.calendar import IST, business_now, business_today, pin_today, today_is_pinned
from p2p.formulas.orders import current_gst_rate
from p2p.invoices import einvoice, price_measures, reading, runs
from p2p.main import app
from p2p.orders import quotes
from p2p.orders import service as ordering
from p2p.orders.document import Pdf
from p2p.platform import audit, crypto, emails, outbox, reference, routing, settings, tenants, users
from p2p.platform.mailbox import parse_rfc822
from p2p.platform.sod import user
from p2p.receiving import goods
from p2p.receiving import stock as stock_service
from p2p.requests import drafts, estimates, replenishment
from p2p.requests import jobs as request_jobs

ADMIN, MANAGER, BUYER, FINANCE, OPERATIONS = "Admin", "Manager", "Buyer", "Finance", "Operations"
LOCATION = "PLT-CKN"
GAP = 14


@dataclass
class Populated:
    slug: str
    cases: dict[str, str] = field(default_factory=dict)
    low_items_left: list[str] = field(default_factory=list)
    stopped: str | None = None


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class _Clock:
    """The time on audit rows while the demo replays an earlier day: the hour of the step, a second per row."""

    def __init__(self, day: date) -> None:
        self.day, self.hour, self._rows = day, 9, 0

    def at(self, hour: int) -> None:
        self.hour, self._rows = hour, 0

    def __call__(self) -> datetime:
        self._rows += 1
        return datetime.combine(self.day, time(self.hour), IST) + timedelta(seconds=self._rows)


class _Run:
    def __init__(self, slug: str) -> None:
        self.slug = slug
        self.company = demo.company(demo.MAIN)
        self.client = TestClient(app)
        self.db = Session(routing.engine_for(slug))
        self.today = business_today()
        self._tokens: dict[str, dict[str, str]] = {}
        people = self.db.execute(text("select code, designation, email from org_user")).all()
        self._email: dict[str, str] = {r[1]: r[2] for r in people}
        self._designation: dict[str, str] = {r[0]: r[1] for r in people}
        self._invoice_seq = 0
        self.clock: _Clock | None = None
        self.winners: dict[str, str] = {}  # the supplier each quotation request was priced for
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
        if r.status_code == 401:  # a token lasts 15 minutes and a populate can take longer: sign in again, once
            self._tokens.pop(designation, None)
            r = self.client.request(method, path, json=body, headers=self.who(designation))
        self.db.rollback()
        if r.status_code != expect:
            raise demo.DemoError(f"{designation}: {method} {path} gave {r.status_code}: {r.text[:200]}")
        return r.json()

    def mailed_code(self, purpose: str) -> str:
        """The one-time code in the latest email of this kind (the demo reads its own mail, as a person would)."""
        [(sealed,)] = self.q(
            "select inbox_body from email_message where linked_type = :p and inbox_is_code order by id desc limit 1",
            p=purpose,
        )
        found = re.search(r"Your one-time code is (\d{6})", json.loads(crypto.decrypt(sealed))["body"])
        if found is None:
            raise demo.DemoError("the emailed code could not be read")
        return found.group(1)

    def sign_run(self, run_no: str) -> None:
        """Finance signs the run with the emailed code; above the limit the Manager then signs too (owner, 11 Dec)."""
        for who in (FINANCE, MANAGER):
            self.call(who, "POST", f"/api/payment-runs/{run_no}/code")
            signed = self.call(
                who, "POST", f"/api/payment-runs/{run_no}/approve", {"code": self.mailed_code("payment_run")}
            )
            if signed["status"] == "approved":
                return

    def q(self, sql: str, **params: Any) -> list[Any]:
        self.db.rollback()
        return list(self.db.execute(text(sql), params).all())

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

    def stocked_request(
        self,
        lines: list[tuple[str, int]],
        why: str,
        *,
        submit: bool = True,
        gap: int = 0,
        requester: str = OPERATIONS,
        on_order: dict[str, int] | None = None,
    ) -> str:
        """A request for stocked items, made the way the people make it: the requester asks Operations (a material
        request and its proposed check), Autopilot or the Manager confirms stock, and the draft request for the rest is
        submitted. `lines` is what is to be bought: the store is asked for that much more than it holds, so its check
        leaves exactly that to buy; `on_order` is what open orders nobody claimed bring in time, which the check also
        counts. Returns the request number."""
        wanted = [(code, qty + int(self.free_stock(code)) + (on_order or {}).get(code, 0)) for code, qty in lines]
        mr = demo.seed_material_request(
            self.db,
            self.login(requester),
            [(code, Decimal(qty)) for code, qty in wanted],
            location=LOCATION,
            need_by=date.fromisoformat(self.day(7 + gap * GAP)),
            reason=why,
        )
        confirmed = demo.confirm_seed_stock_check(self.db, self.company, self.slug, mr, self.today)
        left = list(confirmed.get("requests") or [])
        if len(left) != 1:
            raise demo.DemoError(f"the store check on {mr} should leave one draft request, left {left}")
        no = str(left[0])
        bought = {
            str(row[0]): int(Decimal(row[1]))
            for row in self.q("select item_code, qty from request_line where request_no = :n", n=no)
        }
        if bought != dict(lines):
            raise demo.DemoError(f"the store check on {mr} should leave {lines} to buy, left {bought}")
        if submit:
            self.call(requester, "POST", f"/api/requisitions/{no}/submit", {"override_reason": "A separate job"})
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
        self.at(10)
        while (who := self.waiting_on(no)) is not None:
            self.call(who, "POST", f"/api/requisitions/{no}/approve", {})
        self._settle_approval_mail("request", no, "approval_step", "request_no")

    def orders_of(self, request_no: str) -> list[str]:
        return [
            r[0] for r in self.q("select distinct po_no from po_line where request_no = :r order by 1", r=request_no)
        ]

    def rfq_of(self, request_no: str) -> tuple[str, int | None]:
        rows = self.q("select no, proposal_id from rfq where request_no = :r order by no", r=request_no)
        if len(rows) != 1:
            raise demo.DemoError(f"request {request_no} should have one quotation request, has {len(rows)}")
        return str(rows[0][0]), rows[0][1]

    def send_rfq(self, rfq: str, proposal: int | None) -> None:
        if proposal is None:
            raise demo.DemoError(f"{rfq} has no 'send' decision waiting")
        self.call(BUYER, "POST", f"/api/admin/proposals/{proposal}/approve", {})

    def invited(self, rfq: str) -> list[str]:
        return [r[0] for r in self.q("select supplier_code from rfq_supplier where rfq_no = :n order by 1", n=rfq)]

    def quote(
        self,
        rfq: str,
        supplier: str,
        prices: dict[int, str],
        gst: int,
        *,
        delivery_days: int = 5,
        max_qty: dict[int, int] | None = None,
        **terms: Any,
    ) -> None:
        """A buyer enters a supplier's quote; `max_qty` is what a supplier can supply of a line when less than asked and
        `terms` are the quote's own terms (freight, packing_forwarding, insurance, one_off_charge, price_basis ...)."""
        self.db.rollback()
        quotes.enter_quote(
            self.db,
            rfq,
            quotes.QuoteInput(
                supplier_code=supplier,
                valid_until=self.today + timedelta(days=30),
                lines=[
                    quotes.QuoteLineInput(
                        rfq_line_no=line,
                        unit_price=Decimal(price),
                        gst_rate=Decimal(gst),
                        delivery_days=delivery_days,
                        qty=Decimal((max_qty or {})[line]) if line in (max_qty or {}) else None,
                    )
                    for line, price in prices.items()
                ],
                **terms,
            ),
            user(self.login(BUYER)),
            now=datetime.combine(self.today, time(12), IST),
        )

    # ---- orders ---------------------------------------------------------------------------------------

    def _code_limit(self) -> Decimal:
        return settings.number(self.db, "approval_otp_above", "500000.00")

    def approve_order(self, po: str) -> None:
        """The person named by the order's rule approves each step."""
        self.at(14)
        while pending := self.q(
            "select coalesce(s.delegate, s.approver), p.version from po_approval_step s "
            "join po p on p.no = s.po_no where s.po_no = :n and s.status = 'pending' "
            "order by s.round desc, s.step limit 1",
            n=po,
        ):
            approver, version = pending[0]
            who = self._designation[approver]
            body: dict[str, Any] = {"comment": "Approved", "version": version}
            if self.q("select 1 from po where no = :n and total > :limit", n=po, limit=self._code_limit()):
                # above the company's limit the approver asks for an emailed code and gives it back
                self.call(who, "POST", f"/api/purchase-orders/{po}/approval-code", {"version": version})
                body["code"] = self.mailed_code("po_approval")
            self.call(who, "POST", f"/api/purchase-orders/{po}/approve", body)
        self._settle_approval_mail("po", po, "po_approval_step", "po_no")

    def send_order(self, po: str, *, acknowledge: bool = True) -> None:
        # Autopilot sends an order in the buyer's tier by itself; only an order still waiting is sent by the buyer
        self.at(15)
        self._release_held(po)
        if self.q("select status from po where no = :n", n=po)[0][0] != "approved":
            if acknowledge:
                self.acknowledge(po)
            return
        try:
            self.call(BUYER, "POST", f"/api/purchase-orders/{po}/send")
        except demo.DemoError as exc:
            if " is sent;" not in str(exc) and " is acknowledged;" not in str(exc):
                raise
        if acknowledge:
            self.acknowledge(po)

    def _release_held(self, po: str) -> None:
        """Autopilot holds an order it issued for its undo window and the worker sends it after; on a pinned demo clock
        that moment never comes, so the demo runs the same release at the end of the window."""
        from p2p.orders import autopilot_release  # noqa: PLC0415 - only the demo needs it here

        self.db.rollback()
        version = int(self.q("select version from po where no = :n", n=po)[0][0])
        row = autopilot_release.find(self.db, po, version)
        if not row:
            return
        due = max(row["available_at"], business_now()) + timedelta(minutes=1)
        if row["state"] in {"held", "releasing"}:
            autopilot_release.release_due(self.db, self.slug, po, version, now=due)
            self.db.commit()
        # the order email waits in the outbox until the worker delivers it; delivery marks the order sent
        for (message_id,) in self.q(
            "select intent_ref from autopilot_buying_intent where channel = 'mail' and po_no = :n and version = :v",
            n=po,
            v=version,
        ):
            outbox.deliver(self.db, message_id, self.slug, now=due)
            self.db.commit()

    def acknowledge(self, po: str, *, promised_on: date | None = None, note: str | None = None) -> None:
        """The buyer records the supplier's acknowledgement of the version it was sent, by phone: each line on the date
        ordered (a date per line, block 8)."""
        self.send_order(po, acknowledge=False)  # a supplier acknowledges only what it was sent
        self.at(16)
        version = int(self.q("select version from po where no = :n", n=po)[0][0])
        lines = {
            str(n): (promised_on or promised or need_by).isoformat()
            for n, promised, need_by in self.q(
                "select line_no, promised_date, need_by from po_line where po_no = :n and status = 'open' "
                "and coalesce(promised_date, need_by) is not null order by line_no",
                n=po,
            )
        }
        self.call(
            BUYER, "POST", f"/api/purchase-orders/{po}/acknowledge",
            {"version": version, "lines": lines, "note": note or "Confirmed by phone with the supplier's sales desk"},
        )  # fmt: skip
        self.stamp("po", po, acknowledged_at=16)

    @contextmanager
    def on(self, day: date) -> Iterator[None]:
        previous = business_today() if today_is_pinned() else None
        today, clock = self.today, self.clock
        self.today, self.clock = day, _Clock(day)
        pin_today(day)
        audit.set_clock(self.clock)
        try:
            yield
        finally:
            self.today, self.clock = today, clock
            pin_today(previous)
            audit.set_clock(clock)

    def at(self, hour: int) -> None:
        """The hour of the next step on a replayed day (the audit rows of the step carry it)."""
        if self.clock:
            self.clock.at(hour)

    def _settle_approval_mail(self, kind: str, no: str, steps: str, key: str) -> None:
        """The emails asking for a decision that has been made are stale: one still waiting to go is cancelled, one
        already sent is marked read for its recipient. A step still waiting for its approver keeps its email."""
        waiting = {
            f"{kind}.{no}.{r[0]}.{r[1]}"
            for r in self.q(f"select round, step from {steps} where {key} = :n and status = 'pending'", n=no)  # noqa: S608
        }
        for email_id, message_id, ref in self.q(
            "select id, message_id, linked_id from email_message where linked_type = 'approval' "
            "and linked_id like :p and status in ('queued', 'sent')",
            p=f"{kind}.{no}.%",
        ):
            if any(str(ref).startswith(step) for step in waiting):
                continue
            if not outbox.cancel(self.db, message_id, "The decision was made before the email went out"):
                self.db.execute(
                    text(
                        "insert into email_inbox_read (email_id, principal_kind, principal_id, read_at) "
                        "select r.email_id, 'staff', r.user_id, now() from email_inbox_recipient r "
                        "where r.email_id = :i and r.user_id is not null on conflict do nothing"
                    ),
                    {"i": email_id},
                )
            self.db.commit()

    def stamp(self, table: str, no: str, **hours: int) -> None:
        dates = {name: datetime.combine(self.today, time(hour), IST) for name, hour in hours.items()}
        _record_history_dates(self.db, table, no, **dates)
        if table == "po":
            version_fields = {"created_at": "made_at", "sent_at": "sent_at", "acknowledged_at": "acknowledged_at"}
            version_dates = {version_fields[field]: at for field, at in dates.items() if field in version_fields}
            if version_dates:
                _record_history_dates(self.db, "po_version", no, **version_dates)

    def source(self, request: str) -> None:
        self.call(BUYER, "POST", f"/api/requisitions/{request}/source")

    def make_orders(self, no: str) -> None:
        self.db.rollback()
        self.at(13)
        ordering.order_request(
            self.db, self.slug, no, user(self.login(BUYER)), as_of=self.today, consolidate=False, now=business_now()
        )

    def request(
        self,
        item_code: str,
        qty: int,
        need: date,
        reason: str,
        *,
        requester: str = OPERATIONS,
        cost_centre: str = "CC-PRD",
    ) -> str:
        return self.request_lines([(item_code, qty)], need, reason, requester=requester, cost_centre=cost_centre)

    def request_lines(
        self,
        wanted: list[tuple[str, int]],
        need: date,
        reason: str,
        *,
        requester: str = OPERATIONS,
        cost_centre: str | dict[str, str] = "CC-PRD",
    ) -> str:
        """One typed request with a line per item (the first item's category heads it), submitted by the requester.
        `cost_centre` is one for every line or the cost centre of each item (the others stay on production)."""
        self.db.rollback()
        self.at(9)
        actor = user(self.login(requester))
        code = next(code for code, title in self._designation.items() if title == requester)
        department = str(
            self.db.execute(text("select department_code from org_user where code = :c"), {"c": code}).scalar_one()
        )
        info = drafts.item_info(self.db, [item for item, _ in wanted])
        lines = []
        for item_code, qty in wanted:
            item = info[item_code]
            unit, factor = drafts.purchase_unit(item)
            quantity = Decimal(qty)
            estimate = estimates.for_item(
                self.db, item_code, unit, quantity, self.today, item["standard_price"], LOCATION
            )
            if estimate is None:
                raise demo.DemoError(f"{item_code} has no estimate on {self.today}")
            lines.append(
                drafts.DraftLine(
                    item_code,
                    item["name"],
                    quantity,
                    unit,
                    quantity * factor,
                    estimate.price,
                    _money(quantity * estimate.price),
                    need,
                    item["gl"],
                    reason,
                    category_code=item["category_code"],
                    stock_qty=quantity * factor,
                    est_source=estimate.source,
                    cost_centre_code=cost_centre.get(item_code, "CC-PRD")
                    if isinstance(cost_centre, dict)
                    else cost_centre,
                )
            )
        request = drafts.DraftRequest(
            LOCATION, info[wanted[0][0]]["category_code"], "normal", lines, department=department, requester=code
        )
        no = drafts.write(self.db, actor, request, as_of=self.today, source_ref=reason, justification=reason)
        self.db.commit()
        self.call(requester, "POST", f"/api/requisitions/{no}/submit", {"override_reason": reason})
        return no

    def open_rfq(self, request: str, item: str) -> tuple[str, list[str], int]:
        """Source the request, send its quotation request and say who was asked and the item's GST rate today."""
        self.at(11)
        self.source(request)
        rfq, proposal = self.rfq_of(request)
        self.send_rfq(rfq, proposal)
        before, after, change = self.q(
            "select gst_rate_before, gst_rate_after, gst_rate_change_date from item where code = :i", i=item
        )[0]
        gst = current_gst_rate(Decimal(before), Decimal(after), change, self.today)
        if gst is None:
            raise demo.DemoError(f"{item} has no GST rate on {self.today}")
        return rfq, self.invited(rfq), int(gst)

    def rfq(
        self,
        request: str,
        item: str,
        base: str,
        *,
        preferred: str | tuple[str, ...] | None = None,
        lead: int = 5,
        spread: str | None = None,
    ) -> str:
        """Quote every supplier asked: the preferred one (the first of several that was asked) at `base`, the others
        Rs 2 a rank above it, or `spread` percent a rank above it."""
        rfq, invited, gst = self.open_rfq(request, item)
        wanted = (preferred,) if isinstance(preferred, str) else tuple(preferred or ())
        winner = next((s for s in wanted if s in invited), None)
        if wanted and winner is None and isinstance(preferred, str):
            raise demo.DemoError(f"{preferred} was not invited to {rfq}")
        if wanted:
            winner = winner or invited[0]
            self.winners[rfq] = winner
        for index, supplier in enumerate(invited, 1):
            if supplier == winner:
                price = Decimal(base)
            elif spread:
                price = _money(Decimal(base) * (1 + Decimal(spread) / 100 * index))
            else:
                price = Decimal(base) + 2 * index
            self.quote(rfq, supplier, {1: str(price)}, gst, delivery_days=lead)
        self.stamp("rfq", rfq, created_at=11, confirmed_at=11, sent_at=11)
        return rfq

    def stamp_order(self, po: str) -> None:
        """Date an order's own steps (made, approved, sent) on the day the story is told."""
        approved_at, sent_at = self.q("select approved_at, sent_at from po where no = :n", n=po)[0]
        stamps = {"created_at": 13}
        if approved_at:
            stamps["approved_at"] = 14
            self.stamp("po_approved_version", po, approved_at=14)
            if self.q(
                "select 1 from po_approval_step s join po p on p.no = s.po_no and p.approval_round = s.round "
                "where s.po_no = :n and s.status = 'approved'",
                n=po,
            ):
                self.stamp("po_approval_step", po, acted_at=14)
        if sent_at:
            stamps["sent_at"] = 15
        self.stamp("po", po, **stamps)

    def buy(
        self,
        item: str,
        qty: int,
        need: date,
        reason: str,
        *,
        requester: str = OPERATIONS,
        cost_centre: str = "CC-PRD",
        quote: tuple[str | tuple[str, ...], str] | None = None,
        lead: int = 5,
        approve: bool = True,
        send: bool = True,
        spread: str | None = None,
    ) -> str:
        no = self.request(item, qty, need, reason, requester=requester, cost_centre=cost_centre)
        self.approve_request(no)
        self.stamp("request", no, created_at=9, submitted_at=9, decided_at=10)
        if quote:
            supplier, price = quote
            rfq = self.rfq(no, item, price, preferred=supplier, lead=lead, spread=spread)
            supplier = self.winners.get(rfq, str(supplier))
            self.at(12)
            award = self.call(
                BUYER,
                "POST",
                f"/api/rfqs/{rfq}/award",
                {"choices": {"1": supplier}, "reason": f"Confirmed price and delivery with {supplier} for this lot."},
            )
            if proposal := award.get("proposal_id"):
                self.call(MANAGER, "POST", f"/api/admin/proposals/{proposal}/approve", {})
            self.stamp("award", rfq, at=12)
        else:
            self.source(no)
        self.make_orders(no)
        orders = self.orders_of(no)
        if len(orders) != 1:
            raise demo.DemoError(f"{no} should make one purchase order, found {orders}")
        po = str(orders[0])
        if approve:
            self.approve_order(po)
        if send:
            self.send_order(po, acknowledge=False)
        self.stamp_order(po)
        return po

    def receiver_inspects(self) -> bool:
        return settings.value(self.db, "receiver_may_inspect", "false").strip().lower() == "true"

    def receive(
        self,
        po: str,
        qty: int | None = None,
        *,
        receiver: str = OPERATIONS,
        inspector: str | None = None,
        rejected: int = 0,
    ) -> str:
        """The store receives the order's open lines in full, the first line `qty` of it when given (`rejected` of it
        failing inspection). The receiver inspects when the company allows it (`receiver_may_inspect`), else Finance."""
        actor = self.login(receiver)
        self.db.rollback()
        self.at(10)
        wanted = {
            int(n): Decimal(qty if qty is not None and index == 0 else left)
            for index, (n, left) in enumerate(
                self.q("select line_no, qty from po_line where po_no = :n and status = 'open' order by line_no", n=po)
            )
        }
        receipt = goods.post_receipt(
            self.db,
            po,
            [goods.LineIn(n, got, Decimal(0), None) for n, got in wanted.items()],
            goods.Header(
                challan=f"DC-{po[-5:]}",
                remarks="Counted against the supplier's packing list",
                # read only when the receiver asked for the goods and the company allows it with a reason
                sod_reason="Operations runs the store at the plant; the count is checked against the packing list",
            ),
            actor,
            as_of=self.today,
            tenant=self.slug,
        )
        self.stamp("goods_receipt", receipt.no, created_at=10)
        if receipt.pending_inspection:
            self.at(12)
            first = min(wanted)
            goods.inspect(
                self.db,
                receipt.no,
                [
                    goods.Decision(
                        n,
                        wanted[n] - (rejected if n == first else 0),
                        Decimal(rejected if n == first else 0),
                        "Rust on the bearing races" if rejected and n == first else None,
                    )
                    for n in receipt.pending_inspection
                ],
                self.login(inspector or (receiver if self.receiver_inspects() else FINANCE)),
                as_of=self.today,
                tenant=self.slug,
            )
            self.stamp("goods_receipt", receipt.no, inspected_at=12)
        return receipt.no

    def invoice(
        self, po: str, *, price_factor: Decimal = Decimal(1), qty: Decimal | None = None, number: str | None = None
    ) -> dict[str, Any]:
        """The supplier's invoice for every line of the order (the first line's quantity `qty` when given)."""
        self.at(14)
        head = self.q("select supplier_code from po where no = :n", n=po)[0]
        supplier = self.q("select gstin, e_invoice_applicable from supplier where code = :c", c=head[0])[0]
        lines = self.q("select line_no, qty, unit_price from po_line where po_no = :n order by line_no", n=po)
        buyer_gstin = self.q("select buyer_gstin from po where no = :n", n=po)[0][0]
        self._invoice_seq += 1
        number = number or f"INV-{self.today:%y%m}-{self._invoice_seq:03d}"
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
                    "qty": str(qty if qty is not None and index == 0 else line[1]),
                    "unit_price": str(_money(Decimal(line[2]) * price_factor)),
                }
                for index, line in enumerate(lines)
            ],
        }
        if supplier[1]:
            body["irn"] = einvoice.irn_of(str(supplier[0]), self.today, "INV", number)
        return dict(self.call(FINANCE, "POST", "/api/invoices", body))

    def pdf(self, title: str, *lines: str) -> bytes:
        pdf = Pdf(self.db)
        pdf.add(pdf.p(title, pdf.heading), *(pdf.p(line) for line in lines))
        return pdf.build(title)

    def upload(self, role: str, path: str, filename: str, mime: str, data: bytes) -> dict[str, Any]:
        self.db.rollback()
        response = self.client.post(path, files={"file": (filename, data, mime)}, headers=self.who(role))
        self.db.rollback()
        if response.status_code != 200:
            raise demo.DemoError(f"{path} gave {response.status_code}: {response.text[:200]}")
        return dict(response.json())


_HISTORY_DATES = {
    "request": ("no", {"created_at", "submitted_at", "decided_at"}),
    "rfq": ("no", {"created_at", "confirmed_at", "sent_at"}),
    "rfq_supplier": ("rfq_no", {"invited_at"}),
    "award": ("rfq_no", {"at"}),
    "po": ("no", {"created_at", "approved_at", "sent_at", "acknowledged_at", "closed_at"}),
    "po_approved_version": ("po_no", {"approved_at"}),
    "po_approval_step": ("po_no", {"acted_at"}),
    "po_version": ("po_no", {"made_at", "sent_at", "acknowledged_at"}),
    "goods_receipt": ("no", {"created_at", "inspected_at"}),
    "invoice": ("no", {"received_at"}),
}


def _record_history_dates(db: Session, table: str, no: str, **dates: datetime) -> None:
    """Store the occurrence dates of a replayed transaction, retaining the actual import time in audit."""
    key, allowed = _HISTORY_DATES[table]
    if not dates or dates.keys() - allowed:
        raise demo.DemoError(f"unexpected historical date fields for {table}")
    fields = ", ".join(dates)
    assignments = ", ".join(f"{name} = :{name}" for name in dates)
    target = f"{key} = :no"
    if table == "po_version":
        target += " and version = (select version from po where no = :no)"
    if table == "po_approved_version":
        target += " and version = (select approved_version from po where no = :no)"
    if table == "po_approval_step":
        target += " and status = 'approved' and round = (select approval_round from po where no = :no)"
    previous = db.execute(
        text(f"select {fields} from {table} where {target} for update"),  # noqa: S608 - fixed allowlist
        {"no": no},
    ).mappings()
    before = [dict(row) for row in previous]
    if not before:
        raise demo.DemoError(f"{table} {no} has no historical transaction to date")
    db.execute(text(f"update {table} set {assignments} where {target}"), {"no": no, **dates})  # noqa: S608
    audit.record(db, audit.SYSTEM, "demo.history_date", table, no, before=before, after=dates)
    db.commit()


def _working_before(run: _Run, days: int) -> date:
    calendar = reference.calendar_for_location(run.db, LOCATION)
    day = run.today
    for _ in range(days):
        day = calendar.on_or_before(day - timedelta(days=1))
    return day


def _shortage(run: _Run) -> None:
    item = (
        "code,name,description,category_code,kind,default_gl,base_uom,purchase_uom,pack_size,moq,"
        "hsn_sac,gst_rate_before,gst_rate_after,gst_rate_confidence,standard_price,stocked,default_lead_days\n"
        "RM-13,Mechanical seal 25 mm,Seal for the 3 HP trial lot,RAW,goods,1410,NOS,NOS,1,1,"
        "848420,18,18,CONFIRMED,,true,7\n"
    )
    uploaded = run.upload(ADMIN, "/api/masters/imports/item", "trial-seal.csv", "text/csv", item.encode())
    if uploaded["added"] != 1:
        raise demo.DemoError(f"trial seal master did not load: {uploaded['rejected']}")
    mr = demo.seed_material_request(
        run.db,
        run.login(OPERATIONS),
        [("RM-13", Decimal(40))],
        location=LOCATION,
        need_by=date.fromisoformat(run.day(10)),
        reason="The new 3 HP pump needs a 25 mm seal. The item master still has no price.",
    )
    result = demo.confirm_seed_stock_check(run.db, run.company, run.slug, mr, run.today)
    if result.get("requests"):
        raise demo.DemoError(f"{mr} should stay short until the new seal has a price")
    run.out.cases["Shortage with no price"] = str(mr)


def _buyer_queue(run: _Run) -> None:
    run.call(
        ADMIN,
        "PUT",
        "/api/setup/single-source/RM-11",
        {
            "supplier_code": "SUP-006",
            "reason": "Only Western Industrial Supplies stocks the qualified enamel paint grade.",
        },
    )
    for item, qty, story in (
        ("RM-09", 50, "The new capacitor lot has no rate contract. The buyer needs fresh quotations."),
        (
            "RM-11",
            90,
            "The export motor finish requires the qualified enamel shade. The buyer must confirm the single-source route.",
        ),
    ):
        no = run.request(item, qty, date.fromisoformat(run.day(14)), story)
        run.approve_request(no)
        run.out.cases[story] = no

    enquiry_day = _working_before(run, 6)
    with run.on(enquiry_day):  # in force before the belt enquiry below went out
        approval = run.call(
            BUYER,
            "POST",
            "/api/vendors/SUP-002/categories",
            {
                "category": "MRO",
                "scope": {"locations": [LOCATION]},
                "reason": "Gujarat Bearings and Seals also supplies replacement drive belts to Chakan.",
            },
            expect=202,  # a new category for a supplier is a proposal the Manager approves
        )
        run.call(MANAGER, "POST", f"/api/admin/proposals/{approval['proposal_id']}/approve", {})

    for item, qty, price, story in (
        (
            "RM-09",
            150,
            "85.00",
            "Capacitors for a December pump lot. Suppliers have quoted and the buyer must compare them.",
        ),
        ("RM-10", 150, "58.00", "Terminal boxes for a replacement motor batch. Suppliers have replied with prices."),
        ("SP-01", 45, "210.00", "V-belts for the standby test rig. The suppliers have responded to the enquiry."),
    ):
        need = date.fromisoformat(run.day(15))
        # the enquiry went out last week and the suppliers have answered: its reply date is already past
        with run.on(enquiry_day):
            no = run.request(item, qty, need, story, cost_centre="CC-MNT" if item == "SP-01" else "CC-PRD")
            run.approve_request(no)
            run.stamp("request", no, created_at=9, submitted_at=9, decided_at=10)
            rfq = run.rfq(no, item, price)
        run.out.cases[story] = rfq


def _deliveries(run: _Run) -> None:
    today = run.today
    due = today - timedelta(days=3)
    with run.on(due - timedelta(days=10)):
        late = run.buy(
            "RM-02",
            12,
            due,
            "Castings for the trial pump. The foundry missed dispatch and nothing arrived.",
            cost_centre="CC-TRY",
        )
        run.acknowledge(late, promised_on=due, note="The foundry confirmed the date but has sent no dispatch note.")
    run.out.cases["Foundry missed dispatch"] = late

    with run.on(_working_before(run, 4)):
        sent = run.buy(
            "PK-01",
            1000,
            today + timedelta(days=8),
            "Export cartons for December dispatch. Western Packaging has yet to confirm the order.",
            quote=("SUP-004", "44.00"),
        )
    run.out.cases["Packaging supplier has not answered"] = sent

    need = today + timedelta(days=7)
    seal = run.buy(
        "RM-07",
        60,
        need,
        "Mechanical seals for the next build. The supplier is waiting on rubber.",
        quote=("SUP-002", "92.00"),
    )
    # two working days after the date on the order line, within the three a supplier may confirm without a change
    ordered = run.q("select min(need_by) from po_line where po_no = :n", n=seal)[0][0]
    promise = reference.calendar_for_location(run.db, LOCATION).add_working_days(ordered, 2)
    run.acknowledge(
        seal, promised_on=promise, note="Seal rubber arrived late. The supplier needs two more working days."
    )
    run.out.cases["Seal supplier promised late"] = seal


def _manager_queue(run: _Run) -> None:
    day = _working_before(run, 9)
    with run.on(day):
        stuck = run.request_lines(
            [("RM-01", 180), ("RM-02", 90)],
            date.fromisoformat(run.day(28)),
            "Motor bodies for the next build. The Manager is waiting for the revised production schedule.",
        )
        run.stamp("request", stuck, created_at=9, submitted_at=10)
    run.out.cases["Request waiting over seven working days"] = stuck
    run.out.cases["Order needs Manager approval"] = run.buy(
        "RM-08",
        125,
        date.fromisoformat(run.day(18)),
        "Winding wire for the December production lot.",
        quote=("SUP-005", "858.00"),
        approve=False,
        send=False,
    )

    start = (run.today.replace(day=1) + timedelta(days=62)).replace(day=1)
    end = (start + timedelta(days=92)).replace(day=1) - timedelta(days=1)
    made = run.call(
        BUYER,
        "POST",
        "/api/rfqs/period",
        {
            "location_code": LOCATION,
            "period_from": start.isoformat(),
            "period_to": end.isoformat(),
            "lines": [{"item_code": "RM-08", "qty": "350"}],
            "note": "Fix the copper price before the next production quarter.",
        },
        expect=201,
    )
    rfq = str(made["rfq_no"])
    run.call(BUYER, "POST", "/api/rfqs/confirm-send", {"rfqs": [rfq]})
    for index, supplier in enumerate(made["invited"]):
        run.quote(rfq, supplier, {1: str(880 + index * 20)}, 18)
    run.call(
        BUYER,
        "POST",
        f"/api/rfqs/{rfq}/award",
        {
            "choices": {"1": made["invited"][0]},
            "reason": "The mill can hold this price for the full quarter.",
        },
        expect=202,
    )
    run.out.cases["Quarterly copper award awaiting approval"] = rfq


def _budgets(run: _Run) -> None:
    for amount, reason in (
        ("3740.00", "The trial needs less tooling. Move the unused allowance into the production materials budget."),
        ("1000.00", "Spare belts and seals for the standby rig need a small increase in the maintenance allowance."),
    ):
        body: dict[str, Any] = {
            "cost_centre_code": "CC-TRY"
            if amount != "1000.00"
            else "CC-MNT",  # inside the automatic limit: made by itself
            "gl_code": "1410" if amount != "1000.00" else "1430",
            "period": run.today.strftime("%Y-%m"),
            "amount": amount,
            "reason": reason,
            "kind": "supplement",
        }
        if amount == "3740.00":
            body.update(kind="transfer", to={"cost_centre_code": "CC-PRD"})
        proposal = run.call(FINANCE, "POST", "/api/budgets/adjustments", body, expect=201)["proposal_id"]
        if body["kind"] == "transfer":
            run.call(MANAGER, "POST", f"/api/admin/proposals/{proposal}/approve", {})
        run.out.cases[reason] = str(proposal)


def _blocked_and_held(run: _Run) -> None:
    today = run.today
    with run.on(today - timedelta(days=12)):
        price = run.buy(
            "RM-08",
            40,
            today - timedelta(days=3),
            "Copper wire for the motor rewinding line.",
            quote=("SUP-005", "858.00"),  # Operations asks (owner, 12 Dec): the Buyer stays free to decide its price
        )
        short = run.buy(
            "RM-08",
            30,
            today - timedelta(days=2),
            "Copper wire for the half-HP winding line.",
            requester=BUYER,
            quote=("SUP-003", "864.00"),
        )
        reject = run.buy(
            "RM-06",
            30,
            today - timedelta(days=2),
            "Bearings for the assembly line. Some may need sorting.",
            requester=BUYER,
            quote=("SUP-002", "36.00"),
        )
        for po in (price, short, reject):
            run.acknowledge(po)

    with run.on(today - timedelta(days=2)):
        run.receive(price, 40)
        run.receive(short, 24)
        run.out.cases["Bearings rejected with rust on the races"] = run.receive(reject, 30, rejected=6)
    for po, factor, story in (
        (price, Decimal("1.08"), "Supplier billed eight percent above the order"),
        (short, Decimal(1), "Supplier billed all 30 kg after shipping only 24 kg"),
    ):
        invoice = run.invoice(po, price_factor=factor)
        if invoice["status"] != "blocked":
            raise demo.DemoError(f"{story}: expected a blocked invoice, got {invoice['status']}")
        run.out.cases[story] = str(invoice["invoice"])


def _payable(run: _Run) -> None:
    calendar = reference.calendar_for(run.db)
    pay_day = calendar.on_or_before(run.today)
    invoice_day = pay_day - timedelta(days=30)
    with run.on(invoice_day - timedelta(days=12)):
        po = run.buy("RM-04", 30, invoice_day, "Impellers for the November pump lot.", requester=BUYER)
        run.acknowledge(po, promised_on=invoice_day)
    with run.on(invoice_day):
        run.receive(po, 30)
        original = run.invoice(po)
        run.stamp("invoice", original["invoice"], received_at=14)
        number = str(run.q("select supplier_invoice_no from invoice where no = :n", n=original["invoice"])[0][0])
    run.out.cases["November invoice due this week"] = str(original["invoice"])

    with run.on(pay_day):
        # the weekly job's call: the system proposes the run, Finance reviews and signs it with the emailed code
        run.db.rollback()
        made = runs.propose_run(
            run.db, pay_day, None, window_days=0, include_advances=False, tenant=run.slug, automatic_on=pay_day
        )
        run_no = str(made["run"])
        run.call(FINANCE, "POST", f"/api/payment-runs/{run_no}/submit")
        run.sign_run(run_no)
        run.call(FINANCE, "POST", f"/api/payment-runs/{run_no}/file")
        [payment] = run.q("select no from payment where run_no = :r", r=run_no)
        reason = "Bank returned the transfer. The beneficiary IFSC does not match the account (R03)."
        proof = run.pdf("Bank return advice", str(payment[0]), reason)
        response = run.client.post(
            f"/api/payments/{payment[0]}/failed",
            data={"reason": reason, "value_date": pay_day.isoformat()},
            files={"proof": ("return-advice.pdf", proof, "application/pdf")},
            headers=run.who(FINANCE),
        )
        if response.status_code != 200:
            raise demo.DemoError(f"bank return failed: {response.text[:200]}")
    run.out.cases["Bank returned the transfer"] = str(payment[0])
    run.out.cases["Payment run"] = run_no
    with run.on(invoice_day):
        duplicate = run.invoice(po, number=number)
    if duplicate["status"] != "cancelled":
        raise demo.DemoError("The repeated supplier invoice was not caught as a duplicate.")
    run.out.cases["Supplier sent the same invoice number twice"] = str(duplicate["invoice"])


def _msme(run: _Run) -> None:
    calendar = reference.calendar_for(run.db)
    received = run.today - timedelta(days=40)
    # the 45-day deadline falls on a working day, so the date to pay by and the due date are one and the same
    while not (calendar.is_working_day(received) and calendar.is_working_day(received + timedelta(days=45))):
        received -= timedelta(days=1)
    with run.on(received - timedelta(days=8)):
        po = run.buy(
            "RM-06",
            220,
            received,
            "Bearings for the October build from a micro supplier.",
            requester=BUYER,
            quote=("SUP-002", "36.00"),
        )
        run.acknowledge(po, promised_on=received)
    with run.on(received):
        run.receive(po, 220)
        invoice = run.invoice(po)
        run.stamp("invoice", invoice["invoice"], received_at=14)
    run.out.cases["Micro supplier invoice nearing its payment deadline"] = str(invoice["invoice"])


def _import_and_mail(run: _Run) -> None:
    suppliers = (
        "code,legal_name,legal_form,pan,gst_reg_type,gstin,state_code,status\n"
        "SUP-901,Konkan Trial Hardware,proprietorship,KONPS0000A,regular,27INVALID,27,prospect\n"
        "SUP-902,Deccan Trial Fasteners,proprietorship,DECTS0000A,regular,24INVALID,27,prospect\n"
    )
    imported = run.upload(
        ADMIN, "/api/masters/imports/supplier", "supplier-onboarding.csv", "text/csv", suppliers.encode()
    )
    if len(imported["rejected"]) != 2:
        raise demo.DemoError(f"expected two supplier import rejects: {imported['rejected']}")
    run.out.cases["Supplier upload has two invalid GSTINs"] = str(imported["file_name"])

    supplier, gstin, sender = run.q(
        "select s.legal_name, s.gstin, c.email from supplier s join supplier_contact c on c.supplier_code = s.code "
        "where s.code = 'SUP-006' order by c.is_primary desc, c.email limit 1"
    )[0]
    pdf = run.pdf(
        "Tax invoice WIS/2627/1184",
        str(supplier),
        f"GSTIN {gstin}",
        run.day(),
        "40 B-42 V-belts at Rs 210.00 each",
        "Taxable Rs 8,400.00, GST Rs 1,512.00, total Rs 9,912.00",
    )
    mail = EmailMessage()
    mail["From"] = str(sender)
    mail["To"] = settings.value(run.db, "invoice_receipt_mailbox", "invoices@apexpumps.example")
    mail["Message-ID"] = "<wis-2627-1184@westernindustrial.example>"
    mail["Date"] = business_now()
    mail["Subject"] = "Invoice WIS/2627/1184 for test bench V-belts"
    mail.set_content("Please see our invoice for 40 B-42 V-belts. We do not have your purchase order reference.")
    mail.add_attachment(pdf, maintype="application", subtype="pdf", filename="WIS-2627-1184.pdf")
    incoming = parse_rfc822(mail.as_bytes())
    email_id = emails.ingest(run.db, run.slug, incoming)
    if email_id is None:
        raise demo.DemoError("The demo supplier email already exists.")
    [draft] = reading.read_email(
        run.db, run.slug, email_id, Gateway(adapters={}, routes={"default": []}), as_of=run.today
    )
    run.out.cases["Supplier invoice email is missing its order reference"] = str(draft)


def _onboarding(run: _Run) -> None:
    """Three suppliers the Buyer invited, for Finance's Suppliers page: one not yet filled in, one waiting for Finance's
    checks, and one with a red flag (the bank account is in another name) and two of Finance's four checks done. Each
    has its own address, phone and bank account, so the only flag is the one meant."""
    from p2p.formulas.gstin import gstin_check_char  # noqa: PLC0415
    from p2p.masters import onboarding_links  # noqa: PLC0415

    category = str(run.q("select code from item_category order by code limit 1")[0][0])

    def invite(name: str, email: str) -> int:
        made = run.call(
            BUYER, "POST", "/api/supplier-invitations", {"name": name, "email": email, "category": category}
        )
        return int(made["id"])

    def fill(invitation: int, email: str, pan: str, **over: str) -> str:
        link = onboarding_links.issue(run.db, run.slug, invitation, "invite", email)
        run.db.commit()
        first = f"27{pan}1Z"
        form = {
            "legal_form": "pvt_ltd", "pan": pan, "gst_reg_type": "regular", "gstin": first + gstin_check_char(first),
            "msme_category": "none", "address_line1": "Plot 22, MIDC Industrial Area", "city": "Nashik", "state_code": "27",
            "pincode": "422007", "contact_designation": "Accounts manager", "email": email, "phone": "+91 00000 52100",
            "account_no": "602000005210077", "account_no_confirm": "602000005210077", "ifsc": "ICIC0000521",
            "declaration": "yes", **over,
        }  # fmt: skip
        pdf = ("document.pdf", b"%PDF-1.4 a synthetic document", "application/pdf")
        files = {"pan_card": pdf, "gst_certificate": pdf, "cancelled_cheque": pdf}
        if form.get("udyam_no"):
            files["udyam_certificate"] = pdf
        sent = run.client.post(f"/api/supplier-registration/{link}", data=form, files=files)
        run.db.rollback()
        if sent.status_code != 200:
            raise demo.DemoError(f"the registration form gave {sent.status_code}: {sent.text[:200]}")
        return str(sent.json()["reference"])

    waiting = invite("Nashik Precision Castings", "accounts@nashikcastings.example")
    run.out.cases["Supplier invited, not yet filled in"] = str(waiting)
    clean = invite("Girnar Machine Tools", "accounts@girnartools.example")
    code = fill(
        clean, "accounts@girnartools.example", "AAFCG0000M", legal_name="Girnar Machine Tools Private Limited",
        trade_name="Girnar Machine Tools", contact_name="Meena Joshi", account_holder="Girnar Machine Tools",
    )  # fmt: skip
    run.out.cases["New supplier waiting for Finance's checks"] = code
    flagged = invite("Sahyadri Hardware", "accounts@sahyadrihardware.example")
    code = fill(
        flagged, "accounts@sahyadrihardware.example", "AABCS0000K", legal_name="Sahyadri Hardware Private Limited",
        trade_name="Sahyadri Hardware", contact_name="Prakash Deshmukh", account_holder="Deshmukh Engineering Works",
        udyam_no="UDYAM-MH-26-0000412", msme_category="small", phone="+91 00000 52200",
        address_line1="Gat 118, Satpur MIDC",
        account_no="602000005220088", account_no_confirm="602000005220088",
    )  # fmt: skip
    for check in ("gst_portal", "pan_status"):
        done = run.client.post(
            f"/api/supplier-invitations/{flagged}/checks/{check}",
            data={"note": "Active, name matches"},
            files={"file": ("lookup.pdf", b"%PDF-1.4 a synthetic screenshot", "application/pdf")},
            headers=run.who(FINANCE),
        )
        run.db.rollback()
        if done.status_code != 200:
            raise demo.DemoError(f"the Finance check gave {done.status_code}: {done.text[:200]}")
    run.out.cases["New supplier with a red flag (the bank holder is another name)"] = code


def _configure_setting(db: Session, key: str, value: str) -> None:
    db.execute(text("update org_setting set value = :v where key = :k"), {"k": key, "v": value})
    audit.record(db, audit.SYSTEM, "demo.configure", "org_setting", key, after={"value": value})
    db.commit()


def populate(slug: str = demo.MAIN) -> Populated:
    """Create the review queue in an empty Apex company."""
    from p2p.platform import demo_cases_buyer as buyer_cases  # noqa: PLC0415 - it builds on this module's _Run
    from p2p.platform import demo_cases_small as small_cases  # noqa: PLC0415 - so does the small decisions' one
    from p2p.platform import demo_cases_year as year_cases  # noqa: PLC0415 - so does the year before the cases

    demo.require_local_database()
    with tenants.control_session() as control:
        if control.execute(text("select 1 from tenant where slug = :s"), {"s": slug}).first() is None:
            raise demo.DemoError(f"there is no company '{slug}'; make it with `demo reset` first")
    run = _Run(slug)
    try:
        if set(run._email) != {ADMIN, MANAGER, BUYER, FINANCE, OPERATIONS}:
            raise demo.DemoError("reset Apex to its five-role profile before populating it")
        if run.q("select 1 from request limit 1"):
            raise demo.DemoError(f"'{slug}' already has requests; use `demo populate {slug} --reset` to start over")
        send_policy = settings.value(run.db, "po_send_requires_confirmation", "true")
        _configure_setting(run.db, "po_send_requires_confirmation", "true")
        try:
            year = year_cases.populate(run)
            _shortage(run)
            _deliveries(run)
            _manager_queue(run)
            _budgets(run)
            _payable(run)
            _blocked_and_held(run)
            _msme(run)
            _onboarding(run)
            _buyer_queue(run)
            buyer_cases.populate(run)
            _negotiation_rounds(run)
            small_cases.populate(run)
            year.hand_over()
            _import_and_mail(run)
            price_measures.record(run.db, run.today)
            planned, _ = replenishment.plan(run.db, run.today)
            run.out.low_items_left = sorted({line.item_code for req in planned for line in req.lines if line.item_code})
        finally:
            run.db.rollback()
            _configure_setting(run.db, "po_send_requires_confirmation", send_policy)
        request_jobs.queue_daily_check(run.db, slug)
        return run.out
    finally:
        run.db.close()
        run.client.close()


def _negotiation_rounds(run: _Run) -> None:
    """The Negotiation tab (owner, 12 Dec) as the mock's RFQ-84 shows it: one RFQ for copper wire, seals and capacitors,
    every quote above the target (last paid + the tolerance). Round 1: the Buyer asks the lowest quote of the capacitors
    for the last price paid and it comes inside the target ("Within target"); the copper's plan is above the Buyer's
    band, so the Manager approves its target and walk-away first, and that supplier keeps its price. Round 2 is with the
    Buyer. Everything goes through the API as the role logins; the suppliers answer through the counter-offer service."""
    from p2p.platform.sod import Actor  # noqa: PLC0415 - only this case needs these
    from p2p.sourcing import negotiations, price_history  # noqa: PLC0415

    wanted = [("RM-08", 200), ("RM-07", 600), ("RM-09", 700)]
    no = run.request_lines(
        wanted, date.fromisoformat(run.day(25)), "Windings, seals and capacitors for the Q4 pump lots."
    )
    run.approve_request(no)
    rfq, invited, gst = run.open_rfq(no, "RM-08")
    lines = {
        code: n
        for n, (code,) in enumerate(
            run.q("select item_code from rfq_line where rfq_no = :n order by line_no", n=rfq), 1
        )
    }
    if set(lines) != {code for code, _ in wanted} or len(invited) < 3:
        raise demo.DemoError(f"{rfq} should hold the three items and three suppliers: {lines}, {invited}")
    paid = {}
    for code, _ in wanted:
        uom = run.q("select uom from rfq_line where rfq_no = :n and item_code = :i", n=rfq, i=code)[0][0]
        last = price_history.last_paid_at(run.db, code, LOCATION, uom, run.today)
        if last is None:
            raise demo.DemoError(f"{code} has no last price paid at {LOCATION}")
        paid[code] = last.price
    a, b, c = invited[:3]
    # (supplier, % above the last price paid for copper, seals, capacitors): b is the lowest on copper, a on capacitors
    for supplier, rise in ((a, ("6.0", "3.5", "2.6")), (b, ("4.2", "3.0", "3.4")), (c, ("5.1", "4.4", "4.0"))):
        prices = {
            lines[code]: str(_money(paid[code] * (1 + Decimal(r) / 100)))
            for (code, _), r in zip(wanted, rise, strict=True)
        }
        run.quote(rfq, supplier, prices, gst, delivery_days=7)
    run.stamp("rfq", rfq, created_at=11, confirmed_at=11, sent_at=11)

    def ask(line: int, supplier: str, code: str) -> None:
        price = _money(paid[code])
        path = f"/api/rfqs/{rfq}/negotiation"
        tab = run.call(BUYER, "GET", path)
        item = next(i for i in tab["items"] if i["line"] == line)
        if item["approval"] and item["approval"]["needed"]:
            asked = run.call(BUYER, "POST", f"{path}/approval", {"line": line, "lines": [line], "supplier": supplier})
            run.call(MANAGER, "POST", f"{path}/approval/{asked['proposal_id']}/approve", {})
        reply_by = date.fromisoformat(run.day(3))
        # one item per message: the Buyer drafts it in the panel and sends exactly what the draft returned
        body = {"line": line, "lines": [line], "supplier": supplier, "price": str(price),
                "reply_by": reply_by.isoformat()}  # fmt: skip
        draft = run.call(BUYER, "POST", f"{path}/draft", body)
        ticked = [i for i in draft["items"] if i["ticked"]]
        run.call(BUYER, "POST", f"{path}/send", {
            "line": line, "lines": [i["line"] for i in ticked], "supplier": supplier,
            "prices": {str(i["line"]): i["price"] for i in ticked if i["price"] is not None},
            "reply_by": draft["ask"]["reply_by"], "message": draft["message"], "round": draft["round"],
        })  # fmt: skip

    ask(lines["RM-09"], a, "RM-09")
    ask(lines["RM-08"], b, "RM-08")
    now = business_now()
    for supplier, answer in (
        (a, negotiations.Answer(action="revise", prices={lines["RM-09"]: _money(paid["RM-09"] * Decimal("1.01"))})),
        (b, negotiations.Answer(action="decline")),
    ):
        offer = next(o for o in negotiations.history(run.db, rfq, run.today) if o["supplier"] == supplier)
        contact, address = run.q(
            "select id, email from supplier_contact where supplier_code = :s order by id limit 1", s=supplier
        )[0]
        # the supplier answers from its counter-offer page, as the portal does
        negotiations.respond(run.db, rfq, supplier, offer["id"], answer, Actor("service", f"supplier-portal:{supplier}"),
                             now, address=address, contact=contact)  # fmt: skip
        run.db.commit()  # run.q starts from a clean session
    tab = run.call(BUYER, "GET", f"/api/rfqs/{rfq}/negotiation")
    states = {i["line"]: i["open"] for i in tab["items"]}
    if states.get(lines["RM-09"]) is not False or not states.get(lines["RM-08"]):
        raise demo.DemoError(f"{rfq}: the capacitors should be inside the target and the copper above it: {states}")
    run.out.cases["Negotiation in round 2, one item already within target"] = rfq
