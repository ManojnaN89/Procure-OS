"""Resolve the assistant's references to readable records."""

import re
from dataclasses import dataclass
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.invoices import track
from p2p.mrp import service as mrp
from p2p.platform import permissions
from p2p.platform.routing import TenantContext
from p2p.platform.rows import rows
from p2p.platform.sod import user

# Keep the standard series aligned with UI.documents. The tenant's number series also applies.
_PREFIXES = "REQ PR MR SC MRP RFQ PO GRN PI INV PAY PYR MO PRO SRN CNT"
_TOKEN = re.compile(r"(?<![\w-])[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*(?![\w-])")
_GSTIN = re.compile(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[A-Z0-9]", re.ASCII)
_SUPPLIER_CODE = re.compile(r"\bsupplier code\s+([A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*)", re.IGNORECASE)
_DIRECT = {
    "request": ("requests", "requisitions", "Purchase request"),
    "rfq": ("quotations", "rfqs", "RFQ"),
    "po": ("orders_read", "purchase-orders", "Purchase order"),
    "goods_receipt": ("receiving", "receiving", "Goods receipt"),
    "invoice": ("invoices", "invoices", "Invoice"),
    "payment_run": ("payments", "payments", "Payment run"),
}
_TRACE_LABELS = {
    "payment": "Payment",
    "production_order": "Production order",
    "material_request": "Material request",
    "service_entry": "Service receipt",
}
_SCREENS = permissions.SCREENS


@dataclass(frozen=True)
class Record:
    ref: str
    title: str
    href: str

    def links(self) -> list[dict[str, str]]:
        return [{"label": label, "href": self.href} for label in dict.fromkeys((self.ref, self.title))]


class Records:
    def __init__(self, db: Session, ctx: TenantContext) -> None:
        self.db = db
        self.ctx = ctx
        self.reader = track.Reader(db, ctx.user_id)
        self.series = {
            kind: prefix for kind, prefix in db.execute(text("select document_type, upper(prefix) from number_series"))
        }
        self.prefixes = set(_PREFIXES.split()) | set(self.series.values())
        self.cache: dict[str, Record | None] = {}

    def references(self, value: str) -> list[str]:
        refs = (
            token
            for match in _TOKEN.finditer(value)
            if self.is_document_number(token := match[0].upper())
            or _GSTIN.fullmatch(token)
            or token.startswith(("SUP-", "VND-"))
        )
        return list(dict.fromkeys(refs))

    def is_document_number(self, token: str) -> bool:
        return any(token.startswith(prefix + sep) for prefix in self.prefixes for sep in ("-", "/", "_", "."))

    def may(self, screen: str) -> bool:
        return permissions.can_any(self.db, self.ctx.user_id, *_SCREENS[screen])

    def supplier_matches(self, tokens: list[str]) -> list[Record]:
        if not tokens or not self.may("suppliers"):
            return []
        found = rows(
            self.db,
            "select code, coalesce(trade_name, legal_name) as name from supplier "
            "where upper(code) = any(:tokens) or upper(gstin) = any(:tokens) order by code",
            tokens=tokens,
        )
        return [Record(row["code"], row["name"], f"#/vendors/{quote(row['code'], safe='')}") for row in found]

    def document(self, ref: str) -> Record | None:
        if ref not in self.cache:
            self.cache[ref] = self._document(ref)
        return self.cache[ref]

    def _document(self, ref: str) -> Record | None:
        from p2p.invoices import service as invoices  # noqa: PLC0415
        from p2p.platform import material_api, payment_api, ui_api  # noqa: PLC0415

        number = quote(ref, safe="")
        prefix = ref.partition("-")[0]
        try:
            if prefix in {"MRP", self.series.get("mrp_run")}:
                mrp.run_header(self.db, ref, user(self.ctx.user_id), "mrp.run")
                return Record(ref, f"MRP run {ref}", f"#/mrp/{number}")
            if prefix in {"SC", self.series.get("stock_check")}:
                permissions.need_any(self.db, self.ctx.user_id, "stock.view", "material.manage", "mrp.release")
                check = material_api.stock_check_record(ref, self.db, self.ctx)
                if self.reader.has("material_request", check["mr_no"], "stock.view", "material.manage", "mrp.release"):
                    return Record(ref, f"Stock check {ref}", f"#/store-check/{number}")
                return None
            if prefix in {"CNT", self.series.get("contract")}:
                permissions.need_screen(self.db, self.ctx.user_id, "contracts")
                ui_api.get_contract(ref, self.db, self.ctx)
                return Record(ref, f"Contract {ref}", f"#/contracts/{number}")
            found = track.document_key(self.db, ref)
            if not found:
                return None
            kind, ref = found
            number = quote(ref, safe="")
            screen, route, label = _DIRECT.get(kind, ("", "track", _TRACE_LABELS.get(kind, "")))
            if kind == "payment_run":
                payment_api._may_read(self.db, self.ctx, ref)  # noqa: SLF001 - same check as the run detail
                return Record(ref, f"{label} {ref}", f"#/{route}/{number}")
            if kind == "production_order":
                if self.reader.has(kind, ref, *_SCREENS["plan"]):
                    return Record(ref, f"{label} {ref}", f"#/plan-tracker?plan={number}")
            if kind == "material_request" and self.reader.has(kind, ref, "stock.view", "material.manage"):
                return Record(ref, f"{label} {ref}", f"#/material-requests/{number}")
            if (
                kind == "service_entry"
                and self.reader.can_read(kind, ref)
                and permissions.can_anywhere(self.db, self.ctx.user_id, "request.view_own")
            ):
                return Record(ref, f"{label} {ref}", f"#/services?tab=done&entry={number}")
            if kind == "request":
                if self.may(screen) and self.reader.can_read(kind, ref):
                    return Record(ref, f"{label} {ref}", f"#/{route}/{number}")
            elif kind == "invoice":
                if self.reader.can_read(kind, ref) and invoices.can_read(self.db, self.ctx.user_id, ref):
                    return Record(ref, f"{label} {ref}", f"#/{route}/{number}")
            elif screen and self.reader.has(kind, ref, *_SCREENS[screen]):
                return Record(ref, f"{label} {ref}", f"#/{route}/{number}")
            if permissions.can_anywhere(self.db, self.ctx.user_id, "track.view") and self.reader.can_read(kind, ref):
                return Record(ref, f"{label} {ref}", f"#/track/{number}?view=document")
        except mrp.NoSuchRun:
            return None
        except HTTPException as exc:
            if exc.status_code not in {403, 404}:
                raise
        return None

    def lookup(self, question: str) -> tuple[bool, list[Record]]:
        refs = self.references(question)
        tokens = [match[0].upper() for match in _TOKEN.finditer(question)]
        # Workspace codes can be plain alphanumeric (S1) or hyphenated. A word such as NAV
        # in a request by supplier name belongs to the model's name search.
        codes = [token for token in tokens if "-" in token or (token[0].isalpha() and any(c.isdigit() for c in token))]
        if len(tokens) == 1:
            codes = tokens
        named_codes = [code.upper() for code in _SUPPLIER_CODE.findall(question)]
        found = [record for ref in refs if self.is_document_number(ref) and (record := self.document(ref))]
        found.extend(self.supplier_matches(list(dict.fromkeys(refs + codes + named_codes))))
        return bool(refs or named_codes or found), list(dict.fromkeys(found))

    def answer_links(self, answer: str) -> list[dict[str, str]]:
        docs = [
            record for ref in self.references(answer) if self.is_document_number(ref) and (record := self.document(ref))
        ]
        if self.may("suppliers"):
            # Match whole names from the supplier master, including legal names when the tool shows a trade name.
            by_name: dict[str, set[str]] = {}
            for row in rows(
                self.db,
                "select code, legal_name, trade_name from supplier where "
                "strpos(lower(:answer), lower(legal_name)) > 0 or strpos(lower(:answer), lower(trade_name)) > 0",
                answer=answer,
            ):
                for name in (row["legal_name"], row["trade_name"]):
                    if name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", answer, re.IGNORECASE):
                        by_name.setdefault(name, set()).add(row["code"])
            names = [
                {"label": name, "href": f"#/vendors/{quote(next(iter(codes)), safe='')}"}
                for name, codes in by_name.items()
                if len(codes) == 1
            ]
            supplier_codes = [match[0].upper() for match in _TOKEN.finditer(answer)]
            suppliers = [
                {"label": record.ref, "href": record.href}
                for record in self.supplier_matches(supplier_codes)
                if record.ref.casefold() in answer.casefold()
            ]
            return [link for doc in docs for link in doc.links()] + names + suppliers
        return [link for doc in docs for link in doc.links()]
