"""Shared setup for the organisation evals (E210-E213).

A company is built from the dataset's own files with `lib.build_world` (the masters and the stock history, no ERP sync
needed), so the expected figure of every eval comes from `master/*.csv` and `history/*.csv`, never from the platform's
code. `check` reports a failure with its sentence, as the other evals do.
"""

from __future__ import annotations

import lib

# the columns of the dataset's organisation masters, read as plain CSV (the oracle's raw side)
MASTER_FILES = ("location", "department", "cost_centre", "company")


def check(out: lib.Outcome, ok: bool, message: str, severity: str = "high") -> bool:
    if not ok:
        out.find(severity, message)
    return bool(ok)


def skip(out: lib.Outcome, why: str) -> lib.Outcome:
    out.notes.append(why)
    out.metrics["skipped"] = why
    out.skipped = True  # type: ignore[attr-defined]
    return out


def missing_masters() -> str | None:
    """Why the organisation masters cannot be read, or None when every file is there."""
    missing = [name for name in MASTER_FILES if not (lib.DATASET / "master" / f"{name}.csv").is_file()]
    if not missing:
        return None
    return (
        f"the dataset has no master/{', '.join(missing)}.csv: make it with "
        "`python -I datagen/generator/company_profile.py apex`"
    )


def build(prefix: str, *, with_stock: bool = True) -> lib.World:
    return lib.build_world(prefix, with_stock=with_stock)


def close(world: lib.World) -> None:
    """Drop the eval's company and its session."""
    from p2p.platform import routing, tenants

    world.db.close()
    routing.clear_engine_cache()
    tenants.drop_tenant(world.slug)
