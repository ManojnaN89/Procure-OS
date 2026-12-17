"""Bank details from a cancelled cheque, a bank letter or a typed form, read on our server by code (never by a model),
shown as a draft a person confirms. Given, when, then in each test. All names, numbers and codes are invented."""

import ast
import io
import random
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import text
from test_autopilot_supplier_controls import People, people  # noqa: F401 - fixtures
from test_sourcing import db  # noqa: F401 - fixture

from p2p.formulas import bank_details as rules
from p2p.main import app

client = TestClient(app)
FONT = "C:/Windows/Fonts/arial.ttf"
ROOT = Path(__file__).resolve().parent.parent / "backend" / "p2p"


def _font(size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(FONT, size)
    except OSError:  # not Windows: any scalable font the system has
        return ImageFont.truetype("DejaVuSans.ttf", size)


def _page(rows: list[tuple[int, int, str, int]], size: tuple[int, int], angle: float, noise: int) -> Image.Image:
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    for x, y, words, pt in rows:
        draw.text((x, y), words, font=_font(pt), fill="black")
    img = img.rotate(angle, expand=True, fillcolor="white")
    rnd = random.Random(7)
    pixels = img.load()
    for _ in range(size[0] * size[1] // 40):  # speckle
        px, py = rnd.randrange(img.width), rnd.randrange(img.height)
        v = rnd.randrange(255 - noise, 256) if noise else 255
        pixels[px, py] = (v, v, v)
    return img


def _png(img: Image.Image) -> bytes:
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def cheque_png() -> bytes:
    rows = [
        (30, 20, "SYNTHETIC BANK OF INDIA", 32), (30, 62, "Rampur Branch, Pune", 24),
        (30, 100, "IFSC: SYNB0000123", 24), (30, 138, "A/c No. 123456789012", 24),
        (30, 200, "Pay ____________________________________", 24), (640, 330, "For ASHA TOOLS PVT LTD", 24),
        (30, 420, "000123  600002012  123456  10", 32),
    ]  # fmt: skip
    return _png(_page(rows, (1100, 480), 1.5, 40))


def letter_pdf() -> bytes:
    """A bank's letter as a scan: an image-only PDF, slightly crooked."""
    rows = [
        (40, 30, "SYNTHETIC BANK OF INDIA", 30), (40, 70, "Branch: Rampur, Pune", 22),
        (40, 130, "To whom it may concern", 22),
        (40, 180, "We certify that M/s Asha Tools Private Limited maintains a current", 22),
        (40, 212, "account with our branch.", 22),
        (40, 270, "Account Holder Name: ASHA TOOLS PRIVATE LIMITED", 22),
        (40, 310, "Account Number: 4000 1234 5678", 22), (40, 350, "IFSC Code: SYNB0000123", 22),
        (40, 390, "MICR Code: 411002012", 22),
    ]  # fmt: skip
    out = io.BytesIO()
    _page(rows, (1000, 520), -1.0, 30).save(out, "PDF")
    return out.getvalue()


# ---- the patterns --------------------------------------------------------------------------------------------


def test_an_ifsc_with_the_letter_o_for_its_zero_is_read_and_a_short_one_is_not() -> None:
    assert rules.read_lines(["IFSC: SYNBO000123"]).ifsc == "SYNB0000123"
    assert rules.read_lines(["IFSC Code : SYNB 0000 123"]).ifsc == "SYNB0000123"
    assert rules.read_lines(["IFSC: SYNB000012"]).ifsc is None  # ten characters
    assert (
        rules.read_lines(["SYNTHETIC BANKOFINDIA"]).ifsc is None
    )  # the shape of an IFSC, but no digit in its branch part


@pytest.mark.parametrize(
    ("digits", "found"),
    [("12345678", False), ("123456789", True), ("123456789012345678", True), ("1234567890123456789", False)],
)
def test_an_account_number_has_nine_to_eighteen_digits(digits: str, found: bool) -> None:
    got = rules.read_lines([f"A/c No. {digits}", "IFSC: SYNB0000123"]).account_no
    assert (got == digits) is found


def test_a_masked_account_number_is_not_taken_and_spaced_groups_are_joined() -> None:
    assert rules.read_lines(["Account Number: XXXXXXXX1234"]).account_no is None
    assert rules.read_lines(["Account Number: 4000 1234 5678"]).account_no == "400012345678"


def test_the_micr_band_of_a_cheque_is_never_the_account_number() -> None:
    lines = ["SYNTHETIC BANK OF INDIA", "000123 600002012 123456 10"]

    draft = rules.read_lines(lines)

    assert draft.micr == "600002012" and draft.account_no is None and draft.account_candidates == ()
    labelled = rules.read_lines([*lines, "A/c No. 600002012"])  # the same nine digits as MICR are not the account
    assert labelled.account_no is None


def test_a_lone_number_without_account_wording_is_offered_with_a_note_and_two_are_not_chosen() -> None:
    lone = rules.read_lines(["Pune 411002", "400012345678"])
    two = rules.read_lines(["400012345678", "500012345678"])

    assert lone.account_no == "400012345678" and "without account wording" in " ".join(lone.notes)
    assert two.account_no is None and len(two.account_candidates) == 2


def test_the_holder_is_taken_from_a_label_a_sentence_or_the_for_line_of_a_cheque() -> None:
    assert (
        rules.read_lines(["Account Holder Name: ASHA TOOLS PVT LTD A/c No. 400012345678"]).holder_name
        == "ASHA TOOLS PVT LTD"
    )
    assert (
        rules.read_lines(["This is to certify that M/s Asha Tools Pvt Ltd maintains a current account"]).holder_name
        == "Asha Tools Pvt Ltd"
    )
    assert rules.read_lines(["For ASHA TOOLS PVT LTD"]).holder_name == "ASHA TOOLS PVT LTD"
    assert rules.read_lines(["For Authorised Signatory"]).holder_name is None


@pytest.mark.parametrize(
    ("found", "verdict"),
    [
        ("ASHA TOOLS PVT LTD", "match"),
        ("M/s Asha Tools Private Limited", "match"),
        ("ASHA TOOL PVT LTD", "match"),  # a letter misread
        ("Asha Tools and Services", "partial"),  # a word more
        ("RAMESH KUMAR", "mismatch"),
        (None, "not_found"),
    ],
)
def test_the_holder_is_set_against_the_legal_name_as_match_partial_or_mismatch(found: str | None, verdict: str) -> None:
    assert rules.name_verdict(found, ["Asha Tools Private Limited"])["verdict"] == verdict


def test_the_account_and_ifsc_a_person_typed_are_looked_for_on_the_document() -> None:
    lines = ["A/c No. 4000 1234 5678", "IFSC: SYNB 0000123"]

    assert rules.found_on_document(lines, "400012345678", "SYNB0000123") == {"account": True, "ifsc": True}
    assert rules.found_on_document(lines, "400012345679", "SYNB0000124") == {"account": False, "ifsc": False}


# ---- documents -----------------------------------------------------------------------------------------------


def test_a_slightly_rotated_noisy_cheque_photo_gives_the_account_ifsc_bank_branch_and_holder() -> None:
    from p2p.platform import line_ocr  # noqa: PLC0415

    draft = rules.read_lines(line_ocr.read_lines(cheque_png(), "cheque.png"))

    assert (draft.account_no, draft.ifsc, draft.micr) == ("123456789012", "SYNB0000123", "600002012")
    assert draft.holder_name == "ASHA TOOLS PVT LTD"
    assert draft.bank_name == "SYNTHETIC BANK OF INDIA" and draft.branch and "Rampur" in draft.branch


def test_a_scanned_bank_letter_as_an_image_only_pdf_is_read_the_same_way() -> None:
    from p2p.platform import line_ocr  # noqa: PLC0415

    draft = rules.read_lines(line_ocr.read_lines(letter_pdf(), "letter.pdf"))

    assert (draft.account_no, draft.ifsc, draft.micr) == ("400012345678", "SYNB0000123", "411002012")
    assert rules.name_verdict(draft.holder_name, ["Asha Tools Private Limited"])["verdict"] == "match"


def test_reading_a_bank_document_never_touches_a_model_or_the_network() -> None:
    # given the three modules that read it, then none imports the model gateway or the agents
    for name in ("formulas/bank_details.py", "platform/line_ocr.py", "masters/bank_proof.py"):
        tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
        imported = {
            n.module if isinstance(n, ast.ImportFrom) else a.name
            for n in ast.walk(tree)
            if isinstance(n, ast.Import | ast.ImportFrom)
            for a in (n.names if isinstance(n, ast.Import) else [n])
        }
        assert not [m for m in imported if m and (".ai_steps" in m or ".agents" in m)], name


# ---- the draft and the person who confirms it --------------------------------------------------------------------


def _draft(p: "People", **kw: object) -> "object":
    return client.post("/api/suppliers/S1/bank-document", headers=p.h(p.buyer, "Buyer"), **kw)  # type: ignore[arg-type]


def test_the_buyer_gets_a_draft_from_a_cheque_photo_with_nothing_sent_out_and_one_audit_row(
    people: "People",
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    p = people
    p.db.execute(text("update supplier set legal_name = 'Asha Tools Private Limited' where code = 'S1'"))
    p.db.commit()

    real_connect = socket.socket.connect

    def no_network(sock: socket.socket, address: object, *args: object) -> None:
        if str(address[0]) not in ("127.0.0.1", "::1", "localhost"):  # type: ignore[index]
            raise AssertionError("a bank document must not go over the network")
        real_connect(sock, address, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", no_network)
    got = _draft(p, files={"file": ("cheque.png", cheque_png(), "image/png")})
    monkeypatch.undo()

    assert got.status_code == 200, got.text  # type: ignore[attr-defined]
    draft = got.json()  # type: ignore[attr-defined]
    assert (draft["account_no"], draft["ifsc"], draft["holder_name"]) == (
        "123456789012",
        "SYNB0000123",
        "ASHA TOOLS PVT LTD",
    )
    assert draft["name_check"]["verdict"] == "match" and draft["problems"] == {} and draft["ready"] is True
    (entry,) = p.db.execute(
        text("select after from audit_event where action = 'supplier.bank_document_read'")
    ).scalars()
    assert "123456789012" not in str(entry) and "****9012" in str(entry)
    assert p.db.execute(text("select count(*) from supplier_bank_candidate")).scalar_one() == 0  # a draft only


def test_a_typed_form_is_checked_the_same_way_and_a_wrong_name_is_a_mismatch(people: "People") -> None:  # noqa: F811
    p = people

    got = _draft(p, data={"account_no": "12345", "ifsc": "SYNB123", "holder_name": "Ramesh Kumar"})

    draft = got.json()  # type: ignore[attr-defined]
    assert set(draft["problems"]) == {"account_no", "ifsc"} and draft["from_document"] is False
    assert draft["name_check"]["verdict"] == "mismatch" and draft["ready"] is False


def test_an_ifsc_of_another_bank_than_the_one_named_is_a_doubt_and_an_unlisted_bank_is_not_judged() -> None:
    banks = [("HDFC Bank", "HDFC0"), ("Axis Bank", "UTIB0"), ("Union Bank of India", "UBIN0"), ("Old Bank", "")]

    assert rules.ifsc_bank_note("HDFC BANK LTD.", "utib0001234", banks) == (
        "the IFSC UTIB0001234 is of Axis Bank, not HDFC Bank: check it"
    )
    assert "of another bank, not Axis Bank" in str(rules.ifsc_bank_note("Axis Bank", "SYNB0000123", banks))
    assert rules.ifsc_bank_note("HDFC Bank Limited", "HDFC0001234", banks) is None
    assert rules.ifsc_bank_note("Bank of India", "BKID0001234", banks) is None  # not on the list
    assert rules.ifsc_bank_note("Old Bank", "BKID0001234", banks) is None  # on the list with no prefix
    assert rules.ifsc_bank_note(None, "HDFC0001234", banks) is None


def test_a_typed_bank_that_does_not_fit_its_ifsc_is_named_in_the_draft(people: "People") -> None:  # noqa: F811
    # given the bank list of the company
    people.db.execute(text("insert into bank (code, name, ifsc_prefix) values ('SYNX', 'Synthetic Bank', 'SYNX0')"))
    people.db.commit()
    # when the buyer types that bank with an IFSC of another
    typed = {"bank_name": "Synthetic Bank", "ifsc": "SYNB0000123", "account_no": "400012345678"}
    draft = _draft(people, data=typed).json()  # type: ignore[attr-defined]
    # then the draft says so
    assert any("not Synthetic Bank" in note for note in draft["notes"])


def test_nothing_to_read_and_a_person_who_may_not_enter_bank_details_are_refused(people: "People") -> None:  # noqa: F811
    p = people

    assert _draft(p).status_code == 422  # type: ignore[attr-defined]
    bad = client.post(
        "/api/suppliers/S1/bank-document",
        files={"file": ("x.pdf", b"not a pdf", "application/pdf")},
        headers=p.h(p.buyer, "Buyer"),
    )
    assert bad.status_code == 422
    admin = client.post(
        "/api/suppliers/S1/bank-document", data={"account_no": "123456789"}, headers=p.h(p.admin, "Admin")
    )
    assert admin.status_code == 403


def test_finance_sees_whether_the_pending_account_and_ifsc_are_on_the_document_that_came_with_it(
    people: "People",  # noqa: F811
) -> None:
    p = people
    p.db.execute(text("update supplier set legal_name = 'Asha Tools Private Limited' where code = 'S1'"))
    p.db.commit()
    proof = {"evidence": ("cheque.png", cheque_png(), "image/png")}
    right = client.post(
        "/api/suppliers/S1/bank-candidates",
        headers=p.h(p.buyer, "Buyer"),
        files=proof,
        data={"account_no": "123456789012", "ifsc": "SYNB0000123", "reason": "Moved to Synthetic Bank"},
    ).json()
    wrong = client.post(
        "/api/suppliers/S1/bank-candidates",
        headers=p.h(p.buyer, "Buyer"),
        files=proof,
        data={"account_no": "123456789999", "ifsc": "SYNB0000123", "reason": "A different number"},
    ).json()

    mine = client.post(
        f"/api/suppliers/S1/bank-candidates/{wrong['candidate_id']}/document-check", headers=p.h(p.finance, "Finance")
    )
    gone = client.post(
        f"/api/suppliers/S1/bank-candidates/{right['candidate_id']}/document-check", headers=p.h(p.finance, "Finance")
    )
    buyer = client.post(
        f"/api/suppliers/S1/bank-candidates/{right['candidate_id']}/document-check", headers=p.h(p.buyer, "Buyer")
    )

    assert buyer.status_code == 403
    assert mine.status_code == 200 and gone.status_code == 200, (mine.text, gone.text)
    assert (mine.json()["account_on_document"], mine.json()["ifsc_on_document"]) == (False, True)
    assert (gone.json()["account_on_document"], gone.json()["ifsc_on_document"]) == (True, True)
