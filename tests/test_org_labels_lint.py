"""The organisation words of the product are in one place (WP1).

A label is presentation, so two things must stay true or a company's word for a place silently changes what the platform
does, or a screen keeps the old word after the company renamed it:

1. only the label module (and the two document renderers it serves) may read a label or the `display_label` table; no
   formula, rule, approval, sourcing or request module does;
2. no screen hard-codes an organisation word as its page heading, and a place's kind (plant/office/store) is never
   printed as it is stored -- it is shown through the label function.

The audit trail of what is left is in the WP1 report: the plan-stage words in `ui/js/badges.js` and the menu in
`ui/index.html` are still written by hand; they are WP13's "display labels everywhere".
"""

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend" / "p2p"
UI = Path(__file__).resolve().parents[1] / "ui" / "js"

# modules that may read a label: the label module itself and the documents it titles
LABEL_READERS = {"platform/labels.py", "orders/document.py", "sourcing/rfq_document.py"}
# reading a label is calling the label function or querying its table; naming the table to copy it (cutover) is neither
LABEL_USE = re.compile(
    r"labels\.label\(|labels\.all_labels\(|labels\.location_kind_label\(|\b(?:from|into|update|join)\s+display_label\b"
)

# the words a company relabels, in the plain form the seed gives them: a screen heading must not print one as it is
ORG_WORDS = ("Location", "Department", "Cost centre", "Store", "Plant", "Office")


def _python_modules() -> list[Path]:
    return [p for p in BACKEND.rglob("*.py") if "migrations" not in p.parts and "__pycache__" not in p.parts]


def test_only_the_label_module_and_the_documents_read_a_label() -> None:
    offenders = []
    for path in _python_modules():
        relative = path.relative_to(BACKEND).as_posix()
        if relative in LABEL_READERS:
            continue
        text = path.read_text(encoding="utf-8")
        if LABEL_USE.search(text):
            offenders.append(relative)

    assert offenders == [], f"these modules read a display label outside presentation: {offenders}"


def test_no_business_package_imports_the_label_module() -> None:
    """Belt and braces: a label may not reach a decision through an import even if the call is written differently."""
    business = (
        "formulas",
        "rules",
        "approvals",
        "requests",
        "receiving",
        "invoices",
        "agents",
        "ai_steps",
        "orders/service.py",
    )
    offenders = [
        path.relative_to(BACKEND).as_posix()
        for path in _python_modules()
        if path.relative_to(BACKEND).as_posix().startswith(business)
        and "p2p.platform.labels" in path.read_text(encoding="utf-8")
    ]

    assert offenders == [], f"a decision module imports a display label: {offenders}"


def test_no_screen_hard_codes_an_organisation_word_as_its_heading() -> None:
    """A heading that is exactly the plain word ("Locations") cannot follow a company's word; the label function can."""
    offenders = []
    plain = {word for word in ORG_WORDS} | {f"{word}s" for word in ORG_WORDS} | {f"{word}es" for word in ORG_WORDS}
    for path in UI.glob("views/*.js"):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for heading in re.findall(r"<h1>(.*?)</h1>", line):
                if heading.strip() in plain:
                    offenders.append(f"{path.name}:{number}: {heading}")

    assert offenders == [], "a heading still prints an organisation word by hand:\n" + "\n".join(offenders)


def test_a_place_kind_is_shown_through_the_label_and_never_as_stored() -> None:
    """`place.type` is a semantic kind; printing it raw would show 'plant' after a company calls its plants 'Works'."""
    offenders = []
    for path in UI.rglob("*.js"):
        if path.name == "labels.js":
            continue  # the label module is where the plain words live
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for field in ("place.type", "location.type", "loc.type"):
                if field in line and "Labels.kind(" not in line:
                    offenders.append(f"{path.name}:{number}: {line.strip()}")

    assert offenders == [], "a place's kind is printed as it is stored:\n" + "\n".join(offenders)


def test_the_places_screen_uses_the_label_function() -> None:
    screen = (UI / "views" / "locations.js").read_text(encoding="utf-8")

    assert 'Labels.term("location"' in screen and "Labels.kind(" in screen
    assert "<h1>Locations</h1>" not in screen
