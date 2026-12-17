"""Free the disk space test runs and tools leave behind. A dry run by default: it lists what it would remove and the size.

python scripts/clean_disk.py [--apply] [--legacy]

- Test and eval databases: those carrying a run's mark (`p2p.platform.scratch_db`) that nobody is connected to and that
  are over 12 hours old. With --legacy also the unmarked leftovers from before the mark (test names only), if nobody
  is connected and no kept control database lists them as a company.
- Tool caches: the shared folder (`scripts/tool_caches.py`) and the old caches inside each worktree.
- pytest and eval temp folders.
- After dropping databases, Docker's file system is trimmed so the space can go back to Windows (the disk file itself
  shrinks only when compacted).

Never touched: pip, npm or uv caches, backups, swap files, Docker images, volumes and containers, worktree folders, any
database without a mark or a test name. Secrets are never printed.
"""

import argparse
import fnmatch
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from tool_caches import cache_root, main_checkout  # noqa: E402

from p2p.platform.scratch_db import OLD_MARK, marked_at  # noqa: E402

MIN_AGE = timedelta(hours=12)
TEST_PREFIXES = ("p2p_t_", "p2p_tfull_", "p2p_test_ctl_", "p2p_control_test")
SYSTEM = {"postgres", "template0", "template1"}
CACHES = (".mypy_cache", ".ruff_cache", ".pytest_cache")
TOOL_CACHES = ("mypy", "ruff", "pytest")  # the subfolders tool_caches.py makes, the only ones removed there
DOCKER_DISK = Path(os.environ.get("LOCALAPPDATA", "")) / "Docker" / "wsl" / "disk" / "docker_data.vhdx"
COMPACT_HINT_GB = 60


@dataclass(frozen=True)
class Database:
    name: str
    comment: str | None
    connections: int
    size: int


def decide(db: Database, registered: set[str], now: datetime) -> str | None:
    """'marked' or 'legacy' when the database may go, None to keep it."""
    if db.name in SYSTEM or db.connections or db.name in registered:
        return None
    at = marked_at(db.comment)
    if at is not None:
        return "marked" if now - at > MIN_AGE else None
    if db.comment and not OLD_MARK.fullmatch(db.comment):  # someone's own comment: keep the database
        return None
    # the old mark alone is not enough: kept review and lane control databases carry it too
    return "legacy" if db.name.startswith(TEST_PREFIXES) else None


def plan(dbs: list[Database], registry_of: Callable[[str], set[str] | None], now: datetime) -> dict[str, str]:
    """Which databases may go, and as what. A company that any database we keep lists in its registry stays; keeping
    one may keep the companies it lists, so this repeats until nothing changes. If a registry cannot be read, no
    legacy database goes (it might be one of its companies)."""
    chosen = {d.name: kind for d in dbs if (kind := decide(d, set(), now))}
    registered: set[str] = set()
    read: set[str] = set()
    unsure = False
    while to_read := [d.name for d in dbs if d.name not in chosen and d.name not in read and d.name not in SYSTEM]:
        for name in to_read:
            read.add(name)
            found = registry_of(name)
            unsure = unsure or found is None
            registered |= found or set()
        chosen = {n: k for n, k in chosen.items() if n not in registered}
    return {n: k for n, k in chosen.items() if not (unsure and k == "legacy")}


# --- Postgres -------------------------------------------------------------------------------------------------------


def _server_url() -> str:
    """The server address from the main checkout's .env (never printed)."""
    for line in (main_checkout() / ".env").read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "CONTROL_DATABASE_URL":
            return value.strip().strip("\"'")
    raise SystemExit("no CONTROL_DATABASE_URL in .env")


def _databases(admin: Connection) -> list[Database]:
    rows = admin.execute(
        text(
            "select d.datname, shobj_description(d.oid, 'pg_database'),"
            " (select count(*) from pg_stat_activity a where a.datname = d.datname),"
            " coalesce(case when has_database_privilege(d.oid, 'CONNECT') then pg_database_size(d.oid) end, 0)"
            " from pg_database d where not d.datistemplate and d.datallowconn order by d.datname"
        )
    )
    return [Database(r[0], r[1], int(r[2]), int(r[3])) for r in rows]


def _registry_reader(url: str) -> Callable[[str], set[str] | None]:
    def registry_of(name: str) -> set[str] | None:
        engine = create_engine(make_url(url).set(database=name), poolclass=NullPool)
        try:
            with engine.connect() as c:
                names: set[str] = set()
                for table in ("tenant_database", "tenant_archive"):
                    if c.execute(text("select to_regclass(:t)"), {"t": table}).scalar() is not None:
                        names |= {r[0] for r in c.execute(text(f"select database_name from {table}"))}  # noqa: S608
                return names
        except Exception:  # noqa: BLE001 - the message may hold the address: only the name is shown
            print(f"  could not read the company list of {name}")
            return None
        finally:
            engine.dispose()

    return registry_of


def clean_databases(apply: bool, legacy: bool) -> int:
    url = _server_url()
    admin_engine = create_engine(make_url(url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as admin:
            dbs = _databases(admin)
            chosen = plan(dbs, _registry_reader(url), datetime.now(UTC))
            by_name = {d.name: d for d in dbs}
            marked = [by_name[n] for n, k in chosen.items() if k == "marked"]
            old = [by_name[n] for n, k in chosen.items() if k == "legacy"]
            _report("Test and eval databases (marked, idle, over 12 hours)", marked, names=False)
            _report("Legacy leftovers (no mark; test names, idle, no kept registry lists them)", old, names=True)
            if not legacy and old:
                print("  (kept: add --legacy to drop these too)")
            drop = marked + (old if legacy else [])
            if not apply:
                return 0
            dropped = 0
            for d in drop:
                try:  # no force: a connection that came since the check makes the drop fail instead of breaking a run
                    admin.execute(text(f'drop database if exists "{d.name}"'))
                    dropped += 1
                except Exception as exc:  # noqa: BLE001
                    print(f"  not dropped {d.name}: {type(exc).__name__}")
            print(f"  dropped {dropped} of {len(drop)} databases")
            return dropped
    except Exception as exc:  # noqa: BLE001 - never print the message: it may hold the address
        print(f"Postgres not reachable ({type(exc).__name__}): databases skipped")
        return 0
    finally:
        admin_engine.dispose()


def _group(name: str) -> str:
    return name[: name.rfind("_") + 1] + "*" if "_" in name else name


def _report(title: str, dbs: list[Database], *, names: bool) -> None:
    print(f"{title}: {len(dbs)}, {_size(sum(d.size for d in dbs))}")
    groups: dict[str, list[Database]] = {}
    for d in dbs:
        groups.setdefault(_group(d.name), []).append(d)
    for group, members in sorted(groups.items()):
        print(f"  {group}: {len(members)}, {_size(sum(d.size for d in members))}")
        if names:
            print("    " + ", ".join(d.name for d in members))


# --- Folders --------------------------------------------------------------------------------------------------------


def _is_link(path: Path) -> bool:
    return path.is_symlink() or os.path.isjunction(path)


def _folder_size(path: Path) -> int:
    total = 0
    stack = [path]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for e in entries:
            if e.is_symlink() or e.is_junction():  # never follow a link (the worktrees' .venv and node_modules)
                continue
            if e.is_dir(follow_symlinks=False):
                stack.append(Path(e.path))
            else:
                total += e.stat(follow_symlinks=False).st_size
    return total


def _real_dirs(paths: Iterable[Path]) -> list[Path]:
    return [p for p in paths if p.is_dir() and not _is_link(p)]


def cache_folders() -> list[Path]:
    main = main_checkout()
    found: list[Path] = []
    central = cache_root(main)
    if central is not None and central.is_dir() and not _is_link(central):
        for own in _real_dirs(central.iterdir()):
            found += _real_dirs(own / name for name in TOOL_CACHES)
    trees = [main, *_real_dirs((main / ".claude" / "worktrees").glob("*"))]
    for tree in trees:
        found += _real_dirs(base / name for base in (tree, tree / "backend") for name in CACHES)
    return found


def temp_folders() -> list[Path]:
    """pytest and eval temp folders nothing has changed for 12 hours (a run going on now keeps its own)."""
    temp = Path(tempfile.gettempdir())
    cutoff = datetime.now(UTC).timestamp() - MIN_AGE.total_seconds()
    found = _real_dirs(p for p in temp.iterdir() if fnmatch.fnmatch(p.name, "pytest-of-*") or _eval_temp(p.name))
    return [p for p in found if p.stat().st_mtime < cutoff]


def _eval_temp(name: str) -> bool:
    return fnmatch.fnmatch(name, "e[0-9]*_*")


def clean_folders(title: str, folders: list[Path], apply: bool) -> None:
    sizes = [(p, _folder_size(p)) for p in folders]
    print(f"{title}: {len(sizes)}, {_size(sum(s for _, s in sizes))}")
    for p, s in sorted(sizes, key=lambda x: -x[1])[:15]:
        print(f"  {_size(s):>9}  {p}")
    if len(sizes) > 15:
        print(f"  ... and {len(sizes) - 15} more")
    if apply:
        for p, _ in sizes:
            shutil.rmtree(p, ignore_errors=True)


# --- Docker ---------------------------------------------------------------------------------------------------------


def trim_docker() -> None:
    """Hand the space of dropped databases back from Docker's file system (the disk file shrinks only when compacted)."""
    cmd = ["docker", "run", "--rm", "--privileged", "--pid=host", "alpine", "nsenter", "-t", "1", "-m", "--", "fstrim"]
    r = subprocess.run([*cmd, "-av"], capture_output=True, text=True, timeout=300)  # noqa: S603
    print("Docker trim:", (r.stdout or r.stderr).strip()[-500:] or f"exit {r.returncode}")


def report_docker_disk() -> None:
    if not DOCKER_DISK.is_file():
        return
    size = DOCKER_DISK.stat().st_size
    print(f"Docker disk file: {_size(size)} ({DOCKER_DISK})")
    if size > COMPACT_HINT_GB * 1024**3:
        print(
            "  over 60 GB: compact it with C:\\CBC\\codex-work\\storage\\compact-docker.bat "
            "(needs admin and Docker stopped)"
        )


def _size(n: int) -> str:
    if n < 1024**2:
        return f"{n / 1024:.0f} KB"
    return f"{n / 1024**3:.1f} GB" if n >= 1024**3 else f"{n / 1024**2:.0f} MB"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="remove what is listed (default: only list it)")
    parser.add_argument("--legacy", action="store_true", help="also drop the unmarked legacy test databases")
    args = parser.parse_args()
    print("APPLYING" if args.apply else "Dry run: nothing is removed (--apply removes it)")
    dropped = clean_databases(args.apply, args.legacy)
    clean_folders("Tool caches", cache_folders(), args.apply)
    clean_folders("Test and eval temp folders (unchanged for 12 hours)", temp_folders(), args.apply)
    if dropped:
        trim_docker()
    report_docker_disk()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
