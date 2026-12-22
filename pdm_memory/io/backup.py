# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""The portable backup format: JSON Lines, compressed with gzip, inside an age file.

It needs no store, so a server without one reads and writes the same files.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, BinaryIO, Literal

from pdm_memory.io._age import AgeReader, AgeWriter
from pdm_memory.io._backup_check import (
    RECORD_TYPES,
    REFERENCES,
    RecordChecker,
    _is_time,
    _is_utf8,
)
from pdm_memory.io._backup_lines import BackupLimits, LineWriter, read_lines
from pdm_memory.io.backup_errors import (
    AlreadyRestoredError,
    BackupError,
    BackupLimitError,
    BackupSourceError,
    DamagedBackupError,
    DestinationError,
    InvalidBackupError,
    NotABackupError,
    RecoverySecretError,
    UnsupportedBackupError,
    WrongSecretError,
)
from pdm_memory.io.recovery_secret import new_recovery_secret, normalize_recovery_secret
from pdm_memory.storage.event_hash import _parse_iso

__all__ = [
    "RECORD_TYPES",
    "SCHEMA_VERSION",
    "AlreadyRestoredError",
    "BackupCollection",
    "BackupError",
    "BackupHeader",
    "BackupLimitError",
    "BackupLimits",
    "BackupManifest",
    "BackupReader",
    "BackupRecord",
    "BackupSourceError",
    "DamagedBackupError",
    "DestinationError",
    "InvalidBackupError",
    "NotABackupError",
    "RecoverySecretError",
    "UnsupportedBackupError",
    "WrongSecretError",
    "new_recovery_secret",
    "normalize_recovery_secret",
    "open_backup",
    "remap_record",
    "verify_backup",
    "write_backup",
]

SCHEMA_VERSION: int = 1

_FORMAT = "pdm-backup"
_HEADER_KEYS = frozenset({
    "type", "format", "schema_version", "backup_id", "exported_at", "producer", "scope",
    "collections",
})


@dataclass(frozen=True)
class BackupCollection:
    id: str
    name: str


@dataclass(frozen=True)
class BackupRecord:
    type: str  # one of RECORD_TYPES
    collection: str  # BackupCollection.id
    data: dict[str, Any] = field(repr=False)  # JSON values only; holds memory text
    original_id: str | None = None  # the id the row has in the file


@dataclass(frozen=True)
class BackupHeader:
    schema_version: int
    backup_id: str
    exported_at: datetime
    producer: str
    scope: Literal["all", "selection"]
    collections: tuple[BackupCollection, ...]


@dataclass(frozen=True)
class BackupManifest:
    header: BackupHeader
    counts: dict[str, dict[str, int]]  # collection id -> name -> count
    omitted: dict[str, int]


def _is_uuid(value: Any) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except (AttributeError, TypeError, ValueError):
        return False


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and _is_utf8(value)


def _check_header(header: BackupHeader) -> BackupHeader:
    ids = [item.id for item in header.collections]
    if not (
        _is_uuid(header.backup_id)
        and _is_text(header.producer)
        and header.scope in ("all", "selection")
        and all(_is_text(item.id) and item.id for item in header.collections)
        and all(_is_text(item.name) for item in header.collections)
        and len(set(ids)) == len(ids)
    ):
        raise InvalidBackupError("The description at the start of the backup is not valid.")
    return header


def _header_from(line: dict[str, Any]) -> BackupHeader:
    if line.get("type") != "header" or line.get("format") != _FORMAT:
        raise NotABackupError("This file does not hold a PDM backup.")
    version = line.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise UnsupportedBackupError(
            "This backup was made in a format this version of pdm-memory does not know."
        )
    if set(line) - _HEADER_KEYS:
        raise UnsupportedBackupError("The backup header has a key this version does not know.")
    try:
        exported = line["exported_at"]
        if not (isinstance(exported, str) and _is_time(exported)):
            raise ValueError
        collections = tuple(
            BackupCollection(item["id"], item["name"]) for item in line["collections"]
        )
        header = BackupHeader(
            version, line["backup_id"], _parse_iso(exported), line["producer"],
            line["scope"], collections,
        )
    except (KeyError, TypeError, ValueError):
        raise InvalidBackupError(
            "The description at the start of the backup is not valid."
        ) from None
    return _check_header(header)


def _checked_counts(omitted: Any) -> dict[str, int]:
    if not isinstance(omitted, Mapping) or not all(
        _is_text(name) and type(count) is int and count >= 0
        for name, count in omitted.items()
    ):
        raise InvalidBackupError("The counts of what was left out are not valid.")
    return dict(omitted)


def write_backup(
    out: BinaryIO,
    secret: str,
    *,
    collections: Sequence[BackupCollection],
    records: Iterable[BackupRecord],
    scope: Literal["all", "selection"],
    producer: str,
    exported_at: datetime,
    backup_id: str | None = None,
    omitted: Mapping[str, int] | None = None,
) -> BackupManifest:
    """
    Write one encrypted backup to ``out``. ``omitted`` is read after ``records``.

    A record is written only after its checks pass. References are checked at the
    end, so after any error what was written is not a backup: discard it.
    """
    secret = normalize_recovery_secret(secret)
    if exported_at.tzinfo is None:
        exported_at = exported_at.replace(tzinfo=timezone.utc)
    header = _check_header(BackupHeader(
        SCHEMA_VERSION, backup_id or str(uuid.uuid4()), exported_at, producer, scope,
        tuple(collections),
    ))
    age = AgeWriter(out, secret)
    lines = LineWriter(age.write)
    lines.write({
        "type": "header",
        "format": _FORMAT,
        "schema_version": header.schema_version,
        "backup_id": header.backup_id,
        "exported_at": header.exported_at.isoformat(),
        "producer": header.producer,
        "scope": header.scope,
        "collections": [{"id": item.id, "name": item.name} for item in header.collections],
    })
    checker = RecordChecker([item.id for item in header.collections])
    try:
        for record in records:
            checker.add(record.type, record.collection, record.data)
            lines.write(
                {"type": record.type, "collection": record.collection, "data": record.data}
            )
        counts = checker.finish()
    finally:
        checker.close()
    left_out = _checked_counts(omitted or {})
    lines.write({"type": "end", "counts": counts, "omitted": left_out})
    lines.finish()
    age.finish()
    return BackupManifest(header, counts, left_out)


class BackupReader:
    """
    The records of one open backup, readable once.

    Each record is authenticated as it arrives, but only a loop that ends without
    an error shows the file was complete; ``manifest`` exists only then.
    """

    def __init__(
        self, header: BackupHeader, lines: Iterator[dict[str, Any]], limits: BackupLimits
    ) -> None:
        self.header = header
        self._lines = lines
        self._limits = limits
        self._checker = RecordChecker([item.id for item in header.collections])
        self._manifest: BackupManifest | None = None
        self._started = False

    @property
    def manifest(self) -> BackupManifest:
        if self._manifest is None:
            raise RuntimeError("the manifest is known only after every record has been read")
        return self._manifest

    def __iter__(self) -> Iterator[BackupRecord]:
        if self._started:
            raise RuntimeError("a backup can be read through only once")
        self._started = True
        return self._records()

    def _records(self) -> Iterator[BackupRecord]:
        manifest: BackupManifest | None = None
        read = 0
        try:
            for line in self._lines:
                if manifest is not None:
                    raise InvalidBackupError("Something follows the last line of the backup.")
                kind = line.get("type")
                if kind == "end":
                    manifest = self._end(line)
                    continue
                if kind == "header":
                    raise InvalidBackupError("The backup has a second header.")
                if set(line) - {"type", "collection", "data"}:
                    raise UnsupportedBackupError(
                        "A record has a key this version does not know."
                    )
                read += 1
                if self._limits.max_records is not None and read > self._limits.max_records:
                    raise BackupLimitError("The backup holds more records than allowed.")
                data = self._checker.add(kind, line.get("collection"), line.get("data"))
                yield BackupRecord(kind, line["collection"], data, data.get("id"))
            if manifest is None:
                raise InvalidBackupError("The backup ends before its last line.")
            self._manifest = manifest
        finally:
            self._checker.close()

    def _end(self, line: dict[str, Any]) -> BackupManifest:
        if set(line) != {"type", "counts", "omitted"}:
            raise InvalidBackupError("The last line of the backup is not valid.")
        counts = self._checker.finish()
        if line["counts"] != counts:
            raise InvalidBackupError("The backup does not hold as many records as it states.")
        return BackupManifest(self.header, counts, _checked_counts(line["omitted"]))

    def __enter__(self) -> BackupReader:  # noqa: PYI034 - typing.Self needs 3.11
        return self

    def __exit__(self, *_: object) -> None:
        self._checker.close()


def open_backup(
    source: BinaryIO, secret: str, *, limits: BackupLimits | None = None
) -> BackupReader:
    """Read up to the header, so a bad secret, format or version is raised here."""
    limits = limits or BackupLimits()
    age = AgeReader(
        source, normalize_recovery_secret(secret), max_work_factor=limits.max_work_factor
    )
    lines = read_lines(age.read_chunk, limits)
    try:
        first = next(lines, None)
    except InvalidBackupError:
        first = None
    if first is None:
        raise NotABackupError("This file does not hold a PDM backup.")
    return BackupReader(_header_from(first), lines, limits)


def verify_backup(
    source: BinaryIO, secret: str, *, limits: BackupLimits | None = None
) -> BackupManifest:
    """Read the whole file and return what it holds, or raise."""
    with open_backup(source, secret, limits=limits) as reader:
        for _record in reader:
            pass
        return reader.manifest


def remap_record(
    record: BackupRecord,
    namespace: uuid.UUID,
    *,
    only: Collection[str] | None = None,
) -> BackupRecord:
    """
    Give rows of the chosen types new ids, and point every reference to them there.

    The same id and namespace always give the same new id. ``original_id`` keeps
    the id the row has in the file.
    """
    chosen = RECORD_TYPES if only is None else only

    def renamed(old_id: str) -> str:
        return str(uuid.uuid5(namespace, old_id))

    data = dict(record.data)
    if record.type in chosen and data.get("id"):
        data["id"] = renamed(data["id"])
    for key, target in REFERENCES.get(record.type, {}).items():
        if target in chosen and data.get(key):
            data[key] = renamed(data[key])
    if record.type == "memory" and "memory" in chosen and data.get("metadata"):
        metadata = dict(data["metadata"])
        for key in ("contrary_to", "rests_on"):
            value = metadata.get(key)
            if isinstance(value, list):
                metadata[key] = [
                    renamed(item) if isinstance(item, str) and item else item for item in value
                ]
            elif isinstance(value, str) and value:
                metadata[key] = renamed(value)
        data["metadata"] = metadata
    return replace(record, data=data, original_id=record.original_id or record.data.get("id"))
