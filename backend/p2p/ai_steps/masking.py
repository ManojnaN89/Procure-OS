"""Masking before any model call (D-25): nothing sensitive or personal reaches a provider, and a model cannot get it back.

The gateway runs every message of every call through one MaskSession, so no AI step or agent can skip it. A sensitive value
is replaced by a placeholder that is the same for the same value within the call: [GSTIN-1], [PHONE-2], [PERSON-1],
[SUPPLIER-1], [EMAIL-1], [ADDRESS-1], [PAN-1], [ACCOUNT-1] and so on. What is masked:
- by its shape: PAN, GSTIN, CIN, Aadhaar, IFSC, bank account, phone, email, PIN code, street address, a person written with
  Mr or Dr or after "Regards" or "Contact person:", a company written with Pvt Ltd or M/s, and any field a JSON record
  names as sensitive (`bank_account_no`, `contact_phone`);
- by the company's own records (masking_dictionary.py): users, supplier names, contacts, addresses, bank accounts, our own
  company's name, PAN, GSTIN and address, whatever their form.
Kept: city and state, item and PO numbers, quantities, prices, dates, HSN codes, e-way bill numbers.

The map from placeholder back to value lives in the session, in this process, for this call only. It is never sent. Code
restores a placeholder in the model's answer (`restore`) so the steps and their evidence checks work on real values; PAN,
Aadhaar, account, IFSC and the like are never restored, so a model cannot ask for them back. The call's log row counts what
was masked, never the values.
"""

import json
import re
from collections import Counter

from p2p.ai_steps.adapters import Messages
from p2p.ai_steps.masking_dictionary import Dictionary
from p2p.ai_steps.masking_patterns import NEVER_RESTORED, Span, pattern_spans

_PLACEHOLDER = re.compile(r"\[([A-Z]+)-(\d+)\]")
_LOG_NAME = {"ACCOUNT": "bank_account"}  # the kinds the log counted before the placeholders keep their names


def _merged(spans: list[Span]) -> list[Span]:
    """The spans with the overlapping ones joined, each keeping the kind of its longest member."""
    out: list[Span] = []
    longest = 0
    for span in sorted(spans, key=lambda s: (s.start, -s.end)):
        if out and span.start < out[-1].end:
            last = out[-1]
            kind = span.kind if span.end - span.start > longest else last.kind
            out[-1] = Span(last.start, max(last.end, span.end), kind)
            longest = max(longest, span.end - span.start)
        else:
            out.append(span)
            longest = span.end - span.start
    return out


def _key(kind: str, raw: str) -> tuple[str, str]:
    digits = re.sub(r"\D", "", raw)
    if kind in ("PHONE", "ACCOUNT", "PIN") and digits:
        return kind, digits[-10:] if kind == "PHONE" else digits
    return kind, " ".join(raw.split()).casefold()


class MaskSession:
    """One model call's masking: the placeholders it made and the values they stand for."""

    def __init__(self, dictionary: Dictionary | None = None) -> None:
        self.dictionary = dictionary
        self.counts: Counter[str] = Counter()
        self._placeholders: dict[tuple[str, str], str] = {}
        self._values: dict[str, str] = {}
        self._made: Counter[str] = Counter()

    def _placeholder(self, kind: str, raw: str) -> str:
        key = _key(kind, raw)
        if key not in self._placeholders:
            self._made[kind] += 1
            name = f"[{kind}-{self._made[kind]}]"
            self._placeholders[key] = name
            self._values[name] = raw
        return self._placeholders[key]

    def mask(self, text: str) -> str:
        text = _PLACEHOLDER.sub(r"(\1-\2)", text)  # a text that already looks like a placeholder must not be restored
        # the company's own records first: where a pattern finds the same text, the record's kind (SUPPLIER) wins
        spans = (self.dictionary.spans(text) if self.dictionary is not None else []) + pattern_spans(text)
        out: list[str] = []
        at = 0
        for span in _merged(spans):
            out.append(text[at : span.start])
            out.append(self._placeholder(span.kind, text[span.start : span.end]))
            self.counts[_LOG_NAME.get(span.kind, span.kind.lower())] += 1
            at = span.end
        out.append(text[at:])
        return "".join(out)

    def messages(self, messages: Messages) -> Messages:
        return [{**m, "content": self.mask(m.get("content", ""))} for m in messages]

    def restore(self, text: str, *, json_text: bool = False) -> str:
        """The text with each placeholder it holds put back as the value it stood for, except the kinds a model may never
        get back. A placeholder this call did not make is left as written."""

        def one(m: re.Match[str]) -> str:
            raw = self._values.get(m.group(0))
            if raw is None or m.group(1) in NEVER_RESTORED:
                return m.group(0)
            return json.dumps(raw, ensure_ascii=False)[1:-1] if json_text else raw

        return _PLACEHOLDER.sub(one, text)


def mask(text: str) -> tuple[str, Counter[str]]:
    """The text with each sensitive value replaced by its shape alone (no dictionary), and the count of each kind."""
    session = MaskSession()
    return session.mask(text), session.counts


def mask_messages(messages: Messages, session: MaskSession | None = None) -> tuple[Messages, dict[str, int]]:
    """Every message's content masked, and the counts per kind over all of them."""
    session = session or MaskSession()
    out = session.messages(messages)
    return out, dict(session.counts)
