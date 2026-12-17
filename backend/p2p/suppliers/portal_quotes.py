"""Supplier-reviewed drafts and the adapter into canonical quote entry."""

import io
import re
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import openpyxl
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field, ValidationInfo, field_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents.autopilot_policy import require_tenant
from p2p.formulas import quantities as input_rules
from p2p.formulas.calendar import IST
from p2p.formulas.money import round_money
from p2p.orders import autopilot_release, quotes
from p2p.platform import audit, events, files, input_policy, parsing, worker
from p2p.platform.sod import Actor
from p2p.platform.supplier_portal_auth import PortalContext, PortalError
from p2p.sourcing import autopilot_buying, line_scope, replies
from p2p.sourcing.legacy_workbook import workbook_rows
from p2p.suppliers import portal


class Line(BaseModel):
    line_no: int = Field(gt=0)
    qty: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    unit_price: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=2)
    currency: Literal["INR"] | None = None
    gst_rate: Decimal | None = Field(default=None, ge=0, le=100, max_digits=5, decimal_places=2)
    price_includes_gst: bool | None = None
    delivery_on: date | None = None

    @field_validator("delivery_on", mode="before")
    @classmethod
    def delivery_date(cls, value: object) -> date | None:
        return _date(value, "Delivery date")


class QuoteTerms(BaseModel):
    valid_until: date | None = None
    remarks: str | None = Field(default=None, max_length=2000)
    payment_days: int | None = None
    freight_included: bool | None = None
    freight: Decimal | None = None
    warranty_months: int | None = None
    # all optional: the supplier adds them only when they apply
    packing_forwarding: Decimal | None = None
    insurance: Decimal | None = None
    one_off_charge: Decimal | None = None
    one_off_label: str | None = Field(default=None, max_length=200)
    price_basis: Literal["firm", "linked"] | None = None
    price_metal: str | None = Field(default=None, max_length=60)
    price_base_rate: Decimal | None = None
    price_base_uom: str | None = Field(default=None, max_length=20)

    @field_validator("payment_days", "warranty_months", mode="before")
    @classmethod
    def whole_terms(cls, value: object, info: ValidationInfo) -> int | None:
        label = "Payment terms (days)" if info.field_name == "payment_days" else "Warranty (months)"
        try:
            return input_rules.integer(value, label) if value is not None else None
        except ValueError as exc:
            raise portal.invalid(str(exc)) from None

    @field_validator("freight", "packing_forwarding", "insurance", "one_off_charge", "price_base_rate", mode="before")
    @classmethod
    def freight_amount(cls, value: object, info: ValidationInfo) -> Decimal | None:
        if value is None:
            return None
        label = {
            "freight": "Freight amount", "packing_forwarding": "Packing charge", "insurance": "Insurance",
            "one_off_charge": "One-off charge", "price_base_rate": "Base rate",
        }[str(info.field_name)]  # fmt: skip
        try:
            return round_money(input_rules.number(value, label, places=2))
        except ValueError as exc:
            raise portal.invalid(str(exc)) from None

    @field_validator("valid_until", mode="before")
    @classmethod
    def validity_date(cls, value: object) -> date | None:
        return _date(value, "Valid until")


def _date(value: object, label: str) -> date | None:
    try:
        return input_rules.day(value, label) if value is not None else None
    except ValueError as exc:
        raise portal.invalid(str(exc)) from None


FIELDS = ("qty", "unit_price", "currency", "gst_rate", "price_includes_gst")
# The standard RFQ and quote form ask for these fields on every offer.
REQUIRED_TERMS = {
    "payment_days": "Enter payment terms in days.",
    "freight_included": "Choose whether freight is included or charged separately.",
    "warranty_months": "Enter warranty in months.",
    "valid_until": "Enter a valid-until date.",
}
OPTIONAL_TERMS = (
    "packing_forwarding", "insurance", "one_off_charge", "one_off_label",
    "price_basis", "price_metal", "price_base_rate", "price_base_uom",
)  # fmt: skip
TERM_FIELDS = (*REQUIRED_TERMS, "freight", "remarks", *OPTIONAL_TERMS)
HEADINGS = {
    "quantity": "qty",
    "qty": "qty",
    "unit price": "unit_price",
    "unit price (rs)": "unit_price",
    "unit price (inr)": "unit_price",
    "unit rate": "unit_price",
    "rate": "unit_price",
    "currency": "currency",
    "gst %": "gst_rate",
    "gst rate": "gst_rate",
    "price includes gst": "price_includes_gst",
    "delivery on": "delivery_on",
    "estimated delivery date": "delivery_on",
}
LINE_HEADINGS = ("line", "line no", "sr no", "s no", "sl no", "item no")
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
    if field in ("qty", "unit_price", "gst_rate", "discount_pct"):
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
        except (KeyError, ValueError, PortalError):
            continue
        duplicates.add((number, field))
        values[number][field] = value
        accepted.append(evidence)
    return [Line.model_validate(row) for row in values.values()], [
        evidence for evidence in accepted if evidence["field"] in values[evidence["line_no"]]
    ]


def _table_tokens(
    rows: list[list[str]], *, sheet: str | None, page: int | None, headings: dict[str, str] = HEADINGS
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    columns: dict[int, str] = {}
    line_column = 0
    for row_no, row in enumerate(rows, start=1):
        labels = [cell.strip().casefold() for cell in row]
        line_labels = [" ".join(cell.replace(".", " ").split()) for cell in labels]
        if label := next((label for label in LINE_HEADINGS if label in line_labels), None):
            line_column = line_labels.index(label)
            columns = {index: headings[cell] for index, cell in enumerate(labels) if cell in headings}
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


def _cell_text(value: object, number_format: str) -> str:
    if isinstance(value, (float, int)) and not isinstance(value, bool) and number_format in {"0%", "0.00%"}:
        return f"{Decimal(str(value)) * 100:f}%"
    return "" if value is None else str(value)


def _workbook_tokens(
    data: bytes,
    *,
    inflated_limit: int = files.MAX_BYTES,
    tables: list[parsing.ParsedTable] | None = None,
    headings: dict[str, str] = HEADINGS,
) -> list[dict[str, Any]]:
    if parsing.inflated_size(data) > inflated_limit:
        return []
    workbook = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    try:
        tokens = []
        for sheet in workbook.worksheets:
            rows = [[_cell_text(cell.value, cell.number_format) for cell in row] for row in sheet.iter_rows()]
            if tables is not None and any(any(row) for row in rows):
                tables.append(parsing.ParsedTable(rows=rows, sheet=sheet.title))
            tokens.extend(_table_tokens(rows, sheet=sheet.title, page=None, headings=headings))
        return tokens
    finally:
        workbook.close()


def _legacy_workbook_tokens(data: bytes) -> list[dict[str, Any]]:
    return [token for sheet, rows in workbook_rows(data) for token in _table_tokens(rows, sheet=sheet, page=None)]


def extract(
    ctx: PortalContext,
    rfq_no: str,
    data: bytes,
    suffix: str,
    invited: set[int],
    *,
    filename: str | None = None,
    notes: list[str] | None = None,
) -> tuple[list[Line], list[dict[str, Any]]]:
    filename = filename or f"quote{suffix}"
    try:
        if suffix == ".xlsx":
            return _make_lines(invited, _workbook_tokens(data))
        if suffix == ".xls":
            return _make_lines(invited, _legacy_workbook_tokens(data))
        parsed = parsing.parse_document(data, filename)
    except Exception:  # noqa: BLE001 - an unreadable supplier document stays available for manual review
        if notes is not None:
            notes.append(f"{filename} could not be read. {replies.CHECK_OFFER_TERMS}")
        return _make_lines(invited, [])
    tokens = [
        token
        for table in parsed.tables
        if table.page is not None
        for token in _table_tokens(table.rows, sheet=None, page=table.page)
    ]
    if not tokens:
        tokens = replies.read_portal_tokens(ctx.db, rfq_no, parsed, invited, filename=filename, notes=notes)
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
    """The lines this supplier is asked for (line_scope), with their quantities."""
    asked = line_scope.asked(ctx.db, no, ctx.supplier)
    return {
        number: qty
        for number, qty in ctx.db.execute(text("select line_no, qty from rfq_line where rfq_no = :n"), {"n": no})
        if asked is None or number in asked
    }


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


def validate_offer(
    ctx: PortalContext,
    rfq_no: str,
    lines: list[Line],
    on: date,
    terms: dict[str, Any],
) -> list[dict[str, Any]]:
    scope = line_scope.asked(ctx.db, rfq_no, ctx.supplier)
    offered = {
        row["line_no"]: row
        for row in ctx.db.execute(
            text(
                "select l.line_no, l.qty, l.uom, i.base_uom, i.attributes from rfq_line l "
                "left join item i on i.code = l.item_code where l.rfq_no = :n"
            ),
            {"n": rfq_no},
        ).mappings()
        if scope is None or row["line_no"] in scope
    }
    issues = _validate(lines, {n: row["qty"] for n, row in offered.items()})
    policy = input_policy.load(ctx.db)
    slabs = input_policy.gst_rates(ctx.db, on)
    try:
        quotes.check_valid_until(terms.get("valid_until"), on)
        freight = terms.get("freight")
        if freight is not None:
            if freight < 0:
                raise ValueError("Freight amount must be zero or more.")
            if terms.get("freight_included") and freight:
                raise ValueError("Clear the freight amount when freight is included.")
        for name, label in (
            ("packing_forwarding", "Packing charge"), ("insurance", "Insurance"), ("one_off_charge", "One-off charge"),
        ):  # fmt: skip
            if (terms.get(name) or 0) < 0:
                raise ValueError(f"{label} must be zero or more.")
        linked = terms.get("price_basis") == "linked"
        if linked and not (terms.get("price_metal") or "").strip():
            raise ValueError("Name the metal the price is linked to.")
        if not linked and (terms.get("price_metal") or terms.get("price_base_rate") is not None):
            raise ValueError("Choose a price linked to a metal before giving the metal and its base rate.")
        for line in lines:
            asked = offered[line.line_no]
            field = f"Line {line.line_no}"
            if line.delivery_on is not None and line.delivery_on < on:
                raise ValueError(f"{field} delivery date must be {on:%d %b %Y} or later.")
            if line.qty is not None:
                attrs = asked["attributes"] if asked["uom"] == asked["base_uom"] else None
                policy.quantity(line.qty, asked["uom"], f"{field} quantity", attributes=attrs)
                if line.unit_price is not None:
                    value = line.qty * line.unit_price
                    if line.price_includes_gst and line.gst_rate is not None:
                        value /= 1 + line.gst_rate / 100
                    policy.line_value(value, f"{field} value")
            if line.gst_rate is not None:
                input_rules.gst_rate(line.gst_rate, slabs, f"{field} GST rate")
    except (quotes.QuoteInputError, ValueError) as exc:
        raise portal.invalid(str(exc)) from None
    issues.extend({"field": field, "code": "missing"} for field in REQUIRED_TERMS if terms.get(field) is None)
    if terms.get("freight_included") is False and freight is None:
        issues.append({"field": "freight", "code": "missing"})
    issues.extend(
        {"line_no": line.line_no, "field": "delivery_on", "code": "missing"}
        for line in lines
        if line.delivery_on is None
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
        "has_attachment": row["file_id"] is not None,
        **QuoteTerms.model_validate(dict(row)).model_dump(mode="json"),
        "lines": row["lines"],
        "issues": row["issues"],
        "evidence": row["evidence"],
    }


def draft(ctx: PortalContext, draft_id: int) -> dict[str, Any]:
    return _draft(_row(ctx, draft_id))


def for_rfq(ctx: PortalContext, rfq_no: str) -> dict[str, Any] | None:
    row = (
        ctx.db.execute(
            text(
                "select * from supplier_portal_quote_draft where supplier_code = :s and rfq_no = :r "
                "order by rfq_revision desc, id desc, revision desc limit 1"
            ),
            {"s": ctx.supplier, "r": rfq_no},
        )
        .mappings()
        .first()
    )
    return _draft(row) if row is not None else None


def _terms(terms: QuoteTerms | None) -> dict[str, Any]:
    values = terms.model_dump(include=set(TERM_FIELDS), exclude_unset=True) if terms is not None else {}
    if values.get("remarks") is not None:
        values["remarks"] = values["remarks"].strip() or None
    return values


def _reading_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [issue for issue in issues if issue["code"] == "unread_document"]


def _insert(ctx: PortalContext, **values: Any) -> dict[str, Any]:
    params = {
        "id": None,
        "file": None,
        "quote": None,
        **dict.fromkeys(TERM_FIELDS),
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
                "quote_id, policy_revision, valid_until, remarks, payment_days, freight_included, freight, "
                "warranty_months, packing_forwarding, insurance, one_off_charge, one_off_label, price_basis, "
                "price_metal, price_base_rate, price_base_uom) overriding system value "
                "values (coalesce(:id, nextval(pg_get_serial_sequence('supplier_portal_quote_draft', 'id'))), "
                ":supplier, :rfq, :rfq_revision, :author, :revision, :state, :file, cast(:lines as jsonb), "
                "cast(:issues as jsonb), cast(:evidence as jsonb), :quote, :policy, :valid_until, :remarks, "
                ":payment_days, :freight_included, :freight, :warranty_months, :packing_forwarding, :insurance, "
                ":one_off_charge, :one_off_label, :price_basis, :price_metal, :price_base_rate, :price_base_uom) "
                "returning *"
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
            "rfq": row["rfq_no"],
            "revision": row["revision"],
            "state": row["state"],
            "valid_until": row["valid_until"],
            "has_remarks": bool(row["remarks"]),
            **{
                field: row[field]
                for field in ("payment_days", "freight_included", "freight", "warranty_months", *OPTIONAL_TERMS)
                if field in ("payment_days", "freight_included", "freight", "warranty_months") or row[field] is not None
            },
        },
        reason=" ".join(issue["field"] for issue in _reading_issues(row["issues"])) or None,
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
        offered = lines or []
        evidence: list[dict[str, Any]] = []
        read_notes: list[str] = []
        file_id = None
        if file is not None:
            suffix, mime = _check_file(file[1], file[0], ctx.policy.max_upload_bytes)
            if lines is None:
                invited = _invited(ctx, rfq_no)
                offered, evidence = extract(
                    ctx, rfq_no, file[1], suffix, set(invited), filename=file[0], notes=read_notes
                )
                # An extracted value outside the invitation remains for the supplier to fill in.
                for line in offered:
                    if line.qty is not None and line.qty > invited[line.line_no]:
                        line.qty = None
                        evidence = [e for e in evidence if (e["line_no"], e["field"]) != (line.line_no, "qty")]
        issues = validate_offer(ctx, rfq_no, offered, now.astimezone(IST).date(), metadata)
        issues.extend({"field": note, "code": "unread_document"} for note in read_notes)
        if file is not None:
            saved = files.save_file(
                ctx.db,
                ctx.tenant,
                file[1],
                filename=file[0],
                content_type=mime,
                doc_type="portal_quote",
                uploaded_by=None,
                commit=False,
            )
            file_id = saved.id
        return _insert(
            ctx,
            rfq=rfq_no,
            rfq_revision=rfq_revision,
            revision=1,
            lines=_values(offered),
            issues=issues,
            evidence=evidence,
            file=file_id,
            **metadata,
        )

    payload = [rfq_revision, _values(lines or [])]
    if file is not None and lines is not None:
        payload.append("attachment")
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
        terms_to_save = {field: row[field] for field in TERM_FIELDS}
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
            issues=[
                *validate_offer(ctx, row["rfq_no"], lines, now.astimezone(IST).date(), terms_to_save),
                *_reading_issues(row["issues"]),
            ],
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


def _submit_terms(ctx: PortalContext, lines: list[Line], row: Any, day: date) -> str:
    terms = {field: row[field] for field in TERM_FIELDS}
    issues = validate_offer(ctx, row["rfq_no"], lines, day, terms)
    for issue in issues:
        field = issue["field"]
        if field == "delivery_on":
            raise portal.invalid(f"Enter a delivery date for line {issue['line_no']}.")
        if field == "freight":
            raise portal.invalid("Enter the freight amount when it is charged separately.")
        if field in REQUIRED_TERMS:
            raise portal.invalid(REQUIRED_TERMS[field])
    days = terms["payment_days"]
    code = replies._payment_code(ctx.db, days)
    if code is None:
        raise portal.invalid(
            f"The buyer has no single payment term for {days} days. Ask the buyer which days to quote."
        )
    return code


def _enter_quote(
    ctx: PortalContext, row: Any, offers: list[quotes.QuoteLineInput], payment_code: str, day: date, now: datetime
) -> str:
    ref = f"{row['id']}:{row['revision']}"
    remarks = row["remarks"]
    if row["freight_included"]:
        remarks = "\n".join(filter(None, (remarks, "Freight included in the quoted price.")))
    data = quotes.QuoteInput(
        supplier_code=ctx.supplier,
        lines=offers,
        valid_until=row["valid_until"],
        payment_terms_code=payment_code,
        freight=row["freight"] or Decimal(0),
        packing_forwarding=row["packing_forwarding"] or Decimal(0),
        insurance=row["insurance"] or Decimal(0),
        one_off_charge=row["one_off_charge"] or Decimal(0),
        one_off_label=row["one_off_label"],
        freight_included=row["freight_included"],
        price_basis=row["price_basis"] or "firm",
        price_metal=row["price_metal"],
        price_base_rate=row["price_base_rate"],
        price_base_uom=row["price_base_uom"],
        warranty_months=row["warranty_months"],
        remarks=remarks,
        channel="portal",
        document_ref=f"portal:{ref}",
        sender_address=ctx.email,
        contact_id=ctx.contact_id,
        received_on=day,
    )
    actor = Actor("supplier", ctx.supplier, acts_as=ctx.actor.identity)
    try:
        quote_no = quotes.enter_portal_quote(ctx.db, row["rfq_no"], data, actor, now=now)
    except quotes.QuoteInputError as exc:
        raise portal.invalid(str(exc)) from None
    except quotes.QuoteError as exc:
        raise PortalError(409, "quote_refused", str(exc)) from None

    if reading_issues := _reading_issues(row["issues"]):
        audit.record(
            ctx.db,
            replies.SERVICE,
            "quote_draft.create",
            "quote",
            quote_no,
            after={"rfq": row["rfq_no"], "portal_draft": row["id"]},
            reason=" ".join(issue["field"] for issue in reading_issues),
        )

    # Keep the ingress receipt in the same transaction as the reviewed draft and canonical quote.
    result = asdict(autopilot_buying.QuoteResult(quote_no, row["id"], "accepted", []))
    ctx.db.execute(
        text("""
            insert into autopilot_quote_ingress (rfq_no, supplier_code, source, source_ref, result)
            values (:rfq, :supplier, 'portal', :ref, cast(:result as jsonb))
        """),
        {"rfq": row["rfq_no"], "supplier": ctx.supplier, "ref": ref, "result": portal.json_data(result)},
    )
    audit.record(ctx.db, ctx.actor, "autopilot.quote_ingress", "rfq", row["rfq_no"], after=result)
    return quote_no


def submit_quote(ctx: PortalContext, draft_id: int, *, revision: int, key: str, now: datetime) -> dict[str, Any]:
    require_tenant(ctx.db, ctx.tenant)
    draft_row = _row(ctx, draft_id)

    def write() -> dict[str, Any]:
        autopilot_release.lock_cases(ctx.db, autopilot_release.rfq_cases(ctx.db, draft_row["rfq_no"]))
        row = _current(ctx, draft_id, revision, now)
        lines = [Line.model_validate(line) for line in row["lines"]]
        day = now.astimezone(IST).date()
        if not lines:
            raise portal.invalid("Select at least one line to offer.")
        payment_code = _submit_terms(ctx, lines, row, day)
        offers = _canonical(lines, day)
        quote_no = _enter_quote(ctx, row, offers, payment_code, day, now)
        submitted = _insert(
            ctx,
            id=draft_id,
            rfq=row["rfq_no"],
            rfq_revision=row["rfq_revision"],
            revision=revision + 1,
            lines=row["lines"],
            issues=_reading_issues(row["issues"]),
            evidence=row["evidence"],
            file=row["file_id"],
            quote=quote_no,
            state="submitted",
            **{field: row[field] for field in TERM_FIELDS},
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
            **{field: submitted[field] for field in TERM_FIELDS},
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
