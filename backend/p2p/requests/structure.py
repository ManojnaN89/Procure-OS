"""A request's structure: which cost centres and GL accounts its lines spend, the files that come with it, and the
cost centre a line is charged to when nobody said.

An allocation is a part of a line: a share of it (a quantity or a percentage) charged to a cost centre, a GL account
and/or a project. `formulas/allocations` does the arithmetic — the parts always add up to the line to the paisa, the
last one taking the remainder — and the database refuses a split that does not (migration 0247).

A line with a single allocation keeps that cost centre on the line itself, so every reader that already charges a
line to one cost centre (the order carry, the budget ledger, the screens) keeps working; the allocation rows are the
detail behind it.

Attachments are the existing `document` rows: `linked_type = 'request'` and `linked_id = the request number`.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import allocations as formula
from p2p.formulas.allocations import AllocationError, Part
from p2p.formulas.money import format_inr
from p2p.formulas.words import count
from p2p.platform import audit, permissions
from p2p.platform.sod import Actor

OPEN_FOR_CHANGES = ("draft", "returned")
QTY = Decimal("0.0001")


class StructureError(Exception):
    """The change is not allowed now, or the parts do not add up (see AllocationError for the arithmetic)."""


@dataclass(frozen=True)
class Split:
    """One part of a line, as a person gives it."""

    cost_centre_code: str | None = None
    gl_code: str | None = None
    project_code: str | None = None
    qty: Decimal | None = None
    pct: Decimal | None = None

    @property
    def part(self) -> Part:
        return Part(qty=self.qty, pct=self.pct)

    def as_json(self) -> dict[str, Any]:
        return {
            "cost_centre_code": self.cost_centre_code,
            "gl_code": self.gl_code,
            "project_code": self.project_code,
            "qty": None if self.qty is None else str(self.qty),
            "pct": None if self.pct is None else str(self.pct),
        }


def _request(db: Session, request_no: str) -> dict[str, Any]:
    row = db.execute(text("select * from request where no = :n"), {"n": request_no}).mappings().first()
    if row is None:
        raise StructureError(f"request {request_no} does not exist")
    return dict(row)


def _line(db: Session, request_no: str, line_no: int, *, lock: bool = False) -> dict[str, Any]:
    sql = "select * from request_line where request_no = :n and line_no = :l"
    if lock:
        sql += " for update"
    row = db.execute(text(sql), {"n": request_no, "l": line_no}).mappings().first()
    if row is None:
        raise StructureError(f"{request_no} has no line {line_no}")
    return dict(row)


def _known(db: Session, part: Split, request_scope: tuple[str | None, str | None] | None) -> None:
    """A part must name something that exists: a cost centre, a GL account or a project, and nothing made up."""
    cost_centre, gl_code = part.cost_centre_code, part.gl_code
    if cost_centre is None and gl_code is None and part.project_code is None:
        raise StructureError("an allocation says where it is charged: a cost centre, a GL account or a project")
    if cost_centre is not None:
        row = db.execute(
            text("select active, department_code, location_code from cost_centre where code = :c"), {"c": cost_centre}
        ).first()
        if row is None:
            raise StructureError(f"cost centre {cost_centre} does not exist")
        if not row[0]:
            raise StructureError(f"cost centre {cost_centre} is not active")
        if request_scope is not None:
            department, location = request_scope
            if department is None or row[1] != department:
                raise StructureError(f"cost centre {cost_centre} is not in the request department")
            if location is None or row[2] != location:
                raise StructureError(f"cost centre {cost_centre} is not at the delivery place {location}")
    if gl_code is not None and not db.execute(text("select 1 from gl_account where code = :g"), {"g": gl_code}).first():
        raise StructureError(f"GL account {gl_code} does not exist")


def allocations(db: Session, request_no: str, line_no: int | None = None) -> list[dict[str, Any]]:
    """The allocations of a request (or of one of its lines), in their order, with the money each carries."""
    sql = (
        "select request_no, line_no, seq, cost_centre_code, gl_code, project_code, qty, pct, amount, budget_status, "
        "checked_on from pr_line_allocation where request_no = :n"
    )
    params: dict[str, Any] = {"n": request_no}
    if line_no is not None:
        sql += " and line_no = :l"
        params["l"] = line_no
    return [dict(r) for r in db.execute(text(sql + " order by line_no, seq"), params).mappings()]


def set_line(
    db: Session,
    tenant: str | None,
    request_no: str,
    line_no: int,
    parts: list[Split],
    actor: Actor,
    *,
    reason: str | None = None,
    commit: bool = True,
    restrict_to_request_scope: bool = False,
) -> list[dict[str, Any]]:
    """Charge a line to one place, or split it between several, while it is still a draft (a change after it is
    submitted is a new version, so it has to be returned first). An empty list removes the split.

    The money of each part comes from the line's quantity and estimate; the parts add up to the line to the paisa or
    the change is refused. Pass `commit=False` when the line is part of a larger write. The direct PR form
    restricts cost centres to the request department and delivery place."""
    req = _request(db, request_no)
    if req["status"] not in OPEN_FOR_CHANGES:
        raise StructureError(
            f"request {request_no} is {req['status']}: its allocations can change only while it is a draft or has "
            "been returned for changes (a change after submission is a new version)"
        )
    line = _line(db, request_no, line_no, lock=True)
    request_scope = (
        (req["department_code"], line["delivery_location"] or req["ship_to_location"])
        if restrict_to_request_scope
        else None
    )
    before = allocations(db, request_no, line_no)
    value = formula.line_value(Decimal(str(line["qty"])), line["est_price"])
    if parts:
        seen: set[tuple[str | None, str | None, str | None]] = set()
        for part in parts:
            _known(db, part, request_scope)
            key = (part.cost_centre_code, part.gl_code, part.project_code)
            if key in seen:
                raise StructureError(
                    f"line {line_no} is charged to the same place twice ({part.cost_centre_code or part.gl_code}); "
                    "give one part for each place"
                )
            seen.add(key)
        try:
            amounts = formula.split([p.part for p in parts], Decimal(str(line["qty"])), value)
        except AllocationError as exc:
            raise StructureError(f"line {line_no}: {exc}") from None
    else:
        amounts = []

    db.execute(
        text("delete from pr_line_allocation where request_no = :n and line_no = :l"), {"n": request_no, "l": line_no}
    )
    for seq, (part, amount) in enumerate(zip(parts, amounts, strict=True), start=1):
        db.execute(
            text(
                "insert into pr_line_allocation (request_no, line_no, seq, cost_centre_code, gl_code, project_code, "
                "qty, pct, amount) values (:n, :l, :s, :cc, :gl, :p, :q, :pc, :a)"
            ),
            {
                "n": request_no,
                "l": line_no,
                "s": seq,
                "cc": part.cost_centre_code,
                "gl": part.gl_code,
                "p": part.project_code,
                "q": part.qty,
                "pc": part.pct,
                "a": amount,
            },
        )
    # one part: the line carries it too, so everything that charges a line to one cost centre still reads it
    only = parts[0] if len(parts) == 1 else None
    db.execute(
        text("update request_line set cost_centre_code = :cc, gl_code = :gl where request_no = :n and line_no = :l"),
        {
            "cc": only.cost_centre_code if only else line["cost_centre_code"],
            "gl": (only.gl_code or line["gl_code"]) if only else line["gl_code"],
            "n": request_no,
            "l": line_no,
        },
    )
    after = allocations(db, request_no, line_no)
    audit.record(
        db,
        actor,
        "request.allocate",
        "request",
        request_no,
        before={
            "line": line_no,
            "parts": [
                {k: v for k, v in b.items() if k in ("cost_centre_code", "gl_code", "project_code", "qty", "pct")}
                for b in before
            ],
        },  # fmt: skip
        after={
            "line": line_no,
            "parts": [{**p.as_json(), "amount": str(a)} for p, a in zip(parts, amounts, strict=True)],
            "total": str(sum(amounts, Decimal("0.00"))),
        },  # fmt: skip
        reason=reason,
    )
    if commit:
        db.commit()
    return after


def rescale(db: Session, request_no: str, line_no: int, from_qty: Decimal, to_qty: Decimal) -> None:
    """The line's quantity changed: keep each part's share of it, and its money, to the paisa.

    A part given as a quantity is scaled with the line (the last part takes the rounding), a part given as a
    percentage stays where it is. The caller commits; the database checks the sums when the transaction ends."""
    rows = allocations(db, request_no, line_no)
    if not rows or from_qty == to_qty or from_qty <= 0:
        return
    scaled: list[Decimal] = []
    if rows[0]["qty"] is not None:
        head = [(Decimal(str(r["qty"])) * to_qty / from_qty).quantize(QTY) for r in rows[:-1]]
        scaled = [*head, to_qty - sum(head, Decimal("0.0000"))]
        for row, qty in zip(rows, scaled, strict=True):
            db.execute(
                text("update pr_line_allocation set qty = :q where request_no = :n and line_no = :l and seq = :s"),
                {"q": qty, "n": request_no, "l": line_no, "s": row["seq"]},
            )
    line = _line(db, request_no, line_no)
    value = formula.line_value(
        to_qty, line["est_price"] if line["est_price"] is None else Decimal(str(line["est_price"]))
    )
    parts = [
        Part(
            qty=Decimal(str(r["qty"])) if r["qty"] is not None else None,
            pct=Decimal(str(r["pct"])) if r["pct"] is not None else None,
        )  # fmt: skip
        for r in allocations(db, request_no, line_no)
    ]
    try:
        amounts = formula.split(parts, to_qty, value)
    except AllocationError as exc:
        raise StructureError(f"{request_no} line {line_no}: {exc}") from None
    for row, amount in zip(allocations(db, request_no, line_no), amounts, strict=True):
        db.execute(
            text("update pr_line_allocation set amount = :a where request_no = :n and line_no = :l and seq = :s"),
            {"a": amount, "n": request_no, "l": line_no, "s": row["seq"]},
        )


def spoken(db: Session, request_no: str) -> str:
    """One sentence for a screen or an email: how the request is charged, to the paisa."""
    rows = allocations(db, request_no)
    if not rows:
        return "not split: each line is charged to its own cost centre"
    total = sum((Decimal(r["amount"]) for r in rows), Decimal("0.00"))
    places = sorted({r["cost_centre_code"] or r["gl_code"] or r["project_code"] or "?" for r in rows})
    return f"split {count(len(rows), 'part')} across {', '.join(places)} ({format_inr(total)})"


# ---- where a line is charged when nobody said -------------------------------------------------


def form_cost_centres(db: Session, user_id: int, department: str | None) -> list[dict[str, Any]]:
    """The active centres in the requester's department, within their request scope."""
    if not department:
        return []
    rows = db.execute(
        text("""
            select code, name, department_code, location_code from cost_centre
            where active and department_code = :department
            order by (code = :own) desc, code
        """),
        {"department": department, "own": f"CC-{department}"},
    ).mappings()
    by_place: dict[str, bool] = {}
    centres = []
    for row in rows:
        place = row["location_code"]
        if place not in by_place:
            by_place[place] = permissions.can(db, user_id, "request.create", location=place, department=department)
        if by_place[place]:
            centres.append(dict(row))
    return centres


def form_cost_centre(
    centres: list[dict[str, Any]], place: str, chosen: str | None, *, required: bool = False
) -> str | None:
    """Use the chosen centre, or prefer the department's centre at the delivery place. A person's request whose lines
    no project or split charges (`required`) is refused when no cost centre can be found."""
    if chosen:
        if any(row["code"] == chosen for row in centres):
            return chosen
        raise StructureError(
            f"There is no active cost centre {chosen} that you can use in your department. Choose one from the list."
        )
    default = next((row for row in centres if row["location_code"] == place), centres[0] if centres else None)
    if default is None and required:
        raise StructureError("Choose a cost centre: your department has none you can charge this request to.")
    return str(default["code"]) if default else None


def derived_cost_centre(db: Session, request_no: str, line_no: int) -> str | None:
    """The cost centre a line spends when a person did not choose one (G7): its own, else its project's, else the
    first active cost centre of its department at the place it is delivered to.

    This is the hook the manual request form and the agent's intake call (WP5 owns that call site).
    """
    line = _line(db, request_no, line_no)
    if line["cost_centre_code"]:
        return str(line["cost_centre_code"])
    req = _request(db, request_no)
    place = line["delivery_location"] or req["ship_to_location"]
    rows = db.execute(
        text("select code from cost_centre where active and location_code = :p and department_code = :d order by code"),
        {"p": place, "d": req["department_code"]},
    ).all()
    if not rows:
        rows = db.execute(
            text("select code from cost_centre where active and department_code = :d order by code"),
            {"d": req["department_code"]},
        ).all()
    return str(rows[0][0]) if rows else None


# ---- the files that come with a request -------------------------------------------------------


def attach(
    db: Session, request_no: str, document_id: int, actor: Actor | None = None, *, commit: bool = True
) -> dict[str, Any]:
    """Make an already uploaded file a document of the request (`document.linked_type = 'request'`), so the request
    page lists it and the approval email can point at it. The upload itself is `platform.files.save_file`."""
    _request(db, request_no)
    row = (
        db.execute(
            text("select id, filename, doc_type, linked_type, linked_id from document where id = :i"),
            {"i": document_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise StructureError(f"file {document_id} does not exist")
    if row["linked_type"] == "request" and row["linked_id"] == request_no:
        return dict(row)
    if row["linked_type"] not in (None, "request"):
        raise StructureError(f"file {document_id} already belongs to {row['linked_type']} {row['linked_id']}")
    db.execute(
        text("update document set linked_type = 'request', linked_id = :n where id = :i"),
        {"n": request_no, "i": document_id},
    )
    audit.record(
        db,
        actor or audit.SYSTEM,
        "request.attach",
        "request",
        request_no,
        after={"document": document_id, "filename": row["filename"]},
        reason="a file was added to the request",
    )
    if commit:
        db.commit()
    return dict(row) | {"linked_type": "request", "linked_id": request_no}


def attachments(db: Session, request_no: str) -> list[dict[str, Any]]:
    """The files on a request, newest first."""
    return [
        dict(r)
        for r in db.execute(
            text(
                "select id, filename, content_type, size, doc_type, uploaded_by, created_at from document "
                "where linked_type = 'request' and linked_id = :n order by id desc"
            ),
            {"n": request_no},
        ).mappings()
    ]


# ---- carrying the split onto the order -------------------------------------------------------


def carry_to_po(
    db: Session,
    po_no: str,
    po_line_no: int,
    request_no: str,
    request_line_no: int,
    qty: Decimal,
    price: Decimal,
    *,
    start_seq: int = 1,
) -> int:
    """Give an order line its own copy of the request line's allocations, at the order's quantity and price.

    A copy, not a view: a request revised later must not move an order that is already placed. `start_seq` appends a
    consolidated line's sources after the parts already carried. Returns how many parts were carried (none for a line
    that was not split). The caller commits."""
    rows = allocations(db, request_no, request_line_no)
    if not rows:
        return 0
    line = _line(db, request_no, request_line_no)
    parts = [Part(qty=Decimal(r["qty"]) if r["qty"] is not None else None, pct=Decimal(r["pct"]) if r["pct"] is not None else None) for r in rows]  # fmt: skip
    value = formula.line_value(qty, price)
    try:
        amounts = formula.split(parts, Decimal(str(line["qty"])), value)
    except AllocationError as exc:  # the request line changed under the split: refuse rather than charge nobody
        raise StructureError(f"{request_no} line {request_line_no}: {exc}") from None
    for seq, (row, part, amount) in enumerate(zip(rows, parts, amounts, strict=True), start=start_seq):
        carried = None
        if part.qty is not None and Decimal(str(line["qty"])) > 0:
            carried = (part.qty * qty / Decimal(str(line["qty"]))).quantize(QTY)
        db.execute(
            text(
                "insert into po_line_allocation (po_no, line_no, seq, cost_centre_code, gl_code, project_code, qty, "
                "pct, amount) values (:p, :l, :s, :cc, :gl, :pr, :q, :pc, :a)"
            ),
            {
                "p": po_no,
                "l": po_line_no,
                "s": seq,
                "cc": row["cost_centre_code"],
                "gl": row["gl_code"],
                "pr": row["project_code"],
                "q": carried,
                "pc": row["pct"],
                "a": amount,
            },
        )
    return len(rows)


def po_allocations(db: Session, po_no: str, line_no: int | None = None) -> list[dict[str, Any]]:
    """An order line's allocations (one row for each part of the request line it was made from)."""
    sql = (
        "select po_no, line_no, seq, cost_centre_code, gl_code, project_code, qty, pct, amount "
        "from po_line_allocation where po_no = :p"
    )
    params: dict[str, Any] = {"p": po_no}
    if line_no is not None:
        sql += " and line_no = :l"
        params["l"] = line_no
    return [dict(r) for r in db.execute(text(sql + " order by line_no, seq"), params).mappings()]
