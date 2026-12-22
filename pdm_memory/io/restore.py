# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Restore a backup into a new SQLite store.

The file is checked and loaded into a temporary store beside the destination,
which takes its name only when it is complete. The source store is never opened.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pdm_memory.core.signature import LinkRow, SignatureRecord
from pdm_memory.io._backup_check import _is_utf8
from pdm_memory.io._new_file import move_into_place, temporary_name
from pdm_memory.io.backup import (
    AlreadyRestoredError,
    BackupCollection,
    BackupHeader,
    BackupLimits,
    BackupManifest,
    BackupReader,
    BackupRecord,
    DestinationError,
    InvalidBackupError,
    open_backup,
)
from pdm_memory.storage.event_hash import _parse_iso
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver
from pdm_memory.storage.events import (
    EntityMentionRecord,
    EntityRecord,
    SourceEventRecord,
    entity_insert_row,
    event_insert_row,
    mention_insert_row,
)
from pdm_memory.storage.fields import (
    FieldMembershipRecord,
    RelationshipRecord,
    SignatureFieldMembershipRecord,
    membership_insert_row,
    relationship_insert_row,
    signature_membership_insert_row,
)

logger = logging.getLogger(__name__)

__all__ = [
    "PreparedRestore",
    "RestorePreview",
    "RestoreResult",
    "StoreFactory",
    "default_restore_name",
    "prepare_restore",
    "read_restore_info",
]

StoreFactory = Callable[[str], EventfulSQLiteDriver]

_BATCH = 500
_SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
_LABEL_TABLE = "pdm_restores"
_ABANDONED_SECONDS = 24 * 60 * 60


def _insert(table: str, columns: str) -> str:
    marks = ", ".join("?" * len(columns.split(",")))
    return f"INSERT INTO {table} ({columns}) VALUES ({marks})"


_WINDOW = "created_at, settled_at, end_settled_at"
_INSERTS: dict[str, tuple[str, type, Callable[[Any], tuple[Any, ...]]]] = {
    "source_event": (
        _insert(
            "pdm_source_events",
            "id, {user}, event_type, occurred_at, observed_at, ingested_at, source_system, "
            "provenance, raw_reference, content_hash, capture_authority_state, compliance_state, "
            "source_actor_ids, owner_entity_id",
        ),
        SourceEventRecord,
        event_insert_row,
    ),
    "entity": (
        _insert(
            "pdm_entities",
            "id, {user}, entity_type, canonical_name, canonical_norm, disambiguator, "
            "origin_field_id, aliases, current_state_version, created_at, dissolved_at, "
            "merged_into",
        ),
        EntityRecord,
        entity_insert_row,
    ),
    "mention": (
        _insert(
            "pdm_entity_mentions",
            "id, {user}, surface_form, surface_norm, source_event_id, signature_id, field_id, "
            "observed_at, entity_id, resolution, resolved_at, confidence",
        ),
        EntityMentionRecord,
        mention_insert_row,
    ),
    "field_membership": (
        _insert(
            "pdm_field_memberships",
            f"id, {{user}}, entity_id, field_id, role, valid_from, valid_to, state, derived_by, "
            f"{_WINDOW}",
        ),
        FieldMembershipRecord,
        membership_insert_row,
    ),
    "memory_field": (
        _insert(
            "pdm_signature_field_memberships",
            f"id, {{user}}, signature_id, field_id, weight, confidence, valid_from, valid_to, "
            f"derived_by, {_WINDOW}",
        ),
        SignatureFieldMembershipRecord,
        signature_membership_insert_row,
    ),
    "relationship": (
        _insert(
            "pdm_relationships",
            f"id, {{user}}, source_entity_id, target_entity_id, relationship_type, "
            f"directionality, valid_from, valid_to, state, derived_by, {_WINDOW}",
        ),
        RelationshipRecord,
        relationship_insert_row,
    ),
}

_TIME_KEYS = frozenset({
    "occurred_at", "observed_at", "ingested_at", "created_at", "dissolved_at", "resolved_at",
    "written_at", "valid_from", "valid_to", "settled_at", "end_settled_at", "last_retrieved",
    "t_deadline", "t_event_at", "due", "event_time", "report_time", "gap_from", "gap_to",
})

# Count names of the file, and the query for the same rows in a store.
_COUNTS: dict[str, str] = {
    "drawer": "pdm_drawers WHERE user = ?",
    "source_event": "pdm_source_events WHERE user = ?",
    "entity": "pdm_entities WHERE user = ?",
    "memory_current": "pdm_signatures WHERE user = ? AND is_deleted = 0",
    "memory_superseded": "pdm_signatures WHERE user = ? AND is_deleted = 1",
    "mention": "pdm_entity_mentions WHERE user = ?",
    "link": "pdm_links WHERE user = ?",
    "field_membership": "pdm_field_memberships WHERE user = ?",
    "memory_field": "pdm_signature_field_memberships WHERE user = ?",
    "relationship": "pdm_relationships WHERE user = ?",
    "coverage_gap": "pdm_coverage_gaps WHERE user = ?",
}


@dataclass(frozen=True)
class RestorePreview:
    manifest: BackupManifest
    destination: Path
    collections: tuple[BackupCollection, ...]
    not_restored: tuple[BackupCollection, ...]
    partial: bool


@dataclass(frozen=True)
class RestoreResult:
    backup_id: str
    exported_at: datetime
    restored_at: datetime
    destination: Path
    collections: tuple[BackupCollection, ...]
    not_restored: tuple[BackupCollection, ...]
    users: dict[str, str]  # collection id -> Memory user
    restored: dict[str, dict[str, int]]
    skipped: dict[str, dict[str, int]]  # collections not chosen
    partial: bool


def default_restore_name(
    header: BackupHeader, collections: Sequence[str] | None = None
) -> str:
    partial = collections is not None and not {item.id for item in header.collections} <= set(
        collections
    )
    return f"pdm-restored-{header.backup_id[:8]}{'-partial' if partial else ''}.db"


# -- the label ----------------------------------------------------------------


def _label_of(result: RestoreResult) -> str:
    def pairs(items: tuple[BackupCollection, ...]) -> list[list[str]]:
        return [[item.id, item.name] for item in items]

    return json.dumps({
        "backup_id": result.backup_id,
        "exported_at": result.exported_at.isoformat(),
        "restored_at": result.restored_at.isoformat(),
        "collections": pairs(result.collections),
        "not_restored": pairs(result.not_restored),
        "users": result.users,
        "restored": result.restored,
        "skipped": result.skipped,
        "partial": result.partial,
    })


def _result_from(label: str, destination: Path) -> RestoreResult:
    info = json.loads(label)
    return RestoreResult(
        backup_id=info["backup_id"],
        exported_at=_parse_iso(info["exported_at"]),
        restored_at=_parse_iso(info["restored_at"]),
        destination=destination,
        collections=tuple(BackupCollection(*item) for item in info["collections"]),
        not_restored=tuple(BackupCollection(*item) for item in info["not_restored"]),
        users=info["users"],
        restored=info["restored"],
        skipped=info["skipped"],
        partial=info["partial"],
    )


def _read_label(connection: sqlite3.Connection) -> str | None:
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (_LABEL_TABLE,)
    ).fetchone() is None:
        return None
    row = connection.execute(f"SELECT info FROM {_LABEL_TABLE}").fetchone()
    return row[0] if row else None


def read_restore_info(
    path: str | Path, *, store_factory: StoreFactory | None = None
) -> RestoreResult | None:
    """
    What restore made the store at ``path``, or None.

    Without a factory the file is read without being changed. With one, the
    factory opens the store and its errors pass through.
    """
    path = Path(path)
    if not path.is_file():
        return None
    if store_factory is not None:
        driver = store_factory(str(path))
        try:
            label = _read_label(driver._conn())
        finally:
            driver.close()
    else:
        try:
            with contextlib.closing(
                sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
            ) as connection:
                label = _read_label(connection)
        except sqlite3.DatabaseError:
            return None
    return _result_from(label, path) if label else None


# -- loading ------------------------------------------------------------------


def _parsed(data: dict[str, Any]) -> dict[str, Any]:
    return {
        key: _parse_iso(value) if key in _TIME_KEYS and value else value
        for key, value in data.items()
    }


class _Loader:
    """Writes checked records into the temporary store, memory rows and links in batches."""

    def __init__(self, driver: EventfulSQLiteDriver, users: dict[str, str]) -> None:
        self._driver = driver
        self._users = users
        self._memories: list[tuple[SignatureRecord, dict[str, Any]]] = []
        self._links: dict[str, list[LinkRow]] = {}
        self._pending_links = 0

    def add(self, record: BackupRecord) -> None:
        user = self._users[record.collection]
        kind = record.type
        if kind != "memory" and self._memories:
            self._save_memories()
        if kind == "memory":
            self._memory(user, record.data)
        elif kind == "drawer":
            self._driver._run(
                "INSERT INTO pdm_drawers (domain, {user}, description) VALUES (?, ?, ?) "
                "ON CONFLICT (domain, {user}) DO UPDATE SET description = excluded.description",
                (record.data["domain"], user, record.data["description"]),
            )
        elif kind == "link":
            self._links.setdefault(user, []).append(LinkRow(**_parsed(record.data)))
            self._pending_links += 1
            if self._pending_links >= _BATCH:
                self._write_links()
        elif kind == "coverage_gap":
            data = _parsed(record.data)
            self._driver.save_coverage_gap(user, data["source"], data["gap_from"], data["gap_to"])
        else:
            statement, row_type, values = _INSERTS[kind]
            self._driver._run(statement, values(row_type(user=user, **_parsed(record.data))))

    def finish(self) -> None:
        self._save_memories()
        self._write_links()

    def _write_links(self) -> None:
        for user, links in self._links.items():
            self._driver.write_links(user, links)
        self._links.clear()
        self._pending_links = 0

    def _memory(self, user: str, data: dict[str, Any]) -> None:
        values = _parsed(data)
        metadata = dict(data["metadata"])
        if data["revision"] != 1:
            metadata["revision"] = data["revision"]
        for key in ("supersedes", "superseded_by"):
            if data[key]:
                metadata[key] = data[key]
        kept = {key: data[key] for key in ("valid_from", "valid_to", "extra") if data[key]}
        if kept:
            metadata["_pdm_backup"] = kept
        fields = {
            key: values[key]
            for key in (
                "id", "source", "p_magnitude", "t_persistence", "phase_privilege",
                "effective_spike", "question_regime", "domain", "drawer_domain",
                "retrieval_count", "last_retrieved", "created_at",
                "validation_prediction_total", "validation_prediction_correct", "decay_rate",
                "t_deadline", "t_event_at", "urgency_rate", "validation_status", "direction",
                "outcome_source", "due", "watch_window", "outcome", "verdict", "event_time",
                "report_time", "idempotency_key",
            )
        }
        record = SignatureRecord(
            user=user,
            compressed_fact=data["compressed_fact"] or "",
            # The tag index is UTF-8; a tag it cannot hold stays in the row only.
            intent_tags=[tag for tag in data["intent_tags"] if _is_utf8(tag)],
            metadata=metadata,
            is_deleted=data["status"] == "superseded",
            **fields,
        )
        self._memories.append((record, data))
        if len(self._memories) >= _BATCH:
            self._save_memories()

    def _save_memories(self) -> None:
        if not self._memories:
            return
        results = self._driver.save_batch([record for record, _ in self._memories])
        if any(result.error for result in results):
            raise InvalidBackupError("A memory could not be stored.")
        for record, data in self._memories:
            if data["source_event_id"] or data["primary_entity_id"]:
                self._driver.link_signature(
                    record.id,
                    source_event_id=data["source_event_id"] or None,
                    primary_entity_id=data["primary_entity_id"] or None,
                    user=record.user,
                )
            if data["text_sha256"] is not None:
                # The text was never stored: put its hash back as it was.
                self._driver.update(
                    record.id,
                    user=record.user,
                    compressed_fact=f"[HASH:{data['text_sha256']}]",
                    compressed_fact_hash=data["text_sha256"],
                )
            if record.intent_tags != data["intent_tags"]:
                self._driver._run(
                    "UPDATE pdm_signatures SET intent_tags = ? WHERE id = ?",
                    (json.dumps(data["intent_tags"]), record.id),
                )
        self._memories.clear()


# -- restoring ----------------------------------------------------------------


class PreparedRestore:
    """A checked, loaded temporary store that ``commit`` moves to the destination."""

    def __init__(
        self,
        destination: Path,
        backup_id: str,
        chosen: tuple[BackupCollection, ...],
        users: dict[str, str],
        store_factory: StoreFactory | None,
    ) -> None:
        self._destination = destination
        self._backup_id = backup_id
        self._chosen = chosen
        self._users = users
        self._factory = store_factory
        self._temporary = temporary_name(destination, "restoring")
        self._driver: EventfulSQLiteDriver | None = None
        self._result: RestoreResult | None = None
        self.preview: RestorePreview

    # -- preparing ----------------------------------------------------------

    def _open_store(self) -> EventfulSQLiteDriver:
        if self._factory is None:
            # Private from the start: SQLite gives its side files the same mode.
            os.close(os.open(self._temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        driver = (self._factory or EventfulSQLiteDriver)(str(self._temporary))
        if self._factory is not None:
            for suffix in ("", *_SIDE_SUFFIXES):
                with contextlib.suppress(OSError):
                    os.chmod(f"{self._temporary}{suffix}", 0o600)
        driver.store_raw = True  # what the file holds is kept, whatever the driver hashes
        return driver

    def _load(self, reader: BackupReader) -> None:
        self._driver = self._open_store()
        with self._driver.transaction():
            loader = _Loader(self._driver, self._users)
            try:
                for record in reader:
                    if record.collection in self._users:
                        loader.add(record)
                loader.finish()
            except (sqlite3.IntegrityError, ValueError, OverflowError):
                # A row the store refuses; its message may quote a value, so it is not kept.
                raise InvalidBackupError("A record cannot be stored.") from None
            self._check_counts(reader.manifest)

    def _check_counts(self, manifest: BackupManifest) -> None:
        for collection_id, user in self._users.items():
            expected = manifest.counts.get(collection_id, {})
            for name, rows in _COUNTS.items():
                (found,) = self._driver._conn().execute(
                    f"SELECT COUNT(*) FROM {rows}", (user,)
                ).fetchone()
                wanted = expected.get(name, 0)
                # A memory whose drawer has no record still gets its drawer.
                if found < wanted or (found != wanted and name != "drawer"):
                    raise InvalidBackupError("The restored store does not match the backup.")

    def _prepare(self, reader: BackupReader) -> None:
        self._load(reader)
        manifest = reader.manifest
        left = tuple(c for c in manifest.header.collections if c not in self._chosen)
        self.preview = RestorePreview(
            manifest, self._destination, self._chosen, left, bool(left)
        )

    # -- finishing ----------------------------------------------------------

    def _check_destination(self) -> None:
        """The destination is free, with nothing beside it that SQLite would apply to it."""
        destination = self._destination
        if not destination.parent.is_dir():
            raise DestinationError(f"The folder {destination.parent} does not exist.")
        if os.path.lexists(destination):
            try:
                existing = read_restore_info(destination, store_factory=self._factory)
            except Exception:  # noqa: BLE001 - a store's own driver raises its own types
                existing = None
            if existing is not None and existing.backup_id == self._backup_id:
                raise AlreadyRestoredError(existing)
            raise DestinationError(f"{destination} already exists. Nothing was overwritten.")
        for suffix in _SIDE_SUFFIXES:
            if os.path.lexists(f"{destination}{suffix}"):
                raise DestinationError(
                    f"{destination}{suffix} is left from another database. "
                    "Remove it or choose another name."
                )

    def _write_label(self, result: RestoreResult) -> None:
        with self._driver.transaction():
            connection = self._driver._conn()
            connection.execute(
                f"CREATE TABLE IF NOT EXISTS {_LABEL_TABLE} "
                "(backup_id TEXT PRIMARY KEY, info TEXT NOT NULL)"
            )
            connection.execute(
                f"INSERT INTO {_LABEL_TABLE} VALUES (?, ?)",
                (result.backup_id, _label_of(result)),
            )

    def _checkpoint(self) -> None:
        """Leave the store as one file."""
        connection = self._driver._conn()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        (mode,) = connection.execute("PRAGMA journal_mode=DELETE").fetchone()
        if mode != "delete":
            raise DestinationError("The restored store could not be made into a single file.")

    def commit(self) -> RestoreResult:
        if self._result is not None:
            return self._result
        if self._driver is None:
            raise RuntimeError("this restore was discarded")
        manifest = self.preview.manifest
        chosen_ids = {item.id for item in self._chosen}
        result = RestoreResult(
            backup_id=manifest.header.backup_id,
            exported_at=manifest.header.exported_at,
            restored_at=datetime.now(tz=timezone.utc),
            destination=self._destination,
            collections=self._chosen,
            not_restored=self.preview.not_restored,
            users=dict(self._users),
            restored={c.id: manifest.counts.get(c.id, {}) for c in self._chosen},
            skipped={
                c.id: manifest.counts.get(c.id, {})
                for c in manifest.header.collections
                if c.id not in chosen_ids
            },
            partial=self.preview.partial,
        )
        try:
            self._check_destination()
            self._write_label(result)
            self._checkpoint()
            self._driver.close()
            move_into_place(self._temporary, self._destination)
        except BaseException:
            self._remove()
            raise
        self._driver = None
        self._result = result
        return result

    def discard(self) -> None:
        """Delete the temporary store. After a commit there is nothing to delete."""
        if self._result is None:
            self._remove()

    def _remove(self) -> None:
        """Close first, because Windows does not delete an open file."""
        driver, self._driver = self._driver, None
        try:
            if driver is not None:
                driver.close()
        except Exception as error:  # noqa: BLE001 - must not hide the first error
            logger.warning("[PDM-Restore] could not close a temporary store: %s", type(error))
        _delete_store(self._temporary)

    def __enter__(self) -> PreparedRestore:  # noqa: PYI034 - typing.Self needs 3.11
        return self

    def __exit__(self, *_: object) -> None:
        self.discard()


def _delete_store(path: Path) -> None:
    for name in (str(path), *(f"{path}{suffix}" for suffix in _SIDE_SUFFIXES)):
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass
        except OSError as error:
            logger.warning("[PDM-Restore] could not remove a temporary file: %s", type(error))


def _remove_abandoned(destination: Path) -> None:
    """Delete day-old temporary stores of ``destination``: they may hold readable text."""
    pattern = re.compile(
        rf"(\.{re.escape(destination.name)}\.restoring-[0-9a-f]{{8}})(-wal|-shm|-journal)?"
    )
    newest: dict[str, float] = {}
    if not destination.parent.is_dir():
        return
    for entry in os.scandir(destination.parent):
        if match := pattern.fullmatch(entry.name):
            # A store being written may have an old main file and a fresh journal.
            with contextlib.suppress(OSError):
                changed = entry.stat(follow_symlinks=False).st_mtime
                newest[match[1]] = max(changed, newest.get(match[1], changed))
    for name, changed in newest.items():
        if time.time() - changed > _ABANDONED_SECONDS:
            _delete_store(destination.parent / name)


def prepare_restore(
    path: str | Path,
    secret: str,
    destination: str | Path,
    *,
    user: str | None = None,
    collections: Sequence[str] | None = None,
    limits: BackupLimits | None = None,
    store_factory: StoreFactory | None = None,
) -> PreparedRestore:
    """
    Check the whole file and load it into a temporary store beside ``destination``.

    Nothing appears at ``destination`` until ``commit``. ``user`` renames the one
    restored collection; otherwise each restores under a user equal to its id.
    """
    destination = Path(destination)
    with open(path, "rb") as source, open_backup(source, secret, limits=limits) as reader:
        in_file = reader.header.collections
        wanted = {item.id for item in in_file} if collections is None else set(collections)
        if not wanted or wanted - {item.id for item in in_file}:
            raise ValueError("choose collections that the backup holds")
        chosen = tuple(item for item in in_file if item.id in wanted)
        if user is not None and len(chosen) != 1:
            raise ValueError("a user can be named only when one collection is restored")
        users = {item.id: user if user is not None else item.id for item in chosen}
        prepared = PreparedRestore(
            destination, reader.header.backup_id, chosen, users, store_factory
        )
        _remove_abandoned(destination)  # also when the destination is then refused
        prepared._check_destination()
        try:
            prepared._prepare(reader)
        except BaseException:
            prepared._remove()
            raise
    return prepared
