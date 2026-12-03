"""The role home boards (Operations, Buyer, Manager, Finance, Admin), one module each, all drawn in the same frame:
a headline, four key figures, the ranked queue, recommendations and one or two charts. Read only."""

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.platform import reference, routing
from p2p.platform.boards import admin, buying, finance, manager, operations
from p2p.platform.boards.common import Env, existing_work, merged, ranked, short_place
from p2p.platform.rows import rows as _rows

BOARDS: dict[str, Callable[[Env], dict[str, Any]]] = {
    "operations": operations.board,
    "buyer": buying.board,
    "manager": manager.board,
    "finance": finance.board,
    "admin": admin.board,
}


def places(db: Session) -> list[str]:
    """The company's plants by short name, for the date line ("Vadodara and Hosur")."""
    names = [
        short_place(str(r["name"])) for r in _rows(db, "select name from location where type = 'plant' order by code")
    ]
    return list(dict.fromkeys(names))


def build(db: Session, ctx: routing.TenantContext, board: str) -> dict[str, Any]:
    env = Env(db, ctx, business_today(), reference.calendar_for(db))
    drawn = BOARDS[board](env)
    # the administrator's workspace lists the whole flow; their board keeps to configuration
    rows = ranked(merged(drawn.pop("rows"), existing_work(env, sections=board != "admin")))
    return {
        "board": board,
        "as_of": env.today.isoformat(),
        "places": places(db),
        **drawn,
        "queue": [row.wire() for row in rows],
    }
