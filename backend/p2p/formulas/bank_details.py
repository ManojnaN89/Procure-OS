"""Bank details read off the text of a cancelled cheque, a bank's letter or a typed form, by patterns only.

Pure rules, no database and no model: identity and bank documents are never sent to an AI model (owner rule). The text
comes from our own reader (`platform/line_ocr.py`); this finds the IFSC, the account number, the MICR code, the account
holder, the bank and the branch, checks their form, and compares the holder with the supplier's legal name. What it finds
is a draft: a person confirms it through the supplier bank change (`masters/suppliers.py`).
"""

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from p2p.formulas.supplier_master import check_bank

# the fifth character of an IFSC is a zero; OCR often reads it as the letter O
_IFSC_LABEL = re.compile(r"IFS\s*C(?:\s*CODE)?\s*(?:NO\.?)?\s*[:.\-]?\s*([A-Z0-9][A-Z0-9 \-]{9,16})", re.I)
_IFSC_ANY = re.compile(r"(?<![A-Z0-9])([A-Z]{4}0[A-Z0-9]{6})(?![A-Z0-9])")
_ACCOUNT_LABEL = re.compile(
    r"\b(?:A\s*/\s*C|ACCOUNT|ACCT|ACC|SAVINGS|CURRENT)\s*(?:NO|NUMBER|NUM|#)?\s*\.?\s*(?:IS|OF)?\s*[:\-#]?\s*"
    r"(\d(?:[\d \-]{7,24}\d))",
    re.I,
)
_MICR_LABEL = re.compile(r"MICR(?:\s*CODE)?\s*(?:NO\.?)?\s*[:.\-]?\s*(\d{9})(?!\d)", re.I)
_MICR_BAND = re.compile(r"(?<!\d)\d{6}\D{0,3}(\d{9})\D{0,3}\d{6}\D{0,3}\d{2}(?!\d)")
_MICR_RUN = re.compile(r"(?<!\d)\d{6}(\d{9})\d{6}\d{2}(?!\d)")
_DIGIT_RUN = re.compile(r"(?<![\dA-Z])(\d(?:[\d \-]{7,22}\d))(?![\dA-Z])", re.I)
_NOT_AN_ACCOUNT = re.compile(r"\b(?:PHONE|MOB|MOBILE|TEL|FAX|GST|GSTIN|PAN|CIN|PIN|CHEQUE|CHQ|MICR|DATE)\b", re.I)
_HOLDER_LABEL = re.compile(
    r"(?:ACCOUNT\s*HOLDER(?:'?S)?(?:\s*NAME)?|A\s*/\s*C\s*HOLDER(?:'?S)?(?:\s*NAME)?|A\s*/\s*C\s*NAME|ACCOUNT\s*NAME|"
    r"NAME\s*OF\s*(?:THE\s*)?(?:ACCOUNT\s*HOLDER|CUSTOMER|BENEFICIARY|ACCOUNT)|BENEFICIARY(?:\s*NAME)?|"
    r"CUSTOMER\s*NAME|NAME\s*OF\s*FIRM)\s*[:\-]\s*(.*)",
    re.I,
)
_HOLDER_CERTIFY = re.compile(
    r"CERTIFY\s+THAT\s+(?:M\s*/\s*S\.?\s+|MR\.?\s+|MRS\.?\s+|MS\.?\s+)?(.+?)\s+"
    r"(?:MAINTAINS?|IS\s+MAINTAINING|HOLDS?|IS\s+HOLDING|HAVING|HAS|BEARING|WITH)\b",
    re.I | re.S,
)
_HOLDER_FOR = re.compile(r"^\s*FOR\s+(?:M\s*/\s*S\.?\s+)?([A-Z][A-Z0-9&.,\-' ]{2,60})$", re.I)
_CUT = re.compile(r"\b(?:IFSC|A\s*/\s*C|ACCOUNT|MICR|BRANCH|PAN|GST)\b.*$", re.I)
_BANK_LINE = re.compile(r"\bBANK\b", re.I)
_BANK_PROSE = re.compile(r"((?:[A-Z][A-Za-z&]+\s+){1,3}Bank(?:\s+of\s+[A-Z][a-z]+)?(?:\s+(?:Ltd\.?|Limited))?)")
_BRANCH_LABEL = re.compile(r"BRANCH(?:\s*NAME)?\s*[:\-]\s*(.+)", re.I)
_DROPPED_WORDS = frozenset(
    {"M", "S", "MS", "MR", "MRS", "PVT", "PRIVATE", "LTD", "LIMITED", "LLP", "CO", "COMPANY", "THE", "AND"}
)
MATCH_FROM = 0.9  # a name score from here is the same name
PARTIAL_FROM = 0.5  # from here some of it matches (a shortened name, a missing word)
SAME_WORD = 0.85  # two words this alike are one word with a misread letter


@dataclass(frozen=True)
class BankDraft:
    account_no: str | None = None
    ifsc: str | None = None
    holder_name: str | None = None
    bank_name: str | None = None
    branch: str | None = None
    micr: str | None = None
    account_candidates: tuple[str, ...] = ()
    notes: list[str] = field(default_factory=list)  # what is doubtful, in words, for the person confirming


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def _clean_ifsc(raw: str) -> str | None:
    """The first 11 letters and digits of what follows the word IFSC, with the fifth character read as a zero."""
    packed = re.sub(r"[^A-Z0-9]", "", raw.upper())[:11]
    if len(packed) < 11:
        return None
    fixed = packed[:4] + "0" + packed[5:] if packed[4] in "OQ" else packed
    return fixed if not check_bank({"account_no": "000000000", "ifsc": fixed}).get("ifsc") else None


def find_ifsc(text: str) -> str | None:
    for m in _IFSC_LABEL.finditer(text):
        found = _clean_ifsc(m.group(1))
        if found:
            return found
    upper = text.upper()
    for m in _IFSC_ANY.finditer(upper):
        if re.search(r"\d", m.group(1)[5:]):  # a word like BANKOFINDIA has the shape but no digit in its branch part
            return m.group(1)
    return None


def find_micr(lines: list[str]) -> str | None:
    text = "\n".join(lines)
    labelled = _MICR_LABEL.search(text)
    if labelled:
        return labelled.group(1)
    for line in lines:
        band = _MICR_BAND.search(line) or _MICR_RUN.search(_digits(line) if len(_digits(line)) == 23 else "")
        if band:
            return band.group(1)
    return None


def _account_ok(value: str) -> bool:
    return not check_bank({"account_no": value, "ifsc": "AAAA0AAAAAA"}).get("account_no")


def find_accounts(lines: list[str], micr: str | None) -> tuple[str | None, tuple[str, ...], str | None]:
    """The account number, every number that could be one, and a note when it was found without account wording."""
    text = "\n".join(lines)
    labelled: list[str] = []
    for m in _ACCOUNT_LABEL.finditer(text):
        digits = _digits(m.group(1))
        if _account_ok(digits) and digits != micr and digits not in labelled:
            labelled.append(digits)
    if labelled:
        return (
            labelled[0],
            tuple(labelled),
            (
                f"{len(labelled)} account numbers found next to account wording; the first is shown"
                if len(labelled) > 1
                else None
            ),
        )
    loose: list[str] = []
    for line in lines:
        if _NOT_AN_ACCOUNT.search(line) or _MICR_BAND.search(line):
            continue
        for m in _DIGIT_RUN.finditer(line):
            digits = _digits(m.group(1))
            if _account_ok(digits) and digits != micr and digits not in loose:
                loose.append(digits)
    if len(loose) == 1:
        return loose[0], tuple(loose), "the account number was found without account wording next to it: check it"
    return None, tuple(loose), ("several numbers could be the account number" if loose else None)


def _holder(lines: list[str]) -> str | None:
    for i, line in enumerate(lines):
        m = _HOLDER_LABEL.search(line)
        if m:
            value = m.group(1).strip() or (lines[i + 1].strip() if i + 1 < len(lines) else "")
            value = _CUT.sub("", value).strip(" :-,.")
            if len(re.sub(r"[^A-Za-z]", "", value)) >= 3:
                return value
    certified = _HOLDER_CERTIFY.search(" ".join(lines))
    if certified:
        return certified.group(1).strip(" :-,.")
    for line in lines:
        m = _HOLDER_FOR.match(line)
        if m and "SIGNATORY" not in line.upper() and "AUTHORI" not in line.upper():
            return m.group(1).strip(" :-,.")
    return None


def _bank_name(lines: list[str]) -> str | None:
    for line in lines:
        if (
            _BANK_LINE.search(line)
            and len(line) <= 60
            and not re.search(r"\d", line)
            and not _HOLDER_LABEL.search(line)
        ):
            return _CUT.sub("", line).strip(" :-,.") or None
    prose = _BANK_PROSE.search(" ".join(lines))
    return prose.group(1).strip() if prose else None


def _branch(lines: list[str]) -> str | None:
    for line in lines:
        m = _BRANCH_LABEL.search(line)
        if m:
            return re.split(r"\b(?:IFSC|MICR|A\s*/\s*C|ACCOUNT)\b", m.group(1), flags=re.I)[0].strip(" :-,.") or None
    for line in lines:
        if re.search(r"\bBRANCH\b", line, re.I) and len(line) <= 60 and not re.search(r"\d{5}", line):
            return re.split(r"\b(?:IFSC|MICR|A\s*/\s*C|ACCOUNT)\b", line, flags=re.I)[0].strip(" :-,.") or None
    return None


def read_lines(lines: list[str]) -> BankDraft:
    """The draft the text gives: only what the patterns find; every doubt goes to `notes`."""
    lines = [ln.strip() for ln in lines if ln.strip()]
    text = "\n".join(lines)
    ifsc = find_ifsc(text)
    micr = find_micr(lines)
    account, candidates, note = find_accounts(lines, micr)
    notes = [note] if note else []
    if ifsc is None:
        notes.append("no IFSC found")
    if account is None and not candidates:
        notes.append("no account number found")
    return BankDraft(account, ifsc, _holder(lines), _bank_name(lines), _branch(lines), micr, candidates, notes)


# ---- the name on the account against the supplier's legal name -------------------------------------------------


def _words(name: str) -> list[str]:
    cleaned = re.sub(r"[^A-Z0-9 ]", " ", name.upper().replace("&", " AND "))
    return [w for w in cleaned.split() if w not in _DROPPED_WORDS]


def name_score(found: str, known: str) -> float:
    """0 to 1: the words the two names share (a word with one letter misread counts), over all their words."""
    a, b = _words(found), _words(known)
    if not a or not b:
        return 0.0
    left = list(b)
    shared = 0
    for word in a:
        best = max(left, key=lambda w: SequenceMatcher(None, word, w).ratio(), default=None)
        if best is not None and SequenceMatcher(None, word, best).ratio() >= SAME_WORD:
            shared += 1
            left.remove(best)
    return 2 * shared / (len(a) + len(b))


def name_verdict(found: str | None, known_names: list[str]) -> dict[str, object]:
    """match, partial or mismatch against the closest of the supplier's names (legal name, trade name)."""
    if not found or not _words(found):
        return {"verdict": "not_found", "score": 0.0, "against": None}
    names = [n for n in known_names if n and n.strip()]
    if not names:
        return {"verdict": "not_found", "score": 0.0, "against": None}
    score, against = max((name_score(found, n), n) for n in names)
    verdict = "match" if score >= MATCH_FROM else "partial" if score >= PARTIAL_FROM else "mismatch"
    return {"verdict": verdict, "score": round(score, 2), "against": against}


def ifsc_bank_note(bank_name: str | None, ifsc: str | None, banks: list[tuple[str, str]]) -> str | None:
    """A doubt when the IFSC belongs to another bank than the one named. `banks` is (name, IFSC prefix) from the bank
    list; a bank that is not on the list is not judged."""
    if not bank_name or not ifsc:
        return None
    named = next((b for b in banks if b[1] and _words(b[0]) == _words(bank_name)), None)
    if named is None or ifsc.upper().startswith(named[1].upper()):
        return None
    owner = next((name for name, prefix in banks if prefix and ifsc.upper().startswith(prefix.upper())), "another bank")
    return f"the IFSC {ifsc.upper()} is of {owner}, not {named[0]}: check it"


# ---- is the candidate's account on the document ----------------------------------------------------------------


def found_on_document(lines: list[str], account_no: str, ifsc: str) -> dict[str, bool]:
    """Whether the account number and the IFSC a person typed can be read on the document (spaces and dashes ignored)."""
    squashed = [re.sub(r"[\s\-]", "", ln.upper()) for ln in lines]
    wanted_ifsc = ifsc.strip().upper()
    ifsc_hit = any(wanted_ifsc in s or wanted_ifsc[:4] + "O" + wanted_ifsc[5:] in s for s in squashed)
    return {"account": any(account_no.strip() in s for s in squashed), "ifsc": ifsc_hit}
