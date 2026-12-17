"""Run the evals.

    python evals/run.py                  every eval, with a scripted model where the AI is involved
    python evals/run.py --live           the AI evals call the real models (needs the keys in .env; uses the free tiers)
    python evals/run.py --only E04,E09   some of them
    python evals/run.py --quick          smaller samples

The report goes to evals/results/latest.md and latest.json. The exit code is 1 if any eval failed.
"""

import argparse
import importlib
import json
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import env  # noqa: E402 - the eval directory must be on sys.path first
from lib import TODAY, Ctx, Finding, Outcome  # noqa: E402


def discover() -> list:
    found = [p.stem for p in HERE.glob("e[0-9]*_*.py") if p.stem.split("_")[0][1:].isdigit()]
    names = sorted(found, key=lambda n: int(n.split("_")[0][1:]))  # two or three digits, by number
    return [importlib.import_module(n) for n in names]


def render(results: list[dict], live: bool) -> str:
    lines = [
        "# Evals report",
        "",
        f"Run on {time.strftime('%Y-%m-%d %H:%M')}; AI evals used {'the real models' if live else 'a scripted model'}.",
        "",
        "| ID | What it checks | Result | Seconds | Key figures |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        key = "; ".join(f"{k} {v}" for k, v in list(r["metrics"].items())[:4])
        lines.append(f"| {r['id']} | {r['title']} | **{r['status']}** | {r['seconds']} | {key} |")
    passed = sum(1 for r in results if r["status"] == "PASS")
    lines += ["", f"**{passed} of {len(results)} passed.**", ""]
    findings = [(r["id"], f) for r in results for f in r["findings"]]
    if findings:
        lines += ["## Findings", ""]
        for rid, f in sorted(findings, key=lambda x: {"high": 0, "medium": 1, "low": 2}[x[1]["severity"]]):
            lines.append(f"- **{f['severity']}** ({rid}): {f['text']}")
        lines.append("")
    lines += ["## Details", ""]
    for r in results:
        lines += [f"### {r['id']} {r['title']}", "", f"Checks: {r['requirement']}", ""]
        for k, v in r["metrics"].items():
            lines.append(f"- {k}: {v}")
        for n in r["notes"]:
            lines.append(f"- note: {n}")
        lines.append("")
    return "\n".join(lines)


def to_json(value: object) -> str:
    """The results as JSON: a metric keyed by a tuple (a pair of ids) gets a text key, which JSON needs."""

    def key(k: object) -> object:
        if isinstance(k, tuple):
            return ", ".join(map(str, k))
        return k if isinstance(k, str | int | float | bool | None) else str(k)

    def plain(v: object) -> object:
        if isinstance(v, dict):
            return {key(k): plain(x) for k, x in v.items()}
        if isinstance(v, list | tuple):
            return [plain(x) for x in v]
        return v

    return json.dumps(plain(value), indent=2, default=str)


def keep_live(results: list[dict]) -> None:
    """A live run is kept in evals/results/live.json and live.md (plan 11b.7, D54 check 3): each eval's latest live
    result replaces its earlier one; the others stay."""
    path = HERE / "results" / "live"
    kept = (
        json.loads(path.with_suffix(".json").read_text(encoding="utf-8")) if path.with_suffix(".json").exists() else []
    )
    ran = {r["id"] for r in results}
    merged = sorted([r for r in kept if r["id"] not in ran] + results, key=lambda r: int(str(r["id"])[1:]))
    path.with_suffix(".json").write_text(to_json(merged), encoding="utf-8")
    path.with_suffix(".md").write_text(render(merged, True), encoding="utf-8")


def companies() -> set[str]:
    """The companies in the evals' own control database."""
    from p2p.platform import tenants
    from sqlalchemy import text

    with tenants._owner_control_session() as s:
        return set(s.execute(text("select slug from tenant")).scalars())


def drop_leftovers(before: set[str], ctx: Ctx) -> None:
    """Remove the companies a crashed eval left: their logins would stop every later eval that makes the same company."""
    from p2p.platform import routing, tenants

    worlds = [getattr(shared, "world", shared) for shared in ctx.cache.values()]
    kept = before | {str(world[0] if isinstance(world, tuple) else getattr(world, "slug", "")) for world in worlds}  # later evals still use the shared ones
    routing.clear_engine_cache()
    for slug in sorted(companies() - kept):
        tenants.drop_tenant(slug)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--out", default=str(HERE / "results" / "latest"))
    args = ap.parse_args()
    ctx = Ctx(
        live=args.live,
        quick=args.quick,
        only={s.strip().upper() for s in args.only.split(",") if s.strip()},
    )
    results: list[dict] = []
    from p2p.formulas.calendar import pin_today
    from p2p.platform import ratelimit

    with env.environment():
        for mod in discover():
            if ctx.only and mod.ID.upper() not in ctx.only:
                continue
            started = time.monotonic()
            pin_today(TODAY)  # scenario-specific dates belong to that eval only
            ratelimit.reset()  # wrong links and sign-ins one eval plants must not lock the next one out (429)
            Outcome.latest = None
            before = companies()
            crashed = False
            try:
                outcome: Outcome = mod.run(ctx)
            except Exception:  # noqa: BLE001 - an eval that crashes is a failed eval with the reason
                crashed = True
                seen = Outcome.latest
                outcome = Outcome(False)
                if seen is not None:  # keep what it found before it crashed
                    outcome.findings, outcome.metrics = list(seen.findings), dict(seen.metrics)
                outcome.findings.append(
                    Finding(
                        "high",
                        "the eval itself crashed:\n" + traceback.format_exc(limit=6),
                    )
                )
            for shared in list(ctx.cache.values()):  # an eval that failed halfway must not hold locks for the next one
                world = getattr(shared, "world", shared)
                db = getattr(world, "db", None)
                if db is not None:
                    db.rollback()
            if crashed:
                drop_leftovers(before, ctx)
            status = "PASS" if outcome.passed else "FAIL"
            if getattr(outcome, "skipped", False):
                status = "SKIP"
            seconds = round(time.monotonic() - started, 1)
            results.append(
                {
                    "id": mod.ID,
                    "title": mod.TITLE,
                    "requirement": mod.REQUIREMENT,
                    "status": status,
                    "seconds": seconds,
                    "metrics": outcome.metrics,
                    "findings": [{"severity": f.severity, "text": f.text} for f in outcome.findings],
                    "notes": outcome.notes,
                }
            )
            print(f"{mod.ID:<5} {status:<5} {seconds:>6}s  {mod.TITLE}")
            for f in outcome.findings:
                print(f"        {f.severity}: {f.text.splitlines()[0][:200]}")
                if f.text.startswith("the eval itself crashed"):
                    print(f"              {f.text.strip().splitlines()[-1][:200]}")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(to_json(results), encoding="utf-8")
    out.with_suffix(".md").write_text(render(results, args.live), encoding="utf-8")
    if args.live:
        keep_live(results)
    failed = [r for r in results if r["status"] == "FAIL"]
    print(f"\n{len(results) - len(failed)} of {len(results)} passed; report in {out.with_suffix('.md')}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
