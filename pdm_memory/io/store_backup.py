# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Back up a local store: read it in one snapshot and decide what may leave.

Nothing known only from a forgotten memory is written. Ids are kept, as hashes,
in a private temporary database, so memory use does not grow with the store.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pdm_memory.io._backup_check import _SPEC, id_digest
from pdm_memory.io._new_file import move_into_place, temporary_name
from pdm_memory.io.backup import (
    BackupCollection,
    BackupManifest,
    BackupRecord,
    BackupSourceError,
    DestinationError,
    InvalidBackupError,
    normalize_recovery_secret,
    verify_backup,
    write_backup,
)
from pdm_memory.io.json_transfer import record_to_dict
from pdm_memory.storage.base import BaseStorage, StoreSnapshot
from pdm_memory.storage.event_hash import _parse_iso
from pdm_memory.storage.portable_errors import StoreError
from pdm_memory.storage.schema import mapping_to_record

logger = logging.getLogger(__name__)

__all__ = ["backup_store"]

_SCRATCH = """
CREATE TABLE mem (collection TEXT, digest BLOB, live INTEGER, prev BLOB, next BLOB,
    revision INTEGER, drawer BLOB, event BLOB, entity BLOB, numbered INTEGER,
    PRIMARY KEY (collection, digest)) WITHOUT ROWID;
CREATE TABLE wanted (collection TEXT, type TEXT, digest BLOB,
    PRIMARY KEY (collection, type, digest)) WITHOUT ROWID;
CREATE TABLE carried (collection TEXT, type TEXT, digest BLOB,
    PRIMARY KEY (collection, type, digest)) WITHOUT ROWID;
CREATE TABLE entity (collection TEXT, digest BLOB, merged BLOB,
    PRIMARY KEY (collection, digest)) WITHOUT ROWID;
CREATE TABLE support (collection TEXT, pressure BLOB, neighbor BLOB,
    PRIMARY KEY (collection, pressure, neighbor)) WITHOUT ROWID;
CREATE TABLE gap (digest BLOB PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE mention (digest BLOB PRIMARY KEY, id BLOB, resolved INTEGER) WITHOUT ROWID;
"""


def _time(value: Any) -> str | None:
    """A stored time with an offset; one stored without is UTC."""
    if not value:
        return None
    parsed = _parse_iso(str(value).strip())
    # One that cannot be read is kept as it is, so the checks refuse it: a null would
    # turn an ended window into an open one without a word.
    return parsed.isoformat() if parsed else str(value)


def _digest(record_type: str, row_id: Any) -> bytes | None:
    return id_digest(record_type, row_id) if isinstance(row_id, str) and row_id else None


def _column(row: Mapping[str, Any], name: str) -> Any:
    return row[name] if name in row.keys() else None  # noqa: SIM118 - sqlite3.Row


def _stored_revision(metadata: Mapping[str, Any]) -> int:
    revision = metadata.get("revision")
    return revision if type(revision) is int and 1 <= revision < 2**63 else 1


def _too_deep(record_type: str, row_id: Any) -> BackupSourceError:
    return BackupSourceError(
        f"The {record_type} {row_id!r} holds values nested too deeply to back up."
    )


class _Selection:
    """What may leave the chosen collections of one snapshot."""

    def __init__(
        self,
        snapshot: StoreSnapshot,
        collections: Sequence[BackupCollection],
        scope: str,
    ) -> None:
        self._snapshot = snapshot
        self._collections = collections
        self._scope = scope
        self._db = sqlite3.connect("")
        self._db.executescript(_SCRATCH)
        self.omitted: dict[str, int] = {}

    def close(self) -> None:
        self._db.close()

    # -- scratch ------------------------------------------------------------

    def _has(self, table: str, collection: str, record_type: str, row_id: Any) -> bool:
        digest = _digest(record_type, row_id)
        return digest is not None and self._db.execute(
            f"SELECT 1 FROM {table} WHERE collection = ? AND type = ? AND digest = ?",
            (collection, record_type, digest),
        ).fetchone() is not None

    def _carried(self, collection: str, record_type: str, row_id: Any) -> bool:
        return self._has("carried", collection, record_type, row_id)

    def _add(self, table: str, collection: str, record_type: str, row_id: Any) -> None:
        if digest := _digest(record_type, row_id):
            self._db.execute(
                f"INSERT OR IGNORE INTO {table} VALUES (?, ?, ?)",
                (collection, record_type, digest),
            )

    def _count(self, name: str, number: int = 1) -> None:
        if number:
            self.omitted[name] = self.omitted.get(name, 0) + number

    def _reference(self, collection: str, record_type: str, row_id: Any) -> Any:
        """``row_id`` if that row is carried; else None, counted if it named something."""
        if not row_id:
            return None
        if self._carried(collection, record_type, row_id):
            return row_id
        self._count("outside_references")
        return None

    def _rows(self, table: str, collection: str) -> Iterator[Mapping[str, Any]]:
        return self._snapshot.rows(table, collection)

    # -- selection ----------------------------------------------------------

    def select(self) -> None:
        for item in self._collections:
            self._select_memories(item.id)
            self._select_evidence(item.id)
            self._select_supports(item.id)

    def _select_memories(self, collection: str) -> None:
        for row in self._rows("pdm_signatures", collection):
            try:
                metadata = json.loads(row["metadata"] or "{}")
            except RecursionError:
                raise _too_deep("memory", row["id"]) from None
            self._db.execute(
                "INSERT INTO mem VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                (
                    collection,
                    id_digest("memory", row["id"]),
                    0 if row["is_deleted"] else 1,
                    _digest("memory", metadata.get("supersedes")),
                    _digest("memory", metadata.get("superseded_by")),
                    _stored_revision(metadata),
                    id_digest("drawer", row["drawer_domain"]),
                    _digest("source_event", _column(row, "source_event_id")),
                    _digest("entity", _column(row, "primary_entity_id")),
                ),
            )
        # Live memories, then every deleted revision that a carried one names and
        # that names it back. Any other deleted row is forgotten.
        # CROSS JOIN holds SQLite to this order; left free, it rescans the store per row.
        self._db.execute(
            "WITH RECURSIVE chain(digest) AS ("
            " SELECT digest FROM mem WHERE collection = :c AND live = 1"
            " UNION"
            " SELECT p.digest FROM chain"
            " CROSS JOIN mem s ON s.collection = :c AND s.digest = chain.digest"
            " CROSS JOIN mem p ON p.collection = :c AND p.digest = s.prev"
            " WHERE p.next = s.digest AND p.live = 0) "
            "INSERT INTO carried SELECT :c, 'memory', digest FROM chain",
            {"c": collection},
        )
        for record_type, column, table in (
            ("drawer", "drawer", "carried"),
            ("source_event", "event", "wanted"),
            ("entity", "entity", "wanted"),
        ):
            self._db.execute(
                f"INSERT OR IGNORE INTO {table} SELECT m.collection, '{record_type}', m.{column} "
                "FROM mem m JOIN carried c ON c.collection = m.collection "
                "AND c.type = 'memory' AND c.digest = m.digest "
                f"WHERE m.collection = ? AND m.{column} IS NOT NULL",
                (collection,),
            )
        self._number_revisions(collection)

    def _earlier(self, collection: str, digest: bytes) -> tuple[bytes, int] | None:
        return self._db.execute(
            "SELECT p.digest, p.revision FROM mem s "
            "JOIN mem p ON p.collection = s.collection AND p.digest = s.prev "
            "WHERE s.collection = ? AND s.digest = ? AND p.next = s.digest AND p.live = 0",
            (collection, digest),
        ).fetchone()

    def _number_revisions(self, collection: str) -> None:
        """Number from 1 each chain whose stored numbers are missing or do not rise."""
        heads = self._db.execute(
            "SELECT digest, revision FROM mem "
            "WHERE collection = ? AND live = 1 AND prev IS NOT NULL",
            (collection,),
        )
        for head, revision in heads:
            length, rising, current, number = 1, True, head, revision
            while earlier := self._earlier(collection, current):
                rising = rising and earlier[1] < number
                length, current, number = length + 1, earlier[0], earlier[1]
            if rising:
                continue
            current = head
            for position in range(length, 0, -1):
                self._db.execute(
                    "UPDATE mem SET numbered = ? WHERE collection = ? AND digest = ?",
                    (position, collection, current),
                )
                if earlier := self._earlier(collection, current):
                    current = earlier[0]

    def _select_evidence(self, collection: str) -> None:
        """The events and entities a carried memory, or its mention, points to."""
        for row in self._rows("pdm_entity_mentions", collection):
            if self._carried(collection, "memory", row["signature_id"]):
                self._add("wanted", collection, "source_event", row["source_event_id"])
                self._add("wanted", collection, "entity", row["entity_id"])
        for row in self._rows("pdm_entity_mentions", collection):
            if not row["signature_id"] and self._has(
                "wanted", collection, "source_event", row["source_event_id"]
            ):
                self._add("wanted", collection, "entity", row["entity_id"])
        for row in self._rows("pdm_source_events", collection):
            if self._has("wanted", collection, "source_event", row["id"]):
                self._add("carried", collection, "source_event", row["id"])
        for row in self._rows("pdm_entities", collection):
            self._db.execute(
                "INSERT INTO entity VALUES (?, ?, ?)",
                (collection, id_digest("entity", row["id"]), _digest("entity", row["merged_into"])),
            )
        # What the wanted entities were merged into, repeatedly, among those that exist.
        self._db.execute(
            "WITH RECURSIVE reached(digest) AS ("
            " SELECT digest FROM wanted WHERE collection = :c AND type = 'entity'"
            " UNION"
            " SELECT e.merged FROM reached CROSS JOIN entity e"
            " ON e.collection = :c AND e.digest = reached.digest WHERE e.merged IS NOT NULL) "
            "INSERT INTO carried SELECT :c, 'entity', r.digest FROM reached r "
            "CROSS JOIN entity e ON e.collection = :c AND e.digest = r.digest",
            {"c": collection},
        )

    # -- records ------------------------------------------------------------

    def records(self) -> Iterator[BackupRecord]:
        """Every carried record, in the order of ``RECORD_TYPES``."""
        for record_type, produce in (
            ("drawer", self._drawers),
            ("source_event", self._events),
            ("entity", self._entities),
            ("memory", self._memories),
            ("mention", self._mentions),
            ("link", self._links),
            ("field_membership", self._field_memberships),
            ("memory_field", self._memory_fields),
            ("relationship", self._relationships),
            ("coverage_gap", self._coverage_gaps),
        ):
            for item in self._collections:
                for data in produce(item.id):
                    try:
                        clean = self._clean(record_type, data)
                    except RecursionError:
                        raise _too_deep(record_type, data.get("id")) from None
                    yield BackupRecord(record_type, item.id, clean)

    def _clean(self, record_type: str, data: dict[str, Any]) -> dict[str, Any]:
        """
        Stored JSON allows NaN and infinity; the file does not. Each becomes null.

        A column that cannot be null is not changed: the backup stops and names the row.
        """

        def finite(value: Any) -> Any:
            if isinstance(value, float) and not math.isfinite(value):
                self._count("non_finite_values")
                return None
            if isinstance(value, dict):
                return {key: finite(item) for key, item in value.items()}
            if isinstance(value, list):
                return [finite(item) for item in value]
            return value

        for key, value in data.items():
            _, nullable, _ = _SPEC[record_type][key]
            if not nullable and isinstance(value, float) and not math.isfinite(value):
                row_id = data.get("id") or data.get("pressure_id")
                raise BackupSourceError(
                    f"The {record_type} {row_id!r} has a {key} that is not a finite number, "
                    "so the store cannot be backed up."
                )
        return {key: finite(value) for key, value in data.items()}

    def _drawers(self, collection: str) -> Iterator[dict[str, Any]]:
        for row in self._rows("pdm_drawers", collection):
            if self._carried(collection, "drawer", row["domain"]):
                yield {"domain": row["domain"], "description": row["description"]}

    def _events(self, collection: str) -> Iterator[dict[str, Any]]:
        for row in self._rows("pdm_source_events", collection):
            if not self._carried(collection, "source_event", row["id"]):
                continue
            data = {
                key: row[key]
                for key in (
                    "id", "event_type", "source_system", "raw_reference", "content_hash",
                    "capture_authority_state", "compliance_state", "owner_entity_id",
                )
            }
            for key in ("occurred_at", "observed_at", "ingested_at"):
                data[key] = _time(row[key])
            data["provenance"] = json.loads(row["provenance"] or "{}")
            data["source_actor_ids"] = json.loads(row["source_actor_ids"] or "[]")
            yield data

    def _entities(self, collection: str) -> Iterator[dict[str, Any]]:
        for row in self._rows("pdm_entities", collection):
            if not self._carried(collection, "entity", row["id"]):
                continue
            data = {
                key: row[key]
                for key in (
                    "id", "canonical_name", "entity_type", "disambiguator", "origin_field_id",
                    "current_state_version",
                )
            }
            data["created_at"] = _time(row["created_at"])
            data["dissolved_at"] = _time(row["dissolved_at"])
            data["aliases"] = json.loads(row["aliases"] or "[]")
            data["merged_into"] = self._reference(collection, "entity", row["merged_into"])
            yield data

    def _memories(self, collection: str) -> Iterator[dict[str, Any]]:
        for row in self._rows("pdm_signatures", collection):
            if self._carried(collection, "memory", row["id"]):
                yield self._memory(collection, row)

    def _memory(self, collection: str, row: Mapping[str, Any]) -> dict[str, Any]:
        record = mapping_to_record(row)
        data = record_to_dict(record)
        del data["user"]
        metadata = data["metadata"]
        kept = metadata.pop("_pdm_backup", None)
        kept = kept if isinstance(kept, dict) else {}
        metadata.pop("connection_id", None)
        has_revision = "revision" in metadata
        own_revision = metadata.pop("revision", None)
        previous = metadata.pop("supersedes", None)
        successor = metadata.pop("superseded_by", None)
        self._drop_outside(collection, metadata)

        digest = id_digest("memory", record.id)
        revision, numbered = self._db.execute(
            "SELECT revision, numbered FROM mem WHERE collection = ? AND digest = ?",
            (collection, digest),
        ).fetchone()
        earlier = self._earlier(collection, digest)
        if previous and not (earlier and earlier[0] == _digest("memory", previous)):
            self._count("outside_references")
            previous = None
        if not record.is_deleted and successor:
            self._count("outside_references")

        extra = kept.get("extra") or {}
        key = record.idempotency_key or None
        if key and record.is_deleted:
            # Only the latest revision may have a key, so an earlier one's travels in ``extra``.
            own = extra.get("pdm-memory")
            extra = {**extra, "pdm-memory": {**(own or {}), "idempotency_key": key}}
            key = None

        number = numbered or revision
        # A restore writes the number back only above 1; a chain's first is 1 anyway.
        comes_back = type(own_revision) is int and own_revision == number
        if has_revision and not (comes_back and (number > 1 or previous or successor)):
            self._count("metadata_revision")

        data.update(
            status="superseded" if record.is_deleted else "current",
            revision=number,
            superseded_by=successor if record.is_deleted else None,
            supersedes=previous or None,
            valid_from=kept.get("valid_from"),
            valid_to=kept.get("valid_to"),
            extra=extra,
            source_event_id=self._reference(
                collection, "source_event", _column(row, "source_event_id")
            ),
            primary_entity_id=self._reference(
                collection, "entity", _column(row, "primary_entity_id")
            ),
            idempotency_key=key,
            text_sha256=None,
        )
        text_hash = row["compressed_fact_hash"]
        if record.compressed_fact == f"[HASH:{text_hash}]":
            data.update(compressed_fact=None, text_sha256=text_hash)
        if data["validation_status"] == "VALIDATED" and self._lost_a_support(collection, record.id):
            data["validation_status"] = "REOPENED"
        return data

    def _drop_outside(self, collection: str, metadata: dict[str, Any]) -> None:
        for key in ("contrary_to", "rests_on"):
            value = metadata.get(key)
            if isinstance(value, list):
                metadata[key] = [
                    item
                    for item in value
                    if not isinstance(item, str) or self._reference(collection, "memory", item)
                ]
            elif isinstance(value, str) and not self._reference(collection, "memory", value):
                del metadata[key]

    def _lost_a_support(self, collection: str, memory_id: str) -> bool:
        """
        True if a support link will be left out though its support is not forgotten.

        Such a support is outside the collection, so the restored copy could not
        tell whether it is in doubt.
        """
        for (neighbor,) in self._db.execute(
            "SELECT neighbor FROM support WHERE collection = ? AND pressure = ?",
            (collection, id_digest("memory", memory_id)),
        ):
            known = self._db.execute(
                "SELECT 1 FROM mem WHERE collection = ? AND digest = ?", (collection, neighbor)
            ).fetchone()
            if known is None:
                return True
        return False

    def _select_supports(self, collection: str) -> None:
        for row in self._rows("pdm_links", collection):
            if row["kind"] == "support":
                self._db.execute(
                    "INSERT OR IGNORE INTO support VALUES (?, ?, ?)",
                    (
                        collection,
                        id_digest("memory", row["pressure_id"]),
                        id_digest("memory", row["neighbor_id"]),
                    ),
                )

    def _carried_mentions(self, collection: str) -> Iterator[tuple[Mapping[str, Any], str, bytes]]:
        """Each carried mention, the event it keeps, and a digest of what makes it one row."""
        for row in self._rows("pdm_entity_mentions", collection):
            signature = row["signature_id"]
            event = row["source_event_id"]
            if signature:
                if not self._carried(collection, "memory", signature):
                    continue
            elif not self._carried(collection, "source_event", event):
                continue
            if not self._carried(collection, "source_event", event):
                event = ""
            same = json.dumps([collection, event, signature, row["surface_form"]])
            yield row, event, id_digest("mention", same)

    def _mentions(self, collection: str) -> Iterator[dict[str, Any]]:
        # Clearing an unknown event can make two mentions one row. A resolved one wins.
        for row, _, digest in self._carried_mentions(collection):
            self._db.execute(
                "INSERT INTO mention VALUES (?, ?, ?) ON CONFLICT (digest) DO UPDATE "
                "SET id = excluded.id, resolved = 1 WHERE excluded.resolved > mention.resolved",
                (digest, id_digest("mention", row["id"]), int(bool(row["entity_id"]))),
            )
        for row, event, digest in self._carried_mentions(collection):
            (kept,) = self._db.execute(
                "SELECT id FROM mention WHERE digest = ?", (digest,)
            ).fetchone()
            if kept != id_digest("mention", row["id"]):
                self._count("duplicate_mentions")
                continue
            if row["source_event_id"] and not event:
                self._count("outside_references")
            data = {
                key: row[key]
                for key in ("id", "surface_form", "field_id", "resolution", "confidence")
            }
            data["signature_id"] = row["signature_id"]
            data["observed_at"] = _time(row["observed_at"])
            data["resolved_at"] = _time(row["resolved_at"])
            data["source_event_id"] = event
            data["entity_id"] = self._reference(collection, "entity", row["entity_id"])
            yield data

    def _links(self, collection: str) -> Iterator[dict[str, Any]]:
        for row in self._rows("pdm_links", collection):
            ends = [
                self._carried(collection, "memory", row[key])
                for key in ("pressure_id", "neighbor_id")
            ]
            if not all(ends):
                # One between forgotten memories only is not counted: that number
                # is not recorded.
                self._count("outside_references", int(any(ends)))
                continue
            data = {
                key: row[key]
                for key in ("pressure_id", "neighbor_id", "kind", "status_at_write", "v_at_write")
            }
            data["written_at"] = _time(row["written_at"])
            yield data

    def _field_rows(
        self, table: str, collection: str, keys: Sequence[str], ends: Sequence[tuple[str, str]]
    ) -> Iterator[dict[str, Any]]:
        """Membership and relationship rows whose every endpoint is carried."""
        for row in self._rows(table, collection):
            if not all(self._carried(collection, kind, row[key]) for key, kind in ends):
                continue
            data = {key: row[key] for key in ("id", *(key for key, _ in ends), *keys)}
            for key in ("valid_from", "valid_to", "created_at", "settled_at", "end_settled_at"):
                data[key] = _time(row[key])
            yield data

    def _field_memberships(self, collection: str) -> Iterator[dict[str, Any]]:
        return self._field_rows(
            "pdm_field_memberships", collection, ("field_id", "role", "state", "derived_by"),
            (("entity_id", "entity"),),
        )

    def _memory_fields(self, collection: str) -> Iterator[dict[str, Any]]:
        return self._field_rows(
            "pdm_signature_field_memberships", collection,
            ("field_id", "weight", "confidence", "derived_by"),
            (("signature_id", "memory"),),
        )

    def _relationships(self, collection: str) -> Iterator[dict[str, Any]]:
        return self._field_rows(
            "pdm_relationships", collection,
            ("relationship_type", "directionality", "state", "derived_by"),
            (("source_entity_id", "entity"), ("target_entity_id", "entity")),
        )

    def _claimed_sources(self, collection: str) -> set[str]:
        """Sources a carried claim names. Sources, not records: the set stays small."""
        return {
            row["outcome_source"]
            for row in self._rows("pdm_signatures", collection)
            if row["direction"] and self._carried(collection, "memory", row["id"])
        }

    def _coverage_gaps(self, collection: str) -> Iterator[dict[str, Any]]:
        sources = None if self._scope == "all" else self._claimed_sources(collection)
        for row in self._rows("pdm_coverage_gaps", collection):
            if sources is not None and row["source"] not in sources:
                continue
            data = {
                "source": row["source"],
                "gap_from": _time(row["gap_from"]),
                "gap_to": _time(row["gap_to"]),
            }
            digest = id_digest("coverage_gap", json.dumps([collection, *data.values()]))
            if self._db.execute("INSERT OR IGNORE INTO gap VALUES (?)", (digest,)).rowcount:
                yield data


def backup_store(
    storage: BaseStorage,
    path: str | Path,
    secret: str,
    *,
    collections: Sequence[BackupCollection],
    scope: Literal["all", "selection"] = "all",
) -> BackupManifest:
    """
    Write an encrypted backup of chosen collections of a local store, from one snapshot.

    A collection id is a ``user`` of the store. The file takes its name only after
    it has been read back completely, and an existing file is never overwritten.
    """
    path = Path(path)
    secret = normalize_recovery_secret(secret)
    if os.path.lexists(path):
        raise DestinationError(f"{path} already exists. Nothing was overwritten.")
    try:
        opened = storage.read_snapshot()
    except (AttributeError, NotImplementedError):
        raise BackupSourceError(
            f"{type(storage).__name__} cannot be backed up from here."
        ) from None

    from pdm_memory import __version__

    temporary = temporary_name(path, "writing")
    entered = False
    try:
        exported_at = datetime.now(tz=timezone.utc)
        with opened as snapshot:
            entered = True
            selection = _Selection(snapshot, collections, scope)
            try:
                selection.select()
                with open(temporary, "xb") as out:
                    written = write_backup(
                        out,
                        secret,
                        collections=collections,
                        records=selection.records(),
                        scope=scope,
                        producer=f"pdm-memory/{__version__}",
                        exported_at=exported_at,
                        omitted=selection.omitted,
                    )
            finally:
                selection.close()
        with open(temporary, "rb") as source:
            if verify_backup(source, secret) != written:
                raise InvalidBackupError("The file does not read back as it was written.")
        move_into_place(temporary, path)
    except BaseException as error:
        try:
            temporary.unlink(missing_ok=True)
        except OSError as failure:
            logger.warning("[PDM-Backup] could not remove a temporary file: %s", type(failure))
        refused = isinstance(error, RuntimeError) and not isinstance(error, StoreError)
        if refused and not entered:  # the driver's own refusal
            raise BackupSourceError(
                "A store cannot be backed up inside an open transaction. "
                "Commit or roll it back first."
            ) from None
        raise
    return written
