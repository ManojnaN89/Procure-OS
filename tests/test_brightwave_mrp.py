"""Brightwave on the same flow as Apex, with no bills of materials: the ERP's plan is a list of finished goods the office
buys complete (a joiner's kit and the laptop beside it), each netted on its own at level 0.

`demo reset brightwave --mrp` builds the company from the simulated ERP and leaves it ready for Run MRP. The journey the
tests read is driven once, through the services a person presses: MRP → release → the storekeeper confirms → the draft
request → its two approvers → the RFQ waiting for the buyer's Send. The figures are checked against the generator's own
worked answer (`erp/mrp_expected.csv`), which the platform did not produce.
"""

import csv
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import workflow as approvals
from p2p.formulas.calendar import business_today, pin_today
from p2p.mrp import service as mrp
from p2p.platform import demo, routing, tenants, users
from p2p.platform.sod import Actor, user
from p2p.requests import stock_check
from p2p.sourcing import service as sourcing

D = Decimal
LOC = "OFF-BLR"
PLAN = {"MO-BLR-2627-0001": ("LP-01", D("2")), "MO-BLR-2627-0002": ("KIT-STD", D("2"))}
SHORT, COVERED = "KIT-STD", "LP-01"  # one line to buy, one the shelf and the order on the way already cover
ACKNOWLEDGED = "PO-BLR-2627-00121"
STORY_DAY = date(2026, 11, 23)  # the reset day of Brightwave's story (company.yaml)


@dataclass
class Journey:
    """The company after its reset, then what each step of the path did."""

    slug: str
    db: Session
    dataset: Path
    after_reset: dict[str, Any]
    run: dict[str, Any] = field(default_factory=dict)
    release: dict[str, Any] = field(default_factory=dict)
    at_release: dict[str, Any] = field(default_factory=dict)  # the check as it lay before the storekeeper touched it
    confirmed: dict[str, Any] = field(default_factory=dict)
    at_draft: dict[str, Any] = field(default_factory=dict)  # the request while it was still a draft
    submitted: Any = None
    approvals: list[str] = field(default_factory=list)
    swept: list[Any] = field(default_factory=list)

    def uid(self, login: str) -> int:
        found = users.user_id_by_email(self.slug, f"{login}@brightwave.example")
        assert found is not None, login
        return found

    def actor(self, login: str) -> Actor:
        return user(self.uid(login))

    def count(self, table: str) -> int:
        return int(self.db.execute(text(f"select count(*) from {table}")).scalar_one())  # noqa: S608 - fixed names


def _counts(db: Session) -> dict[str, int]:
    return {
        table: int(db.execute(text(f"select count(*) from {table}")).scalar_one())  # noqa: S608 - fixed names
        for table in (
            "production_order",
            "mrp_run",
            "material_requirement",
            "material_request",
            "stock_check",
            "request",
            "rfq",
        )
    }


@pytest.fixture(scope="module")
def journey(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Journey]:
    folder = tmp_path_factory.mktemp("brightwave-mrp")
    slug = "bwmrp" + uuid.uuid4().hex[:6]
    dataset = folder / "dataset"
    pin_today(STORY_DAY)  # the demand days are written for the story's reset day; the real day must not move them
    demo.reset_company(demo.company("brightwave"), dataset, credentials=None, slug=slug, with_mrp=True)
    with Session(routing.engine_for(slug)) as session:
        state = Journey(slug, session, dataset, after_reset=_counts(session))
        today = business_today()
        # the planner's Run MRP, the release to the store, the storekeeper's confirmation, the two approvers, the buyer's
        # RFQs: each one a service call the screen makes
        state.run = mrp.run(session, state.actor("admin"), today=today)
        state.release = mrp.release(session, str(state.run["no"]), state.actor("admin"), today=today)
        (check_no,) = state.release["checks"]
        state.at_release = {
            "check": session.execute(
                text("select mr_no, status, trigger from stock_check where no = :n"), {"n": check_no}
            ).one(),
            "line": session.execute(
                text(
                    "select need_qty, from_stock, uncovered from stock_check_line where check_id = "
                    "(select id from stock_check where no = :n)"
                ),
                {"n": check_no},
            ).one(),
        }
        check_id = session.execute(text("select id from stock_check where no = :n"), {"n": check_no}).scalar_one()
        state.confirmed = stock_check.confirm(
            session, state.actor("facilities"), int(check_id), tenant=slug, today=today
        )
        (request_no,) = state.confirmed["requests"]
        state.at_draft = {
            "head": session.execute(
                text(
                    "select status, total_value, department_code, owner_code, ship_to_location, channel "
                    "from request where no = :n"
                ),
                {"n": request_no},
            ).one(),
            "line": session.execute(
                text(
                    "select item_code, qty, est_price, est_source, gl_code, cost_centre_code, need_by from request_line "
                    "where request_no = :n"
                ),
                {"n": request_no},
            ).one(),
        }
        state.submitted = approvals.submit(session, slug, str(request_no), state.actor("cfo"), today=today)
        for login in ("cfo", "ithead"):
            state.approvals.append(approvals.approve(session, slug, str(request_no), state.uid(login)))
        state.swept = sourcing.sweep(session, slug, as_of=today)
        yield state
    pin_today(None)
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


# ---- the company the reset leaves ready for Run MRP ---------------------------------------------


def test_the_reset_leaves_the_erps_plan_and_no_requests(journey: Journey) -> None:
    rows = journey.db.execute(
        text(
            "select order_no, product_code, qty, need_by, location_code, status from production_order order by order_no"
        )
    ).all()

    assert [(r[0], r[1], D(r[2]), r[3], r[4], r[5]) for r in rows] == [
        (order, item, qty, date(2026, 12, 28), LOC, "open") for order, (item, qty) in sorted(PLAN.items())
    ]
    assert journey.after_reset == {
        "production_order": 2,  # the ERP's plan, and nothing exploded from it yet
        "mrp_run": 0,
        "material_requirement": 0,
        "material_request": 0,
        "stock_check": 0,
        "request": 0,  # nothing is asked for until a person runs MRP and the store confirms
        "rfq": 0,
    }


def test_the_plan_is_bought_complete_with_no_bill_of_materials(journey: Journey) -> None:
    items = {
        r[0]: (r[1], D(r[2]), r[3], r[4])
        for r in journey.db.execute(
            text(
                "select code, make_or_buy, lot_size_min, default_lead_days, low_level_code from item "
                "where code in ('LP-01', 'KIT-STD')"
            )
        ).all()
    }

    assert items == {COVERED: ("buy", D("1"), 14, 0), SHORT: ("buy", D("2"), 21, 0)}
    assert journey.count("bom") == 0 and journey.count("bom_line") == 0


def test_the_acknowledged_order_and_the_usable_stock_are_the_datasets(journey: Journey) -> None:
    po = journey.db.execute(text("select status, total from po where no = :n"), {"n": ACKNOWLEDGED}).one()
    line = journey.db.execute(
        text("select item_code, qty, promised_date from po_line where po_no = :n"), {"n": ACKNOWLEDGED}
    ).one()
    stock = dict(
        journey.db.execute(
            text("select item_code, on_hand from stock_level where location_code = :l"), {"l": LOC}
        ).all()
    )

    assert po[0] == "acknowledged" and line[1] == D("1") and line[2] == date(2026, 11, 26)
    assert po[1] == D("34900") + D("3141") + D("3141")  # the kit, GST 18% split across the two halves
    # usable stock only: LP-01 has three on the shelf and one of them blocked
    assert (stock["LP-01"], stock["KIT-STD"]) == (D("2"), D("0"))


# ---- the run, the release, the store ----------------------------------------------------------


def test_the_run_makes_one_line_per_plan_item_with_nothing_below_it(journey: Journey) -> None:
    lines = {line["item_code"]: line for line in journey.run["lines"]}

    assert sorted(lines) == [SHORT, COVERED] and len(lines) == 2
    assert {line["make_or_buy"] for line in lines.values()} == {"buy"}
    assert {line["pegged_parent"] for line in lines.values()} == {None}  # no explosion: nothing claimed them
    assert {line["level"] for line in lines.values()} == {0}
    detail = mrp.run_detail(journey.db, str(journey.run["no"]))
    assert [root["item_code"] for root in detail["tree"]] == [SHORT, COVERED]  # type: ignore[index]
    assert all(root["children"] == [] for root in detail["tree"])  # type: ignore[index]


def test_the_figures_are_the_generators_worked_answer(journey: Journey) -> None:
    with (journey.dataset / "erp" / "mrp_expected.csv").open(encoding="utf-8", newline="") as f:
        expected = {row["item_code"]: row for row in csv.DictReader(f)}

    stored = {line["item_code"]: line for line in journey.run["lines"]}
    assert sorted(stored) == sorted(expected)
    for code, want in expected.items():
        got = stored[code]
        assert {
            "level": str(got["level"]),
            "make_or_buy": got["make_or_buy"],
            "need_date": got["need_date"],
            "gross": got["gross"],
            "on_hand": got["on_hand"],
            "incoming": got["incoming"],
            "safety": got["safety"],
            "net": got["net"],
            "planned_qty": got["planned_qty"],
            "order_by": got["order_by"],
            "uom": got["uom"],
        } == {key: want[key] for key in want if key != "item_code"}, code
    # the story in two lines: the kit is one short (the second of the pair is on its way) and bought in twos;
    # the shelf and the plan already cover the laptop
    assert (stored[SHORT]["net"], stored[SHORT]["planned_qty"], stored[SHORT]["order_by"]) == (
        "1.0000",
        "2.0000",
        "2026-11-25",
    )
    assert (stored[COVERED]["net"], stored[COVERED]["order_by"]) == ("0.0000", "2026-12-07")


def test_release_asks_for_the_request_and_proposes_the_check(journey: Journey) -> None:
    (mr_no,) = journey.release["material_requests"]
    assert journey.release["checks"]  # the storekeeper has a proposal to look at

    assert journey.release["make"] == []  # nothing is made, so nothing stays planned
    requirements = journey.db.execute(
        text("select item_code, qty, basis, need_by, location_code, mrp_run_id from material_requirement")
    ).all()
    assert [(r[0], D(r[1]), r[2], r[3], r[4], r[5] is not None) for r in requirements] == [
        (SHORT, D("2"), "net", date(2026, 12, 28), LOC, True)  # the planned lot of two, net of the order coming
    ]
    head = journey.db.execute(
        text("select order_no, source_kind, status from material_request where no = :n"), {"n": mr_no}
    ).one()
    assert (head[0], head[1], head[2]) == (f"{journey.run['no']}/{LOC}", "mrp", "open")
    check = journey.at_release["check"]
    assert (check[0], check[1]) == (mr_no, "proposed")
    line = journey.at_release["line"]
    # a net line sets nothing aside in place of buying: the store sees the full shortfall
    assert (D(line[0]), D(line[1]), D(line[2])) == (D("2"), D("0"), D("2"))


def test_the_confirmed_check_raises_the_draft_request(journey: Journey) -> None:
    assert len(journey.confirmed["requests"]) == 1

    assert journey.confirmed["status"] == "confirmed"
    head = journey.at_draft["head"]
    assert (head[0], D(head[1]), head[2], head[3], head[4], head[5]) == (
        "draft",
        D("69800.00"),
        "ADM",  # the planning department: the office plans its own supplies
        "U09",  # its head answers for the request
        LOC,
        "planning",
    )
    line = journey.at_draft["line"]
    # two kits for one shortfall (the distributor's minimum lot is two) at the last price paid: the one on the open order
    assert (line[0], D(line[1]), D(line[2]), line[4], line[5], line[6]) == (
        SHORT, D("2"), D("34900.00"), "1230", "CC-ADM", date(2026, 12, 28),
    )  # fmt: skip
    assert line[3] == f"last price paid on {ACKNOWLEDGED}"
    # nothing was set aside: the shortage was net, and the shelf is as it was
    assert D(journey.db.execute(text("select on_hand from stock_level where item_code = :i and location_code = :l"),
                                {"i": COVERED, "l": LOC}).scalar_one()) == D("2")  # fmt: skip


# ---- approval, and the RFQ that waits for the buyer ---------------------------------------------


def test_the_request_goes_to_its_two_approvers_and_is_approved(journey: Journey) -> None:
    steps = journey.db.execute(text("select step, approver, status from approval_step order by step, round")).all()

    assert journey.submitted.status == "submitted" and journey.submitted.rule_code == "REQ-05"  # IT hardware, ITH band
    assert [(s[1], s[2]) for s in steps] == [
        ("U09", "approved"),
        ("U08", "approved"),
    ]  # the department head, the IT head
    assert journey.approvals == ["submitted", "approved"]
    assert (
        journey.db.execute(
            text("select status from request where no = :n"), {"n": journey.confirmed["requests"][0]}
        ).scalar_one()
        == "approved"
    )


def test_the_approved_request_leaves_an_rfq_waiting_for_the_buyers_send(journey: Journey) -> None:
    (rfq_no,) = [no for result in journey.swept for no in result.rfqs]
    rfq = journey.db.execute(
        text("select status, min_quotes, due_date, confirmed_at, delivery_location from rfq where no = :n"),
        {"n": rfq_no},
    ).one()
    line = journey.db.execute(
        text("select item_code, qty, uom, need_by from rfq_line where rfq_no = :n"), {"n": rfq_no}
    ).one()
    asked = sorted(r[0] for r in journey.db.execute(text("select supplier_code from rfq_supplier where rfq_no = :n"),
                                                    {"n": rfq_no}).all())  # fmt: skip
    proposal = journey.db.execute(
        text("select p.status, p.action from proposal p join rfq q on q.proposal_id = p.id where q.no = :n"),
        {"n": rfq_no},
    ).one()

    # a draft quotation request, nobody has been sent anything: the buyer confirms it (D42)
    assert rfq[0] == "draft" and rfq[3] is None and rfq[4] == LOC
    assert (rfq[1], isinstance(rfq[2], date)) == (2, True)  # two quotes wanted, and two suppliers asked
    assert (line[0], D(line[1]), line[2], line[3]) == (SHORT, D("2"), "SET", date(2026, 12, 28))
    assert asked == ["SUP-001", "SUP-002"]
    assert (proposal[0], proposal[1]) == ("pending", "rfq.send")
