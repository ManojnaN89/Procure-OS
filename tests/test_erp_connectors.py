"""The ground for a real connector: the folder drop the client's export lands in, the REST skeleton, and the morning run.

Given the Apex ERP export the generator writes, when a company's connection is a folder drop, then the folder connector
hands the sync exactly the rows the simulated ERP would, and the company ends up with the same items, bills of
materials, stock, open orders and plan. The REST connector is a skeleton with no live system: it refuses an incomplete
config in one plain sentence and builds the request from a complete one (the HTTP call is replaced in the test). A
folder-drop or API connection gets one morning job; the simulated ERP never does.
"""

import csv
import uuid
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.erp import jobs, sync
from p2p.erp.base import ENTITIES
from p2p.erp.folder import FolderErp
from p2p.erp.rest import RestErp
from p2p.erp.simulated import SimulatedErp, read_rows
from p2p.platform import routing, tenants, users, worker
from p2p.platform.sod import user

APEX = Path(__file__).parents[1] / "data" / "datasets" / "apex-v1" / "erp"
PASSWORD = "correct horse battery"


def apex_export() -> Path:
    if not (APEX / "items.csv").is_file():
        pytest.skip("the Apex dataset is not generated: run python -I datagen/generator/company_profile.py apex")
    return APEX


class Shop:
    """A company ready for the Apex export: its categories, its plant, its two suppliers and an administrator."""

    def __init__(self) -> None:
        self.slug = "c" + uuid.uuid4().hex[:8]
        assert tenants.create_tenant(self.slug, load_reference=False).ok
        self.db = Session(routing.engine_for(self.slug))
        self.db.execute(
            text(
                "insert into location (code, name, is_stock_location, gstin, state_code) "
                "values ('PLT-CKN', 'Chakan plant', true, '27AAACA1234A1Z5', 'MH')"
            )
        )
        for code, name in (("FGM", "Finished goods"), ("PKG", "Packing"), ("RAW", "Raw materials")):
            self.db.execute(text("insert into item_category (code, name) values (:c, :n)"), {"c": code, "n": name})
        for code, name, gstin in (
            ("SUP-001", "Sahyadri Castings", "27AABCU9603R1ZM"),
            ("SUP-002", "Deccan Bearings", "27AABCU9603R1ZN"),
        ):
            self.db.execute(
                text(
                    "insert into supplier (code, legal_name, gstin, state_code, gst_reg_type, status) "
                    "values (:c, :n, :g, '27', 'regular', 'active')"
                ),
                {"c": code, "n": name, "g": gstin},
            )
        self.db.commit()
        self.admin = users.create_user(
            self.slug, f"admin{uuid.uuid4().hex[:6]}@example.com", PASSWORD, "Admin Person", "Admin"
        )

    def connect(self, kind: str, **config: Any) -> int:
        self.connection = sync.set_connection(
            self.db, user(self.admin), tenant=self.slug, kind=kind, config=config, name="Apex Pumps ERP"
        )
        return self.connection

    def sync(self, **kwargs: Any) -> dict[str, Any]:
        return sync.sync(self.db, user(self.admin), connection_id=self.connection, **kwargs)

    def rates(self) -> None:
        """The GST rates the platform's own master keeps: the ERP sends none (the demo imports masters first)."""
        self.db.execute(text("update item set gst_rate_before = 18, gst_rate_after = 18"))
        self.db.commit()


@pytest.fixture
def shop(control_db: str) -> Iterator[Shop]:
    made = Shop()
    yield made
    made.db.close()
    routing.clear_engine_cache()


def test_the_folder_connector_sends_what_the_simulated_erp_sends() -> None:
    folder = apex_export()
    dropped, simulated = FolderErp(folder), SimulatedErp(folder)
    answer = dropped.test()
    assert answer["ok"] is True
    for name in ("items.csv", "bom.csv", "stock_on_hand.csv", "open_pos.csv", "production_plan.csv"):
        assert name in answer["message"]
    assert SimulatedErp(folder / "not-there").test()["ok"] is False
    for entity in ENTITIES:
        assert dropped.pull(entity).rows == simulated.pull(entity).rows, entity
    # a missing file is an empty pull with a note the sync records as a refusal, never a crash
    missing = FolderErp(folder / "not-there").pull("stock")
    assert missing.rows == [] and missing.note.startswith("missing: ")


def test_a_folder_drop_fills_the_company_through_the_usual_sync(shop: Shop) -> None:
    folder = apex_export()
    shop.connect("sftp", folder=str(folder))
    taken = shop.sync(entities=["item_master"])
    assert taken["counts"]["item_master"]["rejected"] == 0
    shop.rates()
    result = shop.sync(trigger="folder drop")
    assert {e: c["rejected"] for e, c in result["counts"].items()} == dict.fromkeys(ENTITIES, 0)
    assert result["last_sync_at"] is not None
    # every row the export holds is in the company, as the simulated ERP would leave it
    assert shop.db.execute(text("select count(*) from item")).scalar() == len(read_rows(folder / "items.csv"))
    with (folder / "bom.csv").open(encoding="utf-8", newline="") as f:
        assert shop.db.execute(text("select count(*) from bom_line")).scalar() == len(list(csv.DictReader(f)))
    with (folder / "open_pos.csv").open(encoding="utf-8", newline="") as f:
        sent_orders = {row["po_no"] for row in csv.DictReader(f)}
    assert set(shop.db.execute(text("select no from po")).scalars()) == sent_orders
    assert shop.db.execute(text("select count(*) from production_order")).scalar() == 2
    # and the run log is the same log: one record per row sent
    sent_rows = sum(len(read_rows(folder / name)) for name in ("items.csv", "bom.csv", "stock_on_hand.csv"))
    sent_rows += len(sent_orders) + 2
    assert len(sync.run_detail(shop.db, result["run_id"])["records"]) == sent_rows
    assert shop.db.execute(text("select source from demand_import order by id desc limit 1")).scalar() == "ERP (sftp)"


def test_the_rest_skeleton_refuses_an_incomplete_config_in_one_sentence() -> None:
    assert "no base_url" in (RestErp({}, token=None).test()["message"])
    no_header = RestErp({"base_url": "https://erp.example/api"}, token=None).test()
    assert no_header["ok"] is False and "no auth header" in no_header["message"]
    no_setting = RestErp({"base_url": "https://erp.example/api", "auth": {"header": "X-Api-Key"}}, token=None).test()
    assert "no setting that holds its token" in no_setting["message"]
    no_token = RestErp(
        {"base_url": "https://erp.example/api", "auth": {"header": "X-Api-Key", "token_setting": "erp_api_token"}},
        token=None,
    ).test()
    assert "erp_api_token holds no token" in no_token["message"]
    no_endpoints = RestErp(
        {
            "base_url": "https://erp.example/api",
            "auth": {"header": "X-Api-Key", "token_setting": "erp_api_token"},
        },
        token="tok",
    ).test()
    assert "no entity endpoints" in no_endpoints["message"]
    partial = RestErp(
        {
            "base_url": "https://erp.example/api",
            "auth": {"header": "X-Api-Key", "token_setting": "erp_api_token"},
            "entities": {"item_master": {"path": "/items"}},
        },
        token="tok",
    )
    with pytest.raises(ValueError, match="no endpoint for bom"):
        partial.pull("bom")


def test_the_rest_skeleton_builds_the_request_and_maps_the_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    config = {
        "base_url": "https://erp.client.example/api/v1/",
        "auth": {"header": "X-Api-Key", "token_setting": "erp_api_token", "prefix": ""},
        "entities": {
            "item_master": {"path": "/items", "fields": {"ItemCode": "code", "ItemName": "name"}},
        },
    }
    seen: list[Any] = []

    class Answer:
        def read(self) -> bytes:
            return b'[{"ItemCode": "RM-06", "ItemName": "Bearing 6206", "Weight": 1.5}, "not a row"]'

        def __enter__(self) -> "Answer":
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

    def fake_urlopen(request: Any, timeout: int | None = None) -> Answer:
        seen.append(request)
        return Answer()

    monkeypatch.setattr("p2p.erp.rest.urlopen", fake_urlopen)
    erp = RestErp(config, token="tok123")
    answer = erp.test()
    assert answer["ok"] is True and "https://erp.client.example/api/v1/items" in answer["message"]
    pulled = erp.pull("item_master")
    assert pulled.rows == [{"code": "RM-06", "name": "Bearing 6206", "Weight": 1.5}]
    request = seen[-1]
    assert request.full_url == "https://erp.client.example/api/v1/items"
    assert {k.lower(): v for k, v in request.header_items()}["x-api-key"] == "tok123"
    # an answer that is not a list of rows is refused in words, not half-read
    monkeypatch.setattr("p2p.erp.rest.urlopen", lambda request, timeout=None: _Object())
    with pytest.raises(ValueError, match="not a list of rows"):
        erp.pull("item_master")


class _Object:
    """An answer holding one JSON object instead of a list (a client's error page, most likely)."""

    def read(self) -> bytes:
        return b'{"error": "not found"}'

    def __enter__(self) -> "_Object":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def test_the_sync_chooses_the_connector_by_kind(shop: Shop) -> None:
    folder = apex_export()
    simulated = sync._connector(  # noqa: SLF001 - the choice itself is what this checks
        shop.db, {"kind": "simulated", "name": "Apex", "system": "SAP", "config": {"dataset": str(folder.parent)}}
    )
    assert isinstance(simulated, SimulatedErp)
    dropped = sync._connector(
        shop.db, {"kind": "sftp", "name": "Apex", "system": "SAP", "config": {"folder": str(folder)}}
    )
    assert isinstance(dropped, FolderErp)
    api = sync._connector(
        shop.db,
        {
            "kind": "api",
            "name": "Apex",
            "system": "SAP",
            "config": {
                "base_url": "https://erp.example/api",
                "auth": {"header": "X-Api-Key", "token_setting": "erp_api_token"},
            },
        },
    )
    assert isinstance(api, RestErp) and api.token is None
    with pytest.raises(sync.ErpError, match="no connector is written for a magic ERP yet"):
        sync._connector(shop.db, {"kind": "magic", "name": "?", "system": "?", "config": {}})


def test_a_folder_connection_gets_one_morning_run_and_the_simulated_one_none(shop: Shop) -> None:
    simulated = sync.ensure_connection(shop.db, user(shop.admin), slug=shop.slug)
    assert jobs.schedule(shop.db, shop.slug, simulated) is None
    assert _queued(shop.slug) == []
    assert sync.connections(shop.db)[0]["kind"] == "simulated"

    dropped = shop.connect("sftp", folder=str(apex_export()))
    assert [row["kind"] for row in sync.connections(shop.db)] == ["sftp"]
    assert [row["simulated"] for row in sync.connections(shop.db)] == [False]
    queued = _queued(shop.slug)
    assert len(queued) == 1 and queued[0][0] == jobs.JOB and queued[0][1] == {"connection_id": dropped}
    # queueing again while it waits changes nothing
    assert jobs.schedule(shop.db, shop.slug, dropped) is None
    assert len(_queued(shop.slug)) == 1
    # the morning it is due, it runs once and leaves the next morning's job waiting
    due = queued[0][2]
    assert worker.run_once(now=due, tenant=shop.slug) == 1
    runs = shop.db.execute(text("select trigger, status from erp_sync_run")).all()
    assert [tuple(r) for r in runs] == [("schedule", "done")]
    waiting = _queued(shop.slug)
    assert len(waiting) == 1 and waiting[0][1] == {"connection_id": dropped}
    assert waiting[0][2] == jobs.next_run(due)
    assert worker.run_once(now=due, tenant=shop.slug) == 0


def test_the_morning_run_leaves_an_api_with_a_broken_config_in_the_log(shop: Shop) -> None:
    shop.connect("api", base_url="https://erp.example/api")  # the connection itself queues its first morning
    worker.run_once(now=_queued(shop.slug)[0][2], tenant=shop.slug)
    latest = sync.list_runs(shop.db)[0]
    assert latest["trigger"] == "schedule"
    records = sync.run_detail(shop.db, int(latest["id"]))["records"]
    assert {r["entity"] for r in records} == set(ENTITIES)
    assert all(r["outcome"] == "rejected" for r in records)
    assert all("no auth header" in str(r["reason"]) for r in records)


def test_the_command_line_points_the_connection_and_syncs_it(shop: Shop, capsys: pytest.CaptureFixture[str]) -> None:
    from p2p import cli

    assert cli.main(["erp", "connect", shop.slug, "--kind", "sftp", "--folder", str(apex_export())]) == 0
    assert "is now a sftp ERP one" in capsys.readouterr().out
    assert [row["kind"] for row in sync.connections(shop.db)] == ["sftp"]
    assert len(_queued(shop.slug)) == 1
    assert cli.main(["erp", "sync", shop.slug, "--entity", "item_master"]) == 0
    said = capsys.readouterr().out
    assert f"item_master {len(read_rows(apex_export() / 'items.csv'))} loaded, 0 updated, 0 rejected" in said
    assert shop.db.execute(text("select count(*) from item")).scalar() > 0
    assert cli.main(["erp", "schedule", shop.slug]) == 0
    assert "nothing to queue" in capsys.readouterr().out
    assert cli.main(["erp", "connect", shop.slug, "--kind", "sftp"]) == 1  # a folder connection needs its folder


def _queued(slug: str) -> list[tuple[str, dict[str, Any], datetime]]:
    with tenants.control_engine().begin() as c:
        rows = c.execute(
            text("select kind, payload, run_at from job where tenant_slug = :t and status = 'queued' order by id"),
            {"t": slug},
        ).all()
    return [(str(r[0]), dict(r[1]), r[2]) for r in rows]
