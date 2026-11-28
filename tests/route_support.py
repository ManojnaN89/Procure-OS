"""Every HTTP route of the app, flattened, with the permissions its dependencies ask for (the sweeps in
test_read_permissions.py and test_write_audit.py read the app through this)."""

import ast
import inspect
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from p2p.main import app

READS = {"GET"}
WRITES = {"POST", "PUT", "PATCH", "DELETE"}


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    endpoint: Any
    guards: tuple[
        str, ...
    ]  # permission codes asked through Depends(require(...)) or require_any(...)

    @property
    def where(self) -> str:
        return f"{self.endpoint.__module__.split('.')[-1]}.{self.endpoint.__name__}"

    @property
    def key(self) -> str:
        return f"{self.method} {self.path}"


def _calls(dependant: Any) -> Iterator[Any]:
    for sub in dependant.dependencies:
        yield sub.call
        yield from _calls(sub)


def _guards(dependant: Any) -> tuple[str, ...]:
    found: list[str] = []
    for call in _calls(dependant):
        permissions = getattr(
            call, "permissions", None
        )  # set by permissions.require and require_any
        if permissions:
            found.extend(permissions)
    return tuple(found)


def _flat(routes: Any) -> Iterator[Any]:
    for route in routes:
        if hasattr(
            route, "effective_route_contexts"
        ):  # a router included whole (FastAPI 0.16x)
            yield from route.effective_route_contexts()
        else:
            yield route


def all_routes() -> list[Route]:
    found = []
    for route in _flat(app.routes):
        dependant = getattr(route, "dependant", None)
        methods = getattr(route, "methods", None)
        if dependant is None or not methods:
            continue
        guards = _guards(dependant)
        found.extend(
            Route(method, route.path, route.endpoint, guards)
            for method in sorted(methods - {"HEAD", "OPTIONS"})
        )
    return found


def filled(path: str) -> str:
    """The path with a made-up value in every {parameter}: an id for those that look like one, a word otherwise."""
    return re.sub(
        r"\{(\w+)(:[^}]*)?\}",
        lambda m: "1" if m.group(1).endswith("id") or m.group(1) == "version" else "X1",
        path,
    )


# ---- what a route's own code writes -------------------------------------------------------------------------------

_WRITE_SQL = re.compile(
    r"^\s*(insert\s+into|update\s+\w+\s+set|delete\s+from)\b", re.IGNORECASE
)
AUDIT_CALLS = {
    "record",
    "_log",
}  # audit.record(...) and the setup history writer in setup_api.py


def _scan(node: ast.AST) -> tuple[int, bool, set[str]]:
    statements, audits, local_calls = 0, False, set()
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Constant)
            and isinstance(sub.value, str)
            and _WRITE_SQL.match(sub.value)
        ):
            statements += 1
        elif isinstance(sub, ast.JoinedStr) and sub.values:
            head = sub.values[0]
            if (
                isinstance(head, ast.Constant)
                and isinstance(head.value, str)
                and _WRITE_SQL.match(head.value)
            ):
                statements += 1
        elif isinstance(sub, ast.Call):
            func = sub.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            audits = audits or name in AUDIT_CALLS
            if isinstance(func, ast.Name):
                local_calls.add(func.id)
    return statements, audits, local_calls


def direct_writes(endpoint: Any) -> tuple[int, bool]:
    """(SQL write statements written by the handler and the helpers of its own module it calls, whether any of that
    calls an audit writer): a router that writes to the database itself must write its own audit row (rule 4)."""
    module = ast.parse(inspect.getsource(inspect.getmodule(endpoint)))  # type: ignore[arg-type]
    functions = {
        n.name: n
        for n in module.body
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    pending, seen = [endpoint.__name__], set()
    statements, audits = 0, False
    while pending:
        name = pending.pop()
        if name in seen or name not in functions:
            continue
        seen.add(name)
        n, a, calls = _scan(functions[name])
        statements, audits = statements + n, audits or a
        pending.extend(calls)
    return statements, audits
