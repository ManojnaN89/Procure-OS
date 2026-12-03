"""Microsoft Dynamics 365 OData v4 feeds and approved purchase order handoff."""

import hashlib
import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from time import sleep
from typing import Any
from uuid import UUID

import httpx
from cryptography.fernet import InvalidToken

from p2p.erp import entity_import, sap_mapping
from p2p.erp.base import Document, ErpConnector, PostingUnsupported, PullResult, checked_at, export_timestamp
from p2p.erp.sap import MAX_READ_PAGES, MAX_RETRY_WAIT, READ_ATTEMPTS, _retry_wait
from p2p.platform import crypto

DRIVER = "dynamics365"
SYSTEM = "Microsoft Dynamics 365"
SOURCE_PREFIX = "erp:dynamics365:"
CREDENTIAL_FIELD = "_sealed_client_secret"
ROOTS = {"finance_operations": "/data", "dataverse": "/api/data/v9.2"}
FIELDS = {
    "item_master": (
        "ReleasedProductsV2",
        "code:ItemNumber name:ProductName category_code:ProductGroupId base_uom:InventoryUnitSymbol "
        "purchase_uom:PurchaseUnitSymbol kind:ProductType",
    ),
    "supplier_master": ("VendorsV2", "code:VendorAccountNumber legal_name:VendorOrganizationName"),
    "erp_purchase_requests": (
        "PurchaseRequisitionLines",
        "pr_no:PurchaseRequisitionNumber line_no:LineNumber item_code:ItemNumber qty:RequestedPurchaseQuantity "
        "unit:PurchaseUnitSymbol need_by:RequestedDate location_code:ReceivingSiteId status:RequisitionStatus",
    ),
    "open_po": (
        "PurchaseOrderLines",
        "po_no:PurchaseOrderNumber source_line:LineNumber item_code:ItemNumber qty:OrderedPurchaseQuantity "
        "uom:PurchaseUnitSymbol price:PurchasePrice promised_date:ConfirmedDeliveryDate location_code:ReceivingSiteId",
    ),
    "po_headers": (
        "PurchaseOrderHeadersV2",
        "po_no:PurchaseOrderNumber supplier_code:OrderVendorAccountNumber status:DocumentApprovalStatus "
        "order_state:PurchaseOrderStatus",
    ),
    "goods_receipts": (
        "ProductReceiptLines",
        "erp_receipt_no:ProductReceiptNumber erp_line:ProductReceiptLineNumber po_no:PurchaseOrderNumber "
        "po_line_no:PurchaseOrderLineNumber received_on:ProductReceiptDate qty_received:ReceivedPurchaseQuantity "
        "receipt_item:ItemNumber receipt_uom:PurchaseUnitSymbol",
    ),
    "invoices": (
        "VendorInvoiceHeaders",
        "supplier_code:InvoiceVendorAccountNumber invoice_no:InvoiceNumber invoice_date:InvoiceDate "
        "po_no:PurchaseOrderNumber taxable:InvoiceNetAmount gst:InvoiceSalesTaxAmount total:InvoiceAmount "
        "currency:CurrencyCode status:InvoiceStatus",
    ),
}
ENTITIES = tuple(entity for entity in FIELDS if entity != "po_headers")
DATES = {"need_by", "promised_date", "received_on", "invoice_date"}
STATUSES = {
    "erp_purchase_requests": {"Approved": "open", "Cancelled": "cancelled", "Canceled": "cancelled"},
    "po_headers": {"Confirmed": "acknowledged"},
}


def _digest(*values: Any) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _name(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value) is not None


def _object(value: Any, keys: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() - keys:
        raise ValueError(f"Check the Dynamics {label} settings. Keep credentials out of the connection config.")
    return value


def source_config(config: dict[str, Any]) -> dict[str, Any]:
    """Validate the public profile before the connection service stores or audits it."""
    _object(
        config,
        {
            "driver",
            "api",
            "resource_url",
            "tenant_id",
            "client_id",
            "company",
            "company_field",
            "modified_field",
            "entities",
            "post_action",
            "enabled_entities",
            "checkpoint_generation",
        },
        "connection",
    )
    api = config.get("api", "finance_operations")
    if not isinstance(api, str) or api not in ROOTS:
        raise ValueError("Choose finance_operations or dataverse for the Dynamics API.")
    try:
        url = httpx.URL(config.get("resource_url", ""))
        directory = str(UUID(config.get("tenant_id", "")))
        client = str(UUID(config.get("client_id", "")))
        if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment or url.path != "/":
            raise ValueError
    except (httpx.InvalidURL, TypeError, ValueError, AttributeError):
        raise ValueError("Enter the Entra tenant and client IDs and the HTTPS Dynamics environment origin.") from None
    company = config.get("company")
    company_field = config.get("company_field", "dataAreaId")
    modified_field = config.get("modified_field", "modifiedon")
    if not isinstance(company, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", company):
        raise ValueError("Enter one Dynamics legal entity code.")
    if not _name(company_field) or not _name(modified_field):
        raise ValueError("Use OData property names for the Dynamics company and modified date fields.")
    action = config.get("post_action")
    if action is not None and not _name(action):
        raise ValueError("Use a Dynamics OData action or collection name for purchase order posting.")
    specs = _object(config.get("entities", {}), set(FIELDS), "feeds")
    enabled = config.get("enabled_entities", list(ENTITIES))
    if not isinstance(enabled, list) or not enabled or any(entity not in ENTITIES for entity in enabled):
        raise ValueError("Choose supported Dynamics feeds to sync.")
    used = set(enabled) | ({"po_headers"} if "open_po" in enabled else set())
    feeds = {}
    for entity in sorted(used):
        collection, defaults = FIELDS[entity]
        spec = _object(specs.get(entity, {}), {"collection", "fields", "statuses"}, "feed")
        fields = dict(key.split(":") for key in defaults.split())
        extra = {
            "open_po": {"source_line"},
            "goods_receipts": {"receipt_item", "receipt_uom"},
        }.get(entity, set())
        known = set(fields) if entity == "po_headers" else {key for key, _ in entity_import.schema(entity).columns}
        if entity == "goods_receipts":
            known.remove("reverses")
        if api == "dataverse" and ("collection" not in spec or "fields" not in spec):
            raise ValueError("Set the collection and property names for each enabled Dataverse feed.")
        overrides = _object(spec.get("fields", {}), known | extra, "field mapping")
        fields = {**(fields if api == "finance_operations" else {}), **overrides}
        collection = spec.get("collection", collection)
        statuses = spec.get("statuses", STATUSES.get(entity, {}))
        if not _name(collection) or any(not _name(value) for value in fields.values()):
            raise ValueError("Use OData identifiers for Dynamics collections and mapped properties.")
        if not isinstance(statuses, dict) or any(not isinstance(value, str) for value in statuses.values()):
            raise ValueError("Map Dynamics status values to platform status words.")
        if entity in {"open_po", "po_headers"} and not ({"po_no", *extra} <= fields.keys()):
            raise ValueError("Map the Dynamics order number and native line number.")
        feeds[entity] = {"collection": collection, "fields": fields, "statuses": statuses}
    return {
        "driver": DRIVER, "api": api, "resource_url": str(url).rstrip("/"), "tenant_id": directory, "client_id": client,
        "company": company, "company_field": company_field, "modified_field": modified_field, "entities": feeds,
        "enabled_entities": list(dict.fromkeys(enabled)), "post_action": action,
        "checkpoint_generation": _digest(company_field, modified_field, feeds),
    }  # fmt: skip


def source_identity(config: dict[str, Any]) -> str:
    return SOURCE_PREFIX + _digest(config["resource_url"], config["api"], config["company"].casefold())


def _credential_binding(config: dict[str, Any]) -> tuple[Any, ...]:
    # A change of tenant, app, environment or legal entity must be provisioned separately.
    return source_identity(config), config["tenant_id"], config["client_id"]


def stored_config(config: dict[str, Any], before: dict[str, Any], secret: str | None) -> dict[str, Any]:
    """Keep the encrypted value in private connection config, separate from the audited profile."""
    if secret is None:
        if before.get(CREDENTIAL_FIELD) and _credential_binding(config) == _credential_binding(before):
            return {**config, CREDENTIAL_FIELD: before[CREDENTIAL_FIELD]}
        return config
    if not secret.strip():
        raise ValueError("Enter the Entra client secret value.")
    try:
        return {**config, CREDENTIAL_FIELD: crypto.encrypt(secret)}
    except (RuntimeError, ValueError):
        raise ValueError("Set the platform encryption key before saving the Dynamics credential.") from None


def load_secret(config: dict[str, Any]) -> str:
    sealed = config.get(CREDENTIAL_FIELD)
    if not sealed:
        raise ValueError("Ask the connection owner to enter the Dynamics client secret.")
    try:
        return crypto.decrypt(sealed)
    except (InvalidToken, RuntimeError, ValueError):
        raise ValueError(
            "The Dynamics credential could not be opened. Ask the connection owner to replace it."
        ) from None


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _line_number(value: Any) -> int | None:
    try:
        number = Decimal(str(value))
        if number.is_finite() and 0 < number <= 2147483647 and number == number.to_integral_value():
            return int(number)
    except InvalidOperation:
        pass
    return None


class DynamicsErp(ErpConnector):
    system = SYSTEM
    incremental = True

    def __init__(
        self,
        config: dict[str, Any],
        *,
        secret: str,
        tenant: str | None,
        name: str = SYSTEM,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = source_config(config)
        self.name = name
        self._transport = transport
        self._secret = secret
        self._tenant = tenant
        self._token: str | None = None
        self._root = self.config["resource_url"] + ROOTS[self.config["api"]]
        self.posting_problem = None if self.config["post_action"] else "Dynamics purchase order posting is disabled."

    def _client(self) -> httpx.Client:
        return httpx.Client(transport=self._transport, timeout=30, follow_redirects=False, trust_env=False)

    def _authenticate(self, client: httpx.Client) -> str:
        directory = self.config["tenant_id"]
        answer = self._request(
            client, "POST", f"https://login.microsoftonline.com/{directory}/oauth2/v2.0/token",
            authenticate=False, data={
                "grant_type": "client_credentials", "client_id": self.config["client_id"],
                "client_secret": self._secret, "scope": self.config["resource_url"] + "/.default",
            },
        )  # fmt: skip
        token = answer.get("access_token")
        if not isinstance(token, str) or not token or not re.fullmatch(r"[!-~]+", token):
            raise ValueError("Microsoft Entra did not return a valid access token.")
        return token

    def _request(
        self, client: httpx.Client, method: str, url: str | httpx.URL, *, authenticate: bool = True, **kwargs: Any
    ) -> dict[str, Any]:
        refreshed = False
        throttled = 0
        while True:
            headers = {"Accept": "application/json"}
            if authenticate:
                if self._token is None:
                    self._token = self._authenticate(client)
                headers.update(Authorization=f"Bearer {self._token}", **{"OData-Version": "4.0"})
            try:
                response = client.request(method, url, headers=headers, **kwargs)
            except (httpx.HTTPError, ValueError):
                raise ValueError("Dynamics or Microsoft Entra could not be reached. Check the connection.") from None
            if authenticate and response.status_code == 401 and not refreshed:
                self._token = None
                refreshed = True
                continue
            if response.status_code == 429:
                throttled += 1
                wait = _retry_wait(response)
                if throttled >= READ_ATTEMPTS or wait > MAX_RETRY_WAIT:
                    raise ValueError(
                        "Dynamics or Microsoft Entra is limiting requests. Try again after the limit clears."
                    )
                if wait:
                    sleep(wait)
                continue
            if not response.is_success:
                target = "Dynamics" if authenticate else "Microsoft Entra"
                if response.status_code in {401, 403}:
                    raise ValueError(f"{target} refused access. Check the app credential and its permissions.")
                raise ValueError(f"{target} returned HTTP {response.status_code}. Check the configured operation.")
            try:
                answer = response.json(parse_float=Decimal)
            except ValueError:
                raise ValueError("Dynamics or Microsoft Entra returned an invalid JSON response.") from None
            if not isinstance(answer, dict):
                raise ValueError("Dynamics or Microsoft Entra returned an invalid record.")
            return answer

    def _read(
        self,
        client: httpx.Client,
        entity: str,
        *,
        after: str | None = None,
        order: str | None = None,
        probe: bool = False,
    ) -> list[dict[str, Any]]:
        spec = self.config["entities"][entity]
        company, company_field = self.config["company"], self.config["company_field"]
        filters = [f"{company_field} eq {_literal(company)}"]
        if after is not None:
            filters.append(f"{self.config['modified_field']} ge {after}")
        if order is not None:
            filters.append(f"{spec['fields']['po_no']} eq {_literal(order)}")
        params = {"$filter": " and ".join(filters)}
        if order is None and not probe:
            params["$orderby"] = self.config["modified_field"] + " asc"
        if self.config["api"] == "finance_operations":
            params["cross-company"] = "true"
        if probe:
            params["$top"] = "1"
        start = httpx.URL(f"{self._root}/{spec['collection']}", params=params)
        url = start
        seen: set[httpx.URL] = set()
        result: list[dict[str, Any]] = []
        while True:
            normalized = url.copy_with(params=sorted(url.params.multi_items()))
            if normalized in seen or len(seen) >= MAX_READ_PAGES:
                raise ValueError("Dynamics returned a repeated page or exceeded the page limit.")
            seen.add(normalized)
            page = self._request(client, "GET", url)
            rows = page.get("value")
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError("Dynamics did not return an OData collection.")
            if any(str(row.get(company_field) or "").casefold() != company.casefold() for row in rows):
                raise ValueError("Dynamics returned a row outside the configured legal entity.")
            if order is not None and any(row.get(spec["fields"]["po_no"]) != order for row in rows):
                raise ValueError("Dynamics returned a row outside the requested purchase order.")
            result.extend(rows)
            link = page.get("@odata.nextLink")
            if link is None or probe:
                return result
            if not isinstance(link, str) or not link.strip():
                raise ValueError("Dynamics returned an invalid page link.")
            try:
                url = url.join(link)
            except (httpx.InvalidURL, ValueError):
                raise ValueError("Dynamics returned an invalid page link.") from None
            if (
                (url.scheme, url.host, url.port, url.path) != (start.scheme, start.host, start.port, start.path)
                or url.userinfo
                or url.fragment
                or any(url.params.get_list(key) not in ([], [value]) for key, value in params.items())
            ):
                raise ValueError("Dynamics returned a page outside the configured feed or filter.")

    def test(self) -> dict[str, Any]:
        try:
            with self._client() as client:
                for entity in self.config["entities"]:
                    self._read(client, entity, probe=True)
        except ValueError as exc:
            return {"ok": False, "message": str(exc), "checked_at": checked_at()}
        return {"ok": True, "message": "Dynamics can read the configured feeds.", "checked_at": checked_at()}

    def _stamp(self, value: Any) -> datetime:
        try:
            return export_timestamp(str(value)).astimezone(UTC)
        except (ValueError, OverflowError):
            raise ValueError(
                "Dynamics sent a missing or invalid modified date. Check the delta field mapping."
            ) from None

    def _project(self, entity: str, raw: dict[str, Any]) -> dict[str, Any]:
        spec = self.config["entities"][entity]
        projected = {}
        for field, native in spec["fields"].items():
            value = raw.get(native)
            if type(value) not in (str, int, bool, Decimal):
                continue
            if field in DATES and isinstance(value, str) and "T" in value:
                try:
                    value = export_timestamp(value).date().isoformat()
                except ValueError:
                    pass  # Let the canonical row importer report the bad business date.
            if field == "status":
                value = spec["statuses"].get(str(value), value)
            if entity == "item_master" and field == "kind":
                value = {"Item": "goods", "Service": "service"}.get(str(value), value)
            if field in {"source_line", "po_line_no"}:
                value = _line_number(value)
            projected[field] = str(value) if isinstance(value, Decimal) else value
        if entity == "goods_receipts" and projected.get("erp_receipt_no") and projected.get("po_no"):
            projected["erp_receipt_no"] = sap_mapping.composite(
                source_identity(self.config), str(projected["po_no"]), str(projected["erp_receipt_no"])
            )
        return projected

    def _order_rows(
        self, client: httpx.Client, headers: list[dict[str, Any]], lines: list[dict[str, Any]], *, delta: bool
    ) -> list[dict[str, Any]]:
        head_key = self.config["entities"]["po_headers"]["fields"]["po_no"]
        line_key = self.config["entities"]["open_po"]["fields"]["po_no"]
        if delta:
            changed = {
                str(row[key])
                for feed, key in ((headers, head_key), (lines, line_key))
                for row in feed
                if isinstance(row.get(key), str) and row[key]
            }
            headers = [row for row in headers if not isinstance(row.get(head_key), str) or not row[head_key]]
            lines = [row for row in lines if not isinstance(row.get(line_key), str) or not row[line_key]]
            for order in sorted(changed):
                headers.extend(self._read(client, "po_headers", order=order) or [{head_key: order}])
                lines.extend(self._read(client, "open_po", order=order))
        parents: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for raw in headers:
            row = self._project("po_headers", raw)
            parents[str(row.get("po_no") or "")].append(row)
        result = []
        used = set()
        for raw in lines:
            line = self._project("open_po", raw)
            key = str(line.get("po_no") or "")
            found = parents.get(key, [])
            header = dict(found[0]) if key and len(found) == 1 else {}
            status = header.pop("status", None)
            state = header.pop("order_state", None)
            if state and state not in {"Backorder", "OpenOrder", "open"}:
                status = state
            result.append({**header, **line, "status": status or "confirmation missing"})
            if key:
                used.add(key)
        for key, group in parents.items():
            if key not in used:
                result.extend(group)
        return result

    def pull(self, entity: str) -> PullResult:
        return self.pull_since(entity, None)

    def _changes(
        self, client: httpx.Client, entity: str, cursor: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        boundary = self._stamp(cursor) if cursor is not None else None
        after = boundary.isoformat().replace("+00:00", "Z") if boundary is not None else None
        rows = self._read(client, entity, after=after)
        stamps = [self._stamp(row.get(self.config["modified_field"])) for row in rows]
        if boundary is not None and any(stamp < boundary for stamp in stamps):
            raise ValueError("Dynamics returned changes older than the requested checkpoint.")
        high = max(stamps, default=boundary)
        return rows, high.isoformat() if high is not None else None

    def pull_since(self, entity: str, cursor: str | None) -> PullResult:
        if entity not in self.config["enabled_entities"]:
            return PullResult(entity, status="missing", note="That Dynamics feed is not enabled.")
        next_cursor: str | None
        try:
            with self._client() as client:
                if entity == "open_po":
                    boundaries = json.loads(cursor) if cursor is not None else {}
                    if not isinstance(boundaries, dict):
                        raise ValueError("Dynamics has an invalid purchase order checkpoint.")
                    raw, lines_at = self._changes(client, entity, boundaries.get("lines"))
                    headers, headers_at = self._changes(client, "po_headers", boundaries.get("headers"))
                    rows = self._order_rows(client, headers, raw, delta=cursor is not None)
                    next_cursor = json.dumps({"lines": lines_at, "headers": headers_at})
                else:
                    raw, next_cursor = self._changes(client, entity, cursor)
                    rows = [self._project(entity, row) for row in raw]
        except ValueError as exc:
            return PullResult(entity, status="failed", note=str(exc))
        return PullResult(entity, rows, f"Dynamics returned {len(rows)} rows.", cursor=next_cursor)

    def post(self, document: Document) -> str:
        if self.posting_problem or document.entity != "po":
            raise PostingUnsupported(self.posting_problem or "Dynamics posting supports purchase orders.")
        if not self._tenant:
            raise ValueError("Dynamics posting needs a ProcureOS company.")
        snapshot = document.payload.get("document")
        if not isinstance(snapshot, dict) or not snapshot.get("lines") or not document.number or document.version < 1:
            raise ValueError("Dynamics needs the approved purchase order version with its lines.")
        company = self.config["company"]
        key = _digest(self._tenant, company.casefold(), document.number, document.version)
        body = {
            "Company": company, "IdempotencyKey": key, "PlatformOrderNumber": document.number,
            "PlatformVersion": document.version, "OrderSnapshot": json.dumps(snapshot, default=str, sort_keys=True),
        }  # fmt: skip
        with self._client() as client:
            result = self._request(client, "POST", f"{self._root}/{self.config['post_action']}", json=body)
        number = result.get("PurchaseOrderNumber")
        if result.get("IdempotencyKey") != key or not isinstance(number, str) or not number.strip():
            raise ValueError("Dynamics did not confirm the purchase order with its own order number.")
        return number.strip()
