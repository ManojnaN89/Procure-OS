"""Reading a statement whose columns are not ours: a bank's own export or a supplier's own ledger.

By code only: find the row that holds the column headings (banks put account information above it and totals below),
propose which column is which from known names, let a person confirm that once for a bank account or a supplier, save it
as data (`erp_column_map`, kind `bank_statement:<account>` or `vendor_statement:<supplier>`) and read that account's or
supplier's later files with it. The files of our own template need no confirmation. No model is used.

One class per kind of statement (`BankLayout`, `VendorLayout`) says which fields it has and what it must find.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from p2p.invoices.service import InvoiceError
from p2p.masters import importer
from p2p.platform import parsing
from p2p.platform.sod import Actor

HEADER_SEARCH_ROWS = 60  # account information and the bank's address come before the headings, never this many lines
SAMPLES = 3
OPTION_PREFIX = "_"  # a saved mapping's non-column choices, like `_debit_is`


def norm(cell: object) -> str:
    """A column heading as plain words: 'Withdrawal Amt.' -> 'withdrawal amt', 'Balance (INR )' -> 'balance'."""
    words = re.sub(r"\(.*?\)", " ", str(cell or "").lower())
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", words)).strip()


class NeedsMapping(InvoiceError):
    """The file's columns are not ones we know for this account or supplier: a person confirms the proposal first."""

    def __init__(self, message: str, proposal: dict[str, Any]) -> None:
        super().__init__(message)
        self.proposal = proposal


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    names: tuple[str, ...]  # the headings banks and suppliers use (normalised)
    template: tuple[str, ...] = ()  # the headings our own templates and older imports use


@dataclass
class Proposal:
    header_row: int | None
    mapping: dict[str, str] = field(default_factory=dict)  # field name -> the heading as written in the file
    exact: bool = False  # every heading is one our own template uses, and the headings are on the first line
    problems: list[str] = field(default_factory=list)


class Layout:
    """What one kind of statement has in its columns, and what it cannot be read without."""

    kind = ""
    owner_word = ""
    hint = ""
    fields: tuple[Field, ...] = ()

    @classmethod
    def key(cls, owner: str) -> str:
        return f"{cls.kind}:{owner}"

    @classmethod
    def missing(cls, mapping: dict[str, str]) -> list[str]:
        raise NotImplementedError

    @classmethod
    def propose(cls, rows: list[list[str]]) -> Proposal:
        best: Proposal | None = None
        for i, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
            found = cls._row_mapping(row)
            if not found:
                continue
            candidate = Proposal(i, found, i == 0 and cls._is_template(found), cls.missing(found))
            if not candidate.problems:
                return candidate
            if best is None or len(found) > len(best.mapping):
                best = candidate
        return best or Proposal(None, {}, False, ["no row of the file looks like the column headings"])

    @classmethod
    def _row_mapping(cls, row: list[str]) -> dict[str, str]:
        """Each field's heading: the names banks and suppliers use first, then the names of our own template for the
        fields still without one (so 'Transaction Date' is the date and 'Value Date' the value date)."""
        mapping: dict[str, str] = {}
        taken: set[int] = set()
        for use_template in (False, True):
            for f in cls.fields:
                if f.name in mapping:
                    continue
                wanted = {norm(n) for n in (f.template if use_template else f.names)}
                for i, cell in enumerate(row):
                    if i not in taken and cell.strip() and norm(cell) in wanted:
                        mapping[f.name] = cell.strip()
                        taken.add(i)
                        break
        return mapping

    @classmethod
    def _is_template(cls, mapping: dict[str, str]) -> bool:
        """Every heading is written exactly as our template writes it (case and underscores aside; no dots or slashes)."""
        by_name = {f.name: f for f in cls.fields}

        def plain(value: str) -> str:
            return value.strip().lower().replace("_", " ")

        return all(plain(header) in {plain(t) for t in by_name[name].template} for name, header in mapping.items())

    @classmethod
    def locate(cls, rows: list[list[str]], mapping: dict[str, str]) -> tuple[int, dict[str, int]] | None:
        """The heading row and each field's column, for a saved mapping; None when no row has all its headings."""
        wanted = {name: norm(header) for name, header in mapping.items() if not name.startswith(OPTION_PREFIX)}
        for i, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
            cells = [norm(c) for c in row]
            if all(heading in cells for heading in wanted.values()):
                return i, {name: cells.index(heading) for name, heading in wanted.items()}
        return None

    @classmethod
    def columns_of(cls, rows: list[list[str]], header_row: int, mapping: dict[str, str]) -> dict[str, int]:
        cells = [norm(c) for c in rows[header_row]]
        return {n: cells.index(norm(h)) for n, h in mapping.items() if not n.startswith(OPTION_PREFIX)}

    @classmethod
    def describe(cls, rows: list[list[str]], proposal: Proposal) -> dict[str, Any]:
        """The proposal as a screen shows it: each field with the heading found and sample values from the file."""
        if proposal.header_row is None:
            return {"header_row": None, "columns": [], "problems": proposal.problems, "unmapped": []}
        cols = cls.columns_of(rows, proposal.header_row, proposal.mapping)
        body = rows[proposal.header_row + 1 :]
        used = set(cols.values())
        return {
            "header_row": proposal.header_row + 1,
            "columns": [
                {
                    "field": f.name, "label": f.label, "header": proposal.mapping.get(f.name),
                    "samples": [r[cols[f.name]] for r in body if f.name in cols and cols[f.name] < len(r) and r[cols[f.name]].strip()][:SAMPLES],
                }
                for f in cls.fields
            ],
            "unmapped": [c for i, c in enumerate(rows[proposal.header_row]) if i not in used and c.strip()],
            "problems": proposal.problems,
        }  # fmt: skip

    @classmethod
    def resolve(
        cls, db: Session | None, rows: list[list[str]], owner: str
    ) -> tuple[int, dict[str, int], dict[str, str]]:
        """How to read this file for this owner: (heading row, field columns, the mapping). Our own template needs
        nothing saved; a saved mapping is used when the file has its headings; else a person confirms a proposal."""
        saved = importer.current_mapping(db, cls.key(owner))[1] if db is not None else {}
        if saved:
            found = cls.locate(rows, saved)
            if found is not None:
                return found[0], found[1], saved
        proposal = cls.propose(rows)
        if proposal.header_row is not None and proposal.exact and not proposal.problems:
            return proposal.header_row, cls.columns_of(rows, proposal.header_row, proposal.mapping), proposal.mapping
        described = cls.describe(rows, proposal)
        described["saved"] = bool(saved)
        if proposal.problems:
            raise InvoiceError(f"the file could not be read: {'; '.join(proposal.problems)}{cls.hint}")
        why = (
            f"this {cls.owner_word}'s saved columns are not in the file" if saved
            else f"the columns of this {cls.owner_word}'s file have not been confirmed yet"
        )  # fmt: skip
        raise NeedsMapping(f"{why}: check the columns found and confirm them once", described)

    @classmethod
    def save(
        cls, db: Session, actor: Actor, owner: str, rows: list[list[str]], chosen: dict[str, str], reason: str | None
    ) -> int:
        """A person's confirmed mapping (field -> heading) for the owner; each heading must be in the file."""
        names = {f.name for f in cls.fields}
        options = {k: v for k, v in chosen.items() if k.startswith(OPTION_PREFIX)}
        mapping = {k: v for k, v in chosen.items() if k in names and str(v).strip()}
        problems = cls.missing(mapping)
        if problems:
            raise InvoiceError("; ".join(problems))
        found = cls.locate(rows, mapping)
        if found is None:
            raise InvoiceError("these headings are not all on one line of the file")
        version = importer.save_column_mapping(
            db, actor, cls.key(owner), {**mapping, **options}, reason=reason or "confirmed"
        )
        db.commit()
        return version


# ---- bank statements -------------------------------------------------------------------------------------------


class BankLayout(Layout):
    kind = "bank_statement"
    owner_word = "bank account"
    fields = (
        Field("date", "Date", ("txn date", "transaction date", "tran date", "trans date", "txn dt", "posting date",
                               "post date", "transaction dt", "booking date"),
              ("date", "paid on", "value date", "txn date", "transaction date", "posting date")),
        Field("value_date", "Value date", ("value date", "value dt", "val date", "val dt")),
        Field("reference", "Reference", (), ("reference",)),
        Field("narration", "Narration", ("narration", "description", "particulars", "remarks", "transaction remarks",
                                         "transaction description", "details", "transaction details", "txn description"),
              ("narration", "description", "remarks", "particulars")),
        Field("utr", "UTR or cheque no", ("chq ref no", "ref no cheque no", "cheque no", "cheque number", "chq no",
                                          "chq ref number", "ref no", "reference no", "reference number", "instrument no",
                                          "cheque ref no", "chq number", "txn ref no", "transaction ref no", "utr number",
                                          "utr ref no", "utr", "bank reference", "bank ref", "txn id", "transaction id"),
              ("utr", "utr no", "utr number", "bank reference", "bank ref", "txn id", "transaction id")),
        Field("debit", "Money out", ("withdrawal amt", "withdrawal amount", "withdrawals", "debit amt", "debit amount",
                                     "dr amount", "dr amt", "debits", "debit", "withdrawal", "dr"),
              ("debit", "debit amount", "withdrawal", "withdrawal amt")),
        Field("credit", "Money in", ("deposit amt", "deposit amount", "deposits", "credit amt", "credit amount",
                                     "cr amount", "cr amt", "credits", "credit", "deposit", "cr"),
              ("credit", "credit amount", "deposit", "deposit amount")),
        Field("amount", "Amount (one column)", ("amount", "txn amount", "transaction amount", "amount inr"), ("amount",)),
        Field("drcr", "Debit or credit marker", ("dr cr", "cr dr", "debit credit", "type", "txn type", "transaction type",
                                                 "dr cr indicator", "cr dr indicator")),
        Field("balance", "Balance", ("balance", "closing balance", "running balance", "available balance", "bal")),
    )  # fmt: skip

    @classmethod
    def _row_mapping(cls, row: list[str]) -> dict[str, str]:
        mapping = super()._row_mapping(row)
        if "date" not in mapping and "value_date" in mapping:  # a statement with only a value date
            mapping["date"] = mapping.pop("value_date")
        return mapping

    @classmethod
    def missing(cls, mapping: dict[str, str]) -> list[str]:
        out = []
        if "date" not in mapping:
            out.append("a date column is needed")
        if not {"narration", "reference", "utr"} & mapping.keys():
            out.append("a narration, reference or cheque number column is needed")
        if not {"debit", "credit"} & mapping.keys() and "amount" not in mapping:
            out.append("an amount column (or debit and credit columns) is needed")
        return out


# ---- a supplier's statement of account ---------------------------------------------------------------------------


class VendorLayout(Layout):
    kind = "vendor_statement"
    owner_word = "supplier"
    hint = " (or use the columns of the template: date,type,document_no,amount,reference)"
    fields = (
        Field("date", "Date", ("txn date", "voucher date", "posting date", "doc dt", "invoice dt"),
              ("date", "doc date", "document date", "invoice_date", "invoice date", "txn date")),
        Field("doc_type", "Type", ("vch type", "voucher type", "transaction type", "txn type", "doc type"),
              ("type", "document type", "doc type")),
        Field("doc_no", "Document number", ("vch no", "voucher no", "voucher number", "invoice no", "bill no", "ref no",
                                            "document no", "doc no", "reference no", "inv no", "number"),
              ("document_no", "document no", "doc no", "number", "supplier_invoice_no", "invoice no", "bill no")),
        Field("description", "Particulars", ("particulars", "narration", "description", "details", "remarks"),
              ("reference", "narration", "remarks", "utr")),
        Field("debit", "Debit", ("debit", "debit amount", "dr", "dr amount", "debit amt")),
        Field("credit", "Credit", ("credit", "credit amount", "cr", "cr amount", "credit amt")),
        Field("amount", "Amount (one column)", ("amount", "value"), ("amount", "value", "debit/credit")),
        Field("balance", "Balance", ("balance", "closing balance", "running balance")),
    )  # fmt: skip

    @classmethod
    def missing(cls, mapping: dict[str, str]) -> list[str]:
        out = []
        if "date" not in mapping:
            out.append("a date column is needed")
        if "doc_no" not in mapping:
            out.append("a document (voucher or invoice) number column is needed")
        if not {"debit", "credit"} & mapping.keys() and "amount" not in mapping:
            out.append("an amount column (or debit and credit columns) is needed")
        return out


# ---- the file -------------------------------------------------------------------------------------------------


def read_rows(data: bytes, filename: str) -> list[list[str]]:
    """The rows of a CSV or Excel file (the first sheet with data), empty lines left out."""
    if Path(filename).suffix.lower() not in (".csv", ".xlsx", ".xlsm"):
        raise InvoiceError("a statement must be a .csv or .xlsx file (save an older .xls file as .xlsx)")
    doc = parsing.parse_document(data, filename)
    if not doc.tables:
        raise InvoiceError("the statement is empty")
    return [[c.strip() for c in row] for row in doc.tables[0].rows]
