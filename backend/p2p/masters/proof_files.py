"""The files a supplier uploads on its registration form and the screenshots Finance attaches to a check: a PDF, JPG or
PNG up to 5 MB, judged by its first bytes as well as its name."""

from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
_KINDS = {
    ".pdf": (b"%PDF-", "application/pdf"),
    ".png": (b"\x89PNG\r\n\x1a\n", "image/png"),
    ".jpg": (b"\xff\xd8\xff", "image/jpeg"),
    ".jpeg": (b"\xff\xd8\xff", "image/jpeg"),
}


def problem(filename: str, data: bytes) -> str | None:
    """Why this file is not accepted, as words; None when it is."""
    if not data:
        return "The file is empty"
    if len(data) > MAX_BYTES:
        return "The file is larger than 5 MB"
    kind = _KINDS.get(Path(filename or "").suffix.lower())
    if kind is None or not data.startswith(kind[0]):
        return "Upload a PDF, JPG or PNG file"
    return None


def content_type(filename: str) -> str:
    return _KINDS[Path(filename).suffix.lower()][1]
