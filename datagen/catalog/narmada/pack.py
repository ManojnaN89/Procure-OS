"""Build and validate the Narmada screen rehearsal pack offline."""

import sys
from pathlib import Path
from decimal import Decimal
from shutil import rmtree
from uuid import uuid4
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "datagen/upload_pack"), str(ROOT / "datagen/generator")]

import build_pack
from company_profile import CompanyProfile, build, check
from master_files import read, write_table
from narmada_v2 import build_screen_pack, validate_screen_pack


def complete_plant_planning(source: Path) -> None:
    """Add planning defaults to every missing pair without creating an opening balance."""
    master = source / "master"
    items = {row["code"] for row in read(master / "item.csv")}
    plants = {
        row["code"] for row in read(master / "location.csv") if row["type"] == "plant"
    }
    rows = read(master / "item_location.csv")
    existing = {(row["item_code"], row["location_code"]) for row in rows}
    missing = {(item, plant) for item in items for plant in plants} - existing
    write_table(
        source,
        "item_location",
        [
            *(dict(row) for row in rows),
            *(
                {
                    "item_code": item,
                    "location_code": plant,
                    "reorder_policy": "none",
                    "safety_stock": "0.000",
                }
                for item, plant in sorted(missing)
            ),
        ],
    )
    priced = {
        row["item_code"]
        for row in read(master / "item_standard_price.csv")
        if row["status"] == "active"
    }
    if unpriced := items - priced:
        raise ValueError(f"Missing standard prices for {', '.join(sorted(unpriced))}")


def screen_mrp_expected(screens: Path, profile: CompanyProfile) -> None:
    """The Vadodara MRP reference as the screen walkthrough sees it: the screen pack loads only the opening stock file
    (no stock history, no lots), so a bought item's on-hand is that file's Vadodara balance, and net and planned follow."""
    plant = profile["mrp"]["plant"]
    lots = {code: Decimal(str(row.get("lot", 1))) for code, row in profile["mrp"]["items"].items()}
    opening = {
        row["item_code"]: Decimal(row["qty"])
        for row in read(screens / "CLEAN/04-opening-stock/stock_opening.csv")
        if row["location_code"] == plant
    }
    path = screens / "CLEAN/06-mrp-and-release/vadodara-mrp-expected.csv"
    header, rows = build_pack.read_csv(path)
    for row in rows:
        if row["make_or_buy"] != "buy":
            continue
        on_hand = opening.get(row["item_code"], Decimal(0))
        net = max(Decimal(0), Decimal(row["gross"]) + Decimal(row["safety"]) - on_hand - Decimal(row["incoming"]))
        planned = max(net, lots.get(row["item_code"], Decimal(1))) if net > 0 else Decimal(0)
        row.update(on_hand=f"{on_hand:.4f}", net=f"{net:.4f}", planned_qty=f"{planned:.4f}")
    build_pack.write_table(path, header, rows)


def main() -> None:
    parent = build_pack.DATA.resolve()
    output = parent / "upload-pack-narmada-v2"
    archive = parent / "ProcureOS-upload-pack-narmada-v2.zip"
    staging = parent / f"narmada-pack-{uuid4().hex}"
    staging.mkdir(parents=True)
    try:
        source, legacy, screens = (
            staging / name for name in ("source", "legacy", output.name)
        )
        source.mkdir()
        profile = CompanyProfile.named("narmada")
        build(profile, source)
        if problems := check(source, profile):
            raise ValueError("\n".join(problems))
        complete_plant_planning(source)
        build_pack.SOURCE = source
        build_pack.build(legacy)
        build_screen_pack(legacy, screens)
        screen_mrp_expected(screens, profile)
        validate_screen_pack(legacy, screens)
        packaged = staging / archive.name
        with ZipFile(packaged, "w") as bundle:
            for file in sorted(screens.rglob("*")):
                if file.is_file():
                    build_pack.zip_member(
                        bundle, file.relative_to(screens).as_posix(), file.read_bytes()
                    )
        with ZipFile(packaged) as bundle:
            if invalid := bundle.testzip():
                raise ValueError(f"ZIP member failed its integrity check: {invalid}")
        previous = staging / "previous"
        if output.exists():
            if output.resolve() != output:
                raise ValueError(f"Unexpected output path: {output.resolve()}")
            output.rename(previous)
        try:
            screens.rename(output)
            packaged.replace(archive)
        except OSError:
            if not screens.exists():
                output.rename(screens)
            if previous.exists():
                previous.rename(output)
            raise
        print(f"ZIP written to {archive}")
    finally:
        if staging.resolve() == staging and staging.parent == parent:
            rmtree(staging)


if __name__ == "__main__":
    main()
