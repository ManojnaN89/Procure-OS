"""A REST connector skeleton for a client's ERP API.

It is honest about how far it goes: it reads the connection's config, builds one GET per entity, renames the client's
fields to ours and refuses in plain words when the config is incomplete. The token is named, never kept: the config
says which company setting holds it (`org_setting`/`app_setting`), and `erp/sync.py` reads that value for us.

The connection's `config` JSON::

    {
      "base_url": "https://erp.client.example/api/v1",
      "auth": {"header": "X-Api-Key", "token_setting": "erp_api_token", "prefix": ""},
      "entities": {
        "item_master": {"path": "/items", "fields": {"ItemCode": "code", "ItemName": "name"}},
        "bom": {"path": "/boms", "fields": {}},
        "stock": {"path": "/stock", "fields": {}},
        "open_po": {"path": "/purchase-orders", "fields": {}},
        "production_plan": {"path": "/production-orders", "fields": {}}
      }
    }

An entity that also takes our documents back adds the address they are sent to and the field the ERP answers with its own
number in (default `document_no`):

    "open_po": {"path": "/purchase-orders", "post_path": "/purchase-orders", "number_field": "PONumber", "fields": {}}

Not written yet (a client's own system is needed to test against): paging, pull-by-change-since, the client's own date
and number formats, and nested answers flattened into one row. Unmapped fields keep the client's name, so an ERP that
already uses our column names needs no field map at all. The retries with backoff are the platform's (`erp/outbound.py`),
not the connector's: it makes one call and says what happened.
"""

import json
from decimal import Decimal
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from p2p.erp.base import ENTITIES, Document, ErpConnector, PostingUnsupported, PullResult, checked_at, export_timestamp

SYSTEM = "Client ERP (REST API)"
TIMEOUT = 30


class RestErp(ErpConnector):
    """One GET per entity, the client's field names mapped to ours; no live system has been talked to yet."""

    system = SYSTEM

    def __init__(
        self,
        config: dict[str, Any],
        *,
        token: str | None,
        name: str = "Client ERP",
        system: str | None = None,
    ) -> None:
        self.config = dict(config or {})
        self.token = token
        self.name = name
        if system:
            self.system = system

    # ---- the config -----------------------------------------------------------------------------------------------

    def _auth(self) -> dict[str, str]:
        auth = self.config.get("auth")
        return {str(k): str(v or "") for k, v in auth.items()} if isinstance(auth, dict) else {}

    def _endpoints(self) -> dict[str, Any]:
        entities = self.config.get("entities")
        return entities if isinstance(entities, dict) else {}

    def _endpoint(self, entity: str) -> dict[str, Any]:
        one = self._endpoints().get(entity)
        return one if isinstance(one, dict) else {}

    def _problem(self, entity: str | None = None) -> str | None:
        """Why this connection cannot be used, in one plain sentence; None when it can."""
        if not str(self.config.get("base_url") or "").strip():
            return "this API connection has no base_url: give the ERP's address in the connection's config"
        auth = self._auth()
        if not auth.get("header", "").strip():
            return "this API connection names no auth header: say which header carries the token"
        setting = auth.get("token_setting", "").strip()
        if not setting:
            return "this API connection names no setting that holds its token: a token is never kept in the row itself"
        if not self.token:
            return f"the setting {setting} holds no token: put the ERP's API token there, not in the connection"
        if entity is None and not self._endpoints():
            return "this API connection names no entity endpoints: give one path per entity in its config"
        if entity is not None and not str(self._endpoint(entity).get("path") or "").strip():
            return f"this API connection has no endpoint for {entity}: give it a path in the connection's config"
        return None

    def _url(self, entity: str) -> str:
        base = str(self.config["base_url"]).strip().rstrip("/")
        return f"{base}/{str(self._endpoint(entity)['path']).strip().lstrip('/')}"

    def _headers(self) -> dict[str, str]:
        auth = self._auth()
        return {auth["header"]: f"{auth.get('prefix', '')}{self.token or ''}", "Accept": "application/json"}

    # ---- the connector ---------------------------------------------------------------------------------------------

    def test(self) -> dict[str, Any]:
        problem = self._problem()
        if problem is not None:
            return {"ok": False, "message": problem, "checked_at": checked_at()}
        entity = next((e for e in ENTITIES if e in self._endpoints()), None)
        if entity is None:
            return {"ok": False, "message": "no supported ERP entity endpoints", "checked_at": checked_at()}
        if (problem := self._problem(entity)) is not None:
            return {"ok": False, "message": problem, "checked_at": checked_at()}
        url = self._url(entity)
        try:
            self._fetch_json(url)
        except ValueError as exc:
            return {"ok": False, "message": str(exc), "checked_at": checked_at()}
        return {
            "ok": True,
            "message": f"{self.system} answered at {url} (asking for {entity}).",
            "checked_at": checked_at(),
        }

    def pull(self, entity: str) -> PullResult:
        if entity not in ENTITIES:
            raise ValueError(f"there is no entity {entity}; the ERP sends {', '.join(ENTITIES)}")
        if self._endpoints() and not self._endpoint(entity):
            return PullResult(entity, note=f"missing: no REST endpoint for {entity}", status="missing")
        problem = self._problem(entity)
        if problem is not None:
            return PullResult(entity, note=problem, status="failed")
        try:
            answer = self._fetch_json(self._url(entity))
            metadata = answer if isinstance(answer, dict) else {}
            rows = metadata.get("rows") if metadata else answer
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError("the REST response must contain a list of rows")
            exported_at = export_timestamp(str(metadata["exported_at"])) if metadata.get("exported_at") else None
            cursor = str(metadata["cursor"]) if metadata.get("cursor") is not None else None
            return PullResult(
                entity,
                [self._row(row, self._fields(entity)) for row in rows],
                f"{len(rows)} rows from REST",
                exported_at=exported_at,
                cursor=cursor,
            )
        except ValueError as exc:
            return PullResult(entity, note=str(exc), status="failed")

    def _fields(self, entity: str) -> dict[str, str]:
        fields = self._endpoint(entity).get("fields")
        return {str(k): str(v) for k, v in fields.items()} if isinstance(fields, dict) else {}

    def _row(self, raw: dict[str, Any], fields: dict[str, str]) -> dict[str, Any]:
        """The client's row with our column names; a nested part is kept as JSON text (flattening is not written yet)."""
        return {
            fields.get(str(name), str(name)): (
                str(value)
                if isinstance(value, (Decimal, float))
                else json.dumps(value, default=str)
                if isinstance(value, (dict, list))
                else value
            )
            for name, value in raw.items()
        }

    def _fetch_json(self, url: str) -> Any:
        """The one HTTP call; a test replaces this method to answer without a server."""
        request = Request(url, headers=self._headers(), method="GET")  # noqa: S310 - the client's own address
        try:
            with urlopen(request, timeout=TIMEOUT) as answer:  # noqa: S310
                return json.loads(answer.read().decode("utf-8"), parse_float=Decimal)
        except HTTPError as exc:
            raise ValueError(f"the ERP answered {exc.code} {exc.reason} for {url}") from None
        except URLError as exc:
            raise ValueError(f"the ERP at {url} could not be reached: {exc.reason}") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError(f"the answer from {url} is not JSON") from None

    # ---- taking a document back ------------------------------------------------------------------------------------

    def _post_path(self, entity: str) -> str | None:
        path = str(self._endpoint(entity).get("post_path") or "").strip()
        return path or None

    def post(self, document: Document) -> str:
        """Send the document as JSON and keep the ERP's own number from the answer; nothing else counts as posted."""
        problem = self._problem(document.entity)
        if problem is not None:
            raise ValueError(problem)
        path = self._post_path(document.entity)
        if path is None:
            raise PostingUnsupported(
                f"this API connection has no {document.entity} post_path: give the address a document is sent to"
            )
        base = str(self.config["base_url"]).strip().rstrip("/")
        url = f"{base}/{path.lstrip('/')}"
        answer = self._send_json(
            url,
            {"number": document.number, "version": document.version, **document.payload},
        )
        if not isinstance(answer, dict):
            raise ValueError(f"the ERP's answer from {url} is not a record with its document number")
        field = str(self._endpoint(document.entity).get("number_field") or "document_no")
        number = str(answer.get(field) or "").strip()
        if not number:
            raise ValueError(f"the ERP answered {url} without its own document number in '{field}'")
        return number

    def _send_json(self, url: str, body: dict[str, Any]) -> Any:
        """The one POST; a test replaces this method to answer without a server."""
        data = json.dumps(body, default=str).encode("utf-8")
        request = Request(  # noqa: S310 - the client's own address
            url, data=data, headers={**self._headers(), "Content-Type": "application/json"}, method="POST"
        )
        try:
            with urlopen(request, timeout=TIMEOUT) as answer:  # noqa: S310
                return json.loads(answer.read().decode("utf-8"), parse_float=Decimal)
        except HTTPError as exc:
            raise ValueError(f"the ERP answered {exc.code} {exc.reason} for {url}") from None
        except URLError as exc:
            raise ValueError(f"the ERP at {url} could not be reached: {exc.reason}") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError(f"the answer from {url} is not JSON") from None
