"""Scoped SAP S/4HANA OData reads through the shared ERP connector contract."""

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, DecimalException
from email.utils import parsedate_to_datetime
from time import sleep
from typing import TYPE_CHECKING, Any, Self
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from p2p.config import Settings
from p2p.erp import entity_import, external_ref, sap_mapping
from p2p.erp.base import ENTITIES, Document, ErpConnector, PostingUnsupported, PullResult, checked_at, export_timestamp

if TYPE_CHECKING:
    from p2p.erp.sap_posting import VerifiedOrder

DRIVER = "sap_s4hana"
SYSTEM = "SAP S/4HANA"
HUB_HOST = "sandbox.api.sap.com"

# Transport limits are operational safeguards, not company decision rules.
READ_ATTEMPTS = 3
MAX_RETRY_WAIT = 30
MAX_READ_PAGES = 10000
TRANSIENT = {408, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class ReadEvidence:
    status: int
    fields: tuple[str, ...]
    continuation: bool


class SapError(ValueError):
    """A safe message with no URL, response body or request headers."""


class SapUnavailable(SapError):
    """The configured service does not expose this read."""


def _https(value: Any) -> httpx.URL:
    try:
        url = httpx.URL(value if isinstance(value, str) else "")
        if (
            url.scheme != "https"
            or not url.host
            or url.userinfo
            or url.fragment
            or not _safe_path(unquote(urlsplit(str(url)).path))
        ):
            raise ValueError
    except (httpx.InvalidURL, ValueError):
        raise SapError("Use a valid HTTPS SAP service address.") from None
    return url


def _safe_path(path: str) -> bool:
    return not any(part in {".", ".."} for part in path.split("/")) and not re.search(r"[\\%\x00-\x20]", path)


def _origin(url: httpx.URL) -> tuple[str, str, int]:
    return url.scheme, url.host, url.port or 443


def _config_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SapError(f"Supply a SAP {label} configuration object.")
    return value


def _no_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower().replace("-", "").replace("_", "") in {
                "apikey",
                "authorization",
                "password",
                "token",
                "csrftoken",
                "cookie",
                "clientsecret",
                "headers",
            }:
                raise SapError("Keep SAP credentials in the runtime settings.")
            _no_secrets(item)
    elif isinstance(value, list):
        for item in value:
            _no_secrets(item)
    elif isinstance(value, str) and re.search(
        r"(?:[?&](?:api[_-]?key|(?:access_)?token|password|sig(?:nature)?)=|https://[^/\s]+@)", value, re.I
    ):
        raise SapError("Keep SAP credentials in the runtime settings.")


def source_identity(config: dict[str, Any]) -> str:
    _no_secrets(config)
    base = _https(config.get("base_url"))
    profile = config.get("profile")
    if profile not in ("sandbox", "test"):
        raise SapError("Set the SAP environment profile to sandbox or test.")
    if base.query or (base.host == HUB_HOST) != (profile == "sandbox"):
        raise SapError("Use the Hub sandbox address for sandbox and a separate authorized address for test.")
    if profile == "sandbox" and _origin(base) != ("https", HUB_HOST, 443):
        raise SapError("Use the SAP Hub HTTPS sandbox origin.")
    if config.get("api_key_header", "APIKey") not in ("APIKey", "X-API-Key"):
        raise SapError("Use the API key header advertised by the SAP Hub operation.")
    scope = _config_object(config.get("scope"), "source scope")
    for key in ("system", "edition", "client"):
        sap_mapping.identifier(scope.get(key), f"source {key}")
    if profile == "test":
        if not re.fullmatch(r"\d{3}", scope["client"]):
            raise SapError("Configure the three-digit SAP client.")
        if not scope.get("organisation"):
            raise SapError("Configure the authorized SAP organizational scope.")
    operations = _config_object(config.get("entities"), "feed")
    if not operations or operations.keys() - set(ENTITIES):
        raise SapError("Configure one or more canonical SAP feeds.")
    filters = {}
    for entity, raw in operations.items():
        spec = _config_object(raw, "operation")
        if (
            not isinstance(spec.get("service"), str)
            or not isinstance(spec.get("collection"), str)
            or spec.get("version") not in (2, 4)
        ):
            raise SapError("Configure the service path, collection and OData version for each SAP feed.")
        scope_filter = spec.get("filter")
        if profile == "test":
            sap_mapping.identifier(scope_filter, "organizational feed filter")
        elif scope_filter is not None and not isinstance(scope_filter, str):
            raise SapError("Configure a text SAP feed filter.")
        filters[entity] = [scope_filter, spec.get("service"), spec.get("collection"), spec.get("version")]
    identity = json.dumps([profile, str(base).rstrip("/"), scope, filters], sort_keys=True)
    return f"sap:{profile}:{hashlib.sha256(identity.encode()).hexdigest()}"


def _credential(
    config: dict[str, Any], source: str, tenant: str | None, settings: Settings
) -> tuple[dict[str, str], tuple[str, str] | None]:
    binding = f"{tenant}/{source}"
    if tenant and config["profile"] == "sandbox" and settings.sap_sandbox_source == binding:
        if settings.sap_sandbox_api_key:
            return {config.get("api_key_header", "APIKey"): settings.sap_sandbox_api_key}, None
    if tenant and config["profile"] == "test" and settings.sap_test_source == binding:
        if settings.sap_test_bearer_token:
            return {"Authorization": f"Bearer {settings.sap_test_bearer_token}"}, None
        if settings.sap_test_user and settings.sap_test_password:
            return {}, (settings.sap_test_user, settings.sap_test_password)
    raise SapError("Set the SAP credentials and their tenant/source binding in the runtime settings.")


def _retry_wait(response: httpx.Response) -> float:
    raw = response.headers.get("Retry-After")
    if raw is None:
        return 0
    try:
        if raw.isascii() and raw.isdecimal():
            return min(int(raw), MAX_RETRY_WAIT + 1)
        retry_at = parsedate_to_datetime(raw)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        return max(0, (retry_at - datetime.now(UTC)).total_seconds())
    except (ValueError, OverflowError):
        return 0


def _response_error(status: int) -> SapError:
    if status in {401, 403}:
        return SapError("SAP refused access. Ask your SAP administrator to check the credentials and permission.")
    if status in {404, 405, 501}:
        return SapUnavailable("Ask your SAP administrator to enable the operation or check Hub Try Out coverage.")
    if status == 429:
        return SapError("SAP limited the request rate. Retry the sync after the SAP limit clears.")
    return SapError("SAP could not complete the request. Check the configured operation and retry.")


def payload(response: httpx.Response) -> dict[str, Any]:
    try:
        return _config_object(json.loads(response.content, parse_float=Decimal), "OData response")
    except (ValueError, UnicodeError):
        raise SapError("SAP sent malformed JSON. Check the configured operation.") from None


class SapSession:
    """Keep credentials and navigation within one service and disable redirects."""

    def __init__(self, erp: "SapErp", service: str, version: int) -> None:
        if version not in (2, 4) or not isinstance(service, str):
            raise SapError("Configure the SAP OData service path and protocol version.")
        if not re.fullmatch(r"[A-Za-z0-9_.;=/-]+", service.strip("/")) or not _safe_path(service):
            raise SapError("Configure a relative SAP OData service path.")
        self.erp = erp
        self.root = _https(f"{str(erp.base).rstrip('/')}/{service.strip('/')}/")
        self.version = version
        self.source_at: datetime | None = None
        headers, auth = _credential(erp.config, erp.source, erp.tenant, erp.settings)
        self.client = httpx.Client(
            transport=erp.transport,
            auth=auth,
            headers={"Accept": "application/json", **headers},
            follow_redirects=False,
            trust_env=False,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: Any) -> None:
        self.client.close()

    def link(self, link: str, parent: httpx.URL) -> httpx.URL:
        try:
            parsed = urlsplit(link)
            if not _safe_path(unquote(parsed.path)) or link.startswith(("//", "\\")):
                raise ValueError
            url = _https(urljoin(str(parent), link))
        except (ValueError, SapError):
            raise SapError("SAP returned an invalid page link. Check the operation and retry the feed.") from None
        root = self.root.path
        if _origin(url) != _origin(self.root) or not url.path.startswith(root):
            raise SapError("SAP returned a page outside the configured service. Check the operation and retry.")
        if self.erp.config["profile"] == "test":
            client = self.erp.config["scope"]["client"]
            queries = url.params.get_list("sap-client")
            if queries and queries != [client]:
                raise SapError("SAP returned a page in another SAP client. Check the service configuration.")
            if not queries:
                url = url.copy_merge_params({"sap-client": client})
        return url

    def endpoint(self, operation: str, params: dict[str, str] | None = None) -> httpx.URL:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", operation):
            raise SapError("Configure a valid SAP collection name.")
        url = self.link(operation, self.root)
        return url.copy_merge_params(params or {})

    def read(self, url: httpx.URL, *, headers: dict[str, str] | None = None) -> httpx.Response:
        for attempt in range(READ_ATTEMPTS):
            try:
                response = self.client.get(url, headers=headers)
            except (httpx.HTTPError, ValueError):
                if attempt + 1 == READ_ATTEMPTS:
                    raise SapError("SAP could not be reached. Check the service connection and retry.") from None
                continue
            if response.is_success:
                return response
            if response.status_code not in TRANSIENT or attempt + 1 == READ_ATTEMPTS:
                raise _response_error(response.status_code)
            wait = _retry_wait(response)
            if wait > MAX_RETRY_WAIT:
                raise _response_error(response.status_code)
            if wait:
                sleep(wait)
        raise SapError("Retry the SAP read.")

    def _collection(self, data: Any) -> tuple[list[dict[str, Any]], str | None]:
        block = _config_object(data, "collection")
        rows = block.get("results" if self.version == 2 else "value")
        next_link = block.get("__next" if self.version == 2 else "@odata.nextLink")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise SapError("SAP sent an incomplete collection. Check its OData version and retry.")
        if next_link is not None and (not isinstance(next_link, str) or not next_link.strip()):
            raise SapError("SAP sent an invalid continuation. Check the service and retry.")
        return rows, next_link

    def pages(
        self, start: httpx.URL, *, navigation: bool = False, timestamp_header: str | None = None
    ) -> Iterator[tuple[dict[str, Any], httpx.URL]]:
        url = start
        visited: set[httpx.URL] = set()
        while True:
            normalized = url.copy_with(query=httpx.QueryParams(sorted(url.params.multi_items())).__str__().encode())
            if normalized in visited:
                raise SapError("SAP repeated a page. Check the operation and retry the feed.")
            if len(visited) >= MAX_READ_PAGES:
                raise SapError("SAP exceeded the page limit. Narrow the operation's scope before retrying.")
            visited.add(normalized)
            try:
                response = self.read(url)
                data = payload(response)
            except SapUnavailable:
                if len(visited) == 1 and not navigation:
                    raise
                raise SapError("A required SAP page is unavailable. Check the service and retry the feed.") from None
            if timestamp_header:
                self._observe_timestamp(response, timestamp_header)
            rows, link = self._collection(data.get("d") if self.version == 2 else data)
            if self.erp.observe_read:
                self.erp.observe_read(
                    ReadEvidence(
                        response.status_code,
                        tuple(
                            sorted(
                                {
                                    key
                                    for row in rows
                                    for key in row
                                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,95}", key) and not key.startswith("__")
                                }
                            )
                        ),
                        link is not None,
                    )
                )
            yield from ((row, url) for row in rows)
            if link is None:
                break
            url = self.link(link, url)
            if scope_filter := start.params.get("$filter"):
                if url.path != start.path or url.params.get_list("$filter") not in ([], [scope_filter]):
                    raise SapError("SAP changed the feed filter during paging. Check the service and retry.")
                if "$filter" not in url.params:
                    url = url.copy_merge_params({"$filter": scope_filter})

    def _observe_timestamp(self, response: httpx.Response, header: str) -> None:
        try:
            value = response.headers.get(header, "")
            try:
                stamp = export_timestamp(value)
            except ValueError:
                stamp = parsedate_to_datetime(value)
                if stamp.utcoffset() is None:
                    raise ValueError from None
        except (ValueError, TypeError, OverflowError):
            raise SapError("SAP omitted a valid snapshot timestamp. Check the source timestamp mapping.") from None
        if self.source_at is not None and self.source_at != stamp:
            raise SapError("SAP changed the snapshot timestamp during paging. Retry the feed.")
        self.source_at = stamp

    def children(self, row: dict[str, Any], name: str, parent: httpx.URL) -> list[tuple[dict[str, Any], httpx.URL]]:
        data = row.get(name)
        if self.version == 2:
            if isinstance(data, dict) and "__deferred" in data:
                deferred = _config_object(data["__deferred"], "deferred navigation")
                return list(
                    self.pages(
                        self.link(sap_mapping.identifier(deferred.get("uri"), "navigation URL"), parent),
                        navigation=True,
                    )
                )
            if isinstance(data, dict) and "results" not in data and "__next" not in data:
                return [(data, parent)]
            rows, link = self._collection(data)
        else:
            if isinstance(data, dict):
                return [(data, parent)]
            rows, link = self._collection({"value": data, "@odata.nextLink": row.get(f"{name}@odata.nextLink")})
        result = [(child, parent) for child in rows]
        if link is not None:
            result.extend(self.pages(self.link(link, parent), navigation=True))
        return result

    def enrich(self, row: dict[str, Any], parent: httpx.URL, nav: dict[str, Any]) -> list[dict[str, Any]]:
        rows = [dict(row)]
        for alias, options in nav.items():
            spec = _config_object(options, "navigation")
            name = sap_mapping.identifier(spec.get("name"), "navigation")
            keep = _config_object(spec.get("where", {}), "navigation filter")
            found = [
                self.enrich(child, url, _config_object(spec.get("nav", {}), "navigation"))
                for child, url in self.children(row, name, parent)
                if all(child.get(key) == value for key, value in keep.items())
            ]
            children = [value for group in found for value in group]
            kind = spec.get("mode", "one")
            if kind == "many":
                if not children and spec.get("required") is True:
                    raise SapError("A parent record has no required SAP navigation rows.")
                rows = [{**one, alias: child} for one in rows for child in children]
            elif kind == "all":
                rows = [{**one, alias: children} for one in rows]
            elif kind in {"one", "optional"} and (len(children) == 1 or kind == "optional" and not children):
                rows = [{**one, alias: children[0] if children else {}} for one in rows]
            else:
                raise SapError("Check that the SAP navigation returns the required single record.")
        return rows


class SapErp(ErpConnector):
    """Read configured, complete snapshots. SAP feed activation is explicit per edition and source."""

    system = SYSTEM

    def __init__(
        self,
        config: dict[str, Any],
        *,
        settings: Settings,
        tenant: str | None,
        name: str = SYSTEM,
        transport: httpx.BaseTransport | None = None,
        observe_read: Callable[[ReadEvidence], None] | None = None,
    ) -> None:
        self.config = config
        self.settings = settings
        self.tenant = tenant
        self.name = name
        self.transport = transport
        self.observe_read = observe_read
        self.source = source_identity(config)
        self.base = _https(config["base_url"])
        self.posting_problem = self._posting_problem()

    def _posting_problem(self) -> str | None:
        if self.config["profile"] == "sandbox":
            return "The SAP Hub sandbox is read-only. Use an authorized non-production SAP system to post orders."
        posting = self.config.get("posting")
        if not isinstance(posting, dict) or posting.get("enabled") is not True:
            return "SAP purchase order posting is disabled. Confirm the test system and enable its posting profile."
        return None

    def test(self) -> dict[str, Any]:
        entity = self.config.get("test_entity", next(iter(self.config["entities"])))
        result = self.pull(entity)
        return {"ok": result.status == "complete", "message": result.note, "checked_at": checked_at()}

    def pull(self, entity: str) -> PullResult:
        if entity not in ENTITIES:
            return PullResult(entity, note="Choose a canonical SAP feed.", status="failed")
        label = entity.replace("_", " ")
        spec = self.config["entities"].get(entity)
        if spec is None:
            return PullResult(
                entity,
                note=f"No SAP operation is enabled for {label}. Configure its source or fallback.",
                status="missing",
            )
        try:
            rows, observed_at = self._pull(entity, spec)
            timestamp = spec.get("exported_at")
            return PullResult(
                entity,
                rows,
                f"SAP returned {len(rows)} rows for {label}.",
                exported_at=export_timestamp(timestamp) if timestamp else observed_at,
            )
        except SapUnavailable as exc:
            return PullResult(entity, note=f"SAP {label} is unavailable. {exc}", status="missing")
        except (SapError, sap_mapping.MappingError, external_ref.ExternalRefError) as exc:
            return PullResult(entity, note=f"SAP {label} could not be read. {exc}", status="failed")
        except (ValueError, KeyError, TypeError, AttributeError, DecimalException, OverflowError):
            return PullResult(
                entity,
                note=f"SAP {label} could not be read. Check the feed mapping and response fields.",
                status="failed",
            )

    def _pull(self, entity: str, spec: dict[str, Any]) -> tuple[list[dict[str, Any]], datetime | None]:
        timestamp_header = spec.get("source_timestamp_header")
        if timestamp_header and (
            not isinstance(timestamp_header, str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", timestamp_header)
            or timestamp_header.lower()
            in {"authorization", "cookie", "set-cookie", "x-csrf-token", "apikey", "x-api-key"}
            or spec.get("exported_at")
        ):
            raise SapError("Configure one agreed SAP snapshot timestamp source.")
        with SapSession(self, spec["service"], spec["version"]) as session:
            params = {f"${key}": spec[key] for key in ("filter", "expand", "orderby", "select") if spec.get(key)}
            url = session.endpoint(spec["collection"], params)
            rows: dict[str, dict[str, Any]] = {}
            stock_batches: set[tuple[str, str, str, str]] = set()
            stock_locations: dict[str, tuple[str, str, str]] = {}
            config = {**self.config, "receipt_namespace": self.source}
            navigation = _config_object(spec.get("nav", {}), "navigation")
            for raw, page in session.pages(url, timestamp_header=timestamp_header):
                for joined in session.enrich(raw, page, navigation):
                    row = sap_mapping.project(entity, joined, spec, config)
                    if row is None:
                        continue
                    key = (
                        external_ref.sap_po_line_key(row) if entity == "open_po" else entity_import.key_for(entity, row)
                    )
                    if entity == "stock":
                        location = (
                            str(joined["Material"]),
                            str(joined["Plant"]),
                            str(joined["StorageLocation"]),
                        )
                        raw_batch = (*location, str(joined.get("Batch") or ""))
                        if raw_batch in stock_batches:
                            raise SapError(
                                "Several SAP records share a platform key and stock batch. Reconcile the stock scope."
                            )
                        stock_batches.add(raw_batch)
                        if key in rows:
                            stored = rows[key]
                            if stored["uom"] != row["uom"] or stock_locations[key] != location:
                                raise SapError("Several SAP stock locations or units map to one platform stock key.")
                            stored["qty"] += row["qty"]
                            continue
                        stock_locations[key] = location
                    if key in rows:
                        raise SapError(
                            "Several SAP records share a platform key. Narrow the source scope or reconcile the records."
                        )
                    rows[key] = row
            return list(rows.values()), session.source_at

    def post(self, document: Document) -> str:
        return self.post_order(document)

    def post_order(
        self,
        document: Document,
        *,
        reconcile_only: bool = False,
        before_create: Callable[[], None] | None = None,
    ) -> str:
        return self.verify_posting(document, reconcile_only=reconcile_only, before_create=before_create).number

    def verify_posting(
        self,
        document: Document,
        *,
        reconcile_only: bool,
        before_create: Callable[[], None] | None = None,
    ) -> "VerifiedOrder":
        from p2p.erp.sap_posting import post_order

        if self.posting_problem or document.entity != "po":
            raise PostingUnsupported(self.posting_problem or "SAP posting supports approved purchase orders.")
        return post_order(self, document, reconcile_only=reconcile_only, before_create=before_create)
