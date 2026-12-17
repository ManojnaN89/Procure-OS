"""The buyer's decision on what a supplier changed in a round (owner, 14 and 15 Dec): delivery or payment terms, a higher
price than its standing quote, or an answer by email whose sender could not be confirmed.

Every supplier change to price or terms needs the buyer to accept it. Such an answer is held on its counter-offer
(sourcing/negotiations.py `_hold`: its prices and terms, no quote revision), so the supplier's earlier quote stays the
standing one and the target and walk-away do not move. Accepting enters the revision under the buyer's login with the
supplier's prices and terms, as an entered quote would (a higher price needs the buyer's reason); rejecting leaves the
supplier's last quote as it was. Both are audit rows and neither can be undone: the supplier would have to be asked again.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.platform import audit, emails, permissions
from p2p.platform.sod import Actor
from p2p.sourcing import negotiation_terms as terms_of
from p2p.sourcing import negotiations


def terms_words(held: dict[str, Any]) -> str:
    """'price 530.00 (was 518.00) on item 1, delivery 21 days (was 14)': what the supplier asks for, for the buyer."""
    parts = [f"price {r['now']} (was {r['was']}) on item {line}" for line, r in (held.get("rises") or {}).items()]
    if held.get("delivery_days") is not None:
        was = held.get("was_delivery_days") or []
        parts.append(
            f"delivery {held['delivery_days']} days" + (f" (was {', '.join(str(d) for d in was)})" if was else "")
        )
    if held.get("payment_days") is not None:
        was_days = held.get("was_payment_days")
        parts.append(f"payment {held['payment_days']} days" + (f" (was {was_days})" if was_days is not None else ""))
    if held.get("unverified"):
        if not parts:
            parts.append(
                "to keep its price" if held.get("action") == "decline"
                else "prices " + ", ".join(f"item {line} {price}" for line, price in held["prices"].items())
            )  # fmt: skip
        parts.append("(email, sender not confirmed)")
    return ", ".join(parts).replace(", (email", " (email")


def tell_supplier(db: Session, no: str, offer: Any, decision: str, quote_no: str | None) -> None:
    """Mail the supplier the buyer's decision on what it changed (to its registered address, as a counter-offer is sent;
    never the buyer's private note). Queued with the decision: the caller commits, then sends."""
    held = offer["proposed_terms"]
    address = db.execute(
        text("select email from rfq_supplier where rfq_no = :n and supplier_code = :s"),
        {"n": no, "s": offer["supplier_code"]},
    ).scalar()
    if not address or held.get("action") == "decline":
        return  # no address to write to, or the supplier only kept its price: nothing was changed to decide on
    asked = terms_words({**held, "unverified": False})
    if decision == "accept":
        verdict, body = (
            "accepted",
            f"We accept the change you asked for on {no}: {asked}. It replaces your earlier quote ({quote_no}).",
        )
    else:
        verdict, body = (
            "not accepted",
            (
                f"We cannot accept the change you asked for on {no}: {asked}. Your earlier quote stands as it was. "
                "If you want to change it, reply with a revised quote."
            ),
        )
    emails.send_linked_email(
        db, str(address), f"[Counter-offer round {offer['round']}] {no}: your changed terms were {verdict}", body,
        linked_type="rfq", linked_ref=no, supplier_code=str(offer["supplier_code"]),
    )  # fmt: skip


def decide(
    db: Session, no: str, offer_id: int, decision: Literal["accept", "reject"], note: str, actor: Actor, now: datetime
) -> str | None:
    """Accept or reject a held change. Returns the quote revision made by an acceptance."""
    if actor.kind != "user":
        raise negotiations.NegotiationError("A buyer must decide on a supplier's change.", 403)
    rfq = negotiations.locked_rfq(db, no)
    permissions.need(db, int(actor.id), "rfq.send", location=rfq["delivery_location"])
    offer = db.execute(
        text("select * from rfq_counter_offer where id = :i and rfq_no = :n for update"), {"i": offer_id, "n": no}
    ).mappings().first()  # fmt: skip
    if offer is None:
        raise negotiations.NegotiationError("Counter-offer not found.", 404)
    held = offer["proposed_terms"]
    if held is None:
        raise negotiations.NegotiationError("This counter-offer has no change of terms to decide.")
    if offer["terms_decision"] is not None:
        raise negotiations.NegotiationError(f"This change was already {offer['terms_decision']}.")
    if decision == "reject" and negotiations.held_unverified(offer):
        # the sender was never confirmed, so the supplier has not answered: the offer stays open for its own answer
        negotiations.reopen(
            db, no, offer, actor, "rfq.counter_offer.terms_reject", note or "Not accepted: sender not confirmed"
        )
        return None
    quote_no = None
    if decision == "accept" and held.get("rises") and not note.strip():
        raise negotiations.NegotiationError(
            "Say why the higher price is accepted: it replaces the supplier's quote.", 422
        )
    if decision == "accept" and held.get("action") != "decline":
        negotiations.not_awarded(db, no, offer["targets"])
        base = negotiations.base_quote(db, no, offer["supplier_code"])
        if base["no"] != offer["base_quote_no"]:
            raise negotiations.NegotiationError("The supplier has a newer quote. Ask for a fresh counter-offer.")
        terms = terms_of.Terms(held["delivery_days"], held["payment_days"], held["payment_code"])
        prices = {int(line): Decimal(price) for line, price in held["prices"].items()}
        quote_no = negotiations.enter_revision(
            db, no, base, prices, actor, now, now.astimezone(IST).date(), None, None, offer["response_email_id"], None,
            by_buyer=True, terms=terms,
        )  # fmt: skip
    db.execute(
        text(
            "update rfq_counter_offer set terms_decision = :d, terms_decided_by = :by, terms_decided_at = :at, "
            "terms_decision_note = :note, response_quote_no = :q where id = :i"
        ),
        {"d": "accepted" if decision == "accept" else "rejected", "by": f"user:{actor.id}", "at": now,
         "note": note or None, "q": quote_no, "i": offer_id},
    )  # fmt: skip
    audit.record(
        db, actor, f"rfq.counter_offer.terms_{decision}", "rfq", no, reason=note or None,
        after={"id": offer_id, "round": offer["round"], "supplier": offer["supplier_code"], "quote": quote_no,
               "terms": terms_words(held)},
    )  # fmt: skip
    tell_supplier(db, no, offer, decision, quote_no)
    return quote_no
