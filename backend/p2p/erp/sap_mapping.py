"""SAP S/4HANA projections for the platform's canonical ERP feeds."""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from p2p.erp import entity_import
from p2p.formulas.money import round_money

# Overrides are for released operations whose wire shape varies with the target edition.
# A dotted field belongs to a configured navigation join. Unlisted fields never pass through.
FIELDS = {
    "plants": "code:Plant name:PlantName",
    "store_locations": "name:StorageLocationName",
    "cost_centres": "name:text.CostCenterName active:IsActive location_code:Plant",
    "gl_accounts": "name:text.GLAccountName type:GLAccountType",
    "supplier_master": "code:Supplier legal_name:BusinessPartnerFullName payment_terms_code:purchasing.PaymentTerms",
    "item_master": "code:Product name:text.ProductDescription category_code:ProductGroup base_uom:BaseUnit "
    "purchase_uom:PurchaseOrderQuantityUnit lot_size_min:plant.MinimumLotSizeQty "
    "default_lead_days:plant.PlannedDeliveryDurationInDays "
    "make_or_buy:plant.ProcurementType",
    "unit_conversions": "item_code:Product from_uom:AlternativeUnit to_uom:product.BaseUnit",
    "contracts": "code:PurchaseContract supplier_code:Supplier type:PurchaseContractType "
    "valid_from:ValidityStartDate valid_to:ValidityEndDate max_value:TargetAmount payment_terms_code:PaymentTerms "
    "delivery_terms:IncotermsClassification status:PurchasingProcessingStatus",
    "prices": "supplier_code:source.Supplier item_code:source.Material contract_code:source.PurchaseContract "
    "uom:ConditionQuantityUnit min_qty:ConditionScaleQuantity valid_from:ConditionValidityStartDate "
    "valid_to:ConditionValidityEndDate version:ConditionRecord location_code:source.Plant status:ConditionStatus",
    "item_supplier_sources": "item_code:Material supplier_code:Supplier location_code:purchasing.Plant "
    "supplier_item_code:SupplierMaterialNumber order_uom:PurchasingInfoRecordOrderUnit status:IsDeleted",
    "budgets": "",
    "bom": "parent_item_code:Material line_no:BillOfMaterialItemNodeNumber effective_from:ValidityStartDate "
    "component_item_code:BillOfMaterialComponent qty_per:BillOfMaterialItemQuantity uom:BillOfMaterialItemUnit "
    "scrap_pct:ComponentScrapInPercent status:header.BillOfMaterialStatus",
    "stock": "item_code:Material qty:MatlWrhsStkQtyInMatlBaseUnit uom:MaterialBaseUnit",
    "open_po": "po_no:PurchaseOrder supplier_code:Supplier item_code:item.Material uom:item.PurchaseOrderQuantityUnit "
    "promised_date:item.schedule.ScheduleLineDeliveryDate",
    "production_plan": "order_no:ManufacturingOrder product_code:Material qty:TotalQuantity "
    "need_by:MfgOrderScheduledEndDate location_code:ProductionPlant status:OrderIsClosed",
    "production_order_line": "order_no:ManufacturingOrder item_code:Material qty:RequiredQuantity "
    "unit:BaseUnit need_by:MatlCompRequirementDate status:MatlCompIsMarkedForDeletion",
    "mrp_results": "",
    "planned_orders": "plan_no:PlannedOrder item_code:Material qty:TotalQuantity unit:BaseUnit "
    "need_by:PlndOrderPlannedEndDate location_code:ProductionPlant",
    "erp_purchase_requests": "pr_no:PurchaseRequisition line_no:PurchaseRequisitionItem item_code:Material "
    "qty:RequestedQuantity unit:BaseUnit need_by:DeliveryDate location_code:Plant "
    "department_code:account.CostCenter status:IsDeleted",
    "sales_orders": "order_no:SalesOrder customer:SoldToParty product_code:item.Material "
    "qty:item.RequestedQuantity need_date:item.schedule.RequestedDeliveryDate location_code:item.ProductionPlant",
    "demand_plan": "product_code:Product qty:PlndIndepRqmtQuantity period:PlndIndepRqmtPeriod status:PlndIndepRqmtVersionIsActive",
    "goods_receipts": "po_no:item.PurchaseOrder po_line_no:item.PurchaseOrderItem received_on:PostingDate",
    "invoices": "supplier_code:InvoicingParty invoice_date:DocumentDate po_no:orders.PurchaseOrder "
    "total:InvoiceGrossAmount currency:DocumentCurrency status:SupplierInvoiceStatus",
    "payment_status": "",
}

UOM = {"uom", "base_uom", "purchase_uom", "from_uom", "to_uom", "order_uom", "unit"}
NUMBERS = {
    "amount",
    "batch_qty",
    "factor",
    "gst",
    "max_value",
    "lot_size_min",
    "min_qty",
    "moq",
    "qty",
    "qty_per",
    "qty_received",
    "scrap_pct",
    "standard_price",
    "taxable",
    "total",
    "price",
}
DATES = {
    "valid_from",
    "valid_to",
    "effective_from",
    "promised_date",
    "need_by",
    "need_date",
    "received_on",
    "invoice_date",
    "as_of",
    "paid_on",
}
MONEY = {"amount", "gst", "max_value", "price", "standard_price", "taxable", "total"}


class MappingError(ValueError):
    """A safe, field-specific explanation suitable for a sync result."""


def field(row: dict[str, Any], name: str) -> Any:
    value: Any = row
    for part in name.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MappingError(f"Supply a text value for {label} in the SAP mapping.")
    return value.strip()


def number(value: Any, label: str) -> Decimal:
    if not isinstance(value, (int, Decimal, str)) or isinstance(value, bool):
        raise MappingError(f"Check the SAP decimal field for {label}.")
    try:
        result = Decimal(value)
        if result.is_finite():
            return result
    except InvalidOperation:
        pass
    raise MappingError(f"Check the SAP decimal field for {label}.")


def day(value: Any, label: str) -> str:
    raw = identifier(value, label)
    try:
        if match := re.fullmatch(r"/Date\((-?\d+)(?:[+-]\d{4})?\)/", raw):
            return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=int(match[1]))).date().isoformat()
        if "T" in raw:
            return datetime.fromisoformat(raw).date().isoformat()
        return date.fromisoformat(raw).isoformat()
    except (ValueError, OverflowError):
        raise MappingError(f"Check the SAP date field for {label}.") from None


def mapped(value: Any, maps: dict[str, Any], name: str) -> str:
    key = identifier(value, name)
    mapping = maps.get(name)
    if not isinstance(mapping, dict) or not isinstance(mapping.get(key), str) or not mapping[key]:
        raise MappingError(f"Add the missing SAP {name} mapping.")
    return str(mapping[key])


def composite(*parts: str) -> str:
    return ":".join(part.replace("%", "%25").replace(":", "%3A") for part in parts)


def _currency(raw: Any, config: dict[str, Any]) -> str:
    currency = identifier(raw, "currency")
    if not re.fullmatch(r"[A-Z]{3}", currency) or currency != config.get("currency"):
        raise MappingError("Check that the SAP currency matches this connection's company currency.")
    return currency


def _unit_price(net: Any, per: Any) -> Decimal:
    divisor = number(per, "price unit")
    if divisor <= 0:
        raise MappingError("Supply a positive SAP price unit.")
    return round_money(number(net, "net price") / divisor)


def _location(raw: dict[str, Any], maps: dict[str, Any]) -> str:
    plant = identifier(raw.get("Plant"), "Plant")
    store = identifier(raw.get("StorageLocation"), "StorageLocation")
    return mapped(composite(plant, store), maps, "store")


def _line_receipt(raw: dict[str, Any], cfg: dict[str, Any], maps: dict[str, Any]) -> dict[str, Any] | None:
    item = raw.get("item")
    if not isinstance(item, dict):
        raise MappingError("Read material document items with their posting date.")
    movement = identifier(item.get("GoodsMovementType"), "GoodsMovementType")
    movements = cfg.get("receipt_movements", {})
    if movement not in movements or not item.get("PurchaseOrder"):
        return None
    kind = movements[movement]
    if kind not in {"receipt", "reversal"}:
        raise MappingError("Set the SAP movement mapping to receipt or reversal.")
    scope = identifier(cfg.get("receipt_namespace"), "receipt namespace")
    year = identifier(raw.get("MaterialDocumentYear"), "MaterialDocumentYear")
    document = identifier(raw.get("MaterialDocument"), "MaterialDocument")
    line = identifier(item.get("MaterialDocumentItem"), "MaterialDocumentItem")
    row: dict[str, Any] = {"erp_receipt_no": composite(scope, year, document, line), "erp_line": line}
    row["receipt_uom"] = mapped(item.get("EntryUnit"), maps, "uom")
    row["receipt_item"] = identifier(item.get("Material"), "material document item material")
    qty = number(item.get("QuantityInEntryUnit"), "receipt quantity")
    if kind == "reversal":
        row["reverses_line"] = identifier(item.get("ReversedMaterialDocumentItem"), "reversed material document item")
        row["reverses"] = composite(
            scope,
            identifier(item.get("ReversedMaterialDocumentYear"), "reversed material document year"),
            identifier(item.get("ReversedMaterialDocument"), "reversed material document"),
            row["reverses_line"],
        )
        qty = abs(qty)
    if qty <= 0:
        raise MappingError("Check the positive SAP receipt quantity.")
    row["qty_received"] = qty
    return row


def _open_po(raw: dict[str, Any], cfg: dict[str, Any], maps: dict[str, Any]) -> dict[str, Any]:
    item = raw["item"]
    schedule = item["schedule"]
    _currency(raw.get("DocumentCurrency"), cfg)
    unit = mapped(item.get("PurchaseOrderQuantityUnit"), maps, "uom")
    price_unit = mapped(item.get("OrderPriceUnit"), maps, "uom")
    if unit != price_unit:
        raise MappingError("Convert the SAP price unit to the order unit before enabling this PO mapping.")
    flags = (item.get("IsCompletelyDelivered"), item.get("PurchasingDocumentDeletionCode"))
    if not isinstance(flags[0], bool) or not isinstance(flags[1], str):
        raise MappingError("Read the SAP final-delivery and deletion fields for purchase order items.")
    ordered = number(item.get("OrderQuantity"), "ordered quantity")
    scheduled = number(schedule.get("ScheduleLineOrderQuantity"), "scheduled quantity")
    operation = cfg["entities"]["open_po"]
    receipt_field = operation.get("received_quantity_field")
    received = number(field(raw, identifier(receipt_field, "verified PO received quantity field")), "received quantity")
    if ordered != scheduled or not 0 <= received <= ordered:
        raise MappingError("Reconcile multiple schedules or inconsistent receipt quantities on the SAP order.")
    status = "closed"
    if not (flags[0] or flags[1] or ordered == received):
        ack = identifier(operation.get("acknowledgement_field"), "verified PO acknowledgement field")
        status = mapped(field(raw, ack), maps, "open_po.status")
        if status not in {"acknowledged", "part_received", "pending"}:
            raise MappingError("Map SAP confirmation to acknowledged, part received or pending.")
    return {
        "qty": Decimal(0) if status == "closed" else ordered - received,
        "ordered_qty": ordered,
        "po_line_no": identifier(item.get("PurchaseOrderItem"), "PurchaseOrderItem"),
        "price": _unit_price(item.get("NetPriceAmount"), item.get("NetPriceQuantity")),
        "location_code": _location(item, maps)
        if item.get("StorageLocation")
        else mapped(item.get("Plant"), maps, "plant"),
        "status": status,
    }


def _derived(entity: str, raw: dict[str, Any], cfg: dict[str, Any], maps: dict[str, Any]) -> dict[str, Any] | None:
    if entity == "store_locations":
        plant = identifier(raw.get("Plant"), "Plant")
        store = identifier(raw.get("StorageLocation"), "StorageLocation")
        parent = mapped(plant, maps, "plant")
        return {"code": _location(raw, maps), "parent_code": parent, "plant_code": parent, "location_code": store}
    if entity == "cost_centres":
        area = identifier(raw.get("ControllingArea"), "ControllingArea")
        return {"code": mapped(composite(area, identifier(raw.get("CostCenter"), "CostCenter")), maps, "cost_centre")}
    if entity == "gl_accounts":
        chart = identifier(raw.get("ChartOfAccounts"), "ChartOfAccounts")
        return {"code": mapped(composite(chart, identifier(raw.get("GLAccount"), "GLAccount")), maps, "gl")}
    if entity == "unit_conversions":
        fields = cfg["entities"][entity].get("conversion_fields", {})
        top = number(field(raw, fields.get("numerator", "QuantityNumerator")), "UOM numerator")
        bottom = number(field(raw, fields.get("denominator", "QuantityDenominator")), "UOM denominator")
        if top <= 0 or bottom <= 0 or top % 1 or bottom % 1:
            raise MappingError("Supply positive whole-number SAP UOM numerator and denominator fields.")
        factor = top / bottom
        if factor.quantize(Decimal("0.000001")) * bottom != top:
            raise MappingError("The SAP UOM ratio cannot be stored as an exact decimal.")
        return {"factor": factor}
    if entity in {"contracts", "prices"}:
        _currency(raw.get("DocumentCurrency" if entity == "contracts" else "ConditionCurrency"), cfg)
        if entity == "prices":
            return {"price": _unit_price(raw.get("ConditionRateValue"), raw.get("ConditionQuantity"))}
    if entity == "budgets":
        source = cfg["entities"][entity].get("currency_field", "Currency")
        _currency(field(raw, source), cfg)
    if entity == "bom":
        operation = cfg["entities"][entity]
        keys = operation.get("bom_identity_fields", ["Material", "Plant", "BillOfMaterial", "BillOfMaterialVariant"])
        key = composite(*(identifier(field(raw, name), name) for name in keys))
        bom = {"version": mapped(key, maps, "bom_version")}
        if (
            operation.get("component_quantities_per_base_unit") is True
            or operation.get("constants", {}).get("bom_type") == "formula"
        ):
            return bom
        basis = operation.get("bom_base_quantity_field", "header.BOMHeaderQuantityInBaseUnit")
        base = number(field(raw, basis), "verified BOM base quantity in the parent unit")
        if base <= 0:
            raise MappingError("Supply a positive SAP BOM base quantity in the parent unit.")
        quantity = number(raw.get("BillOfMaterialItemQuantity"), "BOM component quantity")
        per_base = (quantity / base).quantize(Decimal("0.0001"))
        if per_base * base != quantity:
            raise MappingError("The SAP BOM component ratio cannot be stored exactly.")
        return {**bom, "qty_per": per_base}
    if entity == "stock":
        kind = identifier(raw.get("InventoryStockType"), "InventoryStockType")
        usable = identifier(cfg.get("usable_stock_type"), "unrestricted stock type")
        if not isinstance(raw.get("InventorySpecialStockType"), str):
            raise MappingError("Read the SAP special stock type before counting unrestricted stock.")
        if kind != usable or raw["InventorySpecialStockType"]:
            return None
        if number(raw.get("MatlWrhsStkQtyInMatlBaseUnit"), "unrestricted stock") < 0:
            raise MappingError("Reconcile negative stock before importing this SAP location.")
        return {"location_code": _location(raw, maps)}
    if entity == "open_po":
        return _open_po(raw, cfg, maps)
    if entity == "sales_orders":
        rejection = field(raw, "item.SalesDocumentRjcnReason")
        if not isinstance(rejection, str):
            raise MappingError("Read the SAP sales item rejection field.")
        return {"status": "cancelled" if rejection else "open"}
    if entity == "demand_plan":
        names = ("Product", "Plant", "PlndIndepRqmtType", "PlndIndepRqmtVersion")
        period = day(raw.get("PlndIndepRqmtPeriod"), "forecast period")
        return {"plan_no": composite(*(identifier(raw.get(k), k) for k in names), period), "period": period[:7]}
    if entity == "goods_receipts":
        return _line_receipt(raw, cfg, maps)
    if entity == "invoices":
        total = number(raw.get("InvoiceGrossAmount"), "invoice gross")
        taxes = raw.get("taxes")
        if not isinstance(taxes, list):
            raise MappingError("Read the complete SAP supplier invoice tax collection.")
        gst = sum((number(t.get("TaxAmount"), "tax amount") for t in taxes), Decimal(0))
        _currency(raw.get("DocumentCurrency"), cfg)
        return {
            "invoice_no": composite(
                identifier(raw.get("FiscalYear"), "FiscalYear"),
                identifier(raw.get("SupplierInvoice"), "SupplierInvoice"),
            ),
            "gst": gst,
            "taxable": total - gst,
            "supplier_reference": identifier(raw.get("SupplierInvoiceIDByInvcgParty"), "supplier invoice reference"),
        }
    if entity == "planned_orders":
        return {} if cfg["entities"][entity].get("fields", {}).get("line_no") else {"line_no": "header"}
    return {}


def project(entity: str, raw: dict[str, Any], spec: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any] | None:
    maps = cfg.get("maps", {})
    columns = dict(entity_import.schema(entity).columns)
    names = dict(item.split(":") for item in FIELDS[entity].split())
    names.update(spec.get("fields", {}))
    constants = spec.get("constants", {})
    if (names.keys() | constants.keys()) - columns.keys():
        raise MappingError("Use only canonical columns in the SAP field and constant mappings.")
    derived = _derived(entity, raw, cfg, maps)
    if derived is None:
        return None
    values = {key: field(raw, path) for key, path in names.items()}
    values.update(constants)
    values.update(derived)
    row = {}
    mappings = spec.get("maps", {})
    for key, value in values.items():
        if value is None or value == "":
            continue
        if key in UOM:
            value = mapped(value, maps, "uom")
        elif key in MONEY:
            value = round_money(number(value, key))
        elif key in NUMBERS:
            value = number(value, key)
        elif key in DATES:
            value = day(value, key)
        elif key in mappings:
            value = mapped(str(value).lower() if isinstance(value, bool) else value, maps, mappings[key])
        elif key in entity_import.KEYS[entity] and key != "version":
            value = identifier(value, key)
        row[key] = value
    if missing := set(entity_import.required(entity)) - row.keys():
        raise MappingError("Read or map the required SAP fields for " + ", ".join(sorted(missing)) + ".")
    if entity == "goods_receipts" and not {"po_no", "po_line_no", "received_on"} <= row.keys():
        raise MappingError("Read the SAP receipt's purchase order, item and posting date.")
    if entity == "unit_conversions" and row["from_uom"] == row["to_uom"]:
        if row["factor"] == 1:
            return None
        raise MappingError("SAP supplied a non-unit conversion for the same platform unit.")
    if entity in {"mrp_results", "erp_purchase_requests"} and row.get("basis") not in {"gross", "net"}:
        raise MappingError("Agree the source planning basis with the SAP owner before importing this feed.")
    if entity in {"mrp_results", "planned_orders", "erp_purchase_requests"}:
        _planning(entity, raw, spec, row)
    if entity == "payment_status":
        _currency(row.get("currency"), cfg)
        if row["status"] not in {"paid", "part_paid", "unpaid", "reversed", "nonpayment_clearing"}:
            raise MappingError("Map the SAP evidence for payment and nonpayment clearings.")
        if row["status"] in {"paid", "part_paid"} and not row.get("paid_on"):
            raise MappingError("Read the payment date from the verified SAP payment document.")
    return row


def _planning(entity: str, raw: dict[str, Any], spec: dict[str, Any], row: dict[str, Any]) -> None:
    planning = spec.get("planning", {})
    if entity == "mrp_results":
        row["planning_provenance"] = identifier(planning.get("provenance"), "released MRP projection provenance")
    planned_path = planning.get("planned_order")
    if planned_path and (planned := field(raw, planned_path)):
        row["planned_order"] = identifier(planned, "planned order reference")
    pr_path = planning.get("owning_pr")
    if not pr_path or not (pr := field(raw, pr_path)):
        return
    if entity != "mrp_results" or not isinstance(pr, dict) or not row.get("planned_order"):
        raise MappingError("Verify the requisition and planned order links before suppressing the SAP MRP precursor.")
    correlation = planning.get("match", {})
    comparable = {
        "qty": number(field(pr, correlation.get("qty", "")), "linked requisition quantity"),
        "need_by": day(field(pr, correlation.get("need_by", "")), "linked requisition date"),
        **{key: field(pr, correlation.get(key, "")) for key in ("item_code", "location_code", "unit", "basis")},
    }
    if any(row.get(key) != value for key, value in comparable.items()) or field(
        pr, correlation.get("active", "")
    ) != planning.get("active_value", True):
        raise MappingError(
            "The SAP requisition and the MRP requirement differ. Reconcile the plan before importing it."
        )
    row["owning_pr"] = identifier(pr.get("PurchaseRequisition"), "owning SAP requisition")
    row["owning_pr_line"] = identifier(pr.get("PurchaseRequisitionItem"), "owning SAP requisition item")
