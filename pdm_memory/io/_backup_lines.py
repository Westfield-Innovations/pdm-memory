# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""gzip and JSON Lines, read within limits.

Limits are checked as bytes come out, before they are kept, so a hostile file
cannot choose how much memory or disk its reader uses.
"""

from __future__ import annotations

import json
import math
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from pdm_memory.io.backup_errors import (
    BackupLimitError,
    DamagedBackupError,
    InvalidBackupError,
    NotABackupError,
)

EXPANSION_FLOOR = 64 * 1024 * 1024
MAX_LINE_BYTES = 16 * 1024 * 1024

_PIECE_BYTES = 64 * 1024
_GZIP = 31  # zlib window bits that select the gzip container
_GZIP_MAGIC = b"\x1f\x8b"


@dataclass(frozen=True)
class BackupLimits:
    max_records: int | None = None
    max_plain_bytes: int | None = None  # after unpacking
    max_expansion: int = 200
    max_line_bytes: int = 16 * 1024 * 1024
    max_work_factor: int = 18


class LineWriter:
    def __init__(self, write: Callable[[bytes], None]) -> None:
        self._write = write
        self._compressor = zlib.compressobj(6, zlib.DEFLATED, _GZIP)

    def write(self, line: dict[str, Any]) -> None:
        try:
            text = json.dumps(line, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            raise InvalidBackupError("A record holds a value that JSON cannot carry.") from None
        data = text.encode("ascii") + b"\n"
        if len(data) > MAX_LINE_BYTES:
            raise InvalidBackupError("A record is too large to be read back.")
        if packed := self._compressor.compress(data):
            self._write(packed)

    def finish(self) -> None:
        self._write(self._compressor.flush())


def _refuse_constant(_name: str) -> float:
    raise ValueError("not a finite number")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("not a finite number")
    return value


def _parse(line: bytes) -> dict[str, Any]:
    try:
        value = json.loads(
            line.decode("utf-8"), parse_constant=_refuse_constant, parse_float=_finite
        )
    except (ValueError, RecursionError):
        raise InvalidBackupError("A line of the backup cannot be read.") from None
    if not isinstance(value, dict):
        raise InvalidBackupError("A line of the backup is not a record.")
    return value


def _check_sizes(produced: int, consumed: int, limits: BackupLimits) -> None:
    if limits.max_plain_bytes is not None and produced > limits.max_plain_bytes:
        raise BackupLimitError("The backup unpacks to more bytes than allowed.")
    if produced > EXPANSION_FLOOR and produced > limits.max_expansion * consumed:
        raise BackupLimitError("The backup unpacks to far more than its size.")


def _pieces(read_chunk: Callable[[], bytes], limits: BackupLimits) -> Iterator[bytes]:
    """The unpacked bytes of exactly one gzip member, at most 64 KiB at a time."""
    decompressor = zlib.decompressobj(_GZIP)
    consumed = produced = 0
    while data := read_chunk():
        if not consumed and not _GZIP_MAGIC.startswith(data[:2]):
            raise NotABackupError("This file does not hold a PDM backup.")
        if decompressor.eof:
            raise DamagedBackupError("Something follows the end of the backup.")
        consumed += len(data)
        while True:
            try:
                piece = decompressor.decompress(data, _PIECE_BYTES)
            except zlib.error:
                raise DamagedBackupError("The backup is damaged.") from None
            produced += len(piece)
            _check_sizes(produced, consumed, limits)
            if piece:
                yield piece
            if decompressor.eof:
                if decompressor.unused_data:
                    raise DamagedBackupError("Something follows the end of the backup.")
                break
            data = decompressor.unconsumed_tail
            # A full piece may leave output inside zlib even with no input left.
            if not data and len(piece) < _PIECE_BYTES:
                break
    if not consumed:
        raise NotABackupError("This file does not hold a PDM backup.")
    if not decompressor.eof:
        raise DamagedBackupError("The backup is cut off.")


def read_lines(
    read_chunk: Callable[[], bytes], limits: BackupLimits
) -> Iterator[dict[str, Any]]:
    pending = bytearray()
    too_long = "A line of the backup is longer than allowed."
    for piece in _pieces(read_chunk, limits):
        searched = len(pending)
        pending += piece
        while (end := pending.find(b"\n", searched)) >= 0:
            if end > limits.max_line_bytes:
                raise BackupLimitError(too_long)
            line = bytes(pending[:end])
            del pending[: end + 1]
            searched = 0
            yield _parse(line)
        if len(pending) > limits.max_line_bytes:
            raise BackupLimitError(too_long)
    if pending:
        raise InvalidBackupError("The last line of the backup is incomplete.")
