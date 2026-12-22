"""The compressed line layer and its limits."""

import gzip
import tracemalloc

import pytest

from pdm_memory.io import _backup_lines
from pdm_memory.io._backup_lines import BackupLimits, LineWriter, read_lines
from pdm_memory.io.backup_errors import (
    BackupLimitError,
    DamagedBackupError,
    InvalidBackupError,
    NotABackupError,
)


def _pack(lines):
    pieces = []
    writer = LineWriter(pieces.append)
    for line in lines:
        writer.write(line)
    writer.finish()
    return b"".join(pieces)


def _chunks(data):
    pieces = iter([data[start:start + 65536] for start in range(0, len(data), 65536)])
    return lambda: next(pieces, b"")


def test_lines_round_trip_and_unpack_with_gunzip():
    lines = [
        {"type": "a", "text": "мир 🙂 \u2028"},
        {"type": "b", "half": "\ud800"},
        {"n": 0.1 + 0.2},
    ]
    packed = _pack(lines)
    assert list(read_lines(_chunks(packed), BackupLimits())) == lines
    assert gzip.decompress(packed).count(b"\n") == 3
    assert packed[4:8] == b"\0\0\0\0" and packed[3] == 0  # no time or name inside


@pytest.mark.parametrize("change", [
    lambda packed: packed[:-5],
    lambda packed: packed + b"x",
    lambda packed: packed + gzip.compress(b"{}\n"),
    lambda packed: packed[:-8] + bytes([packed[-8] ^ 1]) + packed[-7:],  # the checksum
])
def test_a_broken_gzip_stream_is_damaged(change):
    with pytest.raises(DamagedBackupError):
        list(read_lines(_chunks(change(_pack([{"a": 1}]))), BackupLimits()))


@pytest.mark.parametrize("raw", [b"hello", b""])
def test_something_that_is_not_gzip_is_not_a_backup(raw):
    with pytest.raises(NotABackupError):
        list(read_lines(_chunks(raw), BackupLimits()))


@pytest.mark.parametrize("raw", [
    b"[1]\n", b"{\n", b'{"a":NaN}\n', b'{"a":1e999}\n', b'{"a":1}', b"\n", b"\xff\n",
    b"[" * 100_000 + b"\n",
])
def test_an_unreadable_line_is_invalid(raw):
    with pytest.raises(InvalidBackupError):
        list(read_lines(_chunks(gzip.compress(raw)), BackupLimits()))


def test_an_endless_line_is_stopped_in_little_memory():
    bomb = gzip.compress(b'{"a":"' + b"0" * 200_000_000)  # about 200 KB packed
    tracemalloc.start()
    try:
        with pytest.raises(BackupLimitError):
            list(read_lines(_chunks(bomb), BackupLimits(max_line_bytes=1_000_000)))
        assert tracemalloc.get_traced_memory()[1] < 8_000_000
    finally:
        tracemalloc.stop()


def test_expansion_is_limited_after_the_floor(monkeypatch):
    monkeypatch.setattr(_backup_lines, "EXPANSION_FLOOR", 1_000_000)
    many = gzip.compress(b'{"a":0}\n' * 1_000_000)
    with pytest.raises(BackupLimitError):
        for _ in read_lines(_chunks(many), BackupLimits()):
            pass
    assert sum(1 for _ in read_lines(_chunks(many), BackupLimits(max_expansion=2000))) == 1_000_000


def test_total_size_is_limited():
    with pytest.raises(BackupLimitError):
        list(read_lines(_chunks(_pack([{"a": "x" * 5000}])), BackupLimits(max_plain_bytes=4000)))


def test_a_line_too_long_to_read_back_is_not_written(monkeypatch):
    monkeypatch.setattr(_backup_lines, "MAX_LINE_BYTES", 100)
    with pytest.raises(InvalidBackupError):
        _pack([{"a": "x" * 200}])
