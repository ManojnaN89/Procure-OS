"""Rules for a supplier's registration form and the free checks on it. Pure functions, no database.

`form_problems` is what the supplier sees under each field before the form can be sent. `holder_matches`,
`pan_holder_problem` and `gst_state_problem` are the facts the automatic checks report; a failed one is a flag that
goes to the Manager with the approval, never a refusal.
"""

import re
from typing import Any

from p2p.formulas import supplier_master as rules

# The fourth letter of a PAN says who holds it (data, from the PAN structure in data/reference/tax_rules_facts.md).
PAN_HOLDER = {
    "P": "a person", "C": "a company", "H": "a Hindu undivided family", "F": "a firm or LLP", "A": "an association",
    "T": "a trust", "B": "a body of individuals", "L": "a local authority", "J": "an artificial juridical person",
    "G": "the government",
}  # fmt: skip
LEGAL_FORM_PAN = {"proprietorship": "P", "partnership": "F", "llp": "F", "pvt_ltd": "C", "public_ltd": "C"}
LEGAL_FORM_WORDS = {
    "proprietorship": "Proprietorship", "partnership": "Partnership", "llp": "LLP", "pvt_ltd": "Private limited",
    "public_ltd": "Public limited", "other": "Other",
}  # fmt: skip
REQUIRED = (
    "legal_name", "legal_form", "pan", "gst_reg_type", "address_line1", "city", "state_code", "pincode",
    "contact_name", "email", "phone", "account_holder", "account_no", "ifsc",
)  # fmt: skip
_PINCODE = re.compile(r"^[1-9][0-9]{5}$")
_NOISE = {"pvt", "private", "ltd", "limited", "llp", "and", "co", "company", "the", "m", "s", "ms"}


def _text(data: dict[str, Any], key: str) -> str:
    return str(data.get(key) or "").strip()


def _words(name: str) -> list[str]:
    return [w for w in re.sub(r"[^a-z0-9 ]+", " ", name.lower()).split() if w not in _NOISE]


def holder_matches(holder: str, *names: str) -> bool:
    """The account holder is the supplier: the same words once Pvt, Ltd, LLP and the like are left out, or one name
    is the beginning of the other ("Bhima Fasteners" and "Bhima Fasteners India") when the shorter has two words or
    more (a single word, "Bhima", says too little)."""
    mine = _words(holder)
    if not mine:
        return False
    for name in names:
        other = _words(name)
        if not other:
            continue
        short, long = sorted((mine, other), key=len)
        if mine == other or (len(short) >= 2 and long[: len(short)] == short):
            return True
    return False


def pan_holder_problem(pan: str, legal_form: str) -> str | None:
    """None when the PAN's fourth letter fits the legal form (or the form is 'other'); else what does not fit."""
    expected = LEGAL_FORM_PAN.get(legal_form)
    if len(pan) < 4 or expected is None or pan[3] == expected:
        return None
    holder = PAN_HOLDER.get(pan[3], f"holder type {pan[3]}")
    return f"The PAN belongs to {holder} (fourth letter {pan[3]}); the legal form is {LEGAL_FORM_WORDS.get(legal_form, legal_form)}"


def gst_state_problem(gstin: str, state_code: str, state_names: dict[str, str]) -> str | None:
    if not gstin or gstin[:2] == state_code:
        return None
    return (
        f"The GSTIN is for {state_names.get(gstin[:2], gstin[:2])} ({gstin[:2]}); "
        f"the address is in {state_names.get(state_code, state_code)}"
    )


def required_uploads(gst_reg_type: str, msme_category: str) -> tuple[str, ...]:
    """The files the form needs: PAN card and cancelled cheque always, GST certificate when registered, Udyam
    certificate for an MSME."""
    need = ["pan_card", "cancelled_cheque"]
    if gst_reg_type == "regular":
        need.append("gst_certificate")
    if msme_category in ("micro", "small", "medium"):
        need.append("udyam_certificate")
    return tuple(need)


def form_problems(
    data: dict[str, Any], state_names: dict[str, str], pincode_state: str | None, have_files: set[str],
    *, keep_account: bool = False,
) -> dict[str, str]:  # fmt: skip
    """Every problem with the form, by field. `pincode_state` is the GST state code the pincode belongs to, if known;
    `keep_account`: the supplier already has an account and may leave the account fields empty."""
    clean = {**data, "pan": _text(data, "pan").upper(), "gstin": _text(data, "gstin").upper()}
    skip_bank = keep_account and not _text(data, "account_no") and not _text(data, "ifsc")
    bad: dict[str, str] = {}
    for key in REQUIRED:
        if not _text(data, key) and not (skip_bank and key in ("account_no", "ifsc")):
            bad[key] = "This is needed"
    bad.update({k: v for k, v in rules.check_identity(clean).items() if k not in bad})
    bad.update({k: v for k, v in rules.check_contact(clean).items() if k not in bad})
    if not skip_bank:
        bad.update({k: v for k, v in rules.check_bank(clean).items() if k not in bad})
        if "account_no" not in bad and _text(data, "account_no") != _text(data, "account_no_confirm"):
            bad["account_no_confirm"] = "The two numbers do not match"
    pincode = _text(data, "pincode")
    if "pincode" not in bad and not _PINCODE.match(pincode):
        bad["pincode"] = "A pincode is 6 digits"
    state = _text(data, "state_code")
    if state and state not in state_names:
        bad["state_code"] = "Choose a state from the list"
    elif state and "gstin" not in bad and (why := gst_state_problem(clean["gstin"], state, state_names)):
        bad["state_code"] = why
    if "pincode" not in bad and pincode_state and state and pincode_state != state:
        bad["pincode"] = (
            f"Pincode {pincode} is in {state_names.get(pincode_state, pincode_state)}; "
            f"the address is in {state_names.get(state, state)} ({state})"
        )
    if not str(data.get("declaration") or "").strip():
        bad["declaration"] = "Confirm the details before sending"
    for kind in required_uploads(_text(data, "gst_reg_type"), _text(data, "msme_category") or "none"):
        if kind not in have_files:
            bad[kind] = "A " + UPLOAD_WORDS[kind].lower() + " is needed"
    return bad


UPLOAD_WORDS = {
    "pan_card": "PAN card", "gst_certificate": "GST certificate", "udyam_certificate": "Udyam certificate",
    "cancelled_cheque": "Cancelled cheque",
}  # fmt: skip
# the supplier_document type each upload is stored as (formulas/suppliers.py LABELS)
UPLOAD_DOC_TYPE = {
    "pan_card": "pan", "gst_certificate": "gst_cert", "udyam_certificate": "udyam", "cancelled_cheque": "cancelled_cheque",
}  # fmt: skip
