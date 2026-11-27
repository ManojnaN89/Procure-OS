"""E263: Veridian's ERP -> MRP -> store check -> purchase requisition -> sourcing path, against the raw files.

The figures come from the dataset: the plan and bills (through E262's independent explosion), the item master's standard
prices, the contracts and the price records. The actions are the real services, as the people who hold each job.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import lib
from e262_veridian_formula_bom import oracle
from lib import Outcome
from sqlalchemy import text
from sqlalchemy.orm import Session

ID = "E263"
TITLE = "The biscuit plant's plan reaches quotations and rate-contract orders with the right quantities"
REQUIREMENT = (
    "Flow 1-3: the ERP plan and recipe explode, the store check confirms, one purchase requisition carries every "
    "shortfall, the contract commodities are ordered on their contracts and packaging goes to quotation"
)
DATASET = lib.ROOT / "data" / "datasets" / "veridian-v1"
PLANT = "PLT-BLR"


def _rows(folder: str, name: str) -> list[dict[str, str]]:
    return lib.rows(folder, name, dataset=DATASET)


def _build(ctx: lib.Ctx) -> tuple[str, Session, dict]:
    from p2p.mrp import service
    from p2p.platform import demo, routing, users
    from p2p.platform.sod import user

    cached = ctx.cache.get("veridian-e263")
    if cached:
        return cached
    shared = ctx.cache.get("veridian-e262")
    if shared:
        slug, db = (
            shared  # the same company the arithmetic eval made: its logins already exist
        )
    else:
        slug = f"a17e263{uuid.uuid4().hex[:6]}"
        demo.reset_company(
            demo.company("veridian"),
            DATASET,
            credentials=None,
            slug=slug,
            state="setup",
            with_mrp=True,
        )
        db = Session(routing.engine_for(slug))
    planner = users.user_id_by_email(slug, "planner@veridian.example")
    run = service.run(db, user(planner), today=lib.TODAY)
    service.release(db, run["no"], user(planner), today=lib.TODAY)
    ctx.cache["veridian-e263"] = (slug, db, run)
    return ctx.cache["veridian-e263"]


def run(ctx: lib.Ctx) -> Outcome:
    from p2p.approvals import workflow
    from p2p.orders import service as ordering
    from p2p.platform import users
    from p2p.platform.sod import user
    from p2p.requests import stock_check
    from p2p.sourcing import service as sourcing

    out = Outcome(True)
    slug, db, _mrp_run = _build(ctx)

    def uid(email: str) -> int:
        found = users.user_id_by_email(slug, email)
        if found is None:
            raise AssertionError(f"{email} has no login")
        return found

    # 1. the store check the release proposed, confirmed by the storekeeper
    check_id = db.execute(
        text(
            "select id from stock_check where status = 'proposed' order by id desc limit 1"
        )
    ).scalar()
    if check_id is None:
        out.find("high", "the released run proposed no stock check")
        return out
    stock_check.confirm(
        db,
        user(uid("store@veridian.example")),
        int(check_id),
        tenant=slug,
        today=lib.TODAY,
    )

    no = db.execute(
        text("select no from request where status = 'draft' order by no desc limit 1")
    ).scalar()
    if no is None:
        out.find("high", "confirming the check raised no purchase requisition")
        return out
    got = {
        str(r[0]): Decimal(r[1])
        for r in db.execute(
            text(
                "select item_code, qty from request_line where request_no = :n and item_code is not null"
            ),
            {"n": no},
        )
    }
    spec = {r["code"]: r for r in _rows("master", "item")}
    made = {r["code"]: r["make_or_buy"] for r in _rows("erp", "items")}
    want = {
        line["item"]: line["planned"]
        for line in oracle()
        if line["planned"] > 0 and made.get(line["item"]) == "buy"
    }
    if got != want:
        missing, extra = sorted(set(want) - set(got)), sorted(set(got) - set(want))
        out.find(
            "high",
            f"the requisition's items differ from the short buy lines: missing {missing}, extra {extra}",
        )
        for item in sorted(set(want) & set(got)):
            if want[item] != got[item]:
                out.find(
                    "high",
                    f"{item}: request {got[item]}, the plan is short {want[item]}",
                )

    # 2. its value is the shortfall at the standard price (the contracts price the commodities at the same rate)
    value = sum(
        (qty * Decimal(spec[item]["standard_price"]) for item, qty in want.items()),
        Decimal(0),
    )
    total = db.execute(
        text("select total_value from request where no = :n"), {"n": no}
    ).scalar_one()
    if abs(Decimal(total) - value.quantize(Decimal("0.01"))) > Decimal("0.01"):
        out.find(
            "high",
            f"the requisition totals {total}, the shortfall at standard cost is {value:.2f}",
        )

    # 3. it is approved by its tier (the store, who holds no requester of its own, submits it)
    email = db.execute(text("select email from org_user where code = 'U05'")).scalar()
    status = workflow.submit(
        db, slug, str(no), user(uid(str(email))), today=lib.TODAY
    ).status
    for _ in range(8):
        if status not in ("submitted", "pending"):
            break
        step = (
            db.execute(
                text(
                    "select approver, delegate from approval_step where request_no = :n and status = 'pending' "
                    "order by round, step limit 1"
                ),
                {"n": no},
            )
            .mappings()
            .first()
        )
        if step is None:
            break
        person = str(step["delegate"] or step["approver"])
        person_email = db.execute(
            text("select email from org_user where code = :c"), {"c": person}
        ).scalar()
        status = workflow.approve(db, slug, str(no), uid(str(person_email)))
    if status != "approved":
        out.find("high", f"the requisition is {status}, not approved")

    # 4. sourcing: the three commodities on their rate contracts, packaging and the other materials to quotation
    sourcing.sweep(db, slug, as_of=lib.TODAY)
    before = {str(r[0]) for r in db.execute(text("select no from po"))}
    ordering.order_request(db, slug, str(no), user(uid("rmbuyer@veridian.example")), as_of=lib.TODAY)
    all_pos = db.execute(text("select no, supplier_code, contract_code from po")).all()
    new_pos = [r for r in all_pos if str(r[0]) not in before]
    contracts = {r["code"]: r for r in _rows("master", "contract")}
    pos = [r for r in new_pos if r[2] is not None]
    on_contract = {str(r[2]) for r in pos}
    if on_contract != {"CNT-0001", "CNT-0002", "CNT-0003"}:
        out.find(
            "high",
            f"the orders on contracts are {sorted(on_contract)}, not the three commodities",
        )
    for row in pos:
        contract = contracts.get(str(row[2]))
        if contract and contract["supplier_code"] != str(row[1]):
            out.find("high", f"{row[0]} is on {row[2]} but placed on {row[1]}")
    quoted = [r for r in new_pos if r[2] is None]
    if quoted:
        out.find("high", f"{len(quoted)} order(s) were made for lines still waiting for quotes")

    rfqs = db.execute(
        text(
            "select no, category_code, status from rfq where request_no = :n order by no"
        ),
        {"n": no},
    ).all()
    drafts = [r for r in rfqs if str(r[2]) == "draft"]
    if len(drafts) < 2:
        out.find(
            "high",
            f"only {len(drafts)} quotation requests wait for the buyer: packaging and the rest should",
        )
    contract_items = {
        r["item_code"]
        for r in _rows("master", "price_record")
        if r["contract_code"] in contracts
    }
    for row in drafts:
        invited = {
            str(r[0])
            for r in db.execute(
                text("select supplier_code from rfq_supplier where rfq_no = :r"),
                {"r": row[0]},
            )
        }
        if len(invited) < 2:
            out.find(
                "high",
                f"{row[0]} asks {len(invited)} supplier(s) for a {row[1]} quotation",
            )
        lines = {
            str(r[0])
            for r in db.execute(
                text("select item_code from rfq_line where rfq_no = :r"), {"r": row[0]}
            )
        }
        on_contract_lines = lines & contract_items
        if on_contract_lines:
            out.find(
                "high",
                f"{row[0]} quotes contract items {sorted(on_contract_lines)} instead of the contract",
            )
        approved = {
            (r["supplier_code"], r["category_code"])
            for r in _rows("master", "supplier_category")
        }
        for supplier in invited:
            if (supplier, str(row[1])) not in approved:
                out.find(
                    "high", f"{row[0]} invites {supplier}, not approved for {row[1]}"
                )

    out.metrics = {
        "request": str(no),
        "lines": len(got),
        "value": str(total),
        "contract_orders": len(pos),
        "rfqs": len(drafts),
    }
    out.notes.append(
        "the store check's late carton order (promised 18 Dec for an 8 Dec need) is a case for the buyer"
    )
    return out
