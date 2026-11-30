"""Scoped Odoo JSON-2 connector for the Community feed and purchase-order add-on."""

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx

from p2p.config import get_settings
from p2p.erp.base import ENTITIES, Document, ErpConnector, PullResult, checked_at, export_timestamp


def source_config(config: dict[str, Any]) -> dict[str, Any]:
    """Only accept public source coordinates and operational options into the audited connection record."""
    if config.keys() - {
        "driver",
        "url",
        "database",
        "company_id",
        "enabled_entities",
        "page_size",
        "baseline",
        "external_system",
        "mrp_demand_entities",
        "checkpoint_generation",
    }:
        raise ValueError(
            "Use only Odoo source and feed settings in the connection. Put credentials in the owner settings."
        )
    url = config.get("url")
    database = config.get("database")
    company = config.get("company_id")
    if not isinstance(url, str) or not isinstance(database, str) or type(company) is not int or company < 1:
        raise ValueError("Set the Odoo URL, database and numeric company ID before connecting.")
    try:
        parsed = urlsplit(url)
        loopback = parsed.hostname in {"127.0.0.1", "::1", "localhost"}
        port = parsed.port
    except ValueError:
        raise ValueError("The Odoo URL is invalid.") from None
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
        or (parsed.scheme != "https" and not (parsed.scheme == "http" and loopback))
        or port == 0
        or not database
        or not all(c.isalnum() or c in "_-" for c in database)
    ):
        raise ValueError("Use an Odoo HTTPS origin or a loopback HTTP origin and a valid database name.")
    url = url.rstrip("/")
    for name in ("enabled_entities", "mrp_demand_entities"):
        values = config.get(name)
        if values is not None and (
            not isinstance(values, list) or not values or any(entity not in ENTITIES for entity in values)
        ):
            raise ValueError("Choose valid Odoo feeds for the connection.")
    size = config.get("page_size", 200)
    if type(size) is not int or not 1 <= size <= 1000:
        raise ValueError("Choose an Odoo page size between 1 and 1000.")
    baseline = config.get("baseline", "")
    if not isinstance(baseline, str) or (baseline and not baseline.replace("-", "").isalnum()):
        raise ValueError("Use a short Odoo rebaseline identifier made of letters, digits or hyphens.")
    scope = json.dumps([url, database, company], separators=(",", ":"))
    return {
        **config,
        "url": url,
        "enabled_entities": config.get("enabled_entities") or list(ENTITIES),
        "external_system": f"erp:odoo:{hashlib.sha256(scope.encode()).hexdigest()}",
        "page_size": size,
    }


class OdooError(ValueError):
    def __init__(self, message: str, *, missing: bool = False) -> None:
        super().__init__(message)
        self.missing = missing


class OdooErp(ErpConnector):
    system = "Odoo"
    incremental = True

    def __init__(
        self,
        config: dict[str, Any],
        *,
        tenant: str | None,
        name: str = "Odoo",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        settings = get_settings()
        values = source_config(config)
        if (
            not settings.odoo_api_key
            or not tenant
            or tenant != settings.odoo_tenant
            or values["url"] != settings.odoo_url.rstrip("/")
            or values["database"] != settings.odoo_database
            or str(values["company_id"]) != settings.odoo_company_id
        ):
            raise ValueError("Set the owner’s Odoo credential and authorize this tenant, URL, database and company.")
        self.name = name
        self._url = values["url"]
        self._database = values["database"]
        self._company = values["company_id"]
        self._key = settings.odoo_api_key
        self._size = values["page_size"]
        self._tenant = tenant
        self._transport = transport

    def _call(self, method: str, action: str, **params: Any) -> dict[str, Any]:
        try:
            with httpx.Client(
                transport=self._transport,
                follow_redirects=False,
                trust_env=False,
                headers={"Authorization": f"Bearer {self._key}", "X-Odoo-Database": self._database},
            ) as client:
                reply = client.post(
                    f"{self._url}/json/2/p2p.bridge/{method}", json={"company_id": self._company, **params}
                )
        except httpx.TimeoutException:
            raise OdooError(f"Odoo timed out during {action}. Check that Odoo is running, then try again.") from None
        except httpx.HTTPError:
            raise OdooError(
                f"Odoo could not be reached during {action}. Check the connection, then try again."
            ) from None
        if reply.status_code == 401:
            raise OdooError("Odoo refused the integration login. Check the owner's Odoo credential.")
        if reply.status_code == 403:
            raise OdooError(f"Odoo refused access during {action}. Check the company and integration permissions.")
        if reply.status_code == 404:
            raise OdooError(
                f"Odoo could not find the service for {action}. Check the database and add-on.", missing=True
            )
        if reply.status_code != 200:
            raise OdooError(f"Odoo could not finish {action}. Review the source data and try again.")
        try:
            answer = reply.json(parse_float=Decimal)
        except ValueError:
            raise OdooError(f"Odoo sent an invalid answer during {action}. Check the installed add-on.") from None
        if (
            not isinstance(answer, dict)
            or answer.get("database") != self._database
            or answer.get("company_id") != self._company
        ):
            raise OdooError(f"Odoo returned the wrong database or company during {action}. Check the source scope.")
        return answer

    def test(self) -> dict[str, Any]:
        try:
            answer = self._call("probe", "the connection test")
            if answer.get("ok") is not True or set(answer.get("entities") or ()) != set(ENTITIES):
                raise OdooError("Odoo could not read all required feeds. Check the company and installed add-on.")
        except (OdooError, TypeError) as exc:
            message = str(exc) if isinstance(exc, OdooError) else "Odoo returned an invalid feed list."
            return {"ok": False, "message": message, "checked_at": checked_at()}
        return {"ok": True, "message": "Odoo can read the company and its feeds.", "checked_at": checked_at()}

    def pull(self, entity: str) -> PullResult:
        return self.pull_since(entity, None)

    def pull_since(self, entity: str, cursor: str | None) -> PullResult:
        if entity not in ENTITIES:
            return PullResult(entity, status="missing", note="Odoo does not have that feed.")
        try:
            rows, revision, observed_at = self._pages(entity, cursor)
        except OdooError as exc:
            return PullResult(entity, status="missing" if exc.missing else "failed", note=str(exc))
        return PullResult(entity, rows=rows, cursor=revision, exported_at=observed_at)

    def _pages(self, entity: str, cursor: str | None) -> tuple[list[dict[str, Any]], str, datetime | None]:
        label = entity.replace("_", " ")
        rows: list[dict[str, Any]] = []
        boundary = None
        stamp = None
        total = None
        position = ""
        while True:
            answer = self._call(
                "feed_page",
                f"the {label} feed",
                entity=entity,
                after=cursor,
                upper=boundary,
                position=position,
                limit=self._size,
            )
            if answer.get("error") == "cursor":
                raise OdooError(
                    f"The Odoo {label} cursor expired or belongs to another source. Rebaseline the connection."
                )
            if answer.get("error") == "missing":
                raise OdooError(f"The Odoo {label} feed is unavailable. Check the installed modules.", missing=True)
            if answer.get("error") == "ambiguous":
                raise OdooError(f"Odoo has conflicting rows in the {label} feed. Reconcile their keys or line details.")
            if answer.get("error") == "removed":
                raise OdooError(
                    f"Odoo removed a row from the {label} feed without sending a terminal state. Restore or reconcile it."
                )
            candidate, page, done = answer.get("upper"), answer.get("rows"), answer.get("done")
            count, page_total = answer.get("count"), answer.get("total")
            observed_at = answer.get("snapshot_at")
            if (
                answer.get("entity") != entity
                or not isinstance(candidate, str)
                or not candidate
                or not isinstance(page, list)
                or len(page) > self._size
                or type(done) is not bool
                or type(page_total) is not int
                or page_total < 0
                or (boundary is not None and (candidate != boundary or observed_at != stamp or page_total != total))
                or (not done and len(page) != self._size)
                or type(count) is not int
                or count != len(page)
                or len(rows) + count > page_total
                or done != (len(rows) + count == page_total)
            ):
                raise OdooError(f"Odoo could not send all the {label} changes. Check Odoo, then sync again.")
            boundary, stamp, total = candidate, observed_at, page_total
            for entry in page:
                if (
                    not isinstance(entry, dict)
                    or not isinstance(entry.get("key"), str)
                    or entry["key"] <= position
                    or not isinstance(entry.get("row"), dict)
                    or any(
                        value is not None and type(value) not in (str, int, bool, Decimal)
                        for value in entry["row"].values()
                    )
                ):
                    raise OdooError(f"Odoo sent an invalid row or page position for {label}. Check the add-on.")
                position = entry["key"]
                rows.append(
                    {key: str(value) if isinstance(value, Decimal) else value for key, value in entry["row"].items()}
                )
            if done:
                try:
                    return rows, candidate, export_timestamp(stamp) if stamp is not None else None
                except (ValueError, TypeError):
                    raise OdooError(f"Odoo sent an invalid snapshot date for {label}.") from None

    def post(self, document: Document) -> str:
        snapshot = document.payload.get("document")
        if document.entity != "po" or not isinstance(snapshot, dict) or document.version < 1:
            raise ValueError("Odoo needs the approved purchase order version.")
        params = {"tenant": self._tenant, "number": document.number, "version": document.version, "document": snapshot}
        action = "purchase order handoff"
        answer = self._call("lookup_po", action, **params)
        if answer.get("status") == "absent":
            self._call("mirror_po", action, **params)
            answer = self._call("lookup_po", action, **params)
        number = answer.get("number")
        if answer.get("status") == "matched" and isinstance(number, str) and number.strip():
            return number
        if answer.get("status") in ("conflict", "unsafe"):
            raise ValueError(
                "The Odoo purchase order differs from its approved version or has activity. Review the mirror."
            )
        raise ValueError("Odoo could not confirm and read back the purchase order. Check the mappings and try again.")
