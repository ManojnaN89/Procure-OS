"""Supplier-reviewed drafts and the adapter into canonical quote entry."""

import io
import re
import struct
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, Literal
from zipfile import ZipFile

import olefile  # type: ignore[import-untyped]
import openpyxl
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.formulas.money import round_money
from p2p.orders import autopilot_release, quotes
from p2p.platform import audit, events, files, parsing, worker
from p2p.platform.sod import Actor
from p2p.platform.supplier_portal_auth import PortalContext, PortalError
from p2p.sourcing import autopilot_buying, replies
from p2p.suppliers import portal


class Line(BaseModel):
    line_no: int = Field(gt=0)
    qty: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    unit_price: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=2)
    currency: Literal["INR"] | None = None
    gst_rate: Decimal | None = Field(default=None, ge=0, le=100, max_digits=5, decimal_places=2)
    price_includes_gst: bool | None = None
    delivery_on: date | None = None


class QuoteTerms(BaseModel):
    valid_until: date | None = None
    remarks: str | None = Field(default=None, max_length=2000)


FIELDS = ("qty", "unit_price", "currency", "gst_rate", "price_includes_gst")
HEADINGS = {
    "quantity": "qty",
    "qty": "qty",
    "unit price": "unit_price",
    "unit price (rs)": "unit_price",
    "unit price (inr)": "unit_price",
    "currency": "currency",
    "gst %": "gst_rate",
    "gst rate": "gst_rate",
    "price includes gst": "price_includes_gst",
    "delivery on": "delivery_on",
}
QUOTE_SUBMITTED = "supplier_portal.quote_submitted"


@events.route(QUOTE_SUBMITTED)
def _close_recheck(db: Session, tenant: str, event: events.EventRow) -> None:
    quotes.after_portal_quote(db, event.payload["rfq_no"])


def _queue_recheck(ctx: PortalContext, quote_no: str) -> None:
    event_id = ctx.db.execute(
        text("select id from event where type = :type and key = :quote and status = 'new'"),
        {"type": QUOTE_SUBMITTED, "quote": quote_no},
    ).scalar()
    if event_id is not None:
        worker.enqueue(ctx.tenant, events.JOB, {"event_id": event_id}, key=f"event:{event_id}")


def _values(lines: list[Line]) -> list[dict[str, Any]]:
    result = []
    for line in sorted(lines, key=lambda value: value.line_no):
        row = line.model_dump(mode="json")
        for field in ("qty", "unit_price", "gst_rate"):
            value = getattr(line, field)
            if value is not None:
                row[field] = format(round_money(value) if field == "unit_price" else value.normalize(), "f")
        result.append(row)
    return result


def _offer_token(field: str, token: str) -> str | bool:
    if field == "price_includes_gst":
        values = {
            "true": True,
            "yes": True,
            "inclusive": True,
            "includes gst": True,
            "false": False,
            "no": False,
            "exclusive": False,
            "excludes gst": False,
        }
        return values[token.strip().lower()]
    if field in ("qty", "unit_price", "gst_rate"):
        value = token.strip().removeprefix("₹").removeprefix("Rs.").strip().removesuffix("%")
        if re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})(?:\.\d+)?", value) is None:
            raise ValueError("Expected a decimal token")
        return value.replace(",", "")
    if field == "delivery_on":
        return token.split(" ")[0]
    return token.strip().upper()


def _make_lines(
    invited: set[int],
    tokens: list[dict[str, Any]],
) -> tuple[list[Line], list[dict[str, Any]]]:
    values: dict[int, dict[str, Any]] = {number: {"line_no": number} for number in sorted(invited)}
    accepted = []
    duplicates: set[tuple[int, str]] = set()
    for evidence in tokens:
        number, field, token = evidence["line_no"], evidence["field"], evidence["token"]
        if number not in values or field not in (*FIELDS, "delivery_on"):
            continue
        if (number, field) in duplicates:
            values[number].pop(field, None)
            continue
        try:
            value = _offer_token(field, token)
            Line.model_validate({"line_no": number, field: value})
        except (KeyError, ValueError):
            continue
        duplicates.add((number, field))
        values[number][field] = value
        accepted.append(evidence)
    return [Line.model_validate(row) for row in values.values()], [
        evidence for evidence in accepted if evidence["field"] in values[evidence["line_no"]]
    ]


def _table_tokens(rows: list[list[str]], *, sheet: str | None, page: int | None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    columns: dict[int, str] = {}
    line_column = 0
    for row_no, row in enumerate(rows, start=1):
        headings = [cell.strip().lower() for cell in row]
        if "line" in headings or "line no" in headings:
            line_column = headings.index("line") if "line" in headings else headings.index("line no")
            columns = {index: HEADINGS[cell] for index, cell in enumerate(headings) if cell in HEADINGS}
            continue
        if not columns or line_column >= len(row) or not row[line_column].strip().isdecimal():
            continue
        number = int(row[line_column])
        for index, field in columns.items():
            if index < len(row) and (token := row[index].strip()):
                locator = (
                    {"sheet": sheet, "cell": f"{get_column_letter(index + 1)}{row_no}"} if sheet else {"page": page}
                )
                result.append({"line_no": number, "field": field, "token": token, "locator": locator})
    return result


def _workbook_tokens(data: bytes, *, inflated_limit: int = files.MAX_BYTES) -> list[dict[str, Any]]:
    with ZipFile(io.BytesIO(data)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > inflated_limit:
            return []
    workbook = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    try:
        return [
            token
            for sheet in workbook.worksheets
            for token in _table_tokens(
                [["" if value is None else str(value) for value in row] for row in sheet.values],
                sheet=sheet.title,
                page=None,
            )
        ]
    finally:
        workbook.close()


def _biff_records(stream: bytes, offset: int = 0) -> Iterator[tuple[int, bytes]]:
    """Yield records in a BIFF8 workbook or sheet substream."""
    while offset + 4 <= len(stream):
        kind, size = struct.unpack_from("<HH", stream, offset)
        offset += 4
        if kind == 0x000A:
            return
        if offset + size > len(stream):
            raise ValueError("Incomplete workbook record")
        yield kind, stream[offset : offset + size]
        offset += size


def _biff_string(data: bytes, offset: int) -> tuple[str, int]:
    length, flags = struct.unpack_from("<HB", data, offset)
    offset += 3
    runs = struct.unpack_from("<H", data, offset)[0] if flags & 8 else 0
    offset += 2 if flags & 8 else 0
    extension = struct.unpack_from("<I", data, offset)[0] if flags & 4 else 0
    offset += 4 if flags & 4 else 0
    wide = bool(flags & 1)
    end = offset + length * (2 if wide else 1)
    next_offset = end + 4 * runs + extension
    if next_offset > len(data):
        raise ValueError("Workbook shared string continues beyond the supported template")
    return data[offset:end].decode("utf-16-le" if wide else "latin-1"), next_offset


def _biff_decimal(bits: int) -> Decimal:
    """Decode BIFF's IEEE double using decimal arithmetic and Excel's 15 significant digits."""
    exponent = (bits >> 52) & 0x7FF
    if exponent == 0x7FF:
        raise ValueError("Invalid workbook number")
    significand = (bits & ((1 << 52) - 1)) | ((1 << 52) if exponent else 0)
    with localcontext() as context:
        context.prec = 80
        value = Decimal(significand) * Decimal(2) ** (max(exponent, 1) - 1023 - 52)
        context.prec = 15
        value = +value
        return -value if bits >> 63 else value


def _rk_decimal(bits: int) -> Decimal:
    if bits & 2:
        integer = (bits >> 2) - ((1 << 30) if bits & (1 << 31) else 0)
        value = Decimal(integer)
    else:
        value = _biff_decimal((bits & ~3) << 32)
    return value.scaleb(-2) if bits & 1 else value


def _biff_sheet(stream: bytes, offset: int, strings: list[str]) -> list[list[str]]:
    cells: dict[int, dict[int, str]] = {}
    for kind, data in _biff_records(stream, offset):
        if kind not in (0x00FD, 0x0203, 0x027E, 0x00BD, 0x0205):
            continue
        row, column = struct.unpack_from("<HH", data)
        values = cells.setdefault(row, {})
        if kind == 0x00FD:  # LABELSST
            values[column] = strings[struct.unpack_from("<I", data, 6)[0]]
        elif kind == 0x0203:  # NUMBER
            values[column] = format(_biff_decimal(struct.unpack_from("<Q", data, 6)[0]).normalize(), "f")
        elif kind in (0x027E, 0x00BD):  # RK or MULRK
            end = len(data) if kind == 0x027E else len(data) - 2
            for index, field in enumerate(range(4, end, 6), start=column):
                values[index] = format(_rk_decimal(struct.unpack_from("<I", data, field + 2)[0]).normalize(), "f")
        elif data[7] == 0:  # BOOLERR
            values[column] = "true" if data[6] else "false"
    return [
        [cells.get(row, {}).get(column, "") for column in range(max(cells.get(row, {}), default=-1) + 1)]
        for row in range(max(cells, default=-1) + 1)
    ]


def _legacy_workbook_tokens(data: bytes) -> list[dict[str, Any]]:
    with olefile.OleFileIO(io.BytesIO(data)) as file:
        with file.openstream("Workbook") as workbook:
            stream = workbook.read()
    sheets: list[tuple[int, str]] = []
    strings: list[str] = []
    for kind, payload in _biff_records(stream):
        if kind == 0x0085 and payload[5] == 0:  # BOUNDSHEET worksheet
            offset = struct.unpack_from("<I", payload)[0]
            name = payload[8:].decode("utf-16-le" if payload[7] & 1 else "latin-1")
            sheets.append((offset, name))
        elif kind == 0x00FC:  # SST
            index = 8
            while index < len(payload):
                value, index = _biff_string(payload, index)
                strings.append(value)
    return [
        token
        for offset, sheet in sheets
        for token in _table_tokens(_biff_sheet(stream, offset, strings), sheet=sheet, page=None)
    ]


def extract(
    ctx: PortalContext, rfq_no: str, data: bytes, suffix: str, invited: set[int]
) -> tuple[list[Line], list[dict[str, Any]]]:
    try:
        if suffix == ".xlsx":
            return _make_lines(invited, _workbook_tokens(data))
        if suffix == ".xls":
            return _make_lines(invited, _legacy_workbook_tokens(data))
        parsed = parsing.parse_document(data, f"quote{suffix}")
    except Exception:  # noqa: BLE001 - an unreadable supplier document stays available for manual review
        return _make_lines(invited, [])
    tokens = [
        token
        for table in parsed.tables
        if table.page is not None
        for token in _table_tokens(table.rows, sheet=None, page=table.page)
    ]
    if not tokens:
        tokens = replies.read_portal_tokens(ctx.db, rfq_no, parsed, invited)
    return _make_lines(invited, tokens)


def _check_file(data: bytes, filename: str, maximum: int) -> tuple[str, str]:
    if len(data) > maximum:
        raise PortalError(413, "file_too_large", "The quote file is too large")
    suffix = Path(filename).suffix.lower()
    formats = {
        ".pdf": (b"%PDF-", "application/pdf"),
        ".xlsx": (b"PK\x03\x04", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        ".xls": (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "application/vnd.ms-excel"),
    }
    if suffix not in formats or not data.startswith(formats[suffix][0]):
        raise PortalError(415, "unsupported_file", "Upload a PDF, XLSX or XLS quotation")
    return suffix, formats[suffix][1]


def _invited(ctx: PortalContext, no: str) -> dict[int, Decimal]:
    return dict(
        ctx.db.execute(
            text("select line_no, qty from rfq_line where rfq_no = :n"),
            {"n": no},
        )
        .tuples()
        .all()
    )


def _validate(lines: list[Line], invited: dict[int, Decimal]) -> list[dict[str, Any]]:
    seen: set[int] = set()
    issues: list[dict[str, Any]] = []
    for line in lines:
        number = line.line_no
        if number not in invited or number in seen:
            raise portal.invalid("Each line must be invited and occur only once")
        seen.add(number)
        if line.qty is not None and line.qty > invited[number]:
            raise portal.invalid("The offered quantity exceeds the invited quantity")
        issues.extend(
            {"line_no": number, "field": field, "code": "missing"} for field in FIELDS if getattr(line, field) is None
        )
    return issues


def _row(ctx: PortalContext, draft_id: int) -> Any:
    row = (
        ctx.db.execute(
            text(
                "select * from supplier_portal_quote_draft where id = :i and supplier_code = :s "
                "order by revision desc limit 1"
            ),
            {"i": draft_id, "s": ctx.supplier},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise portal.missing()
    return row


def _draft(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "rfq_no": row["rfq_no"],
        "rfq_revision": row["rfq_revision"],
        "revision": row["revision"],
        "status": row["state"],
        "quote_id": row["quote_id"],
        "valid_until": row["valid_until"].isoformat() if row["valid_until"] else None,
        "remarks": row["remarks"],
        "lines": row["lines"],
        "issues": row["issues"],
        "evidence": row["evidence"],
    }


def draft(ctx: PortalContext, draft_id: int) -> dict[str, Any]:
    return _draft(_row(ctx, draft_id))


def for_rfq(ctx: PortalContext, rfq_no: str) -> dict[str, Any] | None:
    row = ctx.db.execute(
        text(
            "select * from supplier_portal_quote_draft where supplier_code = :s and rfq_no = :r "
            "order by rfq_revision desc, id desc, revision desc limit 1"
        ),
        {"s": ctx.supplier, "r": rfq_no},
    ).mappings().first()
    return _draft(row) if row is not None else None


def _terms(terms: QuoteTerms | None) -> dict[str, Any]:
    values = terms.model_dump(include={"valid_until", "remarks"}, exclude_unset=True) if terms is not None else {}
    if values.get("remarks") is not None:
        values["remarks"] = values["remarks"].strip() or None
    return values


def _insert(ctx: PortalContext, **values: Any) -> dict[str, Any]:
    params = {
        "id": None,
        "file": None,
        "quote": None,
        "valid_until": None,
        "remarks": None,
        "state": "needs_review",
        "policy": ctx.policy_version.revision,
        "supplier": ctx.supplier,
        "author": ctx.user_id,
        **values,
    }
    params = {**params, **{field: portal.json_data(params[field]) for field in ("lines", "issues", "evidence")}}
    row = (
        ctx.db.execute(
            text(
                "insert into supplier_portal_quote_draft "
                "(id, supplier_code, rfq_no, rfq_revision, author, revision, state, file_id, lines, issues, evidence, "
                "quote_id, policy_revision, valid_until, remarks) overriding system value "
                "values (coalesce(:id, nextval(pg_get_serial_sequence('supplier_portal_quote_draft', 'id'))), "
                ":supplier, :rfq, :rfq_revision, :author, :revision, :state, :file, cast(:lines as jsonb), "
                "cast(:issues as jsonb), cast(:evidence as jsonb), :quote, :policy, :valid_until, :remarks) returning *"
            ),
            params,
        )
        .mappings()
        .one()
    )
    audit.record(
        ctx.db,
        ctx.actor,
        "supplier_portal.quote_draft",
        "supplier_portal_quote_draft",
        row["id"],
        after={
            "rfq": row["rfq_no"], "revision": row["revision"], "state": row["state"],
            "valid_until": row["valid_until"], "has_remarks": bool(row["remarks"]),
        },
        rule_version=str(ctx.policy_version.revision),
    )
    return _draft(row)


def save_quote(
    ctx: PortalContext,
    rfq_no: str,
    *,
    rfq_revision: int,
    lines: list[Line] | None,
    file: tuple[str, bytes] | None,
    key: str,
    now: datetime,
    terms: QuoteTerms | None = None,
) -> dict[str, Any]:
    portal.rfq_row(ctx, rfq_no)
    metadata = {field: value for field, value in _terms(terms).items() if value is not None}

    def write() -> dict[str, Any]:
        portal.require_open(portal.rfq_row(ctx, rfq_no, for_write=True), rfq_revision, now)
        invited = _invited(ctx, rfq_no)
        if file is not None:
            suffix, mime = _check_file(file[1], file[0], ctx.policy.max_upload_bytes)
            offered, evidence = extract(ctx, rfq_no, file[1], suffix, set(invited))
            # An extracted value outside the invitation remains for the supplier to fill in.
            for line in offered:
                if line.qty is not None and line.qty > invited[line.line_no]:
                    line.qty = None
                    evidence = [e for e in evidence if (e["line_no"], e["field"]) != (line.line_no, "qty")]
            saved = files.save_file(
                ctx.db,
                ctx.tenant,
                file[1],
                filename=f"quote{suffix}",
                content_type=mime,
                doc_type="portal_quote",
                uploaded_by=None,
                commit=False,
            )
            file_id = saved.id
        else:
            offered, evidence, file_id = lines or [], [], None
        return _insert(
            ctx,
            rfq=rfq_no,
            rfq_revision=rfq_revision,
            revision=1,
            lines=_values(offered),
            issues=_validate(offered, invited),
            evidence=evidence,
            file=file_id,
            **metadata,
        )

    payload = [rfq_revision, _values(lines or [])]
    if metadata:
        payload.append(metadata)  # Requests without terms keep their existing replay keys.
    return portal.replay(
        ctx.db,
        ctx.actor,
        f"quote/{rfq_no}",
        key,
        payload,
        write,
        file=file[1] if file else None,
        policy_revision=ctx.policy_version.revision,
    )


def _current(ctx: PortalContext, draft_id: int, revision: int, now: datetime) -> Any:
    portal.lock(ctx.db, f"supplier portal draft:{draft_id}")
    row = _row(ctx, draft_id)
    if row["revision"] != revision or row["state"] != "needs_review":
        raise portal.stale()
    portal.require_open(portal.rfq_row(ctx, row["rfq_no"], for_write=True), row["rfq_revision"], now)
    return row


def edit_quote(
    ctx: PortalContext,
    draft_id: int,
    revision: int,
    lines: list[Line],
    key: str,
    now: datetime,
    *,
    terms: QuoteTerms | None = None,
) -> dict[str, Any]:
    _row(ctx, draft_id)
    metadata = _terms(terms)

    def write() -> dict[str, Any]:
        row = _current(ctx, draft_id, revision, now)
        terms_to_save = {"valid_until": row["valid_until"], "remarks": row["remarks"]}
        terms_to_save.update(metadata)
        prior = {line["line_no"]: line for line in row["lines"]}
        next_lines = _values(lines)
        edited = {line["line_no"]: line for line in next_lines}
        evidence = [
            e
            for e in row["evidence"]
            if e["line_no"] in edited and edited[e["line_no"]][e["field"]] == prior[e["line_no"]][e["field"]]
        ]
        return _insert(
            ctx,
            id=draft_id,
            rfq=row["rfq_no"],
            rfq_revision=row["rfq_revision"],
            revision=revision + 1,
            lines=next_lines,
            issues=_validate(lines, _invited(ctx, row["rfq_no"])),
            evidence=evidence,
            file=row["file_id"],
            **terms_to_save,
        )

    payload = [revision, _values(lines)]
    if metadata:
        payload.append(metadata)
    return portal.replay(
        ctx.db,
        ctx.actor,
        f"edit-quote/{draft_id}",
        key,
        payload,
        write,
        policy_revision=ctx.policy_version.revision,
    )


def _canonical(lines: list[Line], day: date) -> list[quotes.QuoteLineInput]:
    offers = []
    for ln in lines:
        if (
            ln.qty is None
            or ln.unit_price is None
            or ln.gst_rate is None
            or ln.currency is None
            or ln.price_includes_gst is None
        ):
            raise portal.invalid("Complete or remove each offered line before submitting")
        # The mail reader keeps four decimal places. A portal quote rounds directly to the paisa.
        price = round_money(ln.unit_price / (1 + ln.gst_rate / 100) if ln.price_includes_gst else ln.unit_price)
        days = (ln.delivery_on - day).days if ln.delivery_on else None
        offers.append(quotes.QuoteLineInput(ln.line_no, price, gst_rate=ln.gst_rate, qty=ln.qty, delivery_days=days))
    return offers


def submit_quote(ctx: PortalContext, draft_id: int, *, revision: int, key: str, now: datetime) -> dict[str, Any]:
    draft_row = _row(ctx, draft_id)

    def write() -> dict[str, Any]:
        autopilot_release.lock_cases(ctx.db, autopilot_release.rfq_cases(ctx.db, draft_row["rfq_no"]))
        row = _current(ctx, draft_id, revision, now)
        lines = [Line.model_validate(line) for line in row["lines"]]
        _validate(lines, _invited(ctx, row["rfq_no"]))
        day = now.astimezone(IST).date()
        offers = _canonical(lines, day)
        try:
            with Session(ctx.db.connection(), join_transaction_mode="create_savepoint") as domain:
                result = autopilot_buying.accept_quote(
                    domain,
                    ctx.tenant,
                    row["rfq_no"],
                    ctx.supplier,
                    actor=Actor("supplier", ctx.supplier, acts_as=ctx.actor.identity),
                    source="portal",
                    source_ref=f"{draft_id}:{revision}",
                    lines=[
                        {
                            "line_no": ln.rfq_line_no,
                            "qty": str(ln.qty),
                            "unit_price": str(ln.unit_price),
                            "gst_rate": str(ln.gst_rate),
                            "lead_days": ln.delivery_days,
                            "valid_until": row["valid_until"],
                        }
                        for ln in offers
                    ],
                    evidence={
                        "confirmed": True,
                        "contact_id": ctx.contact_id,
                        "email": ctx.email,
                        "draft_id": draft_id,
                        "fields": row["evidence"],
                    },
                    now=now,
                    portal_remarks=row["remarks"],
                )
            quote_no = result.quote_no
            if not quote_no:
                raise portal.invalid("The reviewed quote was not accepted")
        except autopilot_release.ReleaseError as exc:
            raise PortalError(exc.status, "quote_refused", str(exc)) from None
        submitted = _insert(
            ctx,
            id=draft_id,
            rfq=row["rfq_no"],
            rfq_revision=row["rfq_revision"],
            revision=revision + 1,
            lines=row["lines"],
            issues=[],
            evidence=row["evidence"],
            file=row["file_id"],
            quote=quote_no,
            state="submitted",
            valid_until=row["valid_until"],
            remarks=row["remarks"],
        )
        events.record(
            ctx.db,
            QUOTE_SUBMITTED,
            quote_no,
            source=ctx.actor.identity,
            payload={"rfq_no": row["rfq_no"], "quote_no": quote_no},
            occurred_at=now,
        )
        return {
            "quote_id": quote_no,
            "rfq_no": row["rfq_no"],
            "status": "submitted",
            "valid_until": submitted["valid_until"],
            "remarks": submitted["remarks"],
            "lines": [
                {
                    "line_no": ln.rfq_line_no,
                    "qty": format(ln.qty, "f"),
                    "unit_price_ex_gst": format(ln.unit_price, ".2f"),
                    "currency": "INR",
                }
                for ln in offers
            ],
        }

    result = portal.replay(
        ctx.db, ctx.actor, f"submit-quote/{draft_id}", key, revision, write, policy_revision=ctx.policy_version.revision
    )
    _queue_recheck(ctx, result["quote_id"])
    return result
