"""The supplier quotation kit (datagen/generator/quote_samples.py): five suppliers answer one Apex RFQ in PDF, scanned
PDF, Excel, Word, email and a phone photo, with an answer key. No database, no network, no model."""

import importlib.util
import json
import re
import subprocess
import sys
from decimal import Decimal
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "datagen" / "generator"

_spec = importlib.util.spec_from_file_location("datagen_quote_samples", GENERATOR / "quote_samples.py")
assert _spec and _spec.loader
gen = importlib.util.module_from_spec(_spec)
sys.modules["datagen_quote_samples"] = gen
_spec.loader.exec_module(gen)

PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
GSTIN = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
PHONE = re.compile(r"\+91[ -]?\d[\d -]{8,12}\d")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\w")


@pytest.fixture(scope="module")
def kit(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Given the apex profile, when the generator runs as a script into a temp folder, then it says what it wrote."""
    out = tmp_path_factory.mktemp("quotes")
    run = subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(GENERATOR / "quote_samples.py"), "apex", "--out", str(out)],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert run.returncode == 0, run.stderr
    assert "wrote 8 files" in run.stdout
    return out


@pytest.fixture(scope="module")
def key(kit: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((kit / "answer_key.json").read_text(encoding="utf-8"))
    return data


def _eml(path: Path) -> Any:
    return BytesParser(policy=policy.default).parsebytes(path.read_bytes())


def _texts(kit: Path) -> dict[str, str]:
    """Every readable text in the kit, read back from the files themselves."""
    import docx
    import openpyxl
    import pypdfium2

    out: dict[str, str] = {}
    for name in ("A_western-industrial_quote.pdf", "A_western-industrial_quote_r2.pdf"):
        pdf = pypdfium2.PdfDocument(str(kit / name))
        out[name] = "\n".join(page.get_textpage().get_text_range() for page in pdf)
        pdf.close()
    wb = openpyxl.load_workbook(kit / "C_vatrak_price-sheet.xlsx")
    out["C_vatrak_price-sheet.xlsx"] = "\n".join(gen.sheet_texts(wb))
    out["D_indrayani_quote.docx"] = "\n".join(gen.docx_texts(docx.Document(str(kit / "D_indrayani_quote.docx"))))
    for name in ("C_vatrak_payment-terms.eml", "E_pune-copper_quote.eml"):
        msg = _eml(kit / name)
        out[name] = "\n".join(
            [str(msg["From"]), str(msg["To"]), str(msg["Subject"]), msg.get_body(("plain",)).get_content()]
        )
    out["README.md"] = (kit / "README.md").read_text(encoding="utf-8")
    out["answer_key.json"] = (kit / "answer_key.json").read_text(encoding="utf-8")
    return out


def test_every_file_is_written_and_opens(kit: Path) -> None:
    import docx
    import openpyxl
    import pypdfium2
    from PIL import Image

    for name in (
        "A_western-industrial_quote.pdf",
        "A_western-industrial_quote_r2.pdf",
        "B_shree-wires_quote_scanned.pdf",
    ):
        pdf = pypdfium2.PdfDocument(str(kit / name))
        assert len(pdf) >= 1, name
        pdf.close()
    wb = openpyxl.load_workbook(kit / "C_vatrak_price-sheet.xlsx")
    assert wb.sheetnames == ["Offer", "Terms"]
    assert docx.Document(str(kit / "D_indrayani_quote.docx")).tables
    with Image.open(kit / "E_pune-copper_rate-list.jpg") as img:
        assert img.format == "JPEG" and img.width > 500 and img.height > 500
    for name in ("C_vatrak_payment-terms.eml", "E_pune-copper_quote.eml"):
        msg = _eml(kit / name)
        assert msg["Subject"] and gen.RFQ_NO in msg.get_body(("plain",)).get_content()
    photo = next(_eml(kit / "E_pune-copper_quote.eml").iter_attachments())
    assert photo.get_content_type() == "image/jpeg"


def test_the_scan_has_no_text_layer_and_the_letterhead_pdf_has_one(kit: Path) -> None:
    import pypdfium2

    scan = pypdfium2.PdfDocument(str(kit / "B_shree-wires_quote_scanned.pdf"))
    assert scan[0].get_textpage().get_text_range().strip() == ""
    letter = _texts(kit)["A_western-industrial_quote.pdf"]
    assert "WIS/Q/26-27/0412" in letter and gen.RFQ_NO in letter and "extra at actuals" in letter


def test_the_answer_key_covers_every_file_and_every_rfq_line(kit: Path, key: dict[str, Any]) -> None:
    written = {p.name for p in kit.iterdir()} - {"answer_key.json", "README.md"}
    assert set(key["files"]) == written
    quote_ids = {q["quote_id"] for q in key["quotes"]}
    assert {meta["quote_id"] for meta in key["files"].values()} == quote_ids
    assert len(key["rfq"]["lines"]) == 10
    for q in key["quotes"]:
        if q["round"] == 1 and not q.get("attachment_of"):  # a first-round quote accounts for every RFQ line
            covered = {ln["rfq_line"] for ln in q["lines"]}
            assert covered == set(range(1, 11)), q["quote_id"]
        for name in q["files"]:
            assert name in key["files"]
    assert len({q["supplier"]["name"] for q in key["quotes"]}) == 5


def test_the_planted_traps_are_in_the_key(key: dict[str, Any]) -> None:
    q = {x["quote_id"]: x for x in key["quotes"]}
    assert q["Q-D"]["header"]["validity_status_on_business_date"] == "expired"
    assert q["Q-D"]["header"]["validity"]["valid_until"] < key["business_date"]["value"]
    assert q["Q-D"]["header"]["overall_discount"]["conditional"] is True
    assert q["Q-D"]["lines"][0]["one_time_charges"][0]["amount"] == "18000.00"
    assert sum(ln["offer_type"] == "no_bid" for ln in q["Q-B"]["lines"]) == 3
    assert [ln["make"] for ln in q["Q-B"]["lines"] if ln["offer_type"] == "alternate_make"] == ["NBC"]
    assert all(ln["tax_inclusive"] for ln in q["Q-B"]["lines"] if ln["offer_type"] != "no_bid")
    c_lines = {ln["rfq_line"]: ln for ln in q["Q-C"]["lines"]}
    assert c_lines[9]["rate_per"] == "100" and c_lines[8]["price_type"] == "lump_sum" and c_lines[8]["breakup_pending"]
    assert {ln["gst_split"] for ln in q["Q-C"]["lines"] if ln["offer_type"] != "not_quoted"} == {"IGST"}
    changed = [
        ln["rfq_line"] for ln in q["Q-A-R2"]["lines"] if ln["rate"] != q["Q-A"]["lines"][ln["rfq_line"] - 1]["rate"]
    ]
    assert changed == [1, 5, 6] and q["Q-A-R2"]["revises"] == "Q-A"
    assert q["Q-E"]["split"] == "hold_out"  # SUP-005 is held out from tuning in the apex profile


def test_the_copper_formula_adds_up() -> None:
    cu = gen.copper_formula()
    per_tonne = (Decimal(cu["lme_usd_per_t"]) + Decimal(cu["premium_usd_per_t"])) * Decimal(
        cu["multiplication_factor"]
    ) * Decimal(cu["exchange_rate_inr_per_usd"]) + Decimal(cu["handling_rs_per_t"])
    assert Decimal(cu["rs_per_tonne"]) == per_tonne.quantize(Decimal("0.01"))
    assert Decimal(cu["rate_rs_per_kg"]) == (per_tonne / 1000 + Decimal(cu["conversion_rs_per_kg"])).quantize(
        Decimal("0.01")
    )


def test_every_identifier_is_synthetic(kit: Path, key: dict[str, Any]) -> None:
    is_valid_gstin = gen.is_valid_gstin
    for q in key["quotes"]:
        sup = q["supplier"]
        assert "0000" in sup["pan"], sup
        assert (
            is_valid_gstin(sup["gstin"]) and sup["gstin"][2:12] == sup["pan"] and sup["gstin"][:2] == sup["state_code"]
        )
        assert sup["phone"].startswith("+91 00000 ") and sup["email"].endswith(".example")
    quotes = {q["quote_id"]: q for q in key["quotes"]}
    everyone = {q["supplier"]["gstin"] for q in key["quotes"]} | {key["buyer"]["gstin"]}
    for name, text in _texts(kit).items():
        assert all("0000" in pan for pan in PAN.findall(text)), name
        meta = key["files"].get(name)
        allowed = {quotes[meta["quote_id"]]["supplier"]["gstin"], key["buyer"]["gstin"]} if meta else everyone
        for gstin in GSTIN.findall(text):  # a file names only its own supplier's GSTIN, or the buyer's
            assert is_valid_gstin(gstin) and "0000" in gstin[2:12] and gstin in allowed, (name, gstin)
        for phone in PHONE.findall(text):
            assert re.sub(r"[ -]", "", phone).startswith("+9100000"), (name, phone)
        assert not [d for d in re.findall(r"(?<![\d/])\d{10}(?!\d)", text) if not d.startswith("00000")], name
        for address in EMAIL.findall(text):
            assert address.endswith(".example"), (name, address)


def test_the_same_seed_gives_the_same_key_and_pdf(kit: Path, tmp_path: Path, key: dict[str, Any]) -> None:
    again = gen.generate("apex", tmp_path, seed=42)
    assert json.loads(json.dumps({k: v for k, v in again.items() if k not in ("texts", "pictures")})) == key
    name = "A_western-industrial_quote.pdf"
    assert (tmp_path / name).read_bytes() == (kit / name).read_bytes()
