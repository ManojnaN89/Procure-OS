"""Payment signing and segregation of duties as versioned data (owner, 12 Dec): every item of a payment run needs one
signer with no duty on it; approving the request is no payment conflict, approving or making the order is; up to the
Rs 5 L limit Finance signs alone and the Manager joins when Finance holds a duty; the requester may receive their own
goods only where `sod_rule` allows it, with a reason; and the Manager's monthly review. Also the owner's 12 Dec
recommendations: Apex Finance checks suppliers, the demo price hold is raised by Operations, short-close is judged
before GST.

Given, when and then in each test; the payment world is test_r2_payments.py's (Finance up to Rs 5 L, Finance then the
Manager above it), whose Manager is the director U1.
"""

# ruff: noqa: F811 - pytest injects the imported fixtures by name

import csv
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
from test_invoices import _goods, _invoice, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import _approve, _due_on, _people, _propose, _two_suppliers
from test_r2_payments import LIMIT, _bill, _steps, _total, _world
from test_receiving import _sent, store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, _headers, db, outbox  # noqa: F401 - fixtures

from p2p.approvals import rules as approval_rules
from p2p.approvals.workflow import org_code_of
from p2p.config import REPO_ROOT
from p2p.formulas.calendar import IST, business_today, pin_today, today_is_pinned
from p2p.formulas.closure import ShortLine, short_close_facts
from p2p.invoices import notes, runs, settlement
from p2p.invoices.service import InvoiceError
from p2p.main import app
from p2p.masters import suppliers
from p2p.orders import short_close
from p2p.platform import audit, demo, demo_cases, mail, readiness, routing, sod_review, sod_rules, tenants, users
from p2p.platform.sod import user
from p2p.receiving import goods, reversal

D = Decimal
client = TestClient(app)
EIGHT_LAKH = D("800000.00")


# ---- the world ----------------------------------------------------------------------------------------------------


def _request_of(db_: Session, invoice_no: str) -> str:
    return str(
        db_.execute(
            text(
                "select pl.request_no from invoice_line il join po_line pl on pl.po_no = il.po_no "
                "and pl.line_no = il.po_line_no where il.invoice_no = :n"
            ),
            {"n": invoice_no},
        ).scalar_one()
    )


def _po_of(db_: Session, invoice_no: str) -> str:
    return str(
        db_.execute(
            text("select po_no from invoice_line where invoice_no = :n limit 1"), {"n": invoice_no}
        ).scalar_one()
    )


def _large(db_: Session, invoice_no: str, total: Decimal = EIGHT_LAKH) -> None:
    db_.execute(text("update invoice set total = :t, taxable = :t where no = :n"), {"t": total, "n": invoice_no})
    db_.commit()


def _approved_request_by(db_: Session, invoice_no: str, who: str) -> None:
    request_no = _request_of(db_, invoice_no)
    db_.execute(text("delete from approval_step where request_no = :r"), {"r": request_no})
    db_.execute(
        text(
            "insert into approval_step (request_no, round, step, role, approver, status, acted_by) "
            "values (:r, 1, 1, 'manager', :w, 'approved', :w)"
        ),
        {"r": request_no, "w": who},
    )
    db_.commit()


def _cosign_rule(db_: Session) -> None:
    """Apex's PAY-C1 on the test company: the Manager also signs when Finance holds a duty (every value, so the bands
    leave no gap; above the limit the Manager signs anyway)."""
    db_.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('PAY-C1', 'payment_run_cosign', 0, 999999999, 'ANY', 'ANY', 'ANY', 'md', 1, '2026-11-01')"
        ),
    )
    db_.commit()


def _finance_code(db_: Session) -> str:
    return f"F{db_.info['sfx']}"


def _exceptions(db_: Session, entity_id: str) -> list[tuple[str, str, str | None]]:
    return [
        (str(r[0]), str(r[1]), r[2])
        for r in db_.execute(
            text(
                "select after->>'pair', coalesce(after->>'who', actor_id), rule_version from audit_event "
                "where action = 'sod.exception' and entity_id = :e order by id"
            ),
            {"e": entity_id},
        )
    ]


# ---- 1. an independent signer per item ----------------------------------------------------------------------------


def test_an_8_lakh_run_of_manager_approved_requests_is_paid_with_finance_as_the_independent_signer(
    ledger: Session, outbox: Outbox
) -> None:
    # Given an invoice of Rs 8,00,000 whose request the Manager (U1) approved
    finance, manager, _ = _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    _large(ledger, inv_no)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    _approved_request_by(ledger, inv_no, "U1")

    # When Finance plans the run
    run_no = _propose(ledger, finance, invoice_nos=[inv_no])

    # Then it is above the limit, Finance then the Manager sign it, and nothing is left out
    assert _total(ledger, run_no) > LIMIT
    assert [role for _, role in _steps(ledger, run_no)] == ["fin_head", "md"]
    assert runs.run_invoices(ledger, run_no) == [inv_no]
    assert _approve(ledger, outbox, run_no, finance)["status"] == "proposed"
    assert _approve(ledger, outbox, run_no, manager)["status"] == "approved"
    # and the Manager's request approval is logged for the monthly review, never a reason to leave it out
    assert ("request_approver+payer", "U1", "SOD-02 v1") in _exceptions(ledger, run_no)
    assert runs.generate_file(ledger, run_no, finance).count("\n") == 2


def test_when_every_signer_holds_a_duty_on_an_item_it_is_left_out_with_the_reason(
    ledger: Session, outbox: Outbox
) -> None:
    # Given an 8 lakh invoice Finance released by hand, on an order the Manager made, and a clean bill of S2
    finance, _, _ = _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    _large(ledger, inv_no)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    ledger.execute(text("update invoice set approved_by = :u where no = :n"), {"u": str(finance), "n": inv_no})
    ledger.execute(text("update po set buyer = 'U1' where no = :p"), {"p": _po_of(ledger, inv_no)})
    ledger.commit()
    clean = _bill(ledger, "PI-CLEAN", D("1000.00"), due=date(2026, 11, 12), supplier="S2")

    # When Finance plans a run of both
    result = runs.propose_run(
        ledger, date(2026, 11, 6), finance, invoice_nos=[inv_no, clean], tenant=ledger.info["slug"]
    )

    # Then the run keeps only the clean bill, and says that each signer holds a duty and none is independent
    assert runs.run_invoices(ledger, result["run"]) == [clean]
    (left,) = result["left_out"]
    assert "approved the invoice and approves this run" in left["reason"]
    assert "made the order and approves this run" in left["reason"]
    assert left["reason"].endswith(runs.NO_INDEPENDENT)
    task = ledger.execute(text("select payload from task where kind = 'payment_left_out'")).scalar_one()
    assert task["items"] == result["left_out"]


def test_a_signer_who_approved_the_order_needs_the_other_signer_to_be_independent(
    ledger: Session, outbox: Outbox
) -> None:
    # Given an 8 lakh invoice whose order the Manager approved (a payer duty, owner 12 Dec)
    finance, manager, _ = _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    _large(ledger, inv_no)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    ledger.execute(text("update po_approval_step set acted_by = 'U1' where po_no = :p"), {"p": _po_of(ledger, inv_no)})
    ledger.commit()
    people = runs._item_people(ledger, invoice_no=inv_no)  # noqa: SLF001 - the payer check of every run
    rules = sod_rules.rules_on(ledger, date(2026, 11, 6))

    # Then the Manager alone could not pay it, the Manager with Finance can
    alone = runs._verdict(ledger, people, [{"U1"}], rules)  # noqa: SLF001
    assert alone is not None and "approved the order and approves this run" in alone
    assert runs._verdict(ledger, people, [{_finance_code(ledger)}, {"U1"}], rules) is None  # noqa: SLF001

    # When the run is planned and both sign, then it is paid and the Manager's tie is on the monthly list
    run_no = _propose(ledger, finance, invoice_nos=[inv_no])
    assert runs.run_invoices(ledger, run_no) == [inv_no]
    _approve(ledger, outbox, run_no, finance)
    assert _approve(ledger, outbox, run_no, manager)["status"] == "approved"
    assert ("po_approver+payer", "U1", "SOD-04 v1") in _exceptions(ledger, run_no)


def test_a_delegate_counts_as_independent_only_when_both_who_may_sign_the_step_are(ledger: Session) -> None:
    # Given an invoice Finance released by hand
    _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    ledger.execute(text("update invoice set approved_by = :u where no = :n"), {"u": "U9", "n": inv_no})
    people = runs._item_people(ledger, invoice_no=inv_no)  # noqa: SLF001
    rules = sod_rules.rules_on(ledger, date(2026, 11, 6))

    # Then a step that U9 may sign as delegate is not the independent one
    assert runs._verdict(ledger, people, [{"U1", "U9"}], rules) is not None  # noqa: SLF001
    assert runs._verdict(ledger, people, [{"U1", "U2"}], rules) is None  # noqa: SLF001


# ---- 2. bank changes ----------------------------------------------------------------------------------------------


def test_a_pending_bank_change_holds_the_suppliers_invoice_out_of_the_run(ledger: Session) -> None:
    # Given two bills of S1 due, and a new bank account for S1 waiting for its check
    finance, _, _ = _world(ledger)
    due = _bill(ledger, "PI-HELD", D("1000.00"), due=date(2026, 11, 10))
    ledger.execute(
        text(
            "insert into supplier_bank_candidate (supplier_code, account_no, ifsc, submitted_by, channel, reason, "
            "status) values ('S1', '998877665544', 'HDFC0000001', 'supplier', 'portal', 'new account', 'pending')"
        )
    )
    ledger.commit()

    # When Finance plans the run, then nothing can be paid, and the reason is the bank change
    assert runs._bank_ok(ledger, "S1") == (False, runs.BANK_CHANGE_HELD)  # noqa: SLF001
    assert runs.invoice_problem(ledger, due, date(2026, 11, 6), 7) is not None
    with pytest.raises(runs.NothingDue):
        _propose(ledger, finance)


def test_whoever_entered_the_bank_account_is_tied_even_when_stored_as_a_login_id(ledger: Session) -> None:
    # Given S1's verified account was entered by Finance's login (stored as its id, as the supplier screens do)
    finance, _, _ = _world(ledger)
    bill = _bill(ledger, "PI-BANK", D("1000.00"), due=date(2026, 11, 10))
    ledger.execute(
        text("update supplier_bank_account set submitted_by = :u where supplier_code = 'S1'"), {"u": f"user:{finance}"}
    )
    ledger.commit()
    people = runs._item_people(ledger, invoice_no=bill)  # noqa: SLF001

    # Then Finance is the bank changer, and Finance alone may not pay it: with no co-signer it is left out
    assert people["bank"] == {_finance_code(ledger)}
    with pytest.raises(runs.NothingDue):
        _propose(ledger, finance, invoice_nos=[bill])


# ---- 3. below the limit: the Manager joins ------------------------------------------------------------------------


def test_below_the_limit_when_finance_released_the_invoice_the_manager_is_added(
    ledger: Session, outbox: Outbox
) -> None:
    # Given Apex's co-sign row and an invoice Finance released by hand
    finance, manager, _ = _world(ledger)
    _cosign_rule(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    ledger.execute(text("update invoice set approved_by = :u where no = :n"), {"u": str(finance), "n": inv_no})
    ledger.commit()

    # When Finance plans the run
    run_no = _propose(ledger, finance, invoice_nos=[inv_no])

    # Then the run is under the limit (PAY-01) but the Manager signs too (PAY-C1), and the item stays
    assert _total(ledger, run_no) <= LIMIT
    assert ledger.execute(text("select rule_code from payment_run where no = :r"), {"r": run_no}).scalar_one() == (
        "PAY-01"
    )
    assert _steps(ledger, run_no) == [(1, "fin_head"), (2, "md")]
    assert runs.run_invoices(ledger, run_no) == [inv_no]
    proposed = ledger.execute(
        text("select after from audit_event where action = 'payment_run.propose' and entity_id = :r"), {"r": run_no}
    ).scalar_one()
    assert proposed["cosign"] == "PAY-C1 v1" and "SOD-07 v1" in proposed["sod_rules"]
    # and when both sign, Finance may file it although it released the invoice: the Manager signed independently
    _approve(ledger, outbox, run_no, finance)
    assert _approve(ledger, outbox, run_no, manager)["status"] == "approved"
    assert runs.generate_file(ledger, run_no, finance).count("\n") == 2
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    settlement.invoice_approver_ok(ledger, pay_no, finance, _finance_code(ledger))


def test_without_a_co_sign_row_the_item_finance_released_is_left_out_as_before(ledger: Session) -> None:
    # Given no co-sign row and an invoice Finance released by hand
    finance, _, _ = _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    ledger.execute(text("update invoice set approved_by = :u where no = :n"), {"u": str(finance), "n": inv_no})
    ledger.commit()

    # When Finance plans the run, then nothing is left to pay
    with pytest.raises(runs.NothingDue):
        _propose(ledger, finance, invoice_nos=[inv_no])


def test_at_the_limit_the_co_signer_joins_and_a_paisa_above_the_manager_signs_by_the_run_rule(
    ledger: Session,
) -> None:
    # Given the co-sign row and two invoices Finance released, one of exactly Rs 5,00,000 and one a paisa above
    finance, _, _ = _world(ledger)
    _cosign_rule(ledger)
    at, above = D("500000.00"), D("500000.01")

    # Then the run rows are PAY-01 at the limit and PAY-02 a paisa above it
    assert approval_rules.find_rule(ledger, "payment_run", at, date(2026, 11, 6)).code == "PAY-01"
    assert approval_rules.find_rule(ledger, "payment_run", above, date(2026, 11, 6)).code == "PAY-02"
    for total in (at, above):
        no = _bill(ledger, f"PI-{total}", total, due=date(2026, 11, 10))
        ledger.execute(text("update invoice set approved_by = :u where no = :n"), {"u": str(finance), "n": no})
        ledger.commit()
        run_no = _propose(ledger, finance, invoice_nos=[no])
        assert _total(ledger, run_no) == total
        assert _steps(ledger, run_no) == [(1, "fin_head"), (2, "md")]
        proposed = ledger.execute(
            text("select after->>'cosign' from audit_event where action = 'payment_run.propose' and entity_id = :r"),
            {"r": run_no},
        ).scalar_one()
        assert proposed == ("PAY-C1 v1" if total == at else None)
        runs.cancel(ledger, run_no, finance, "boundary checked")
        ledger.commit()


def test_nobody_independent_on_the_run_means_the_invoice_approver_may_not_file_or_record(ledger: Session) -> None:
    # Given a paid run whose only signer approved the invoice in it (made by hand, as a stale run would be)
    finance, _, _ = _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance, invoice_nos=[inv_no])
    ledger.execute(
        text("update payment_run_approval set approved_by = :f where run_no = :r"),
        {"f": _finance_code(ledger), "r": run_no},
    )
    ledger.execute(text("update invoice set approved_by = :u where no = :n"), {"u": str(finance), "n": inv_no})
    ledger.commit()
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()

    # Then the invoice approver is refused
    assert runs.independent_signed(ledger, pay_no) is False
    with pytest.raises(InvoiceError, match="nobody independent signed its run"):
        settlement.invoice_approver_ok(ledger, pay_no, finance, _finance_code(ledger))


# ---- 4. receiving -------------------------------------------------------------------------------------------------


@pytest.fixture
def own_goods(store: Session) -> tuple[Session, str]:
    """A sent order whose request the storekeeper asked for (`info["keeper"]` is the login)."""
    po_no, logins = _sent(store)
    store.info["keeper"] = logins["keeper"]
    request_no = store.execute(text("select request_no from po where no = :p"), {"p": po_no}).scalar_one()
    store.execute(
        text("update request set requester = :k where no = :r"),
        {"k": org_code_of(store, logins["keeper"]), "r": request_no},
    )
    store.commit()
    return store, po_no


def _post(db_: Session, po_no: str, reason: str | None = None) -> goods.Posted:
    return goods.post_receipt(
        db_, po_no, [goods.LineIn(1, D("10"), None, None)], goods.Header(challan="DC/1", sod_reason=reason),
        db_.info["keeper"], as_of=date(2026, 11, 6),
    )  # fmt: skip


def test_under_block_the_person_who_asked_for_the_goods_cannot_receive_them(own_goods: tuple[Session, str]) -> None:
    # Given the platform's row: requester and receiver, block
    db_, po_no = own_goods
    assert sod_rules.mode_of(db_, "requester", "receiver", date(2026, 11, 6)).mode == sod_rules.BLOCK

    # When the requester books the receipt, even with a reason, then it is refused
    with pytest.raises(goods.ReceiptError, match="asked for the goods cannot also receive them"):
        _post(db_, po_no, "No one else in the store today")


def test_under_allowed_logged_the_requester_receives_with_a_reason_and_it_is_logged(
    own_goods: tuple[Session, str],
) -> None:
    # Given a new version of the row from 1 Nov: requester and receiver allowed with a reason
    db_, po_no = own_goods
    db_.execute(text("update sod_rule set effective_to = '2026-10-31' where code = 'SOD-10'"))
    db_.execute(
        text(
            "insert into sod_rule (code, version, duty_a, duty_b, mode, effective_from) values "
            "('SOD-10', 2, 'requester', 'receiver', 'allowed_logged', '2026-11-01')"
        )
    )
    db_.commit()
    po = dict(db_.execute(text("select * from po where no = :p"), {"p": po_no}).mappings().one())
    keeper = db_.info["keeper"]
    assert goods.conflict_of(db_, po, keeper, receiving=True, on=date(2026, 11, 6)) is None
    assert goods.conflict_of(db_, po, keeper, receiving=True, on=date(2026, 10, 31)) is not None  # before it
    assert goods.conflict_of(db_, po, keeper) is not None  # never an inspection

    # When the requester books it without a reason, then it is refused and nothing is posted
    with pytest.raises(goods.ReceiptError, match="say why you receive them yourself") as refused:
        _post(db_, po_no, "  ")
    assert refused.value.status == 422
    db_.rollback()
    assert db_.execute(text("select count(*) from goods_receipt")).scalar_one() == 0

    # When the requester gives one, then it is posted and the audit log keeps the reason and the rule version
    posted = _post(db_, po_no, "Only person at the gate on the night shift")
    db_.commit()
    row = db_.execute(
        text("select reason, rule_version, after from audit_event where action = 'sod.exception' and entity_id = :g"),
        {"g": posted.no},
    ).one()
    assert row[0] == "Only person at the gate on the night shift" and row[1] == "SOD-10 v2"
    assert row[2]["pair"] == "requester+receiver" and row[2]["po_no"] == po_no


def test_the_receipt_form_names_why_the_reason_box_is_there(own_goods: tuple[Session, str]) -> None:
    # Given requester and receiver are allowed with a reason, and the keeper is the person who asked for the goods
    db_, po_no = own_goods
    db_.execute(text("update sod_rule set effective_to = '2026-10-31' where code = 'SOD-10'"))
    db_.execute(
        text(
            "insert into sod_rule (code, version, duty_a, duty_b, mode, effective_from) values "
            "('SOD-10', 2, 'requester', 'receiver', 'allowed_logged', '2026-11-01')"
        )
    )
    db_.commit()
    slug, sfx = db_.info["slug"], db_.info["sfx"]
    keeper = users.create_user(slug, f"gate{sfx}@x.example", PASSWORD, "Gate Keeper", "Store")
    me = "U-GATE"
    db_.execute(
        text("insert into org_user (code, name, email, active) values (:me, 'Gate Keeper', :e, true)"),
        {"me": me, "e": f"gate{sfx}@x.example"},
    )
    db_.execute(text("update request set requester = :me"), {"me": me})
    db_.commit()
    headers = _headers(slug, keeper, "Store")

    def box() -> tuple[bool, bool]:
        row = next(r for r in client.get("/api/receiving/waiting", headers=headers).json() if r["id"] == po_no)
        return row["receive_needs_reason"], row["receive_asked_by_me"]

    # When the keeper asked for it, then the box says so
    assert box() == (True, True)
    # When the request came from the system and the keeper only owns it, then the box is there but does not say they asked
    db_.execute(text("update request set requester = null, owner_code = :me"), {"me": me})
    db_.commit()
    assert box() == (True, False)


def test_a_requester_asking_to_reverse_their_own_receipt_late_is_logged_when_asked(
    own_goods: tuple[Session, str],
) -> None:
    # Given the requester received their own goods under allowed_logged on 6 Nov
    db_, po_no = own_goods
    db_.execute(text("update sod_rule set effective_to = '2026-10-31' where code = 'SOD-10'"))
    db_.execute(
        text(
            "insert into sod_rule (code, version, duty_a, duty_b, mode, effective_from) values "
            "('SOD-10', 2, 'requester', 'receiver', 'allowed_logged', '2026-11-01')"
        )
    )
    db_.commit()
    posted = _post(db_, po_no, "Only person at the gate on the night shift")
    db_.commit()

    # When they ask to reverse it after the window (a proposal for someone else to decide)
    asked = reversal.reverse_receipt(
        db_, None, posted.no, db_.info["keeper"], "Counted twice", as_of=date(2026, 12, 31)
    )

    # Then the use is logged with the reversal's reason and the proposal, when it is asked
    assert "proposal_id" in asked
    row = db_.execute(
        text(
            "select reason, after->>'proposal' from audit_event where action = 'sod.exception' and entity_id = :g "
            "and after->>'reversal' is not null"
        ),
        {"g": posted.no},
    ).one()
    assert row == ("Counted twice", str(asked["proposal_id"]))


def test_a_rule_row_with_a_mode_its_pair_cannot_have_is_refused(store: Session) -> None:
    # Given a row that would let the requester receive without a log (not a mode the pair takes)
    bad = {"code": "X", "version": 1, "duty_a": "requester", "duty_b": "receiver", "mode": "needs_independent",
           "effective_from": "2026-12-01"}  # fmt: skip

    # Then the service and the table both refuse it, and an unknown pair too
    with pytest.raises(sod_rules.SodRuleError):
        sod_rules.replace_all(store, audit.SYSTEM, [bad])
    with pytest.raises(sod_rules.SodRuleError):
        sod_rules.check_row({**bad, "duty_a": "inspector", "mode": "block"})
    store.rollback()
    assert store.execute(text("select count(*) from sod_rule")).scalar_one() == 10


def test_a_payer_pair_may_not_be_merely_logged_except_request_approval_and_rows_of_a_pair_never_overlap(
    store: Session,
) -> None:
    # Given rows that would let a signer who approved the order pay alone, or two versions in force at once
    loose = {"code": "SOD-04", "version": 2, "duty_a": "po_approver", "duty_b": "payer", "mode": "allowed_logged",
             "effective_from": "2026-12-01"}  # fmt: skip

    # Then the service refuses it, the table refuses it, and request approval alone may be logged
    with pytest.raises(sod_rules.SodRuleError, match="block or needs_independent"):
        sod_rules.check_row(loose)
    sod_rules.check_row({**loose, "code": "SOD-02", "duty_a": "request_approver"})
    with pytest.raises(IntegrityError):
        store.execute(
            text(
                "insert into sod_rule (code, version, duty_a, duty_b, mode, effective_from) values "
                "('SOD-04', 2, 'po_approver', 'payer', 'allowed_logged', '2026-12-01')"
            )
        )
    store.rollback()
    with pytest.raises(DBAPIError, match="already have a row in force"):
        store.execute(
            text(
                "insert into sod_rule (code, version, duty_a, duty_b, mode, effective_from) values "
                "('SOD-04', 2, 'po_approver', 'payer', 'block', '2026-12-01')"
            )
        )
    store.rollback()


# ---- 1b. one test, per invoice, everywhere -------------------------------------------------------------------------


def _procurement_signs(db_: Session) -> None:
    db_.execute(text("update approval_rule set approver_chain = 'procurement_head' where rule_code = 'PAY-01'"))
    db_.commit()


def _second_invoice(db_: Session, number: str = "S1-2") -> tuple[str, str]:
    po_no, _ = _goods(db_, qty="11", price="100")  # its own request (R-A-11)
    return po_no, _invoice(db_, po_no, "11", "100", number=number).no


def test_two_invoices_of_one_payment_each_with_its_own_tied_signer_are_both_paid_by_the_two_signers(
    ledger: Session, outbox: Outbox
) -> None:
    # Given one payment to S1 of two invoices: X (8 lakh) released by Finance, Y on an order the Manager approved
    finance, manager, _ = _world(ledger)
    _, x = _two_suppliers(ledger)
    _large(ledger, x)
    ledger.execute(text("update invoice set approved_by = :u where no = :n"), {"u": str(finance), "n": x})
    y_po, y = _second_invoice(ledger)
    ledger.execute(text("update po_approval_step set acted_by = 'U1' where po_no = :p"), {"p": y_po})
    for no in (x, y):
        _due_on(ledger, no, date(2026, 11, 12))

    # When Finance plans the run
    run_no = _propose(ledger, finance, invoice_nos=[x, y])

    # Then both stay in one payment (Finance and the Manager each pay the invoice the other is tied to)
    assert sorted(runs.run_invoices(ledger, run_no)) == sorted([x, y])
    assert ledger.execute(text("select count(*) from payment where run_no = :r"), {"r": run_no}).scalar_one() == 1
    _approve(ledger, outbox, run_no, finance)
    assert _approve(ledger, outbox, run_no, manager)["status"] == "approved"
    # and the file and the recorder judge it the same way: Finance may file a payment holding the invoice it released
    assert runs.generate_file(ledger, run_no, finance).count("\n") == 2
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    assert runs.independent_signed(ledger, pay_no) is True
    settlement.invoice_approver_ok(ledger, pay_no, finance, _finance_code(ledger))


def test_below_the_limit_only_the_invoice_finance_released_leaves_its_payment(ledger: Session) -> None:
    # Given the same two invoices, small, and Finance signing alone with no co-signer
    finance, _, _ = _world(ledger)
    _, x = _two_suppliers(ledger)
    ledger.execute(text("update invoice set approved_by = :u where no = :n"), {"u": str(finance), "n": x})
    y_po, y = _second_invoice(ledger)
    ledger.execute(text("update po_approval_step set acted_by = 'U1' where po_no = :p"), {"p": y_po})
    for no in (x, y):
        _due_on(ledger, no, date(2026, 11, 12))
    ledger.commit()

    # When Finance plans the run, then only X leaves; Y is paid in a payment worked out again without X
    result = runs.propose_run(ledger, date(2026, 11, 6), finance, invoice_nos=[x, y])
    assert runs.run_invoices(ledger, result["run"]) == [y]
    assert [r["item"] for r in result["left_out"]] == [x]
    assert (
        ledger.execute(text("select reference from payment where run_no = :r"), {"r": result["run"]}).scalar_one() == y
    )


def test_the_file_takes_out_an_item_whose_signers_are_no_longer_independent(ledger: Session, outbox: Outbox) -> None:
    # Given a run Finance approved alone
    finance, _, _ = _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance, invoice_nos=[inv_no])
    assert _approve(ledger, outbox, run_no, finance)["status"] == "approved"

    # When Finance turns out to have released the invoice before the file is made
    ledger.execute(text("update invoice set approved_by = :u where no = :n"), {"u": str(finance), "n": inv_no})
    ledger.commit()

    # Then the file is refused: the item left and nothing is left to pay
    with pytest.raises(InvoiceError, match="nothing was left to pay"):
        runs.generate_file(ledger, run_no, finance)
    ledger.rollback()


def _supplier_debit_note(db_: Session, finance: int, ap: int) -> str:
    """S1's own debit note of Rs 40,000, entered by AP and approved by Finance: it adds to what S1 is paid."""
    db_.execute(
        text(
            "insert into invoice (no, type, issuer, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, "
            "received_on, taxable, total, status, payment_block, entered_by, kind) values ('SDN-1', 'debit_note', "
            "'supplier', 'S1', 'SDN-1', 'SDN-1', '2026-11-02', '2026-27', '2026-11-02', :t, :t, 'received', 'none', "
            ":e, 'non_po')"
        ),
        {"t": D("40000.00"), "e": str(ap)},
    )
    db_.commit()
    notes.approve(db_, "SDN-1", finance)
    return "SDN-1"


def test_a_supplier_debit_note_finance_approved_brings_the_manager_in_below_the_limit(
    ledger: Session, outbox: Outbox
) -> None:
    # Given an S1 bill due, S1's debit note of Rs 40,000 that Finance approved, and Apex's co-sign row
    finance, manager, ap = _world(ledger)
    _cosign_rule(ledger)
    bill = _bill(ledger, "PI-DN", D("1000.00"))
    note = _supplier_debit_note(ledger, finance, ap)
    assert ledger.execute(text("select approved_by from invoice where no = :n"), {"n": note}).scalar_one() == (
        _finance_code(ledger)
    )

    # When Finance plans a run below the limit
    run_no = _propose(ledger, finance, invoice_nos=[bill])

    # Then the note is paid in the run, and the Manager signs too
    assert _total(ledger, run_no) == D("41000.00")
    assert _steps(ledger, run_no) == [(1, "fin_head"), (2, "md")]
    _approve(ledger, outbox, run_no, finance)
    assert _approve(ledger, outbox, run_no, manager)["status"] == "approved"
    assert any(e[0] == "invoice_approver+payer" for e in _exceptions(ledger, run_no))


def test_without_a_co_signer_the_debit_note_finance_approved_is_left_out_and_stays_out(
    ledger: Session, outbox: Outbox
) -> None:
    # Given the same bill and note, and no co-sign row
    finance, _, ap = _world(ledger)
    bill = _bill(ledger, "PI-DN", D("1000.00"))
    note = _supplier_debit_note(ledger, finance, ap)

    # When Finance plans the run alone
    result = runs.propose_run(ledger, date(2026, 11, 6), finance, invoice_nos=[bill])

    # Then only the bill is paid, the note is left out with the reason, and approving it does not bring the note back
    assert [r["item"] for r in result["left_out"]] == [note]
    assert "approved the invoice and approves this run" in result["left_out"][0]["reason"]
    assert _total(ledger, result["run"]) == D("1000.00")
    assert _approve(ledger, outbox, result["run"], finance)["status"] == "approved"
    assert _total(ledger, result["run"]) == D("1000.00")
    assert runs.generate_file(ledger, result["run"], finance).count("\n") == 2


# ---- 2b. every duty holder ----------------------------------------------------------------------------------------


def test_a_combined_line_names_the_requester_and_approver_of_each_request_it_buys_for(ledger: Session) -> None:
    # Given an invoice line whose order line buys for its requests through po_line_source only (0259)
    _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    request_no = _request_of(ledger, inv_no)
    ledger.execute(text("update po_line set request_no = null"))
    ledger.execute(text("update request set requester = 'U7' where no = :r"), {"r": request_no})
    ledger.execute(
        text(
            "insert into approval_step (request_no, round, step, role, approver, status, acted_by) "
            "values (:r, 9, 1, 'manager', 'U9', 'approved', 'U9')"
        ),
        {"r": request_no},
    )
    ledger.commit()
    assert ledger.execute(text("select count(*) from po_line_source where request_no = :r"), {"r": request_no}).scalar()

    # Then the request's requester and approver are on the item
    people = runs._item_people(ledger, invoice_no=inv_no)  # noqa: SLF001
    assert "U7" in people["requester"] and "U9" in people["request_approver"]


def test_whoever_submitted_the_order_is_one_of_its_makers(ledger: Session) -> None:
    # Given Finance's login submitted the order (an audit row, as orders/workflow.py reads it)
    finance, _, _ = _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    audit.record(ledger, user(finance), "po.submit", "po", _po_of(ledger, inv_no))
    ledger.commit()

    # Then Finance made the order, and alone may not pay it
    people = runs._item_people(ledger, invoice_no=inv_no)  # noqa: SLF001
    assert _finance_code(ledger) in people["po_maker"]


def test_who_sent_the_bank_details_link_is_tied_and_may_not_verify_the_account(ledger: Session) -> None:
    # Given Finance sent S1 a bank-details link after a payment and the supplier answered with a new account
    finance, _, _ = _world(ledger)
    bill = _bill(ledger, "PI-LINK", D("1000.00"))
    run_no = _propose(ledger, finance, invoice_nos=[bill])
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    candidate = ledger.execute(
        text(
            "insert into supplier_bank_candidate (supplier_code, account_no, ifsc, submitted_by, channel, reason, "
            "status) values ('S1', '556677889900', 'ICIC0000456', 'supplier', 'portal', 'returned payment', 'pending') "
            "returning id"
        )
    ).scalar_one()
    ledger.execute(
        text(
            "insert into bank_details_link (invoice_no, payment_no, supplier_code, sent_to, asked_by, issued_at, "
            "expires_at, used_at, candidate_id) values (:i, :p, 'S1', 's1@x.example', :u, now(), now() + interval "
            "'1 day', now(), :c)"
        ),
        {"i": bill, "p": pay_no, "u": str(finance), "c": candidate},
    )
    ledger.commit()

    # Then Finance may not make it live
    with pytest.raises(suppliers.SupplierError, match="segregation of duties") as refused:
        suppliers.verify_candidate(ledger, ledger.info["slug"], "S1", candidate, finance, "cancelled_cheque")
    assert refused.value.status == 403
    ledger.rollback()

    # And once it is live (made so by someone else), Finance is a bank changer on S1's invoices
    ledger.execute(text("update supplier_bank_candidate set status = 'live' where id = :c"), {"c": candidate})
    ledger.commit()
    assert _finance_code(ledger) in runs._item_people(ledger, invoice_no=bill)["bank"]  # noqa: SLF001


def test_an_earlier_releaser_stays_tied_after_a_later_release_overwrites_the_invoice(ledger: Session) -> None:
    # Given Finance released one hold (match row) and U9 approved a step, and the invoice now names someone else
    finance, _, _ = _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    ledger.execute(
        text(
            "insert into match_result (invoice_no, result, reason_codes, reasons, resolved_by, resolved_at) "
            "values (:n, 'blocked', 'qty', array['qty'], :u, now())"
        ),
        {"n": inv_no, "u": str(finance)},
    )
    ledger.execute(
        text(
            "insert into invoice_approval_step (invoice_no, step, role, approver, status, acted_by) "
            "values (:n, 1, 'finance', 'U9', 'approved', 'U9')"
        ),
        {"n": inv_no},
    )
    ledger.execute(text("update invoice set approved_by = 'U2' where no = :n"), {"n": inv_no})
    ledger.commit()

    # Then all three approved it
    assert runs._item_people(ledger, invoice_no=inv_no)["invoice"] >= {_finance_code(ledger), "U9", "U2"}  # noqa: SLF001


# ---- 4. the platform's own rules ----------------------------------------------------------------------------------


def test_on_the_platform_defaults_a_signer_who_approved_the_order_is_joined_by_the_co_signer(
    ledger: Session, outbox: Outbox
) -> None:
    # Given a company on the platform's rows whose procurement head approves every order and alone signs every run
    finance, _, _ = _people(ledger)
    _procurement_signs(ledger)
    approver = ledger.info["flow_logins"]["procurement"]
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    ledger.commit()

    # When a run is planned with no co-signer rule, then the item is left out (the procurement head approved its order)
    with pytest.raises(runs.NothingDue):
        _propose(ledger, finance)
    ledger.rollback()

    # When the company names a co-signer (the director), then the run is the procurement head, then the director
    ledger.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('PYC-01', 'payment_run_cosign', 0, 999999999, 'ANY', 'ANY', 'ANY', 'director', 1, '2024-11-01')"
        )
    )
    ledger.commit()
    run_no = _propose(ledger, finance)
    assert _steps(ledger, run_no) == [(1, "procurement_head"), (2, "director")]
    assert _approve(ledger, outbox, run_no, approver)["status"] == "proposed"
    assert _approve(ledger, outbox, run_no, ledger.info["flow_logins"]["director"])["status"] == "approved"


def test_readiness_warns_when_the_only_run_signer_also_approves_orders_and_no_co_signer_is_named(
    ledger: Session,
) -> None:
    # Given a company whose procurement head approves orders and alone signs runs
    _people(ledger)
    _procurement_signs(ledger)
    people = readiness.People(ledger, ledger.info["slug"])
    on = date(2026, 11, 6)

    # Then readiness warns, until a co-signer rule is in force
    assert any("also approves orders" in w for w in readiness._payment_coverage(ledger, people, on))  # noqa: SLF001
    ledger.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('PYC-01', 'payment_run_cosign', 0, 999999999, 'ANY', 'ANY', 'ANY', 'director', 1, '2024-11-01')"
        )
    )
    ledger.commit()
    assert not any("also approves orders" in w for w in readiness._payment_coverage(ledger, people, on))  # noqa: SLF001


# ---- 5. the monthly review ----------------------------------------------------------------------------------------


def _manager_login(db_: Session) -> int:
    return users.create_user(db_.info["slug"], f"mgr{db_.info['sfx']}@x.example", PASSWORD, "A Manager", "Manager")


def test_the_manager_reads_the_month_and_marks_it_reviewed_and_others_are_refused(
    ledger: Session, outbox: Outbox
) -> None:
    # Given a run Finance signed alone this month, paying a supplier created days ago, an exception and a bank line
    finance, _, _ = _world(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    audit.record(ledger, audit.SYSTEM, "supplier.create", "supplier", "S1", after={"status": "draft"})
    ledger.commit()
    run_no = _propose(ledger, finance, invoice_nos=[inv_no])
    assert _approve(ledger, outbox, run_no, finance)["status"] == "approved"
    month = f"{datetime.now(UTC).astimezone(IST):%Y-%m}"
    first = date(int(month[:4]), int(month[5:]), 1)
    ledger.execute(
        text(
            "insert into bank_statement_line (line_key, row_no, value_date, narration, amount, status, imported_by, "
            "direction) values ('w2s-1', 1, :d, 'UNKNOWN NEFT', 1234.00, 'open', 'test', 'debit')"
        ),
        {"d": first},
    )
    audit.record(ledger, audit.SYSTEM, "sod.exception", "goods_receipt", "GR-X", reason="night shift",
                 after={"pair": "requester+receiver"}, rule_version="SOD-10 v2")  # fmt: skip
    ledger.commit()
    manager = _manager_login(ledger)
    slug = ledger.info["slug"]
    h_manager, h_finance = _headers(slug, manager, "Manager"), _headers(slug, finance, "Finance")

    # When the Manager reads the month
    got = client.get(f"/api/sod-review?month={month}", headers=h_manager)

    # Then the list has each kind, and the month is not over so it cannot be marked yet
    assert got.status_code == 200, got.text
    body = got.json()
    assert [r["run"] for r in body["runs_signed_alone"]] == [run_no]
    assert [r["supplier"] for r in body["new_suppliers_paid"]] == ["S1"]
    assert "created on" in body["new_suppliers_paid"][0]["why"]
    assert [e["record"] for e in body["exceptions"]] == ["GR-X"]
    assert [b["narration"] for b in body["unmatched_bank_lines"]] == ["UNKNOWN NEFT"]
    assert body["reviewed"] is None and body["can_mark"] is False
    assert client.post(f"/api/sod-review/{month}/reviewed", headers=h_manager, json={}).status_code == 422

    # And Finance may neither read nor mark it
    assert client.get(f"/api/sod-review?month={month}", headers=h_finance).status_code == 403
    assert client.post(f"/api/sod-review/{month}/reviewed", headers=h_finance, json={}).status_code == 403

    # When the month is over, the Manager marks it reviewed, once, with an audit row
    previous = business_today() if today_is_pinned() else None
    pin_today(date(first.year + first.month // 12, first.month % 12 + 1, 3))
    try:
        done = client.post(f"/api/sod-review/{month}/reviewed", headers=h_manager, json={"note": "Checked"})
        again = client.post(f"/api/sod-review/{month}/reviewed", headers=h_manager, json={})
    finally:
        pin_today(previous)
    assert done.status_code == 200, done.text
    assert done.json()["reviewed"]["note"] == "Checked" and done.json()["can_mark"] is False
    assert again.status_code == 409
    ledger.rollback()
    row = ledger.execute(
        text("select actor_id, after, reason from audit_event where action = 'sod_review.reviewed' and entity_id = :m"),
        {"m": month},
    ).one()
    assert row[0] == str(manager) and row[1]["runs_signed_alone"] == 1 and row[2] == "Checked"


def test_a_month_is_written_yyyy_mm(ledger: Session) -> None:
    with pytest.raises(sod_review.ReviewError):
        sod_review.bounds("2026-13")
    assert sod_review.bounds("2026-12") == (date(2026, 12, 1), date(2027, 1, 1))
    assert sod_review.bounds("2027-03") == (date(2027, 3, 1), date(2027, 4, 1))


def test_another_company_cannot_read_this_companys_review(ledger: Session) -> None:
    # Given an exception in this company
    audit.record(ledger, audit.SYSTEM, "sod.exception", "goods_receipt", "GR-SECRET", reason="ours",
                 after={"pair": "requester+receiver"})  # fmt: skip
    ledger.commit()
    month = f"{datetime.now(UTC).astimezone(IST):%Y-%m}"
    slug = "sodb" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        other = users.create_user(slug, f"mgr-{slug}@y.example", PASSWORD, "Other Manager", "Manager")
        # When the other company's Manager reads the same month
        got = client.get(f"/api/sod-review?month={month}", headers=_headers(slug, other, "Manager"))
        # Then it sees its own (empty) list only
        assert got.status_code == 200, got.text
        assert got.json()["exceptions"] == []
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def test_the_notice_goes_once_on_the_first_working_day_of_the_month(ledger: Session, outbox: Outbox) -> None:
    # Given a Manager who reviews
    manager = _manager_login(ledger)
    slug = ledger.info["slug"]

    # When the daily check runs on 2 Dec 2026 (a Wednesday, not the first working day) and on 1 Dec, twice
    assert sod_review.notify_due(ledger, slug, date(2026, 12, 2)) == []
    told = sod_review.notify_due(ledger, slug, date(2026, 12, 1))
    assert sod_review.notify_due(ledger, slug, date(2026, 12, 1)) == []

    # Then the Manager is told once about November
    assert manager in told
    title = ledger.execute(
        text("select title from notification where user_id = :u and kind = 'sod_review'"), {"u": manager}
    ).scalar_one()
    assert title == "Segregation review for Nov 2026"


# ---- 6. short-close is judged before GST --------------------------------------------------------------------------


def test_a_short_close_band_compares_the_balance_before_gst() -> None:
    # Given a balance of Rs 22,000 at 18% GST (Rs 25,960 with it)
    line = ShortLine(1, "A", "NOS", D("140"), D("40"), D("0"), D("220"), D("18"), "29", "29")

    facts = short_close_facts([line])

    # Then the value shown keeps GST, and the value the band compares does not
    assert facts.value == D("25960.00")
    assert facts.taxable == D("22000.00")


def test_a_balance_under_the_limit_before_gst_closes_at_once_though_above_it_with_gst(ledger: Session) -> None:
    # Given the short-close rule (automatic to 25,000) and a balance of 22,000 before GST
    ledger.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('SC-01', 'short_close', 0, 25000, 'ANY', 'ANY', 'ANY', 'auto', 1, '2024-11-01'), "
            "('SC-02', 'short_close', 25000.01, 999999999, 'ANY', 'ANY', 'ANY', 'director', 1, '2024-11-01')"
        )
    )
    ledger.commit()
    po_no, _ = _goods(ledger, qty="140", price="220", received="40")

    # When the buyer looks at closing it
    seen = short_close.preview(ledger, po_no)

    # Then the value with GST is above the limit, yet the automatic band applies
    assert D(seen["value"]) > D("25000")
    assert seen["risk"] == "low"


def test_a_balance_above_the_limit_before_gst_waits_and_its_proposal_keeps_the_amount_with_gst(ledger: Session) -> None:
    # Given the short-close rule and a balance of 35,200 before GST
    ledger.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('SC-01', 'short_close', 0, 25000, 'ANY', 'ANY', 'ANY', 'auto', 1, '2024-11-01'), "
            "('SC-02', 'short_close', 25000.01, 999999999, 'ANY', 'ANY', 'ANY', 'director', 1, '2024-11-01')"
        )
    )
    ledger.commit()
    po_no, logins = _goods(ledger, qty="200", price="220", received="40")
    seen = short_close.preview(ledger, po_no)

    # When the buyer asks to close it
    asked = short_close.ask(ledger, None, po_no, logins["keeper"], "Supplier will not deliver the rest")

    # Then it waits for a person, and the proposal's value (what the one-time code limit reads) includes GST
    assert asked["status"] == "waiting_approval"
    value = ledger.execute(text("select value from proposal where id = :p"), {"p": asked["proposal_id"]}).scalar_one()
    assert D(value) == D(seen["value"]) > D("35200.00")


# ---- 7. Apex as `demo reset` and `demo populate` leave it, on 4 Dec ------------------------------------------------

REVIEW_DAY = date(2026, 12, 4)


@dataclass
class Apex:
    slug: str
    db: Session
    result: demo_cases.Populated


@pytest.fixture(scope="module")
def apex(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Apex]:
    folder = tmp_path_factory.mktemp("apex-sod")
    slug = "apexs" + uuid.uuid4().hex[:8]
    previous_day = business_today() if today_is_pinned() else None
    previous_send = mail.send_email
    mail.send_email = lambda to, subject, body, **kw: str(kw.get("message_id"))
    try:
        pin_today(REVIEW_DAY)
        demo.reset_company(demo.company("apex"), folder / "dataset", credentials=None, slug=slug)
        result = demo_cases.populate(slug)
        with Session(routing.engine_for(slug)) as db_:
            yield Apex(slug, db_, result)
    finally:
        mail.send_email = previous_send
        pin_today(previous_day)
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _as(c: TestClient, login: str) -> dict[str, str]:
    signed = c.post("/api/auth/login", json={"email": f"{login}@apexpumps.example", "password": demo.DEV_PASSWORD})
    assert signed.status_code == 200, signed.text
    return {"Authorization": "Bearer " + signed.json()["access_token"]}


@pytest.mark.shipped_demo
def test_apex_rules_change_on_1_dec_with_the_run_limit(apex: Apex) -> None:
    # Given Apex as demo reset leaves it
    db_ = apex.db
    nov, dec = date(2026, 11, 30), date(2026, 12, 1)

    # Then until 30 Nov the history's rule holds, and from 1 Dec the 12 Dec design
    before, after = sod_rules.rules_on(db_, nov), sod_rules.rules_on(db_, dec)
    assert (before[("request_approver", "payer")].mode, before[("requester", "receiver")].mode) == ("block", "block")
    assert after[("request_approver", "payer")].mode == "allowed_logged"
    assert after[("requester", "receiver")].label == "SOD-10 v2" and after[("requester", "receiver")].mode == (
        "allowed_logged"
    )
    assert after[("po_approver", "payer")].mode == after[("invoice_approver", "payer")].mode == "needs_independent"
    # and the run rows: Finance alone to Rs 5,00,000.00, the Manager too from a paisa above, PAY-C1 from 1 Dec
    assert approval_rules.find_rule(db_, "payment_run", D("500000.00"), dec).roles == ("finance",)
    assert approval_rules.find_rule(db_, "payment_run", D("500000.01"), dec).roles == ("finance", "manager")
    assert approval_rules.find_rule(db_, "payment_run", D("500000.01"), nov).roles == ("finance",)
    assert approval_rules.find_rule(db_, runs.COSIGN, D("500000.00"), dec).roles == ("manager",)
    assert approval_rules.find_rule(db_, runs.COSIGN, D("500000.01"), dec).roles == ("manager",)
    with pytest.raises(approval_rules.ApprovalRuleError):
        approval_rules.find_rule(db_, runs.COSIGN, D("500000.00"), nov)


@pytest.mark.shipped_demo
def test_apex_operations_raises_the_price_hold_request_and_the_buyer_decides_it(apex: Apex) -> None:
    # Given the populated Apex on 4 Dec and its price hold
    assert apex.result.stopped is None, apex.result.stopped
    invoice_no = apex.result.cases["Supplier billed eight percent above the order"]
    raised_by = apex.db.execute(
        text(
            "select o.designation from invoice_line il join po p on p.no = il.po_no join request q on q.no = "
            "p.request_no join org_user o on o.code = q.requester where il.invoice_no = :n limit 1"
        ),
        {"n": invoice_no},
    ).scalar_one()
    assert raised_by == "Operations"

    # When Finance opens the invoice
    previous = business_today() if today_is_pinned() else None
    pin_today(REVIEW_DAY)
    try:
        with TestClient(app) as c:
            page = c.get(f"/api/invoices/{invoice_no}", headers=_as(c, "finance")).json()
    finally:
        pin_today(previous)

    # Then accepting the price is the Buyer's, under VAR-01 v2
    accept = next(w for w in page["ways_to_clear"] if w["way"] == "accept_price")
    assert "Neha Kulkarni" in accept["decides"] and "Buyer" in accept["decides"]
    assert "VAR-01" in accept["rule"] and "2" in accept["rule"]
    # and Operations received what it asked for with a reason, logged under SOD-10 v2
    po_no = apex.db.execute(
        text("select po_no from invoice_line where invoice_no = :n limit 1"), {"n": invoice_no}
    ).scalar_one()
    logged = apex.db.execute(
        text(
            "select e.reason, e.rule_version from audit_event e join goods_receipt g on g.no = e.entity_id "
            "where e.action = 'sod.exception' and g.po_no = :p"
        ),
        {"p": po_no},
    ).all()
    assert logged and logged[0][1] == "SOD-10 v2" and logged[0][0]


@pytest.mark.shipped_demo
def test_apex_finance_checks_a_new_supplier_and_the_manager_activates_it(apex: Apex) -> None:
    # Given an Apex supplier back to a draft nobody has checked, registered by the Buyer
    db_ = apex.db
    code = db_.execute(text("select code from supplier where status = 'active' order by code desc limit 1")).scalar()
    buyer = db_.execute(text("select code from org_user where designation = 'Buyer'")).scalar_one()
    db_.execute(
        text(
            "update supplier set status = 'draft', identity_checked_at = null, identity_checked_by = null, "
            "registered_by = :b where code = :c"
        ),
        {"b": buyer, "c": code},
    )
    doc = db_.execute(
        text(
            "insert into document (doc_type, filename, content_type, size, sha256, storage_key, linked_type, linked_id) "
            "values ('pan', 'pan.pdf', 'application/pdf', 1, 'x', :k, 'supplier', :c) returning id"
        ),
        {"c": code, "k": uuid.uuid4().hex},
    ).scalar_one()
    db_.commit()

    previous = business_today() if today_is_pinned() else None
    pin_today(REVIEW_DAY)
    try:
        with TestClient(app) as c:
            finance, manager = _as(c, "finance"), _as(c, "manager")
            # When Finance checks its identity
            body = {"method": "pan_and_gstin_online", "document_ids": [doc], "note": "PAN and GSTIN checked online"}
            checked = c.post(f"/api/vendors/{code}/identity-check", json=body, headers=finance)
            # and the Manager activates it
            activated = c.post(f"/api/suppliers/{code}/activate", json={"reason": "Checks done"}, headers=manager)
    finally:
        pin_today(previous)

    # Then both succeed and the supplier is live
    assert checked.status_code == 200, checked.text
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "active"


@pytest.mark.shipped_demo
def test_apex_profile_carries_the_rows_it_loads(apex: Apex) -> None:
    # Given the Apex profile and the company the reset made
    profile = yaml.safe_load((REPO_ROOT / "datagen" / "catalog" / "apex" / "company.yaml").read_text(encoding="utf-8"))
    rows = list(csv.DictReader(str(profile["sod_rules"]).strip().splitlines()))

    # Then every row is in the company, and the Manager may review while Finance may check suppliers
    loaded = {(str(r[0]), int(r[1])) for r in apex.db.execute(text("select code, version from sod_rule"))}
    assert loaded == {(r["code"], int(r["version"])) for r in rows}
    held = {
        (str(r[0]), str(r[1]))
        for r in apex.db.execute(
            text("select role, action from role_permission where action in ('sod.review', 'supplier.verify_docs')")
        )
    }
    assert ("Manager", "sod.review") in held and ("Finance", "supplier.verify_docs") in held


@pytest.mark.shipped_demo
def test_apex_a_manager_approved_request_is_paid_with_finance_from_1_dec_not_before(apex: Apex) -> None:
    # Given an Apex invoice whose request the Manager approved and on which Finance holds no duty
    db_ = apex.db
    manager = db_.execute(text("select code from org_user where designation = 'Manager'")).scalar_one()
    finance = db_.execute(text("select code from org_user where designation = 'Finance'")).scalar_one()
    found = None
    for (no,) in db_.execute(
        text(
            "select distinct il.invoice_no from invoice_line il join po_line pl on pl.po_no = il.po_no "
            "and pl.line_no = il.po_line_no join approval_step s on s.request_no = pl.request_no "
            "where s.status = 'approved' and s.acted_by = :m order by il.invoice_no"
        ),
        {"m": manager},
    ):
        people = runs._item_people(db_, invoice_no=str(no))  # noqa: SLF001 - the payer check of every run
        if not any(finance in holders for holders in people.values()):
            found = people
            break
    assert found is not None and manager in found["request_approver"]
    steps = [{finance}, {manager}]

    # Then from 1 Dec Finance is the independent signer of an 8 lakh run, and until 30 Nov the item was left out
    assert runs._verdict(db_, found, steps, sod_rules.rules_on(db_, REVIEW_DAY)) is None  # noqa: SLF001
    assert runs._verdict(db_, found, steps, sod_rules.rules_on(db_, date(2026, 11, 30))) is not None  # noqa: SLF001
    assert approval_rules.find_rule(db_, "payment_run", EIGHT_LAKH, REVIEW_DAY).roles == ("finance", "manager")
