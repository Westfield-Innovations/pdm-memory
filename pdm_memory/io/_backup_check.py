# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Which backup records are valid: keys, order, duplicates, references and history.

Ids are kept only as hashes in a private temporary database, so memory use does
not grow with the number of records.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from collections.abc import Sequence
from datetime import timezone
from typing import Any

from pdm_memory.io.backup_errors import InvalidBackupError, UnsupportedBackupError
from pdm_memory.storage.event_hash import _ISO_PATTERN, _parse_iso
from pdm_memory.storage.events import EntityMentionRecord, normalize_surface
from pdm_memory.storage.fields import (
    FieldMembershipRecord,
    RelationshipRecord,
    SignatureFieldMembershipRecord,
    normalize_field_id,
)

RECORD_TYPES: tuple[str, ...] = (
    "drawer",
    "source_event",
    "entity",
    "memory",
    "mention",
    "link",
    "field_membership",
    "memory_field",
    "relationship",
    "coverage_gap",
)

# Metadata keys a record may not carry: the first must not leave, the others have their own keys.
RESERVED_METADATA: tuple[str, ...] = (
    "connection_id",
    "revision",
    "supersedes",
    "superseded_by",
    "_pdm_backup",
)

_BATCH = 1000
_REQUIRED = object()


def _req(kind: Any) -> tuple[Any, bool, Any]:
    return kind, False, _REQUIRED


def _opt(kind: Any, default: Any = None) -> tuple[Any, bool, Any]:
    """An optional key. One with no default may also be null."""
    return kind, default is None, default


_SPEC: dict[str, dict[str, tuple[Any, bool, Any]]] = {
    "drawer": {"domain": _req("text"), "description": _opt("text", "")},
    "source_event": {
        "id": _req("id"),
        "event_type": _req("text"),
        "occurred_at": _req("time"),
        "observed_at": _req("time"),
        "ingested_at": _req("time"),
        "content_hash": _req("text"),
        "source_system": _opt("text", "chat"),
        "provenance": _opt("object", {}),
        "raw_reference": _opt("text", ""),
        "capture_authority_state": _opt("text", "unknown"),
        "compliance_state": _opt("text", "unknown"),
        "source_actor_ids": _opt("list", []),
        "owner_entity_id": _opt("text", ""),
    },
    "entity": {
        "id": _req("id"),
        "canonical_name": _req("text"),
        "created_at": _req("time"),
        "entity_type": _opt("text", "person"),
        "disambiguator": _opt("text", ""),
        "origin_field_id": _opt("text", ""),
        "aliases": _opt("list", []),
        "current_state_version": _opt("integer", 1),
        "dissolved_at": _opt("time"),
        "merged_into": _opt("text"),
    },
    "memory": {
        "id": _req("id"),
        "status": _req(frozenset({"current", "superseded"})),
        "compressed_fact": ("text", True, _REQUIRED),
        "text_sha256": _opt("text"),
        "created_at": _req("time"),
        "p_magnitude": _req("number"),
        "drawer_domain": _req("text"),
        "revision": _opt("integer", 1),
        "superseded_by": _opt("text"),
        "supersedes": _opt("text"),
        "valid_from": _opt("time"),
        "valid_to": _opt("time"),
        "source_event_id": _opt("text"),
        "primary_entity_id": _opt("text"),
        "idempotency_key": _opt("text"),
        "extra": _opt("object", {}),
        "source": _opt("text", "manual"),
        "t_persistence": _opt("number", 30.0),
        "phase_privilege": _opt("number", 1.0),
        "effective_spike": _opt("number"),
        "intent_tags": _opt("tags", []),
        "question_regime": _opt("text", "neutral"),
        "domain": _opt("text", "insight"),
        "retrieval_count": _opt("integer", 0),
        "last_retrieved": _opt("time"),
        "validation_prediction_total": _opt("integer", 0),
        "validation_prediction_correct": _opt("integer", 0),
        "decay_rate": _opt("number", 0.9),
        "t_deadline": _opt("time"),
        "t_event_at": _opt("time"),
        "urgency_rate": _opt("number", 2.0),
        "metadata": _opt("object", {}),
        "validation_status": _opt("text", "UNVALIDATED"),
        "direction": _opt("text", ""),
        "outcome_source": _opt("text", ""),
        "due": _opt("time"),
        "watch_window": _opt("number"),
        "outcome": _opt("text", ""),
        "verdict": _opt("text", ""),
        "event_time": _opt("time"),
        "report_time": _opt("time"),
    },
    "mention": {
        "id": _req("id"),
        "surface_form": _req("text"),
        "observed_at": _req("time"),
        "source_event_id": _opt("text", ""),
        "signature_id": _opt("text", ""),
        "field_id": _opt("text", ""),
        "entity_id": _opt("text"),
        "resolution": _opt("text", "unresolved"),
        "resolved_at": _opt("time"),
        "confidence": _opt("number"),
    },
    "link": {
        "pressure_id": _req("id"),
        "neighbor_id": _req("id"),
        "kind": _req(frozenset({"support", "coaccess"})),
        "status_at_write": _req("text"),
        "v_at_write": _req("number"),
        "written_at": _req("time"),
    },
    "field_membership": {
        "id": _req("id"),
        "entity_id": _req("id"),
        "field_id": _req("text"),
        "valid_from": _req("time"),
        "created_at": _req("time"),
        "role": _opt("text", ""),
        "valid_to": _opt("time"),
        "state": _opt("text", "active"),
        "derived_by": _opt("text", "sdk"),
        "settled_at": _opt("time"),
        "end_settled_at": _opt("time"),
    },
    "memory_field": {
        "id": _req("id"),
        "signature_id": _req("id"),
        "field_id": _req("text"),
        "valid_from": _req("time"),
        "created_at": _req("time"),
        "weight": _opt("number", 1.0),
        "confidence": _opt("number", 1.0),
        "valid_to": _opt("time"),
        "derived_by": _opt("text", "sdk"),
        "settled_at": _opt("time"),
        "end_settled_at": _opt("time"),
    },
    "relationship": {
        "id": _req("id"),
        "source_entity_id": _req("id"),
        "target_entity_id": _req("id"),
        "relationship_type": _req("text"),
        "valid_from": _req("time"),
        "created_at": _req("time"),
        "directionality": _opt("text", "directed"),
        "valid_to": _opt("time"),
        "state": _opt("text", "active"),
        "derived_by": _opt("text", "sdk"),
        "settled_at": _opt("time"),
        "end_settled_at": _opt("time"),
    },
    "coverage_gap": {"source": _req("text"), "gap_from": _req("time"), "gap_to": _req("time")},
}

# The store's own row types: making one applies the vocabulary rules a restore meets.
_STORE_ROWS: dict[str, type] = {
    "mention": EntityMentionRecord,
    "field_membership": FieldMembershipRecord,
    "memory_field": SignatureFieldMembershipRecord,
    "relationship": RelationshipRecord,
}

# Which key of each record type names a row of which type.
REFERENCES: dict[str, dict[str, str]] = {
    "entity": {"merged_into": "entity"},
    "memory": {
        "superseded_by": "memory",
        "supersedes": "memory",
        "source_event_id": "source_event",
        "primary_entity_id": "entity",
    },
    "mention": {"source_event_id": "source_event", "signature_id": "memory", "entity_id": "entity"},
    "link": {"pressure_id": "memory", "neighbor_id": "memory"},
    "field_membership": {"entity_id": "entity"},
    "memory_field": {"signature_id": "memory"},
    "relationship": {"source_entity_id": "entity", "target_entity_id": "entity"},
}

# Rows without an id of their own are identified, within a collection, by these keys.
_IDENTITY: dict[str, tuple[str, ...]] = {
    "drawer": ("domain",),
    "link": ("pressure_id", "neighbor_id", "kind"),
    "coverage_gap": ("source", "gap_from", "gap_to"),
}


def id_digest(record_type: str, row_id: str) -> bytes:
    return hashlib.blake2b(
        f"{record_type}\0{row_id}".encode("utf-8", "surrogatepass"), digest_size=16
    ).digest()


def _is_utf8(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_time(value: str) -> bool:
    match = _ISO_PATTERN.match(value)
    if match is None or not (match.group("offset") or match.group("boffset")):
        return False
    parsed = _parse_iso(value)
    if parsed is None:
        return False
    try:
        parsed.astimezone(timezone.utc)  # a store keeps some times in UTC
    except OverflowError:
        return False
    return True


def _fits(kind: Any, value: Any) -> bool:
    if isinstance(kind, frozenset):
        return isinstance(value, str) and value in kind
    if kind in ("text", "id"):
        return isinstance(value, str) and _is_utf8(value) and (kind == "text" or value != "")
    if kind == "time":
        return isinstance(value, str) and _is_time(value)
    if kind == "list":
        return isinstance(value, list)
    if kind == "tags":  # half characters are allowed, as stored JSON holds them
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    if kind == "object":
        return isinstance(value, dict)
    if isinstance(value, bool):
        return False
    if isinstance(value, int):  # a store holds no larger whole number
        return -(2**63) <= value < 2**63
    return kind == "number" and isinstance(value, float) and math.isfinite(value)


def _filled(record_type: str, data: Any) -> dict[str, Any]:
    spec = _SPEC[record_type]
    if not isinstance(data, dict):
        raise InvalidBackupError(f"A {record_type} record has no data.")
    if set(data) - set(spec):
        raise UnsupportedBackupError(f"A {record_type} record has a key this version does not know.")
    full: dict[str, Any] = {}
    for key, (kind, nullable, default) in spec.items():
        if key not in data:
            if default is _REQUIRED:
                raise InvalidBackupError(f"A {record_type} record is missing '{key}'.")
            full[key] = type(default)(default) if isinstance(default, (dict, list)) else default
            continue
        value = data[key]
        if not (nullable and value is None) and not _fits(kind, value):
            raise InvalidBackupError(f"A {record_type} record has a bad '{key}'.")
        full[key] = value
    return full


def _check_memory(data: dict[str, Any]) -> None:
    if (data["compressed_fact"] is None) == (data["text_sha256"] is None):
        raise InvalidBackupError("A memory needs its text or the hash of its text, not both.")
    if (data["status"] == "superseded") != bool(data["superseded_by"]):
        raise InvalidBackupError("Only a superseded memory, and each one, names its successor.")
    if data["revision"] < 1:
        raise InvalidBackupError("A memory record has a bad 'revision'.")
    key = data["idempotency_key"]
    if key == "":
        raise InvalidBackupError("A memory with no idempotency key has null, not an empty one.")
    if key is not None and data["status"] == "superseded":
        raise InvalidBackupError("Only the latest revision may have an idempotency key.")
    if any(key in data["metadata"] for key in RESERVED_METADATA):
        raise InvalidBackupError("Memory metadata uses a key that is reserved.")


def _check_store_row(record_type: str, data: dict[str, Any]) -> None:
    if record_type not in _STORE_ROWS:
        return
    try:
        _STORE_ROWS[record_type](**data)
    except ValueError:  # its message may quote a value, so it is not kept
        raise InvalidBackupError(
            f"A {record_type} record has a value a store does not accept."
        ) from None


def _unique_keys(record_type: str, data: dict[str, Any]) -> list[tuple[str, ...]]:
    """What a store holds only once in each collection, each as (rule, values...)."""
    if record_type == "memory":
        key = data["idempotency_key"]
        return [] if key is None else [("idempotency_key", key)]
    if record_type == "source_event":
        return [("content_hash", data["content_hash"])]
    if record_type == "entity":
        name = normalize_surface(data["canonical_name"])
        return [
            ("disambiguator", name, data["disambiguator"]),
            ("origin", name, data["origin_field_id"], data["entity_type"]),
        ]
    if record_type == "mention":
        return [("mention", data["source_event_id"], data["signature_id"], data["surface_form"])]
    if data.get("valid_to") is not None:  # closed rows may repeat
        return []
    if record_type == "field_membership":
        field_id = normalize_field_id(data["field_id"])
        return [("open_membership", data["entity_id"], field_id, data["role"])]
    if record_type == "memory_field":
        field_id = normalize_field_id(data["field_id"])
        return [("open_memory_field", data["signature_id"], field_id)]
    if record_type == "relationship":
        keys = ("source_entity_id", "target_entity_id", "relationship_type")
        return [("open_relationship", *(data[key] for key in keys))]
    return []


def metadata_references(metadata: dict[str, Any]) -> list[str]:
    """The memory ids metadata names under ``contrary_to`` and ``rests_on``."""
    named: list[str] = []
    for key in ("contrary_to", "rests_on"):
        value = metadata.get(key)
        values = value if isinstance(value, list) else [value]
        named += [item for item in values if isinstance(item, str) and item]
    return named


class RecordChecker:
    def __init__(self, collection_ids: Sequence[str]) -> None:
        self._collections = set(collection_ids)
        self._counts: dict[str, dict[str, int]] = {}
        self._order = 0
        self._rows: list[tuple[Any, ...]] = []
        self._refs: list[tuple[Any, ...]] = []
        # A reader may be opened on one thread and read on another.
        self._db = sqlite3.connect("", check_same_thread=False)
        self._db.execute(
            "CREATE TABLE rows (type TEXT, digest BLOB, collection TEXT, revision INTEGER, "
            "PRIMARY KEY (type, digest)) WITHOUT ROWID"
        )
        self._db.execute(
            "CREATE TABLE refs (from_digest BLOB, type TEXT, to_digest BLOB, "
            "collection TEXT, kind TEXT)"
        )

    def add(self, record_type: str, collection: str, data: dict[str, Any]) -> dict[str, Any]:
        """Check one record and return its data with every default filled in."""
        if not isinstance(record_type, str) or record_type not in _SPEC:
            raise UnsupportedBackupError("A record has a type this version does not know.")
        if not isinstance(collection, str) or collection not in self._collections:
            raise InvalidBackupError(f"A {record_type} record names an unknown collection.")
        order = RECORD_TYPES.index(record_type)
        if order < self._order:
            raise InvalidBackupError("The records are out of order.")
        self._order = order
        full = _filled(record_type, data)
        if record_type == "memory":
            _check_memory(full)
        _check_store_row(record_type, full)
        self._remember(record_type, collection, full)

        name = record_type
        if record_type == "memory":
            name = f"memory_{full['status']}"
        counts = self._counts.setdefault(collection, {})
        counts[name] = counts.get(name, 0) + 1
        return full

    def _remember(self, record_type: str, collection: str, data: dict[str, Any]) -> None:
        if record_type in _IDENTITY:
            identity = json.dumps([collection, *(data[key] for key in _IDENTITY[record_type])])
        else:
            identity = data["id"]
        own = id_digest(record_type, identity)
        self._rows.append((record_type, own, collection, data.get("revision")))
        for rule, *values in _unique_keys(record_type, data):
            once = id_digest(rule, json.dumps([collection, *values]))
            self._rows.append((f"={rule}", once, collection, None))
        for key, target in REFERENCES.get(record_type, {}).items():
            if data[key]:
                kind = {"superseded_by": "next", "supersedes": "prev"}.get(key, "ref")
                self._refer(own, target, data[key], collection, kind)
        if record_type == "memory":
            for named in dict.fromkeys(metadata_references(data["metadata"])):
                self._refer(own, "memory", named, collection, "ref")
        if len(self._rows) >= _BATCH:
            self._flush()

    def _refer(self, own: bytes, target: str, row_id: str, collection: str, kind: str) -> None:
        self._refs.append((own, target, id_digest(target, row_id), collection, kind))
        if len(self._refs) >= _BATCH:  # one record may name very many
            self._flush()

    def _flush(self) -> None:
        try:
            self._db.executemany("INSERT INTO rows VALUES (?, ?, ?, ?)", self._rows)
        except sqlite3.IntegrityError:
            raise InvalidBackupError("A record appears twice.") from None
        self._db.executemany("INSERT INTO refs VALUES (?, ?, ?, ?, ?)", self._refs)
        self._rows.clear()
        self._refs.clear()

    def _any(self, query: str) -> bool:
        return self._db.execute(query + " LIMIT 1").fetchone() is not None

    def finish(self) -> dict[str, dict[str, int]]:
        """Check references and history over the whole file; return the counts."""
        self._flush()
        self._db.execute("CREATE INDEX refs_from ON refs (kind, from_digest)")
        if self._any(
            "SELECT 1 FROM refs f LEFT JOIN rows r ON r.type = f.type AND r.digest = f.to_digest "
            "AND r.collection = f.collection WHERE r.digest IS NULL"
        ):
            raise InvalidBackupError("A record refers to one that is not in the backup.")
        if self._any(
            "SELECT 1 FROM refs f "
            "JOIN rows s ON s.type = 'memory' AND s.digest = f.from_digest "
            "JOIN rows t ON t.type = 'memory' AND t.digest = f.to_digest "
            "WHERE f.kind = 'next' AND t.revision <= s.revision"
        ):
            raise InvalidBackupError("A later revision does not have a higher number.")
        if self._any(
            "SELECT 1 FROM refs WHERE kind = 'next' GROUP BY to_digest HAVING COUNT(*) > 1"
        ):
            raise InvalidBackupError("Two earlier revisions lead to the same memory.")
        for one, other in (("prev", "next"), ("next", "prev")):
            if self._any(
                f"SELECT 1 FROM refs a WHERE a.kind = '{one}' AND NOT EXISTS ("
                f"SELECT 1 FROM refs b WHERE b.kind = '{other}' "
                "AND b.from_digest = a.to_digest AND b.to_digest = a.from_digest)"
            ):
                raise InvalidBackupError("Two revisions do not name each other.")
        return self._counts

    def close(self) -> None:
        self._db.close()
