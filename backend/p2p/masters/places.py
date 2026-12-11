"""The states of India (GST state codes) and which state a pincode is in, from the reference files in data/reference."""

import csv
from functools import lru_cache

from p2p.platform import reference


@lru_cache(maxsize=1)
def states() -> dict[str, str]:
    """GST state code to name."""
    with (reference.reference_dir() / "gst_state_codes.csv").open(encoding="utf-8-sig", newline="") as handle:
        return {row["code"]: row["name"] for row in csv.DictReader(handle)}


@lru_cache(maxsize=1)
def _pincodes() -> dict[str, str]:
    with (reference.reference_dir() / "pincode_directory.csv").open(encoding="utf-8-sig", newline="") as handle:
        return {row["pincode"]: row["state_code"] for row in csv.DictReader(handle)}


def state_of_pincode(pincode: str) -> str | None:
    """The GST state code of a pincode, None when the directory does not have it."""
    return _pincodes().get(pincode.strip()) or None
