"""Offline pack checks. Parser and rule imports are used without opening a database session."""

import copy
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

import yaml
from common import Calendar
from erp_mrp import HOLIDAY_FILES, REFERENCE
from master_files import read

from p2p.erp import entity_import, simulated
from p2p.formulas import column_match, mrp, reconciliation
from p2p.formulas.gstin import is_valid_gstin
from p2p.invoices import bank_statement, vendor_statement
from p2p.masters import bom_import, importer
from p2p.masters.schema import TABLES
from p2p.platform import input_policy
from p2p.receiving import erp_receipts, stock
from p2p.requests import demand
from p2p.requests.demand_files import ERP_RECEIPT, KINDS, Reference

PLANT = "NSW-VAD"
OTHER_PLANT = "NSW-HSR"
MASTER = {spec.csv: spec for spec in TABLES}
STOCK = {spec.csv: spec for spec in (stock.MOVEMENT, stock.HELD, stock.LOTS)}
ERP = {"bom": "bom", "item_supplier_source": "item_supplier_sources", "store_location": "store_locations"}
D = Decimal
MONEY_FIELDS = {
    "standard_price",
    "unit_cost",
    "price",
    "min_value",
    "max_value",
    "amount",
    "approval_limit",
    "debit",
    "credit",
    "gap_inr_per_unit",
    "min_saving_inr",
    "min_net_saving_inr",
}
CHECKS = {
    "unknown-and-negative": ("production_order_line", ("is not in the item master", "must be more than zero")),
    "impossible-date": ("production_order", ("must be a date",)),
    "duplicate-key": ("production_order", ("duplicate of line 2",)),
    "missing-column": ("production_order", ("missing column",)),
    "bom-cycle": ("bom", ("bill of materials loops",)),
    "bank-invalid": ("bank_statement", ("cannot be read",)),
    "supplier-invalid": ("supplier_statement", ("is not invoice",)),
    "receipt-invalid": ("goods_receipt", ("must be a date",)),
}


def table(path):
    return importer._read_xlsx(path) if path.suffix == ".xlsx" else importer._read_csv(path)


def parse(path, spec, *, mapping=None, optional=frozenset()):
    report = importer.ImportReport(dry_run=True)
    rows = importer.read_table(path, spec, report, rename=mapping, optional=optional)
    return rows, [problem.reason for problem in report.rejected]


def optional_columns(spec):
    return frozenset(name for name, _ in spec.columns) - set(importer._required_columns(spec))


def checked_keys(rows, fields, *, key_required=True):
    keys = [tuple(row[field] for field in fields) for _, row in rows]
    assert len(keys) == len(set(keys)), f"duplicate key for {fields}"
    assert not key_required or not any(None in key for key in keys), f"missing key for {fields}"


class Pack:
    def __init__(self, root: Path):
        self.root = root
        self.masters = {}
        for spec in TABLES:
            directory = "02-stock" if spec.csv == "stock_opening" else "01-masters"
            path = root / directory / "master" / f"{spec.csv}.csv"
            rows, problems = parse(path, spec, optional=optional_columns(spec))
            assert not problems, (path, problems)
            self.masters[spec.name] = [row for _, row in rows]
        self.items = {row["code"]: row for row in self.masters["item"]}
        self.locations = {row["code"]: row for row in self.masters["location"]}
        self.suppliers = {row["code"]: row for row in self.masters["supplier"]}
        self.stock_places = {(r["item_code"], r["location_code"]) for r in self.masters["item_location"]}
        self.calendar = Calendar(self.locations.values())
        for filename, scope_col in HOLIDAY_FILES.items():
            for row in read(REFERENCE / filename):
                scope = row[scope_col] if scope_col else "central"
                if row.get("type") in ("closed", "closed_additional"):
                    self.calendar.hol.setdefault(scope, set()).add(date.fromisoformat(row["date"]))
        self.bom_rows = table(root / "01-masters" / "erp" / "bom.csv")[1]
        policy_db = Mock()
        policy_db.execute.return_value.tuples.return_value.all.return_value = []
        self.ref = Reference(
            items={code: (item["active"], item["base_uom"]) for code, item in self.items.items()},
            factors={},
            locations=set(self.locations),
            default_location=PLANT,
            departments={row["code"] for row in self.masters["department"]},
            make_items={code for code, item in self.items.items() if item["make_or_buy"] == "make"},
            policy=input_policy.load(policy_db),
            today=date(2026, 12, 2),
        )

    def day(self, day, location=PLANT):
        assert isinstance(day, date) and self.calendar.is_working(day, location), (day, location)

    def master(self, path, spec, mapping):
        parsed, problems = parse(path, spec, mapping=mapping, optional=optional_columns(spec))
        assert not problems, problems
        checked_keys(parsed, spec.pk or tuple(name for name, _ in spec.columns), key_required=spec.pk is not None)
        for _, row in parsed:
            if check := importer.CHECKS.get(spec.name):
                assert not (reason := check(dict(row))), reason
            for field, target, key in spec.foreign_keys:
                assert row[field] is None or any(r[key] == row[field] for r in self.masters[target]), (
                    field,
                    row[field],
                )
            if row.get("gstin"):
                assert is_valid_gstin(row["gstin"]), row["gstin"]
            if row.get("pan"):
                assert re.fullmatch(r"[A-Z]{5}0000[A-Z]", row["pan"]), row["pan"]
            for field in ("email", "email_domain"):
                if row.get(field):
                    assert row[field].endswith(".example"), row[field]
            if row.get("phone"):
                assert re.fullmatch(r"\+91 00000 \d{5}", row["phone"]), row["phone"]
            if spec.csv == "stock_opening":
                self.day(row["as_of"], row["location_code"])
        return []

    def demand(self, path, kind, mapping, *, records=None, base=None):
        spec = KINDS[kind]
        parsed, problems = parse(path, spec.spec(), mapping=mapping, optional=spec.optional)
        ref = copy.deepcopy(self.ref if base is None else base)
        # Supply the empty existing-record lookup; _check_rows otherwise uses real demand rules and no DB calls.
        with patch.object(demand, "_existing", return_value={}):
            report = demand.DemandReport(dry_run=True)
            result = demand._check_rows(None, spec, parsed, ref, report)
        for record in result.records:
            item = record.get("product_code") or record.get("item_code")
            assert item is None or item in self.items, item
            if day := record.get("need_by"):
                self.day(day, record.get("location_code") or PLANT)
            if records is not None:
                spec.accepted(record, records)
        return [*problems, *(problem.reason for problem in report.rejected)]

    def stock(self, path, kind):
        parsed, problems = parse(path, STOCK[kind])
        assert not problems, problems
        checked_keys(parsed, ("id",))
        if kind == "stock_movement":
            months = defaultdict(set)
        else:
            lots = {r["id"]: r for r in table(self.root / "02-stock/history/stock_lots.csv")[1]}
        for _, row in parsed:
            site = row["location_code"]
            assert (row["item_code"], site) in self.stock_places and row["qty"] > 0, row
            self.day(row.get("date") or row["mfg_date"], site)
            if kind == "stock_movement":
                assert row["type"] in stock.TYPES, row
                months[site].add(row["date"].strftime("%Y-%m"))
                assert any(
                    c["code"] == row["cost_centre_code"] and c["location_code"] == site
                    for c in self.masters["cost_centre"]
                ), row
            elif kind == "stock_held":
                lot = lots[row["lot_id"]]
                assert row["quality"] in ("quarantine", "blocked") and row["quality"] == lot["state"] and row["reason"]
                assert (
                    row["item_code"] == lot["item_code"]
                    and site == lot["location_code"]
                    and row["qty"] == D(lot["qty"])
                )
            else:
                assert row["state"] in stock.LOT_STATE and row["batch_no"], row
                assert not row["expiry_date"] or row["expiry_date"] > row["mfg_date"], row
        if kind == "stock_movement":
            assert set(months) == {PLANT, OTHER_PLANT} and all(len(values) == 12 for values in months.values())
        return []

    def bom(self, rows, *, baseline=False):
        bill = self.bom_rows + rows if baseline else rows
        graph = defaultdict(list)
        keys = set()
        for n, row in enumerate(bill, 2):
            parent, version, starts, status, *_ = bom_import._header(row)
            line = bom_import._line(row, n)
            key = parent, version, line.line_no
            assert key not in keys, key
            keys.add(key)
            assert self.items[parent]["make_or_buy"] == "make" and status == "active", row
            assert line.uom == self.items[line.component]["base_uom"], row
            self.day(starts)
            graph[parent].append(line.component)
        if loop := mrp.loop(graph):
            return ["bill of materials loops: " + " -> ".join(loop)]
        for item in ("NSW-LTDB", "NSW-MCC", "NSW-APFC"):
            assert depth(graph, item) == 5, item
        return []

    def erp_file(self, path, kind):
        entity = ERP[kind]
        result = simulated.pull_file(path.parent, entity)
        assert result.status == "complete", result.note
        if kind == "bom":
            return self.bom(result.rows)
        report = importer.ImportReport(dry_run=True)
        rows = importer.parse_rows(result.rows, entity_import.schema(entity), report)
        assert not report.rejected, report.rejected
        checked_keys(rows, entity_import.KEYS[entity])
        for _, row in rows:
            assert all(row[key] is not None for key in entity_import.required(entity)), row
            if kind == "item_supplier_source":
                assert row["supplier_code"] in self.suppliers and row["location_code"] in self.locations, row
                assert row["order_uom"] == self.items[row["item_code"]]["base_uom"], row
            else:
                assert (
                    row["plant_code"] in self.locations
                    and row["state_code"] == self.locations[row["plant_code"]]["state_code"]
                )
                assert row["type"] == "store" and is_valid_gstin(row["gstin"]), row
        return []

    def mrp_expected(self, rows):
        stock_on_hand = {(r["item_code"], r["location_code"]): r["qty"] for r in self.masters["stock_opening"]}
        movements = table(self.root / "02-stock/history/stock_movement.csv")[1]
        for row in movements:
            key = row["item_code"], row["location_code"]
            stock_on_hand[key] += D(row["qty"]) * (1 if row["type"] == "receipt" else -1)
        for row in table(self.root / "02-stock/history/stock_lots.csv")[1]:
            if row["state"] == "released":
                stock_on_hand[row["item_code"], row["location_code"]] += D(row["qty"])
        safety = {
            r["item_code"]: r["safety_stock"] for r in self.masters["item_location"] if r["location_code"] == PLANT
        }
        for row in rows:
            code = row["item_code"]
            self.day(date.fromisoformat(row["need_date"]))
            self.day(date.fromisoformat(row["order_by"]))
            assert self.items[code]["base_uom"] == row["uom"]
            assert D(row["on_hand"]) == stock_on_hand.get((code, PLANT), 0), code
            assert D(row["safety"]) == (safety.get(code) or 0), code
            net = max(0, D(row["gross"]) + D(row["safety"]) - D(row["on_hand"]) - D(row["incoming"]))
            assert D(row["net"]) == net, code
        return []

    def component_quantities(self):
        parts = defaultdict(list)
        for row in self.bom_rows:
            mult = D(row["qty_per"]) * (1 + D(row["scrap_pct"]) / 100)
            parts[row["parent_item_code"]].append((row["component_item_code"], mult))

        def explode(code, qty, quantities):
            if code not in parts:
                quantities[code] += qty
                return
            for component, multiplier in parts[code]:
                explode(component, qty * multiplier, quantities)

        folder = self.root / "03-demand" / "inputs"
        actual = defaultdict(dict)
        for row in table(folder / "production_order_line.csv")[1]:
            actual[row["order_no"]][row["item_code"]] = D(row["qty"])
        for order in table(folder / "production_order.csv")[1]:
            expected = defaultdict(D)
            explode(order["product_code"], D(order["qty"]), expected)
            assert actual[order["order_no"]] == expected, order["order_no"]
        forecast = defaultdict(lambda: defaultdict(D))
        for row in table(folder / "demand_plan.csv")[1]:
            explode(row["product_code"], D(row["qty"]), forecast[row["period"]])
        scheduled_in_erp = {"NSW-ACB-1600": 3, "NSW-MCCB-250": 5}
        for row in table(folder / "mrp_result.csv")[1]:
            code = row["item_code"]
            if row["basis"] == "gross":
                assert D(row["qty"]) == forecast["2027-01"][code], row
            else:
                assert D(row["qty"]) == forecast["2027-03"][code] - scheduled_in_erp[code], row

    def finance(self, path, kind, mapping):
        if kind == "goods_receipt":
            rows, problems = parse(path, erp_receipts.spec(), mapping=mapping)
            for _, row in rows:
                self.day(row["received_on"])
                assert row["po_no"] == "NSW-REPLACE-PO" and row["po_line_no"] == 1
                assert row["qty_received"] == 20 and row["qty_rejected"] == 0
                assert row["received_by"] in {u["email"] for u in self.masters["org_user"]}
            return problems
        if kind == "supplier_statement":
            their, bad = vendor_statement.parse(path.read_bytes(), path.name)
            if not bad:
                total = D("30") * D("930.00") * D("1.18")
                paid_on = date(2026, 12, 2)
                pay = "NSW-REPLACE-PAYMENT"
                ours = [
                    reconciliation.Ours("NS-PI", "invoice", "VANTA-NSW-1202", paid_on, total),
                    reconciliation.Ours(pay, "payment", pay, paid_on, total, "NSW-UTR-1202A"),
                ]
                assert all(result.outcome == "matched" for result in reconciliation.match_statement(their, ours))
                for row in their:
                    self.day(row.on)
            return [row["why"] for row in bad]
        lines, bad, skipped = bank_statement.parse(path.read_text(encoding="utf-8"))
        assert not skipped
        if not bad:
            assert [(r.utr, r.amount) for r in lines] == [
                ("NSW-UTR-1202A", D("32922.00")),
                ("NSW-UTR-1202X", D("587.23")),
            ]
            assert "NSW-REPLACE-PAYMENT" in lines[0].text and "NSW-REPLACE-PAYMENT" not in lines[1].text
            for row in lines:
                self.day(row.paid_on)
        return [row["why"] for row in bad]


def depth(graph, code):
    return 1 + max((depth(graph, child) for child in graph.get(code, [])), default=0)


def confirm_mapping(kind, spec, required, headers, rows, mapping):
    columns = [column_match.Column(c, c.replace("_", " ").capitalize(), t, c in required) for c, t in spec.columns]
    known = {column.name for column in columns}
    mapping = {header: name for header, name in mapping.items() if name in known}
    samples = {key: [row[key] for row in rows if row[key]][:5] for key in headers}
    group = f"masters:{spec.name}" if kind in MASTER or kind == "bom" else kind.removesuffix("-confirm")
    status, matches = importer._resolve_matches(columns, headers, samples, group, {}, None)
    mapped = {m.header: m.column.name for m in matches if m.header}
    if kind.endswith("-confirm"):
        by_column = {m.column.name: m for m in matches}
        assert status == "confirmation_required", status
        assert by_column["need_by"].method == "fuzzy", by_column["need_by"]
    elif kind == "production_order":
        assert status == "automatic" and mapped == mapping, (status, mapped)
    elif status != "confirmation_required":
        assert mapped == mapping, (kind, status, mapped)
    return status.replace("_", " ")


def validate_table(pack, path, kind, mapping, *, negative=False):
    if kind in KINDS or kind.endswith("-confirm"):
        return pack.demand(path, kind.removesuffix("-confirm"), mapping)
    if kind in ("goods_receipt", "supplier_statement", "bank_statement"):
        return pack.finance(path, kind, mapping)
    if kind in MASTER and path.parent.name != "erp":
        return pack.master(path, MASTER[kind], mapping)
    if kind in STOCK:
        return pack.stock(path, kind)
    if kind == "bom" and (mapping or negative or path.suffix == ".xlsx"):
        rows = [{(mapping or {}).get(c, c): value for c, value in r.items()} for r in table(path)[1]]
        return pack.bom(rows, baseline=negative)
    if kind in ERP:
        return pack.erp_file(path, kind)
    if kind == "vadodara-mrp-expected":
        return pack.mrp_expected(table(path)[1])
    raise ValueError(f"unknown pack file {path}")


def validate(root, mappings):
    pack = Pack(root)
    for kind in KINDS:
        file = root / "03-demand" / "inputs" / f"{kind}.csv"
        assert not (problems := pack.demand(file, kind, None, records=pack.ref)), problems
    pack.component_quantities()

    print(f"{'File':82} {'Rows':>5}  {'Kind':27}  Result")
    failures = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if path.suffix in {".md", ".yaml"}:
            data = path.read_text(encoding="utf-8")
            if path.suffix == ".yaml":
                assert yaml.safe_load(data)["company"]["code"] == "NSW"
            else:
                assert data.startswith("# Narmada Switchgear")
            print(
                f"{relative.as_posix():82} {'-':>5}  {'instructions' if path.suffix == '.md' else 'company profile':27}  OK"
            )
            continue
        folder = relative.parts[0]
        negative = folder == "06-checks"
        kind, expected = CHECKS[path.stem] if negative else (path.stem, ())
        mapping = mappings.get(kind, {}) if folder == "05-column-variants" else {}
        header, rows = table(path)
        try:
            if path.suffix == ".xlsx":
                assert (header, rows) == table(path.with_suffix(".csv")), "CSV and XLSX differ"
            for row in rows:
                for label, value in row.items():
                    if mapping.get(label, label) in MONEY_FIELDS and value:
                        assert re.fullmatch(r"\d+\.\d{2}", value), (label, value)
            status = ""
            if mapping and (base_kind := kind.removesuffix("-confirm")) in KINDS | {"goods_receipt": ERP_RECEIPT}:
                spec = (KINDS | {"goods_receipt": ERP_RECEIPT})[base_kind]
                status = confirm_mapping(kind, spec.spec(), spec.required, header, rows, mapping)
            elif mapping and kind in MASTER | {"bom": importer.BOM_SPEC}:
                spec = (MASTER | {"bom": importer.BOM_SPEC})[kind]
                status = confirm_mapping(kind, spec, importer._required_columns(spec), header, rows, mapping)
            problems = validate_table(pack, path, kind, mapping or None, negative=negative)
            assert len(problems) == len(expected) and all(
                want in got for want, got in zip(expected, problems, strict=True)
            ), problems
            result = "expected: " + "; ".join(problems) if negative else "OK" + (f" ({status})" if status else "")
        except (AssertionError, KeyError, ValueError) as exc:
            result = f"FAIL: {exc}"
            failures.append(str(relative))
        print(f"{relative.as_posix():82} {len(rows):5}  {kind:27}  {result}")
    if failures:
        raise ValueError("validation failed: " + ", ".join(failures))
