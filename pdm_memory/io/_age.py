# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""An age v1 file with one scrypt recipient, written and read as a stream.

The format is https://c2sp.org/age. Nothing here knows what the file holds.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import BinaryIO

from pdm_memory.io.backup_errors import (
    BackupLimitError,
    DamagedBackupError,
    NotABackupError,
    WrongSecretError,
)

WORK_FACTOR = 15
CHUNK_SIZE = 65536

_TAG_SIZE = 16
_VERSION_LINE = b"age-encryption.org/v1"
_SCRYPT_SALT_PREFIX = b"age-encryption.org/v1/scrypt"
_MAX_HEADER_BYTES = 16 * 1024
_BODY_COLUMNS = 64


def _primitives() -> SimpleNamespace:
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    except ImportError as error:
        raise ImportError(
            'Reading and writing backups needs cryptography: pip install "pdm-memory[backup]"'
        ) from error

    def derive(key: bytes, salt: bytes, info: bytes) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(key)

    def stretch(passphrase: str, salt: bytes, work_factor: int) -> bytes:
        return Scrypt(
            salt=_SCRYPT_SALT_PREFIX + salt, length=32, n=2**work_factor, r=8, p=1
        ).derive(passphrase.encode("utf-8"))

    return SimpleNamespace(
        derive=derive, stretch=stretch, cipher=ChaCha20Poly1305, InvalidTag=InvalidTag
    )


def _encode(data: bytes) -> bytes:
    return base64.b64encode(data).rstrip(b"=")


def _decode(text: bytes) -> bytes:
    """Unpadded base64 in its one canonical spelling."""
    try:
        data = base64.b64decode(text + b"=" * (-len(text) % 4), validate=True)
    except (binascii.Error, ValueError):
        raise DamagedBackupError("The start of the file is damaged.") from None
    if _encode(data) != text:
        raise DamagedBackupError("The start of the file is damaged.")
    return data


def _nonce(counter: int, final: bool) -> bytes:
    return counter.to_bytes(11, "big") + (b"\x01" if final else b"\x00")


def _header_mac(primitives: SimpleNamespace, file_key: bytes, signed_bytes: bytes) -> bytes:
    key = primitives.derive(file_key, b"", b"header")
    return hmac.new(key, signed_bytes, hashlib.sha256).digest()


def _read_exactly(source: BinaryIO, size: int) -> bytes:
    """``size`` bytes, or fewer only at the end of the source."""
    pieces: list[bytes] = []
    while size:
        piece = source.read(size)
        if not piece:
            break
        pieces.append(piece)
        size -= len(piece)
    return b"".join(pieces)


class AgeWriter:
    def __init__(self, out: BinaryIO, passphrase: str, *, work_factor: int = WORK_FACTOR) -> None:
        primitives = _primitives()
        file_key, salt, payload_nonce = os.urandom(16), os.urandom(16), os.urandom(16)
        wrap_key = primitives.stretch(passphrase, salt, work_factor)
        wrapped = primitives.cipher(wrap_key).encrypt(bytes(12), file_key, None)
        signed = b"\n".join([
            _VERSION_LINE,
            b"-> scrypt %s %d" % (_encode(salt), work_factor),
            _encode(wrapped),
            b"---",
        ])
        mac = _header_mac(primitives, file_key, signed)
        out.write(signed + b" " + _encode(mac) + b"\n" + payload_nonce)
        self._out = out
        self._cipher = primitives.cipher(primitives.derive(file_key, payload_nonce, b"payload"))
        self._pending = bytearray()
        self._counter = 0

    def write(self, data: bytes) -> None:
        self._pending += data
        # One chunk stays back: only ``finish`` knows which one is the last.
        while len(self._pending) > CHUNK_SIZE:
            self._seal(bytes(self._pending[:CHUNK_SIZE]), final=False)
            del self._pending[:CHUNK_SIZE]

    def finish(self) -> None:
        self._seal(bytes(self._pending), final=True)
        self._pending.clear()

    def _seal(self, plain: bytes, *, final: bool) -> None:
        self._out.write(self._cipher.encrypt(_nonce(self._counter, final), plain, None))
        self._counter += 1


@dataclass(frozen=True)
class _Stanza:
    args: tuple[bytes, ...]
    body: bytes


@dataclass(frozen=True)
class AgeHeader:
    stanzas: tuple[_Stanza, ...]
    signed_bytes: bytes
    mac: bytes


class _HeaderLines:
    """Header lines read one byte at a time, so nothing of the payload is consumed."""

    def __init__(self, source: BinaryIO) -> None:
        self._source = source
        self.read_bytes = bytearray()

    def next(self) -> bytes:
        start = len(self.read_bytes)
        while True:
            byte = self._source.read(1)
            if not byte:
                if start:
                    raise DamagedBackupError("The start of the file is cut off.")
                raise NotABackupError("This is not an encrypted backup file.")
            self.read_bytes += byte
            if len(self.read_bytes) > _MAX_HEADER_BYTES:
                raise NotABackupError("This is not an encrypted backup file.")
            if byte == b"\n":
                return bytes(self.read_bytes[start:-1])


def parse_header(source: BinaryIO) -> AgeHeader:
    lines = _HeaderLines(source)
    if lines.next() != _VERSION_LINE:
        raise NotABackupError("This is not an encrypted backup file.")
    stanzas: list[_Stanza] = []
    while True:
        line = lines.next()
        if line.startswith(b"--- "):
            break
        args = tuple(line[3:].split(b" "))
        if not line.startswith(b"-> ") or not all(re.fullmatch(rb"[!-~]+", arg) for arg in args):
            raise DamagedBackupError("The start of the file is damaged.")
        body = bytearray()
        while True:
            part = lines.next()
            if len(part) > _BODY_COLUMNS:
                raise DamagedBackupError("The start of the file is damaged.")
            body += part
            if len(part) < _BODY_COLUMNS:
                break
        stanzas.append(_Stanza(args, _decode(bytes(body))))
    mac = _decode(line[4:])
    if not stanzas or len(mac) != 32:
        raise DamagedBackupError("The start of the file is damaged.")
    signed = bytes(lines.read_bytes[: len(lines.read_bytes) - len(line) - 1]) + b"---"
    return AgeHeader(tuple(stanzas), signed, mac)


def check_mac(header: AgeHeader, file_key: bytes) -> None:
    expected = _header_mac(_primitives(), file_key, header.signed_bytes)
    if not hmac.compare_digest(expected, header.mac):
        raise DamagedBackupError("The start of the file is damaged.")


def read_payload(source: BinaryIO, file_key: bytes) -> Iterator[bytes]:
    """Plaintext chunks, each authenticated before it is handed out."""
    primitives = _primitives()
    payload_nonce = _read_exactly(source, 16)
    if len(payload_nonce) != 16:
        raise DamagedBackupError("The file is cut off.")
    cipher = primitives.cipher(primitives.derive(file_key, payload_nonce, b"payload"))

    def unseal(sealed: bytes, counter: int, final: bool) -> bytes | None:
        try:
            return cipher.decrypt(_nonce(counter, final), sealed, None)
        except primitives.InvalidTag:
            return None

    sealed = _read_exactly(source, CHUNK_SIZE + _TAG_SIZE)
    counter = 0
    while True:
        following = _read_exactly(source, CHUNK_SIZE + _TAG_SIZE)
        final = not following
        plain = unseal(sealed, counter, final) if len(sealed) >= _TAG_SIZE else None
        if plain is None:
            # A whole chunk that is authentic under the other final mark (bytes follow the
            # last chunk, or the last chunk is missing) is handed out before the refusal.
            full = len(sealed) == CHUNK_SIZE + _TAG_SIZE
            if full and (plain := unseal(sealed, counter, not final)) is not None:
                yield plain
            raise DamagedBackupError("The file is damaged or cut off.")
        if final and not plain and counter:
            raise DamagedBackupError("The file is damaged or cut off.")
        if plain:
            yield plain
        if final:
            return
        sealed, counter = following, counter + 1


class AgeReader:
    def __init__(self, source: BinaryIO, passphrase: str, *, max_work_factor: int = 18) -> None:
        primitives = _primitives()
        header = parse_header(source)
        if [stanza.args[0] for stanza in header.stanzas] != [b"scrypt"]:
            raise NotABackupError("This file is not locked with a recovery secret.")
        (stanza,) = header.stanzas
        if (
            len(stanza.args) != 3
            or len(salt := _decode(stanza.args[1])) != 16
            or not re.fullmatch(rb"[1-9][0-9]*", stanza.args[2])
            or len(stanza.body) != 16 + _TAG_SIZE
        ):
            raise DamagedBackupError("The start of the file is damaged.")
        digits = stanza.args[2]
        # int() refuses very long text with its own error, so the length is looked at first.
        if len(digits) > len(str(max_work_factor)) or int(digits) > max_work_factor:
            raise BackupLimitError(
                "Opening this file takes a higher work factor than the limit of "
                f"{max_work_factor}."
            )
        work_factor = int(digits)
        wrap_key = primitives.stretch(passphrase, salt, work_factor)
        try:
            file_key = primitives.cipher(wrap_key).decrypt(bytes(12), stanza.body, None)
        except primitives.InvalidTag:
            raise WrongSecretError() from None
        check_mac(header, file_key)
        self._chunks = read_payload(source, file_key)

    def read_chunk(self) -> bytes:
        return next(self._chunks, b"")
