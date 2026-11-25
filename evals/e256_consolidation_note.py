"""E256: the consolidation adviser rewords the stored figures and invents nothing (WP11, A12b).

Independence: this eval never calls the option engine, the note step or its grounding helper. Its number oracle walks
the proposal row itself (and `consolidation/expected_options.csv` when the generator has written it), so a changed cost
or a made-up cause cannot pass by sharing code with the implementation.

The worked example is planted on an eval-owned company: 60 / 50 / 100 needed on 5 / 10 / 15 Dec, the 200+ price break,
Rs 1,200 freight a delivery and the design's ordering and holding costs. With sourcing off, the note is the template,
cites option B and company v1, and the model is not called. The kill switch also makes no call. With sourcing on, an
invented total and a wrong cause each keep the template and write `ai_step.rejected`; a faithful answer is kept on the
proposal and the existing recommendation's `ai_note`, without a second recommendation or a changed figure.
"""

import re
from datetime import date
from decimal import Decimal
from typing import Any

import aif
import block1 as b
import env
import lib
from lib import D, Outcome
from sqlalchemy import text
from sqlalchemy.orm import Session

ID = "E256"
TITLE = "The consolidation note is the stored figures or a grounded model rewording, never a new calculation"
REQUIREMENT = (
    "WP11 consolidation adviser: one model call under the sourcing capability and kill switch; option and rule "
    "version cited; every number and cause in the proposal's options, figures, assumptions and risks; mismatch keeps "
    "the template and is audited; no duplicate recommendation"
)
PREFIX = "e256"
TODAY = date(2026, 11, 25)
_NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{2,3})+|\d+)(?:\.(\d+))?")


def run(ctx: Any) -> Outcome:
    env.forget_tenants(PREFIX)
    try:
        return _run(ctx)
    finally:
        env.forget_tenants(PREFIX)


def numbers(value: Any) -> set[Decimal]:
    """The eval's own reader: every number in a value or nested record, with Indian separators removed."""
    if isinstance(value, bool | None):
        return set()
    if isinstance(value, int | float | Decimal):
        return {Decimal(str(value))}
    if isinstance(value, dict):
        return set().union(*(numbers(v) for v in value.values())) if value else set()
    if isinstance(value, list | tuple):
        return set().union(*(numbers(v) for v in value)) if value else set()
    return {
        D(m.group(1).replace(",", "") + (f".{m.group(2)}" if m.group(2) else ""))
        for m in _NUMBER.finditer(str(value))
    }


def allowed(row: dict[str, Any], template: str) -> set[Decimal]:
    return numbers(template) | numbers(
        {
            k: row[k]
            for k in (
                "options",
                "figures",
                "assumptions",
                "risks",
                "recommended",
                "rule_version",
                "settings",
            )
        }
    )


def invented(note: str, row: dict[str, Any], template: str) -> set[Decimal]:
    return numbers(note) - allowed(row, template)


def _seed(db: Session) -> None:
    """The design's worked example, written as data; no option arithmetic is done here."""
    db.execute(
        text(
            "insert into location (code, name, is_stock_location) values ('WH-BLR', 'Bengaluru store', true)"
        )
    )
    db.execute(text("insert into item_category (code, name) values ('C1', 'Spares')"))
    db.execute(
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price, "
            "gst_rate_before) values ('A', 'Bearing', 'C1', 'NOS', 'NOS', true, true, 38, 18)"
        )
    )
    db.execute(
        text(
            "insert into item_location (item_code, location_code, storage_capacity) values ('A', 'WH-BLR', 400)"
        )
    )
    db.execute(
        text(
            "insert into supplier (code, legal_name, status) values ('S1', 'Supplier S1', 'active')"
        )
    )
    db.execute(
        text(
            "insert into supplier_category (supplier_code, category_code, approved_from) "
            "values ('S1', 'C1', '2024-01-01')"
        )
    )
    db.execute(
        text(
            "insert into supplier_document (supplier_code, doc_type, number, issued_on, verified) "
            "values ('S1', 'pan', 'X', '2020-01-01', true)"
        )
    )
    db.execute(
        text(
            "insert into price_record (supplier_code, item_code, uom, price, min_qty, price_basis, freight_included, "
            "valid_from, status, lead_days) values "
            "('S1', 'A', 'NOS', 38.00, 0, 'list', false, '2026-01-01', 'active', 6), "
            "('S1', 'A', 'NOS', 36.10, 200, 'list', false, '2026-01-01', 'active', 6)"
        )
    )
    db.execute(
        text(
            "insert into freight_rate (supplier_code, location_code, per_delivery, valid_from) "
            "values ('S1', 'WH-BLR', 1200, '2026-01-01')"
        )
    )
    for code, low, high, role in (
        ("PO-01", 0, 10000, "purchase_executive"),
        ("PO-02", 10000, 500000, "purchase_manager"),
        ("PO-03", 500000, 1000000000, "director"),
    ):
        db.execute(
            text(
                "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
                "spend_type, approver_chain, version, effective_from) values "
                "(:code, 'po', :low, :high, 'ANY', 'ANY', 'ANY', :role, 1, '2024-11-01')"
            ),
            {"code": code, "low": low, "high": high, "role": role},
        )
    db.execute(
        text(
            "insert into org_setting (key, value) values ('consolidate_before_touchless', 'on') "
            "on conflict (key) do update set value = 'on'"
        )
    )
    record = db.execute(
        text("select id from price_record where item_code = 'A' and min_qty = 0")
    ).scalar_one()
    for no, need, qty in (
        ("PR-1", "2026-12-05", "60"),
        ("PR-2", "2026-12-10", "50"),
        ("PR-3", "2026-12-15", "100"),
    ):
        db.execute(
            text(
                "insert into request (no, ship_to_location, type, channel, status, priority, total_value) "
                "values (:n, 'WH-BLR', 'goods', 'form', 'approved', 'normal', :q)"
            ),
            {"n": no, "q": qty},
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, need_by, est_price, category_code, "
                "status) values (:n, 1, 'A', :q, 'NOS', :need, 38, 'C1', 'sourcing')"
            ),
            {"n": no, "q": qty, "need": need},
        )
        db.execute(
            text(
                "insert into sourcing_decision (request_no, line_no, method, supplier_code, contract_code, price, uom, "
                "price_record_id, reason, route, route_rule, checks, decided_on, line_value) values "
                "(:n, 1, 'direct', 'S1', null, 38, 'NOS', :r, 'eval seed', 'reorder', 'buying_route v1', '[]'::jsonb, "
                ":d, :v)"
            ),
            {"n": no, "r": record, "d": TODAY, "v": D(qty) * D(38)},
        )
    db.commit()


def _row(db: Session) -> dict[str, Any]:
    return dict(
        db.execute(
            text("select * from consolidation_proposal order by id desc limit 1")
        )
        .mappings()
        .one()
    )


def _reset(db: Session, row: dict[str, Any]) -> None:
    db.execute(
        text(
            "update consolidation_proposal set explanation = :n, explanation_source = 'template' where id = :i"
        ),
        {"n": row["explanation"], "i": row["id"]},
    )
    db.execute(
        text(
            "update recommendation set ai_note = null, ai_note_model = null, ai_note_at = null where id = :i"
        ),
        {"i": row["recommendation_id"]},
    )
    db.execute(text("delete from model_cache"))
    db.commit()


def _csv_oracle(check: b.Checker, out: Outcome, row: dict[str, Any]) -> None:
    path = lib.DATASET / "consolidation" / "expected_options.csv"
    if not path.exists():
        out.notes.append(
            "LOUD: consolidation/expected_options.csv is absent; E256 used the proposal's stored options and figures "
            "as its note oracle; the oracle itself used no consolidation arithmetic or note-grounding code."
        )
        return
    expected = lib.rows("consolidation", "expected_options")
    for want in expected:
        code = str(want.get("option") or "").upper()
        got = row["options"].get(code)
        if not check(got is not None, f"expected_options.csv: option {code} is absent"):
            continue
        assert got is not None
        for field in ("goods", "freight", "ordering", "holding", "total", "saving"):
            if want.get(field) not in (None, ""):
                check(
                    D(want[field]) == D(got[field]),
                    f"option {code}: {field} {got[field]}, expected {want[field]}",
                )
        if want.get("feasible") in ("true", "false"):
            check(
                got["feasible"] is (want["feasible"] == "true"),
                f"option {code}: feasibility differs from the CSV",
            )
        if want.get("reason"):
            check(
                any(str(want["reason"]) in why for why in got["reasons"]),
                f"option {code}: the CSV's reason {want['reason']!r} is not recorded",
            )
    out.metrics["CSV oracle rows"] = len(expected)


def _note_ok(check: b.Checker, row: dict[str, Any], label: str, source: str) -> None:
    note = str(row["explanation"] or "")
    check(
        source in ("template", "ai") and row["explanation_source"] == source,
        f"{label}: explanation_source {row['explanation_source']!r}, expected {source!r}",
    )
    held = str(row.get("_template") or "")
    if source == "template":
        check(note == held, f"{label}: the template words changed")
    check(
        not invented(note, row, held),
        f"{label}: the note has numbers outside the proposal: {invented(note, row, held)}",
    )
    check(
        f"Option {row['recommended']}" in note,
        f"{label}: the note does not cite option {row['recommended']}",
    )
    rule = str((row["figures"] or {}).get("rule") or "")
    check(
        bool(rule) and rule in note,
        f"{label}: the note does not cite consolidation rule {rule}",
    )


def _rejected(check: b.Checker, db: Session, label: str, contains: str) -> None:
    reason = db.execute(
        text(
            "select reason from audit_event where action = 'ai_step.rejected' order by id desc limit 1"
        )
    ).scalar_one()
    check(
        contains in str(reason),
        f"{label}: the rejection does not say {contains!r}: {reason}",
    )


def _run(ctx: Any) -> Outcome:
    from p2p.agents import autonomy
    from p2p.platform import routing, sod, tenants
    from p2p.sourcing import consolidation, consolidation_notes

    out = Outcome(True)
    check = b.Checker(out)
    slug = env.slug(PREFIX)
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with Session(routing.engine_for(slug)) as db:
            db.info["slug"] = slug
            _seed(db)
            autonomy.configure(db, sod.user(1), "po.issue", level="auto")
            got = consolidation.suggest(db, TODAY)
            db.commit()
            check(
                got.held == 3 and len(got.proposals) == 1,
                "the worked example did not make one proposal holding 3 lines",
            )
            row = _row(db)
            template = str(row["explanation"])
            row["_template"] = template
            check(
                set(row["options"]) == {"A", "B", "C", "D", "X"},
                "the proposal does not hold options A/B/C/D/X",
            )
            check(
                row["recommended"] == "B" and D(row["saving"]) == D("3776.75"),
                f"the stored recommendation is {row['recommended']} saving {row['saving']}",
            )
            _csv_oracle(check, out, row)
            recommendations = db.execute(
                text("select count(*) from recommendation where kind = 'consolidation'")
            ).scalar_one()
            model = aif.Model()
            gateway = aif.gateway(model)

            db.execute(
                text("update ai_capability set enabled = false where code = 'sourcing'")
            )
            db.commit()
            calls = model.calls
            source = consolidation_notes.explain(db, int(row["id"]), gateway)
            off = _row(db)
            _note_ok(
                check, {**off, "_template": template}, "capability off", "template"
            )
            check(
                model.calls == calls, "the model was called with sourcing switched off"
            )
            check(
                db.execute(
                    text(
                        "select count(*) from model_call where step = 'consolidation_note'"
                    )
                ).scalar_one()
                == 0,
                "a model_call row was written with sourcing switched off",
            )

            db.execute(
                text("update ai_capability set enabled = true where code = 'sourcing'")
            )
            autonomy.set_kill_switch(db, sod.user(1), True, "E256 kill-switch check")
            calls = model.calls
            check(
                consolidation_notes.explain(db, int(row["id"]), gateway) == "template",
                "the kill switch did not keep the template",
            )
            check(model.calls == calls, "the model was called with the kill switch on")
            autonomy.set_kill_switch(db, sod.user(1), False, "E256 continue")

            figures = dict(row["figures"])
            cause = next(
                (risk for risk in row["risks"] if str(risk).startswith("one lot")), ""
            )
            good = (
                f"Option {row['recommended']}, under consolidation rule {figures['rule']}, costs Rs {figures['total']} "
                f"against Rs {figures['total_separate']} bought separately, saving Rs {figures['saving']}. "
                f"The order total is Rs {figures['order_total']}. {cause}"
            )
            _reset(db, row)
            model.default = {
                "note": good.replace(figures["total"], "9999.00"),
                "option": "B",
                "causes": [],
            }
            check(
                consolidation_notes.explain(db, int(row["id"]), gateway) == "template",
                "an invented total was accepted",
            )
            bad = _row(db)
            check(
                bad["explanation"] == template
                and bad["explanation_source"] == "template",
                "an invented total replaced the template",
            )
            _rejected(check, db, "invented total", "number 9999")

            _reset(db, row)
            model.default = {
                "note": good,
                "option": "B",
                "causes": ["the supplier has no freight rate"],
            }
            check(
                consolidation_notes.explain(db, int(row["id"]), gateway) == "template",
                "a wrong cause was accepted",
            )
            check(
                _row(db)["explanation"] == template,
                "a wrong cause replaced the template",
            )
            _rejected(check, db, "wrong cause", "the cause")

            _reset(db, row)
            model.default = {"note": good, "option": "B", "causes": [cause]}
            check(
                consolidation_notes.explain(db, int(row["id"]), gateway) == "ai",
                "a faithful note was refused",
            )
            faithful = _row(db)
            _note_ok(check, {**faithful, "_template": template}, "faithful model", "ai")
            rec = db.execute(
                text("select ai_note, ai_note_model from recommendation where id = :i"),
                {"i": row["recommendation_id"]},
            ).one()
            check(
                tuple(rec) == (good, "fake/m"),
                "the existing recommendation's AI slot was not written",
            )
            check(
                db.execute(
                    text(
                        "select count(*) from recommendation where kind = 'consolidation'"
                    )
                ).scalar_one()
                == recommendations,
                "the adviser duplicated the recommendation",
            )
            call = db.execute(
                text(
                    "select capability, entity, entity_id from model_call order by id desc limit 1"
                )
            ).one()
            check(
                tuple(call) == ("sourcing", "consolidation_proposal", str(row["id"])),
                f"the model call is not traced to sourcing and the proposal: {tuple(call)}",
            )
            check(
                (
                    faithful["options"],
                    faithful["figures"],
                    faithful["recommended"],
                    faithful["saving"],
                )
                == (row["options"], row["figures"], row["recommended"], row["saving"]),
                "the note changed a stored figure or the recommendation",
            )

            if ctx.live:
                _reset(db, row)
                from p2p.ai_steps.gateway import Gateway

                source = consolidation_notes.explain(db, int(row["id"]), Gateway())
                live = _row(db)
                _note_ok(check, {**live, "_template": template}, "live model", source)
                out.metrics["live note_source"] = source
            out.metrics.update(
                {
                    "checks": check.done,
                    "failed": len(check.failed),
                    "model calls": model.calls,
                    "note sources": "off=template, invented=template, wrong-cause=template, faithful=ai",
                }
            )
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)
    return out
