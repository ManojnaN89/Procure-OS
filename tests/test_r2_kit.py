"""The round 2 shared screen kit (alignment by column type, Action column, widths, Supplier ID, dashboard work list, icon-strip
menu, back-link breadcrumb). The checks are plain Node tests of the UI files (tests/check_r2_kit.cjs); no browser, no database."""

import shutil
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_the_kit_aligns_every_column_by_its_type_and_every_screen_gets_it() -> None:
    result = subprocess.run(  # noqa: S603
        [NODE or "node", "--test", str(TESTS / "check_r2_kit.cjs")],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-1000:]


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_the_screens_that_use_the_kit_still_pass_with_the_action_column() -> None:
    files = [
        "check_ui_standards.cjs",
        "check_ffix_screens.cjs",
        "check_manager_screens.cjs",
        "check_po_screens.cjs",
        "check_rfq_screens.cjs",
        "check_cx_demo_screens.cjs",
    ]
    result = subprocess.run(  # noqa: S603
        [NODE or "node", "--test", *[str(TESTS / name) for name in files]],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-1000:]
