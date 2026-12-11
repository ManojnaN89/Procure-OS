"""Segregation of duties (FR32, owner 12 Dec).

The same person never completes a case alone. Which pairs of duties one person may hold on a case is versioned data
(`sod_rule`, read by `platform/sod_rules.py`); at a payment run every item needs at least one signer who holds none of
its duties. The hard blocks below are code: no rule or setting relaxes them. An agent counts as the actor it is
configured to act as, so an agent working for a user does not get around the rule.
"""

from collections.abc import Mapping
from dataclasses import dataclass

DUTIES = ("requester", "approver", "receiver", "invoice_approver", "payer")
# Never relaxed by a rule row or a setting (each is checked where it happens).
HARD_BLOCKS = (
    "approving your own request (approvals/rules.py resolve_chain)",
    "the buyer approving their own order (orders/workflow.py)",
    "entering or asking for a supplier's bank change and verifying it (masters/suppliers.py)",
    "paying to a bank account that is not verified or has a change waiting (invoices/runs.py _bank_ok)",
    "entering an invoice and releasing its hold (invoices/release.py)",
    "receiving goods and inspecting them (receiving/goods.py inspect; only a small team's setting "
    "`receiver_may_inspect` lets the receiver inspect, with an audit row `grn.inspect_by_receiver`)",
    "receiving or inspecting goods and approving or releasing their invoice (invoices/release.py)",
    "one person taking two steps of one payment run, or making it and signing a later step (invoices/runs.py)",
)


class SegregationError(Exception):
    pass


@dataclass(frozen=True)
class Actor:
    kind: str  # user, agent, service or rule
    id: str
    acts_as: str | None = None  # identity of the person or role this actor stands in for, e.g. "user:5"

    @property
    def identity(self) -> str:
        return self.acts_as or f"{self.kind}:{self.id}"


def user(user_id: int) -> Actor:
    return Actor("user", str(user_id))


def check_segregation(case_actors: Mapping[str, Actor], duty: str, actor: Actor) -> None:
    """Raise SegregationError if the actor already holds a different duty in this case."""
    if duty not in DUTIES:
        raise ValueError(f"unknown duty '{duty}'")
    for other, held_by in case_actors.items():
        if other != duty and held_by.identity == actor.identity:
            raise SegregationError(f"{actor.identity} is already the {other} on this case and cannot be the {duty}")
