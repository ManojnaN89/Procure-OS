"""What a sensitive value looks like (the patterns behind ai_steps/masking.py).

Each detector finds spans of one kind in a text. Nothing here replaces anything: the masking session collects the spans of
every detector and the dictionary, drops the overlaps and writes the placeholders.

Left as written, on purpose: item and PO numbers, quantities, prices, dates, HSN codes, e-way bill numbers (12 digits),
and a bare 6-digit number (a PIN is masked only with its label or after a state or city name).
"""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

# What the model gets back is never restored for these: a model must not be able to ask for them.
NEVER_RESTORED = frozenset({"PAN", "AADHAAR", "ACCOUNT", "IFSC", "CIN", "TAN", "DOCNO", "UDYAM"})


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    kind: str


Detector = Callable[[str], Iterator[Span]]

_STATES = (
    "andhra pradesh|arunachal pradesh|assam|bihar|chhattisgarh|goa|gujarat|haryana|himachal pradesh|jharkhand|karnataka|"
    "kerala|madhya pradesh|maharashtra|manipur|meghalaya|mizoram|nagaland|odisha|orissa|punjab|rajasthan|sikkim|"
    "tamil nadu|telangana|tripura|uttar pradesh|uttarakhand|west bengal|delhi|new delhi|chandigarh|puducherry|"
    "jammu and kashmir|jammu & kashmir|ladakh|mumbai|pune|nashik|nagpur|thane|aurangabad|chennai|coimbatore|"
    "bengaluru|bangalore|mysuru|hyderabad|kolkata|ahmedabad|surat|vadodara|rajkot|jaipur|lucknow|kanpur|noida|"
    "gurgaon|gurugram|faridabad|ludhiana|indore|bhopal|kochi|cochin|visakhapatnam|patna|ranchi|bhubaneswar"
)


def _find(pattern: re.Pattern[str], kind: str, group: int = 0, check: Callable[[str], bool] | None = None) -> Detector:
    def detect(text: str) -> Iterator[Span]:
        for m in pattern.finditer(text):
            if m.start(group) >= 0 and (check is None or check(m.group(group))):
                yield Span(m.start(group), m.end(group), kind)

    return detect


def _digits(value: str) -> int:
    return sum(c.isdigit() for c in value)


def _after_country_code(value: str) -> bool:
    return 9 <= _digits(value) - 2 - 2 * value.startswith("00") <= 12


_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")
_GSTIN = re.compile(r"(?<![A-Za-z0-9])\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]", re.I)  # may run into the next word
_CIN = re.compile(r"(?<![A-Za-z0-9])[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}(?![A-Za-z0-9])", re.I)
_PAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}\d{4}[A-Z](?![A-Za-z0-9])", re.I)
_TAN = re.compile(r"(?i)\btan\b[\s:#.\-]*([A-Z]{4}\d{5}[A-Z])(?![A-Za-z0-9])")
# UDYAM-MH-26-0000123: state letters, two digits, seven digits, with any separator (or none) between the parts
_UDYAM = re.compile(r"(?<![A-Za-z0-9])UDYAM[\s\-_./]*[A-Z]{2}[\s\-_./]*\d{2}[\s\-_./]*\d{7}(?!\d)", re.I)
_IFSC = re.compile(r"(?<![A-Za-z0-9])[A-Z]{4}0[A-Z0-9]{6}(?![A-Za-z0-9])", re.I)
_AADHAAR_SPACED = re.compile(r"(?<!\d)[2-9]\d{3}[ -]\d{4}[ -]\d{4}(?!\d)")
_AADHAAR_WORDED = re.compile(r"(?i)(?:aadhaa?r|\buid\b)[^\d\n]{0,30}([2-9]\d{3}[ -]?\d{4}[ -]?\d{4})(?!\d)")
# A number of 9 to 18 digits (solid or in groups) on the same line as account wording, at most 40 characters after it.
_ACCOUNT = re.compile(
    r"(?i)(?:account|a/c|acct|\bac\b|bank|iban|beneficiary)[^\n]{0,40}?(?<!\d)(\d{9,18}|\d{3,5}(?:[ \-]\d{3,5}){2,4})(?!\d)"
)
_PHONE = re.compile(
    r"""(?x)
    (?<![\w/.,\[])(?<!\d-)
    (?:
        (?:\+|00)91[\s\-.]*\(?0?\)?[\s\-.]*\d{5}[\s\-.]?\d{5}
      | (?:\+|00)91[\s\-.]*\d{10}
      | (?:\+|00)91[\s\-.]*\(0\)[\s\-.]*\d{2,4}(?:[\s\-.]*\d{3,4}){2}
      | (?:\+|00)91[\s\-.]*\(?\d{2,4}\)?[\s\-.]*\d{6,8}
      | 91[\s\-]\d{5}[\s\-]?\d{5}
      | 0?[6-9]\d{9}
      | [6-9]\d{4}[\s\-]\d{5}
      | \(?0\d{2,4}\)?[\s\-]\d{6,8}
      | \(?0\d{2,4}\)?[\s\-]\d{3,4}[\s\-]\d{3,4}
    )
    (?![\w]|[.,]\d)
    """
)
# a number written with the country code and any grouping (+91-80-2345-0000, +91 (0) 20 2765 4321): 9 to 11 digits follow it
_PHONE_INTL = re.compile(r"(?<![\w/.,\[])(?:\+|(?<!\d)00)91[\s\-.()]*\d[\d\s\-.()]{6,17}\d")
_PIN_LABELLED = re.compile(r"(?i)\b(?:pin(?:[\s\-]?code)?|post(?:al)?[\s\-]?code|zip)\b[\s:.\-#]*(\d{3}\s?\d{3})(?!\d)")
_PIN_AFTER_PLACE = re.compile(rf"(?i)\b(?:{_STATES})\b[\s,.\-–]*([1-9]\d{{2}}\s?\d{{3}})(?!\d)")
_HONORIFIC = re.compile(
    r"\b(?i:mr|mrs|ms|miss|shri|smt|sri|dr|prof|er)\.?\s+[A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){0,2}"
)
_NAME = r"[A-Z][A-Za-z.'\-]+(?:[ \t]+[A-Z][A-Za-z.'\-]+){0,3}"
_LABELLED_NAME = re.compile(
    r"(?i:\b(?:contact person|contact name|contact|attn|attention|kind attention|kind attn|authori[sz]ed signatory|"
    r"signatory|prepared by|approved by|requested by|requester|sales contact|proprietor|account holder|"
    r"beneficiary name|holder name|name of (?:the )?(?:person|contact))\b)[ \t]*[:\-–][ \t]*(" + _NAME + ")"
)
_SIGNATURE = re.compile(
    r"(?im)^[ \t]*(?:best |warm |kind |with )?(?:regards|thanks|thank you|sincerely|yours (?:sincerely|faithfully|truly)|"
    r"thanks (?:and|&) regards)[,.! \t]*\n+[ \t]*(" + _NAME + r")[ \t]*$"
)
_NOT_NAMES = frozenset(
    "sir madam sirs team all supplier suppliers vendor customer colleagues buyer buyers finance accounts purchase "
    "store stores everyone sales support procurement manager details person information number name us now "
    "quotation quote order invoice request item items payment delivery price prices date today tomorrow "
    "monday tuesday wednesday thursday friday saturday sunday january february march april may june july august "
    "september october november december please kindly again later back office plant warehouse unit account "
    "mumbai pune delhi chennai kolkata nashik nagpur thane noida gurgaon bengaluru bangalore hyderabad ahmedabad "
    "surat vadodara rajkot jaipur lucknow kanpur indore bhopal kochi patna ranchi maharashtra gujarat karnataka "
    "kerala punjab haryana rajasthan telangana odisha bihar assam goa".split()
)
_FIRST = r"[A-Z][a-z]{2,}(?:[ \t]+[A-Z][a-z]{2,})?"
_GREETED = re.compile(
    r"(?i:\b(?:dear|hi|hello|thanks|thank you|regards|best regards|attn\.?|attention|kind attention|call|contact|ask|"
    r"speak to|spoke with|spoke to|talk to|ping|cc))\b[ \t]*[,:\-\u2013]?[ \t]*(" + _FIRST + ")"
)
_RING = re.compile(
    r"\b([A-Z][a-z]{2,})(?=[ \t]+(?:on|at)[ \t]+(?:\+?91|\(?0\d{2,4}\)?[ \t\-]?\d|[6-9]\d{4}[ \t\-]?\d{5}|\d{10}|[\w.+\-]+@))"
)
# a word of a company name has no digit and no hyphen: PO-CKN-2627-00010 and item codes are not part of one
_CO_WORD = r"(?:[A-Z][a-z][A-Za-z']*|[A-Z]{2,6}|&)"
_LEGAL = (
    r"(?i:pvt\.?[ \t]*ltd\.?|private[ \t]+limited|limited|ltd\.?|llp|llc|inc\.?|corporation|corp\.?|"
    r"&[ \t]*(?:co\.?|sons)|and[ \t]+(?:co\.?|sons))(?!\w)"
)
_COMPANY_SUFFIX = re.compile(rf"\b(?:{_CO_WORD}[ \t]+){{1,4}}{_LEGAL}")
_MS = re.compile(
    rf"\bM/s\.?[ \t]+(?:(?:{_CO_WORD}[ \t]+){{0,4}}?{_LEGAL}|[A-Z][a-z][A-Za-z']*(?:[ \t]+[A-Z][a-z][A-Za-z']*){{0,3}})"
)
_ADDRESS_CUE = re.compile(
    r"(?i)\b(?:(?:plot|flat|door|house|shop|gala|survey|gat|khasra|bldg|building|wing|sector)[ \t]*(?:no\.?|number|#)?[ \t]*"
    r"[A-Za-z]?[\-/]?\d[\w\-/]*|h\.?[ \t]?no\.?[ \t]*\d[\w\-/]*)"
    r"|(?i:\b(?:road|street|marg|nagar|lane|colony|chowk|industrial[ \t]+(?:area|estate|park)|midc|gidc|layout|society|"
    r"apartments?|towers?|bazaar|galli)\b)"
)
# a run of address words: it ends at a comma, a line end, a colon, a quote or a full stop that ends a sentence
_ADDRESS_RUN = re.compile(r"(?:[^,\n;:\"{}\[\]|.]|\.(?=\S)|(?<=[Nn]o)\.|(?<=\b[Hh])\.|(?<=[Ss]t)\.|(?<=[Rr]d)\.)+")
_COMMA_GAP = re.compile(r"[ \t]*,[ \t]*")

_KEYED = re.compile(r"\"([A-Za-z_]{2,40})\"\s*:\s*(?:\"((?:[^\"\\]|\\.)*)\"|(\d{6,}))")
_KEY_TOKENS = {
    "email": "EMAIL", "phone": "PHONE", "mobile": "PHONE", "telephone": "PHONE", "gstin": "GSTIN", "pan": "PAN",
    "aadhaar": "AADHAAR", "aadhar": "AADHAAR", "ifsc": "IFSC", "address": "ADDRESS", "pincode": "PIN", "cin": "CIN",
    "tan": "TAN", "signatory": "PERSON", "udyam": "UDYAM",
}  # fmt: skip
_KEY_PHRASES = {
    "account_no": "ACCOUNT", "account_number": "ACCOUNT", "account_num": "ACCOUNT", "acct_no": "ACCOUNT",
    "pin_code": "PIN", "contact_name": "PERSON", "contact_person": "PERSON", "holder_name": "PERSON",
    "display_name": "PERSON", "user_name": "PERSON", "requester_name": "PERSON", "approver_name": "PERSON",
    "buyer_name": "PERSON", "owner_name": "PERSON",
}  # fmt: skip


def kind_of_key(key: str) -> str | None:
    """The kind of value a field name says it holds (`bank_account_no`, `supplier_phone`), or None."""
    low = key.lower()
    for phrase, kind in _KEY_PHRASES.items():
        if phrase in low:
            return kind
    if low.startswith("bank_account"):
        return "ACCOUNT"
    return next((_KEY_TOKENS[t] for t in low.split("_") if t in _KEY_TOKENS), None)


def _keyed(text: str) -> Iterator[Span]:
    """The value of a field whose name says it is sensitive, in JSON text (a tool result, a record)."""
    for m in _KEYED.finditer(text):
        kind = kind_of_key(m.group(1))
        group = 2 if m.group(2) is not None else 3
        if kind and m.group(group) and not re.fullmatch(r"\[[A-Z]+-\d+\]", m.group(group)):
            yield Span(m.start(group), m.end(group), kind)


def _names(text: str) -> Iterator[Span]:
    for m in _HONORIFIC.finditer(text):
        yield Span(m.start(), m.end(), "PERSON")
    for pattern in (_LABELLED_NAME, _SIGNATURE, _GREETED, _RING):
        for m in pattern.finditer(text):
            words = m.group(1).split()
            if words[0].lower() in _NOT_NAMES:
                continue
            if len(words) > 1 and words[1].lower() in _NOT_NAMES:  # "Call Suresh Quotation": the second word is not his
                yield Span(m.start(1), m.start(1) + len(words[0]), "PERSON")
            else:
                yield Span(m.start(1), m.end(1), "PERSON")


def _companies(text: str) -> Iterator[Span]:
    for pattern in (_COMPANY_SUFFIX, _MS):
        for m in pattern.finditer(text):
            yield Span(m.start(), m.end(), "COMPANY")


def _addresses(text: str) -> Iterator[Span]:
    """Street lines: comma-separated pieces with a house number or a street word, joined into one span. A city, a
    state and a PIN after a place name are not part of it."""
    group: list[re.Match[str]] = []
    for m in [*_ADDRESS_RUN.finditer(text), None]:
        adjacent = m is not None and group and _COMMA_GAP.fullmatch(text[group[-1].end() : m.start()])
        if m is not None and len(m.group()) <= 70 and _ADDRESS_CUE.search(m.group()):
            if group and not adjacent:
                yield Span(group[0].start(), group[-1].end(), "ADDRESS")
                group = []
            group.append(m)
        elif group:
            yield Span(group[0].start(), group[-1].end(), "ADDRESS")
            group = []


def _trimmed(spans: Iterator[Span], text: str) -> Iterator[Span]:
    for s in spans:
        piece = text[s.start : s.end]
        lead, trail = len(piece) - len(piece.lstrip()), len(piece) - len(piece.rstrip())
        if s.end - s.start > lead + trail:
            yield Span(s.start + lead, s.end - trail, s.kind)


def _address_detector(text: str) -> Iterator[Span]:
    # the runs keep their edge spaces: trim them so the placeholder sits against the words around it
    yield from _trimmed(_addresses(text), text)


DETECTORS: tuple[Detector, ...] = (
    _find(_EMAIL, "EMAIL"),
    _find(_GSTIN, "GSTIN"),
    _find(_CIN, "CIN"),
    _find(_PAN, "PAN"),
    _find(_TAN, "TAN", 1),
    _find(_AADHAAR_WORDED, "AADHAAR", 1),
    _find(_AADHAAR_SPACED, "AADHAAR"),
    _find(_ACCOUNT, "ACCOUNT", 1, check=lambda v: 9 <= _digits(v) <= 18),
    _find(_IFSC, "IFSC"),
    _find(_UDYAM, "UDYAM"),
    _find(_PHONE, "PHONE"),
    _find(_PHONE_INTL, "PHONE", check=_after_country_code),
    _find(_PIN_LABELLED, "PIN", 1),
    _find(_PIN_AFTER_PLACE, "PIN", 1),
    _keyed,
    _names,
    _companies,
    _address_detector,
)


def pattern_spans(text: str) -> list[Span]:
    return [span for detect in DETECTORS for span in detect(text)]
