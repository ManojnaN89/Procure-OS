# FMCG domain brief (stream R)

Short facts behind the Veridian Consumer Foods demo data (a fictional biscuit maker). Numbers used by the dataset
itself are in `datagen/catalog/veridian/company.yaml`; this page gives the reason and the source for each regulatory
claim. Everything the demo names is invented: company, suppliers, people, prices.

## 1. Product structure

Retail packs of biscuits and cookies in a printed laminate, packed in a mono carton or a printed film pack, then in a
corrugated shipper. A shipper holds 24 retail packs (a case) for the small packs, 12 for family packs.

| SKU | Retail pack | Packs a case | Case | Batch (cases) |
|---|---|---|---|---|
| Choco chip cookies | 75 g | 24 | CTN | 125 |
| Butter cookies | 150 g | 12 | CTN | 100 |
| Cashew cookies | 100 g | 24 | CTN | 125 |
| Glucose biscuits (family pack) | 250 g | 12 | CTN | 100 |

Net quantity and the count in a case are a declaration under the Legal Metrology (Packaged Commodities) Rules, 2011
(rule 6: net quantity, month and year of packing, retail sale price, consumer care details): sources at
<https://www.legalmetrology.gov.in> and the Act's text on India Code. The exact case count is a company packing standard,
not a rule.

## 2. Recipe (formula) bill per dough batch, by weight

One dough batch is 250 kg of mixed dough. A representative choco chip batch (`SF-CC`):

| Material | kg per 250 kg batch |
|---|---|
| Maida (refined wheat flour) | 120 |
| Powdered sugar | 55 |
| Bakery shortening / palm oil | 40 |
| Invert syrup / liquid glucose | 12 |
| Skimmed milk powder | 8 |
| Cocoa powder | 6 |
| Compound chocolate chips | 4 |
| Salt | 1.5 |
| Sodium bicarbonate | 1.2 |
| Ammonium bicarbonate | 0.8 |
| Lecithin | 0.5 |
| Flavour | 0.5 |
| Colour | 0.5 |
| **Total** | **250.0** |

The batch is mixed, sheeted, cut, baked and cooled. **Process yield** is the share of what went in that comes out good:
about 96% for dough (mixing and sheeting loss) and 96% from dough to packed biscuits (baking moisture loss and
breakage). Yield varies by line and shift; it is a planning figure the plant keeps, not a published standard.

## 3. Packaging bill per SKU

Per 125-case batch of 75 g choco chip (3,000 retail packs):

| Material | Quantity per batch | Unit |
|---|---|---|
| Printed laminate roll (BOPP/metallised) | 44 | kg |
| Mono carton | 3,000 | nos |
| Corrugated shipper (5-ply CFC) | 125 | nos |
| Tray / liner | 125 | nos |
| Tape | 1.25 | kg |

"CFC" is the trade's shorthand for a corrugated fibreboard carton; the 5-ply board and the print are the artwork-specific
part, which is why packaging is bought by RFQ rather than from a price list.

## 4. Stock rules

- **Batch / lot control** on every raw material and every finished SKU: a batch number, a manufacturing date and an
  expiry date come with each receipt. Practice for any food business under FSSAI's Schedule 4 (Part II, storage: stock
  rotation, no pest or cross-contamination, FIFO/FEFO), <https://www.fssai.gov.in>.
- **FEFO** (first expiry, first out): the batch expiring first is issued first. A GMP convention, not a statute;
  Schedule 4's stock-rotation duty is the regulatory hook.
- **Quarantine on receipt, QA release against a Certificate of Analysis (COA)**: goods sit in an inspection hold until a
  quality person releases the batch. The COA is the supplier's own analysis of that lot (moisture, fat, protein, ash,
  microbiological counts). Practice, written into the company's Food Safety Management System (FSSC 22000 / ISO 22000
  style); FSSAI Schedule 4 makes the business responsible for the safety of what it uses.
- **Shelf life at receipt** (minimum remaining life, e.g. 75% for a 6-month material): a purchasing term, not law. The
  demo uses it to show a short-life lot being refused or escalated.

## 5. Buying

- **Commodities** (maida, sugar, palm oil) are bought on **rate contracts** with a price revision (monthly or quarterly),
  and released against the contract. Sugar and palm oil move with the market; the contract fixes a formula or a price
  with a review date, and a revision is a new version with an effective date.
- **Packaging** is **artwork-specific**: a new SKU or a design change means new plates and a new print run, so it is
  bought by RFQ with a minimum order quantity (a laminate roll is 200–500 kg; a shipper run is 5,000–10,000 nos).
- **Supplier documents**: FSSAI licence (mandatory for any food business operator, FSS (Licensing and Registration)
  Regulations 2011), GST registration, PAN, Udyam (MSME), and a COA per lot. A missing or expired FSSAI licence stops a
  purchase from that supplier.
- **Weight tolerance at receipt**: bagged flour and sugar are weighed; a 0.5–1% shortfall on a 50 kg bag is normal
  handling loss and is a commercial tolerance, not a rule.

## 6. Tax

Rates below are the ones in `data/reference/` (GST 2.0, Notification 9/2025-Central Tax (Rate) dated 17.09.2025, in force
from 22.09.2025; the earlier rates from Notification 1/2017 as amended). Confirm with the company's consultant before
using them commercially.

| Class | HSN | GST before 22.09.2025 | GST from 22.09.2025 |
|---|---|---|---|
| Biscuits, cookies, bakers' wares | 1905 | 18% | 5% |
| Wheat flour (maida), pre-packaged and labelled | 1101 | 5% | 5% |
| Cane sugar | 1701 | 5% | 5% |
| Palm oil, refined | 1511 | 5% | 5% |
| Cocoa powder | 1805 | 5% | 5% |
| Chocolate and cocoa preparations (chips) | 1806 | 18% | 5% |
| Skimmed milk powder | 0402 | 5% | 5% |
| Glucose / invert syrup | 1702 | 18% | 5% |
| Salt | 2501 | nil | nil |
| Corrugated cartons | 4819 10 | 12% | 5% |
| Printed laminate (plastic film) | 3920 | 18% | 18% |
| Labels | 4821 | 18% | 18% |
| Adhesive tape | 3919 | 18% | 18% |

Sources: `data/reference/gst_goods_rates_2025-09-22.csv` and `gst_rate_history_catalogue.csv`, which cite the
notifications and the 56th Council press release (PIB, 03.09.2025). UQC units come from the GST unit list
(`KGS`, `LTR`, `MTS`, `CTN`, `PAC`, `NOS`).

**TDS** (section numbers of the Income-tax Act, 1961, to 31.03.2026; the same heads continue in s.393 of the Income-tax
Act, 2025 from 01.04.2026):

- **194Q** — 0.1% on purchases of goods above ₹50 lakh a seller in a year, for a buyer with turnover above ₹10 crore.
  Maida, sugar, oil, cartons and laminate are all goods, so this is the section that applies to them. Not applied where
  another provision applies (e.g. 194C on a job-work bill). `data/reference/tds_sections.csv`.
- **194C** — 1% (individual/HUF) or 2% (others) on a contract for work, including co-packing and job work. A co-packer
  who only supplies labour against our material can be 194C on the labour value.
- **194J** — 10% on professional fees; 2% on technical services. Not expected on material purchases.

## 7. What finance checks

- **Standard cost per kg vs actual** and the purchase price variance (PPV) on commodities: the standard is the budget
  rate, the actual is the invoice or receipt price, and the variance is reported by item and month.
- **Budget per plant and cost centre**: materials to production, packaging to packing, maintenance to the plant.
- **Three-way match with weight tolerance**: order, receipt (weighed) and invoice must agree within the tolerance table.
- **MSME payment deadlines**: the MSMED Act, 2006, s.15 — 45 days where there is a written agreement, 15 days where
  there is none; s.16 interest at three times the RBI bank rate, compounded monthly. Income-tax Act s.43B(h) allows the
  deduction only when the micro/small supplier is paid in time.
- **Landed cost**: freight inward on a delivered price is part of the cost of the material (a separate GL in the demo).

## 8. Roles in a typical Indian FMCG plant

Demand/production planner; raw-material (RM) stores; packaging-material (PM) stores; QA (quality assurance/control);
RM buyer; PM buyer; purchase head; plant head; finance controller; CFO; accounts payable (AP); ERP/IT administrator.
The demo's twelve people cover these with the platform's existing roles.

## 9. Terms for the glossary

| Term | Meaning |
|---|---|
| MRP | Material Requirements Planning: what to make and buy, how much, by when |
| RM / PM | Raw material / packaging material |
| GRN | Goods Receipt Note: the record of what arrived |
| COA | Certificate of Analysis: the supplier's test result for one lot |
| FEFO | First Expiry, First Out |
| QA release | Quality's decision that a batch may be used |
| Rate contract | A price agreed for a period, released against as needed |
| PR | Purchase Requisition (a request to buy) |
| PO | Purchase Order |
| RFQ | Request for Quotation |
| CFC | Corrugated fibreboard carton |
| MOQ | Minimum order quantity |
| PPV | Purchase price variance |

## 10. Not verified

- The exact FSSAI licence thresholds (₹12 lakh registration, ₹20 crore central licence) are the figures commonly
  published; read them in the Regulations before a real filing. Flagged for the company's consultant.
- The GST treatment of a few inputs (glucose syrup classification, printed laminate against printed cartons) depends on
  the description on the invoice; the demo uses the reference table and marks nothing as CONFIRMED that is not in it.
- Process yields and batch sizes are typical figures, not any company's.
