"""Company setup: who the people are and what they may do, who approves what, the company's policies and tolerances, and
how much the platform may do without a person. All of it is data an administrator changes on screen.

Every change needs a reason and writes two things: an audit row and a row in the setup history (who, when, old value,
new value, why). A decision made earlier stays explainable, because the value in force at any time can be read back from
the history. Admin is a setup role: it can change this but holds no business permission, and it cannot give itself one.

A change to a control (roles, permissions, limits, who approves, approval rules, policies, tolerances, automation, the
kill switch, whether a person may log in, a person's manager) applies at once through `setting_changes` (D60): checked,
written with the history and the audit row, and the director gets a short email about it. Nobody changes their own
access.
"""

import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy, autopilot_policy, planning
from p2p.approvals import deputies, system_requests
from p2p.approvals import rules as approval_rules
from p2p.approvals.rules import AMEND, BUYER_BAND_ERROR, buyer_band, chain_roles
from p2p.formulas.calendar import business_now, business_today
from p2p.formulas.estimate import DEFAULT_AVERAGE_PAID_MONTHS, DEFAULT_LAST_PAID_DAYS
from p2p.formulas.money import round_money
from p2p.formulas.payment import DEFAULT_PAYMENT_RUN_DAY, PAYMENT_RUN_DAYS
from p2p.invoices import tolerances as tolerance_versions
from p2p.masters import prospects, supplier_status, suppliers
from p2p.mrp import jobs as mrp_jobs
from p2p.mrp import release_guard
from p2p.orders import confirmation, document
from p2p.platform import (
    audit,
    checklist,
    company_state,
    duty_rules,
    erp_mode,
    input_policy,
    invites,
    mail,
    notifications,
    outbox,
    profiles,
    public_url,
    ratelimit,
    readiness,
    routing,
    setting_changes,
    settings,
    tenants,
    users,
)
from p2p.platform.api_types import Money
from p2p.platform.company_api import readiness_findings
from p2p.platform.permissions import can_anywhere, need_any, require, require_any
from p2p.platform.rows import rows as _rows
from p2p.platform.setting_changes import Change
from p2p.platform.sod import Actor
from p2p.platform.sod import user as user_actor
from p2p.receiving.stock import COUNT_AUTO_DEFAULT
from p2p.requests import estimates, material
from p2p.requests import jobs as request_jobs
from p2p.sourcing import templates

router = APIRouter(prefix="/api/setup", tags=["setup"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Rows = list[dict[str, Any]]
D = Decimal

PeopleAdmin = Annotated[routing.TenantContext, Depends(require("admin.users"))]
RulesAdmin = Annotated[routing.TenantContext, Depends(require("admin.rules"))]
SettingsAdmin = Annotated[routing.TenantContext, Depends(require("admin.settings"))]
AuditViewer = Annotated[routing.TenantContext, Depends(require("audit.view"))]

# ---- what can be set --------------------------------------------------------------------------

PERMISSIONS: dict[str, str] = {
    "track.view": "Track documents they can read",
    "reports.view": "See management reports",
    "team.reassign": "Move purchase orders and quotation requests between buyers and give out savings opportunities",
    "sod.review": "Review the monthly segregation-of-duties list and mark it reviewed",
    "sod.review_manager": "Review the Manager's own exceptions and mark them reviewed",
    "budget.approve_large": "Decide a budget top-up above Finance's limit",
    "budget.approve_small": "Decide a budget top-up above the automatic limit, up to Finance's",
    "award.decide_late": "Decide a late quote with stock cover beyond the buyer's limit",
    "decision_records.view": "See records behind their decisions",
    "plant_operations.view": "See their plant's stock and inbound deliveries",
    "commitments.view": "See open purchase order commitments",
    "request.create": "Raise a purchase request",
    "request.allocate": "Split a request line between cost centres, GL accounts or projects",
    "request.view_own": "See the requests they raised",
    "request.cancel_own": "Cancel their own requests",
    "request.submit": "Submit requests for approval",
    "request.view": "See every request",
    "request.approve": "Approve requests",
    "rfq.create": "Prepare requests for quotation",
    "rfq.send": "Send requests for quotation",
    "po.create": "Create purchase orders",
    "po.send": "Send purchase orders to suppliers",
    "po.approve": "Approve purchase orders",
    "supplier.view": "See suppliers",
    "supplier.propose": "Ask for a supplier to be activated, blocked or reviewed",
    "supplier.activate": "Approve a supplier's status change",
    "sourcing.route_approve": "Agree to a direct buy or a looser buying route",
    "supplier.documents": "Add a supplier's documents",
    "supplier.verify_docs": "Verify a supplier's documents against the originals",
    "supplier.verify_bank": "Verify a supplier's bank account against its proof",
    "contract.manage": "Store contracts and their price lists",
    "contract.activate": "Activate a contract",
    "benchmark.enter": "Enter or upload market benchmarks",
    "benchmark.verify": "Verify or reject market benchmarks others entered",
    "price.view": "See an item's prices side by side",
    "price.standard": "Set an item's standard price versions",
    "grn.create": "Receive and inspect goods",
    "grn.inspect": "Inspect goods",
    "receipt.reconcile": "Reconcile cases from recorded receipts",
    "grn.unordered_approve": "Approve goods received without an order",
    "stock.view": "See stock",
    "stock.issue": "Issue stock for use",
    "stock.adjust": "Correct stock after a count",
    "stock.quality": "Hold stock in quarantine or blocked, and decide on held stock",
    "replenishment.run": "Run automatic replenishment",
    "demand.import": "Load production orders and other demand from the ERP",
    "material.manage": "Run the store check, issue and cancel material requests",
    "master.view": "See the master data: items, bills of material, suppliers, contracts and places",
    "master.edit": "Add and change items and bills of material by file (where no ERP owns them)",
    "mrp.run": "Run MRP over the open demand",
    "mrp.release": "Release what MRP plans to buy to the store's check",
    "mrp.firm": "Firm and unfirm planned MRP orders",
    "admin.erp": "Set up the ERP connection and run its sync",
    "invoice.view": "See invoices",
    "invoice.book": "Enter invoices",
    "invoice.match": "Work on blocked invoices",
    "invoice.approve": "Approve the release of a blocked invoice",
    "payment.view": "See payments",
    "payment.propose": "Propose payment runs",
    "payment.approve": "Approve payment runs",
    "payment.record": "Record a payment and confirm a bank line",
    "tds.confirm": "Confirm the tax at source the platform proposes",
    "advance.request": "Ask for an advance on an order",
    "advance.approve": "Approve an advance on an order",
    "budget.view": "See budgets",
    "budget.manage": "Lock budget periods, close the year, adjust budgets",
    "gst.reconcile": "Compare GSTR-2B with our books",
    "accounts.export": "Make the accounting export",
    "admin.users": "Manage people and roles",
    "admin.rules": "Manage approval chains and approvers",
    "admin.settings": "Manage policies and automation",
    "audit.view": "See the audit log",
    "company.cutover": "Load open documents at cutover",
}
ADMIN_ONLY = {"admin.users", "admin.rules", "admin.settings", "admin.erp"}
# without these nobody could run the setup any more (the ERP connection is setup work too, but not needed from day one)
ADMIN_REQUIRED = {"admin.users", "admin.rules", "admin.settings", "audit.view"}
APPROVER_SOURCES = ("requester_manager", "department_head", "department_head_of", "designation", "location_head")


# Only settings that some code reads are offered here: a setting that nothing reads would be a control that does nothing.
# key -> (where it is stored, kind, label, help, default, low, high, choices)
POLICIES: dict[str, tuple[str, str, str, str, str, int | Decimal | None, int | Decimal | None, tuple[str, ...]]] = {
    **release_guard.POLICIES,
    **mrp_jobs.POLICIES,
    estimates.LAST_PAID_DAYS: (
        "org",
        "int",
        "Last purchase price lookback (days)",
        "Use the latest purchase price for request estimates up to this many calendar days after the order date",
        str(DEFAULT_LAST_PAID_DAYS),
        0,
        None,
        (),
    ),
    estimates.AVERAGE_PAID_MONTHS: (
        "org",
        "int",
        "Average purchase price lookback (months)",
        "Use purchase quantities in this many calendar months to weight average prices for request estimates",
        str(DEFAULT_AVERAGE_PAID_MONTHS),
        0,
        None,
        (),
    ),
    "ai_monthly_cost_cap_usd": (
        "org",
        "decimal",
        "Monthly AI budget (US dollars)",
        "Model calls stop for the month once this is spent (empty: no budget). A model with no known price is not used "
        "while a budget is set",
        "",
        0,
        100000,  # an input check (a typo guard), not a business limit
        (),
    ),
    "ai_cost_warn_pct": (
        "org",
        "int",
        "Warn at (% of the AI budget)",
        "The administrators are told once a month when the AI spend reaches this share of the budget",
        "80",
        1,
        100,
        (),
    ),
    "identity_check_methods": (
        "org",
        "list",
        "Identity check methods for a prospect",
        "How a person other than the buyer checks a new supplier's identity before its quote counts (D-03)",
        "pan_and_gstin_online,gst_certificate_seen,call_back_registered_number",
        None,
        None,
        (),
    ),
    "prospect_qualification_days": (
        "org",
        "int",
        "Days a prospect has to qualify (working days)",
        "A conditional award lapses when the supplier is not activated within this many working days",
        "10",
        1,
        90,
        (),
    ),
    "public_mail_domains": (
        "org",
        "list",
        "Public mail domains",
        "Email domains anyone can use; two suppliers sharing one of these are not flagged as related",
        "gmail.com,yahoo.com,yahoo.co.in,outlook.com,hotmail.com,rediffmail.com,icloud.com",
        None,
        None,
        (),
    ),
    "budget_policy": (
        "org",
        "choice",
        "Over-budget requests",
        "What happens when a request is over its budget",
        "warn",
        None,
        None,
        ("warn", "block"),
    ),
    "auto_approve_requires_budget": (
        "org",
        "bool",
        "Auto-approval needs budget",
        "A request that is over budget never approves itself",
        "true",
        None,
        None,
        (),
    ),
    "system_requests_need_approval": (
        "org",
        "bool",
        "Requests the system makes need approval",
        "Off: a request the system makes (from the sources listed below) needs no approval: it is approved when it is "
        "made, at any value; control stays at the order. Requests a person makes, forward buying and the assistant's "
        "drafts always follow the approval rules",
        "true",
        None,
        None,
        (),
    ),
    system_requests.SOURCES_SETTING: (
        "org",
        "list",
        "Sources of requests the system makes",
        "The request sources that count as the system's own: mrp and erp_mrp (the ERP's MRP), erp_pr (an ERP purchase "
        "requisition), production_order, joiner and material_request (a stock check's shortfall), joiner_plan, "
        "replenishment (a reorder point)",
        system_requests.DEFAULT_SOURCES,
        None,
        None,
        (),
    ),
    "budget_warn_pct": (
        "org",
        "decimal",
        "Budget warning at (% used)",
        "The one warning share of a budget: a request that brings it to this share used or more says so to the approver, "
        "and the Manager dashboard, the Budgets page and the alerts count from it too",
        "90",
        0,
        100,
        (),
    ),
    "budget_period": (
        "org",
        "choice",
        "Budget period",
        "A budget check counts from 1 April to the end of this month, this quarter or the year; what was not used in an "
        "earlier month is still there. The Budgets page and the Manager dashboard count the same months",
        "month",
        None,
        None,
        ("month", "quarter", "year"),
    ),
    "budget_block_pct": (
        "org",
        "decimal",
        "Over budget above (% used)",
        "A request that brings a budget above this share used is over budget (blocked or warned, as set above)",
        "100",
        50,
        200,
        (),
    ),
    "combine_window_days": (
        "org",
        "int",
        "Combine planned lines needed within (days)",
        "Shortfall and restock lines for the same item and delivery place, needed within this many days of each other, "
        "are bought on one requisition line while it is a draft (0: only the same day)",
        "7",
        0,
        60,
        (),
    ),
    "default_rfq_response_days": (
        "org",
        "int",
        "Days suppliers get to quote",
        "Working days from sending a request for quotation",
        "5",
        1,
        60,
        (),
    ),
    "rfq_negotiation_rounds": (
        "org",
        "int",
        "Maximum RFQ negotiation rounds",
        "Counter-offer rounds a buyer can send per RFQ",
        "2",
        0,
        10,
        (),
    ),
    "negotiation_tolerance_pct": (
        "org",
        "decimal",
        "Negotiation target above the last price paid (%)",
        "The target of a negotiation is the last price paid plus this share (or the lower market or quote figure)",
        "2",
        0,
        100,
        (),
    ),
    "negotiation_walk_away_pct": (
        "org",
        "decimal",
        "Negotiation walk-away above the last price paid (%)",
        "The most we will pay: the last price paid plus this share, never below the target",
        "5",
        0,
        100,
        (),
    ),
    "last_price_paid_days": (
        "org",
        "int",
        "A last price paid counts for (days)",
        "How long a last price paid is current: the Negotiation tab warns when it is older, and a cost recipe's market "
        "check runs by itself for an item whose last price paid is older. The price itself is not changed",
        "90",
        1,
        3650,
        (),
    ),
    "negotiation_rfq_value": (
        "org",
        "decimal",
        "Suggest negotiating an RFQ worth (Rs)",
        "Every item of an RFQ worth this much or more is suggested for negotiation",
        "500000",
        0,
        None,
        (),
    ),
    "negotiation_line_value": (
        "org",
        "decimal",
        "Suggest negotiating a line worth (Rs)",
        "An item of class A, or a line worth this much or more, is suggested for negotiation",
        "50000",
        0,
        None,
        (),
    ),
    "rfq_reminder_after_days": (
        "org",
        "int",
        "Remind a silent supplier after",
        "Working days; 0 switches reminders off",
        "2",
        0,
        30,
        (),
    ),
    "rfq_max_reminders": (
        "app",
        "int",
        "Most reminders to one supplier",
        "Reminders stop after this many",
        "2",
        0,
        10,
        (),
    ),
    "demand_change_case_days": (
        "app",
        "int",
        "Days to act on a demand change",
        "Working days the buyer or the store has to act on a case a change in the ERP's demand left (then it escalates)",
        "2",
        1,
        30,
        (),
    ),
    "rfq_supplier_count": (
        "app",
        "int",
        "Suppliers asked to quote",
        "How many suppliers a quotation request goes to",
        "3",
        1,
        20,
        (),
    ),
    "min_quotes_default": (
        "org",
        "int",
        "Quotes wanted",
        "The fewest quotes that can be awarded without a reason",
        "2",
        1,
        10,
        (),
    ),
    "mail_authserv_id": (
        "org",
        "host",
        "Our receiving mail server",
        "The name our own mail server writes in Authentication-Results (e.g. mx.google.com): only its check of a "
        "supplier's sender counts (D53). Empty: no sender is taken as checked, so a person confirms every emailed quote",
        "",
        None,
        None,
        (),
    ),
    "po_terms_template": (
        "org",
        "text",
        "Terms printed on the purchase order",
        "Standard terms printed after the order lines. Changes appear in policy history. Sent orders keep their terms. "
        "Fields filled in for each order: {{ po_no }}, {{ payment_terms }}, {{ delivery_terms }}, {{ ack_days }}. "
        "Clear this field to use the standard terms.",
        document.DEFAULT_TERMS,
        None,
        None,
        (),
    ),
    "rfq_email_template": (
        "org",
        "text",
        "Wording of the quotation request email",
        "Fields filled in for each supplier: "
        + ", ".join(f"{{{k}}} ({v})" for k, v in templates.FIELDS.items())
        + ". {items} and {reference} must be there.",
        templates.DEFAULT_RFQ_TEMPLATE,
        None,
        None,
        (),
    ),
    "low_price_flag_pct": (
        "org",
        "int",
        "Price that looks too good (percent below)",
        "A quote this far below the other quotes or the last price paid needs a question to the supplier first (0 switches it off)",
        "40",
        0,
        95,
        (),
    ),
    "cost_of_money_pct": (
        "org",
        "decimal",
        "Cost of money (percent a year)",
        "What a day of payment credit is worth when quotes are compared: a quote's terms worth is its total times the "
        "extra credit days over 365 times this rate (it is shown, never added to the total cost)",
        "12",
        0,
        100,
        (),
    ),
    "score_weight_price": (
        "org",
        "int",
        "Weight of price in the vendor score",
        "Shares of price, delivery and quality are taken in proportion to these three weights (quotes are compared by the versioned supplier selection rule)",
        "40",
        0,
        100,
        (),
    ),
    "score_weight_delivery": ("org", "int", "Weight of delivery record", "", "40", 0, 100, ()),
    "score_weight_quality": ("org", "int", "Weight of quality record", "", "20", 0, 100, ()),
    "supplier_ack_due_days": (
        "org",
        "int",
        "Order acknowledgement due after",
        "Working days after sending before an order is overdue",
        "2",
        0,
        30,
        (),
    ),
    "supplier_date_days": (
        "org",
        "int",
        "Late delivery date accepted (working days)",
        "Working days a supplier's promised date may be later than needed",
        "3",
        0,
        60,
        (),
    ),
    "count_auto_value": (
        "org",
        "decimal",
        "Automatic stock count limit (Rs)",
        "A count within this value posts automatically. A larger difference needs a second person",
        COUNT_AUTO_DEFAULT,
        0,
        None,
        (),
    ),
    "delivery_reminder_before_days": (
        "org",
        "int",
        "Remind a supplier before delivery (working days)",
        "One email this many working days before the promised date",
        "2",
        0,
        30,
        (),
    ),
    "delivery_overdue_after_days": (
        "org",
        "int",
        "Remind about a missed delivery after (working days)",
        "The first reminder when nothing has arrived by the promised date",
        "1",
        0,
        30,
        (),
    ),
    "delivery_overdue_every_days": (
        "org",
        "int",
        "Then remind every (working days)",
        "Until the goods arrive or the maximum is reached",
        "3",
        1,
        30,
        (),
    ),
    "delivery_overdue_max": ("org", "int", "Reminders about a missed delivery, at most", "", "3", 0, 10, ()),
    "payment_run_otp_above": (
        "org",
        "decimal",
        "One-time code to approve a payment run above (Rs)",
        "0.00: every run that pays money needs a code",
        "0.00",
        0,
        999999999,
        (),
    ),
    "tds_auto_confirm_zero": (
        "org",
        "bool",
        "A zero TDS needs no confirmation",
        "A zero tax under the item category's own section is confirmed by the rule",
        "true",
        None,
        None,
        (),
    ),
    "rtgs_from": (
        "org",
        "decimal",
        "RTGS above (Rs)",
        "A payment above this goes by RTGS, else by NEFT",
        "200000.00",
        0,
        999999999,
        (),
    ),
    "po_send_requires_confirmation": (
        "org",
        "bool",
        "A person sends orders",
        "Off: approved orders go to the supplier by themselves",
        "true",
        None,
        None,
        (),
    ),
    "price_band_pct": (
        "org",
        "decimal",
        "Price above estimate held at (%)",
        "An order priced more than this above the estimate is held",
        "15",
        0,
        100,
        (),
    ),
    "approval_reminder_hours": ("org", "int", "Remind an order approver after (hours)", "", "24", 1, 720, ()),
    "approval_reminder_days": (
        "org",
        "decimal",
        "Remind a request approver after (working days)",
        "One reminder by email, counted on the business calendar",
        "1",
        D("0.5"),
        30,
        (),
    ),
    "approval_escalation_days": (
        "org",
        "decimal",
        "Escalate a request approval after (working days)",
        "To the approver's manager, else the next approver",
        "2",
        D("0.5"),
        60,
        (),
    ),
    "approval_otp_above": (
        "org",
        "decimal",
        "One-time code to approve an order above (Rs)",
        "Approving a purchase order above this value needs a code sent to the approver. Every decision from an email "
        "link needs a code whatever the value.",
        "500000.00",
        0,
        999999999,
        (),
    ),
    "supplier_document_warn_days": ("org", "int", "Warn before a document expires (days)", "", "30", 0, 365, ()),
    supplier_status.ACTIVATION_ROLE: (
        "org",
        "choice",
        "Supplier activation role",
        "Use a role code from Approver roles. The person must also have the supplier activation permission.",
        supplier_status.DEFAULT_ACTIVATION_ROLE,
        None,
        None,
        (),
    ),
    "bank_verification_methods": (
        "org",
        "list",
        "Ways a supplier bank account may be verified",
        "Comma-separated, for example cancelled_cheque, bank_letter, penny_drop",
        suppliers.DEFAULT_METHODS,
        None,
        None,
        (),
    ),
    "max_input_quantity": (
        "org",
        "decimal",
        "Maximum line quantity",
        "",
        input_policy.DEFAULTS["max_input_quantity"],
        1,
        1_000_000_000,
        (),
    ),
    "max_input_line_value": (
        "org",
        "decimal",
        "Maximum line value (rupees)",
        "",
        input_policy.DEFAULTS["max_input_line_value"],
        1,
        1_000_000_000_000,
        (),
    ),
    "max_need_by_days": (
        "org",
        "int",
        "Furthest needed-by date (days)",
        "",
        input_policy.DEFAULTS["max_need_by_days"],
        7,
        3650,
        (),
    ),
    "max_invoice_age_days": (
        "org",
        "int",
        "Oldest invoice accepted (days)",
        "",
        input_policy.DEFAULTS["max_invoice_age_days"],
        0,
        3650,
        (),
    ),
    "clean_match_approver": (
        "org",
        "choice",
        "Who approves a clean three-way match",
        "rule: an invoice that matches the order and the receipt within the tolerance is approved by the match rule, so "
        "the person who entered it may still pay it; entered_by: the person who entered it approves it",
        "entered_by",
        None,
        None,
        ("entered_by", "rule"),
    ),
    "invoice_release_reason_min": (
        "org",
        "int",
        "Minimum letters in an invoice release reason",
        "",
        input_policy.DEFAULTS["invoice_release_reason_min"],
        2,
        200,
        (),
    ),
    "whole_number_units": (
        "org",
        "list",
        "Units that take whole numbers",
        "Comma-separated unit codes",
        input_policy.DEFAULTS["whole_number_units"],
        None,
        None,
        (),
    ),
    "auto_payment_run": (
        "org",
        "bool",
        "Propose payment runs automatically",
        "Finance reviews the run and sends it for sign-off",
        "false",
        None,
        None,
        (),
    ),
    "payment_run_single_signer": (
        "org",
        "bool",
        "One finance person may review and sign a payment run",
        "For small teams: the same finance person reviews the run and signs it; the one-time code is always required",
        "false",
        None,
        None,
        (),
    ),
    "payment_run_day": (
        "org",
        "choice",
        "Payment run day",
        "Day of the week to propose the run",
        DEFAULT_PAYMENT_RUN_DAY,
        None,
        None,
        PAYMENT_RUN_DAYS,
    ),
    "payment_run_window_days": (
        "org",
        "int",
        "Payment run window (days)",
        "Invoices due within this many days of the run date go in the run",
        "7",
        0,
        input_policy.PAYMENT_WINDOW_MAX,
        (),
    ),
    "bank_cooling_off_days": (
        "org",
        "int",
        "Changed bank account: working days before it is paid unchecked",
        "A payment to an account changed in the last days waits for Finance to check it with the supplier; 0 turns it off",
        "3",
        0,
        30,
        (),
    ),
    "msme_max_days": (
        "org",
        "int",
        "Small supplier: most days agreed in writing",
        "MSMED Act section 15: at most 45 days from acceptance",
        "45",
        1,
        45,
        (),
    ),
    "msme_no_agreement_days": (
        "org",
        "int",
        "Small supplier: days without a written agreement",
        "MSMED Act section 15: 15 days from acceptance",
        "15",
        1,
        45,
        (),
    ),
    "msme_warn_days": (
        "org",
        "int",
        "Small supplier: warn before the deadline (days)",
        "Invoices reaching the deadline within this many days are listed",
        "7",
        0,
        45,
        (),
    ),
    "tds_applicable_on_goods": (
        "org",
        "bool",
        "Tax at source on goods (194Q)",
        "Applies when the company's turnover is above the limit",
        "true",
        None,
        None,
        (),
    ),
    "duplicate_window_days": ("org", "int", "Duplicate request window (days)", "", "14", 0, 90, ()),
    "request_mailbox": (
        "org",
        "email",
        "Requests mailbox",
        "Mail sent to this address from a colleague is read as a purchase request (leave empty for none)",
        "",
        None,
        None,
        (),
    ),
    "invoice_receipt_mailbox": (
        "org",
        "email",
        "Invoices mailbox",
        "Invoices that suppliers send to this address are read into drafts for AP (leave empty for none)",
        "",
        None,
        None,
        (),
    ),
    "auto_replenishment": (
        "app",
        "bool",
        "Automatic replenishment",
        "Create requests every morning for stock at its reorder point",
        "false",
        None,
        None,
        (),
    ),
    "replenishment_owner": (
        "app",
        "email",
        "Restock recommendation owner",
        "Work email of the person responsible for restocking. Leave empty to use the storekeeper.",
        "",
        None,
        None,
        (),
    ),
    "receiving_buffer_days": (
        "app",
        "int",
        "Receiving buffer (working days)",
        "Supply counts for a need only when it is usable by it: the arrival plus this many working days of receiving and "
        "inspection (rule D-5, used by the store check and need check)",
        "0",
        0,
        10,
        (),
    ),
    "stock_freshness_days": (
        "app",
        "int",
        "Stock freshness (days)",
        "A stock check is refused when the stock of a line it rests on last moved more than this many days before the "
        "check; count the stock or refresh the stock data first",
        "90",
        1,
        365,
        (),
    ),
    "late_supply_case_days": (
        "app",
        "int",
        "Days to act on supply promised too late (working days)",
        "A buyer's case for an order promised after the need is due this many working days after it opens",
        "2",
        1,
        10,
        (),
    ),
    "case_due_days": (
        "org",
        "int",
        "Days to act on a stuck item (working days)",
        "A case moves to the manager this many working days after it opens (case_due_days)",
        "2",
        1,
        10,
        (),
    ),
    "auto_store_check": (
        "app",
        "bool",
        "Daily store check",
        "Propose stock checks each morning at 05:30. The storekeeper confirms each check before stock is set aside.",
        "true",
        None,
        None,
        (),
    ),
    "auto_source_requests": (
        "org",
        "bool",
        "Automatically source approved requests",
        "Start sourcing when a request is approved. When off, the Buyer starts sourcing (unless Autopilot is on: it sources then).",
        "true",
        None,
        None,
        (),
    ),
    "store_check_submit": (
        "app",
        "bool",
        "Send confirmed shortfalls for approval",
        "Send shortfall requests into approval when the storekeeper confirms the check. When this is off, "
        "the request owner can submit the draft.",
        "false",
        None,
        None,
        (),
    ),
    "store_check_counts_open_orders": (
        "org",
        "bool",
        "Count acknowledged orders nobody bought for",
        "The store check counts what an acknowledged order still brings, when it arrives by the need-by, "
        "before buying more. When off, only orders bought for a line count.",
        "true",
        None,
        None,
        (),
    ),
    "moq_excess_policy": (
        "org",
        "choice",
        "Supplier minimum order above the need",
        "round_up: buy the supplier's minimum and record the extra; ask_buyer: buy the need and note the minimum "
        "for the buyer",
        "round_up",
        None,
        None,
        ("round_up", "ask_buyer"),
    ),
    material.AUTO_SUBMIT_STOCK_CHECK_REQUESTS: (
        "org",
        "bool",
        "Send new stock-check requests to a person for approval",
        "When Stores confirms a stock check, send each new purchase request to its approver. "
        "Stores can still choose to save a draft.",
        "false",
        None,
        None,
        (),
    ),
    "inventory_owner": (
        "org",
        "choice",
        "Who owns inventory",
        "The platform owns the shelf: what the store check sets aside is a hold. The ERP owns it: the same figure is "
        "advice, and each change is posted to the ERP (Q2).",
        "platform",
        None,
        None,
        ("platform", "erp"),
    ),
}
TOLERANCES: dict[str, tuple[str, str, int | Decimal | None, int | Decimal | None]] = {
    "price_pct": ("Invoice price above the order price (%)", "decimal", 0, 100),
    "price_abs": ("And by no more than this many rupees on the line", "decimal", 0, None),
    "qty_pct": ("Invoice quantity above what was received (%)", "decimal", 0, 100),
    "tax_line_abs": ("GST on an invoice line may differ from the order's by (rupees per tax head)", "decimal", 0, None),
    "receipt_over_pct": ("Goods received above the quantity ordered (%)", "decimal", 0, 100),
    "small_diff_abs": ("Small invoice difference accepted (rupees)", "decimal", 0, None),
    "supplier_change_pct": ("Supplier's quantity change noted by the agent (%)", "decimal", 0, 100),
    "supplier_price_pct": ("Automatic supplier price rise (%)", "decimal", 0, 100),
    "supplier_price_buyer_pct": ("Supplier price rise the buyer can approve (%)", "decimal", 0, 100),
    "supplier_date_days": ("Supplier delivery date slip (working days)", "int", 0, 365),
}

# decision type -> (label, what it does, how its level is stored)
_HELP = {
    "rfq.award": "Awards a quotation when there is a clear winner",
    "quote.read": "Turns a clean reading of a supplier's reply into a quote",
    "po.send": "Emails the order to the supplier",
    "po.issue": "Issues and sends a contract or safe-reorder order within the buyer's tier and the touchless limit, "
    "with no buyer",
    "invoice.read": "Enters a clean reading of a supplier's invoice without AP",
    "supplier.change": "Applies eligible delivery date changes and records quantity commitments; every price change waits for the buyer",
    "supplier.remind": "Reminds a supplier that has not acknowledged an order, or still owes part of a delivery",
    "planning.explain": "Writes a plain-words explanation of a material request's shortages from the engine's figures "
    "(Act within the limits turns it on; it never changes stock, requests or orders)",
}
DECISIONS: dict[str, tuple[str, str]] = {dt: (autonomy.LABELS[dt], help_) for dt, help_ in _HELP.items()}
LOCKED_LABELS = {
    dt: autonomy.LABELS[dt]
    for dt in (
        "rfq.send",
        "payment_run.approve",
        "supplier.set_status",
        "invoice.release_block",
        "invoice.read",
        "stock_check.confirm",
    )
}
LOCKED_NOTES = {
    "rfq.send": "D42: a buyer confirms every new RFQ before it goes out. Reminders on a confirmed RFQ run by themselves.",
    "invoice.read": "D54: AP confirms every invoice read from a document",
    "stock_check.confirm": "G12: a storekeeper confirms every stock check in Phase 1, and a discrepancy is always "
    "decided by people.",
}
LOCKED_NOTE = "Always decided by a person. It can never be set to act alone."
LEVELS = ("off", "propose", "auto")


def _422(message: str) -> HTTPException:
    return HTTPException(422, message)


def need_reason(reason: str | None) -> str:
    if not (reason or "").strip():
        raise _422("a reason is needed")
    return str(reason).strip()


def _log(db: Session, actor: Actor, area: str, key: str, old: Any, new: Any, reason: str) -> None:
    """The setup history and the audit log say the same thing: who changed what, from what, to what, and why."""
    record_history(db, actor, area, key, old, new, reason)
    audit.record(db, actor, f"setup.{area}", area, key, before=old, after=new, reason=reason)


def record_history(db: Session, actor: Actor, area: str, key: str, old: Any, new: Any, reason: str) -> None:
    """The setup history row (and its email to the director) alone, for a change whose service writes its own audit
    row."""
    setting_changes.history(db, actor, area, key, old, new, reason)


def _submit(db: Session, ctx: routing.TenantContext, kind: str, args: dict[str, Any], reason: str) -> dict[str, Any]:
    return setting_changes.submit(db, user_actor(ctx.user_id), kind, args, reason, tenant=ctx.slug)


def _args(body: BaseModel) -> dict[str, Any]:
    """A request body as the proposal keeps it: plain JSON, without the reason (kept beside it)."""
    return body.model_dump(mode="json", exclude={"reason"})


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


# ---- people and roles -------------------------------------------------------------------------


def _accounts(ids: list[int]) -> dict[int, dict[str, Any]]:
    """Email and whether the login works: these live in the control database, shared by all companies."""
    if not ids:
        return {}
    with Session(tenants.control_engine()) as s:
        rows = s.execute(text("select id, email, active from app_user where id = any(:i)"), {"i": ids})
        return {r[0]: {"email": r[1], "active": bool(r[2])} for r in rows}


@router.get("/people")
def list_people(db: Db, ctx: PeopleAdmin) -> dict[str, Any]:
    profiles = _rows(db, "select user_id, display_name, role from user_profile order by user_id")
    accounts = _accounts([p["user_id"] for p in profiles])
    roles = _rows(db, "select id, user_id, role, scope_location, scope_department from user_role order by id")
    actions_by_role: dict[str, set[str]] = {}
    for row in _rows(db, "select role, action from role_permission"):
        actions_by_role.setdefault(row["role"], set()).add(row["action"])
    limits = _rows(
        db, "select id, user_id, document, category_code, location_code, max_value from user_limit order by id"
    )
    org = {
        r["email"].lower(): r
        for r in _rows(
            db,
            "select o.code, o.name, o.designation, o.department_code, o.manager_code, m.name as manager_name, o.email "
            "from org_user o left join org_user m on m.code = o.manager_code where o.email is not null",
        )
    }
    cover_by_person: dict[str, Rows] = {}
    for cover in deputies.current(db):
        cover_by_person.setdefault(cover["from_user"], []).append(cover)
    people = []
    for p in profiles:
        acc = accounts.get(p["user_id"], {"email": None, "active": False})
        person = org.get((acc["email"] or "").lower())
        person_roles = [role for role in roles if role["user_id"] == p["user_id"]]
        actions = {action for role in person_roles for action in actions_by_role.get(role["role"], ())}
        people.append(
            {
                "user_id": p["user_id"],
                "name": p["display_name"],
                "email": acc["email"],
                "active": acc["active"],
                "approval_authority": sorted(action for action in actions if action.endswith(".approve")),
                "overlapping_payment_duties": "invoice.approve" in actions
                and bool(actions & {"payment.approve", "payment.record"}),
                "roles": [
                    {
                        "id": r["id"],
                        "role": r["role"],
                        "location": r["scope_location"],
                        "department": r["scope_department"],
                    }
                    for r in person_roles
                ],
                "limits": [
                    {
                        "id": x["id"],
                        "document": x["document"],
                        "category": x["category_code"],
                        "location": x["location_code"],
                        "max_value": str(x["max_value"]),
                    }
                    for x in limits
                    if x["user_id"] == p["user_id"]
                ],
                "person": {
                    k: person[k]
                    for k in ("code", "name", "designation", "department_code", "manager_code", "manager_name")
                }
                if person
                else None,
                "deputies": cover_by_person.get(person["code"], []) if person else [],
            }
        )
    return {
        "people": people,
        "roles": list(users.ROLES),
        "org": _rows(
            db,
            "select code, name, designation, department_code from org_user where coalesce(active, true) order by code",
        ),
        "departments": _rows(db, "select code, name, head_user from department order by code"),
        "locations": _rows(db, "select code, name from location order by name"),
        "categories": _rows(db, "select code, name from item_category order by name"),
        "documents": ["request", "po", "invoice", "payment_run"],
    }


class NewPerson(BaseModel):
    email: str
    password: str
    display_name: str
    role: str = "Requester"
    reason: str = "New starter"


ADMIN_NEEDS_A_SECOND = "add the person with another role, then give them the Admin role"


@router.post("/people", status_code=201)
def add_person(body: NewPerson, db: Db, ctx: PeopleAdmin) -> dict[str, int]:
    reason = need_reason(body.reason)
    if body.role == "Admin":
        raise HTTPException(403, ADMIN_NEEDS_A_SECOND)
    try:
        uid = users.create_user(
            ctx.slug, body.email, body.password, body.display_name, body.role, actor=user_actor(ctx.user_id)
        )
    except ValueError as exc:
        raise _422(str(exc)) from None
    change_id = setting_changes.record_applied(
        db,
        user_actor(ctx.user_id),
        tenant=ctx.slug,
        area="person",
        key=str(uid),
        old=None,
        new={"email": body.email.strip().lower(), "role": body.role},
        reason=reason,
    )
    db.commit()
    setting_changes.outbox_send(db, ctx.slug, [change_id])
    return {"user_id": uid}


class ActiveBody(BaseModel):
    active: bool
    reason: str | None = None


@router.post("/people/{user_id}/active")
def set_active(user_id: int, body: ActiveBody, db: Db, ctx: PeopleAdmin) -> dict[str, Any]:
    reason = need_reason(body.reason)
    if user_id == ctx.user_id and not body.active:
        raise HTTPException(409, "you cannot deactivate yourself")
    return _submit(db, ctx, "person_active", {"user_id": user_id, **_args(body)}, reason)


@setting_changes.handler("person_active", "admin.users")
def _person_active(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    """The login itself lives in the control database: it is written only when the change applies."""
    body, user_id = ActiveBody.model_validate(args), int(args["user_id"])
    was = _accounts([user_id]).get(user_id)
    if was is None or db.execute(text("select 1 from user_profile where user_id = :i"), {"i": user_id}).first() is None:
        raise HTTPException(404, "no such person")
    if was["active"] == body.active:
        raise HTTPException(409, f"they are already {'active' if body.active else 'inactive'}")
    before, after = {"active": was["active"]}, {"active": body.active}
    change = Change("person", str(user_id), before, after, {"user_id": user_id, "active": body.active}, person=user_id)
    if apply:
        with Session(tenants.control_engine()) as s:
            s.execute(text("update app_user set active = :a where id = :i"), {"a": body.active, "i": user_id})
            s.commit()
        # the person behind the login follows it, so the approval rules stop (or start again) naming them
        person = db.execute(
            text(
                "update org_user set active = :a where lower(email) = :e and active is distinct from :a returning code"
            ),
            {"a": body.active, "e": str(was["email"]).strip().lower()},
        ).scalar()
        if person:
            after = {**after, "person": person}
        _log(db, actor, "person", str(user_id), before, after, reason)
        db.commit()
    return change


class RoleGrant(BaseModel):
    role: str
    location: str | None = None
    department: str | None = None
    reason: str | None = None


def _not_yourself(user_id: int, ctx: routing.TenantContext, what: str) -> None:
    """Nobody widens their own powers: another administrator does it (DF-15)."""
    if user_id == ctx.user_id:
        raise HTTPException(403, f"you cannot {what}; another administrator has to")


@router.post("/people/{user_id}/roles")
def give_role(user_id: int, body: RoleGrant, db: Db, ctx: PeopleAdmin) -> dict[str, Any]:
    reason = need_reason(body.reason)
    _not_yourself(user_id, ctx, "give yourself a role")
    return _submit(db, ctx, "role_grant", {"user_id": user_id, **_args(body)}, reason)


@setting_changes.handler("role_grant", "admin.users")
def _role_grant(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    body, user_id = RoleGrant.model_validate(args), int(args["user_id"])
    if body.role not in users.ROLES:
        raise _422(f"role must be one of {', '.join(users.ROLES)}")
    if db.execute(text("select 1 from user_profile where user_id = :i"), {"i": user_id}).first() is None:
        raise HTTPException(404, "no such person")
    same = db.execute(
        text(
            "select 1 from user_role where user_id = :i and role = :r and scope_location is not distinct from :l "
            "and scope_department is not distinct from :d"
        ),
        {"i": user_id, "r": body.role, "l": body.location, "d": body.department},
    ).first()
    if same:
        raise HTTPException(409, "they already have this role")
    new = {"role": body.role, "location": body.location, "department": body.department}
    change = Change("role_grant", str(user_id), None, new, {"status": "granted"}, person=user_id)
    if apply:
        db.execute(
            text("insert into user_role (user_id, role, scope_location, scope_department) values (:i, :r, :l, :d)"),
            {"i": user_id, "r": body.role, "l": body.location, "d": body.department},
        )
        _log(db, actor, "role_grant", str(user_id), None, new, reason)
        db.commit()
    return change


@router.delete("/people/{user_id}/roles/{row_id}")
def take_role(user_id: int, row_id: int, db: Db, ctx: PeopleAdmin, reason: str = "") -> dict[str, Any]:
    reason = need_reason(reason)
    return _submit(db, ctx, "role_revoke", {"user_id": user_id, "row_id": row_id}, reason)


@setting_changes.handler("role_revoke", "admin.users")
def _role_revoke(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    user_id, row_id = int(args["user_id"]), int(args["row_id"])
    row = db.execute(
        text("select role from user_role where id = :r and user_id = :u"), {"r": row_id, "u": user_id}
    ).first()
    if row is None:
        raise HTTPException(404, "no such role")
    if row[0] == "Admin":
        others = db.execute(
            text("select count(distinct user_id) from user_role where role = 'Admin' and id <> :r"), {"r": row_id}
        ).scalar_one()
        if str(user_id) == actor.id or others == 0:
            raise HTTPException(409, "the last administrator, or you yourself, cannot lose the Admin role")
    change = Change("role_revoke", str(user_id), {"role": row[0]}, None, {"status": "removed"})
    if apply:
        db.execute(text("delete from user_role where id = :r"), {"r": row_id})
        _log(db, actor, "role_revoke", str(user_id), {"role": row[0]}, None, reason)
        db.commit()
    return change


class LimitBody(BaseModel):
    document: str
    max_value: Money
    category: str | None = None
    location: str | None = None
    reason: str | None = None


@router.put("/people/{user_id}/limits")
def put_limit(user_id: int, body: LimitBody, db: Db, ctx: PeopleAdmin) -> dict[str, Any]:
    reason = need_reason(body.reason)
    _not_yourself(user_id, ctx, "set your own approval limit")
    return _submit(db, ctx, "limit_set", {"user_id": user_id, **_args(body)}, reason)


@setting_changes.handler("limit_set", "admin.users")
def _limit_set(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    body, user_id = LimitBody.model_validate(args), int(args["user_id"])
    if body.document not in ("request", "po", "invoice", "payment_run"):
        raise _422("the document must be a request, a purchase order, an invoice or a payment run")
    if body.max_value < 0:
        raise _422("a limit cannot be negative")
    if db.execute(text("select 1 from user_profile where user_id = :i"), {"i": user_id}).first() is None:
        raise HTTPException(404, "no such person")
    where = "user_id = :u and document = :d and category_code is not distinct from :c and location_code is not distinct from :l"
    params = {"u": user_id, "d": body.document, "c": body.category, "l": body.location}
    old = db.execute(text(f"select max_value from user_limit where {where}"), params).scalar()  # noqa: S608 - fixed text
    key, before, after = f"{user_id}:{body.document}", {"max_value": old}, {"max_value": body.max_value}
    change = Change("limit", key, before, after, {"status": "set"}, person=user_id)
    if apply:
        db.execute(text(f"delete from user_limit where {where}"), params)  # noqa: S608
        db.execute(
            text(
                "insert into user_limit (user_id, document, category_code, location_code, max_value) "
                "values (:u, :d, :c, :l, :m)"
            ),
            {**params, "m": body.max_value},
        )
        _log(db, actor, "limit", key, before, after, reason)
        db.commit()
    return change


@router.delete("/people/{user_id}/limits/{limit_id}")
def drop_limit(user_id: int, limit_id: int, db: Db, ctx: PeopleAdmin, reason: str = "") -> dict[str, Any]:
    reason = need_reason(reason)
    return _submit(db, ctx, "limit_drop", {"user_id": user_id, "limit_id": limit_id}, reason)


@setting_changes.handler("limit_drop", "admin.users")
def _limit_drop(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    user_id, limit_id = int(args["user_id"]), int(args["limit_id"])
    row = db.execute(
        text("select document, max_value from user_limit where id = :i and user_id = :u"), {"i": limit_id, "u": user_id}
    ).first()
    if row is None:
        raise HTTPException(404, "no such limit")
    change = Change("limit", f"{user_id}:{row[0]}", {"max_value": row[1]}, None, {"status": "removed"})
    if apply:
        db.execute(text("delete from user_limit where id = :i"), {"i": limit_id})
        _log(db, actor, "limit", change.key, change.old, None, reason)
        db.commit()
    return change


class ManagerBody(BaseModel):
    manager_code: str | None = None
    reason: str | None = None


@router.put("/people/{user_id}/manager")
def put_manager(user_id: int, body: ManagerBody, db: Db, ctx: PeopleAdmin) -> dict[str, Any]:
    reason = need_reason(body.reason)
    return _submit(db, ctx, "manager", {"user_id": user_id, **_args(body)}, reason)


@setting_changes.handler("manager", "admin.users")
def _manager(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    body, user_id = ManagerBody.model_validate(args), int(args["user_id"])
    email = (_accounts([user_id]).get(user_id) or {}).get("email")
    me = db.execute(
        text("select code, manager_code from org_user where lower(email) = :e"), {"e": (email or "").lower()}
    ).first()
    if me is None:
        raise HTTPException(409, "this login is not linked to a person in the organisation (the addresses must match)")
    if body.manager_code:
        if db.execute(text("select 1 from org_user where code = :c"), {"c": body.manager_code}).first() is None:
            raise _422(f"there is no person {body.manager_code}")
        seen: set[str] = {me[0]}
        nxt: str | None = body.manager_code
        while nxt:  # nobody may end up their own boss
            if nxt in seen:
                raise _422("that would make a person their own manager")
            seen.add(nxt)
            up = db.execute(text("select manager_code from org_user where code = :c"), {"c": nxt}).scalar()
            nxt = str(up) if up else None
    if me[1] == body.manager_code:
        raise HTTPException(409, "that is already their manager")
    before, after = {"manager_code": me[1]}, {"manager_code": body.manager_code}
    change = Change("manager", me[0], before, after, {"person": me[0], **after}, person=user_id)
    if apply:
        db.execute(text("update org_user set manager_code = :m where code = :c"), {"m": body.manager_code, "c": me[0]})
        _log(db, actor, "manager", me[0], before, after, reason)
        db.commit()
    return change


class DeputyBody(BaseModel):
    deputy: str
    start: date
    end: date
    covers: list[str] | None = None
    reason: str | None = None


def _deputy_subject(db: Session, user_id: int) -> None:
    if db.execute(text("select 1 from user_profile where user_id = :i"), {"i": user_id}).first() is None:
        raise HTTPException(404, "no such person")


@router.post("/people/{user_id}/deputies", status_code=201)
def add_person_deputy(user_id: int, body: DeputyBody, db: Db, ctx: PeopleAdmin) -> dict[str, int]:
    reason = need_reason(body.reason)
    _deputy_subject(db, user_id)
    _not_yourself(user_id, ctx, "set your own deputy here")
    try:
        new_id = deputies.name_deputy(
            db,
            ctx.slug,
            user_id,
            body.deputy,
            body.start,
            body.end,
            reason,
            covers=body.covers,
            actor=user_actor(ctx.user_id),
        )
    except deputies.DeputyError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"id": new_id}


@router.delete("/people/{user_id}/deputies/{delegation_id}")
def remove_person_deputy(
    user_id: int, delegation_id: int, db: Db, ctx: PeopleAdmin, reason: str = ""
) -> dict[str, str]:
    reason = need_reason(reason)
    _deputy_subject(db, user_id)
    try:
        deputies.remove(db, user_id, delegation_id, actor=user_actor(ctx.user_id), tenant=ctx.slug, reason=reason)
    except deputies.DeputyError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"status": "removed"}


# ---- what each role may do --------------------------------------------------------------------


@router.get("/roles")
def list_roles(db: Db, ctx: PeopleAdmin) -> dict[str, Any]:
    granted: dict[str, list[str]] = {r: [] for r in users.ROLES}
    for role, action in db.execute(text("select role, action from role_permission order by role, action")):
        granted.setdefault(role, []).append(action)
    known = {**PERMISSIONS, **{a: a for actions in granted.values() for a in actions if a not in PERMISSIONS}}
    return {
        "roles": [{"role": r, "permissions": granted.get(r, [])} for r in users.ROLES],
        "permissions": [
            {"action": a, "label": label, "admin_only": a in ADMIN_ONLY} for a, label in sorted(known.items())
        ],
    }


@router.get("/duty-rules")
def duty_rules_in_force(db: Db, ctx: PeopleAdmin) -> dict[str, Any]:
    """Which duties each job holds and what the rule in force says of each pair of them (for the Change jobs panel)."""
    return duty_rules.listing(db, business_today())


class RolePermissions(BaseModel):
    permissions: list[str]
    reason: str | None = None


@router.put("/roles/{role}")
def put_role(role: str, body: RolePermissions, db: Db, ctx: PeopleAdmin) -> dict[str, Any]:
    reason = need_reason(body.reason)
    return _submit(db, ctx, "role_permission", {"role": role, **_args(body)}, reason)


@setting_changes.handler("role_permission", "admin.users")
def _role_permission(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    body, role = RolePermissions.model_validate(args), str(args["role"])
    if role not in users.ROLES:
        raise HTTPException(404, "no such role")
    wanted = set(body.permissions)
    unknown = sorted(wanted - set(PERMISSIONS))
    if unknown:
        raise _422(f"unknown {'permission' if len(unknown) == 1 else 'permissions'}: {', '.join(unknown)}")
    if role == "Admin":
        if not ADMIN_REQUIRED <= wanted:
            raise _422(f"Admin must keep {', '.join(sorted(ADMIN_REQUIRED))}, or nobody could run the setup")
        business = sorted(
            a
            for a in wanted
            if not a.startswith(("admin.", "audit.")) and not a.endswith(".view") and a != "receipt.reconcile"
        )  # seeing is allowed
        if business:
            raise _422(f"Admin is a setup role and cannot take part in the purchase flow: {', '.join(business)}")
    elif wanted & ADMIN_ONLY:
        raise _422("the setup permissions belong to the Admin role only")
    old = {r[0] for r in db.execute(text("select action from role_permission where role = :r"), {"r": role})}
    result = {"role": role, "added": sorted(wanted - old), "removed": sorted(old - wanted)}
    change = Change("role_permission", role, sorted(old), sorted(wanted), result)
    if apply:
        db.execute(text("delete from role_permission where role = :r"), {"r": role})
        for action in sorted(wanted):
            db.execute(text("insert into role_permission (role, action) values (:r, :a)"), {"r": role, "a": action})
        _log(db, actor, "role_permission", role, sorted(old), sorted(wanted), reason)
        db.commit()
    return change


# ---- who approves: the people behind the roles in an approval chain ------------------------------


@router.get("/approvers")
def list_approvers(db: Db, ctx: RulesAdmin) -> dict[str, Any]:
    roles = _rows(db, "select role, source, value from approver_role order by role")
    people = _rows(
        db, "select code, name, designation, department_code from org_user where coalesce(active, true) order by code"
    )
    heads = {d["code"]: d["head_user"] for d in _rows(db, "select code, head_user from department")}
    by_code = {p["code"]: p for p in people}
    used = {
        role
        for (chain,) in db.execute(
            text("select approver_chain from approval_rule where effective_to is null or effective_to >= current_date")
        )
        for role in chain_roles(str(chain))[1]
    }
    out = []
    for r in roles:
        if r["source"] == "requester_manager":
            who = "The requester's own manager"
        elif r["source"] == "department_head":
            who = "The head of the request's department"
        elif r["source"] == "location_head":
            who = "The head of the request's delivery location"
        elif r["source"] == "department_head_of":
            head = by_code.get(heads.get(r["value"]) or "")
            who = f"The head of {r['value']}: {head['name'] if head else 'nobody set'}"
        else:
            named = [p["name"] for p in people if p["designation"] == r["value"]]
            who = f"Whoever is {r['value']}: {', '.join(named) or 'nobody'}"
        out.append({**r, "resolves_to": who, "in_use": r["role"] in used})
    return {
        "roles": out,
        "sources": list(APPROVER_SOURCES),
        "departments": _rows(db, "select code, name, head_user from department order by code"),
        "designations": sorted({p["designation"] for p in people if p["designation"]}),
        "people": people,
    }


class ApproverBody(BaseModel):
    source: str
    value: str | None = None
    reason: str | None = None


@router.put("/approvers/{role}")
def put_approver(role: str, body: ApproverBody, db: Db, ctx: RulesAdmin) -> dict[str, Any]:
    reason = need_reason(body.reason)
    return _submit(db, ctx, "approver_role", {"role": role, **_args(body)}, reason)


@setting_changes.handler("approver_role", "admin.rules")
def _approver_role(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    body, role = ApproverBody.model_validate(args), str(args["role"])
    if not role.replace("_", "").isalnum() or role != role.lower() or role == "auto":
        raise _422("a role name is lower case letters, digits and underscores, and cannot be 'auto'")
    if body.source not in APPROVER_SOURCES:
        raise _422("choose who stands behind the role from the list")
    value = (body.value or "").strip() or None
    if body.source in ("requester_manager", "department_head", "location_head"):
        value = None
    elif not value:
        raise _422("this kind of role needs a value (a department code, or a designation)")
    elif (
        body.source == "department_head_of"
        and db.execute(text("select 1 from department where code = :c"), {"c": value}).first() is None
    ):
        raise _422(f"there is no department {value}")
    elif (
        body.source == "designation"
        and db.execute(
            text("select 1 from org_user where designation = :d and coalesce(active, true)"), {"d": value}
        ).first()
        is None
    ):
        raise _422(f"nobody holds the designation '{value}'")
    old = db.execute(text("select source, value from approver_role where role = :r"), {"r": role}).first()
    before = {"source": old[0], "value": old[1]} if old else None
    after = {"source": body.source, "value": value}
    change = Change("approver_role", role, before, after, {"role": role, **after})
    if apply:
        db.execute(
            text(
                "insert into approver_role (role, source, value) values (:r, :s, :v) "
                "on conflict (role) do update set source = :s, value = :v"
            ),
            {"r": role, "s": body.source, "v": value},
        )
        _log(db, actor, "approver_role", role, before, after, reason)
        db.commit()
    return change


@router.delete("/approvers/{role}")
def drop_approver(role: str, db: Db, ctx: RulesAdmin, reason: str = "") -> dict[str, Any]:
    reason = need_reason(reason)
    return _submit(db, ctx, "approver_role_drop", {"role": role}, reason)


@setting_changes.handler("approver_role_drop", "admin.rules")
def _approver_role_drop(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    role = str(args["role"])
    old = db.execute(text("select source, value from approver_role where role = :r"), {"r": role}).first()
    if old is None:
        raise HTTPException(404, "no such role")
    for (chain,) in db.execute(
        text("select approver_chain from approval_rule where effective_to is null or effective_to >= current_date")
    ):
        if role in chain_roles(str(chain))[1]:
            raise HTTPException(409, "an approval chain still uses this role")
    change = Change("approver_role", role, {"source": old[0], "value": old[1]}, None, {"status": "removed"})
    if apply:
        db.execute(text("delete from approver_role where role = :r"), {"r": role})
        _log(db, actor, "approver_role", role, change.old, None, reason)
        db.commit()
    return change


class HeadBody(BaseModel):
    person_code: str
    reason: str | None = None


@router.put("/departments/{code}/head")
def put_head(code: str, body: HeadBody, db: Db, ctx: RulesAdmin) -> dict[str, Any]:
    reason = need_reason(reason=body.reason)
    return _submit(db, ctx, "department_head", {"code": code, **_args(body)}, reason)


@router.put("/locations/{code}/head")
def put_location_head(code: str, body: HeadBody, db: Db, ctx: RulesAdmin) -> dict[str, Any]:
    reason = need_reason(reason=body.reason)
    return _submit(db, ctx, "location_head", {"code": code, **_args(body)}, reason)


@router.put("/cost-centres/{code}/owner")
def put_cost_centre_owner(code: str, body: HeadBody, db: Db, ctx: RulesAdmin) -> dict[str, Any]:
    reason = need_reason(reason=body.reason)
    return _submit(db, ctx, "cost_centre_owner", {"code": code, **_args(body)}, reason)


@setting_changes.handler("department_head", "admin.rules")
def _department_head(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    return _change_head(db, actor, args, reason, apply, "department_head")


@setting_changes.handler("location_head", "admin.rules")
def _location_head(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    return _change_head(db, actor, args, reason, apply, "location_head")


@setting_changes.handler("cost_centre_owner", "admin.rules")
def _cost_centre_owner(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    return _change_head(db, actor, args, reason, apply, "cost_centre_owner")


HEAD_FIELDS = {
    "department_head": ("department", "head_user", "head"),
    "location_head": ("location", "head_user", "head"),
    "cost_centre_owner": ("cost_centre", "owner_user", "owner"),
}


def _change_head(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool, area: str) -> Change:
    body, code = HeadBody.model_validate(args), str(args["code"])
    table, column, role = HEAD_FIELDS[area]
    old = db.execute(text(f"select {column} from {table} where code = :c"), {"c": code}).first()  # noqa: S608
    if old is None:
        raise HTTPException(404, f"no such {table.replace('_', ' ')}")
    if (
        db.execute(
            text("select 1 from org_user where code = :c and coalesce(active, true)"), {"c": body.person_code}
        ).first()
        is None
    ):
        raise _422(f"there is no active person {body.person_code}")
    before, after = {column: old[0]}, {column: body.person_code}
    change = Change(area, code, before, after, {table: code, role: body.person_code})
    if apply:
        db.execute(
            text(f"update {table} set {column} = :p where code = :c"),  # noqa: S608
            {"p": body.person_code, "c": code},
        )
        _log(db, actor, area, code, before, after, reason)
        db.commit()
    return change


# ---- approval chains: the rule table that says who approves what, by value --------------------

CENT = D("0.01")


def _chain(db: Session, chain: str) -> str:
    """The chain as stored: 'auto', 'buyer' (the buyer's tier), roles joined by '>', or '+' and roles for a row that
    adds approvers."""
    adds, roles = chain_roles(chain)
    parts = list(roles)
    if not parts:
        if adds or chain.strip() not in ("auto", "buyer", AMEND):
            raise _422("a chain needs at least one step, or 'auto'")
        return chain.strip()
    known = {r[0] for r in db.execute(text("select role from approver_role"))}
    missing = [p for p in parts if p not in known]
    if missing:
        raise _422(f"these roles are not defined under Approvers: {', '.join(missing)}")
    if len(set(parts)) != len(parts):
        raise _422("a role appears twice in the chain")
    return ("+" if adds else "") + ">".join(parts)


def coverage_problems(db: Session, document: str, on: date) -> list[str]:
    """For each scope of a document, the value bands in force on a date must follow one another with no gap and no overlap.
    Rows that add an approver ('+role') cover only the band they name, so they are not part of this check."""
    rows = _rows(
        db,
        "select rule_code, min_value, max_value, category_code, department_code, coalesce(location_code, 'ANY') as "
        "location_code, spend_type from approval_rule where document = :d and effective_from <= :o "
        "and (effective_to is null or effective_to >= :o) and approver_chain not like '+%' order by min_value",
        d=document,
        o=on,
    )
    scopes: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for r in rows:
        scopes.setdefault((r["category_code"], r["department_code"], r["location_code"], r["spend_type"]), []).append(r)
    problems = []
    for scope, bands in scopes.items():
        label = "/".join(scope)
        if bands[0]["min_value"] > CENT:
            problems.append(f"{document} {label}: nothing covers values below {bands[0]['min_value']}")
        for a, b in zip(bands, bands[1:], strict=False):
            if b["min_value"] <= a["max_value"]:
                problems.append(f"{document} {label}: {a['rule_code']} and {b['rule_code']} overlap")
            elif b["min_value"] > a["max_value"] + CENT:
                problems.append(
                    f"{document} {label}: nothing covers {a['max_value'] + CENT} to {b['min_value'] - CENT}"
                )
    return problems


def _rule_json(r: dict[str, Any], today: date) -> dict[str, Any]:
    return {
        "id": r["id"],
        "rule_code": r["rule_code"],
        "document": r["document"],
        "min_value": str(r["min_value"]),
        "max_value": str(r["max_value"]),
        "band": approval_rules.band_words(r["min_value"], r["max_value"]),
        "category": r["category_code"],
        "department": r["department_code"],
        "location": r.get("location_code") or "ANY",
        "spend_type": r["spend_type"],
        "adds": chain_roles(str(r["approver_chain"]))[0],
        "chain": list(chain_roles(str(r["approver_chain"]))[1]) or [str(r["approver_chain"]).strip()],
        "version": r["version"],
        "max_pct": str(r["max_pct"]) if r.get("max_pct") is not None else None,
        "effective_from": _iso(r["effective_from"]),
        "effective_to": _iso(r["effective_to"]),
        "in_force": r["effective_from"] <= today and (r["effective_to"] is None or r["effective_to"] >= today),
    }


@router.get("/approval-rules")
def list_approval_rules(db: Db, ctx: RulesAdmin) -> dict[str, Any]:
    today = business_today()
    rules = _rows(db, "select * from approval_rule order by document, rule_code, version")
    documents = sorted({r["document"] for r in rules})
    try:
        priority = approval_rules.precedence(db)
        precedence_problem = []
    except approval_rules.ApprovalRuleError as exc:
        priority = ()
        precedence_problem = [str(exc)]
    return {
        "rules": [_rule_json(r, today) for r in rules],
        "problems": [*precedence_problem, *(p for d in documents for p in coverage_problems(db, d, today))],
        "roles": [r[0] for r in db.execute(text("select role from approver_role order by role"))],
        "documents": documents,
        "precedence": priority,
        "categories": _rows(db, "select code, name from item_category order by name, code"),
        "locations": _rows(db, "select code, name from location order by name, code"),
    }


@router.get("/approval-rules/preview")
def preview_approval_rule(
    db: Db,
    ctx: RulesAdmin,
    document: str,
    value: Annotated[Decimal, Query(ge=0, decimal_places=2)],
    category: str | None = None,
    department: str | None = None,
    location: str | None = None,
    requester: str | None = None,
    spend_type: str = "ANY",
) -> dict[str, Any]:
    """Resolve a hypothetical document against this company's current approval matrix."""
    today = business_today()
    for code, statement, noun in (
        (category, "select 1 from item_category where code = :code", "category"),
        (department, "select 1 from department where code = :code", "department"),
        (location, "select 1 from location where code = :code", "location"),
    ):
        if code and code != "ANY" and db.execute(text(statement), {"code": code}).first() is None:
            raise _422(f"choose a {noun} from this company")
    people: dict[str, str] = dict(
        db.execute(text("select code, name from org_user where coalesce(active, true)")).tuples().all()
    )
    if requester and requester not in people:
        raise _422("choose a requester from this company")
    try:
        rule = approval_rules.find_rule(
            db,
            document,
            value,
            today,
            category=category,
            department=department,
            location=location,
            spend_type=spend_type,
        )
        steps = approval_rules.resolve_chain(
            db, rule.roles, requester=requester, department=department, on_date=today, location=location,
            sources=rule.sources, eligible=people.__contains__,
        )  # fmt: skip
    except approval_rules.ApprovalRuleError as exc:
        raise _422(str(exc)) from None
    return {
        "version": rule.version,
        "automatic": rule.is_automatic,
        **({"max_pct": str(rule.max_pct)} if rule.max_pct is not None else {}),
        "steps": [
            {"role": step.role, "approver": people.get(step.approver), "deputy": people.get(step.delegate or "")}
            for step in steps
        ],
    }


class PrecedenceBody(BaseModel):
    order: list[str]
    reason: str | None = None


@router.put("/approval-rules/precedence")
def put_approval_precedence(body: PrecedenceBody, db: Db, ctx: RulesAdmin) -> dict[str, Any]:
    return _submit(db, ctx, "approval_precedence", _args(body), need_reason(body.reason))


@setting_changes.handler("approval_precedence", "admin.rules")
def _approval_precedence(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    body = PrecedenceBody.model_validate(args)
    if sorted(body.order) != sorted(approval_rules.DIMENSIONS):
        raise _422("Choose category, department, location and spend type once each.")
    key = "approval_precedence"
    old = _stored(db, "org", key) or _stored(db, "app", key) or approval_rules.DEFAULT_PRECEDENCE
    return _write_policy(db, actor, key, "org", ">".join(body.order), old, reason, apply)


class RuleVersion(BaseModel):
    rule_code: str | None = None
    document: str
    min_value: Decimal
    max_value: Decimal
    category_code: str = "ANY"
    department_code: str = "ANY"
    location_code: str = "ANY"
    spend_type: str = "ANY"
    approver_chain: str
    effective_from: date
    reason: str | None = None
    # The band may also cap the change as a percentage of the order value.
    max_pct: Decimal | None = None


@router.post("/approval-rules")
def new_rule_version(body: RuleVersion, db: Db, ctx: RulesAdmin) -> dict[str, Any]:
    """A change to who approves is a new version from a date. Past decisions keep the version they used."""
    reason = need_reason(body.reason)
    db.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"approval_rules:{body.document}"})
    return _submit(db, ctx, "approval_rule", _args(body), reason)


@setting_changes.handler("approval_rule", "admin.rules")
def _approval_rule(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    """Written to see that the table stays whole; a check alone runs in a savepoint that is undone (`setting_changes`)."""
    body = RuleVersion.model_validate(args)
    today = business_today()
    if body.effective_from < today:
        raise _422("a new version starts today or later: decisions already made keep the version they were made under")
    if body.min_value < 0 or body.max_value < body.min_value:
        raise _422("the band must run from zero or more up to a value that is not smaller")
    chain = _chain(db, body.approver_chain)
    if chain == "buyer" and not buyer_band(body.document, body.min_value):
        raise _422(BUYER_BAND_ERROR)
    if chain == AMEND and body.document != "price_variance":
        raise _422("'amend' (not accepted on the invoice) is a price variance band only")
    if body.max_pct is not None:
        if body.document not in ("price_variance", "po_amendment"):
            raise _422("A percentage cap is for a price variance or order amendment band.")
        if not 0 < body.max_pct <= 100 or body.max_pct != body.max_pct.quantize(D("0.0001")):
            raise _422("Enter a percentage above 0 and at most 100, with up to four decimal places.")
    max_pct = body.max_pct
    code = body.rule_code
    old: dict[str, Any] | None = None
    if code:
        latest = db.execute(
            text(
                "select version, document, effective_from from approval_rule where rule_code = :c order by version desc limit 1"
            ),
            {"c": code},
        ).first()
        if latest is None:
            raise HTTPException(404, f"there is no rule {code}")
        if body.document != latest.document:
            raise _422("a new version keeps the original document type")
        if body.effective_from < latest.effective_from:
            raise _422(f"a new version cannot start before {latest.effective_from:%d %b %Y}")
        version = int(latest.version) + 1
        old_row = (
            db.execute(
                text(
                    "select * from approval_rule where rule_code = :c and effective_from <= :f "
                    "and (effective_to is null or effective_to >= :f) order by version desc limit 1"
                ),
                {"c": code, "f": body.effective_from},
            )
            .mappings()
            .first()
        )
        if old_row is not None:
            old = _rule_json(dict(old_row), today)
            if max_pct is None and (body.document != "po_amendment" or chain == "auto"):
                max_pct = old_row["max_pct"]
            db.execute(
                text("update approval_rule set effective_to = :t where id = :i"),
                {"t": body.effective_from - timedelta(days=1), "i": old_row["id"]},
            )
    else:
        prefix = {
            "request": "PR",
            "po": "PO",
            "po_amendment": "POA",
            "price_variance": "VAR",
            "payment_run": "PYR",
            "supplier_activation": "SUP",
        }.get(body.document, body.document[:3].upper())
        taken = [
            r[0]
            for r in db.execute(
                text("select rule_code from approval_rule where rule_code like :p"), {"p": f"{prefix}-%"}
            )
        ]
        number = max((int(c.split("-")[1]) for c in taken if c.split("-")[1].isdigit()), default=0) + 1
        code, version = f"{prefix}-{number:02d}", 1
    if body.document == "po_amendment" and chain == "auto" and max_pct is None:
        raise _422("Enter a percentage cap for an automatic order amendment.")
    new_id = db.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, spend_type, "
            "location_code, approver_chain, version, effective_from, max_pct) values (:c, :d, :lo, :hi, :cat, :dep, :sp, "
            ":loc, :ch, :v, :f, :pct) returning id"
        ),
        {
            "c": code, "d": body.document, "lo": body.min_value, "hi": body.max_value, "cat": body.category_code,
            "dep": body.department_code, "sp": body.spend_type, "loc": body.location_code or "ANY", "ch": chain, "v": version,
            "f": body.effective_from, "pct": max_pct,
        },
    ).scalar_one()  # fmt: skip
    problems = coverage_problems(db, body.document, body.effective_from)
    if problems:
        raise _422("that would leave the rule table with a gap or an overlap: " + "; ".join(problems))
    new = _rule_json(_rows(db, "select * from approval_rule where id = :i", i=new_id)[0], today)
    change = Change("approval_rule", f"{code}:v{version}", old, new, {"rule_code": code, "version": version})
    if not apply:
        return change
    _log(db, actor, "approval_rule", change.key, old, new, reason)
    db.commit()
    return change


# ---- policies and tolerances ------------------------------------------------------------------


# what a text setting must be: the quotation request email by default, the order's terms by their own check
TEXT_CHECKS: dict[str, Callable[[str], list[str]]] = {"po_terms_template": document.terms_problems}


def _validate(
    kind: str,
    value: str,
    low: int | Decimal | None,
    high: int | Decimal | None,
    choices: tuple[str, ...],
    label: str,
    text_check: Callable[[str], list[str]] = templates.problems,
) -> str:
    value = str(value).strip()
    if kind == "bool":
        if value not in ("true", "false"):
            raise _422(f"{label}: must be true or false")
    elif kind == "choice":
        if value not in choices:
            raise _422(f"{label}: must be one of {', '.join(choices)}")
    elif kind == "text":
        value = value.replace("\r\n", "\n").strip("\n") + "\n" if value.strip() else ""
        if value and (bad := text_check(value)):
            raise _422(f"{label}: " + "; ".join(bad))
    elif kind in ("list", "domain_list"):
        words = [w.strip().lower() for w in value.split(",") if w.strip()]
        if kind == "domain_list":
            if not words or not all("." in w and len(w) <= 253 and HOST.fullmatch(w) for w in words):
                raise _422(f"{label}: enter comma-separated domains such as mail.example")
        elif not words or not all(LIST_WORD.fullmatch(w) for w in words):
            raise _422(f"{label}: a comma-separated list of words like cancelled_cheque, bank_letter")
        value = ",".join(dict.fromkeys(words))
    elif kind == "host":
        value = value.lower()
        if value and not HOST.fullmatch(value):
            raise _422(f"{label}: must be a server name like mx.yourcompany.example, or empty")
    elif kind == "email":
        value = value.lower()
        if value and (len(value) > 254 or not EMAIL.fullmatch(value)):
            raise _422(f"{label}: must be an email address like requests@yourcompany.example, or empty")
    else:
        try:
            number = D(value)
        except InvalidOperation:
            raise _422(f"{label}: must be a number") from None
        if not number.is_finite():
            raise _422(f"{label}: must be a number")
        if kind == "int" and number != number.to_integral_value():
            raise _422(f"{label}: must be a whole number")
        if low is not None and number < D(str(low)):
            raise _422(f"{label}: cannot be below {low:g}")
        if high is not None and number > D(str(high)):
            raise _422(f"{label}: cannot be above {high:g}")
        value = str(int(number)) if kind == "int" else format(number.normalize(), "f")
    return value


LIST_WORD = re.compile(r"[a-z][a-z0-9_]{0,39}")
EMAIL = re.compile(r"[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+")
HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")
MAILBOXES = (
    "request_mailbox",
    "invoice_receipt_mailbox",
)  # two mailboxes cannot be one address: the mail would go to both


def _stored(db: Session, store: str, key: str) -> str | None:
    if store == "app" and key == "receiving_buffer_days":
        legacy = _stored(db, "org", key)
        if legacy:
            return legacy
    table = "org_setting" if store == "org" else "app_setting"
    value = db.execute(text(f"select value from {table} where key = :k"), {"k": key}).scalar()  # noqa: S608 - fixed table names
    return None if value is None else str(value)


def _last_change(db: Session, area: str, key: str) -> dict[str, Any] | None:
    r = db.execute(
        text("select at, by_user, reason from setup_change where area = :a and key = :k order by id desc limit 1"),
        {"a": area, "k": key},
    ).first()
    return {"at": _iso(r[0]), "by": r[1], "reason": r[2]} if r else None


def _activation_roles(db: Session) -> tuple[str, ...]:
    roles = db.execute(
        text("select role from approver_role where source in ('designation', 'department_head', 'department_head_of')")
    ).scalars()
    return tuple(sorted({supplier_status.DEFAULT_ACTIVATION_ROLE, *roles}))


@router.get("/policies")
def list_policies(db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    settings = []
    for key, (store, kind, label, help_, default, low, high, choices) in POLICIES.items():
        if key == release_guard.AUTO:
            default = release_guard.default(db, key)
        if key == supplier_status.ACTIVATION_ROLE:
            choices = _activation_roles(db)
        value = _stored(db, store, key)
        settings.append(
            {
                "key": key, "label": label, "help": help_, "kind": kind, "default": default,
                "value": value if value is not None else default, "set": value is not None,
                "min": low, "max": high, "choices": list(choices), "last_change": _last_change(db, "policy", key),
            }
        )  # fmt: skip
    today = business_today()
    current = tolerance_versions.in_force(db, today)
    rows = current.rows
    names = {f"user:{r[0]}": str(r[1]) for r in db.execute(text("select user_id, display_name from user_profile"))}
    tolerances = [
        {
            "key": key, "label": label, "min": low, "max": high,
            "default": str(confirmation.buyer_price_tolerance(current)) if key == "supplier_price_buyer_pct" else None,
            "values": [{"category": r["category_code"], "value": r["value"], "last_change": _last_change(db, "tolerance", f"{key}:{r['category_code']}")} for r in rows if r["key"] == key],
        }
        for key, (label, _, low, high) in TOLERANCES.items()
    ]  # fmt: skip
    category_names: dict[str, str] = dict(
        db.execute(text("select code, name from item_category order by code")).tuples().all()
    )
    return {
        "settings": settings,
        "tolerances": tolerances,
        "in_force": current.version,
        "versions": [_tolerance_version(v, today, names) for v in tolerance_versions.versions(db)],
        "categories": ["ANY", *category_names],
        "category_names": category_names,
    }


@router.get("/tolerances")
def list_tolerances(db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    """The tolerance versions: the one in force, the history and the values of each (task 3.2)."""
    full = list_policies(db, ctx)
    return {k: full[k] for k in ("tolerances", "in_force", "versions", "categories", "category_names")}


class PolicyBody(BaseModel):
    value: str
    reason: str | None = None


@router.put("/policies/{key}")
def put_policy(key: str, body: PolicyBody, db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    reason = need_reason(body.reason)
    return _submit(db, ctx, "policy", {"key": key, **_args(body)}, reason)


@setting_changes.handler("policy", "admin.settings")
def _policy(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    body, key = PolicyBody.model_validate(args), str(args["key"])
    spec = POLICIES.get(key)
    if spec is None:
        raise HTTPException(404, f"there is no policy '{key}'")
    store, kind, label, _, default, low, high, choices = spec
    if key == release_guard.AUTO:
        default = release_guard.default(db, key)
    if key == supplier_status.ACTIVATION_ROLE:
        choices = _activation_roles(db)
    optional = default == "" and not str(body.value).strip()  # a setting whose default is empty can be emptied again
    check = TEXT_CHECKS.get(key, templates.problems)
    validation_kind = "domain_list" if key == "public_mail_domains" else kind
    value = "" if optional else _validate(validation_kind, body.value, low, high, choices, label, check)
    if key in (release_guard.VALUE, "count_auto_value") and D(value) != round_money(value):
        raise _422(f"{label} accepts amounts in whole paise.")
    if key == "replenishment_owner" and value:
        from p2p.agents.capabilities import active_people  # noqa: PLC0415
        from p2p.requests.reorder_cards import ACTIONS  # noqa: PLC0415

        tenant = company_state.slug_of_session(db)
        owner = users.user_id_by_email(tenant, value)
        if (
            owner is None
            or owner not in active_people(tenant)
            or not any(can_anywhere(db, owner, action) for action in ACTIONS)
        ):
            raise _422(f"{label}: choose an active company user who can manage stock or run replenishment")
    if key in MAILBOXES and value:
        other = next(k for k in MAILBOXES if k != key)
        if _stored(db, "org", other) == value:
            raise _422(f"{label}: that address already receives {POLICIES[other][2].lower()}; use a different one")
    change = _write_policy(db, actor, key, store, value, default, reason, apply)
    if apply:
        _after_policy(db, key, value)
    return change


def _after_policy(db: Session, key: str, value: str) -> None:
    """Settings the store check reads take effect at once: the daily job is queued, or the check runs again."""
    tenant = tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    if tenant is None:
        return
    if key == "auto_store_check" and value == "true":
        request_jobs.schedule_check(tenant)
    elif key in ("auto_replenishment", "replenishment_owner"):
        request_jobs.schedule(tenant)
    elif key in mrp_jobs.POLICIES:  # the daily MRP run queued at its hour, or taken off the queue when switched off
        mrp_jobs.schedule(db, tenant)
    elif key == "receiving_buffer_days":
        material.check_after(db, tenant, material.all_places(db), why="the receiving buffer changed")
    elif key in (
        "negotiation_tolerance_pct",
        "negotiation_walk_away_pct",
    ):  # every target or walk-away moved: plans waiting on the old ones close
        from p2p.sourcing import negotiation_ask  # noqa: PLC0415 - sourcing builds on the platform

        if negotiation_ask.close_stale_everywhere(db, business_today()):
            db.commit()


def _write_policy(
    db: Session, actor: Actor, key: str, store: str, value: str, default: str, reason: str, apply: bool
) -> Change:
    if apply and key in release_guard.POLICIES:
        autopilot_policy.lock_switch(db, exclusive=True)
    old = _stored(db, store, key)
    old = old if old is not None else default
    spec = POLICIES.get(key)
    before: dict[str, str | Decimal] = {"value": old}
    after: dict[str, str | Decimal] = {"value": value}
    if spec is not None and spec[1] in ("int", "decimal") and value:
        after["value"] = D(value)
        if old:
            try:
                number = D(old)
                if number.is_finite():
                    before["value"] = number
            except InvalidOperation:
                pass  # an invalid legacy value can still be replaced
    change = Change("policy", key, before, after, {"key": key, "value": value})
    if not apply:
        return change
    if store == "org":
        db.execute(
            text("insert into org_setting (key, value) values (:k, :v) on conflict (key) do update set value = :v"),
            {"k": key, "v": value},
        )
    else:
        if key == "receiving_buffer_days":
            db.execute(text("delete from org_setting where key = :k"), {"k": key})
        db.execute(
            text(
                "insert into app_setting (key, value) values (:k, :v) on conflict (key) do update set value = :v, updated_at = now()"
            ),
            {"k": key, "v": value},
        )
    _log(db, actor, "policy", key, before, after, reason)
    db.commit()
    return change


def _tolerance_version(v: dict[str, Any], today: date, names: dict[str, str]) -> dict[str, Any]:
    start, end, by = v["effective_from"], v["effective_to"], v["created_by"]
    return {
        "version": v["version"],
        "effective_from": start.isoformat(),
        "effective_to": end.isoformat() if end else None,
        "in_force": start <= today and (end is None or end >= today),
        "never_used": end is not None and end < start,
        "note": v["note"],
        "by": "Set up with the company" if by is None or str(by).startswith("system") else names.get(str(by), by),
        "at": v["created_at"].isoformat() if v["created_at"] else None,
        "values": v["values"],
    }


class ToleranceBody(BaseModel):
    category: str = "ANY"
    value: str
    reason: str | None = None
    effective_from: date | None = None  # default: today


class ToleranceValue(BaseModel):
    key: str
    category: str = "ANY"
    value: str


class ToleranceSet(BaseModel):
    """Several tolerance values that apply together, in one version (owner decision 10, 22 Nov 2026)."""

    values: list[ToleranceValue]
    reason: str | None = None
    effective_from: date | None = None  # default: today


@router.put("/tolerances")
def put_tolerances(body: ToleranceSet, db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    reason = need_reason(body.reason)
    return _submit(db, ctx, "tolerance", _args(body), reason)


@router.put("/tolerances/{key}")
def put_tolerance(key: str, body: ToleranceBody, db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    reason = need_reason(body.reason)
    one = ToleranceSet(
        values=[ToleranceValue(key=key, category=body.category, value=body.value)], effective_from=body.effective_from
    )
    return _submit(db, ctx, "tolerance", _args(one), reason)


def _tolerance_changes(db: Session, values: list[ToleranceValue]) -> dict[tuple[str, str], str]:
    if not values:
        raise _422("give at least one tolerance value")
    changes: dict[tuple[str, str], str] = {}
    for v in values:
        spec = TOLERANCES.get(v.key)
        if spec is None:
            raise HTTPException(404, f"there is no tolerance '{v.key}'")
        label, kind, low, high = spec
        if (
            v.category != "ANY"
            and db.execute(text("select 1 from item_category where code = :c"), {"c": v.category}).first() is None
        ):
            raise _422(f"there is no category {v.category}")
        if (v.key, v.category) in changes:
            raise _422(f"{label} for {v.category} is given twice")
        changes[(v.key, v.category)] = _validate(kind, v.value, low, high, (), label)
    return changes


@setting_changes.handler("tolerance", "admin.settings")
def _tolerance(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    if "values" not in args:  # a proposal made before tolerance changes were proposed as a set
        args = {"values": [{k: args[k] for k in ("key", "category", "value") if k in args}], **args}
    body = ToleranceSet.model_validate(args)
    changes = _tolerance_changes(db, body.values)
    today = business_today()
    start = body.effective_from or today
    try:
        current = tolerance_versions.in_force(db, max(start, today))
        was = {(r["key"], r["category_code"]): r["value"] for r in current.rows}
        version = tolerance_versions.save_changes(
            db, actor, changes, effective_from=start, today=today, note=reason, apply=apply
        )
    except tolerance_versions.ToleranceError as exc:
        raise _422(str(exc)) from None
    names = {f"{k}:{c}": (was.get((k, c)), value) for (k, c), value in changes.items()}
    common = {"version": version, "effective_from": start.isoformat()}
    if len(changes) == 1:
        ((key, category), value), (name, (old, _)) = next(iter(changes.items())), next(iter(names.items()))
        change = Change("tolerance", name, {"value": old}, {"value": value},
                        {"key": key, "category": category, "value": value, **common})  # fmt: skip
    else:
        change = Change(
            "tolerance",
            ", ".join(names),
            {n: {"value": o} for n, (o, _) in names.items()},
            {n: {"value": v} for n, (_, v) in names.items()},
            {"values": [{"key": k, "category": c, "value": v} for (k, c), v in changes.items()], **common},
        )
    if not apply:
        return change
    for name, (old, value) in names.items():  # one history row per value, so each tolerance shows its last change
        _log(db, actor, "tolerance", name, {"value": old}, {"value": value}, reason)
    db.commit()
    return change


def policy_value_on(db: Session, key: str, at: datetime) -> str | None:
    """What a policy was on a given moment, read back from the setup history (None if it had not been changed by then)."""
    row = db.execute(
        text(
            "select new_value->>'value' from setup_change where area = 'policy' and key = :k and at <= :t order by id desc limit 1"
        ),
        {"k": key, "t": at},
    ).first()
    if row is not None:
        return str(row[0])
    first = db.execute(
        text("select old_value->>'value' from setup_change where area = 'policy' and key = :k order by id limit 1"),
        {"k": key},
    ).first()
    return None if first is None else str(first[0])


# ---- automation: how much the platform may do without a person --------------------------------


def _track_record(db: Session, decision_type: str) -> dict[str, int]:
    n, wrong = db.execute(
        text(
            "select count(*), count(*) filter (where wrong) from autonomy_outcome "
            "where decision_type = :d and auto and at >= now() - interval '30 days'"
        ),
        {"d": decision_type},
    ).one()
    return {"automatic": int(n), "wrong": int(wrong)}


@router.get("/automation")
def list_automation(db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    kill = autonomy.switch_is_on(db)
    rows = []
    for dt, (label, help_) in DECISIONS.items():
        if dt == "po.send":
            confirm = (_stored(db, "org", "po_send_requires_confirmation") or "true") != "false"
            rows.append(
                {
                    "decision_type": dt, "label": label, "help": help_, "locked": False,
                    "level": "propose" if confirm else "auto", "levels": ["propose", "auto"],
                    "value_cap": None, "min_confidence": None, "max_wrong_rate": None, "record": _track_record(db, dt),
                    "note": "Level 'propose' means a buyer sends each order; 'auto' sends it as soon as it is approved.",
                }
            )  # fmt: skip
            continue
        s = db.execute(
            text(
                "select level, value_cap, min_confidence, max_wrong_rate from autonomy_setting where decision_type = :d"
            ),
            {"d": dt},
        ).first()
        rows.append(
            {
                "decision_type": dt, "label": label, "help": help_, "locked": False,
                "level": s[0] if s else "propose", "levels": list(LEVELS),
                "value_cap": str(s[1]) if s and s[1] is not None else None,
                "min_confidence": str(s[2]) if s else "0.900", "max_wrong_rate": str(s[3]) if s else "0.0200",
                "record": _track_record(db, dt), "note": None,
            }
        )  # fmt: skip
    for dt, label in LOCKED_LABELS.items():
        rows.append(
            {
                "decision_type": dt, "label": label, "help": "", "locked": True, "level": "propose", "levels": ["propose"],
                "value_cap": None, "min_confidence": None, "max_wrong_rate": None, "record": _track_record(db, dt),
                "note": LOCKED_NOTES.get(dt, LOCKED_NOTE),
            }
        )  # fmt: skip
    return {"kill_switch": kill, "decisions": rows, "last_kill_switch": _last_change(db, "automation", "kill_switch")}


class AutomationBody(BaseModel):
    level: str
    value_cap: Decimal | None = None
    min_confidence: Decimal = D("0.9")
    max_wrong_rate: Decimal = D("0.02")
    reason: str | None = None


@router.put("/automation/{decision_type}")
def put_automation(decision_type: str, body: AutomationBody, db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    reason = need_reason(body.reason)
    return _submit(db, ctx, "automation", {"decision_type": decision_type, **_args(body)}, reason)


@setting_changes.handler("automation", "admin.settings")
def _automation(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    body, decision_type = AutomationBody.model_validate(args), str(args["decision_type"])
    if decision_type in autonomy.LOCKED:
        raise _422(
            f"{autonomy.LABELS.get(decision_type, decision_type)} is always decided by a person and can never be set to act alone"
        )
    if decision_type not in DECISIONS:
        raise HTTPException(404, f"there is no decision type '{decision_type}'")
    if body.level not in LEVELS:
        raise _422("the level must be Off, Recommend or Act within the limits")
    if body.value_cap is not None and body.value_cap < 0:
        raise _422("a cap cannot be negative")
    if not D(0) <= body.min_confidence <= D(1):
        raise _422("the confidence threshold is between 0 and 1")
    if not D(0) <= body.max_wrong_rate <= D(1):
        raise _422("the wrong-decision rate is between 0 and 1")
    if decision_type == "po.send":
        if body.level == "off":
            raise _422(
                "orders have to be sent by someone: choose Recommend (a person sends each one) or Act within the limits"
            )
        return _write_policy(
            db,
            actor,
            "po_send_requires_confirmation",
            "org",
            "true" if body.level == "propose" else "false",
            "true",
            reason,
            apply,
        )
    old = db.execute(
        text("select level, value_cap, min_confidence, max_wrong_rate from autonomy_setting where decision_type = :d"),
        {"d": decision_type},
    ).first()
    before = {"level": old[0], "value_cap": old[1], "min_confidence": old[2], "max_wrong_rate": old[3]} if old else None
    after = {
        "level": body.level,
        "value_cap": body.value_cap,
        "min_confidence": body.min_confidence,
        "max_wrong_rate": body.max_wrong_rate,
    }
    change = Change("automation", decision_type, before, after, {"decision_type": decision_type, "level": body.level})
    if not apply:
        return change
    try:
        autonomy.configure(
            db,
            actor,
            decision_type,
            level=body.level,
            value_cap=body.value_cap,
            min_confidence=body.min_confidence,
            max_wrong_rate=body.max_wrong_rate,
        )
    except ValueError as exc:  # e.g. an award cannot act alone without a live Autopilot decision
        db.rollback()
        raise _422(str(exc)) from None
    _log(db, actor, "automation", decision_type, before, after, reason)
    db.commit()
    if decision_type == "planning.explain" and body.level != "auto":  # switched off: nothing queued is left behind
        planning.drop_queued(tenants.slug_of(str(db.get_bind().engine.url.database or "")) or "")
    return change


# ---- planning values of an item at a place (safety stock, reorder point, maximum) ---------------------


class ItemPlanningBody(BaseModel):
    item_code: str
    location: str
    safety_stock: Decimal | None = None
    reorder_policy: str | None = None
    reorder_point: Decimal | None = None
    max_qty: Decimal | None = None
    reason: str | None = None


PLANNING_KEYS = ("safety_stock", "reorder_policy", "reorder_point", "max_qty")


@router.post("/item-planning")
def post_item_planning(payload: dict[str, Any], db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    """Change an item's planning values at a place: applies at once (C4 is a control, D60). Only the
    keys given change."""
    reason = need_reason(payload.get("reason"))
    args = {k: payload[k] for k in ("item_code", "location", *PLANNING_KEYS) if k in payload}
    return _submit(db, ctx, "item_planning", args, reason)


@setting_changes.handler("item_planning", "admin.settings")
def _item_planning(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    body = ItemPlanningBody.model_validate(args)
    if db.execute(text("select 1 from item where code = :c"), {"c": body.item_code}).first() is None:
        raise HTTPException(404, f"there is no item {body.item_code}")
    if db.execute(text("select 1 from location where code = :c"), {"c": body.location}).first() is None:
        raise HTTPException(404, f"there is no place {body.location}")
    given = {k: args[k] for k in PLANNING_KEYS if k in args}
    if not given:
        raise _422("say what changes: safety_stock, reorder_policy, reorder_point or max_qty")
    if body.reorder_policy is not None and body.reorder_policy not in ("none", "minmax", "fixed"):
        raise _422("reorder_policy is none, minmax or fixed")
    old_row = (
        db.execute(
            text(
                "select safety_stock, reorder_policy, reorder_point, max_qty from item_location "
                "where item_code = :i and location_code = :l"
            ),
            {"i": body.item_code, "l": body.location},
        )
        .mappings()
        .first()
    )
    old = {k: (old_row[k] if old_row else None) for k in PLANNING_KEYS}
    new = {**old, **{k: getattr(body, k) for k in given}}
    for k in ("safety_stock", "reorder_point", "max_qty"):
        if new[k] is not None and D(new[k]) < 0:
            raise _422(f"{k} cannot be negative")
    if new["max_qty"] is not None and new["reorder_point"] is not None and D(new["max_qty"]) < D(new["reorder_point"]):
        raise _422("the maximum cannot be below the reorder point")
    key = f"{body.item_code}@{body.location}"
    before, after = {k: old[k] for k in given}, {k: new[k] for k in given}
    change = Change(
        "item_planning", key, before, after, {"item_code": body.item_code, "location": body.location, **after}
    )
    if not apply:
        return change
    db.execute(
        text(
            "insert into item_location (item_code, location_code, safety_stock, reorder_policy, reorder_point, max_qty) "
            "values (:i, :l, :s, :p, :r, :m) on conflict (item_code, location_code) do update set "
            "safety_stock = :s, reorder_policy = :p, reorder_point = :r, max_qty = :m"
        ),
        {"i": body.item_code, "l": body.location, "s": new["safety_stock"], "p": new["reorder_policy"] or "none",
         "r": new["reorder_point"], "m": new["max_qty"]},
    )  # fmt: skip
    _log(db, actor, "item_planning", key, before, after, reason)
    db.commit()
    return change


# ---- the operating profile and the setup checklist (WP2) ----------------------------------------


SetupReader = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
SETUP_READERS = ("admin.users", "admin.rules", "admin.settings", "audit.view")
OrganisationReader = Annotated[
    routing.TenantContext, Depends(require_any(*SETUP_READERS, what="read the company organisation"))
]
CalendarReader = Annotated[routing.TenantContext, Depends(require_any(*SETUP_READERS, "master.view"))]


def _setup_reader(db: Session, ctx: routing.TenantContext) -> None:
    """The checklist is for the people who do the setup and the auditors who ask whether it is done."""
    need_any(db, ctx.user_id, *SETUP_READERS)


def _profile_here(db: Session) -> str:
    return str(db.execute(text("select operating_profile from company limit 1")).scalar() or profiles.DEFAULT)


@router.get("/place-calendars")
def place_calendars(db: Db, ctx: CalendarReader) -> dict[str, Any]:
    """Current financial-year holidays and the company master fields used on place cards."""
    today = business_today()
    year = today.year - int(today.month < 4)
    places = _rows(
        db,
        "select l.code, l.state_code, l.gstin, l.address, l.pincode, l.working_days, "
        "l.receiving_hours, l.holiday_scope, person.name as head_name "
        "from location l left join org_user person on person.code = l.head_user order by l.name, l.code",
    )
    scopes = {"central", *(place["state_code"] for place in places if place["state_code"])}
    scoped_holidays = _rows(
        db,
        "select holiday_date, name, kind, scope from ref_holiday "
        "where holiday_date >= :start and holiday_date < :end and kind = 'closed' and scope = any(:scopes) "
        "order by holiday_date, (scope = 'central') desc, name, scope",
        start=date(year, 4, 1),
        end=date(year + 1, 4, 1),
        scopes=sorted(scopes),
    )
    holidays: dict[date, dict[str, Any]] = {}
    by_scope: dict[str, dict[date, dict[str, Any]]] = {}
    for row in scoped_holidays:
        holiday_date, scope = row["holiday_date"], row["scope"]
        holidays.setdefault(holiday_date, row)
        by_scope.setdefault(scope, {}).setdefault(holiday_date, row)
    central = by_scope.get("central", {})
    for place in places:
        local = by_scope.get(place["state_code"], {}) | central
        place["holidays"] = [local[day] for day in sorted(local)]
    return {"places": places, "holidays": list(holidays.values())}


@router.get("/buying-route-usage")
def buying_route_usage(db: Db, ctx: RulesAdmin) -> Rows:
    """Count recorded sourcing decisions by route and category for the last 90 days."""
    today = business_today()
    return _rows(
        db,
        "select decision.route, item.category_code as category, count(*) as items from sourcing_decision decision "
        "left join request_line line on line.request_no = decision.request_no and line.line_no = decision.line_no "
        "left join item on item.code = line.item_code "
        "where decision.decided_on between :start and :today and decision.route is not null "
        "group by decision.route, item.category_code order by decision.route, item.category_code",
        start=today - timedelta(days=89),
        today=today,
    )


@router.get("/model-connection-checks")
def model_connection_checks(db: Db, ctx: SettingsAdmin) -> Rows:
    """The latest recorded connection test per provider, with no provider errors or credentials."""
    return _rows(
        db,
        "select distinct on (provider) provider, at, outcome from model_call "
        "where step = 'connection_test' and provider is not null order by provider, at desc, id desc",
    )


@router.get("/email-activity")
def email_activity(db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    """Count email activity from the tenant audit log without reading message bodies or recipient addresses."""
    today = business_today()
    counts = _rows(
        db,
        """
        select count(*) filter (where action = 'email.send') as sent,
               count(*) filter (where action = 'email.receive' and day = :today) as read_today,
               count(*) filter (where action = 'email.receive' and day = :today and linked) as matched_today
        from (
            select action, (at at time zone 'Asia/Kolkata')::date as day, "after"->>'linked' is not null as linked
            from audit_event where action in ('email.send', 'email.receive')
            and at >= (cast(:start as date)::timestamp at time zone 'Asia/Kolkata')
            and at < (cast(:tomorrow as date)::timestamp at time zone 'Asia/Kolkata')
        ) activity
        """,
        start=today - timedelta(days=6),
        today=today,
        tomorrow=today + timedelta(days=1),
    )[0]
    return {**counts, "sender": mail.sender_address()}


@router.get("/company-organisation")
def get_company_organisation(db: Db, ctx: OrganisationReader) -> dict[str, Rows]:
    return {
        "locations": _rows(
            db,
            "select l.code, l.name, l.type, l.city, l.head_user, p.name as head_name "
            "from location l left join org_user p on p.code = l.head_user order by l.name, l.code",
        ),
        "departments": _rows(
            db,
            "select d.code, d.name, d.head_user, p.name as head_name "
            "from department d left join org_user p on p.code = d.head_user order by d.name, d.code",
        ),
        "cost_centres": _rows(
            db,
            "select c.code, c.name, d.name as department_name, l.name as location_name, "
            "c.active, c.owner_user, p.name as owner_name "
            "from cost_centre c left join department d on d.code = c.department_code "
            "left join location l on l.code = c.location_code left join org_user p on p.code = c.owner_user "
            "order by c.name, c.code",
        ),
    }


@router.get("/checklist")
def get_checklist(db: Db, ctx: SetupReader, group: str = "all", include_steps: bool = False) -> dict[str, Any]:
    """What is left to set up, in order: readiness's own checks, narrowed to what this company's profile needs."""
    _setup_reader(db, ctx)
    if group not in readiness.GROUPS:
        raise HTTPException(422, f"group must be one of {', '.join(readiness.GROUPS)}")
    today = business_today()
    result = checklist.view(db, ctx.slug, group=group, on=today)
    for area in result["areas"]:
        for check in area["checks"]:
            check["findings"] = readiness_findings(check)
    if not include_steps:
        return result
    counts = (
        db.execute(
            text(
                """
            select
                (select count(*) from company) as company,
                (select count(*) from location) as places,
                (select count(*) from location where is_stock_location) as stock_places,
                (select count(*) from user_profile) as people,
                (select count(*) from org_user where coalesce(active, true)) as organisation_people,
                (select count(*) from item) as items,
                (select count(*) from supplier) as suppliers,
                (select count(*) from supplier where identity_checked_at is not null) as checked_suppliers,
                (select count(*) from supplier where status = 'active') as active_suppliers,
                (select count(*) from contract) + (select count(*) from price_record)
                    + (select count(*) from item_standard_price) as contracts,
                (select count(*) from contract where status = 'draft') as draft_contracts,
                (select count(*) from contract where status = 'active') as active_contracts,
                (select count(*) from bom) as boms,
                (select count(*) from stock_opening) as stock,
                (select count(*) from approval_rule where effective_from <= :on
                    and (effective_to is null or effective_to >= :on)) as rules
            """
            ),
            {"on": today},
        )
        .mappings()
        .one()
    )
    statuses = invites.statuses(ctx.slug)
    people = readiness.People(db, ctx.slug)
    with tenants.control_session() as control:
        accepted = control.scalar(
            text("select count(*) from user_invite where user_id = any(:ids) and accepted_at is not null"),
            {"ids": [uid for uid, status in statuses.items() if status == "Active"]},
        )
    return {
        **result,
        "records": dict(counts),
        "logins": {
            "active": sum(status == "Active" for status in statuses.values()),
            "accepted": accepted,
            "invited": sum(status in ("Invited", "Expired") for status in statuses.values()),
        },
        "supplier_checks": _supplier_onboarding(db, people, statuses, today),
        "planning": _rows(db, f"select count(*) as without_reorder_point from ({PLANNING_PREVIEW}) pairs")[0],  # noqa: S608
    }


SUPPLIER_ONBOARDING_LINK = "#/supplier-management/vendors"


def _supplier_onboarding(
    db: Session, people: readiness.People, statuses: dict[int, str], today: date
) -> dict[str, Any]:
    pending = supplier_status.new_suppliers(db)
    to_verify = {str(row["id"]) for row in pending if not row["identity_checked"]}

    def assignees(ids: set[int]) -> Rows:
        return [
            {"id": uid, "name": people.name(uid), "status": statuses[uid]}
            for uid in sorted(ids & statuses.keys(), key=people.name)
            if statuses[uid] != "Inactive"
        ]

    verifiers = {
        uid
        for uid in people.holding(prospects.VERIFY)
        if not to_verify or to_verify - prospects.verification_exclusions(db, uid)
    }
    activators = {uid for uid in people.holding(supplier_status.ACTIVATE) if supplier_status.can_activate(db, uid)}
    ready = sum(supplier_status.ready_to_activate(db, row, today) for row in pending)
    documents_to_verify = db.scalar(
        text("select count(*) from supplier_document where supplier_code = any(:codes) and verified is not true"),
        {"codes": [row["id"] for row in pending]},
    )
    return {
        "verifiers": assignees(verifiers),
        "activators": assignees(activators),
        "activation_role": settings.value(db, supplier_status.ACTIVATION_ROLE, supplier_status.DEFAULT_ACTIVATION_ROLE),
        "to_verify": len(to_verify),
        "ready_to_activate": ready,
        "waiting_for_documents": len(pending) - len(to_verify) - ready,
        "documents_to_verify": documents_to_verify,
        "href": SUPPLIER_ONBOARDING_LINK,
        "verify_href": "#/supplier-checks",
        "checks_href": "#/supplier-checks",
    }


class SupplierReminder(BaseModel):
    task: Literal["verify", "activate"]


def _queue_supplier_onboarding_reminders(db: Session, ctx: routing.TenantContext, task: str) -> int:
    """Queue reminders for the current eligible staff, recording who requested them."""
    if company_state.is_closed(ctx.slug):
        raise HTTPException(409, "Supplier reminders are paused while the company is closed.")
    people = readiness.People(db, ctx.slug)
    work = _supplier_onboarding(db, people, invites.statuses(ctx.slug), business_today())
    verify = task == "verify"
    if not work["to_verify" if verify else "ready_to_activate"]:
        raise HTTPException(409, "There are no suppliers waiting for this action.")
    action = "check supplier identities" if verify else "activate checked suppliers"
    recipients = []
    company = notifications.company_name(db) or ctx.slug
    link = work["verify_href" if verify else "href"]
    for person in work["verifiers" if verify else "activators"]:
        if person["status"] != "Active" or not (email := notifications.email_of(person["id"])):
            continue
        outbox.queue_email(
            db,
            to=email,
            subject=f"Company onboarding reminder: {action}",
            body=f"Hello {person['name']},\n\nPlease {action} for {company}.\n\n{public_url.url(link)}",
            linked_type="supplier_onboarding",
            linked_ref=task,
            user_id=person["id"],
        )
        recipients.append(person["id"])
    if not recipients:
        raise HTTPException(409, "Assign someone who has accepted their invitation before sending a reminder.")
    audit.record(
        db,
        user_actor(ctx.user_id),
        "onboarding.supplier_reminder",
        "company",
        ctx.slug,
        after={"task": task, "recipients": recipients},
    )
    db.commit()
    return len(recipients)


@router.post("/supplier-checks/remind", dependencies=[ratelimit.limited("upload")])
def remind_supplier_checks(body: SupplierReminder, db: Db, ctx: SettingsAdmin) -> dict[str, int]:
    return {"queued": _queue_supplier_onboarding_reminders(db, ctx, body.task)}


PLANNING_PREVIEW = """
    select i.code as item_code, i.name as item, l.code as location_code, l.name as location,
           il.reorder_policy, il.reorder_point
    from (
        select item_code, location_code from stock_opening
        union
        select item_code, location_code from item_location where coalesce(reorder_policy, 'none') <> 'none'
    ) pairs
    join item i on i.code = pairs.item_code
    join location l on l.code = pairs.location_code
    left join item_location il on il.item_code = i.code and il.location_code = l.code
    where il.reorder_point is null
    order by i.code, l.code
"""

_ONBOARDING_PREVIEWS = {
    "places": "select code, name, city, is_stock_location from location order by code",
    "items": "select code, name, base_uom, make_or_buy from item order by code",
    "boms": "select b.parent_item_code, b.version, l.line_no, l.component_item_code, l.qty_per, l.uom "
    "from bom b join bom_line l on l.bom_id = b.id order by b.parent_item_code, b.version, l.line_no",
    "stock": "select item_code, location_code, qty, as_of from stock_opening order by item_code, location_code",
    "suppliers": "select code, legal_name, status, identity_checked_at is not null as identity_checked "
    "from supplier order by code",
    "contracts": "select code, supplier_code, status from contract order by code",
    "planning": PLANNING_PREVIEW,
}


@router.get("/onboarding-records/{kind}")
def onboarding_records(
    kind: str, db: Db, ctx: OrganisationReader, offset: Annotated[int, Query(ge=0)] = 0
) -> dict[str, Any]:
    if (query := _ONBOARDING_PREVIEWS.get(kind)) is None:
        raise HTTPException(404, "Choose a company onboarding step to review.")
    rows = _rows(db, f"{query} limit 51 offset :offset", offset=offset)  # noqa: S608
    return {"rows": rows[:50], "more": len(rows) > 50}


@router.get("/profiles")
def get_profiles(db: Db, ctx: SetupReader) -> dict[str, Any]:
    """The operating profiles (each says whether an ERP is part of it) and, for the one this company chose, what each setup area means for it."""
    _setup_reader(db, ctx)
    return profiles.view(_profile_here(db))


class OperatingProfile(BaseModel):
    profile: str
    reason: str | None = None


@router.put("/operating-profile")
def put_operating_profile(body: OperatingProfile, db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    """Change the operating profile: what the company must set up is a control, applied at once and logged."""
    reason = need_reason(body.reason)
    return _submit(db, ctx, "operating_profile", {"profile": body.profile}, reason)


@setting_changes.handler("operating_profile", "admin.settings")
def _operating_profile(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    wanted = str(args.get("profile") or "")
    known = {p.code for p in profiles.PROFILES}
    if wanted not in known:
        raise _422(f"the profile must be one of {', '.join(sorted(known))}")
    company = db.execute(text("select operating_profile from company limit 1")).first()
    if company is None:
        raise HTTPException(409, "Load the company master data before changing the operating profile.")
    old = str(company[0] or profiles.DEFAULT)
    # choosing the profile a company already has still sets who owns the items, if the matrix has not followed it yet
    if old == wanted and erp_mode.ownership_follows(db, wanted):
        raise HTTPException(409, f"the company is already {profiles.of(wanted).name.lower()}")
    change = Change(
        "company",
        "operating_profile",
        {"profile": old, "name": profiles.of(old).name, "items_kept_by": erp_mode.items_kept_by(db)},
        {
            "profile": wanted,
            "name": profiles.of(wanted).name,
            "items_kept_by": "erp" if profiles.has_erp(wanted) else "platform",
        },
        {"profile": wanted},
    )
    if apply:
        db.execute(text("update company set operating_profile = :p"), {"p": wanted})
        _log(db, actor, "company", "operating_profile", old, wanted, reason)
        erp_mode.follow_ownership(db, actor, wanted, reason=reason)
        erp_mode.follow_stage_modes(
            db, tenants.slug_of(str(db.get_bind().engine.url.database or "")) or "", actor, wanted, reason=reason,
            now=business_now(),
        )  # fmt: skip
        db.commit()
    return change


class KillSwitch(BaseModel):
    on: bool
    reason: str | None = None


@router.put("/automation-kill-switch")
def put_kill_switch(body: KillSwitch, db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    """Stopping automation and starting it again both apply at once, logged, and the director is told."""
    reason = need_reason(body.reason)
    if not body.on:
        return _submit(db, ctx, "kill_switch_off", {}, reason)
    _kill_switch(db, user_actor(ctx.user_id), True, reason, apply=True)
    return {"kill_switch": True}


@setting_changes.handler("kill_switch_off", "admin.settings")
def _kill_switch_off(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    return _kill_switch(db, actor, False, reason, apply)


def _kill_switch(db: Session, actor: Actor, on: bool, reason: str, apply: bool) -> Change:
    old = autonomy.switch_is_on(db)
    if not on and not old:
        raise HTTPException(409, "the kill switch is already off")
    change = Change("automation", "kill_switch", {"on": old}, {"on": on}, {"kill_switch": on})
    if apply:
        autonomy.set_kill_switch(db, actor, on, reason, setup=True)
    return change


# ---- changes waiting for a second administrator (none since D60) ---------------------------------


@router.get("/pending")
def list_pending(db: Db, ctx: AuditViewer) -> list[dict[str, Any]]:
    """Kept for old screens: a control change applies at once (D60), so nothing waits here."""
    return setting_changes.pending(db)


# ---- the history ------------------------------------------------------------------------------


def _name(names: dict[Any, Any], user: str | None) -> str | None:
    """A person's name for a login id as the history stores it (the system and agents are kept as they are)."""
    if user is None:
        return None
    return names.get(int(user)) if user.isdigit() else user


@router.get("/changes")
def list_changes(db: Db, ctx: AuditViewer, area: str | None = None, key: str | None = None, limit: int = 100) -> Rows:
    rows = _rows(
        db,
        "select c.id, c.at, c.by_user, c.approved_by, c.area, c.key, c.old_value, c.new_value, c.reason, "
        "n.status as notice, n.problem as notice_problem from setup_change c "
        "left join setup_change_notice n on n.change_id = c.id "
        "where (cast(:a as text) is null or c.area = :a) and (cast(:k as text) is null or c.key = :k) "
        "order by c.id desc limit :n",
        a=area,
        k=key,
        n=max(1, min(limit, 500)),
    )
    names = {p["user_id"]: p["display_name"] for p in _rows(db, "select user_id, display_name from user_profile")}
    for r in rows:
        r["at"] = _iso(r["at"])
        r["by_name"] = _name(names, r["by_user"])
        r["approved_by_name"] = _name(names, r["approved_by"])
    return rows
