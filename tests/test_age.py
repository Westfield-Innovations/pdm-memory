"""The age file layer, against the public CCTV vectors and a separate implementation."""

import hashlib
import io
import os
import zlib
from itertools import pairwise
from pathlib import Path

import pytest

from pdm_memory.io._age import (
    CHUNK_SIZE,
    AgeReader,
    AgeWriter,
    check_mac,
    parse_header,
    read_payload,
)
from pdm_memory.io.backup_errors import (
    BackupError,
    BackupLimitError,
    DamagedBackupError,
    NotABackupError,
    WrongSecretError,
)

VECTORS = Path(__file__).parent / "fixtures" / "age"


def _named(*prefixes):
    return sorted(path.name for path in VECTORS.iterdir() if path.name.startswith(prefixes))


def _vector(name):
    meta_bytes, body = (VECTORS / name).read_bytes().split(b"\n\n", 1)
    meta = dict(line.split(": ", 1) for line in meta_bytes.decode().split("\n"))
    if meta.get("compressed") == "zlib":
        body = zlib.decompress(body)
    return meta, body


def _seal(plain, passphrase):
    out = io.BytesIO()
    writer = AgeWriter(out, passphrase)
    writer.write(plain)
    writer.finish()
    return out.getvalue()


def _open_from(source, passphrase, **options):
    reader = AgeReader(source, passphrase, **options)
    pieces = []
    while chunk := reader.read_chunk():
        pieces.append(chunk)
    return b"".join(pieces)


def _open(sealed, passphrase, **options):
    return _open_from(io.BytesIO(sealed), passphrase, **options)


class Trickle:
    """A source that returns fewer bytes than asked."""

    def __init__(self, data, at_most):
        self._inner = io.BytesIO(data)
        self._at_most = at_most

    def read(self, size):
        return self._inner.read(min(size, self._at_most))


@pytest.mark.parametrize("name", _named("scrypt"))
def test_scrypt_vectors(name):
    meta, body = _vector(name)
    if meta["expect"] == "success":
        plain = _open(body, meta["passphrase"])
        assert hashlib.sha256(plain).hexdigest() == meta["payload"]
        return
    expected = (WrongSecretError, NotABackupError) if meta["expect"] == "no match" else BackupError
    with pytest.raises(expected):
        _open(body, meta.get("passphrase", "password"))


@pytest.mark.parametrize("name", _named("hmac", "stanza", "header", "version"))
def test_header_vectors(name):
    meta, body = _vector(name)
    if meta["expect"] == "header failure":
        with pytest.raises(BackupError):
            parse_header(io.BytesIO(body))
        return
    header = parse_header(io.BytesIO(body))
    file_key = bytes.fromhex(meta["file key"])
    if meta["expect"] == "HMAC failure":
        with pytest.raises(DamagedBackupError):
            check_mac(header, file_key)
    else:
        check_mac(header, file_key)


@pytest.mark.parametrize("name", _named("stream"))
def test_stream_vectors(name):
    meta, body = _vector(name)
    source = io.BytesIO(body)
    parse_header(source)
    pieces = []

    def consume():
        # extend keeps the chunks that arrive before a refusal
        pieces.extend(read_payload(source, bytes.fromhex(meta["file key"])))

    if meta["expect"] == "success":
        consume()
    else:
        with pytest.raises(DamagedBackupError):
            consume()
    if "payload" in meta:
        assert hashlib.sha256(b"".join(pieces)).hexdigest() == meta["payload"]


SIZES = [0, 1, CHUNK_SIZE - 1, CHUNK_SIZE, CHUNK_SIZE + 1, 3 * CHUNK_SIZE]


@pytest.mark.parametrize("size", SIZES)
def test_what_is_written_reads_back(size):
    plain = os.urandom(size)
    assert _open(_seal(plain, "secret"), "secret") == plain


@pytest.mark.parametrize("size", SIZES)
def test_a_separate_implementation_reads_our_files_and_we_read_its(size):
    pyrage = pytest.importorskip("pyrage")
    plain = os.urandom(size)
    assert pyrage.passphrase.decrypt(_seal(plain, "secret"), "secret") == plain
    theirs = pyrage.passphrase.encrypt(plain, "secret")
    assert _open(theirs, "secret", max_work_factor=22) == plain


def test_a_source_may_return_fewer_bytes_than_asked():
    plain = os.urandom(CHUNK_SIZE + 100)
    assert _open_from(Trickle(_seal(plain, "secret"), at_most=7), "secret") == plain


def _header_line_ends():
    sealed = _seal(b"", "secret")
    ends = [0]
    for _ in range(4):
        ends.append(sealed.index(b"\n", ends[-1]) + 1)
    return ends


LINE_ENDS = _header_line_ends()
HEADER_LENGTH = LINE_ENDS[-1]
BODY_START = HEADER_LENGTH + 16
SEALED_CHUNK = CHUNK_SIZE + 16

CUTS = (
    [(start + end) // 2 for start, end in pairwise(LINE_ENDS)]
    + [BODY_START]
    + [BODY_START + number * SEALED_CHUNK for number in (1, 2)]
    + [BODY_START + number * SEALED_CHUNK + SEALED_CHUNK // 2 for number in (0, 1, 2)]
)
FLIPS = [
    LINE_ENDS[1] + len("-> scrypt ") + 3,  # salt
    LINE_ENDS[2] + 3,  # wrapped key
    LINE_ENDS[3] + len("--- ") + 3,  # MAC
    HEADER_LENGTH + 3,  # nonce
    BODY_START + 100,
    BODY_START + SEALED_CHUNK + 100,
    BODY_START + 2 * SEALED_CHUNK + 100,
]


def cut_at(length):
    return lambda sealed: sealed[:length]


def flip_byte(position):
    return lambda sealed: sealed[:position] + bytes([sealed[position] ^ 1]) + sealed[position + 1:]


def add_bytes(extra):
    return lambda sealed: sealed + extra


def swap_first_two_chunks(sealed):
    first = sealed[BODY_START:BODY_START + SEALED_CHUNK]
    second = sealed[BODY_START + SEALED_CHUNK:BODY_START + 2 * SEALED_CHUNK]
    return sealed[:BODY_START] + second + first + sealed[BODY_START + 2 * SEALED_CHUNK:]


@pytest.mark.parametrize(
    "change",
    [cut_at(length) for length in CUTS]
    + [flip_byte(position) for position in FLIPS]
    + [add_bytes(b"x"), swap_first_two_chunks],
)
def test_any_change_is_refused(change):
    with pytest.raises((DamagedBackupError, WrongSecretError, NotABackupError)):
        _open(change(_seal(os.urandom(3 * CHUNK_SIZE), "secret")), "secret")


def test_the_right_error_for_each_cause():
    sealed = _seal(b"x", "secret")
    with pytest.raises(WrongSecretError):
        _open(sealed, "other")
    with pytest.raises(NotABackupError):
        _open(b"PK\x03\x04", "secret")
    with pytest.raises(NotABackupError):
        _open(b"", "secret")
    with pytest.raises(BackupLimitError):
        _open(sealed, "secret", max_work_factor=14)
    assert b" 15\n" in sealed[:120]


@pytest.mark.parametrize("factor", [b"19", b"9" * 5000])
def test_a_work_factor_above_the_limit_is_refused_however_long(factor):
    sealed = _seal(b"x", "secret").replace(b" 15\n", b" " + factor + b"\n", 1)
    with pytest.raises(BackupLimitError):
        _open(sealed, "secret")
