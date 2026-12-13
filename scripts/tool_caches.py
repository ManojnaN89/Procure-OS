"""Where a checkout keeps its mypy, ruff and pytest caches.

All worktrees keep them under one folder, so a clean-up (`scripts/clean_disk.py`) can empty it: `P2P_CACHE_ROOT`, else
`.tool-caches` beside the main checkout when that folder exists. Each worktree has its own subfolder (one mypy cache for
two code trees gives wrong results). With neither, the caches stay in the repository as before.

python scripts/tool_caches.py   prints the variables as sh `export` lines (the pre-commit hook reads them)
"""

import os
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main_checkout(root: Path = ROOT) -> Path:
    git = root / ".git"
    if git.is_file():  # a worktree: "gitdir: <main>/.git/worktrees/<name>"
        gitdir = Path(git.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip())
        return (root / gitdir).resolve().parents[2]
    return root


def cache_root(root: Path = ROOT) -> Path | None:
    if configured := os.environ.get("P2P_CACHE_ROOT"):
        return Path(configured)
    default = main_checkout(root).parent / ".tool-caches"
    return default if default.is_dir() else None


def cache_env(root: Path = ROOT) -> dict[str, str]:
    """MYPY_CACHE_DIR, RUFF_CACHE_DIR and P2P_PYTEST_CACHE_DIR (read by `cache_dir` in backend/pyproject.toml)."""
    base = cache_root(root)
    if base is None:
        return {}
    own = base / root.name
    return {
        "MYPY_CACHE_DIR": (own / "mypy").as_posix(),
        "RUFF_CACHE_DIR": (own / "ruff").as_posix(),
        "P2P_PYTEST_CACHE_DIR": (own / "pytest").as_posix(),
    }


if __name__ == "__main__":
    for name, value in cache_env().items():
        print(f"export {name}={shlex.quote(value)}")
