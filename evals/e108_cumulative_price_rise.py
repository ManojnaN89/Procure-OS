"""E108: price rises add up from the first approved price (DF-08, OP-3, OP-16), written without the implementation, and
follow the owner's decisions of 11-12 Dec (a rise inside the buyer's limit is the buyer's to accept, even on his own order).

Independence: the oracle (`block4.Oracle`, `block4.price_rule`) judges a supplier's price exactly from the first approved
price. The buyer's limits are the `price_rise` small-decision rule of the company's profile in force on the day (a line
may rise 2% and Rs 2,000, the order 5%; from 1 Dec), the percent compared exactly and the rupees on (new - base) x
quantity; who approves a new version after a rise is the `po_amendment` row of `approval_rule.csv` in force. The run is
on Wed 2 Dec 2026 (the rule is in force, the 9 Dec tolerances are not).

V4 on a fresh Apex reset: Q(120, 905.00), approved, sent. The supplier asks 920.00 from its link: 1.66% and Rs 1,800,
inside the limits; the buyer accepts alone, with his reason, and the change is accepted at once (no referral); version 2
is submitted for the Manager's approval (the po_amendment row), approved, sent. The supplier asks 925.00: 2.21% from
905.00 (though 0.54% from 920.00) and Rs 2,400: above the limits, the buyer's decision refers it, valued
(new - base) x quantity = 2,400.00, to the Manager; the order stays at 920.00 until he decides; his acceptance makes
version 3 (the person who decides the referral is the approver, so no second step).
V4b: another Q(120, 905.00) to version 2 at 920.00, sent; 921.66 (1.84%, Rs 1,999.20: the last price inside the rupee
limit) is accepted by the buyer alone, version 3 approved and sent; 921.67 (Rs 2,000.40, though inside 2%) is the
Manager's: the buyer's decision refers it, valued 2,000.40, and nothing is applied.
Ends with a tenant check. Mutations: the base is the current price (925 within, value 600.00); the variance valued from
the current price. The generator's truth file (`truth_approval_binding.csv`) still sends every rise back to the purchase
manager and prices V4b at 923.10 / 923.11 (the earlier rule): only rows with the same prices are compared.
"""

from datetime import date
from decimal import Decimal
from typing import Any

import block1 as b
import block4 as k
import env
import lib
from block1 import D, js
from lib import Outcome

ID = "E108"
TITLE = "Supplier price rises add up from the first approved price; inside the buyer's limit he accepts, above it the Manager decides"
REQUIREMENT = (
    "DF-08, OP-3, OP-16 (block 4 spec 4.2, 4.3, V4, V4b): a supplier's price is judged exactly from the first approved "
    "price; a rise inside the buyer's small-decision limits is accepted by the buyer alone and its version approved by the "
    "po_amendment row; above them the buyer's decision refers it to the Manager as a po.supplier_price proposal valued "
    "(new - base) x quantity; base_value and rise_pct shown; amounts against the oracle and the truth file; tenant check"
)
PREFIX = "e108"
DAY = date(2026, 12, 2)


def run(ctx: Any) -> Outcome:
    env.forget_tenants(PREFIX)
    b.DEMO_AUTOPILOT = False  # written for the person-confirmed flow: the Autopilot of the demo company is off
    try:
        return _run(ctx)
    finally:
        b.DEMO_AUTOPILOT = True
        env.forget_tenants(PREFIX)


def _run(ctx: Any) -> Outcome:
    from fastapi.testclient import TestClient
    from p2p.main import app
    from p2p.platform import mail

    out = Outcome(True)
    check = b.Checker(out)
    saved = mail.send_email
    box = lib.capture_mail()
    try:
        client = TestClient(app)
        bw = k.Co("brightwave", PREFIX, client, box)
        apex = k.Co("apex", PREFIX, client, box)
        start = apex.mark()
        m = k.Mutations()
        truth: list[dict[str, Any]] = []
        with b.on_day(DAY):  # the buyer's price-rise rule (SMALL-PRICE) is in force from 1 Dec; the 9 Dec tolerances are not
            oracle = k.Oracle(apex)
            po4 = _v4(out, check, apex, oracle, m, truth)
            po4b = _v4b(out, check, apex, oracle, m, truth)
        out.metrics["truth rows compared"] = k.compare_truth(check, apex, truth)
        m.report(check, out, ["base_current", "variance_current"])
        k.tenant_check(check, apex, bw, [po4, po4b], start)
    finally:
        mail.send_email = saved  # type: ignore[assignment]
    out.metrics.update({"checks": check.done, "failed": len(check.failed)})
    out.notes += [
        ("V4b's 921.67 is asked on the same order after 921.66 was accepted and approved, not on a separate run: the base "
        "stays the first approved 905.00 (OP-3) and the quantity 120, so the spec's 2,173.20 is the same; and the wrong "
        "rule (base = current 921.66) would call it within, so the case tells the rules apart."),
        ("Who decides a price above tolerance is read from the price_variance rule row and the profile's approver roles; "
        "the proposal's payload 'approver' or its task's assignee is accepted as naming that person."),
    ]
    return out


def price_approver(oracle: k.Oracle) -> str:
    row = next(r for r in oracle.rules if r["document"] == "price_variance")
    return oracle.person(row["approver_chain"].split(">")[0].lstrip("+"))


def age_codes(co: k.Co) -> None:
    """As if the supplier asked a few minutes later: a code mailed a moment ago is not sent again within 30 seconds, so
    the earlier codes are moved back (the owner's login, test only), as E110 does; the supplier link's limit on
    requests (429) is cleared too."""
    from p2p.platform import ratelimit
    from sqlalchemy import text

    ratelimit.reset()

    with lib.owner_session(co.slug) as db:
        db.execute(text("update one_time_code set created_at = created_at - interval '15 minutes', "
                        "expires_at = expires_at - interval '15 minutes'"))  # fmt: skip
        db.execute(text("delete from supplier_portal_rate_hit"))  # the supplier link's own hourly limit on requests
        db.commit()


def accept_inside(check: b.Checker, co: k.Co, change_id: int, label: str) -> bool:
    """The buyer accepts a rise inside the limit (`supplier_price_buyer_pct`): his to decide, even on his own order
    (owner decisions of 11-12 Dec), so the change is accepted at once and nobody else is asked."""
    r = co.decide_change(co.buyer(), change_id, note="Copper index rose; the supplier's revised rate")  # a reason is kept
    co.work()
    status = co.one("select status from po_change where id = :i", i=change_id)
    ok = r.status_code == 200 and status == "accepted" and js(r).get("status") != "waiting_approval"
    check(ok, f"{label}: the buyer accepting a rise inside his limit answered {r.status_code} {r.text[:200]}; the change is {status}")
    return ok


def _judge(check: b.Checker, co: k.Co, oracle: k.Oracle, m: k.Mutations, po: str, change: dict[str, Any], *,
           first: Decimal, current: Decimal, new: Decimal, label: str) -> tuple[bool, Decimal]:  # fmt: skip
    """The change row and the buyer's view against the oracle; returns (within, value) of the right rule."""
    qty = D(co.po_line1(po).get("qty"))
    pct = oracle.buyer_price_pct()  # the buyer's limit: what he may accept alone
    within, value = k.price_rule(first, current, new, pct, qty)
    row = change.get("row") or {}
    got_within = row.get("within_tolerance")
    check(got_within is within, f"{label}: {new} judged within={got_within}; oracle {within} ({k.rise_pct(first, new)}% "
          f"above the first approved {first})")  # fmt: skip
    check(D(row.get("base_value")) == first and D(change.get("base_value")) == first,
          f"{label}: base_value {row.get('base_value')} (row) / {change.get('base_value')} (API); expected {first}")  # fmt: skip
    check(D(row.get("old_value")) == current, f"{label}: old_value {row.get('old_value')}, expected the current price "
          f"{current}", "medium")  # fmt: skip
    check(str(change.get("rise_pct")) == k.rise_pct(first, new), f"{label}: rise_pct {change.get('rise_pct')}, expected "
          f"{k.rise_pct(first, new)}", "medium")  # fmt: skip
    wrong = k.price_rule(first, current, new, pct, qty, k.Wrong(base_current=True))
    m.case("base_current", f"{label} within", got_within, within, wrong[0])
    return within, value


def _rise_inside(check: b.Checker, co: k.Co, oracle: k.Oracle, m: k.Mutations, po: str, token: str | None, *, price: str,
                 first: Decimal, current: Decimal, version: int, label: str, truth: list) -> str | None:  # fmt: skip
    """The supplier asks `price` from its link (inside the buyer's limit from the first approved price); the buyer
    accepts alone, with his reason, and the change is accepted at once (no referral); the new version is then approved
    by the person of the `po_amendment` row and sent; returns the link sent with it."""
    age_codes(co)
    change = k.ask_price(check, co, po, token, price, f"{label} ask {price}")
    if not change:
        return None
    within, _ = _judge(check, co, oracle, m, po, change, first=first, current=current, new=Decimal(price),
                       label=f"{label} {price}")  # fmt: skip
    check(oracle.buyer_inside(first, Decimal(price), D(co.po_line1(po).get("qty"))),
          f"{label}: the oracle says {price} is not inside the buyer's limits {oracle.buyer_price_limits()} (self-check)",
          "medium")  # fmt: skip
    if not accept_inside(check, co, int(change["id"]), f"{label} {price}"):
        return None
    supplier = str(co.po_row(po).get("supplier_code"))
    before = oracle.snap(version - 1, 120, str(current), k.NEED_BY, supplier)
    snap = oracle.snap(version, 120, price, k.NEED_BY, supplier)
    want = k.material(before, snap, before, oracle.date_days())
    k.check_amounts(check, co, oracle, po, 120, price, f"{label} v{version}")
    row, rev = co.po_row(po), co.revisions(po).get(version, {})
    steps = co.open_steps(po)
    approver = oracle.amendment_approver()  # the price rise is the buyer's to accept; the new version is approved by row
    check(row.get("status") == "submitted" and int(row.get("version") or 0) == version
          and D(co.po_line1(po).get("unit_price")) == D(price) and rev.get("reapproval") is True and len(steps) == 1
          and co.code_of(steps[0].get("approver")) == approver and steps[0].get("version") == version,
          f"{label} v{version}: status {row.get('status')}, version {row.get('version')}, price "
          f"{co.po_line1(po).get('unit_price')}, open steps {[(x.get('approver'), x.get('version')) for x in steps]}, "
          f"reapproval {rev.get('reapproval')}; expected version {version} at {price} accepted by the buyer at once, "
          f"submitted for {approver} (the po_amendment row)")  # fmt: skip
    k.check_reasons(check, f"{label} v{version}", rev.get("material"), want)
    k.approve_ok(check, co, approver, po, version, f"{label} approve version {version}")
    truth.append(k.truth_row(label, snap, oracle, approver=approver, reasons=want, base=first, within=within))
    return k.send_ok(check, co, po, f"{label} send version {version}")


def _to_v2_sent(check: b.Checker, co: k.Co, oracle: k.Oracle, m: k.Mutations, label: str, truth: list) -> tuple[str, str | None]:
    """Q(120, 905.00), approved, sent; the supplier asks 920.00 (1.66%, Rs 1,800); the buyer accepts: version 2."""
    po = co.quotation_order(check, 120, "905.00", label)
    if not po:
        return "", None
    pm = oracle.person("purchase_manager")
    k.approve_ok(check, co, pm, po, 1, f"{label} approve version 1")
    token = k.send_ok(check, co, po, f"{label} send version 1")
    first = Decimal("905.00")
    return po, _rise_inside(check, co, oracle, m, po, token, price="920.00", first=first, current=first, version=2,
                            label=label, truth=truth)  # fmt: skip


def _v4(out: Outcome, check: b.Checker, co: k.Co, oracle: k.Oracle, m: k.Mutations, truth: list) -> str:
    po, token = _to_v2_sent(check, co, oracle, m, "V4", truth)
    if not token:
        return po
    pm, buyer, approver = oracle.person("purchase_manager"), co.buyer(), price_approver(oracle)
    first, current, new = Decimal("905.00"), Decimal("920.00"), Decimal("925.00")
    age_codes(co)
    change = k.ask_price(check, co, po, token, "925.00", "V4 ask 925.00")
    if not change:
        return po
    within, value = _judge(check, co, oracle, m, po, change, first=first, current=current, new=new, label="V4 925.00")
    # above the buyer's limit (2.21% from 905.00, Rs 2,400 on the line): his decision refers it to the Manager
    r = co.decide_change(buyer, int(change["id"]), note="Copper index rose; the supplier's revised rate")
    co.work()
    ln, row = co.po_line1(po), co.po_row(po)
    asked = js(r)
    check(not oracle.buyer_inside(first, new, Decimal(120)), f"V4: the oracle puts {new} inside the buyer's limits "
          f"{oracle.buyer_price_limits()} (self-check)", "medium")  # fmt: skip
    check(r.status_code == 200 and asked.get("status") == "waiting_approval",
          f"V4: expected the buyer's decision on 925.00 to be referred to the Manager, got {r.status_code} {asked.get('status')}")  # fmt: skip
    check(D(ln.get("unit_price")) == current and int(row.get("version") or 0) == 2,
          f"V4: expected the original price and version until approval, got {ln.get('unit_price')}, {row.get('version')}")  # fmt: skip
    pid = asked.get("proposal_id")
    found = co.qd("select * from proposal where id = :i", i=pid) if pid else []
    prop = found[0] if found else {}
    task = co.one("select t.assignee from po_change c join task t on t.id = c.task_id where c.id = :i", i=change["id"])
    named = k.as_json(prop.get("payload")) or {}
    check(prop.get("action") == "po.supplier_price" and D(prop.get("value")) == value,
          f"V4: proposal {prop.get('action')} valued {prop.get('value')}; expected po.supplier_price worth {value}")  # fmt: skip
    wrong_value = k.price_rule(first, current, new, oracle.buyer_price_pct(), Decimal(120), k.Wrong(variance_current=True))[1]
    m.case("variance_current", "V4 925.00 value", D(prop.get("value")), value, wrong_value)
    check(approver == pm and (co.code_of(asked.get("approver")) == approver or co.code_of(task) == approver),
          f"V4: the price decision waits for {asked.get('approver')} / task {task}; the rule names {approver}")  # fmt: skip
    r = co.decide_change(approver, int(change["id"]), note="Agreed: the index clause")
    co.work()
    check(r.status_code == 200, f"V4: {approver} accepting 925.00 answered {r.status_code} {r.text[:200]}")
    supplier = str(co.po_row(po).get("supplier_code"))
    v2 = oracle.snap(2, 120, "920.00", k.NEED_BY, supplier)
    v3 = oracle.snap(3, 120, "925.00", k.NEED_BY, supplier)
    want = k.material(v2, v3, v2, oracle.date_days())
    k.check_amounts(check, co, oracle, po, 120, "925.00", "V4 v3")
    row, rev = co.po_row(po), co.revisions(po).get(3, {})
    pend = co.open_steps(po)
    # the person who decided the referral is the one who approves a version after a price rise: no second step
    check(int(row.get("version") or 0) == 3 and D(co.po_line1(po).get("unit_price")) == new and not pend
          and row.get("status") != "submitted",
          f"V4 v3: {row.get('status')}, version {row.get('version')}, price {co.po_line1(po).get('unit_price')}, open steps "
          f"{[(s.get('approver'), s.get('version')) for s in pend]}; expected version 3 at {new} with the Manager's decision "
          "as its approval")  # fmt: skip
    k.check_reasons(check, "V4 v3", rev.get("material"), want)
    truth += [k.truth_row("V4", v3, oracle, approver=pm, reasons=want, base=first, within=within, variance=value)]
    out.metrics["V4 925.00: within / value"] = f"{change['row'].get('within_tolerance')} / {prop.get('value')}"
    return po


def _v4b(out: Outcome, check: b.Checker, co: k.Co, oracle: k.Oracle, m: k.Mutations, truth: list) -> str:
    po, token = _to_v2_sent(check, co, oracle, m, "V4b", truth)
    if not token:
        return po
    pm, buyer = oracle.person("purchase_manager"), co.buyer()
    first = Decimal("905.00")
    # exactly 2.00% above the first approved 905.00: still inside the buyer's limit, version 3 at once
    token = _rise_inside(check, co, oracle, m, po, token, price="921.66", first=first, current=Decimal("920.00"),
                         version=3, label="V4b", truth=truth)  # fmt: skip
    if not token:
        return po
    supplier = str(co.po_row(po).get("supplier_code"))
    age_codes(co)
    out_ = k.ask_price(check, co, po, token, "921.67", "V4b ask 921.67")
    if not out_:
        return po
    within, value = _judge(check, co, oracle, m, po, out_, first=first, current=Decimal("921.66"), new=Decimal("921.67"),
                           label="V4b 921.67")  # fmt: skip
    # inside the percent but above the buyer's rupee limit on a line (Rs 2,000): his decision refers it to the Manager
    r = co.decide_change(buyer, int(out_["id"]), note="Copper index rose; the supplier's revised rate")
    co.work()
    asked = js(r)
    pid = asked.get("proposal_id")
    prop = co.qd("select * from proposal where id = :i", i=pid) if pid else []
    got = D(prop[0].get("value")) if prop else None
    check(not oracle.buyer_inside(first, Decimal("921.67"), Decimal(120)), "V4b: the oracle puts 921.67 inside the buyer's "
          f"limits {oracle.buyer_price_limits()} (self-check)", "medium")  # fmt: skip
    check(r.status_code == 200 and asked.get("status") == "waiting_approval" and got == value,
          f"V4b: expected the buyer's decision on 921.67 to be referred, worth {value}; got {r.status_code} "
          f"{asked.get('status')} worth {got}")  # fmt: skip
    m.case("variance_current", "V4b 921.67 value", got, value,
           k.price_rule(first, Decimal("921.66"), Decimal("921.67"), oracle.buyer_price_pct(), Decimal(120),
                        k.Wrong(variance_current=True))[1])  # fmt: skip
    check(D(co.po_line1(po).get("unit_price")) == Decimal("921.66"), "V4b: the buyer's decision on 921.67 "
          f"applied it: {co.po_line1(po).get('unit_price')}")  # fmt: skip
    v_out = oracle.snap(3, 120, "921.67", k.NEED_BY, supplier)  # the spec's separate run: version 3 at 921.67
    truth.append(k.truth_row("V4b", v_out, oracle, approver=pm, base=first, within=within, variance=value))
    out.metrics["V4b 921.66 / 921.67"] = f"within / out, value {got}"
    return po
