"""Shared pieces of the evals of the owner's decisions of 9 December 2026 (E350-E356).

One small class, `Apex`: the main demo company (`demo reset apex`) in a tenant of its own, written to a temporary dataset
folder (the oracles read that copy, never the shared dataset), its people signed in with their own logins and acting
through the public API. The database is read, never written, except where an eval plants something (as the owner, and says so).

What it uses besides the API, all of it set-up or plumbing and never a judgement: `demo.reset_company` (to make the company),
the job worker run by hand (`worker.run_once`, as the evals have no worker process), the pinned business date, the control
database to find a login's person, the mailbox's own intake and `emails.plus_address` (to store a supplier's emailed reply),
the evals' scripted model (`aif`) so no live model is called, and the captured outgoing mail.
"""

import csv
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import env
import lib
from sqlalchemy import text

CENT = Decimal("0.01")
TODAY = (
    lib.TODAY
)  # Friday 6 November 2026, inside the 1 November versions of the approval rows


def js(r: Any) -> Any:
    """The JSON of an answer, or an empty dict when it has none."""
    try:
        return r.json()
    except ValueError:
        return {}


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


_DAY = [TODAY]  # the business day the eval has pinned


def today() -> date:
    return _DAY[0]


def pin(day: date | None) -> None:
    from p2p.formulas.calendar import pin_today

    _DAY[0] = day or TODAY
    pin_today(day)


@contextmanager
def pinned(day: date) -> Iterator[None]:
    pin(day)
    try:
        yield
    finally:
        pin(TODAY)


class Apex:
    """A demo company with its people. People are named by their code in `master/user.csv` (U01 ...) or by designation."""

    def __init__(self, prefix: str, client: Any, box: Any = None) -> None:
        from p2p.platform import demo, routing
        from sqlalchemy.orm import Session

        self.prefix, self.client, self.box = prefix, client, box
        self.folder = Path(tempfile.mkdtemp(prefix=f"{prefix}_apex_"))
        self.dataset = self.folder / "dataset"
        self.slug = env.slug(prefix)
        pin(TODAY)  # the reset publishes the company's Autopilot policy from the business day: an earlier eval's pin must not date it
        demo.reset_company(
            demo.company("apex"),
            self.dataset,
            credentials=self.folder / "credentials",
            slug=self.slug,
        )
        self.db = Session(routing.engine_for(self.slug))
        # These evals buy by quotation. With the old system's orders loaded the buying route also makes safe reorders
        # (direct orders, no quotation request), so the company starts with no loaded order history.
        with lib.owner_session(self.slug) as s:
            s.execute(text("delete from order_history"))
            s.commit()
        self.password = demo.DEV_PASSWORD
        self.passwords: dict[
            str, str
        ] = {}  # the logins the reset wrote ("email password # ..."), else the dev one
        creds = self.folder / "credentials"
        for line in (
            creds.read_text(encoding="utf-8").splitlines() if creds.is_file() else []
        ):
            found = re.match(r"^(\S+@\S+)\s+(\S+)\s+#", line)
            if found:
                self.passwords[found.group(1)] = found.group(2)
        self.people = {u["code"]: u for u in self.rows("master", "user")}
        self._headers: dict[str, dict[str, str]] = {}
        pin(TODAY)

    # ---- the company's own dataset files (the oracles read these) ----------------------------------------------
    def rows(self, folder: str, name: str) -> list[dict[str, str]]:
        return read_csv(self.dataset / folder / f"{name}.csv")

    def who(self, designation: str) -> str:
        """The code of the person with this designation (Operations, Buyer, Manager, Finance, Admin)."""
        found = [c for c, u in self.people.items() if u["designation"] == designation]
        assert found, (
            f"no {designation} in {sorted(u['designation'] for u in self.people.values())}"
        )
        return found[0]

    def name_of(self, code: str) -> str:
        return self.people[code]["name"]

    # ---- calls ---------------------------------------------------------------------------------------------------
    def headers(self, code: str) -> dict[str, str]:
        if code not in self._headers:
            email = self.people[code]["email"]
            r = self.client.post(
                "/api/auth/login",
                json={
                    "email": email,
                    "password": self.passwords.get(email, self.password),
                },
            )
            self._headers[code] = {
                "Authorization": "Bearer " + str(js(r).get("access_token", ""))
            }
        return self._headers[code]

    def call(
        self, code: str, method: str, path: str, body: Any = None, **kw: Any
    ) -> Any:
        self.db.rollback()
        r = self.client.request(
            method, path, json=body, headers=self.headers(code), **kw
        )
        if (
            r.status_code == 401
        ):  # the login's token ran out during a long run: sign in again once
            self._headers.pop(code, None)
            r = self.client.request(
                method, path, json=body, headers=self.headers(code), **kw
            )
        self.db.rollback()
        return r

    def get(self, code: str, path: str, **kw: Any) -> Any:
        return js(self.call(code, "GET", path, **kw))

    def q(self, sql: str, **p: Any) -> list[Any]:
        self.db.rollback()
        found = list(self.db.execute(text(sql), p).all())
        self.db.rollback()
        return found

    def qd(self, sql: str, **p: Any) -> list[dict[str, Any]]:
        self.db.rollback()
        found = [dict(r) for r in self.db.execute(text(sql), p).mappings()]
        self.db.rollback()
        return found

    def one(self, sql: str, **p: Any) -> Any:
        found = self.q(sql, **p)
        return found[0][0] if found else None

    def work(self, rounds: int = 80, now: Any = None) -> None:
        """Run the worker's due jobs (the evals have no worker process); `now` runs them as at that moment."""
        from p2p.platform import worker

        self.db.commit()
        for _ in range(rounds):
            if not (worker.run_once(now=now) if now is not None else worker.run_once()):
                break
        self.db.rollback()

    # ---- set-up the evals share ----------------------------------------------------------------------------------
    def autopilot_off(self) -> None:
        """Switch the company's Autopilot off (Administrator, a new policy version from the pinned day). The demo company's
        Autopilot stops a stock order at its budget check and parks it as a draft; the evals about invoices need orders
        that go out the ordinary way."""
        self.autopilot(False)

    def autopilot(self, on: bool) -> None:
        admin = self.who("Admin")
        policy = self.get(admin, "/api/setup/autopilot")["policy"]
        keep = (
            "trial_mode", "autopilot_limit", "daily_cap_count", "daily_cap_value", "undo_minutes", "price_check_pct",
            "duplicate_window_days", "mrp_mode", "request_mode", "po_mode", "receipt_mode", "invoice_mode", "person_actions",
        )  # fmt: skip
        body = {k: policy[k] for k in keep}
        body.update(enabled=on, reason="eval: set by the test",
                    expected_revision=policy["revision"], effective_from=TODAY.isoformat())  # fmt: skip
        r = self.call(admin, "PUT", "/api/setup/autopilot", body)
        assert r.status_code == 200, (
            f"switching the Autopilot answered {r.status_code} {r.text[:200]}"
        )

    def reorder_request(self, item: str, qty: int) -> str:
        """An approved purchase request for about `qty` of an item, made the way a stock level makes it: the item is given
        a reorder plan (as the owner) and the buyer runs the stock-level check. Returns the request's number."""
        on_hand = self.one(
            "select coalesce(sum(on_hand), 0) from stock_level where item_code = :i",
            i=item,
        )
        with lib.owner_session(self.slug) as s:
            s.execute(
                text(
                    "update item_location set reorder_policy = 'minmax', reorder_point = :p, safety_stock = 0, "
                    "min_qty = :p, max_qty = :m where item_code = :i"
                ),
                {"p": on_hand + 1, "m": on_hand + qty, "i": item},
            )
            s.commit()
        before = {r[0] for r in self.q("select no from request")}
        r = self.call(
            self.who("Buyer"), "POST", "/api/replenishment/run", {"dry_run": False}
        )
        assert r.status_code == 200, (
            f"the stock-level run answered {r.status_code} {r.text[:200]}"
        )
        self.work()
        made = sorted(
            x[0]
            for x in self.q(
                "select distinct request_no from request_line where item_code = :i",
                i=item,
            )
            if x[0] not in before
        )  # the run may make requests for other items at their reorder point too
        assert made, f"the stock-level run made no request for {item}: {r.text[:300]}"
        with lib.owner_session(
            self.slug
        ) as s:  # the plan was only to make this one request
            s.execute(
                text(
                    "update item_location set reorder_policy = 'none' where item_code = :i"
                ),
                {"i": item},
            )
            s.commit()
        return str(made[0])

    def reorder_po(self, item: str, qty: int) -> str:
        """A sent purchase order for a contract item, bought the way a stock level buys it: the request of
        `reorder_request`, suppliers found by the buyer, the contract order sent (touchless). Returns the order's number."""
        request = self.reorder_request(item, qty)
        sourced = self.call(
            self.who("Buyer"), "POST", f"/api/requisitions/{request}/source", {}
        )
        self.work()
        orders = self.q(
            "select no from po where request_no = :r order by no", r=request
        )
        assert orders, (
            f"no purchase order for {request} ({item}): sourcing answered {sourced.status_code} {sourced.text[:300]}"
        )
        return str(orders[0][0])

    def po_line(self, po: str, line: int = 1) -> dict[str, Any]:
        return self.qd(
            "select * from po_line where po_no = :p and line_no = :l", p=po, l=line
        )[0]

    def invoice(
        self, po: str, qty: Any, price: Any, number: str, line: int = 1
    ) -> dict[str, Any]:
        """Finance enters a supplier invoice against an order line; returns the answer's JSON."""
        order = self.qd("select supplier_code from po where no = :p", p=po)[0]
        supplier = {r["code"]: r for r in self.rows("master", "supplier")}[
            order["supplier_code"]
        ]
        buyer_gstin = self.rows("master", "gst_registration")[0]["gstin"]
        body: dict[str, Any] = {
            "supplier_code": order["supplier_code"], "number": number, "date": today().isoformat(),
            "supplier_gstin": supplier["gstin"], "buyer_gstin": buyer_gstin,
            "lines": [{"po_no": po, "po_line_no": line, "qty": str(qty), "unit_price": str(price)}],
        }  # fmt: skip
        if supplier.get("e_invoice_applicable") == "true":
            body["irn"] = "A" * 64
        r = self.call(self.who("Finance"), "POST", "/api/invoices", body)
        assert r.status_code == 200, (
            f"entering invoice {number} answered {r.status_code} {r.text[:300]}"
        )
        return js(r)

    def receive(self, po: str, qty: Any, line: int = 1, by: str | None = None) -> Any:
        body = {
            "challan": f"DC-{po[-5:]}",
            "vehicle": "MH12AB1234",
            "lines": [{"line_no": line, "qty_received": str(qty)}],
        }
        return self.call(
            by or self.who("Operations"),
            "POST",
            f"/api/purchase-orders/{po}/receive",
            body,
        )

    # ---- the supplier's side: the link in the order mail (a code mailed to the supplier, then the answer) -------------
    def order_token(self, po: str) -> str:
        """The respond link's token in the order's mail (the newest mail about the order that carries one)."""
        for m in reversed(self.box.sent):
            if po in str(m.get("subject") or "") and "/supplier/" in str(
                m.get("body") or ""
            ):
                found = re.search(r"/supplier/([^\s<>\"'/]+)", str(m["body"]))
                if found:
                    return found.group(1).rstrip(".,)")
        raise AssertionError(f"no respond link was mailed for {po}")

    def supplier_post(self, token: str, data: dict[str, str]) -> Any:
        """An answer as the supplier gives it from its link: Email me a code (read from the mail the supplier gets), then
        the answer with the code; an acceptance also carries the payment terms the page shows. A dispatch needs no code."""
        from html import unescape

        self.db.rollback()
        fields: dict[str, str] = {}
        if data.get("action") != "dispatch":
            before = len(self.box.sent)
            shown = self.client.post(f"/supplier/{token}/code")
            found = [
                m
                for m in self.box.sent[before:]
                if re.search(r"one-time code is (\d{6})", str(m.get("body")))
            ]
            if (
                not found
            ):  # a code was asked for a moment ago: the one in the mail still stands
                found = [
                    m
                    for m in self.box.sent
                    if re.search(r"one-time code is (\d{6})", str(m.get("body")))
                ]
            code = re.search(r"one-time code is (\d{6})", str(found[-1]["body"])).group(
                1
            )  # type: ignore[union-attr]
            fields["code"] = code
            if data.get("action") == "accept":
                fields.update(acceptor_name="Sales Desk", acceptor_designation="Sales")
                for name in ("payment_terms", "msme_agreement"):
                    hit = re.search(rf"name={name}_text value='([^']*)'", shown.text)
                    if hit:
                        fields.update({name: "on", f"{name}_text": unescape(hit[1])})
        r = self.client.post(f"/supplier/{token}", data={**fields, **data})
        self.work()
        return r

    def supplier_accept(self, po: str) -> Any:
        line = self.qd(
            "select line_no, need_by from po_line where po_no = :p order by line_no",
            p=po,
        )
        dates = {f"date_{x['line_no']}": str(x["need_by"]) for x in line}
        return self.supplier_post(
            self.order_token(po), {"action": "accept", "note": "eval", **dates}
        )

    def supplier_dispatch(self, po: str, qty: Any, shipped_on: date) -> Any:
        return self.supplier_post(
            self.order_token(po),
            {
                "action": "dispatch",
                "ship_1": str(qty),
                "shipped_on": shipped_on.isoformat(),
                "lr_no": "LR-E352",
            },
        )

    def supplier_email(self, po: str, body: str, reading: dict[str, Any]) -> None:
        """The supplier replies to the order's mail. The mail is stored by the mailbox's own intake and read by the worker
        with a scripted model that answers `reading` (no live model); the platform still checks the reading against the
        mail's text."""
        import uuid
        from datetime import UTC, datetime
        from email.message import EmailMessage
        from email.utils import format_datetime

        import aif
        from p2p.platform.emails import plus_address

        sent = [
            m
            for m in self.box.sent
            if po in str(m.get("subject") or "")
            and "/supplier/" in str(m.get("body") or "")
        ]
        order_mail = sent[-1]
        sender = str(order_mail["to"])
        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = str(order_mail.get("reply_to") or plus_address("po", po))
        msg["Subject"] = "Re: " + str(
            order_mail.get("subject") or f"Purchase order {po}"
        )
        msg["Date"] = format_datetime(datetime.now(UTC))
        msg["Message-ID"] = f"<eval-{uuid.uuid4().hex}@{sender.rpartition('@')[2]}>"
        mid = str(order_mail.get("message_id") or "")
        if mid and mid != "None":
            mid = mid if mid.startswith("<") else f"<{mid}>"
            msg["In-Reply-To"] = mid
            msg["References"] = mid
        msg.set_content(body)
        with aif.no_live_models(aif.Model(default=reading)):
            aif.ingest(self, msg.as_bytes())
            self.work()
            aif.run_jobs(self.slug, ["supplier_message"])
            self.work()

    # ---- quotations ------------------------------------------------------------------------------------------------
    def selection_by_total_cost(self) -> None:
        """The company compares quotes on landed cost (a new version of the selection rule from the pinned day, by the
        Administrator). The owner's award rule is worded in landed cost; the demo company's own method is a weighted score."""
        r = self.call(
            self.who("Admin"), "POST", "/api/setup/supplier-selection",
            {"effective_from": TODAY.isoformat(), "method": "total_cost",
             "weights": {"price": "40", "delivery": "30", "quality": "20", "payment_terms": "10"},
             "tie_break": ["delivery", "vendor_score"], "input_credit": True,
             "reason": "eval: the award rule is worded in landed cost"},
        )  # fmt: skip
        assert r.status_code == 200, (
            f"the selection rule answered {r.status_code} {r.text[:200]}"
        )

    def rfq_for(self, item: str, qty: int, suppliers: int = 3) -> str:
        """A quotation request that has gone out for about `qty` of a non-contract item: the buyer finds suppliers for the
        request the stock-level run made, adds suppliers up to `suppliers` (the approved ones for the category), and
        confirms the sending. Returns the RFQ's number."""
        buyer = self.who("Buyer")
        request = self.reorder_request(item, qty)
        sourced = self.call(buyer, "POST", f"/api/requisitions/{request}/source", {})
        rfqs = js(sourced).get("rfqs") or []
        assert rfqs, (
            f"no quotation request for {request} ({item}): {sourced.status_code} {sourced.text[:300]}"
        )
        rfq = str(rfqs[0])
        self.work()
        page = self.get(buyer, f"/api/rfqs/{rfq}")
        have = [x["code"] for x in page["suppliers"]]
        category = self.one("select category_code from item where code = :i", i=item)
        approved = sorted(
            r["supplier_code"]
            for r in self.rows("master", "supplier_category")
            if r["category_code"] == category
        )
        more = [c for c in approved if c not in have][: max(0, suppliers - len(have))]
        if more:
            r = self.call(
                buyer, "POST", f"/api/rfqs/{rfq}/invitees", {"suppliers": have + more}
            )
            assert r.status_code == 200, (
                f"adding suppliers to {rfq} answered {r.status_code} {r.text[:200]}"
            )
        for p in self.q(
            "select id, payload::text from proposal where action = 'rfq.send' and status = 'pending'"
        ):
            if rfq in p[1]:
                self.call(buyer, "POST", f"/api/admin/proposals/{p[0]}/approve", {})
        self.work()
        return rfq

    def invited(self, rfq: str) -> list[str]:
        return [
            x["code"]
            for x in self.get(self.who("Buyer"), f"/api/rfqs/{rfq}")["suppliers"]
        ]

    def quote(
        self,
        rfq: str,
        supplier: str,
        price: Any,
        qty: Any = None,
        days: int = 5,
        line: int = 1,
    ) -> Any:
        """The buyer enters a supplier's quote (a part of the quantity when `qty` is given)."""
        row: dict[str, Any] = {
            "rfq_line_no": line,
            "unit_price": str(price),
            "discount_pct": "0",
            "gst_rate": "18",
            "delivery_days": days,
        }
        if qty is not None:
            row["qty"] = str(qty)
        body = {
            "supplier_code": supplier,
            "valid_until": "2026-12-31",
            "freight": "0",
            "lines": [row],
        }
        return self.call(self.who("Buyer"), "POST", f"/api/rfqs/{rfq}/quotes", body)

    def compared(self, rfq: str, line: int = 1) -> dict[str, Any]:
        page = self.get(self.who("Buyer"), f"/api/rfqs/{rfq}")
        return next(x for x in page["comparison"]["lines"] if x["rfq_line_no"] == line)

    def recommended_parts(self, rfq: str, line: int = 1) -> dict[str, Decimal]:
        """Who the comparison recommends for a line and how much each: one supplier takes the whole quantity; a split names
        the parts. Empty when it recommends nobody."""
        ln = self.compared(rfq, line)
        named = list((ln.get("explanation") or {}).get("recommended") or [])
        if len(named) > 1 and ln.get("split"):
            return {
                x["supplier_code"]: Decimal(str(x["qty"])) for x in ln["split"]["parts"]
            }
        if ln.get("recommended"):
            return {str(ln["recommended"]): Decimal(str(ln["qty"]))}
        return {}

    def award(self, rfq: str, choices: dict[int, str], *, splits: dict[int, list[list[str]]] | None = None,
              reason: str | None = None, tell_others: bool | None = None) -> Any:  # fmt: skip
        body: dict[str, Any] = {"choices": {str(k): v for k, v in choices.items()}}
        if splits:
            body["splits"] = {str(k): v for k, v in splits.items()}
        if reason:
            body["reason"] = reason
        if tell_others is not None:
            body["tell_others"] = tell_others
        r = self.call(self.who("Buyer"), "POST", f"/api/rfqs/{rfq}/award", body)
        self.work()
        return r

    def awards(self, rfq: str) -> list[dict[str, Any]]:
        return self.qd(
            "select rfq_line_no, supplier_code, qty from award where rfq_no = :r order by rfq_line_no, supplier_code",
            r=rfq,
        )

    def contact_email(self, supplier: str) -> str:
        return next(
            c["email"]
            for c in self.rows("master", "supplier_contact")
            if c["supplier_code"] == supplier
        )

    def user_code(self, user_id: int) -> str | None:
        """The person (code in `master/user.csv`) behind a login id of this company."""
        from p2p.platform import tenants

        with tenants.control_engine().connect() as c:
            email = c.execute(
                text("select lower(email) from app_user where id = :i"),
                {"i": int(user_id)},
            ).scalar()
        return next(
            (code for code, u in self.people.items() if u["email"].lower() == email),
            None,
        )

    def open_tasks_for(self, ref: str) -> list[dict[str, Any]]:
        """Every task still open that names this record (in its title or its details), with the person it is given to."""
        rows = self.qd(
            "select id, kind, status, title, assignee from task where status in ('open', 'overdue') "
            "and (payload::text like :r or title like :r) order by id",
            r=f"%{ref}%",
        )
        return [
            {
                **r,
                "person": self.user_code(r["assignee"])
                if r["assignee"] is not None
                else None,
            }
            for r in rows
        ]

    def finance_counts(self) -> dict[str, int]:
        return {
            k: int(v)
            for k, v in self.get(
                self.who("Finance"), "/api/workspace/finance-menu-counts"
            ).items()
        }

    def invoice_row(self, no: str) -> dict[str, Any]:
        """The invoice as Finance's list shows it (the list of every invoice)."""
        rows = [
            r
            for r in self.get(self.who("Finance"), "/api/invoices")
            if r.get("id") == no
        ]
        return rows[0] if rows else {}

    def close(self) -> None:
        from p2p.platform import routing, tenants

        self.db.close()
        routing.engine_for(self.slug).dispose()
        tenants.drop_tenant(self.slug)


class Check:
    """Counts checks; a failed one becomes a finding on the outcome."""

    def __init__(self, out: Any) -> None:
        self.out, self.done = out, 0

    def __call__(self, ok: bool, message: str, severity: str = "high") -> bool:
        self.done += 1
        if not ok:
            self.out.find(severity, message)
        return bool(ok)


def paise(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(CENT)


def run_in_company(prefix: str, body: Any) -> Any:
    """Make a company, hand it to `body(co, out, check, client, box)`, and always drop it (and anything left under the
    prefix by an earlier run that stopped half way)."""
    from fastapi.testclient import TestClient
    from lib import Outcome
    from p2p.main import app
    from p2p.platform import mail

    env.forget_tenants(prefix)
    out = Outcome(True)
    saved = mail.send_email
    box = lib.capture_mail()
    co = None
    try:
        co = Apex(prefix, TestClient(app), box)
        body(co, out, Check(out), box)
    finally:
        mail.send_email = saved  # type: ignore[assignment]
        pin(TODAY)
        if co is not None:
            co.close()
        env.forget_tenants(prefix)
    return out
