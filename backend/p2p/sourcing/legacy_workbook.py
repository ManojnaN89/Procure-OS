"""Read the BIFF8 worksheet values used by the supplier portal and quote preview."""

import io
import struct
from collections.abc import Iterator
from decimal import Decimal, localcontext


def _biff_records(stream: bytes, offset: int = 0) -> Iterator[tuple[int, bytes]]:
    """Yield records in a BIFF8 workbook or sheet substream."""
    while offset + 4 <= len(stream):
        kind, size = struct.unpack_from("<HH", stream, offset)
        offset += 4
        if kind == 0x000A:
            return
        if offset + size > len(stream):
            raise ValueError("Incomplete workbook record")
        yield kind, stream[offset : offset + size]
        offset += size


def _biff_string(data: bytes, offset: int) -> tuple[str, int]:
    length, flags = struct.unpack_from("<HB", data, offset)
    offset += 3
    runs = struct.unpack_from("<H", data, offset)[0] if flags & 8 else 0
    offset += 2 if flags & 8 else 0
    extension = struct.unpack_from("<I", data, offset)[0] if flags & 4 else 0
    offset += 4 if flags & 4 else 0
    wide = bool(flags & 1)
    end = offset + length * (2 if wide else 1)
    next_offset = end + 4 * runs + extension
    if next_offset > len(data):
        raise ValueError("Workbook shared string continues beyond the supported template")
    return data[offset:end].decode("utf-16-le" if wide else "latin-1"), next_offset


def _biff_decimal(bits: int) -> Decimal:
    """Decode BIFF's IEEE double using decimal arithmetic and Excel's 15 significant digits."""
    exponent = (bits >> 52) & 0x7FF
    if exponent == 0x7FF:
        raise ValueError("Invalid workbook number")
    significand = (bits & ((1 << 52) - 1)) | ((1 << 52) if exponent else 0)
    with localcontext() as context:
        context.prec = 80
        value = Decimal(significand) * Decimal(2) ** (max(exponent, 1) - 1023 - 52)
        context.prec = 15
        value = +value
        return -value if bits >> 63 else value


def _rk_decimal(bits: int) -> Decimal:
    if bits & 2:
        integer = (bits >> 2) - ((1 << 30) if bits & (1 << 31) else 0)
        value = Decimal(integer)
    else:
        value = _biff_decimal((bits & ~3) << 32)
    return value.scaleb(-2) if bits & 1 else value


def sheet_rows(stream: bytes, offset: int, strings: list[str]) -> list[list[str]]:
    cells: dict[int, dict[int, str]] = {}
    for kind, data in _biff_records(stream, offset):
        if kind not in (0x00FD, 0x0203, 0x027E, 0x00BD, 0x0205):
            continue
        row, column = struct.unpack_from("<HH", data)
        values = cells.setdefault(row, {})
        if kind == 0x00FD:  # LABELSST
            values[column] = strings[struct.unpack_from("<I", data, 6)[0]]
        elif kind == 0x0203:  # NUMBER
            values[column] = format(_biff_decimal(struct.unpack_from("<Q", data, 6)[0]).normalize(), "f")
        elif kind in (0x027E, 0x00BD):  # RK or MULRK
            end = len(data) if kind == 0x027E else len(data) - 2
            for index, field in enumerate(range(4, end, 6), start=column):
                values[index] = format(_rk_decimal(struct.unpack_from("<I", data, field + 2)[0]).normalize(), "f")
        elif data[7] == 0:  # BOOLERR
            values[column] = "true" if data[6] else "false"
    return [
        [cells.get(row, {}).get(column, "") for column in range(max(cells.get(row, {}), default=-1) + 1)]
        for row in range(max(cells, default=-1) + 1)
    ]


def workbook_rows(data: bytes) -> Iterator[tuple[str, list[list[str]]]]:
    import olefile  # type: ignore[import-untyped]  # noqa: PLC0415

    with olefile.OleFileIO(io.BytesIO(data)) as file:
        with file.openstream("Workbook") as workbook:
            stream = workbook.read()
    sheets: list[tuple[int, str]] = []
    strings: list[str] = []
    for kind, payload in _biff_records(stream):
        if kind == 0x0085 and payload[5] == 0:  # BOUNDSHEET worksheet
            offset = struct.unpack_from("<I", payload)[0]
            name = payload[8:].decode("utf-16-le" if payload[7] & 1 else "latin-1")
            sheets.append((offset, name))
        elif kind == 0x00FC:  # SST
            index = 8
            while index < len(payload):
                value, index = _biff_string(payload, index)
                strings.append(value)
    for offset, sheet in sheets:
        yield sheet, sheet_rows(stream, offset, strings)
