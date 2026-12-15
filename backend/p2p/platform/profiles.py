"""The company's operating profile and what each profile has to set up (WP2).

A small company is not asked to do setup work that its work never needs. The profile is chosen once at onboarding and can
be changed later by one administrator with another's approval (D-22): it decides, for every setup area, whether the
company *must* finish it (mandatory), is *shown* it as a warning (optional) or does not see it at all (hidden).

What "ready" means stays in `platform/readiness.py`: this module only says which of readiness's own checks a profile
needs. The checklist (`platform/checklist.py`) shows the two together, so a change to a check never has to be made twice.

The profile is also the one switch for how the company runs (`platform/erp_mode.py`): with an ERP (the first two
profiles) the ERP owns the items and bills of materials and a person does not edit them here; standalone, the Planner does.
Of the two ERP profiles, the first has the ERP send production orders that this platform nets through its bills (A1: MRP
runs here), the second has the ERP send its own MRP results or requisitions and this platform only buys (A2: MRP does not
run here). A services and trading company makes nothing, so it has no MRP and no bills of materials.

No area is hidden today. The profiles differ in one place: a services and trading company is not held back by the stock
position, and it is not required to have a place that holds stock. `hidden` is part of the vocabulary for the next
profile (a company that buys only services).

Adding a profile means a row in `PROFILES` and a column in `MATRIX` for every area; a test reads the catalogue and fails
if one is missing.
"""

from dataclasses import dataclass
from typing import Any

MANUFACTURING_ERP_ORDERS = "manufacturing_erp_orders"
MANUFACTURING_ERP = "manufacturing_erp"
MANUFACTURING_STANDALONE = "manufacturing_standalone"
SERVICES_TRADING = "services_trading"

MANDATORY, OPTIONAL, HIDDEN = "mandatory", "optional", "hidden"
APPLICABILITY = (MANDATORY, OPTIONAL, HIDDEN)


@dataclass(frozen=True)
class Profile:
    code: str
    name: str
    description: str


PROFILES: tuple[Profile, ...] = (
    Profile(
        MANUFACTURING_ERP_ORDERS,
        "Manufacturing, with an ERP that sends production orders",
        "The ERP owns items and bills and sends production orders: MRP runs here and nets them through its bills.",
    ),
    Profile(
        MANUFACTURING_ERP,
        "Manufacturing, planned in an ERP",
        "An ERP plans production and MRP: the platform loads its items, bills, demand and opening stock, and only buys.",
    ),
    Profile(
        MANUFACTURING_STANDALONE,
        "Manufacturing, planned here",
        "The company plans its own production: items and bills are entered here and MRP runs on this platform.",
    ),
    Profile(
        SERVICES_TRADING,
        "Services and trading",
        "Services and bought-in goods: no bills of material, and stock only where the company keeps it.",
    ),
)


@dataclass(frozen=True)
class Area:
    code: str  # the readiness check it is proved by
    title: str
    help: str  # what the company does to finish it


# in the order a company sets itself up
AREAS: tuple[Area, ...] = (
    Area("masters", "Master data", "Load the company, its places, items, suppliers and number series"),
    Area(
        "admins",
        "Two administrators",
        "Give a second person the admin role: one proposes a control, the other approves",
    ),
    Area("approval_bands", "Approval bands", "Cover every value a request or order can have with a rule"),
    Area("approvers", "Approvers", "Name a person who may approve for every role the rules use"),
    Area("non_po_rules", "Bills without an order", "Give a bill that arrived with no order its own approval rule"),
    Area(
        "separation",
        "A second person for every control",
        "Make sure each maker of a control has someone else to check it",
    ),
    Area(
        "duties",
        "Five different people",
        "Requester, approver, receiver, invoice approver and payer are never one person",
    ),
    Area("pending_changes", "No change waiting", "Approve or reject the control changes still waiting"),
    Area("company_bank", "The company's bank account", "Add the account payments are made from"),
    Area("supplier_bank", "Suppliers can be paid", "Verify each active supplier's bank account against its proof"),
    Area(
        "payment_payers",
        "Who pays, and who approves it",
        "The people who pay are not the only approvers of what they pay",
    ),
    Area("holidays", "Holidays", "Load the holidays of this financial year, so working-day dates are right"),
    Area("close_ready", "Close and the export", "Load the risk bands, the 2B tolerance and the ledger map"),
    Area("cutover_import", "Open documents", "Load the open orders, receipts and invoices of the old system"),
    Area("stock_position", "Stock position", "Load what is on the shelf, so the store check has a starting point"),
)

# mandatory / optional / hidden per profile and area
MATRIX: dict[str, dict[str, str]] = {
    MANUFACTURING_ERP_ORDERS: {
        "masters": MANDATORY,
        "admins": MANDATORY,
        "approval_bands": MANDATORY,
        "approvers": MANDATORY,
        "non_po_rules": MANDATORY,
        "separation": MANDATORY,
        "duties": MANDATORY,
        "pending_changes": MANDATORY,
        "company_bank": MANDATORY,
        "supplier_bank": MANDATORY,
        "payment_payers": MANDATORY,
        "holidays": MANDATORY,
        "close_ready": MANDATORY,
        "cutover_import": MANDATORY,
        "stock_position": MANDATORY,
    },
    MANUFACTURING_ERP: {
        "masters": MANDATORY,
        "admins": MANDATORY,
        "approval_bands": MANDATORY,
        "approvers": MANDATORY,
        "non_po_rules": MANDATORY,
        "separation": MANDATORY,
        "duties": MANDATORY,
        "pending_changes": MANDATORY,
        "company_bank": MANDATORY,
        "supplier_bank": MANDATORY,
        "payment_payers": MANDATORY,
        "holidays": MANDATORY,
        "close_ready": MANDATORY,
        "cutover_import": MANDATORY,
        "stock_position": MANDATORY,
    },
    MANUFACTURING_STANDALONE: {
        "masters": MANDATORY,
        "admins": MANDATORY,
        "approval_bands": MANDATORY,
        "approvers": MANDATORY,
        "non_po_rules": MANDATORY,
        "separation": MANDATORY,
        "duties": MANDATORY,
        "pending_changes": MANDATORY,
        "company_bank": MANDATORY,
        "supplier_bank": MANDATORY,
        "payment_payers": MANDATORY,
        "holidays": MANDATORY,
        "close_ready": MANDATORY,
        "cutover_import": MANDATORY,
        "stock_position": MANDATORY,
    },
    SERVICES_TRADING: {
        "masters": MANDATORY,
        "admins": MANDATORY,
        "approval_bands": MANDATORY,
        "approvers": MANDATORY,
        "non_po_rules": MANDATORY,
        "separation": MANDATORY,
        "duties": MANDATORY,
        "pending_changes": MANDATORY,
        "company_bank": MANDATORY,
        "supplier_bank": MANDATORY,
        "payment_payers": MANDATORY,
        "holidays": MANDATORY,
        "close_ready": MANDATORY,
        "cutover_import": MANDATORY,
        "stock_position": OPTIONAL,  # a services company may trade nothing from a shelf
    },
}

DEFAULT = MANUFACTURING_STANDALONE


def of(code: str | None) -> Profile:
    """The profile by its code (the default when it is empty or unknown: a company made before profiles existed)."""
    return next((p for p in PROFILES if p.code == code), next(p for p in PROFILES if p.code == DEFAULT))


def has_erp(profile: str | None) -> bool:
    """Whether an ERP owns the items and bills of materials: they are read only here and kept by its import."""
    return of(profile).code in (MANUFACTURING_ERP_ORDERS, MANUFACTURING_ERP)


def manufactures(profile: str | None) -> bool:
    """Whether the company makes anything: a services and trading company has no MRP and no bills of materials."""
    return of(profile).code != SERVICES_TRADING


def mrp_mode(profile: str | None) -> str:
    """Who runs MRP: the ERP (it sends its own results) or this platform (`local`, from the ERP's orders or its own)."""
    return "erp" if of(profile).code == MANUFACTURING_ERP else "local"


def applies(profile: str | None, area: str) -> str:
    """Mandatory, optional or hidden: what this profile does about this setup area."""
    return MATRIX.get(of(profile).code, {}).get(area, MANDATORY)


def keeps_stock(profile: str | None) -> bool:
    """Whether the company has a stock position to answer for: a place that holds stock, and what is on its shelves."""
    return applies(profile, "stock_position") == MANDATORY


def view(profile: str | None) -> dict[str, Any]:
    """The profile and the matrix, for a screen (so the words and the labels are written once, here)."""
    found = of(profile)
    return {
        "profile": {"code": found.code, "name": found.name, "description": found.description},
        "profiles": [
            {"code": p.code, "name": p.name, "description": p.description, "has_erp": has_erp(p.code)} for p in PROFILES
        ],
        "areas": [
            {"code": a.code, "title": a.title, "help": a.help, "applicability": applies(found.code, a.code)}
            for a in AREAS
        ],
    }
