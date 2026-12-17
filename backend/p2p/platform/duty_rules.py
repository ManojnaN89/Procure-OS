"""What a set of jobs lets one person do on the same case, in the words of the rules in force (owner, 12 Dec).

The Users and roles screen shows it while jobs are ticked. Which duties a job holds comes from the permissions the
company gave the job; what a pair of duties may be (never, only with an independent signer, or with a reason logged)
comes from `sod_rule` as of the day, so a company's own rows decide.
"""

from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import sod_rules

# the permission that makes a person hold each duty a pair can name
DUTY_ACTIONS: dict[str, tuple[str, ...]] = {
    "requester": ("request.create",),
    "request_approver": ("request.approve",),
    "po_maker": ("po.create",),
    "po_approver": ("po.approve",),
    "receiver": ("grn.create",),
    "invoice_approver": ("invoice.approve",),
    "advance_requester": ("advance.request",),
    sod_rules.PAYER: ("payment.approve", "payment.record"),
}
DUTY_WORDS = {
    "requester": "asking for the goods",
    "request_approver": "approving the request",
    "po_maker": "making the order",
    "po_approver": "approving the order",
    "receiver": "receiving the goods",
    "invoice_approver": "approving the invoice",
    "advance_requester": "asking for the advance",
    sod_rules.PAYER: "signing the payment",
}
MODE_WORDS = {
    sod_rules.BLOCK: "never allowed for one person",
    sod_rules.NEEDS_INDEPENDENT: "one person may, but each payment also needs a signer with no link to the case",
    sod_rules.ALLOWED_LOGGED: "one person may, with a reason logged; each use is on the Manager's monthly review",
}


def pair_words(rule: sod_rules.Rule) -> str:
    first = DUTY_WORDS[rule.duty_a]
    return f"{first[0].upper()}{first[1:]} and {DUTY_WORDS[rule.duty_b]}: {MODE_WORDS[rule.mode]}."


def duties_of(actions: set[str]) -> list[str]:
    return [duty for duty, needs in DUTY_ACTIONS.items() if actions & set(needs)]


def listing(db: Session, on: date) -> dict[str, Any]:
    """The duties each job holds, and every pair the platform checks with the rule in force for it."""
    by_role: dict[str, set[str]] = {}
    for role, action in db.execute(text("select role, action from role_permission")):
        by_role.setdefault(role, set()).add(action)
    rules = sod_rules.rules_on(db, on)
    return {
        "duties": {role: duties_of(actions) for role, actions in sorted(by_role.items())},
        "pairs": [
            {
                "a": a,
                "b": b,
                "mode": rule.mode,
                "rule": rule.label,
                "words": pair_words(rule),
            }
            for (a, b), rule in rules.items()
            if a in DUTY_WORDS and b in DUTY_WORDS
        ],
    }
