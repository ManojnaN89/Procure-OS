"""A kit of supplier quotations for one Apex Pumps RFQ, in the formats real suppliers send, with an answer key.

    python -I datagen/generator/quote_samples.py apex [--out DIR] [--seed 42]

Run it with the backend's Python (backend/.venv): it needs reportlab, python-docx, openpyxl, Pillow and numpy.
Output goes to data/datasets/<dataset>/quotes/ (git-ignored); only the files listed below are written or replaced:

    A_western-industrial_quote.pdf        letterhead PDF with a text layer, all ten lines
    A_western-industrial_quote_r2.pdf     the same supplier's round-2 revision after a counter-offer
    B_shree-wires_quote_scanned.pdf       a signed quote scanned crooked: pictures only, no text layer
    C_vatrak_price-sheet.xlsx             the supplier's own Excel layout, copper on an LME formula, IGST
    C_vatrak_payment-terms.eml            the same supplier accepting a payment-term change
    D_indrayani_quote.docx                a Word letter with a table: by-weight casting, pattern charge, MOQ, expired
    E_pune-copper_quote.eml               a Hinglish email body with the rate-list photo attached
    E_pune-copper_rate-list.jpg           the phone photo of the printed rate list
    answer_key.json                       what each file says, field by field, and the traps planted in it
    README.md                             the files and their traps in words

Every figure is defined once below as Decimal data; the renderers draw from it and the key is dumped from it, so the
key cannot drift from the documents. Everything is made up: PANs carry 0000, GSTINs are built on the PAN with a valid
check character, phones are +91 00000 ..., emails end in .example, bank accounts are the dataset's 0001... numbers.
"""

import argparse
import io
import json
import random
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pagekit as pk  # noqa: E402
from documents import money, unsafe_text  # noqa: E402
from ids import is_valid_gstin, make_gstin  # noqa: E402
from pagekit import Page, Picture, Rule, Text  # noqa: E402

D = Decimal
ROOT = Path(__file__).resolve().parents[2]
IST = timezone(timedelta(hours=5, minutes=30))
GENERATOR_VERSION = "quote-samples-v1"
CENT = D("0.01")
RFQ_NO = "RFQ-2627-00084"  # the next number after the dataset's history (RFQ-2627-00083)
RFQ_DATE = date(2026, 11, 9)
RFQ_DUE = date(2026, 11, 16)

# The RFQ: item code, quantity, our unit, the specification the buyer wrote.
RFQ_LINES = [
    ("RM-01", "600", "NOS", "Cast iron FG 200, as per drawing APX-MB-01 rev C, unmachined"),
    ("RM-03", "600", "NOS", "Closed impeller, CI FG 200, as per drawing APX-IM-01"),
    ("RM-05", "600", "NOS", "SS 410, machined and ground, as per drawing APX-SH-02"),
    ("RM-06", "1200", "NOS", "6204-2RS, 20x47x14 mm, rubber sealed both sides; make SKF/FAG or equivalent"),
    ("RM-07", "600", "NOS", "Single spring, carbon/ceramic, for 18 mm shaft"),
    ("RM-08", "500", "KGS", "Enamelled copper, 22 SWG, class F (155 C)"),
    ("RM-09", "120", "NOS", "2.5 mfd, 440 V AC, polypropylene film"),
    ("RM-10", "600", "NOS", "With cover, gasket and hardware"),
    ("FA-01", "600", "NOS", "One kit per assembly: M8 hex bolts, nuts, spring washers"),
    ("CA-01", "250", "MTR", "3 core x 2.5 sq mm, PVC insulated copper"),
]


def q2(v: Decimal) -> Decimal:
    return v.quantize(CENT, ROUND_HALF_UP)


def s(v: Decimal | None) -> str | None:
    return None if v is None else str(v)


def dmy(d: date) -> str:
    return d.strftime("%d-%m-%Y")


# ---- the company and the suppliers --------------------------------------------------------------


def load_profile(name: str) -> dict[str, Any]:
    path = ROOT / "datagen" / "catalog" / name / "company.yaml"
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def business_date(profile: dict[str, Any]) -> tuple[date, str]:
    """The demo's business date for quotes: the `as_of` of the profile's quote scenarios (the negotiation round)."""
    on = profile["quote_scenarios"][0]["as_of"]
    return date.fromisoformat(str(on)), "company.yaml quote_scenarios[0].as_of"


def master_supplier(profile: dict[str, Any], code: str) -> dict[str, Any]:
    row = next(x for x in profile["suppliers"] if x["code"] == code)
    n = int(code.split("-")[1])
    return {
        "code": code, "name": row["name"], "pan": row["pan"], "state_code": row["state"], "city": row["city"],
        "pincode": row["pincode"], "address": f"{10 + n}, Industrial Area", "gstin": make_gstin(row["state"], row["pan"]),
        "email": f"sales@{row['domain']}.example", "phone": f"+91 00000 9{n:04d}", "in_master": True,
        "status": row.get("status", "active"),
    }  # fmt: skip


def new_supplier(
    name: str, pan: str, state: str, city: str, pincode: str, address: str, domain: str, phone: str
) -> dict:
    return {
        "code": None, "name": name, "pan": pan, "state_code": state, "city": city, "pincode": pincode, "address": address,
        "gstin": make_gstin(state, pan), "email": f"sales@{domain}.example", "phone": phone, "in_master": False,
        "status": "not_registered",
    }  # fmt: skip


# ---- the quotes as data -------------------------------------------------------------------------


def rfq_block(profile: dict[str, Any]) -> dict[str, Any]:
    items = {x["code"]: x for x in profile["items"]}
    lines = []
    for no, (code, qty, uom, spec) in enumerate(RFQ_LINES, 1):
        it = items[code]
        lines.append({
            "line_no": no, "item_code": code, "description": it["name"], "spec": spec, "qty": qty, "uom": uom,
            "hsn_master": str(it["hsn"]), "gst_pct_master": str(it["gst"][-1]), "need_by": "2026-12-14",
        })  # fmt: skip
    return {
        "rfq_no": RFQ_NO, "date": RFQ_DATE.isoformat(), "due": RFQ_DUE.isoformat(), "buyer": "Neha Kulkarni",
        "buyer_email": "buyer@apexpumps.example", "deliver_to": "Apex Pumps Private Limited, Plot 21, MIDC Chakan Phase I, "
        "Pune, Maharashtra 410501", "delivery_terms_asked": "for_destination", "payment_terms_asked": "45 days from invoice",
        "lines": lines,
    }  # fmt: skip


def line(rfq_line: int | None, offer_type: str, description: str, **kw: Any) -> dict[str, Any]:
    """One offer line with every key of the schema; what a supplier did not say stays None."""
    out: dict[str, Any] = {
        "rfq_line": rfq_line, "offer_type": offer_type, "replaces_rfq_line": None, "supplier_description": description,
        "make": None, "uom": None, "qty": None, "conversion_to_rfq_uom": None, "pack_size": None, "moq": None,
        "price_type": "per_unit", "rate": None, "rate_per": "1", "discount_pct": None, "discount_conditional": None,
        "amount_stated": None, "hsn": None, "gst_pct": None, "gst_split": None, "tax_inclusive": False,
        "rate_ex_gst_derived": None, "lead_time": None, "one_time_charges": [], "formula": None, "no_bid_reason": None,
        "breakup_pending": False, "note": None,
    }  # fmt: skip
    for k, v in kw.items():
        assert k in out, k
        out[k] = v
    return out


def header(**kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "supplier_quote_no": None, "quote_date": None, "buyer_ref": None, "channel": None, "currency": "INR",
        "validity": None, "price_basis": None, "delivery_basis": None, "payment_terms": None, "lead_time": None,
        "freight": None, "packing_forwarding": None, "gst_treatment": None, "overall_discount": None,
        "other_charges": [], "signature_type": None, "signed_by": None, "bank_details_present": False,
        "terms_by_reference": None,
    }  # fmt: skip
    for k, v in kw.items():
        assert k in out, k
        out[k] = v
    return out


def validity(days: int | None, start: date, until: date | None = None, counted_from: str = "quote_date") -> dict:
    end = until or start + timedelta(days=days or 0)
    return {"days": days, "counted_from": counted_from, "valid_until": end.isoformat()}


A_RATES = [  # rfq line: rate, discount %, GST % printed, HSN printed (4 digits: a small supplier), make
    (1, "668.00", "2", "18", "8503", None),
    (2, "228.00", None, "12", "8413", None),
    (3, "186.00", None, "12", "8413", None),
    (4, "41.50", "5", "18", "8482", "SKF"),
    (5, "99.00", None, "18", "8484", None),
    (6, "948.00", None, "18", "8544", None),
    (7, "88.00", None, "18", "8532", None),
    (8, "62.00", None, "18", "8503", None),
    (9, "47.50", None, "18", "7318", None),
    (10, "85.00", None, "18", "8544", None),
]
A_ROUND2 = {1: "652.00", 5: "96.00", 6: "930.00"}


def quote_a(rfq: dict[str, Any], sup: dict[str, Any], revision: bool) -> dict[str, Any]:
    on = date(2026, 11, 19) if revision else date(2026, 11, 12)
    lines = []
    for no, rate, disc, gst, hsn, make in A_RATES:
        r = rfq["lines"][no - 1]
        rate = A_ROUND2.get(no, rate) if revision else rate
        amount = q2(D(r["qty"]) * D(rate) * (1 - D(disc or "0") / 100))
        lines.append(line(
            no, "as_asked", (r["description"] if make is None else f"Ball bearing 6204-2RS ({make})"), make=make,
            uom=r["uom"], qty=r["qty"], rate=rate, discount_pct=disc, discount_conditional=(False if disc else None), amount_stated=str(amount), hsn=hsn, gst_pct=gst,
            gst_split="CGST+SGST", note=("revised in round 2" if revision and no in A_ROUND2 else None),
        ))  # fmt: skip
    taxable = sum((D(x["amount_stated"]) for x in lines), D(0))
    pf = q2(taxable * D("0.02"))
    head = header(
        supplier_quote_no="WIS/Q/26-27/0412" + ("-R1" if revision else ""), quote_date=on.isoformat(),
        buyer_ref=RFQ_NO, channel="email_attachment", validity=validity(30, on),
        price_basis={"taxes": "extra", "price_type": "firm"},
        delivery_basis={"basis": "ex_works", "place": "Bhosari, Pune", "transport_by": "supplier, billed at actuals"},
        payment_terms={"days": 45, "counted_from": "invoice", "advance_pct": "0"},
        lead_time={"min": 3, "max": 4, "unit": "weeks", "counted_from": "PO"},
        freight={"basis": "extra_at_actuals", "amount": None},
        packing_forwarding={"pct": "2", "basis": "percent of basic value", "amount_stated": str(pf)},
        gst_treatment="CGST+SGST extra at line rates", signature_type="stamp_and_scanned_wet",
        signed_by={"name": "Ramesh Patwardhan", "designation": "Proprietor"}, bank_details_present=not revision,
        terms_by_reference=("all other terms as per our quotation WIS/Q/26-27/0412 dated 12-11-2026" if revision else None),
    )  # fmt: skip
    head["totals_stated"] = {"basic": str(taxable), "packing_forwarding": str(pf)}
    traps = [
        "GST printed as 12% on the impeller and the shaft; the item master holds 5% (stated rate differs from the item master)",
        "HSN printed with 4 digits, the item master holds 6",
        "Freight 'extra at actuals': no amount, the comparison must load it",
        "P&F 2% sits below the table, not in the line rates",
        "Discount column: 2% on the casting and 5% on the bearing, unconditional",
        "Ex-works Bhosari although the RFQ asked for FOR destination",
    ]
    if revision:
        traps = [
            "Round 2 of the same quote: only lines 1, 5 and 6 changed (casting 668 to 652, seal 99 to 96, wire 948 to 930)",
            "Terms are given by reference to round 1 ('all other terms as per our quotation ...'); the reader must carry "
            "them over, not leave them empty",
            "Validity restarts: 30 days from 19-11-2026",
            "Same quote number with suffix -R1: must link to round 1, not count as a sixth supplier",
            *traps[:2],
        ]
    return {
        "quote_id": "Q-A-R2" if revision else "Q-A",
        "round": 2 if revision else 1,
        "revises": "Q-A" if revision else None,
        "supplier": sup,
        "header": head,
        "lines": lines,
        "traps": traps,
    }


B_LINES = [  # rfq line, rate inclusive of GST 18 %, make, offer type
    (4, "47.20", "NBC", "alternate_make"),
    (5, "115.64", None, "as_asked"),
    (6, "1115.10", None, "as_asked"),
    (7, "101.48", None, "as_asked"),
    (8, "72.57", None, "as_asked"),
    (9, "55.46", None, "as_asked"),
    (10, "99.12", None, "as_asked"),
]
B_NO_BID = "castings and machined parts are not in our product range, hence not quoted"


def quote_b(rfq: dict[str, Any], sup: dict[str, Any]) -> dict[str, Any]:
    on = date(2026, 11, 13)
    lines = [line(no, "no_bid", rfq["lines"][no - 1]["description"], no_bid_reason=B_NO_BID) for no in (1, 2, 3)]
    for no, rate, make, kind in B_LINES:
        r = rfq["lines"][no - 1]
        desc = "Ball bearing 6204-2RS NBC make (equivalent to SKF)" if make else r["description"]
        lines.append(line(
            no, kind, desc, make=make, replaces_rfq_line=(no if kind != "as_asked" else None), uom=r["uom"],
            qty=r["qty"], rate=rate, amount_stated=str(q2(D(rate) * D(r["qty"]))), gst_pct="18", tax_inclusive=True,
            rate_ex_gst_derived=str(q2(D(rate) / D("1.18"))),
            note=("RFQ asked SKF/FAG or equivalent; NBC offered: the buyer must accept the make" if make else None),
        ))  # fmt: skip
    head = header(
        supplier_quote_no="SWE/KS/1187", quote_date=on.isoformat(), buyer_ref=RFQ_NO, channel="email_attachment",
        validity=validity(15, on), price_basis={"taxes": "inclusive", "price_type": "firm"},
        delivery_basis={"basis": "for_destination", "place": "Apex Pumps, Chakan", "transport_by": "supplier"},
        payment_terms={"days": 30, "counted_from": "receipt_of_material", "advance_pct": "0"},
        lead_time={"min": 2, "max": 2, "unit": "weeks", "counted_from": "PO"},
        freight={"basis": "included", "amount": None}, packing_forwarding={"pct": None, "basis": "included"},
        gst_treatment="inclusive of GST 18% (one note below the table, no tax column)",
        signature_type="stamp_and_scanned_wet", signed_by={"name": "K. Sathe", "designation": "Sales Manager"},
    )  # fmt: skip
    traps = [
        "A scan: pictures only, no text layer, tilted by about 1.5 degrees with grain; near the right edge the "
        "amounts drift toward the next row, so read rows along the tilt",
        "Rates are inclusive of GST 18%; the only hint is one line under the table",
        "Lines 1-3 are a no-bid with one shared reason line, not missing",
        "Line 4 offers NBC make against 'SKF/FAG or equivalent': an alternate make that must not auto-win",
        "Payment counted from receipt of material, not from invoice",
    ]
    return {"quote_id": "Q-B", "round": 1, "revises": None, "supplier": sup, "header": head, "lines": lines,
            "traps": traps}  # fmt: skip


def copper_formula() -> dict[str, Any]:
    """Supplier C's copper price: ((LME + premium) x factor x exchange rate + handling) / 1000 + enamelling, per kg."""
    lme, premium, factor, fx = D("9850.00"), D("180.00"), D("1.040"), D("88.40")
    handling, conversion = D("3300.00"), D("52.00")
    per_tonne = q2((lme + premium) * factor * fx + handling)
    rate = q2(per_tonne / 1000 + conversion)
    return {
        "index": "LME copper cash settlement (CSP)", "base_date": "2026-11-12", "lme_usd_per_t": str(lme),
        "premium_usd_per_t": str(premium), "multiplication_factor": str(factor), "exchange_rate_inr_per_usd": str(fx),
        "exchange_rate_source": "SBI TT selling", "handling_rs_per_t": str(handling),
        "conversion_rs_per_kg": str(conversion), "rs_per_tonne": str(per_tonne), "rate_rs_per_kg": str(rate),
        "text": "Rate/kg = ((LME + Premium) x MF x Exch. rate + Handling) / 1000 + Enamelling conversion",
        "final_price": "LME CSP of the day before dispatch",
    }  # fmt: skip


def quote_c(rfq: dict[str, Any], sup: dict[str, Any]) -> dict[str, Any]:
    on = date(2026, 11, 14)
    cu = copper_formula()
    rows = [  # supplier's serial, rfq line, their description, uom, qty, rate, per, amount, kind
        (1, 6, "Super enamelled copper winding wire 22 SWG, Cl. F", "Kg", "500", cu["rate_rs_per_kg"], "1", "formula"),
        (2, 4, "Deep groove ball bearing 6204 ZZ", "Nos", "1200", "39.00", "1", "alternate_spec"),
        (3, 5, "Mech. seal 18 mm, carbon/ceramic", "Nos", "600", "97.00", "1", "as_asked"),
        (4, 7, "Run capacitor 2.5 mfd 440 VAC", "Nos", "120", "86.00", "1", "as_asked"),
        (5, 8, "Terminal box with cover, gasket & hardware", "Lot", "600", None, None, "lump_sum"),
        (6, 9, "M8 fastener kit (bolt+nut+spring washer)", "Nos", "600", "4650.00", "100", "as_asked"),
        (7, 10, "PVC cable 3C x 2.5 sqmm copper", "Mtr", "250", "83.50", "1", "as_asked"),
    ]
    items = {r["line_no"]: r for r in rfq["lines"]}
    lines = []
    for serial, no, desc, uom, qty, rate, per, kind in rows:
        amount = D("37800.00") if rate is None else q2(D(qty) * D(rate) / D(per or "1"))
        lines.append(line(
            no, "as_asked" if kind == "formula" else kind, f"Sr {serial}: {desc}", uom=uom, qty=qty, rate=rate,
            rate_per=per, price_type={"formula": "formula", "lump_sum": "lump_sum"}.get(kind, "per_unit"),
            replaces_rfq_line=(no if kind == "alternate_spec" else None), amount_stated=str(amount),
            hsn=items[no]["hsn_master"], gst_pct="18", gst_split="IGST", formula=(cu if kind == "formula" else None),
            breakup_pending=(kind == "lump_sum"),
            note={"alternate_spec": "ZZ is metal shielded; the RFQ asked 2RS rubber sealed: a technical deviation",
                  "lump_sum": "Rs 37,800 for the lot of 600, no unit rate and no break-up",
                  "formula": "variable price: final rate on LME of the day before dispatch"}.get(kind),
        ))  # fmt: skip
    for no in (1, 2, 3):
        lines.append(line(no, "not_quoted", items[no]["description"], note="absent from the sheet, no reason given"))
    head = header(
        supplier_quote_no="VEC/OFF/2026/0931", quote_date=on.isoformat(), buyer_ref=RFQ_NO, channel="email_attachment",
        validity={"days": 15, "counted_from": "quote_date", "valid_until": (on + timedelta(days=15)).isoformat(),
                  "exception": "copper wire: valid on the date of offer only"},
        price_basis={"taxes": "extra", "price_type": "variable for copper wire, firm for the rest",
                     "index": "LME copper CSP", "base_value": cu["lme_usd_per_t"], "base_date": cu["base_date"]},
        delivery_basis={"basis": "ex_works", "place": "Halol, Gujarat", "transport_by": "buyer (freight to pay)"},
        payment_terms={"days": 30, "counted_from": "invoice", "advance_pct": "0"},
        lead_time={"min": 2, "max": 3, "unit": "weeks", "counted_from": "PO"},
        freight={"basis": "to_pay_buyer_account", "amount": None}, packing_forwarding={"pct": None, "basis": "included"},
        gst_treatment="IGST 18% extra (supplier in Gujarat, delivery to Maharashtra)", signature_type="none",
    )  # fmt: skip
    traps = [
        "The supplier's own layout: merged title cells, two-row headers, its own serial numbers (Sr 1 is RFQ line 6)",
        "Copper wire priced on an LME formula; the rate cell holds the value, the build-up sits in a block below",
        "Fasteners priced 'per 100': Rs 4,650 per 100 kits is Rs 46.50 a kit",
        "Terminal box is a lump sum of Rs 37,800 for the lot with no unit rate: break-up pending",
        "Bearing offered as 6204 ZZ (shielded) against 6204-2RS (sealed): an alternate specification",
        "Lines 1-3 simply absent: not quoted, not a no-bid",
        "IGST, not CGST+SGST: an out-of-state supplier",
        "Terms on the second sheet; two validities (copper same day, rest 15 days)",
        "Supplier not in the master: the name must stay raw, not be matched to a similar one",
    ]
    return {"quote_id": "Q-C", "round": 1, "revises": None, "supplier": sup, "header": head, "lines": lines,
            "traps": traps}  # fmt: skip


def quote_c_terms(sup: dict[str, Any]) -> dict[str, Any]:
    on = date(2026, 11, 20)
    head = header(
        supplier_quote_no="VEC/OFF/2026/0931", quote_date=on.isoformat(), buyer_ref=RFQ_NO, channel="email_body",
        payment_terms={"days": 45, "counted_from": "invoice", "advance_pct": "0", "condition": "PO by 25-11-2026"},
        terms_by_reference="all other terms as per our offer VEC/OFF/2026/0931 dated 14-11-2026",
        signature_type="none", signed_by={"name": "Hardik Patel", "designation": "Marketing"},
    )  # fmt: skip
    traps = [
        "Changes one term only (payment 30 to 45 days from invoice); prices and lines stay as in the price sheet",
        "The new term holds only if the PO is placed by 25-11-2026",
        "Copper is still re-fixed at dispatch: the email repeats it, it is not a new price",
    ]
    return {
        "quote_id": "Q-C-T2",
        "round": 2,
        "revises": "Q-C",
        "supplier": sup,
        "header": head,
        "lines": [],
        "changes": [{"field": "payment_terms.days", "from": 30, "to": 45, "condition": "PO by 25-11-2026"}],
        "traps": traps,
    }


def quote_d(rfq: dict[str, Any], sup: dict[str, Any], today: date) -> dict[str, Any]:
    on = date(2026, 11, 11)
    items = {r["line_no"]: r for r in rfq["lines"]}
    pattern = {"type": "pattern_tooling", "amount": "18000.00", "basis": "one_time", "taxable": True, "gst_pct": "18",
               "note": "pattern remains Apex's property after payment"}  # fmt: skip
    lines = [
        line(1, "as_asked", "CI motor body casting 1 HP (FG 200)", uom="NOS", qty="600", price_type="by_weight",
             rate="68.00", rate_per="KGS", conversion_to_rfq_uom={"factor": "9.2", "unit": "KGS per NOS", "basis":
             "approximate weight per piece, billed on actual weight", "source": "supplier"},
             hsn="850300", gst_pct="18", gst_split="CGST+SGST", one_time_charges=[pattern],
             lead_time={"min": 4, "max": 4, "unit": "weeks", "counted_from": "sample and pattern approval"},
             note="Rs 68 per kg x approx 9.2 kg = approx Rs 625.60 a piece"),
        line(2, "as_asked", "Closed impeller 1 HP", uom="NOS", qty="600", rate="212.00", 
             hsn="841391", gst_pct="5", gst_split="CGST+SGST"),
        line(3, "as_asked", "Pump shaft SS 410, machined", uom="NOS", qty="600", rate="176.00",
             hsn="841391", gst_pct="5", gst_split="CGST+SGST"),
        line(7, "quantity_differs", "Run capacitor 2.5 mfd 440 V", uom="NOS", qty="500", moq="500", rate="82.00",
             hsn="853225", gst_pct="18", gst_split="CGST+SGST",
             note=f"MOQ 500 against {items[7]['qty']} asked"),
        line(8, "as_asked", "Terminal box with cover", uom="NOS", qty="600", rate="58.00", 
             hsn="850300", gst_pct="18", gst_split="CGST+SGST"),
        line(10, "quantity_differs", "Power cable 3C x 2.5 sq mm", uom="MTR", qty="300", pack_size="100 m drum",
             rate="79.00", hsn="854442", gst_pct="18", gst_split="CGST+SGST",
             note=f"sold in full drums of 100 m: 3 drums against {items[10]['qty']} m asked"),
    ]  # fmt: skip
    for ln in lines[1:]:
        ln["lead_time"] = {"min": 2, "max": 2, "unit": "weeks", "counted_from": "PO"}
    for no in (4, 5, 6, 9):
        lines.append(line(no, "not_quoted", items[no]["description"], note="not mentioned in the letter"))
    valid = validity(7, on)
    head = header(
        supplier_quote_no="IFE/2026-27/Q-058", quote_date=on.isoformat(), buyer_ref=RFQ_NO, channel="email_attachment",
        validity=valid, price_basis={"taxes": "extra", "price_type": "firm; casting billed on actual weight"},
        delivery_basis={"basis": "for_destination", "place": "Chakan", "transport_by": "supplier"},
        payment_terms={"days": 30, "counted_from": "delivery", "advance_pct": "30"},
        lead_time={"min": 4, "max": 4, "unit": "weeks", "counted_from": "sample and pattern approval",
                   "note": "castings; other items 2 weeks from PO"},
        freight={"basis": "included", "amount": None}, packing_forwarding={"pct": None, "basis": "nil"},
        gst_treatment="CGST+SGST extra at line rates",
        overall_discount={"pct": "2", "conditional": True, "condition": "PO released within 7 days of this offer"},
        other_charges=[{**pattern, "rfq_line": 1}], signature_type="none",
        signed_by={"name": "Prakash Jadhav", "designation": "Partner"},
    )  # fmt: skip
    head["validity_status_on_business_date"] = "expired" if date.fromisoformat(valid["valid_until"]) < today else "open"
    traps = [
        f"Validity 7 days from 11-11-2026, so it lapsed on {dmy(date.fromisoformat(valid['valid_until']))}: expired on "
        f"the business date {dmy(today)}",
        "Casting priced by weight: Rs 68 per kg at about 9.2 kg a piece; the per-piece figure is only approximate",
        "Pattern charge Rs 18,000 one time, plus GST, tied to line 1",
        "Capacitor MOQ 500 against 120 asked",
        "Cable in 100 m drums: 300 m quoted against 250 m asked",
        "2% extra discount only if the PO comes within 7 days: conditional, not counted in ranking",
        "30% advance; balance counted from delivery",
        "Lead time counted from pattern approval, not from the PO",
        "Lines 4, 5, 6 and 9 not mentioned",
        "Supplier not in the master; typed name, no signature",
    ]
    return {"quote_id": "Q-D", "round": 1, "revises": None, "supplier": sup, "header": head, "lines": lines,
            "traps": traps}  # fmt: skip


E_EMAIL = [(6, "955.00", "KGS"), (10, "84.00", "MTR"), (7, "87.00", "NOS"), (8, "61.00", "NOS")]
E_NO_BID = "Baaki items (casting, bearing, seal, fastener) hum nahi rakhte."
E_PHOTO = [  # description, rate, per; the wire rate here is the old one
    ("Cu winding wire 22 SWG (super enamel)", "940.00", "kg"),
    ("PVC cable 3C x 2.5 sqmm", "84.00", "mtr"),
    ("Run capacitor 2.5 mfd 440V", "87.00", "nos"),
    ("Motor terminal box w/ cover", "61.00", "nos"),
    ("PVC insulation tape 19 mm", "18.00", "roll"),
    ("Fibreglass sleeve 6 mm", "3.00", "mtr"),
    ("MCB 16 A single pole", "145.00", "nos"),
]


def quote_e(rfq: dict[str, Any], sup: dict[str, Any]) -> dict[str, Any]:
    on = date(2026, 11, 16)
    items = {r["line_no"]: r for r in rfq["lines"]}
    lines = []
    for no, rate, uom in E_EMAIL:
        lines.append(line(
            no, "as_asked", items[no]["description"], uom=uom, qty=items[no]["qty"], rate=rate, gst_pct="18",
            lead_time=({"min": 0, "max": 0, "unit": "days", "counted_from": "PO",
                                               "note": "ready stock"} if no == 6 else
                                              {"min": 10, "max": 10, "unit": "days", "counted_from": "PO"}),
            note=("binding rate from the email body; the photo shows the superseded 940" if no == 6 else None),
        ))  # fmt: skip
    for no in (1, 4, 5, 9):
        lines.append(line(no, "no_bid", items[no]["description"], no_bid_reason=E_NO_BID))
    for no in (2, 3):
        lines.append(line(no, "not_quoted", items[no]["description"], note="not named in the email"))
    head = header(
        quote_date=on.isoformat(), buyer_ref=RFQ_NO, channel="email_body_and_whatsapp_photo",
        validity=validity(15, on), price_basis={"taxes": "extra", "price_type": "firm"},
        delivery_basis={"basis": "ex_works", "place": "Bhosari, Pune", "transport_by": "buyer"},
        payment_terms={"days": 45, "counted_from": "invoice", "advance_pct": "0"},
        lead_time={"min": 0, "max": 10, "unit": "days", "counted_from": "PO"},
        freight={"basis": "buyer_arranges", "amount": None}, gst_treatment="GST 18% extra",
        signature_type="none", signed_by={"name": "Sachin Bhosale", "designation": None},
    )  # fmt: skip
    traps = [
        "Hinglish email body; no quote number",
        "A one-line Hinglish no-bid names four items (casting, bearing, seal, fastener); impeller and shaft are not "
        "named: no-bid for 1, 4, 5 and 9, not quoted for 2 and 3",
        "GST 18% extra is stated, but not CGST+SGST or IGST: the split is left to code from the state codes",
        "The attached rate-list photo is dated 01-11-2026 and shows wire at Rs 940; the email says 955 binds",
        "The photo lists three items not in the RFQ (tape, sleeve, MCB): ignore them",
        "The photo is skewed, in perspective, with a shadow across one corner",
        "Two lead times: wire ex-stock, the rest 10 days",
        "Transport by the buyer (ex-works) although the RFQ asked FOR destination",
    ]
    return {"quote_id": "Q-E", "round": 1, "revises": None, "supplier": sup, "header": head, "lines": lines,
            "traps": traps}  # fmt: skip


def quote_e_photo(rfq: dict[str, Any], sup: dict[str, Any]) -> dict[str, Any]:
    """What the rate-list photo alone says. It is attached to Q-E, whose email body binds where they differ."""
    mapped = {0: 6, 1: 10, 2: 7, 3: 8}
    lines = []
    for i, (desc, rate, per) in enumerate(E_PHOTO):
        no = mapped.get(i)
        lines.append(line(
            no, "as_asked" if no else "not_in_rfq", desc, uom=per, rate=rate, gst_pct="18",
            note=("superseded by Rs 955 in the email body" if no == 6 else None if no else "not an RFQ item: ignore"),
        ))  # fmt: skip
    head = header(
        channel="whatsapp_photo", price_basis={"taxes": "extra", "price_type": "firm", "rate_list_wef": "2026-11-01"},
        delivery_basis={"basis": "ex_works", "place": "Bhosari godown", "transport_by": None},
        gst_treatment="GST 18% extra", signature_type="none",
    )  # fmt: skip
    traps = [
        "A phone photo: skewed about 5 degrees, in perspective, uneven light, a shadow across the lower right",
        "A general rate list w.e.f. 01-11-2026, not a quote: no quote number, no RFQ reference, no validity",
        "Wire at Rs 940 here; the email it came with says 955 binds (Q-E)",
        "Three of the seven items (tape, sleeve, MCB) are not in the RFQ",
        "Descriptions differ from the RFQ ('Cu winding wire 22 SWG', 'PVC cable 3C x 2.5 sqmm'): match by meaning",
    ]
    return {"quote_id": "Q-E-PHOTO", "round": 1, "revises": None, "attachment_of": "Q-E", "binding_quote": "Q-E",
            "supplier": sup, "header": head, "lines": lines, "traps": traps}  # fmt: skip


# ---- pictures: signature, stamp ---------------------------------------------------------------


def signature_image(rng: random.Random, w: int = 360, h: int = 120) -> Any:
    """A scribbled signature in blue ink on transparent ground."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)
    pts = []
    x = 20.0
    while x < w - 30:
        pts.append((x, h / 2 + rng.uniform(-35, 35)))
        x += rng.uniform(12, 28)
    draw.line(pts, fill=(20, 40, 140, 255), width=4, joint="curve")
    draw.line([(30, h - 25), (w - 40, h - 32)], fill=(20, 40, 140, 255), width=3)
    return img


def stamp_image(lines: list[str], size: int = 260) -> Any:
    """A round rubber stamp in violet: two rings and the firm's name across the middle."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)
    ink = (110, 40, 150, 210)
    draw.ellipse([6, 6, size - 6, size - 6], outline=ink, width=6)
    draw.ellipse([28, 28, size - 28, size - 28], outline=ink, width=3)
    font = pk._font(22, True)
    y = size / 2 - 14 * len(lines)
    for text in lines:
        draw.text((size / 2, y + 14), text, fill=ink, font=font, anchor="mm")
        y += 28
    return img


def png_bytes(img: Any) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# ---- file A: letterhead PDF (reportlab) -------------------------------------------------------


def render_a(q: dict[str, Any], rfq: dict[str, Any], rng: random.Random) -> tuple[bytes, list[str]]:
    from reportlab.lib.colors import HexColor, white
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    sup, head = q["supplier"], q["header"]
    drawn: list[str] = []
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setTitle(f"Quotation {head['supplier_quote_no']}")
    W, H = A4
    navy = HexColor("#1F3A5F")

    def txt(x: float, y: float, t: str, size: float = 8.5, bold: bool = False, align: str = "l") -> None:
        drawn.append(t)
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        (c.drawRightString if align == "r" else c.drawCentredString if align == "c" else c.drawString)(x, y, t)

    # letterhead: a logo block and the firm's details
    c.setFillColor(navy)
    c.rect(36, H - 92, 62, 56, fill=1, stroke=0)
    c.setFillColor(white)
    txt(67, H - 70, "WIS", 20, True, "c")
    c.setFillColor(navy)
    txt(110, H - 54, sup["name"].upper(), 16, True)
    c.setFillColor(HexColor("#000000"))
    txt(110, H - 68, f"{sup['address']}, Bhosari MIDC, {sup['city']} {sup['pincode']}, Maharashtra")
    txt(110, H - 80, f"GSTIN: {sup['gstin']}   PAN: {sup['pan']}   Ph: {sup['phone']}   {sup['email']}")
    txt(110, H - 92, "Dealers in bearings, seals, electricals, fasteners and cast components")
    c.setStrokeColor(navy)
    c.setLineWidth(2)
    c.line(36, H - 102, W - 36, H - 102)

    title = "REVISED QUOTATION" if q["round"] == 2 else "QUOTATION"
    txt(W / 2, H - 122, title, 13, True, "c")
    y = H - 142
    txt(36, y, "To: Apex Pumps Private Limited", 9, True)
    txt(W - 36, y, f"Quotation No: {head['supplier_quote_no']}", 9, True, "r")
    txt(36, y - 12, "Plot 21, MIDC Chakan Phase I, Pune, Maharashtra 410501")
    txt(W - 36, y - 12, f"Date: {dmy(date.fromisoformat(head['quote_date']))}", 9, align="r")
    txt(36, y - 24, "GSTIN: 27APXCA0000P1ZL     Kind attn: Ms Neha Kulkarni (Purchase)")
    txt(W - 36, y - 24, f"Your ref: {RFQ_NO} dated {dmy(RFQ_DATE)}", align="r")
    if q["round"] == 2:
        y -= 12
        txt(W - 36, y - 24, "and your counter-offer email of 18-11-2026", align="r")
    y -= 44
    intro = (
        "With reference to the above and our discussion, we revise our rates as under." if q["round"] == 2
        else "We thank you for your enquiry and are pleased to quote our best rates as under:"
    )  # fmt: skip
    txt(36, y, intro)

    # the item table
    cols = [(36, "Sr", "l"), (54, "Description", "l"), (262, "HSN", "l"), (296, "UOM", "l"), (350, "Qty", "r"),
            (400, "Rate (Rs)", "r"), (432, "Disc %", "r"), (464, "GST %", "r"), (W - 40, "Amount (Rs)", "r")]  # fmt: skip
    y -= 16
    c.setFillColor(HexColor("#E8EEF5"))
    c.rect(36, y - 4, W - 72, 14, fill=1, stroke=0)
    c.setFillColor(HexColor("#000000"))
    for x, label, al in cols:
        txt(x, y, label, 8, True, al)
    c.setLineWidth(0.4)
    for i, ln in enumerate(q["lines"], 1):
        y -= 15
        r = rfq["lines"][ln["rfq_line"] - 1]
        cells = [str(i), ln["supplier_description"], ln["hsn"], ln["uom"], money(D(ln["qty"])).replace(".00", ""),
                 money(D(ln["rate"])), ln["discount_pct"] or "-", ln["gst_pct"], money(D(ln["amount_stated"]))]  # fmt: skip
        for (x, _, al), cell in zip(cols, cells, strict=True):
            txt(x, y, cell, 8, False, al)
        txt(54, y - 8, r["spec"], 6.5)
        y -= 6
        c.line(36, y - 4, W - 36, y - 4)
    totals = head["totals_stated"]
    y -= 18
    txt(464, y, "Basic value", 8.5, True, "r")
    txt(W - 40, y, money(D(totals["basic"])), 8.5, True, "r")
    y -= 12
    txt(464, y, "P&F @ 2%", 8.5, False, "r")
    txt(W - 40, y, money(D(totals["packing_forwarding"])), 8.5, False, "r")
    y -= 12
    txt(464, y, "CGST + SGST", 8.5, False, "r")
    txt(W - 40, y, "as per rates above", 8.5, False, "r")

    # terms
    y -= 24
    txt(36, y, "TERMS AND CONDITIONS", 9, True)
    if q["round"] == 2:
        terms = [
            "1. Only the rates of Sr 1, 5 and 6 are revised. All other rates unchanged.",
            "2. Validity: 30 days from the date of this revised quotation.",
            "3. All other terms as per our quotation WIS/Q/26-27/0412 dated 12-11-2026.",
        ]
    else:
        terms = [
            "1. Prices: ex our godown, Bhosari, Pune. GST extra as applicable (CGST + SGST at the rates shown).",
            "2. Packing & forwarding: 2% extra on basic value.",
            "3. Freight: extra at actuals.",
            "4. Delivery: 3-4 weeks from the date of your purchase order.",
            "5. Payment: 45 days from the date of invoice.",
            "6. Validity: 30 days from the date of this quotation.",
            "7. Bearings of SKF make. Discounts shown are on the basic rate.",
            "8. Bank: Kotak Mahindra Bank, A/c 000100000006, IFSC KOTA0900006 (account in the name of the firm).",
        ]
    for t in terms:
        y -= 12
        txt(40, y, t)

    # signature and stamp
    y -= 30
    txt(W - 60, y, f"For {sup['name']}", 9, True, "r")
    sig = ImageReader(io.BytesIO(png_bytes(signature_image(rng))))
    stamp = ImageReader(io.BytesIO(png_bytes(stamp_image(["WESTERN", "INDUSTRIAL", "SUPPLIES", "PUNE"]))))
    c.drawImage(stamp, W - 290, y - 100, 90, 90, mask="auto")
    c.drawImage(sig, W - 170, y - 55, 110, 36, mask="auto")
    txt(W - 60, y - 70, "Ramesh Patwardhan", 9, False, "r")
    txt(W - 60, y - 81, "Proprietor (Authorised Signatory)", 8, False, "r")
    c.setFont("Helvetica", 6.5)
    c.drawString(36, 30, "Subject to Pune jurisdiction. E. & O.E.")
    drawn.append("Subject to Pune jurisdiction. E. & O.E.")
    c.showPage()
    c.save()
    return buf.getvalue(), drawn


# ---- file B: the scanned signed quote (pagekit page, scanned and tilted) ---------------------


def render_b(q: dict[str, Any], rfq: dict[str, Any], rng: random.Random) -> tuple[bytes, list[str], Any]:
    import numpy as np
    from PIL import Image

    sup, head = q["supplier"], q["header"]
    page: Page = [
        Text(297, 60, sup["name"].upper(), 15, True, "c"),
        Text(297, 76, f"{sup['address']}, Pimpri, {sup['city']} {sup['pincode']} | Ph {sup['phone']} | {sup['email']}",
             8, align="c"),
        Text(297, 89, f"GSTIN {sup['gstin']}", 8, True, "c"),
        Rule(40, 96, 555, 96, 1.2),
        Text(40, 118, f"Ref: {head['supplier_quote_no']}", 9, True),
        Text(555, 118, f"Date: {dmy(date.fromisoformat(head['quote_date']))}", 9, align="r"),
        Text(40, 136, "To, The Purchase Dept., Apex Pumps Pvt. Ltd., Chakan, Pune", 9),
        Text(40, 150, f"Sub: Our offer against your enquiry {RFQ_NO} dt. {dmy(RFQ_DATE)}", 9, True),
        Text(40, 170, "Dear Sir, we are pleased to offer our rates for the following items:", 9),
    ]  # fmt: skip
    cols = [(40, "Item", "l"), (75, "Description", "l"), (350, "Qty", "r"), (395, "Unit", "l"), (470, "Rate", "r"),
            (555, "Amount", "r")]  # fmt: skip
    y = 194.0
    page += [Text(x, y, label, 9, True, al) for x, label, al in cols] + [Rule(40, y + 5, 555, y + 5)]
    quoted = [ln for ln in q["lines"] if ln["offer_type"] != "no_bid"]
    for ln in quoted:
        y += 18
        cells = [str(ln["rfq_line"]), ln["supplier_description"], money(D(ln["qty"])).replace(".00", ""), ln["uom"],
                 money(D(ln["rate"])), money(D(ln["amount_stated"]))]  # fmt: skip
        page += [Text(x, y, cell, 9, False, al) for (x, _, al), cell in zip(cols, cells, strict=True)]
    page += [Rule(40, y + 6, 555, y + 6)]
    notes = [
        f"Items 1, 2 & 3: {B_NO_BID}.",
        "Item 4: SKF/equivalent asked - we offer NBC make 6204-2RS, fully equivalent.",
        "All above rates are INCLUSIVE of GST @ 18%.",
        "Delivery: FOR your works, Chakan, within 2 weeks from P.O.",
        "Payment: 30 days from receipt of material.  Validity: 15 days.",
    ]
    for t in notes:
        y += 16
        page.append(Text(40, y, t, 9, t.startswith("All above")))
    y += 40
    page += [Text(380, y, f"For {sup['name']}", 9, True), Text(380, y + 70, "K. Sathe (Sales Manager)", 9)]
    sig = np.array(signature_image(rng).convert("LA").split()[1].point(lambda v: 255 - v))
    page.append(Picture(390, y + 10, 110, 36, np.where(sig < 128, 30, 255).astype(np.uint8)))
    stamp = stamp_image(["SHREE WIRES", "& ELECTRICALS", "PUNE"])
    st = np.array(stamp.convert("LA").split()[1].point(lambda v: 255 - v))
    page.append(Picture(300, y + 4, 75, 75, np.where(st < 128, 90, 255).astype(np.uint8)))
    drawn = [op.s for op in page if isinstance(op, Text)]

    img = pk.render(page, dpi=130)
    img = img.rotate(rng.choice([-1, 1]) * rng.uniform(1.2, 1.8), resample=Image.BICUBIC, fillcolor=245)
    img = pk.scan(img, rng)
    arr = np.asarray(img, dtype=np.float32) * 0.92 + 8  # greyish paper
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    jpeg = pk.to_jpeg(img, 70)
    return pk.pdf_from_pictures([(jpeg, img.width, img.height)]), drawn, img


# ---- file C: the supplier's own Excel sheet ----------------------------------------------------


def render_c(q: dict[str, Any]) -> tuple[bytes, list[str]]:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    sup, head = q["supplier"], q["header"]
    wb = Workbook()
    stamp = datetime(2026, 11, 14, 11, 20)  # noqa: DTZ001 (Excel and Word keep local times)
    wb.properties.created = stamp
    wb.properties.modified = stamp
    wb.properties.creator = "VEC Marketing"
    ws = wb.active
    assert ws is not None
    ws.title = "Offer"
    bold = Font(bold=True)
    thin = Side(style="thin")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    fill = PatternFill("solid", fgColor="FFF2CC")
    centre = Alignment(horizontal="center", vertical="center", wrap_text=True)

    def put(ref: str, value: Any, **style: Any) -> None:
        cell = ws[ref]
        cell.value = value
        for k, v in style.items():
            setattr(cell, k, v)

    ws.merge_cells("A1:I1")
    put("A1", sup["name"].upper(), font=Font(bold=True, size=16), alignment=centre)
    ws.merge_cells("A2:I2")
    put("A2", f"{sup['address']}, {sup['city']} {sup['pincode']}, Gujarat | GSTIN {sup['gstin']} | {sup['phone']} | "
        f"{sup['email']}", alignment=centre)  # fmt: skip
    ws.merge_cells("A3:I3")
    put("A3", "PRICE OFFER", font=Font(bold=True, size=13), alignment=centre, fill=fill)
    put("A5", "Offer No.", font=bold)
    put("B5", head["supplier_quote_no"])
    put("E5", "Date", font=bold)
    put("F5", datetime(2026, 11, 14), number_format="DD-MMM-YYYY")  # noqa: DTZ001 (Excel and Word keep local times)
    put("A6", "Party", font=bold)
    put("B6", "Apex Pumps Pvt Ltd, Chakan, Pune (MH)")
    put("E6", "Your Enq.", font=bold)
    put("F6", f"{RFQ_NO} / {dmy(RFQ_DATE)}")
    # two-row header with a merged 'Price' group
    for col, label in zip("ABCDEFGHI", ["Sr", "Description", "Unit", "Qty", "Price", "", "IGST", "Amount (Rs)",
                                       "Remarks"], strict=True):  # fmt: skip
        put(f"{col}8", label or None, font=bold, alignment=centre, border=box, fill=fill)
    for col in "ABCDHI":
        ws.merge_cells(f"{col}8:{col}9")
    ws.merge_cells("E8:F8")
    put("E9", "Rate (Rs)", font=bold, alignment=centre, border=box, fill=fill)
    put("F9", "Per", font=bold, alignment=centre, border=box, fill=fill)
    put("G9", "%", font=bold, alignment=centre, border=box, fill=fill)
    row = 10
    quoted = [ln for ln in q["lines"] if ln["offer_type"] != "not_quoted"]
    for ln in quoted:
        serial, desc = ln["supplier_description"].split(": ", 1)
        per = {"1": ln["uom"], "100": "100 Nos", None: "Lot"}[ln["rate_per"]]
        remark = {"formula": "LME linked - see build-up below", "lump_sum": "Lump sum for complete lot"}.get(
            ln["price_type"], "ZZ" if ln["offer_type"] == "alternate_spec" else ""
        )
        values = [int(serial[3:]), desc, ln["uom"], float(D(ln["qty"])), float(D(ln["rate"])) if ln["rate"] else None,
                  per, 18, float(D(ln["amount_stated"])), remark or None]  # fmt: skip
        for col, v in zip("ABCDEFGHI", values, strict=True):
            put(f"{col}{row}", v, border=box)
        ws[f"E{row}"].number_format = "#,##0.00"
        ws[f"H{row}"].number_format = "#,##,##0.00"
        row += 1
    total = sum((D(ln["amount_stated"]) for ln in quoted), D(0))
    put(f"G{row}", "Total", font=bold)
    put(f"H{row}", float(total), font=bold, number_format="#,##,##0.00")
    put(f"I{row}", "IGST extra")
    row += 2
    cu = next(ln["formula"] for ln in quoted if ln["formula"])
    ws.merge_cells(f"A{row}:D{row}")
    put(f"A{row}", "COPPER PRICE BUILD-UP (Sr 1)", font=bold, fill=fill)
    build = [
        ("LME Cu CSP, USD/MT", float(D(cu["lme_usd_per_t"])), f"as on {dmy(date.fromisoformat(cu['base_date']))}"),
        ("Premium, USD/MT", float(D(cu["premium_usd_per_t"])), None),
        ("Multiplication factor", float(D(cu["multiplication_factor"])), None),
        ("Exch. rate Rs/USD", float(D(cu["exchange_rate_inr_per_usd"])), cu["exchange_rate_source"]),
        ("Handling, Rs/MT", float(D(cu["handling_rs_per_t"])), None),
        ("Rs/MT", float(D(cu["rs_per_tonne"])), None),
        ("Enamelling conversion, Rs/kg", float(D(cu["conversion_rs_per_kg"])), None),
        ("Rate Rs/kg", float(D(cu["rate_rs_per_kg"])), None),
    ]
    for label, v, note in build:
        row += 1
        put(f"B{row}", label)
        put(f"C{row}", v, number_format="#,##0.00##")
        put(f"D{row}", note)
    row += 1
    put(f"B{row}", cu["text"])
    row += 1
    put(f"B{row}", "Final price as per LME CSP of the day before dispatch.", font=Font(italic=True))
    for col, width in zip("ABCDEFGHI", [5, 44, 7, 8, 11, 9, 7, 14, 30], strict=True):
        ws.column_dimensions[col].width = width

    t = wb.create_sheet("Terms")
    terms = [
        ("TERMS & CONDITIONS", None),
        ("Price basis", "Ex-works Halol (Gujarat)"),
        ("Freight", "To pay - buyer's account"),
        ("P&F", "Included"),
        ("Taxes", "IGST @ 18% extra"),
        ("Delivery", "2-3 weeks from receipt of PO"),
        ("Payment", "30 days from date of invoice"),
        ("Validity", "15 days; copper wire rate valid on date of offer only"),
        ("Copper", "Variable: LME linked, re-fixed on LME CSP of the day before dispatch"),
        ("Jurisdiction", "Vadodara courts"),
        ("Contact", f"Hardik Patel, Marketing, {sup['phone']}, {sup['email']}"),
    ]
    for i, (k, v) in enumerate(terms, 1):
        t[f"A{i}"] = k
        t[f"B{i}"] = v
        t[f"A{i}"].font = bold
    t.column_dimensions["A"].width = 18
    t.column_dimensions["B"].width = 70
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), sheet_texts(wb)


def sheet_texts(wb: Any) -> list[str]:
    return [str(c.value) for ws in wb.worksheets for r in ws.iter_rows() for c in r if c.value is not None]


# ---- file D: a Word letter ---------------------------------------------------------------------


def render_d(q: dict[str, Any], rfq: dict[str, Any]) -> tuple[bytes, list[str]]:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt

    sup, head = q["supplier"], q["header"]
    doc = Document()
    props = doc.core_properties
    props.author = "IFE Office"
    props.created = datetime(2026, 11, 11, 10, 0)  # noqa: DTZ001 (Excel and Word keep local times)
    props.modified = datetime(2026, 11, 11, 10, 0)  # noqa: DTZ001 (Excel and Word keep local times)
    props.last_modified_by = "IFE Office"
    props.title = "Quotation"
    style = doc.styles["Normal"]
    style.font.name = "Calibri"  # type: ignore[attr-defined]
    style.font.size = Pt(10.5)  # type: ignore[attr-defined]

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(sup["name"].upper())
    r.bold = True
    r.font.size = Pt(16)
    p = doc.add_paragraph(f"{sup['address']}, {sup['city']} {sup['pincode']}\n"
                          f"GSTIN: {sup['gstin']}  |  Ph: {sup['phone']}  |  {sup['email']}")  # fmt: skip
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.add_paragraph(f"Ref: {head['supplier_quote_no']}\t\t\t\t\tDate: 11th November 2026")
    doc.add_paragraph("To,\nThe Purchase Manager\nApex Pumps Private Limited\nPlot 21, MIDC Chakan Phase I\n"
                      "Pune 410501")  # fmt: skip
    doc.add_paragraph(f"Kind Attn: Ms Neha Kulkarni\nSub: Quotation for castings, machined parts and electricals\n"
                      f"Ref: Your enquiry no. {RFQ_NO} dated {dmy(RFQ_DATE)}").runs[0].bold = True  # fmt: skip
    doc.add_paragraph("Dear Madam,")
    doc.add_paragraph(
        "Thank you for your enquiry. We are a grey iron foundry with an in-house machine shop at Talegaon and also "
        "supply allied motor items through our trading division. We are pleased to submit our offer as below. "
        "Kindly note that the motor body casting is priced per kg of casting weight; the approximate weight as per "
        "your drawing is 9.2 kg, and billing will be on actual weight at the time of dispatch."
    )
    table = doc.add_table(rows=1, cols=7)
    table.style = "Table Grid"
    for cell, label in zip(table.rows[0].cells, ["Sr", "Description", "HSN", "Qty", "Unit", "Rate (Rs)", "Remarks"],
                           strict=True):  # fmt: skip
        cell.text = label
        cell.paragraphs[0].runs[0].bold = True
    quoted = [ln for ln in q["lines"] if ln["offer_type"] != "not_quoted"]
    for i, ln in enumerate(quoted, 1):
        rate = f"{money(D(ln['rate']))} per kg" if ln["price_type"] == "by_weight" else money(D(ln["rate"]))
        remark = {
            1: "Approx. 9.2 kg/pc; billed on actual weight",
            7: "MOQ 500 nos",
            10: "Sold in 100 m drums only",
        }.get(ln["rfq_line"], "")
        qty, unit = ln["qty"], ln["uom"].title()
        for cell, v in zip(table.add_row().cells, [str(i), ln["supplier_description"], ln["hsn"], qty, unit, rate,
                                                   remark], strict=True):  # fmt: skip
            cell.text = v
    doc.add_paragraph()
    doc.add_paragraph(
        "One-time pattern charges for the motor body casting: Rs 18,000/- plus GST, payable with the order. The "
        "pattern will remain your property after full payment and will be kept at our foundry."
    )
    doc.add_paragraph("Terms and conditions:").runs[0].bold = True
    for t in [
        "Prices: FOR your works at Chakan. Packing nil.",
        "GST: extra as applicable (CGST + SGST); impeller and shaft at 5%, other items at 18%.",
        "Delivery: castings within 4 weeks from approval of the sample and pattern; other items 2 weeks from PO.",
        "Payment: 30% advance with PO, balance within 30 days from delivery.",
        "Discount: an additional 2% discount on the basic value if the PO is released within 7 days of this offer.",
        "Capacitors are supplied in a minimum order quantity of 500 nos; cable in full drums of 100 m.",
        "Validity: this offer is valid for 7 days from the date above.",
    ]:
        doc.add_paragraph(t, style="List Number")
    doc.add_paragraph("We hope you will find our offer competitive and look forward to your valued order.")
    doc.add_paragraph(f"Thanking you,\nYours faithfully,\nFor {sup['name']}\n\n\nPrakash Jadhav\nPartner")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), docx_texts(doc)


def docx_texts(doc: Any) -> list[str]:
    out = [p.text for p in doc.paragraphs]
    out += [c.text for t in doc.tables for r in t.rows for c in r.cells]
    for sec in doc.sections:
        out += [p.text for p in sec.header.paragraphs] + [p.text for p in sec.footer.paragraphs]
    return [t for t in out if t]


# ---- file E: the WhatsApp photo and the emails -------------------------------------------------


def render_e_photo(q: dict[str, Any], rng: random.Random) -> tuple[bytes, list[str], Any]:
    import numpy as np
    from PIL import Image, ImageFilter

    sup = q["supplier"]
    page: Page = [
        Text(297, 70, sup["name"].upper(), 22, True, "c"),
        Text(297, 92, f"{sup['address']}, Bhosari, Pune {sup['pincode']}  Ph {sup['phone']}", 11, align="c"),
        Text(297, 110, f"GSTIN {sup['gstin']}", 11, True, "c"),
        Rule(50, 120, 545, 120, 1.5),
        Text(297, 146, "RATE LIST  w.e.f. 01-11-2026", 16, True, "c"),
        Text(60, 178, "Item", 12, True), Text(400, 178, "Rate (Rs)", 12, True, "r"), Text(530, 178, "Per", 12, True, "r"),
        Rule(50, 186, 545, 186, 1.0),
    ]  # fmt: skip
    y = 186.0
    for desc, rate, per in E_PHOTO:
        y += 30
        page += [Text(60, y, desc, 12), Text(400, y, money(D(rate)), 12, False, "r"), Text(530, y, per, 12, False, "r")]
        page.append(Rule(50, y + 9, 545, y + 9, 0.3))
    page += [Text(60, y + 40, "All rates + GST 18%.  Ex-godown Bhosari.  Rates subject to change without notice.", 11)]
    drawn = [op.s for op in page if isinstance(op, Text)]
    img = pk.render(page, dpi=110).crop((0, 0, int(pk.PAGE_W * 110 / 72), int((y + 70) * 110 / 72)))
    # on a desk: a darker border all round, then a phone photo: perspective, tilt, uneven light
    w, h = img.size
    desk = Image.new("L", (w + 320, h + 200), 95)
    desk.paste(img, (110, 90))
    out = desk.rotate(rng.uniform(4, 7), resample=Image.BICUBIC, fillcolor=90)
    W, H = out.size
    coeffs = (1.0, 0.06, -40.0, 0.03, 1.0, -20.0, 0.00011, 0.00006)
    out = out.transform((W, H), Image.PERSPECTIVE, coeffs, resample=Image.BICUBIC, fillcolor=85)
    out = pk.photo(out, rng)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    shadow = np.clip(((xx / W) + (yy / H) - 1.15) * 3.0, 0, 0.55)  # the phone's shadow across the lower right corner
    arr = np.asarray(out, dtype=np.float32) * (1 - shadow)
    grey = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.6))
    rgb = Image.merge("RGB", [grey.point(lambda v: min(255, int(v * 1.03))), grey, grey.point(lambda v: int(v * 0.9))])
    buf = io.BytesIO()
    rgb.save(buf, "JPEG", quality=72)
    return buf.getvalue(), drawn, rgb


def email(sender: str, sender_name: str, subject: str, body: str, on: datetime, msg_id: str) -> EmailMessage:
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"] = f"{sender_name} <{sender}>"
    msg["To"] = "Neha Kulkarni <buyer@apexpumps.example>"
    msg["Subject"] = subject
    msg["Date"] = format_datetime(on)
    msg["Message-ID"] = f"<{msg_id}@quotes.apexpumps.example>"
    msg.set_content(body)
    return msg


def render_e_email(q: dict[str, Any], photo: bytes) -> tuple[bytes, list[str]]:
    sup = q["supplier"]
    body = f"""Namaskar Neha madam,

Aapka enquiry {RFQ_NO} mila, dhanyavaad. Hamara rate niche diya hai:

1. Copper winding wire 22 SWG super enamelled - Rs 955 per kg + GST 18%
2. Power cable 3 core 2.5 sqmm copper - Rs 84 per mtr + GST
3. Run capacitor 2.5 mfd 440V - Rs 87 per nos + GST
4. Terminal box with cover - Rs 61 per nos + GST

Rate list ki photo bhi attach kar raha hoon (WhatsApp pe bhi bheja hai). Lekin dhyan dein, list 1 Nov ki hai,
usme wire ka rate 940 likha hai jo ab purana ho gaya - copper upar gaya hai, wire ka rate 955 hi lagega.

Wire ready stock hai, order milte hi dispatch. Baaki items 10 din mein.
Transport aapka rahega, maal Bhosari godown se uthana hoga.
Payment 45 din invoice se. Rate 15 din tak valid hai.

{E_NO_BID}

Dhanyavaad,
Sachin Bhosale
{sup["name"]}
GSTIN: {sup["gstin"]}
Phone: {sup["phone"]}
"""
    msg = email(sup["email"], "Sachin Bhosale", f"Re: {RFQ_NO} - rate", body,
                datetime.combine(date(2026, 11, 16), time(18, 42), IST), "e-punecopper-20261116")  # fmt: skip
    msg.add_attachment(photo, maintype="image", subtype="jpeg", filename="IMG-20261116-WA0007.jpg")
    return msg.as_bytes(), [body, str(msg["From"]), str(msg["Subject"])]


def render_c_email(q: dict[str, Any]) -> tuple[bytes, list[str]]:
    sup = q["supplier"]
    body = f"""Dear Ms Kulkarni,

Ref: our offer VEC/OFF/2026/0931 dated 14-11-2026 against your enquiry {RFQ_NO}.

As discussed on phone today, we accept your request for payment 45 days from date of invoice in place of
30 days, provided the purchase order is placed on or before 25-11-2026.

All other terms remain as per our offer. Copper wire rate will be re-fixed on LME CSP of the day before
dispatch, as mentioned in our offer.

Regards,
Hardik Patel
Marketing, {sup["name"]}
Ph: {sup["phone"]}
"""
    msg = email(sup["email"], "Hardik Patel", f"RE: Payment terms - {RFQ_NO} - our offer VEC/OFF/2026/0931", body,
                datetime.combine(date(2026, 11, 20), time(12, 5), IST), "c-vatrak-20261120")  # fmt: skip
    return msg.as_bytes(), [body, str(msg["From"]), str(msg["Subject"])]


# ---- the whole kit -----------------------------------------------------------------------------

FILES = {
    "A_western-industrial_quote.pdf": ("Q-A", "pdf_letterhead", "quote"),
    "A_western-industrial_quote_r2.pdf": ("Q-A-R2", "pdf_letterhead", "revision"),
    "B_shree-wires_quote_scanned.pdf": ("Q-B", "pdf_scanned", "quote"),
    "C_vatrak_price-sheet.xlsx": ("Q-C", "xlsx", "quote"),
    "C_vatrak_payment-terms.eml": ("Q-C-T2", "eml", "terms_change"),
    "D_indrayani_quote.docx": ("Q-D", "docx", "quote"),
    "E_pune-copper_quote.eml": ("Q-E", "eml_with_photo", "quote"),
    "E_pune-copper_rate-list.jpg": ("Q-E-PHOTO", "jpg_photo", "quote_attachment"),
}
PREVIEWS = ("B_shree-wires_quote_scanned.pdf", "E_pune-copper_rate-list.jpg")


def safety_problems(text: str) -> list[str]:
    """`documents.unsafe_text`, plus any bare run of ten digits that is not a 00000 phone."""
    bad = unsafe_text(text)
    bad += [f"digits {m}" for m in re.findall(r"(?<![\d/])\d{10}(?!\d)", text) if not m.startswith("00000")]
    return bad


def generate(profile_name: str, out: Path, seed: int = 42) -> dict[str, Any]:
    """Write the kit to `out` and return the answer key with the texts drawn into each file (`texts`) and the
    rendered pictures (`pictures`) for previews."""
    profile = load_profile(profile_name)
    today, today_source = business_date(profile)
    rfq = rfq_block(profile)
    held_out = set(profile.get("hold_out_suppliers") or [])
    sup_a, sup_b, sup_e = (master_supplier(profile, c) for c in ("SUP-006", "SUP-003", "SUP-005"))
    sup_c = new_supplier("Vatrak Enamel Conductors Pvt Ltd", "VTKCV0000E", "24", "Halol", "389350",
                         "Plot 52, GIDC Estate", "vatrakconductors", "+91 00000 90121")  # fmt: skip
    sup_d = new_supplier("Indrayani Foundry and Engineering", "INDFI0000G", "27", "Pune", "410507",
                         "Gat 118, Talegaon Dabhade MIDC", "indrayanifoundry", "+91 00000 90122")  # fmt: skip
    quotes = [quote_a(rfq, sup_a, False), quote_a(rfq, sup_a, True), quote_b(rfq, sup_b), quote_c(rfq, sup_c),
              quote_c_terms(sup_c), quote_d(rfq, sup_d, today), quote_e(rfq, sup_e),
              quote_e_photo(rfq, sup_e)]  # fmt: skip
    by_id = {q["quote_id"]: q for q in quotes}

    rng = random.Random(seed)  # noqa: S311 (pictures, not secrets)
    blobs: dict[str, bytes] = {}
    texts: dict[str, list[str]] = {}
    pictures: dict[str, Any] = {}
    blobs["A_western-industrial_quote.pdf"], texts["A_western-industrial_quote.pdf"] = render_a(by_id["Q-A"], rfq, rng)
    blobs["A_western-industrial_quote_r2.pdf"], texts["A_western-industrial_quote_r2.pdf"] = render_a(
        by_id["Q-A-R2"], rfq, rng
    )
    name = "B_shree-wires_quote_scanned.pdf"
    blobs[name], texts[name], pictures[name] = render_b(by_id["Q-B"], rfq, rng)
    blobs["C_vatrak_price-sheet.xlsx"], texts["C_vatrak_price-sheet.xlsx"] = render_c(by_id["Q-C"])
    blobs["C_vatrak_payment-terms.eml"], texts["C_vatrak_payment-terms.eml"] = render_c_email(by_id["Q-C-T2"])
    blobs["D_indrayani_quote.docx"], texts["D_indrayani_quote.docx"] = render_d(by_id["Q-D"], rfq)
    name = "E_pune-copper_rate-list.jpg"
    blobs[name], texts[name], pictures[name] = render_e_photo(by_id["Q-E"], rng)
    blobs["E_pune-copper_quote.eml"], texts["E_pune-copper_quote.eml"] = render_e_email(by_id["Q-E"], blobs[name])

    for fname, strings in texts.items():
        bad = [p for t in strings for p in safety_problems(t)]
        if bad:
            raise ValueError(f"{fname}: not synthetic-safe: {bad}")
    for q in quotes:
        sup = q["supplier"]
        assert is_valid_gstin(sup["gstin"]) and sup["gstin"][2:12] == sup["pan"] and "0000" in sup["pan"], sup
        q["split"] = "hold_out" if sup["code"] in held_out else "dev"
        q["files"] = [f for f, (qid, _, _) in FILES.items() if qid == q["quote_id"]]

    key = {
        "generator": GENERATOR_VERSION, "profile": profile_name, "seed": seed,
        "business_date": {"value": today.isoformat(), "source": today_source},
        "buyer": {"name": profile["company"]["legal_name"], "gstin": make_gstin("27", profile["company"]["pan"]),
                  "pan": profile["company"]["pan"]},
        "rfq": rfq,
        "files": {f: {"quote_id": qid, "format": fmt, "role": role} for f, (qid, fmt, role) in FILES.items()},
        "quotes": quotes,
        "notes": [
            "Fields hold what the supplier said; *_derived fields are worked out by code for scoring convenience.",
            "offer_type: as_asked, alternate_make, alternate_spec, quantity_differs, lump_sum, no_bid, not_quoted, "
            "not_in_rfq (a photo line that is no RFQ item).",
            "Q-E-PHOTO is what the attached rate-list photo alone says; Q-E (the email body) binds where they differ.",
            "Q-A-R2 revises Q-A; Q-C-T2 changes one term of Q-C. They are not extra suppliers.",
        ],
    }  # fmt: skip
    out.mkdir(parents=True, exist_ok=True)
    for fname, data in blobs.items():
        (out / fname).write_bytes(data)
    (out / "answer_key.json").write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "README.md").write_text(readme(key), encoding="utf-8")
    return {**key, "texts": texts, "pictures": pictures}


def readme(key: dict[str, Any]) -> str:
    quotes = {q["quote_id"]: q for q in key["quotes"]}
    out = [
        "# Supplier quotation samples (synthetic)",
        "",
        f"Five suppliers answer {key['rfq']['rfq_no']} of Apex Pumps (10 lines) in five formats, plus two follow-ups. "
        f"Business date for validity: {key['business_date']['value']} ({key['business_date']['source']}).",
        "",
        "Regenerate: `python -I datagen/generator/quote_samples.py apex` with the backend's Python. The exact "
        "truth per file and field is `answer_key.json`; everything here is made up (PANs carry 0000, phones +91 "
        "00000, emails .example).",
        "",
    ]
    for fname, meta in key["files"].items():
        q = quotes[meta["quote_id"]]
        sup = q["supplier"]
        master = sup["code"] or "not in the supplier master"
        out += [f"## {fname}", "", f"{meta['format']}, {meta['role']}: {sup['name']} ({master}), quote "
                f"{q['quote_id']}.", ""]  # fmt: skip
        if meta["role"] == "quote_attachment":
            out.append(f"- The photo attached to the email of {q['attachment_of']}; the email binds where they differ.")
        out += [f"- {t}" for t in q["traps"]]
        out.append("")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("profile", help="company profile under datagen/catalog, e.g. apex")
    parser.add_argument("--out", type=Path, help="folder to write to (default data/datasets/<dataset>/quotes)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--preview", type=Path, help="also save PNG previews of file A, the scan and the photo here")
    args = parser.parse_args()
    out = args.out or ROOT / "data" / "datasets" / load_profile(args.profile)["dataset"] / "quotes"
    made = generate(args.profile, out, args.seed)
    if args.preview:
        args.preview.mkdir(parents=True, exist_ok=True)
        for name in PREVIEWS:
            made["pictures"][name].save(args.preview / (Path(name).stem + ".png"))
        import pypdfium2

        pdf = pypdfium2.PdfDocument(str(out / "A_western-industrial_quote.pdf"))
        pdf[0].render(scale=1.6).to_pil().save(args.preview / "A_western-industrial_quote.png")
        pdf.close()
    print(f"wrote {len(made['files'])} files, answer_key.json and README.md to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
