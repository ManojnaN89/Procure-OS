"""A team of five (Narmada): one person holds several jobs, and the five duties of a purchase still differ per case."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import ClassVar

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import _goods, _invoice, _row, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - the store fixture builds on it
from test_receiving import TODAY, _receive, _sent, store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.platform import demo, readiness
from p2p.platform.sod import user
from p2p.receiving import goods
from p2p.suppliers import portal

D = Decimal


def _setting(shop_: Session, key: str, value: str) -> None:
    shop_.execute(
        text("insert into org_setting (key, value) values (:k, :v) on conflict (key) do update set value = :v"),
        {"k": key, "v": value},
    )
    shop_.commit()


# ---- logins: every job a person holds is a role -----------------------------------------------------------------


def test_given_a_person_with_one_job_in_a_large_company_when_logins_are_made_then_nothing_is_added() -> None:
    assert demo.extra_roles({"requester", "buyer"}) == []
    assert demo.extra_roles({"requester"}) == []


def test_given_operations_with_four_jobs_when_logins_are_made_then_each_job_is_a_role() -> None:
    held = {"requester", "planner", "store", "quality"}

    assert demo.login_role(held) == "Store"
    assert demo.extra_roles(held) == ["Quality", "Planner", "Requester"]


def test_given_a_small_team_when_the_buyer_also_asks_then_the_buyer_is_a_requester_too() -> None:
    assert demo.extra_roles({"buyer", "requester"}, combined=True) == ["Requester"]
    assert demo.extra_roles({"admin"}, combined=True) == []  # the administrator stays administrator only


# ---- receiving: the buyer may book a receipt when the company says so, never inspect ------------------------------


def test_given_the_setting_off_when_the_orders_buyer_receives_then_it_is_refused(
    store: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, logins = _sent(store)
    store.execute(text("update po set buyer = 'U3'"))  # the person behind logins["stores"]
    store.commit()

    with pytest.raises(goods.ReceiptError, match="the buyer who ordered cannot also receive the goods"):
        _receive(store, po_no, "10", user=logins["stores"])


def test_given_buyer_may_receive_when_the_orders_buyer_receives_then_the_receipt_is_posted(
    store: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    po_no, logins = _sent(store)
    store.execute(text("update po set buyer = 'U3'"))
    store.commit()
    _setting(store, goods.BUYER_MAY_RECEIVE, "true")

    done = _receive(store, po_no, "10", user=logins["stores"])

    assert done.accepted == {1: D("10")}


def test_given_buyer_may_receive_when_the_orders_buyer_inspects_then_it_is_still_refused(
    store: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    store.execute(text("update item set inspection_required = true where code = 'A'"))
    store.commit()
    po_no, logins = _sent(store)
    gr = _receive(store, po_no, "10", user=1).no
    store.execute(text("update po set buyer = 'U3'"))
    store.commit()
    _setting(store, goods.BUYER_MAY_RECEIVE, "true")

    with pytest.raises(goods.ReceiptError, match="the buyer who ordered cannot also inspect the goods"):
        goods.inspect(store, gr, [goods.Decision(1, D("10"), D("0"))], logins["stores"], as_of=TODAY)


# ---- invoices: a clean match approved by the rule leaves the finance person free to pay ---------------------------


def test_given_the_default_when_an_invoice_matches_then_the_person_who_entered_it_approved_it(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    po_no, _ = _goods(ledger)

    done = _invoice(ledger, po_no, user=7)

    assert done.status == "approved" and _row(ledger, done.no)["approved_by"] == "7"


def test_given_clean_match_approver_rule_when_an_invoice_matches_then_the_rule_approved_it(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    _setting(ledger, "clean_match_approver", "rule")
    po_no, _ = _goods(ledger)

    done = _invoice(ledger, po_no, user=7)

    row = _row(ledger, done.no)
    assert (done.status, row["approved_by"], row["entered_by"]) == ("approved", None, "7")


# ---- the supplier portal opens when a supplier is activated -------------------------------------------------------


def _contact(shop_: Session) -> str:
    """S1's primary contact, in upper case as a person may have typed it."""
    shop_.execute(text("update supplier_contact set email = upper(email) where supplier_code = 'S1' and is_primary"))
    shop_.commit()
    return str(
        shop_.execute(
            text("select lower(email) from supplier_contact where supplier_code = 'S1' and is_primary")
        ).scalar_one()
    )


def test_given_the_setting_off_when_a_supplier_is_activated_then_no_portal_login_is_made(store: Session) -> None:  # noqa: F811
    _contact(store)

    assert portal.open_on_activation(store, "S1", user(1), datetime.now(UTC)) is None


def test_given_portal_on_activation_when_a_supplier_is_activated_then_its_primary_contact_may_sign_in_once(
    store: Session,  # noqa: F811
) -> None:
    email = _contact(store)
    _setting(store, portal.PORTAL_ON_ACTIVATION, "true")

    made = portal.open_on_activation(store, "S1", user(1), datetime.now(UTC))
    again = portal.open_on_activation(store, "S1", user(1), datetime.now(UTC))
    store.commit()

    assert made is not None and again is None
    row = store.execute(text("select canonical_email, enabled from supplier_portal_user")).one()
    assert tuple(row) == (email, True)
    assert (
        store.execute(text("select count(*) from audit_event where action = 'supplier_portal.membership'")).scalar_one()
        == 1
    )


# ---- readiness: four people are enough when the match rule approves clean invoices -------------------------------


class _People:
    """Who holds each duty's permission: Operations 1, Buyer 2, Manager 3, Finance 4."""

    HOLDERS: ClassVar[dict[str, set[int]]] = {
        "request.create": {1, 2},
        "request.approve": {3},
        "grn.create": {1, 2},
        "invoice.approve": {3, 4},
        "payment.approve": {3, 4},
    }

    def holding(self, action: str) -> set[int]:
        return self.HOLDERS[action]

    def names_of(self, ids: set[int]) -> str:
        return ", ".join(str(i) for i in sorted(ids))


def test_given_four_working_people_when_a_person_approves_invoices_then_five_duties_cannot_be_kept_apart() -> None:
    problems = readiness._duties(_People())  # type: ignore[arg-type]

    assert problems and "no five different people" in problems[0]


def test_given_four_working_people_when_the_match_rule_approves_invoices_then_the_duties_can_be_kept_apart() -> None:
    assert readiness._duties(_People(), match_rule_approves=True) == []  # type: ignore[arg-type]
