"""Run every quality check: lint, types and tests.

python scripts/check.py
"""

import io
import os
import subprocess
import sys
from pathlib import Path

from tool_caches import cache_env

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
PY = str(BACKEND / ".venv" / ("Scripts" if sys.platform == "win32" else "bin") / "python")

LIMIT_MINUTES = {"pytest": 240, "pytest browser": 20}  # any other step: 10; a full pytest run takes about 2h20m
DEFAULT_LIMIT_MINUTES = 10
BROWSER_TESTS = [
    "../tests/test_web_shell.py",
    "../tests/test_main_ui.py",
    "../tests/test_dev_switch_browser.py",
    "../tests/test_veridian_erp_browser.py",
    "../tests/test_veridian_rfq_service_browser.py",
    "../tests/test_veridian_browser.py",
    "../tests/test_veridian_bank_browser.py",
    "../tests/test_veridian_transfer_browser.py",
]

STEPS = [
    ("ruff lint", [PY, "-m", "ruff", "check", ".", "../tests", "../scripts"], BACKEND),
    ("ruff format", [PY, "-m", "ruff", "format", "--check", ".", "../tests", "../scripts"], BACKEND),
    ("mypy", [PY, "-m", "mypy"], BACKEND),
    # The browser tests run in their own process: the OCR models of the main run use gigabytes and make them flaky.
    (
        "pytest",
        [PY, "-m", "pytest", "-q", *(f"--ignore={path}" for path in BROWSER_TESTS)],
        BACKEND,
    ),
    (
        "pytest browser",
        [PY, "-m", "pytest", "-q", *BROWSER_TESTS],
        BACKEND,
    ),
]


def main() -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):  # a tool's output may hold characters a cp1252 console cannot print
        sys.stdout.reconfigure(errors="replace")
    env = {**os.environ, **cache_env(ROOT)}  # the tool caches go to the shared folder when there is one
    failed = []
    for name, cmd, cwd in STEPS:
        limit = LIMIT_MINUTES.get(name, DEFAULT_LIMIT_MINUTES)
        try:
            r = subprocess.run(  # noqa: S603, PLW1510
                cmd,
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=limit * 60,
            )
        except subprocess.TimeoutExpired as exc:
            print(f"FAIL {name} (no result after {limit} minutes: the step is stuck)")
            failed.append(name)
            print((exc.stdout or b"")[-1500:] if isinstance(exc.stdout, bytes) else (exc.stdout or "")[-1500:])
            continue
        print(f"{'ok  ' if r.returncode == 0 else 'FAIL'} {name}")
        if r.returncode:
            failed.append(name)
            print((r.stdout or "")[-2000:], (r.stderr or "")[-2000:])
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
