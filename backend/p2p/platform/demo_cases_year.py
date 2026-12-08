"""Apex's year to date: what the plant bought since June, run through the real services before the review cases.

Seven four-weekly buying cycles of ordinary work (a quotation request or a contract order, the order approved, sent and
acknowledged, the goods received and the supplier's invoice matched), then the weekly payment runs, each settled by the
bank's own statement. Prices move from cycle to cycle the way a market does, so the savings of the year, the supplier
scores, the budgets and the reports have a year behind them. One requisition becomes two quotation requests and a
contract order; one quotation request is awarded to two suppliers.

Where the history ends (the last week) it hands over to the review cases: invoices due this week, a payment run waiting
for sign-off, a supplier's statement and bank lines nobody has matched yet.
"""

import csv
import io
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from p2p.formulas.orders import current_gst_rate
from p2p.invoices import runs
from p2p.platform import demo, notifications, reference
from p2p.platform.demo_cases import BUYER, FINANCE, LOCATION, MANAGER, OPERATIONS, _Run
from p2p.receiving import stock

WEEKS = (25, 21, 17, 13, 9)  # the first buying cycles, in weeks before today; the last two are dated by their invoices
SPREAD = "3"  # each rank of quotation above the winner asks this much more, in percent
CONTRACT = "c"


@dataclass(frozen=True)
class Line:
    """One item bought every cycle it has a price in (CONTRACT: on the rate contract; None: not that cycle). `suppliers`
    are the ones preferred, the first of them asked winning (`asked` names them for a cycle that differs); `bulk` is a
    cycle's own quantity. In the last two cycles `due` says when the invoice falls due, in days from the end of this week
    (a day of this week is never before tomorrow): the week's invoices to pay and next week's are what the review shows."""

    item: str
    why: str
    qty: int
    prices: tuple[str | None, ...]
    suppliers: tuple[str, ...] = ()
    cost_centre: str = "CC-PRD"
    lead: int = 5
    bulk: dict[int, int] = field(default_factory=dict)
    asked: dict[int, tuple[str, ...]] = field(default_factory=dict)
    due: dict[int, int] = field(default_factory=dict)


# The bearings supplier is a small firm the plant uses now and then: two lots in the year, so a quotation shows it as new.
# Prices drift a little each month and a bulk buy at a dip beats them: a saving is how far the price paid fell from the
# last price paid. The items that are small lines in the review cases (bearings, seals, capacitors, terminal boxes,
# spares) are bought in the first three cycles only, so a later small order is still quoted and not repeated.
PLAN = (
    Line(
        "RM-08",
        "Copper winding wire for the monoblock windings.",
        400,
        ("948", "940", "935", "928", "862", "862", None),
        ("SUP-005", "SUP-003"),
        bulk={4: 2000},
        due={5: -5},
    ),
    Line(
        "RM-12",
        "Pump casing castings for the 5 HP and 3 HP lines.",
        400,
        ("548", "541", "536", "530", "514", "522", None),
        ("SUP-001", "SUP-006"),
        bulk={4: 1200},
        due={5: -3},
    ),
    Line(
        "CA-01",
        "Power cable for the pump terminal leads.",
        1200,
        ("83.50", "82.00", "80.50", "79.00", "75.50", "76.80", None),
        ("SUP-003", "SUP-006"),
        bulk={4: 3600},
        due={5: -1},
    ),
    Line(
        "FA-01",
        "M8 fastener kits for the assembly line.",
        1000,
        ("47.00", "46.20", "45.40", "44.60", "44.00", "44.20", "44.60"),
        ("SUP-006", "SUP-003"),
        lead=4,
        due={5: -18, 6: 3},
    ),
    Line(
        "PK-01",
        "Export cartons for the month's dispatches.",
        900,
        ("45.50", "45.00", "44.50", "44.00", "43.60", "44.00", "44.30"),
        ("SUP-004",),
        lead=4,
        due={5: -20, 6: 4},
    ),
    Line(
        "RM-01",
        "Motor body castings from the rate contract.",
        150,
        (CONTRACT, CONTRACT, CONTRACT, CONTRACT, CONTRACT, CONTRACT, None),
        ("SUP-001",),
        due={5: -16},
    ),
    Line("RM-03", "Impellers from the rate contract.", 600, (CONTRACT, None, CONTRACT, None, CONTRACT, None, None)),
    Line(
        "RM-06",
        "Ball bearings for the assembly line.",
        1000,
        ("38.80", "37.60", "36.90", None, None, None, None),
        ("SUP-006", "SUP-001"),
        lead=7,
        asked={0: ("SUP-002",), 2: ("SUP-002",)},
    ),
    Line(
        "RM-07",
        "Mechanical seals for pump assembly.",
        500,
        ("97.00", "94.50", "92.40", None, None, None, None),
        ("SUP-003", "SUP-001"),
        lead=7,
    ),
    Line(
        "RM-09",
        "Run capacitors for the monoblock motors.",
        1200,
        ("87.00", "85.00", "83.20", None, None, None, None),
        ("SUP-003", "SUP-002"),
    ),
    Line(
        "RM-10",
        "Terminal boxes for the motor batch.",
        900,
        ("62.00", "60.20", "58.80", None, None, None, None),
        ("SUP-003", "SUP-002"),
    ),
    Line(
        "SP-02",
        "Lathe inserts for the tool room.",
        550,
        ("144.00", "140.00", "137.00", None, None, None, None),
        ("SUP-006", "SUP-002"),
        cost_centre="CC-MNT",
    ),
    Line(
        "SP-03",
        "Hydraulic oil for the machine shop.",
        420,
        ("184.00", "180.00", "176.00", None, None, None, None),
        ("SUP-006", "SUP-002"),
        cost_centre="CC-MNT",
    ),
)

# Working days each supplier's deliveries come after the date it promised, in turn: the foundry and the electrical
# supplier nearly always on time, the bearings supplier half the time, the others in between (the yaml's `history.suppliers`).
LATE = {
    "SUP-001": (0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2),
    "SUP-002": (0, 4, 0, 6, 3, 0, 5, 0, 0, 7),
    "SUP-003": (0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0),
    "SUP-004": (0, 0, 0, 2, 0, 0, 0, 0, 0, 1),
    "SUP-005": (0, 0, 0, 0, 2, 0, 0, 0, 0, 0),
    "SUP-006": (0, 3, 0, 0, 2, 0, 0, 0, 0, 0),
}
REJECTED = {("SUP-002", "RM-06"): 3, ("SUP-002", "RM-07"): 4}  # percent of a lot, on every third delivery from them


class Year:
    def __init__(self, run: _Run) -> None:
        self.run = run
        self.calendar = reference.calendar_for_location(run.db, LOCATION)
        self.delivered: dict[str, int] = {}
        self.first_notice = int(run.q("select coalesce(max(id), 0) from notification")[0][0])

    # ---- days -----------------------------------------------------------------------------------------------

    def day(self, weeks: int, stagger: int = 0) -> date:
        base = self.calendar.on_or_before(self.run.today - timedelta(weeks=weeks))
        return self.calendar.add_working_days(base, stagger)

    def after(self, day: date, working_days: int) -> date:
        return self.calendar.add_working_days(day, working_days)

    def before(self, day: date, working_days: int) -> date:
        for _ in range(working_days):
            day -= timedelta(days=1)
            while not self.calendar.is_working_day(day):
                day -= timedelta(days=1)
        return day

    def due_day(self, offset: int) -> date:
        """The day an invoice falls due: `offset` days from Sunday, the end of the week; a day of this week not before tomorrow."""
        today = self.run.today
        day = today + timedelta(days=6 - today.weekday() + offset)
        return max(day, today + timedelta(days=1)) if -7 < offset <= 0 else day

    def terms_days(self, supplier: str) -> int:
        return int(
            self.run.q(
                "select t.days from supplier s join payment_terms t on t.code = s.payment_terms_code where s.code = :c",
                c=supplier,
            )[0][0]
        )

    # ---- goods and invoices ---------------------------------------------------------------------------------

    def deliver(self, po: str, promised: date, *, invoice_on: date | None = None) -> None:
        """The goods come on the day the supplier's record says (the day before the invoice, when its date is fixed),
        production uses them, and the invoice follows the day after."""
        run = self.run
        supplier = str(run.q("select supplier_code from po where no = :n", n=po)[0][0])
        turn = self.delivered.get(supplier, 0)
        self.delivered[supplier] = turn + 1
        item = str(run.q("select item_code from po_line where po_no = :n order by line_no limit 1", n=po)[0][0])
        percent = REJECTED.get((supplier, item), 0) if turn % 3 == 2 and invoice_on is None else 0
        qty = int(run.q("select qty from po_line where po_no = :n order by line_no limit 1", n=po)[0][0])
        rejected = qty * percent // 100
        came = (
            self.before(invoice_on, 1)
            if invoice_on
            else self.after(promised, LATE[supplier][turn % len(LATE[supplier])])
        )
        with run.on(came):
            run.receive(po, rejected=rejected)
        with run.on(min(self.after(came, 3), run.today)):
            self.issue_to_production(po)
        with run.on(invoice_on or self.after(came, 1)):
            done = run.invoice(po, qty=Decimal(qty - rejected))
            if done["status"] != "approved":
                raise demo.DemoError(f"the invoice of {po} should match, it is {done['status']}: {done['reasons']}")
            run.stamp("invoice", done["invoice"], received_at=14)

    def issue_to_production(self, po: str) -> None:
        """What was received is used up by the lines: the shelf stays where the demo's own stock puts it."""
        run = self.run
        for item, accepted in run.q(
            "select l.item_code, sum(g.qty_accepted) from gr_line g join po_line l "
            "on l.po_no = g.po_no and l.line_no = g.po_line_no where g.po_no = :n group by 1 order by 1",
            n=po,
        ):
            run.at(15)
            stock.post_issue(
                run.db, run.login(OPERATIONS), str(item), LOCATION, Decimal(accepted),
                reference=f"Issued to the production lines ({po})", today=run.today,
            )  # fmt: skip

    # ---- the cycles -----------------------------------------------------------------------------------------

    def purchase(self, line: Line, cycle: int, stagger: int) -> None:
        run = self.run
        price = line.prices[cycle]
        qty = line.bulk.get(cycle, line.qty)
        invoice_on = None
        if (due := line.due.get(cycle)) is None:
            day = self.day(WEEKS[cycle], stagger)
            promised = self.after(day, line.lead)
        else:
            invoice_on = self.due_day(due) - timedelta(days=self.terms_days(line.suppliers[0]))
            promised = self.before(invoice_on, 1)
            day = self.before(promised, line.lead)
        why = line.why + (" Bought for the quarter, at a low price." if cycle in line.bulk else "")
        quote = None if price == CONTRACT else (line.asked.get(cycle, line.suppliers), str(price))
        with run.on(day):
            po = run.buy(
                line.item, qty, promised, why, requester=BUYER, cost_centre=line.cost_centre, quote=quote,
                lead=line.lead, spread=SPREAD,
            )  # fmt: skip
            run.acknowledge(po, promised_on=promised)
        self.deliver(po, promised, invoice_on=invoice_on)

    def cycles(self) -> None:
        for cycle in range(len(PLAN[0].prices)):
            for stagger, line in enumerate(row for row in PLAN if row.prices[cycle] is not None):
                self.purchase(line, cycle, stagger % 4)

    # ---- one requisition, two quotation requests and a contract order ---------------------------------------

    def gst(self, item: str) -> int:
        before, after, change = self.run.q(
            "select gst_rate_before, gst_rate_after, gst_rate_change_date from item where code = :i", i=item
        )[0]
        rate = current_gst_rate(Decimal(before), Decimal(after), change, self.run.today)
        if rate is None:
            raise demo.DemoError(f"{item} has no GST rate on {self.run.today}")
        return int(rate)

    def rfq_lines(self, rfq: str) -> dict[str, int]:
        found = self.run.q("select item_code, line_no from rfq_line where rfq_no = :r", r=rfq)
        return {str(item): int(n) for item, n in found}

    def award(self, rfq: str, body: dict[str, object]) -> None:
        run = self.run
        run.stamp("rfq", rfq, created_at=11, confirmed_at=11, sent_at=11)
        run.at(12)
        done = run.call(BUYER, "POST", f"/api/rfqs/{rfq}/award", body)
        if proposal := done.get("proposal_id"):  # an award with fewer quotes than the route wants waits for the Manager
            run.call(MANAGER, "POST", f"/api/admin/proposals/{proposal}/approve", {})
        elif not done["complete"]:
            raise demo.DemoError(f"{rfq} should be awarded in full: {done}")
        run.stamp("award", rfq, at=12)

    def story(self) -> None:
        """Shafts on the rate contract, copper and cable in one quotation request (the copper shared between two
        suppliers) and lathe inserts and oil in another: Maintenance's lines are quoted apart from production's."""
        run = self.run
        day = self.day(
            10
        )  # a month and a half back: its slow-paid copper invoice (45 days) was paid last week or before
        need = self.after(day, 6)
        wanted = [("RM-05", 500), ("RM-08", 600), ("CA-01", 1200), ("SP-02", 400), ("SP-03", 300)]
        with run.on(day):
            no = run.request_lines(
                wanted, need,
                "Shafts, copper and cable for the 1 HP lot, with the tool room's inserts and oil, asked for together.",
                requester=BUYER, cost_centre={"SP-02": "CC-MNT", "SP-03": "CC-MNT"},
            )  # fmt: skip
            run.approve_request(no)
            run.stamp("request", no, created_at=9, submitted_at=9, decided_at=10)
            run.at(11)
            run.source(no)
            asked = run.q("select no, proposal_id from rfq where request_no = :r order by no", r=no)
            if len(asked) != 2:
                raise demo.DemoError(f"{no} should make two quotation requests, made {len(asked)}")
            for rfq, proposal in asked:
                run.send_rfq(str(rfq), proposal)
            raw = next(str(r) for r, _ in asked if "RM-08" in self.rfq_lines(str(r)))
            mro = next(str(r) for r, _ in asked if "SP-02" in self.rfq_lines(str(r)))
            self.quote_raw(raw)
            self.quote_maintenance(mro)
            run.make_orders(no)
            orders = run.orders_of(no)
            if len(orders) != 4:
                raise demo.DemoError(
                    f"{no} should make four orders (contract, two suppliers of copper, spares): {orders}"
                )
            for po in orders:
                run.approve_order(po)
                run.send_order(po)
                run.stamp_order(po)
        for po in orders:
            self.deliver(po, need)
        run.out.cases["Requisition with two quotation requests and a contract order"] = no
        run.out.cases["Copper line shared between two suppliers"] = raw

    def quote_raw(self, rfq: str) -> None:
        run = self.run
        lines = self.rfq_lines(rfq)
        copper, cable = lines["RM-08"], lines["CA-01"]
        invited = run.invited(rfq)
        cheap = next(s for s in ("SUP-005", "SUP-003") if s in invited)
        second = next(s for s in ("SUP-003", "SUP-001", "SUP-006") if s in invited and s != cheap)
        gst = self.gst("RM-08")
        run.quote(rfq, cheap, {copper: "859.00", cable: "79.80"}, gst, delivery_days=6, max_qty={copper: 400})
        run.quote(rfq, second, {copper: "866.00", cable: "78.10"}, gst, delivery_days=6)
        for other in (s for s in invited if s not in (cheap, second)):
            run.quote(rfq, other, {copper: "889.00", cable: "81.50"}, gst, delivery_days=7)
        self.award(rfq, {
            "choices": {str(cable): second},
            "splits": {str(copper): [[cheap, "400"], [second, "200"]]},
            "reason_code": "cannot_supply_full",
            "reason": f"{cheap} can supply 400 kg of the 600; {second} takes the other 200 kg and the cable.",
        })  # fmt: skip

    def quote_maintenance(self, rfq: str) -> None:
        run = self.run
        lines = self.rfq_lines(rfq)
        inserts, oil = lines["SP-02"], lines["SP-03"]
        gst = self.gst("SP-02")
        invited = run.invited(rfq)
        for rank, supplier in enumerate(sorted(invited, key=lambda s: s != "SUP-006")):
            factor = Decimal(1) + Decimal("0.035") * rank
            prices = {inserts: Decimal("138.00") * factor, oil: Decimal("172.00") * factor}
            run.quote(
                rfq, supplier, {n: str(p.quantize(Decimal("0.01"))) for n, p in prices.items()}, gst, delivery_days=5
            )
        winner = next(s for s in ("SUP-006", *invited) if s in invited)
        self.award(rfq, {
            "choices": {str(inserts): winner, str(oil): winner},
            "reason": f"{winner} is the cheapest on both lines.",
        })  # fmt: skip

    # ---- the weekly payment runs ----------------------------------------------------------------------------

    def run_days(self) -> list[date]:
        """Every Thursday from a month after the first order to a week ago: the invoices of this week and later are still
        to pay (a run takes what falls due in the six days after it)."""
        day = self.day(WEEKS[0]) + timedelta(weeks=5)
        day += timedelta(days=(3 - day.weekday()) % 7)
        found = []
        while day <= self.run.today - timedelta(days=7):
            found.append(self.calendar.on_or_before(day))
            day += timedelta(weeks=1)
        return found

    def payments(self) -> None:
        for day in dict.fromkeys(self.run_days()):
            self.pay(day)

    def pay(self, day: date) -> None:
        """The weekly job proposes the run, Finance reviews and signs it with the emailed code, and the bank's statement
        of the next working day settles each payment."""
        run = self.run
        with run.on(day):
            run.db.rollback()
            try:
                made = runs.propose_run(
                    run.db, day, None, window_days=6, include_advances=False, tenant=run.slug, automatic_on=day
                )
            except runs.NothingDue:
                run.db.rollback()
                return
            if not made:
                return
            no = str(made["run"])
            run.call(FINANCE, "POST", f"/api/payment-runs/{no}/submit")
            run.call(FINANCE, "POST", f"/api/payment-runs/{no}/code")
            run.call(FINANCE, "POST", f"/api/payment-runs/{no}/approve", {"code": run.mailed_code("payment_run")})
            run.call(FINANCE, "POST", f"/api/payment-runs/{no}/file")
        paid = [
            (str(p), str(amount), str(name))
            for p, amount, name in run.q(
                "select p.no, p.amount, s.legal_name from payment p join supplier s on s.code = p.supplier_code "
                "where p.run_no = :r order by p.no",
                r=no,
            )
        ]
        on = self.after(day, 1)
        lines = [
            [f"{on:%d-%m-%Y}", f"HDFCN{on:%y%m%d}{n:04d}", f"NEFT {pay} {name.upper()[:26]}", amount, ""]
            for n, (pay, amount, name) in enumerate(paid, 1)
        ]
        self.statement(on, lines, expect_settled=len(paid))

    def statement(self, on: date, lines: list[list[str]], *, expect_settled: int | None = None) -> dict[str, object]:
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["date", "utr", "narration", "debit", "credit"])
        writer.writerows(lines)
        with self.run.on(on):
            done = self.run.call(FINANCE, "POST", "/api/payment-runs/statement", {"csv": out.getvalue()})
        if expect_settled is not None and len(done["settled"]) != expect_settled:
            raise demo.DemoError(
                f"the bank statement of {on} settled {len(done['settled'])} of {expect_settled}: {done}"
            )
        return dict(done)

    # ---- the hand-over to the review cases ------------------------------------------------------------------

    def proposed_run(self) -> None:
        """Finance proposes next Thursday's run with what falls due next week; it waits for sign-off."""
        run = self.run
        today = run.today
        thursday = self.calendar.on_or_before(today + timedelta(days=(3 - today.weekday()) % 7 + 7))
        due = [
            str(no)
            for (no,) in run.q(
                "select no from invoice where status = 'approved' and in_run is null and type = 'invoice' "
                "and due_date > :a and due_date <= :b order by due_date, no limit 3",
                a=today + timedelta(days=6 - today.weekday()),
                b=today + timedelta(days=14),
            )
        ]
        if not due:
            raise demo.DemoError("no invoice falls due next week, so Finance has no run to propose")
        made = run.call(FINANCE, "POST", "/api/payment-runs", {"run_date": thursday.isoformat(), "invoices": due})
        run.out.cases["Payment run waiting for sign-off"] = str(made["run"])

    def supplier_statement(self, supplier: str) -> None:
        """The electrical supplier's statement of account for the days since the company went live (nothing earlier is on
        its books): its invoices of today agree with ours but for one of theirs we have not received."""
        run = self.run
        today = run.today
        rows = [
            [f"{d:%d-%m-%Y}", "invoice", str(no), str(total), ""]
            for d, no, total in run.q(
                "select invoice_date, supplier_invoice_no, total from invoice where supplier_code = :s "
                "and type = 'invoice' and status <> 'cancelled' and invoice_date >= :d order by invoice_date, no",
                s=supplier, d=today,
            )
        ]  # fmt: skip
        if not rows:
            raise demo.DemoError(f"{supplier} has no invoice of today for a statement")
        rows.append([f"{today:%d-%m-%Y}", "invoice", "SW/2627/1198", "18408.00", ""])  # theirs only: not yet received
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["date", "type", "document_no", "amount", "reference"])
        writer.writerows(rows)
        with run.on(today):
            run.upload(
                FINANCE,
                f"/api/reconciliation/vendor-statements?supplier={supplier}&period_from={today}&period_to={today}",
                f"{supplier}-statement.csv", "text/csv", out.getvalue().encode(),
            )  # fmt: skip
        run.out.cases["Supplier statement with a difference"] = supplier

    def bank_lines(self) -> None:
        """Two lines on yesterday's bank statement that no payment of ours explains: bank charges and a customer's
        receipt. Finance matches or sets them aside."""
        yesterday = self.calendar.on_or_before(self.run.today - timedelta(days=1))
        self.statement(
            yesterday,
            [
                [f"{yesterday:%d-%m-%Y}", f"HDFCN{yesterday:%y%m%d}9001", "BANK CHARGES NEFT RTGS NOV 2026", "590.00", ""],
                [f"{yesterday:%d-%m-%Y}", f"HDFCN{yesterday:%y%m%d}9002", "NEFT CR SAHYADRI PUMP DISTRIBUTORS", "", "452000.00"],
            ],
        )  # fmt: skip

    def waiting_for_quotes(self) -> None:
        """A quotation request that went out this morning: nobody has answered yet."""
        run = self.run
        no = run.request(
            "RM-07", 400, date.fromisoformat(run.day(18)), "Mechanical seals for the January pumps.", requester=BUYER
        )
        run.approve_request(no)
        run.stamp("request", no, created_at=9, submitted_at=9, decided_at=10)
        rfq, _, _ = run.open_rfq(no, "RM-07")
        run.out.cases["Quotation request waiting for the suppliers' quotes"] = rfq

    def hand_over(self) -> None:
        self.proposed_run()
        self.supplier_statement("SUP-003")
        self.bank_lines()
        self.waiting_for_quotes()

    def read_the_notices(self) -> None:
        """The notices the year's decisions, deliveries and payments sent were read as they came: the bell starts with
        what the review cases send."""
        run = self.run
        for notice, person in run.q(
            "select id, user_id from notification where id > :f and user_id is not null and read_at is null",
            f=self.first_notice,
        ):
            notifications.mark_read(run.db, int(person), int(notice))


def populate(run: _Run) -> Year:
    """The year before the review cases: the cycles, the one requisition with two quotation requests, the payments."""
    year = Year(run)
    year.cycles()
    year.story()
    year.payments()
    year.read_the_notices()
    return year
