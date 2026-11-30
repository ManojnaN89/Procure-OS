"""The Autopilot replay dataset (apex-replay-v1, spec planning/specs/autopilot-step2-replay-spec.md section 2): every file
of the spec with its header, the planted cases' figures to the paisa, the same bytes from two runs, and checks that catch
a dataset that breaks a rule. Files only: no database."""

import copy
import csv
import importlib.util
import json
import shutil
import sys
from collections.abc import Callable
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "datagen" / "generator"
if "company_profile" not in sys.modules:
    _spec = importlib.util.spec_from_file_location("company_profile", GENERATOR / "company_profile.py")
    assert _spec and _spec.loader
    _module = importlib.util.module_from_spec(_spec)
    sys.modules["company_profile"] = _module
    _spec.loader.exec_module(_module)
gen: Any = sys.modules["company_profile"]
import replay_data as rd  # noqa: E402  (company_profile puts the generator folder on the path)


@pytest.fixture(scope="module")
def profile() -> Any:
    return gen.CompanyProfile.named("apex")


@pytest.fixture(scope="module")
def dataset(tmp_path_factory: pytest.TempPathFactory, profile: Any) -> Path:
    out = tmp_path_factory.mktemp("replay") / "apex-replay-v1"
    rd.build(profile, out)
    return out


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _write(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def _contract_prices(out: Path) -> dict[str, Decimal]:
    """The contract prices in force (a draft revision is not)."""
    rows = _rows(out / "master" / "price_record.csv")
    return {r["item_code"]: Decimal(r["price"]) for r in rows if r["contract_code"] and r["status"] == "active"}


def _planted(out: Path) -> dict[str, dict[str, str]]:
    return {r["id"]: r for r in _rows(out / "replay" / "planted.csv")}


def _pr_lines(out: Path, refs: str) -> list[dict[str, str]]:
    """The ERP requisition lines a planted case names, from the day folders."""
    wanted = {tuple(ref.split(":")[1:]) for ref in refs.split(";")}
    return [
        r
        for p in sorted((out / "replay" / "erp").glob("*/erp_pr.csv"))
        for r in _rows(p)
        if (r["pr_no"], r["line_no"]) in wanted
    ]


def test_the_replay_dataset_is_as_designed(dataset: Path, profile: Any) -> None:
    assert rd.problems(dataset, profile) == []


def test_every_replay_file_of_the_spec_is_there_with_its_header(dataset: Path) -> None:
    for name, header in rd.REPLAY_FILES.items():
        with (dataset / "replay" / f"{name}.csv").open(encoding="utf-8") as f:
            assert f.readline().rstrip("\n") == header, name
    days = _rows(dataset / "replay" / "erp_export.csv")
    assert len(days) == 91 and days[0]["day"] == "2026-09-01" and days[-1]["day"] == "2026-11-30"
    first = dataset / "replay" / "erp" / "2026-09-01"
    assert sorted(p.stem for p in first.glob("*.csv")) == sorted(rd.ERP_FILES)
    assert (dataset / "master" / "stock_opening.csv").exists()
    assert {r["as_of"] for r in _rows(dataset / "master" / "stock_opening.csv")} == {"2025-12-01"}


def test_two_runs_write_the_same_bytes(dataset: Path, profile: Any, tmp_path: Path) -> None:
    again = tmp_path / "again"

    rd.build(profile, again)

    manifest = json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["dataset_hash"] == rd.dataset_hash(dataset) == rd.dataset_hash(again)
    assert (again / "manifest.json").read_bytes() == (dataset / "manifest.json").read_bytes()


def test_the_limit_cases_come_out_at_the_limit_and_a_paisa_over(dataset: Path) -> None:
    planted = _planted(dataset)
    contract = _contract_prices(dataset)
    lim1 = _pr_lines(dataset, planted["P-LIM-1"]["refs"])
    assert sum(Decimal(r["qty"]) * contract[r["item_code"]] for r in lim1) == Decimal("50000.00")

    (lim2,) = _pr_lines(dataset, planted["P-LIM-2"]["refs"])
    paid = [r for r in _rows(dataset / "history" / "po_line.csv") if r["item_code"] == lim2["item_code"]]
    assert [r["unit_price"] for r in paid] == ["500.0001"]
    assert (Decimal(lim2["qty"]) * Decimal("500.0001")).quantize(Decimal("0.01")) == Decimal("50000.01")

    book = _rows(dataset / "replay" / "quote_book.csv")
    for pid, value in (("P-LIM-3", "50000.00"), ("P-LIM-3B", "50000.01")):
        day = planted[pid]["date"]
        (line,) = _pr_lines(dataset, planted[pid]["refs"])
        low = min(Decimal(r["unit_price"]) for r in book if r["item_code"] == "RM-08" and r["valid_from"] == day)
        assert (Decimal(line["qty"]) * low).quantize(Decimal("0.01")) == Decimal(value), pid


def test_the_daily_caps_stop_the_twenty_first_order_and_the_one_past_five_lakh(dataset: Path) -> None:
    planted = _planted(dataset)
    contract = _contract_prices(dataset)
    cap1 = _pr_lines(dataset, planted["P-CAP-1"]["refs"])
    cap2 = _pr_lines(dataset, planted["P-CAP-2"]["refs"])
    values = [Decimal(r["qty"]) * contract[r["item_code"]] for r in cap2]

    assert len(cap1) == 22 and len({r["item_code"] for r in cap1}) == 22
    assert values == [Decimal("50000.00")] * 11 and sum(values[:10]) == Decimal("500000.00")
    assert planted["P-CAP-1"]["expected"] == planted["P-CAP-2"]["expected"] == "daily_cap"


def test_freshness_is_exactly_48_hours_for_one_monday_and_stale_for_the_other(dataset: Path) -> None:
    when = {r["day"]: r["arrives_at"] for r in _rows(dataset / "replay" / "erp_export.csv")}

    def age(saturday: str, monday: str) -> float:
        return (
            datetime.fromisoformat(f"{monday}T05:30:00+05:30") - datetime.fromisoformat(when[saturday])
        ).total_seconds() / 3600

    assert when["2026-09-27"] == "" and age("2026-09-26", "2026-09-28") == 48
    assert when["2026-11-01"] == "" and age("2026-10-31", "2026-11-02") == 48.5
    assert when["2026-11-02"] == "2026-11-02T09:30:00+05:30"


def test_policy_alt_changes_only_the_limit_the_caps_the_price_check_and_freshness(dataset: Path) -> None:
    policy = {r["key"]: r["value"] for r in _rows(dataset / "replay" / "policy.csv")}
    alt = {r["key"]: r["value"] for r in _rows(dataset / "replay" / "policy-alt.csv")}

    assert policy["autopilot_limit"] == "50000.00" and alt["autopilot_limit"] == "100000.00"
    assert {k for k in policy if policy[k] != alt[k]} == {
        "autopilot_limit",
        "daily_cap_count",
        "daily_cap_value",
        "price_check_pct",
        "freshness_hours",
    }


def test_the_replay_leaves_the_company_profile_as_it_is(profile: Any) -> None:
    before = copy.deepcopy(profile.data)

    derived = rd.replay_profile(profile)

    assert profile.data == before
    assert derived["history"]["start"] == "2025-12-01" and profile["history"]["start"] == "2025-11-01"
    assert derived.dataset == "apex-replay-v1" and profile.dataset == "apex-v1"


def test_the_erps_requisitions_are_bought_as_asked(dataset: Path) -> None:
    rows = [r for p in (dataset / "replay" / "erp").glob("*/erp_pr.csv") for r in _rows(p)]

    assert rows and {r["basis"] for r in rows} == {"net"}


def _on_time(out: Path, supplier: str) -> tuple[int, int]:
    heads = {p["no"] for p in _rows(out / "history" / "po.csv") if p["supplier_code"] == supplier}
    due = {ln["po_no"]: ln["promised_date"] for ln in _rows(out / "history" / "po_line.csv") if ln["po_no"] in heads}
    gates = [
        g["gate_entry_at"][:10] <= due[g["po_no"]]
        for g in _rows(out / "history" / "goods_receipt.csv")
        if g["po_no"] in heads
    ]
    return sum(gates), len(gates)


def test_the_route_edges_are_89_90_91_days_and_80_against_79_8_percent_on_time(dataset: Path) -> None:
    planted = _planted(dataset)
    po = {p["no"]: p for p in _rows(dataset / "history" / "po.csv")}
    last = {}
    for ln in _rows(dataset / "history" / "po_line.csv"):
        last[ln["item_code"]] = max(last.get(ln["item_code"], ""), po[ln["po_no"]]["created_at"][:10])

    for pid, item, days in (("P-RTE-3", "TL-01", 89), ("P-RTE-4", "TL-02", 90), ("P-RTE-5", "TL-03", 91)):
        gap = datetime.fromisoformat(planted[pid]["date"]) - datetime.fromisoformat(last[item])
        assert gap.days == days, pid
    assert _on_time(dataset, "SUP-012") == (4, 4)
    assert _on_time(dataset, "SUP-013") == (8, 10)
    assert _on_time(dataset, "SUP-014") == (79, 99)


def test_the_tier_edges_and_the_stock_edges_come_out_exactly(dataset: Path) -> None:
    planted = _planted(dataset)
    book = _rows(dataset / "replay" / "quote_book.csv")
    for pid, value in (
        ("P-TIER-2", "100000.00"),
        ("P-TIER-3", "100000.01"),
        ("P-TIER-4", "500000.00"),
        ("P-TIER-5", "500000.01"),
    ):
        (line,) = _pr_lines(dataset, planted[pid]["refs"])
        day = planted[pid]["date"]
        live = [
            Decimal(r["unit_price"])
            for r in book
            if r["item_code"] == line["item_code"] and r["valid_from"] <= day <= r["valid_to"]
        ]
        taxable = (Decimal(line["qty"]) * min(live)).quantize(Decimal("0.01"), ROUND_HALF_UP)
        half = (taxable * 18 / 200).quantize(Decimal("0.01"), ROUND_HALF_UP)  # 18% within Maharashtra: CGST and SGST
        assert taxable + 2 * half == Decimal(value), pid  # the tiers judge the total with GST
    (tier1,) = _pr_lines(dataset, planted["P-TIER-1"]["refs"])
    assert Decimal(tier1["qty"]) * Decimal("1000.0001") == Decimal("100000.01")
    stock = {r["item_code"]: Decimal(r["qty"]) for r in _rows(dataset / "master" / "stock_opening.csv")}
    moved = _rows(dataset / "history" / "stock_movement.csv")
    for r in moved:
        stock[r["item_code"]] += Decimal(r["qty"]) * (1 if r["type"] == "receipt" else -1)
    assert stock["ST-01"] == 30 and stock["ST-02"] == 30 and stock["ST-07"] == 10 and stock["ST-08"] == 11
    assert planted["P-STK-1"]["refs"].count(";") == 0 and planted["P-STK-3"]["refs"].count(";") == 1


def _gross_requisition(out: Path) -> None:
    path = next(p for p in sorted((out / "replay" / "erp").glob("*/erp_pr.csv")) if _rows(p))
    rows = _rows(path)
    rows[0]["basis"] = "gross"
    _write(path, rows)


def _more_rm02(out: Path) -> None:
    refs = _planted(out)["P-LIM-1"]["refs"]
    pr = refs.split(";")[1].split(":")[1]
    for path in (out / "replay" / "erp").glob("*/erp_pr.csv"):
        rows = _rows(path)
        if any(r["pr_no"] == pr for r in rows):
            for r in rows:
                if r["pr_no"] == pr and r["item_code"] == "RM-02":
                    r["qty"] = "51"
            _write(path, rows)


def _real_email(out: Path) -> None:
    path = out / "replay" / "manual_request.csv"
    rows = _rows(path)
    rows[0]["note"] = "ask stores@apexpumps.com first"
    _write(path, rows)


def _real_pan(out: Path) -> None:
    path = out / "replay" / "manual_request.csv"
    rows = _rows(path)
    rows[0]["note"] = "dealer PAN ABCDE1234F"
    _write(path, rows)


def _plan_build_as_order(out: Path) -> None:
    folder = next(p.parent for p in sorted((out / "replay" / "erp").glob("*/production_order.csv")) if _rows(p))
    rows = _rows(folder / "production_order.csv")
    rows[0]["reason"] = "DP-2026-10"
    _write(folder / "production_order.csv", rows)


def _sunday_export(out: Path) -> None:
    path = out / "replay" / "erp_export.csv"
    rows = _rows(path)
    for r in rows:
        if r["day"] == "2026-09-27":
            r["arrives_at"] = "2026-09-27T05:00:00+05:30"
    _write(path, rows)


@pytest.mark.parametrize(
    ("spoil", "words"),
    [
        (_more_rm02, "P-LIM-1"),
        (_real_email, "does not end in .example"),
        (_real_pan, "does not carry 0000"),
        (_plan_build_as_order, "production order"),
        (_sunday_export, "export"),
        (_gross_requisition, "basis net"),
    ],
)
def test_the_checks_catch_a_dataset_that_breaks_a_rule(
    dataset: Path, profile: Any, tmp_path: Path, spoil: Callable[[Path], None], words: str
) -> None:
    broken = tmp_path / "broken"
    shutil.copytree(dataset, broken)

    spoil(broken)

    problems = rd.problems(broken, profile)
    assert any(words in p for p in problems), problems
