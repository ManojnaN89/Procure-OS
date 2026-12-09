"""Reading the same fact once for a whole list.

A list that previews the buying route of many lines asks the same questions again and again (the rule in force, a
supplier's documents, a contract's use). Inside `reading_once(db)` the functions marked `@remembered` answer from the
first reading; outside it they read every time, so sourcing itself, which writes between its reads, is unchanged.
The scope is one read-only list: nothing is remembered after it ends.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import Any

from sqlalchemy.orm import Session

_KEY = "read_memo"


@contextmanager
def reading_once(db: Session) -> Iterator[None]:
    """Remember what the marked reads return until the block ends (a block inside another keeps the outer memory)."""
    outer = _KEY in db.info
    db.info.setdefault(_KEY, {})
    try:
        yield
    finally:
        if not outer:
            db.info.pop(_KEY, None)


def remembered[F: Callable[..., Any]](read: F) -> F:
    """Mark a read-only function whose first argument is the session; a call with arguments that cannot be hashed
    (a list) is simply read again."""

    @wraps(read)
    def wrapper(db: Session, *args: Any, **kwargs: Any) -> Any:
        memory = db.info.get(_KEY)
        if memory is None:
            return read(db, *args, **kwargs)
        key = (read.__module__, read.__qualname__, args, tuple(sorted(kwargs.items())))
        try:
            if key not in memory:
                memory[key] = read(db, *args, **kwargs)
        except TypeError:  # not hashable
            return read(db, *args, **kwargs)
        return memory[key]

    return wrapper  # type: ignore[return-value]
