"""The Node checks of the screens: every tests/check_*.cjs (the round 2 screen kit, alignment by column type, the Action
column, the role screens and the later waves' fixes). Plain Node tests of the UI files; no browser, no database."""

import shutil
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_every_node_check_of_the_screens_passes() -> None:
    files = sorted(TESTS.glob("check_*.cjs"))
    assert files  # with no file named, node --test would look for tests on its own
    result = subprocess.run(  # noqa: S603
        [NODE or "node", "--test", *map(str, files)],
        cwd=TESTS.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-1000:]
