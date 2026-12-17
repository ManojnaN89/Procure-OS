"""The role home boards (Operations, Buyer, Manager, Finance, Admin), one module each, all drawn in the same frame:
a headline (or none), four key figures, the ranked queue, recommendations, one or two charts and "Coming up"
(`coming.py`). Read only."""

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.words import place_words
from p2p.platform import reference, routing
from p2p.platform.boards import admin, buying, coming, finance, manager, operations
from p2p.platform.boards.common import Env, existing_work, merged, ranked
from p2p.platform.read_memo import reading_once
from p2p.platform.rows import rows as _rows

BOARDS: dict[str, Callable[[Env], dict[str, Any]]] = {
    "operations": operations.board,
    "buyer": buying.board,
    "manager": manager.board,
    "finance": finance.board,
    "admin": admin.board,
}


OWN_QUEUE = {"manager"}  # one list for the Manager: the approval inbox, so its count is the inbox count


def places(db: Session) -> list[str]:
    """The company's plants by display name for the date line."""
    return [
        place_words(str(r["name"])) for r in _rows(db, "select name from location where type = 'plant' order by code")
    ]


def build(db: Session, ctx: routing.TenantContext, board: str) -> dict[str, Any]:
    env = Env(db, ctx, business_today(), reference.company_calendar(db))
    with reading_once(db):  # a board only reads: what its parts ask for again (rules, documents, scores) is read once
        drawn = BOARDS[board](env)
        if board in OWN_QUEUE:  # the board's own rows are the whole queue, in the order the board gave
            rows = drawn.pop("rows")
        else:  # the administrator's board keeps to configuration; Finance's rows already name every run, hold and new invoice
            rows = ranked(merged(drawn.pop("rows"), existing_work(env, sections=board not in ("admin", "finance"))))
        queue = [row.wire() for row in rows]
        return {
            "board": board,
            "as_of": env.today.isoformat(),
            "places": places(db),
            **drawn,
            "queue": queue,
            "coming_up": coming.coming_up(
                env, board, queue
            ),  # future things that will come to this person, nothing else
        }
