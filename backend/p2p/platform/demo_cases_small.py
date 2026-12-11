"""Small decisions on the Apex review company (run by `demo_cases.populate`): one use of each limit, made the way people
make them, through the real API under the role logins (owner, 12 Dec).

- an award to another supplier inside the Buyer's limit (the case "RFQ awarded to a supplier other than the recommended
  one" in demo_cases_buyer.py is one: 3.3% dearer) and one above it, waiting for the Manager;
- a late quote the Buyer takes with stock cover, and one with no cover that the Manager decides and signs off;
- a supplier's price rise the Buyer accepts inside the limit, and one above it that waits for the Manager;
- a budget top-up the system makes by itself (the ₹1,000 maintenance top-up, made in `_budgets`), and one above
  Finance's limit that waits for the Manager;
- a late quote beyond the Buyer's seven days with stock cover, waiting for Operations.
"""

from decimal import Decimal
from typing import Any

from p2p.formulas import kpis
from p2p.formulas.replenishment import USAGE_DAYS
from p2p.orders import confirmation
from p2p.platform import demo
from p2p.platform.demo_cases import BUYER, FINANCE, LOCATION, MANAGER, _Run
from p2p.platform.demo_cases_buyer import _award, _open_request, _recommended
from p2p.receiving.stock import stock_levels
from p2p.requests import replenishment


def _cover(run: _Run, item: str) -> Decimal | None:
    used = replenishment.recent_usage(run.db, run.today, {LOCATION}).get((item, LOCATION))
    levels = stock_levels(run.db, location=LOCATION, item=item)
    return kpis.cover_days(levels[0].free, used, USAGE_DAYS) if levels else None


def _award_over_the_limit(run: _Run) -> None:
    """The Buyer prefers the dearer supplier by 8%: above the 5% limit, so the Manager decides."""
    no = _open_request(
        run, [("RM-07", 100)], 16, "Mechanical seals for the January lot. The Buyer prefers one supplier."
    )
    rfq, invited, gst = run.open_rfq(no, "RM-07")
    first, second = invited[:2]
    run.quote(rfq, first, {1: "100.00"}, gst, delivery_days=8)
    run.quote(rfq, second, {1: "108.00"}, gst, delivery_days=4)
    if _recommended(run, rfq) != first:
        raise demo.DemoError(f"{rfq} should recommend {first}")
    done = _award(run, rfq, {"choices": {"1": second}, "reason_code": "earlier_delivery", "reason": "Needed four days sooner."},
                  expect=200)  # fmt: skip
    if not done.get("proposal_id"):
        raise demo.DemoError(f"{rfq} should wait for the Manager: {done}")
    run.out.cases["Award to another supplier above the Buyer's limit, waiting for the Manager"] = rfq


def _late_case(run: _Run, items: list[str], story: str, *, manager_signs: bool, delivery_days: int = 8) -> None:
    """A late quote (two or so days at 8 days' delivery) on the first of these items that has a quotation request: the
    Buyer awards it with a reason (the limits say who decides), and the Manager signs off a case that is theirs."""
    for item in items:
        try:
            no = _open_request(run, [(item, 40)], 6, story)
            rfq, invited, gst = run.open_rfq(no, item)
        except demo.DemoError:
            continue  # this item is bought some other way today: try the next
        if len(invited) < 2:
            continue  # a late quote needs another quote to compare with
        late, other = invited[:2]
        run.quote(rfq, late, {1: "50.00"}, gst, delivery_days=delivery_days)  # six working days to the need-by
        run.quote(rfq, other, {1: "56.00"}, gst, delivery_days=40)
        pick: dict[str, object] = {
            "choices": {"1": late},
            "reason_code": "commercial_terms",
            "reason": "The saving pays for the delay.",
        }
        done = _award(run, rfq, pick)
        if manager_signs and done.get("proposal_id"):
            run.call(MANAGER, "POST", f"/api/admin/proposals/{done['proposal_id']}/approve",
                     {"note": "Production has another lot to run first."})  # fmt: skip
        run.out.cases[story] = rfq
        return


def _late_quote(run: _Run) -> None:
    """A late quote the Buyer takes with stock cover, and one with no cover that the Manager decides and signs off."""
    covered = [i for i in ("RM-06", "RM-07", "RM-08", "SP-01") if (_cover(run, i) or Decimal(0)) >= 3]
    bare = [i for i in ("SP-02", "SP-03", "PK-01", "RM-09", "RM-10") if (_cover(run, i) or Decimal(0)) < 2]
    _late_case(run, covered, "Cover for a late quote the Buyer decides.", manager_signs=False)
    _late_case(run, bare, "No cover for a late quote: production would wait.", manager_signs=True)
    long_cover = [
        i for i in ("RM-06", "RM-07", "RM-08", "SP-01", "RM-09", "RM-10") if (_cover(run, i) or Decimal(0)) >= 30
    ]
    _late_case(run, long_cover, "Late quote beyond the Buyer's seven days, with cover: waiting for Operations.",
               manager_signs=False, delivery_days=20)  # fmt: skip


def _price_rises(run: _Run) -> None:
    """A supplier asks for 1.5% more on one order the company has with it (the Buyer accepts, with a reason) and 4% more
    on another (the Manager decides). Orders on a rate contract are left alone: those are always the Manager's."""
    open_orders = run.q(
        "select p.no, min(l.line_no), p.supplier_code from po p join po_line l on l.po_no = p.no "
        "where p.status = any(:s) and l.source <> 'contract' and l.status in ('open', 'part_received') "
        "and not exists (select 1 from po_change c where c.po_no = p.no) "
        "group by p.no, p.supplier_code order by p.no desc limit 2",
        s=list(confirmation.ANSWERABLE),
    )
    stories = (
        ("1.5", "Supplier's new price list", "Supplier price rise inside the Buyer's limit, accepted"),
        ("4", None, "Supplier price rise above the Buyer's limit, waiting for the Manager"),
    )
    for (po, line, supplier), (rise, note, story) in zip(open_orders, stories, strict=False):
        price = Decimal(run.q("select unit_price from po_line where po_no = :n and line_no = :l", n=po, l=line)[0][0])
        asked = (price * (1 + Decimal(rise) / 100)).quantize(Decimal("0.01"))
        confirmation.propose(
            run.db, run.slug, str(po), [confirmation.Proposed("price", int(line), str(asked))], source="email",
            reason="Raw material cost rose this month", actor=confirmation.supplier_actor(str(supplier)),
        )  # fmt: skip
        change = int(run.q("select max(id) from po_change where po_no = :n", n=po)[0][0])
        body: dict[str, Any] = {"accept": True, "note": note or "Raw material cost rose; supplier's revised rate card"}
        run.call(BUYER, "POST", f"/api/supplier-changes/{change}/decide", body)
        run.out.cases[story] = str(po)


def _contract_rise(run: _Run) -> None:
    """A rise on a rate-contract order is the Manager's whatever its size: the Buyer accepts it, the Manager decides and
    signs off with a note (it goes on the Admin's list of the Manager's own exceptions)."""
    found = run.q(
        "select p.no, min(l.line_no), p.supplier_code from po p join po_line l on l.po_no = p.no "
        "where p.status = any(:s) and l.source = 'contract' and l.status in ('open', 'part_received') "
        "and not exists (select 1 from po_change c where c.po_no = p.no) "
        "group by p.no, p.supplier_code order by p.no desc limit 1",
        s=list(confirmation.ANSWERABLE),
    )
    if not found:
        return
    po, line, supplier = found[0]
    price = Decimal(run.q("select unit_price from po_line where po_no = :n and line_no = :l", n=po, l=line)[0][0])
    asked = (price * Decimal("1.006")).quantize(Decimal("0.01"))
    confirmation.propose(
        run.db, run.slug, str(po), [confirmation.Proposed("price", int(line), str(asked))], source="email",
        reason="Metal price index rose", actor=confirmation.supplier_actor(str(supplier)),
    )  # fmt: skip
    change = int(run.q("select max(id) from po_change where po_no = :n", n=po)[0][0])
    run.call(BUYER, "POST", f"/api/supplier-changes/{change}/decide", {"accept": True, "note": "Metal index clause"})
    proposal = run.q("select proposal_id from po_change where id = :i", i=change)[0][0]
    if proposal:
        run.call(MANAGER, "POST", f"/api/admin/proposals/{proposal}/approve",
                 {"note": "The contract's index clause allows it; reviewed at renewal."})  # fmt: skip
    run.out.cases["Price rise on a contract order, decided by the Manager"] = str(po)


def _top_up(run: _Run) -> None:
    """A top-up above Finance's limit (₹1,00,000): Finance asks, the Manager decides."""
    body = {"cost_centre_code": "CC-PRD", "gl_code": "1410", "period": run.today.strftime("%Y-%m"), "amount": "120000.00",
            "reason": "Extra material for the January lots needs more than the allowance.", "kind": "supplement"}  # fmt: skip
    proposal = run.call(FINANCE, "POST", "/api/budgets/adjustments", body, expect=201)["proposal_id"]
    run.out.cases["Budget top-up above Finance's limit, waiting for the Manager"] = str(proposal)


def populate(run: _Run) -> None:
    _award_over_the_limit(run)
    _late_quote(run)
    _price_rises(run)
    _contract_rise(run)
    _top_up(run)
