"""The Buyer's situations on the newer screens, added to the Apex review company (run by `demo_cases.populate`).

Each case is made the way people make it, through the real API or service under the role logins:

- a supplier with five deliveries in the year beside suppliers with fewer (the "new supplier" mark in a comparison);
- an RFQ awarded to a supplier the rule did not recommend, with its reason code (the line under the RFQ title);
- an RFQ where the cheapest quote fails a must-have (it delivers after the due date) and the Buyer awards it anyway: the
  award waits for the Manager;
- one requisition with three lines: a contract line (its own order), and two RFQ lines, one of them shared between two
  suppliers (the Sourcing tab of the requisition);
- two approved requisitions for the same item, not sourced: the Buyer's dashboard offers to combine them into one RFQ
  (mechanical seals, no contract) and into one order (the 0.5 HP castings, on the rate contract);
- the multi-line requisitions of a plant: four spares for a pump overhaul on three buying routes, not yet sourced; the
  short components of one job on one requisition (made by the system, so approved at once); two consumables in one
  quotation request with the replies in;
- an RFQ with a quote the Buyer typed (price linked to copper, packing, insurance and a one-off charge) and a quote read
  from a supplier's email that waits for the Buyer to confirm;
- an order the supplier asked a price change on, with the email thread of that order (our follow-up, the reply);
- how the approval rule treats who made a request: an ERP purchase requisition and a store-check shortfall (the system's
  own) approve themselves, a typed request above Rs 50,000 waits for the Manager.
"""

from datetime import date, timedelta
from decimal import Decimal
from email.message import EmailMessage

from p2p.ai_steps.adapters import Messages, RawResponse
from p2p.ai_steps.gateway import Gateway
from p2p.ai_steps.quote_reading import QuoteReading, ReadLine
from p2p.formulas.calendar import business_now
from p2p.orders import confirmation, quotes
from p2p.platform import demo, emails
from p2p.platform.demo_cases import BUYER, LOCATION, MANAGER, OPERATIONS, _Run, _working_before
from p2p.platform.mailbox import parse_rfc822
from p2p.sourcing import replies

FOUNDRY = "SUP-001"  # the rate-contract supplier: the one with a long delivery history in the demo
COPPER_MILL = "SUP-005"  # Pune Copper: its price follows the price of copper


class _RecordedReading:
    """Stands in for the model on the one supplier email of the demo: it hands back the reading a person would make of
    that email, so the case needs no key and is the same every time. The reading still goes through the evidence check
    against the email's own words."""

    def __init__(self, answer: str) -> None:
        self.answer = answer

    def chat(
        self, model: str, messages: Messages, *, temperature: float, max_tokens: int, json_output: bool
    ) -> RawResponse:
        return RawResponse(self.answer, 100, 20, "stop")


def _history(run: _Run) -> None:
    """Four more receipts from the foundry, on time over the last weeks: with the one it already has, its comparison
    counts five deliveries and no longer calls it new."""
    for back, (item, qty) in zip(
        (22, 17, 12, 7), (("RM-01", 20), ("RM-02", 30), ("RM-03", 50), ("RM-05", 40)), strict=True
    ):
        day = _working_before(run, back)
        with run.on(day - timedelta(days=10)):
            po = run.buy(item, qty, day, "Restock from the rate contract.", requester=BUYER)
            run.acknowledge(po, promised_on=day)
        with run.on(day):
            run.receive(po, qty)


def _asked(run: _Run, rfq: str, supplier: str) -> None:
    if supplier not in run.invited(rfq):
        raise demo.DemoError(f"{supplier} was not invited to {rfq}")


def _recommended(run: _Run, rfq: str, line: int = 1) -> str:
    comparison = quotes.comparison(run.db, rfq, run.today)
    found = next(row.recommended for row in comparison.lines if row.rfq_line_no == line)
    if found is None:
        raise demo.DemoError(f"{rfq} line {line} has no recommended supplier")
    return str(found)


def _open_request(
    run: _Run, wanted: list[tuple[str, int]], need_in: int, story: str, *, cost_centre: str = "CC-PRD"
) -> str:
    no = run.request_lines(wanted, date.fromisoformat(run.day(need_in)), story, cost_centre=cost_centre)
    run.approve_request(no)
    run.stamp("request", no, created_at=9, submitted_at=9, decided_at=10)
    return no


def _award(run: _Run, rfq: str, body: dict[str, object], *, expect: int = 200) -> dict[str, object]:
    run.at(12)
    done = dict(run.call(BUYER, "POST", f"/api/rfqs/{rfq}/award", body, expect=expect))
    run.stamp("rfq", rfq, created_at=11, confirmed_at=11, sent_at=11)
    if done.get("awarded"):
        run.stamp("award", rfq, at=12)
    return done


def _order(run: _Run, request: str) -> list[str]:
    """The orders the request's awards and contract lines make, approved, sent and acknowledged."""
    run.make_orders(request)
    orders = run.orders_of(request)
    for po in orders:
        run.approve_order(po)
        run.send_order(po)
        run.stamp_order(po)
    return orders


def _awarded_against_the_recommendation(run: _Run) -> None:
    """The Buyer needs the seals sooner than the recommended supplier can deliver and awards a dearer, quicker one."""
    no = _open_request(run, [("RM-07", 80)], 16, "Mechanical seals for the January build. Needed before the 15th.")
    rfq, invited, gst = run.open_rfq(no, "RM-07")
    _asked(run, rfq, FOUNDRY)
    quick, slow = [s for s in invited if s != FOUNDRY][:2]
    run.quote(rfq, FOUNDRY, {1: "90.00"}, gst, delivery_days=14)  # cheapest, with the longest record: recommended
    run.quote(rfq, quick, {1: "93.00"}, gst, delivery_days=3)  # 3.3% dearer: inside the Buyer's limit (5%)
    run.quote(rfq, slow, {1: "94.00"}, gst, delivery_days=8)
    if _recommended(run, rfq) != FOUNDRY:
        raise demo.DemoError(f"{rfq} should recommend {FOUNDRY}")
    done = _award(
        run, rfq,
        {"choices": {"1": quick}, "reason_code": "earlier_delivery", "reason": "The January build starts on the 15th."},
    )  # fmt: skip
    if done["overridden"] != [1] or not done["complete"]:
        raise demo.DemoError(f"{rfq} should be awarded against the recommendation: {done}")
    _order(run, no)
    run.out.cases["RFQ awarded to a supplier other than the recommended one"] = rfq


def _award_waiting_for_the_manager(run: _Run) -> None:
    """The cheapest bearing quote delivers after the due date, more than the Buyer's seven days late, and stock covers
    the wait: the Buyer awards it with a reason and Operations decides (owner, 12 Dec), not the Manager."""
    no = _open_request(run, [("RM-06", 120)], 14, "Bearings for the assembly line. Stock covers the first weeks.")
    rfq, invited, gst = run.open_rfq(no, "RM-06")
    late, second = invited[:2]  # only the suppliers with a price for the bearing are asked (two in Apex)
    run.quote(rfq, late, {1: "33.00"}, gst, delivery_days=30)
    run.quote(rfq, second, {1: "36.50"}, gst, delivery_days=6)
    done = _award(
        run, rfq,
        {"choices": {"1": late}, "reason_code": "commercial_terms", "reason": "The saving pays for the later delivery."},
    )  # fmt: skip
    if done.get("status") != "waiting" or not done.get("proposal_id"):
        raise demo.DemoError(f"{rfq} should wait for Operations: {done}")
    run.out.cases["RFQ award waiting for Operations (a late quote, stock covers the wait)"] = rfq


def _split_requisition(run: _Run) -> None:
    """One requisition, three lines: a casting on the rate contract, and a capacitor and a terminal box by RFQ, with the
    capacitors shared between two suppliers because the cheapest cannot supply all."""
    no = _open_request(
        run, [("RM-01", 60), ("RM-09", 100), ("RM-10", 120)], 18,
        "Parts for the 1 HP motor lot: a casting on the contract, capacitors and terminal boxes by quotation.",
    )  # fmt: skip
    rfq, invited, gst = run.open_rfq(no, "RM-09")
    cheap, second, third = invited[:3]
    run.quote(rfq, cheap, {1: "82.00", 2: "57.00"}, gst, delivery_days=7, max_qty={1: 60})
    run.quote(rfq, second, {1: "85.00", 2: "58.50"}, gst, delivery_days=7)
    run.quote(rfq, third, {1: "88.00", 2: "59.00"}, gst, delivery_days=9)
    done = _award(
        run, rfq,
        {
            "choices": {"2": cheap},
            "splits": {"1": [[cheap, "60"], [second, "40"]]},
            "reason_code": "cannot_supply_full",
            "reason": f"{cheap} can supply 60 of the 100 capacitors; {second} takes the other 40.",
        },
    )  # fmt: skip
    if not done["complete"]:
        raise demo.DemoError(f"{rfq} should be awarded in full: {done}")
    orders = _order(run, no)
    if len(orders) != 3:  # the contract order, the order of each supplier of the capacitors
        raise demo.DemoError(f"{no} should make three orders, made {orders}")
    run.out.cases["Requisition split between an RFQ and a contract order"] = no
    run.out.cases["Capacitor line shared between two suppliers"] = rfq


def _overhaul_spares(run: _Run) -> None:
    """The maintenance team's spares for a pump overhaul, approved and not yet sourced: one requisition, four lines on
    three routes (the shafts are on the rate contract, the paint has one qualified supplier, the rest go to quotation)."""
    no = _open_request(
        run, [("RM-05", 10), ("RM-06", 60), ("SP-01", 12), ("RM-11", 20)], 12,
        "Spares for the line 2 pump overhaul: shafts, bearings, V-belts and the repaint.", cost_centre="CC-MNT",
    )  # fmt: skip
    run.out.cases["Maintenance requisition with four spares on three routes"] = no


def _combine_requisitions(run: _Run) -> None:
    """Two approved requisitions for the same item that nobody has sourced yet, twice: seals bought by quotation (each
    line is over the value a direct reorder allows) and castings on the rate contract. The Buyer's Combine cards."""
    seals = [
        _open_request(run, [("RM-07", qty)], need, story, cost_centre=centre)
        for qty, need, story, centre in (
            (300, 14, "Mechanical seals for the 1 HP lot.", "CC-PRD"),
            (280, 16, "Mechanical seals for the pump overhaul stock.", "CC-MNT"),
        )
    ]
    castings = [
        _open_request(run, [("RM-02", qty)], need, story, cost_centre=centre)
        for qty, need, story, centre in (
            (20, 13, "0.5 HP motor body castings for the December lot.", "CC-PRD"),
            (15, 15, "0.5 HP motor body castings for the spares kits.", "CC-MNT"),
        )
    ]
    run.out.cases["Two requisitions for the same quoted item, not sourced"] = ", ".join(seals)
    run.out.cases["Two requisitions for the same contract item, not sourced"] = ", ".join(castings)


def _expect_approved_by_the_system(run: _Run, no: str) -> None:
    """A requisition the system made (a store check's shortfall) is approved when it is made, at any value."""
    status = run.q("select status from request where no = :n", n=no)[0][0]
    if status != "approved" or run.waiting_on(no) is not None:
        raise demo.DemoError(f"{no} was made by the system and needs no approval, it is {status}")


def _job_shortfall(run: _Run) -> None:
    """Everything the 3 HP pump lot is short of, asked for in one material request: the store check leaves one purchase
    requisition with a line for each short component; the system made it, so it needs no approval."""
    no = run.stocked_request(
        [("RM-12", 80), ("CA-01", 150), ("FA-01", 200), ("RM-10", 120)],
        "Short components for the 3 HP pump lot: casings, cable, fastener kits and terminal boxes.",
        gap=1,
        # the order of the 1 HP motor lot brings 120 terminal boxes that no material request claims: the store check
        # counts them (as MRP does), so the lot asks for that much more to be left 120 short
        on_order={"RM-10": 120},
    )
    _expect_approved_by_the_system(run, no)
    run.out.cases["Production shortfall requisition with four short components"] = no


def _consumables_quotes(run: _Run) -> None:
    """Two shop consumables in one quotation request: the suppliers have replied and the Buyer compares both lines."""
    with run.on(_working_before(run, 6)):  # the enquiry went out last week: its reply date is already past
        no = _open_request(
            run, [("SP-02", 40), ("SP-03", 60)], 21,
            "Lathe inserts and hydraulic oil for the tool room. Both asked together.", cost_centre="CC-MNT",
        )  # fmt: skip
        rfq, invited, gst = run.open_rfq(no, "SP-02")
        for index, supplier in enumerate(invited, 1):
            run.quote(rfq, supplier, {1: str(140 + 2 * index), 2: str(180 + 3 * index)}, gst, delivery_days=5)
        run.stamp("rfq", rfq, created_at=11, confirmed_at=11, sent_at=11)
    run.out.cases["Two consumables in one quotation request"] = rfq


_EMAIL = (
    "Dear Sir,\nThank you for your enquiry.\nCopper winding wire - Rs 912 per kg, GST 18% extra. Delivery in 5 days.\n"
    "Prices valid till 31 Dec 2026. Freight Rs 1200 extra.\nRegards, Deccan Castings"
)


def _read_email_quote(run: _Run, rfq: str) -> int:
    """The foundry's emailed quote, read into a draft that waits for the Buyer to check it."""
    sender = run.q(
        "select email from supplier_contact where supplier_code = :c order by is_primary desc, email limit 1", c=FOUNDRY
    )[0][0]
    mail = EmailMessage()
    mail["From"] = str(sender)
    mail["To"] = emails.plus_address("rfq", rfq, tenant=run.slug)
    mail["Message-ID"] = f"<deccan-{rfq.lower()}@deccancastings.example>"
    mail["Date"] = business_now()
    mail["Subject"] = f"Re: Request for quotation {rfq}"
    mail.set_content(_EMAIL)
    email_id = emails.ingest(run.db, run.slug, parse_rfc822(mail.as_bytes()))
    if email_id is None:
        raise demo.DemoError("The demo supplier email already exists.")
    run.db.commit()
    reading = QuoteReading(
        intent="quote",
        confidence=0.95,
        valid_until=date(2026, 12, 31),
        freight=Decimal(1200),
        lines=[ReadLine(item="Copper winding wire", unit_price=Decimal(912), gst_rate=Decimal(18), delivery_days=5)],
    )
    gateway = Gateway(
        {"recorded": _RecordedReading(reading.model_dump_json())},
        {"quote_reading": [("recorded", "email-reading")], "quote_reading.strong": [("recorded", "email-reading")]},
        sleep=lambda _: None,
    )
    draft = replies.read_reply(run.db, run.slug, email_id, gateway, as_of=run.today)
    state = run.q("select status from quote_draft where id = :i", i=draft)[0][0]
    if draft is None or state != "pending":
        raise demo.DemoError(f"the emailed quote on {rfq} should wait for the Buyer, it is {state}")
    return int(draft)


def _quotes_by_email_and_linked_price(run: _Run) -> None:
    """Copper wire: one quote typed with its charges and a price that follows copper, one firm, one read from an email."""
    no = _open_request(run, [("RM-08", 200)], 20, "Copper winding wire for the next quarter's windings.")
    rfq, invited, gst = run.open_rfq(no, "RM-08")
    _asked(run, rfq, FOUNDRY)
    _asked(run, rfq, COPPER_MILL)
    linked = COPPER_MILL
    firm = next(s for s in invited if s not in (FOUNDRY, COPPER_MILL))
    run.quote(
        rfq, linked, {1: "905.00"}, gst, delivery_days=8, freight=Decimal("2400"), packing_forwarding=Decimal("1500"),
        insurance=Decimal("900"), one_off_charge=Decimal("2500"), one_off_label="Drawing die set-up",
        price_basis="linked", price_metal="copper", price_base_rate=Decimal("780"), price_base_uom="kg",
    )  # fmt: skip
    run.quote(rfq, firm, {1: "918.00"}, gst, delivery_days=7, freight=Decimal("1800"), freight_included=False)
    run.stamp("rfq", rfq, created_at=11, confirmed_at=11, sent_at=11)
    run.out.cases["Quote read from a supplier's email, waiting for the Buyer"] = (
        f"{rfq} (draft {_read_email_quote(run, rfq)})"
    )
    run.out.cases["Quote with a price linked to copper and extra charges"] = rfq


def _price_change_and_thread(run: _Run) -> None:
    """The foundry asks for a higher price on shafts it was sent; the thread holds our follow-up and its reply."""
    po = run.buy(
        "RM-05", 80, date.fromisoformat(run.day(10)), "Pump shafts for the December lots.", requester=BUYER
    )  # on the rate contract: approved and sent, not acknowledged
    run.call(
        BUYER, "POST", f"/api/purchase-orders/{po}/messages",
        {"body": "Please confirm the delivery date for this order and that the contract price holds."}, expect=201,
    )  # fmt: skip
    sender = run.q(
        "select email from supplier_contact where supplier_code = :c order by is_primary desc, email limit 1", c=FOUNDRY
    )[0][0]
    mail = EmailMessage()
    mail["From"] = str(sender)
    mail["To"] = emails.plus_address("po", po, tenant=run.slug)
    mail["Message-ID"] = f"<deccan-{po.lower()}@deccancastings.example>"
    mail["Date"] = business_now()
    mail["Subject"] = f"Re: Purchase order {po}"
    mail.set_content(
        "Dear Sir,\nWe can deliver on the date asked. Pig iron went up this month, so we ask Rs 183.00 per shaft for "
        "this order instead of Rs 180.00.\nRegards, Deccan Castings"
    )
    email_id = emails.ingest(run.db, run.slug, parse_rfc822(mail.as_bytes()))
    run.db.commit()
    line = int(run.q("select min(line_no) from po_line where po_no = :n", n=po)[0][0])
    confirmation.propose(
        run.db, run.slug, po, [confirmation.Proposed("price", line, "183.00")], source="email",
        reason="Pig iron went up this month", actor=confirmation.supplier_actor(FOUNDRY), email_id=email_id,
    )  # fmt: skip
    run.out.cases["Supplier asks for a price change on an order"] = po


def _approval_by_origin(run: _Run) -> None:
    """Who made a request decides its approval: what the system makes (the ERP's requisition, a store check's shortfall)
    approves itself at any value; a person's typed request above Rs 50,000 waits for the Manager."""
    need = run.day(14)
    csv = (
        "pr_no,line_no,item_code,qty,unit,need_by,location_code,department_code,basis,status\n"
        f"PR-4711,10,RM-04,400,NOS,{need},{LOCATION},PRD,gross,\n"
        f"PR-4711,20,RM-03,150,NOS,{need},{LOCATION},PRD,gross,\n"
    )
    loaded = run.upload(OPERATIONS, "/api/demand/import/erp_pr", "erp-pr.csv", "text/csv", csv.encode())
    (made,) = loaded["documents"]["requests"]
    if made["status"] != "approved":
        raise demo.DemoError(f"the ERP requisition should approve itself: {made}")
    run.out.cases["ERP purchase requisition approved by the system"] = str(made["no"])
    typed = run.request("RM-05", 320, date.fromisoformat(need), "Pump shafts for the first quarter.")
    if run.waiting_on(typed) != MANAGER:
        raise demo.DemoError(f"{typed} should wait for the Manager")
    run.out.cases["Typed request waiting for the Manager"] = typed
    shortfall = run.stocked_request([("RM-12", 110)], "Casings for the 3 HP lot: the store check found a shortfall.")
    _expect_approved_by_the_system(run, shortfall)
    run.out.cases["Store-check shortfall request approved by the system"] = shortfall


def populate(run: _Run) -> None:
    """The Buyer's cases, after the queue the older cases made; a Buyer's day on the new screens."""
    _history(run)
    _awarded_against_the_recommendation(run)
    _award_waiting_for_the_manager(run)
    _split_requisition(run)
    _quotes_by_email_and_linked_price(run)
    _price_change_and_thread(run)
    _approval_by_origin(run)
    _overhaul_spares(run)
    _combine_requisitions(run)
    _job_shortfall(run)
    _consumables_quotes(run)
