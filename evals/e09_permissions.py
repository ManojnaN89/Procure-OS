"""E09: who may do what, as a role-by-action matrix from the plan, against what the API actually allows."""

import lib
from fastapi.testclient import TestClient
from lib import Outcome

ID = "E09"
TITLE = "Every write action is open to exactly the roles the plan names"
REQUIREMENT = "Rule 7 and the plan: requester, buyer, approver and administrator duties are separate; nobody else can do them; nobody can without logging in"

ROLES = ["Admin", "Requester", "Buyer", "Approver", "Store", "Quality", "AP", "Finance"]

# The company is Apex, whose profile (`role_permissions`, `role_templates` in company.yaml; the four-role roster) gives the
# Buyer the request and order approvals of its own band and Finance the AP desk and the supplier document check (it receives no goods: owner, 16 Dec).
BUYER_ASKS = {"Requester", "Buyer"}  # request.create
BUYER_DECIDES = {"Approver", "Buyer"}  # request.approve and po.approve
AP_DESK = {"AP", "Finance"}  # Finance holds the AP duties (role template AP)
GOODS_DESK = {"Store"}  # grn.create: Finance holds none (owner, 16 Dec)
# A request's submit is gated by the requests screen; "the owner or a buyer" is checked on the record, so an unknown number
# answers 404 to every role that sees requests.
SEES_REQUESTS = {"Admin", "Requester", "Buyer", "Approver", "Store", "Quality"}

# (method, path, body, the roles the plan lets do it). Identifiers do not exist: the permission check comes first, so a
# role that is allowed gets 404, 409 or 422 and a role that is not gets 403.
MATRIX = [
    ("POST", "/api/replenishment/run", {}, {"Buyer"}),
    ("POST", "/api/requisitions", {"lines": [{"item_code": "A", "qty": "1"}], "need_by": "2026-11-20"}, BUYER_ASKS),
    ("POST", "/api/requisitions/NOPE/copy", {}, BUYER_ASKS),
    ("POST", "/api/inventory/issue", {"item_code": "A", "location": "WH", "qty": "1"}, {"Store"}),
    (
        "POST",
        "/api/inventory/count",
        {"item_code": "A", "location": "WH", "counted_qty": "1", "reason": "x"},
        {"Store"},
    ),
    ("POST", "/api/requisitions/NOPE/submit", None, SEES_REQUESTS),
    ("POST", "/api/requisitions/NOPE/approve", {}, BUYER_DECIDES),
    ("POST", "/api/requisitions/bulk-approve", {"requests": ["NOPE"]}, BUYER_DECIDES),
    ("POST", "/api/requisitions/NOPE/reject", {"reason": "x"}, BUYER_DECIDES),
    ("POST", "/api/requisitions/NOPE/return", {"reason": "x"}, BUYER_DECIDES),
    ("POST", "/api/requisitions/NOPE/source", None, {"Buyer"}),
    ("POST", "/api/rfqs/NOPE/quotes", {"supplier_code": "S", "lines": []}, {"Buyer"}),
    ("POST", "/api/rfqs/NOPE/award", {"choices": {}}, {"Buyer"}),
    ("POST", "/api/quote-drafts/1/confirm", {}, {"Buyer"}),
    ("POST", "/api/quote-drafts/1/dismiss", {}, {"Buyer"}),
    ("POST", "/api/purchase-orders/NOPE/send", None, {"Buyer"}),
    ("POST", "/api/purchase-orders/NOPE/acknowledge", {}, {"Buyer"}),
    ("POST", "/api/purchase-orders/NOPE/cancel", {"reason": "x"}, {"Buyer"}),
    ("POST", "/api/purchase-orders/NOPE/close-balance", {"reason": "x"}, {"Buyer"}),
    # Block 13 (spec 10.1): short-close, GSTR-2B, standard prices, close and reconciliation writes keep their roles.
    ("GET", "/api/purchase-orders/NOPE/close-balance/preview", None, {"Buyer"}),
    ("POST", "/api/purchase-orders/NOPE/short-closes/1/withdraw", {}, set(ROLES)),
    ("POST", "/api/gst/gstr2b", {}, {"AP", "Finance"}),
    ("POST", "/api/prices/standard", {"item": "A", "price": "1", "effective_from": "2026-12-01", "reason": "x"},
     {"Finance"}),  # fmt: skip
    ("POST", "/api/close/periods/2026-11/close", {"reason": "x"}, {"Finance"}),
    ("POST", "/api/reconciliation/bank-lines/999999/not-ours", {"reason": "x"}, {"Finance"}),
    ("POST", "/api/reconciliation/vendor-statements/999/lines/1/resolve", {"note": "x"}, AP_DESK),
    ("POST", "/api/purchase-orders/NOPE/revise", {"reason": "x", "lines": [{"line_no": 1, "qty": "1"}]}, {"Buyer"}),
    ("POST", "/api/purchase-orders/NOPE/receive", {"lines": [{"line_no": 1, "qty_received": "1"}]}, GOODS_DESK),
    (
        "POST",
        "/api/receipts/NOPE/inspect",
        {"lines": [{"line_no": 1, "qty_accepted": "1", "qty_rejected": "0"}]},
        {"Store", "Quality"},  # block 9 (spec 9.1, 10.1): grn.inspect is Quality's and Store's
    ),
    ("POST", "/api/receipts/NOPE/reverse", {"reason": "x"}, GOODS_DESK),
    ("POST", "/api/returns", {"reason": "x", "lines": []}, GOODS_DESK),
    ("POST", "/api/returns/NOPE/dispatch", {"challan": "x", "vehicle": "y"}, GOODS_DESK),
    ("POST", "/api/returns/NOPE/outcome", {"lines": {"1": "replace"}}, {"Buyer"}),
    ("POST", "/api/returns/NOPE/cancel", {"reason": "x"}, GOODS_DESK),
    ("POST", "/api/receipt-excess/1/accept", {"version": 1, "reason": "x"}, {"Buyer"}),
    ("POST", "/api/receipt-excess/1/return", {"reason": "x"}, {"Buyer"}),
    ("POST", "/api/inventory/holds/1/scrap", {"qty": "1", "reason": "x"}, {"Store", "Quality"}),
    ("POST", "/api/invoices", {"supplier_code": "S", "number": "N", "date": "2026-11-06", "lines": []}, AP_DESK),
    ("POST", "/api/invoices/NOPE/rematch", None, AP_DESK),
    ("POST", "/api/invoices/NOPE/release", {"reason": "x"}, AP_DESK),
    ("POST", "/api/invoices/NOPE/cancel", {"reason": "x"}, AP_DESK),
    ("POST", "/api/payment-runs", {"run_date": "2026-11-06"}, {"Finance"}),
    ("POST", "/api/payment-runs/NOPE/file", None, {"Finance"}),
    ("POST", "/api/tds/confirm", {"ids": []}, {"Finance"}),
    ("GET", "/api/tds?status=proposed", None, {"Finance"}),
    ("POST", "/api/purchase-orders/NOPE/advance", {"reason": "x"}, {"Finance", "Buyer"}),
    ("POST", "/api/advances/999999/recover", {"reason": "x"}, {"Finance", "Buyer"}),
    ("POST", "/api/debit-notes", {"supplier": "NOPE", "taxable": "1", "reason": "x"}, AP_DESK),
    ("POST", "/api/payment-runs/statement", {"csv": "date,narration,debit\n2026-11-06,x,1\n"}, {"Finance"}),
    ("POST", "/api/reconciliation/vendor-statements?supplier=NOPE", None, AP_DESK),
    ("POST", "/api/reconciliation/bank-lines/999999/confirm", {"payment": "NOPE"}, {"Finance"}),
    ("POST", "/api/vendors", {"legal_name": "x"}, {"Buyer", "Approver"}),
    ("PUT", "/api/vendors/NOPE", {"trade_name": "x"}, {"Buyer", "Approver"}),
    ("POST", "/api/vendors/NOPE/bank", {"account_no": "1", "ifsc": "x"}, {"Buyer", "Approver"}),
    ("POST", "/api/vendors/NOPE/documents", {"type": "pan"}, {"Buyer", "Approver"}),
    ("POST", "/api/vendors/NOPE/documents/1/verify", {}, {"Approver", "Finance"}),  # supplier.verify_docs: Finance checks suppliers too
    ("POST", "/api/contracts", {"supplier_code": "S", "valid_from": "2026-11-01"}, {"Buyer", "Approver"}),
    ("POST", "/api/contracts/NOPE/prices", {"item_code": "A", "price": "1"}, {"Buyer", "Approver"}),
    ("POST", "/api/contracts/NOPE/activate", {}, {"Approver"}),
    ("POST", "/api/alerts/run", None, {"Admin", "Buyer"}),
    ("PUT", "/api/demand/mappings/NOPE", {"columns": {}}, {"Store"}),  # demand.import: the store's (0051, OP-3)
    ("POST", "/api/demand/import/NOPE", None, {"Store"}),
    ("POST", "/api/material-requests/check", {"location": "NOPE"}, {"Store"}),
    ("POST", "/api/store-checks/NOPE/confirm", {}, {"Store"}),
    ("POST", "/api/material-requests/make", None, {"Store"}),
    ("POST", "/api/material-requests/NOPE/issue", {}, {"Store"}),
    ("POST", "/api/material-requests/NOPE/cancel", {"reason": "x"}, {"Store"}),
    ("POST", "/api/supplier-agent/chase", {}, {"Buyer"}),
    ("POST", "/api/unordered-receipts", {}, GOODS_DESK),
    ("POST", "/api/unordered-receipts/NOPE/approve", {}, {"Approver"}),
    ("POST", "/api/unordered-receipts/NOPE/reject", {"reason": "x"}, {"Approver"}),
    ("POST", "/api/unordered-receipts/NOPE/order", {"unit_price": "1"}, {"Buyer"}),
    ("POST", "/api/unordered-receipts/NOPE/receive", None, GOODS_DESK),
    ("POST", "/api/unordered-receipts/NOPE/returned", {}, GOODS_DESK),
    ("POST", "/api/invoice-drafts/1/confirm", {}, AP_DESK),
    ("POST", "/api/invoice-drafts/1/dismiss", {}, AP_DESK),
    ("POST", "/api/purchase-orders/NOPE/approve", {}, BUYER_DECIDES),
    ("POST", "/api/purchase-orders/NOPE/reject", {"reason": "x"}, BUYER_DECIDES),
    ("POST", "/api/vendors/NOPE/status", {"to": "active", "reason": "x"}, {"Buyer", "Approver"}),
    ("POST", "/api/settings", {"stale_requisition_days": "5"}, {"Admin"}),
    ("GET", "/api/admin/audit", None, {"Admin"}),
    ("GET", "/api/admin/agent-runs", None, {"Admin"}),
    ("GET", "/api/admin/users", None, {"Admin"}),
    ("GET", "/api/admin/rules", None, {"Admin"}),
    ("POST", "/api/admin/rules/approval/publish", {}, {"Admin"}),
    (
        "POST",
        "/api/admin/users",
        {
            "email": "x@y.example",
            "password": "p",
            "display_name": "x",
            "role": "Requester",
        },
        {"Admin"},
    ),
]
# Who may read each list, from the plan's role table (B-blueprint 4.2: "Sees after login" and typical permissions).
# A path not named here is a company-wide list every signed-in person may read.
READERS = {
    "/api/invoices": {"Admin", "Approver", "AP", "Finance"},  # invoice.view, invoice.match or invoice.approve
    "/api/invoice-drafts": {"Admin", "AP", "Finance"},  # invoice.view or invoice.book: the AP desk's intake drafts
    # AP-01: each screen group asks for its own permissions (permissions.py SCREENS), so a role whose work does not touch
    # the screen is refused, not served the company's data.
    "/api/rfqs": {"Admin", "Buyer", "Approver"},
    "/api/purchase-orders": {"Admin", "Buyer", "Approver", "Store", "AP", "Finance"},
    "/api/receipts": {"Admin", "Buyer", "Store", "Quality"},
    "/api/control-tower": {"Admin", "Buyer", "Approver", "Finance"},
    "/api/kpis": {"Admin", "Buyer", "Approver", "Finance"},
    "/api/receiving/waiting": {"Admin", "Buyer", "Store", "Quality"},
    "/api/vendors": {"Admin", "Buyer", "Approver", "AP", "Finance"},
    "/api/trail": {"Admin", "Approver", "Finance", "Buyer"},  # the trail card is on the Buyer's request, RFQ and order pages
    "/api/requisitions": {"Admin", "Requester", "Buyer", "Approver", "Store", "Quality"},
    "/api/inventory": {"Admin", "Requester", "Buyer", "Approver", "Store", "Quality"},  # Finance read it only through grn.create
    "/api/export/requests": {"Admin", "Requester", "Buyer", "Approver", "Store", "Quality"},
}

READS = [
    "/api/requisitions",
    "/api/rfqs",
    "/api/purchase-orders",
    "/api/receipts",
    "/api/workspace",
    "/api/control-tower",
    "/api/exceptions",
    "/api/kpis",
    "/api/alerts",
    "/api/invoice-drafts",
    "/api/invoices",
    "/api/receiving/waiting",
    "/api/inventory",
    "/api/export/requests",
    "/api/vendors",
    "/api/payment-terms",
    "/api/dashboard",
    "/api/settings",
    "/api/notifications",
    "/api/trail",
]


def run(ctx) -> Outcome:
    from p2p.main import app

    out = Outcome(True)
    world = lib.build_world("e09", with_stock=False)
    client = TestClient(app)
    over: list[str] = []
    under: list[str] = []
    cells = 0
    for method, path, body, allowed in MATRIX:
        for role in [*ROLES, None]:
            headers = world.headers(role) if role else {}
            if method == "GET":
                resp = client.get(path, headers=headers)
            else:
                resp = client.request(method, path, json=body, headers=headers)
            passed_gate = resp.status_code not in (401, 403)
            should = role in allowed
            cells += 1
            if passed_gate and not should:
                over.append(f"{role or 'nobody signed in'} can {method} {path} (status {resp.status_code})")
            elif should and not passed_gate:
                under.append(f"{role} cannot {method} {path} (status {resp.status_code})")
    anon_reads = [p for p in READS if client.get(p).status_code != 401]
    refused_reads: list[tuple[str, str, int]] = []
    over_reads: list[tuple[str, str]] = []
    for role in ROLES:
        for path in READS:
            status = client.get(path, headers=world.headers(role)).status_code
            if role in READERS.get(path, set(ROLES)):
                if status != 200:
                    refused_reads.append((role, path, status))
            elif status != 403:
                over_reads.append((role, path))
    out.metrics = {
        "actions": len(MATRIX),
        "roles tried": len(ROLES) + 1,
        "cells checked": cells,
        "too permissive": len(over),
        "too strict": len(under),
        "reads open without login": len(anon_reads),
        "reads refused to a role the plan allows": len(refused_reads),
        "reads served to a role it does not": len(over_reads),
    }
    if over:
        out.find(
            "high",
            f"{len(over)} role(s) can do something the plan does not give them, e.g. {over[0]}; all: {over[:8]}",
        )
    if under:
        out.find(
            "medium",
            f"{len(under)} role(s) cannot do something the plan gives them, e.g. {under[0]}",
        )
    if anon_reads:
        out.find("high", f"these read endpoints answer without a login: {anon_reads}")
    if refused_reads:
        out.find(
            "high",
            f"a role the plan lets read is refused, e.g. {refused_reads[0]}; all: {refused_reads}",
        )
    if over_reads:
        out.find("high", f"a role the plan does not let read is served: {over_reads[:8]}")
    return out
