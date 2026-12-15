"""The lines of text on a photo, a scan or a PDF, read on this server only (RapidOCR, no network, no model service).

Used for identity and bank documents, which never leave our server and are never sent to an AI model. A PDF with a text
layer is read from the layer; any other page is drawn as an image and read. Words that sit on one printed line are joined
in reading order, so a label and its value come out together.
"""

import io
import threading
from typing import Any

IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")
MAX_PAGES = 3  # a cheque or a bank letter is one or two pages
RENDER_SCALE = 2.5  # about 180 dpi: enough for small print, quick to read
MIN_LAYER_TEXT = 20  # a PDF with less text than this is a scan

_engine: Any = None
_lock = threading.Lock()


class UnreadableDocument(Exception):
    pass


def _ocr() -> Any:
    global _engine
    with _lock:
        if _engine is None:
            from rapidocr import RapidOCR  # noqa: PLC0415 - heavy import, only when a document is read

            _engine = RapidOCR()
        return _engine


def _rows(boxes: Any, texts: Any) -> list[str]:
    """Join the pieces whose vertical middles are within half a line height into one line, left to right."""
    pieces = []
    for box, txt in zip(boxes, texts, strict=False):
        top, bottom = min(p[1] for p in box), max(p[1] for p in box)
        pieces.append((float(top), float(bottom), float(min(p[0] for p in box)), str(txt)))
    pieces.sort(key=lambda p: (p[0] + p[1]) / 2)
    rows: list[list[tuple[float, float, float, str]]] = []
    for piece in pieces:
        middle, height = (piece[0] + piece[1]) / 2, piece[1] - piece[0]
        if rows:
            last = rows[-1]
            row_mid = sum((q[0] + q[1]) / 2 for q in last) / len(last)
            if abs(middle - row_mid) <= max(height, last[0][1] - last[0][0]) * 0.5:
                last.append(piece)
                continue
        rows.append([piece])
    return [" ".join(q[3] for q in sorted(row, key=lambda q: q[2])) for row in rows]


def _image_lines(image: Any) -> list[str]:
    import numpy as np  # noqa: PLC0415

    found = _ocr()(np.array(image.convert("RGB")))
    if found.boxes is None or found.txts is None:
        return []
    return _rows(found.boxes, found.txts)


def _pdf_lines(data: bytes) -> list[str]:
    import pypdfium2 as pdfium  # type: ignore[import-untyped]  # noqa: PLC0415

    pdf = pdfium.PdfDocument(data)
    try:
        pages = min(len(pdf), MAX_PAGES)
        layer = [pdf[i].get_textpage().get_text_range().replace("\r\n", "\n") for i in range(pages)]
        if sum(len(t.strip()) for t in layer) >= MIN_LAYER_TEXT:
            return [ln for t in layer for ln in t.split("\n") if ln.strip()]
        out: list[str] = []
        for i in range(pages):
            out.extend(_image_lines(pdf[i].render(scale=RENDER_SCALE).to_pil()))
        return out
    finally:
        pdf.close()


def read_lines(data: bytes, filename: str) -> list[str]:
    """The text lines of an image or a PDF. Raises UnreadableDocument for another kind of file or an unreadable one."""
    name = filename.lower()
    try:
        if name.endswith(".pdf"):
            return _pdf_lines(data)
        if name.endswith(IMAGE_TYPES):
            from PIL import Image  # noqa: PLC0415

            return _image_lines(Image.open(io.BytesIO(data)))
    except UnreadableDocument:
        raise
    except Exception as exc:  # noqa: BLE001 - a damaged file or a PDF that cannot be drawn
        raise UnreadableDocument("the document could not be read: is it a clear PDF, PNG or JPG?") from exc
    raise UnreadableDocument("the document must be a PDF, PNG or JPG file")
