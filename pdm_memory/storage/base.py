# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# AUTHORIZED EXTENSION POINT (Westfield OS) — implementing this interface
# (e.g. BaseStorage) is PERMITTED. Core software modification remains
# prohibited without a commercial license from Westfield Innovations LLC.

"""
BaseStorage — Abstract interface for all PDM storage backends.

Any backend (SQLite, cloud, Postgres, Redis…) must implement
this contract.  The Memory class depends only on BaseStorage — it never
knows which driver is active.
"""

from __future__ import annotations

import builtins
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pdm_memory.core.signature import DrawerInfo, LinkRow, SignatureRecord
from pdm_memory.storage.schema import carried_of, encode_compressed_fact, is_hash_marker

logger = logging.getLogger(__name__)


@dataclass
class SaveBatchResult:
    index: int
    id: str | None
    error: str | None = None


@dataclass
class UpdateBatchResult:
    index: int
    id: str | None
    error: str | None = None


@dataclass(frozen=True)
class SyncedRow:
    """One memory as the last sync left it: its id and content hash on each side."""

    local_id: str
    remote_id: str
    local_hash: str
    remote_hash: str


@dataclass(frozen=True)
class StoredWording:
    """A wording a person confirmed: words that mean what *means* says, for a kind of question."""

    id: str
    words: tuple[str, ...]
    kind: str
    means: tuple[str, ...]
    confirmed_by: str
    confirmed_at: datetime


# The tables behind the backup record types, each with the columns it is read in order of.
BACKUP_TABLES: dict[str, str] = {
    "pdm_drawers": "domain",
    "pdm_source_events": "id",
    "pdm_entities": "id",
    "pdm_signatures": "id",
    "pdm_entity_mentions": "id",
    "pdm_links": "pressure_id, neighbor_id, kind",
    "pdm_field_memberships": "id",
    "pdm_signature_field_memberships": "id",
    "pdm_relationships": "id",
    "pdm_coverage_gaps": "source, gap_from, gap_to",
}


class StoreSnapshot:
    """Rows of one store as they were when the snapshot was opened."""

    def __init__(
        self,
        tables: set[str],
        fetch: Callable[[str, str], Iterator[Mapping[str, Any]]],
    ) -> None:
        self._tables = tables
        self._fetch = fetch

    def rows(self, table: str, user: str) -> Iterator[Mapping[str, Any]]:
        """The rows of ``user`` in ``table``; none if this store has no such table."""
        if table not in BACKUP_TABLES:
            raise ValueError(f"not a backup table: {table!r}")
        return self._fetch(table, user) if table in self._tables else iter(())


def best_by_text(
    rows: Iterable[SignatureRecord], words: Sequence[str], limit: int
) -> list[SignatureRecord]:
    """The *limit* rows whose text holds the most of *words* (lower-case), at least one."""
    found = []
    for rec in rows:
        text = (rec.compressed_fact or "").lower()
        hits = sum(word in text for word in words)
        if hits:
            found.append((hits, rec))
    found.sort(key=lambda item: (item[0], item[1].p_magnitude, item[1].id), reverse=True)
    return [rec for _, rec in found[:limit]]


class BaseStorage(ABC):
    """
    Abstract storage interface for PDM signatures.

    Every concrete driver (SQLite, Postgres, Cloud) implements the full
    required surface. Defaults remain only for helpers that are not yet
    uniform across drivers (``count``, ``find_by_hashes``,
    ``find_by_idempotency_keys``) and for no-ops (``transaction``, ``close``).

    The Memory class depends only on BaseStorage — it never knows which
    driver is active.
    """

    @abstractmethod
    def save(self, sig: SignatureRecord) -> str:
        """Persist a new signature. Returns sig.id."""
        ...

    @abstractmethod
    def save_batch(self, sigs: list[SignatureRecord]) -> list[SaveBatchResult]:
        """Bulk create. Partial success: per-index ``SaveBatchResult``."""
        ...

    @abstractmethod
    def get(self, memory_id: str, user: str = "default") -> SignatureRecord | None:
        """Retrieve a single active (non-deleted) signature by ID."""
        ...

    def id_in_use(self, memory_id: str) -> bool:
        """True if any row holds ``memory_id``, forgotten or another user's included."""
        return False

    @abstractmethod
    def get_many(
        self,
        ids: builtins.list[str],
        user: str = "default",
    ) -> dict[str, SignatureRecord]:
        """
        Fetch multiple signatures by id.

        Returns a dict keyed by id; missing / foreign-user ids are omitted.
        """
        ...

    @abstractmethod
    def update(self, memory_id: str, user: str = "default", **fields) -> None:
        """Update whitelisted columns for ``memory_id`` owned by ``user``."""
        ...

    def increment(
        self,
        memory_id: str,
        user: str = "default",
        deltas: dict[str, int] | None = None,
        *,
        expect_verdict: str | None = None,
        **fields,
    ) -> bool:
        """Add *deltas* to counters and set *fields*. False when the row is not there.

        With *expect_verdict*, only while the row still holds that verdict, so a
        write computed from a stale read changes nothing and returns False.
        SQL drivers do it in one UPDATE; this fallback reads, then writes.
        """
        rec = self.get(memory_id, user=user)
        if rec is None or (expect_verdict is not None and rec.verdict != expect_verdict):
            return False
        for col, delta in (deltas or {}).items():
            fields[col] = int(getattr(rec, col) or 0) + int(delta)
        self.update(memory_id, user=user, **fields)
        return True

    @abstractmethod
    def update_batch(
        self,
        updates: builtins.list[tuple[str, dict]],
        user: str = "default",
    ) -> builtins.list[UpdateBatchResult]:
        """Bulk update. Partial success: per-index ``UpdateBatchResult``."""
        ...

    @abstractmethod
    def delete(self, memory_id: str, user: str = "default") -> None:
        """Soft-delete a signature (``is_deleted=True`` where supported)."""
        ...

    @abstractmethod
    def hard_delete(self, memory_id: str, user: str = "default") -> None:
        """Permanently remove a signature."""
        ...

    @abstractmethod
    def list(
        self,
        user: str = "default",
        limit: int = 100,
        min_pressure: float = 0.0,
        drawer: str | None = None,
        cursor_id: str | None = None,
        include_deleted: bool = False,
        tag_any: Sequence[str] | None = None,
        min_carried: float = 0.0,
        fact_any: Sequence[str] | None = None,
    ) -> builtins.list[SignatureRecord]:
        """
        List signatures ordered by ``p_magnitude DESC, id DESC``.

        Keyset pagination: pass ``cursor_after(last item of the previous page)`` as
        ``cursor_id``; the id of a row still stored works too.
        Optional ``tag_any``: prefer records whose ``intent_tags`` contain any token
        (drivers without native support may ignore or filter client-side).
        ``min_carried``: only rows whose carried number (P × V, 0–100) is at least this.
        ``fact_any``: only rows whose text contains any of these, in any letter case.
        """
        ...

    def cursor_after(self, rec: SignatureRecord) -> str:
        """The ``cursor_id`` of the page after *rec*.

        A store whose cursor also holds the row's place in the order keeps
        paging when that row is erased between two pages.
        """
        return rec.id

    def search_text(
        self,
        words: Sequence[str],
        user: str = "default",
        *,
        limit: int = 50,
        min_pressure: float = 0.0,
        drawer: str | None = None,
        min_carried: float = 0.0,
    ) -> builtins.list[SignatureRecord]:
        """Live rows whose text holds any of *words* (lower-case), the most words first.

        SQL drivers search the whole store; this fallback reads the 2,000 rows
        of highest pressure.
        """
        rows = self.list(
            user=user, limit=2_000, min_pressure=min_pressure, drawer=drawer,
            min_carried=min_carried,
        )
        return best_by_text(rows, words, limit)

    @property
    def sync_key(self) -> str:
        """Names this store among those one local store is synced with."""
        return type(self).__name__

    def sync_state(self, user: str, remote: str) -> builtins.list[SyncedRow]:
        """The memories of *user* as the last sync with *remote* left them."""
        raise NotImplementedError(f"{type(self).__name__} keeps no sync state")

    def save_sync_state(self, user: str, remote: str, rows: Sequence[SyncedRow]) -> None:
        raise NotImplementedError(f"{type(self).__name__} keeps no sync state")

    def drop_sync_state(self, user: str, remote: str, local_ids: Sequence[str]) -> None:
        raise NotImplementedError(f"{type(self).__name__} keeps no sync state")

    def wordings(self, user: str) -> builtins.list[StoredWording]:
        """The wordings *user* confirmed, oldest first."""
        raise NotImplementedError(f"{type(self).__name__} keeps no wordings")

    def save_wording(self, user: str, wording: StoredWording) -> StoredWording:
        """Keep *wording*; one already kept with the same words, kind and means is returned."""
        raise NotImplementedError(f"{type(self).__name__} keeps no wordings")

    def delete_wording(self, user: str, wording_id: str) -> bool:
        """Forget one of *user*'s wordings. False when there is none by that id."""
        raise NotImplementedError(f"{type(self).__name__} keeps no wordings")

    #: Whether a stored memory can be given another drawer or a claim's verdict, for a sync.
    takes_drawer_and_verdict: bool = True

    def overwrite(self, memory_id: str, sig: SignatureRecord, user: str = "default") -> None:
        """Give the row *memory_id*, deleted or not, the content of *sig*, for a sync."""
        fields: dict[str, Any] = {
            "intent_tags": list(sig.intent_tags or []),
            "domain": sig.domain,
            "drawer_domain": sig.drawer_domain,
            "p_magnitude": sig.p_magnitude,
            "t_persistence": sig.t_persistence,
            "phase_privilege": sig.phase_privilege,
            "effective_spike": sig.effective_spike,
            "t_deadline": sig.t_deadline,
            "t_event_at": sig.t_event_at,
            "urgency_rate": sig.urgency_rate,
            "metadata": dict(sig.metadata or {}),
            "validation_prediction_total": sig.validation_prediction_total,
            "validation_prediction_correct": sig.validation_prediction_correct,
            "is_deleted": int(sig.is_deleted),
            "updated_at": sig.updated_at,
        }
        # A store that keeps only hashes has no text to give.
        if not is_hash_marker(sig.compressed_fact):
            fields["compressed_fact"], fields["compressed_fact_hash"] = encode_compressed_fact(
                sig.compressed_fact, store_raw=getattr(self, "store_raw", True)
            )
        self.update(memory_id, user=user, **fields)

    def read_snapshot(self) -> AbstractContextManager[StoreSnapshot]:
        """One consistent read of the whole store, on the connection it already has."""
        raise NotImplementedError(f"{type(self).__name__} cannot be read in one snapshot")

    def earlier_revision(
        self, memory_id: str, user: str = "default"
    ) -> SignatureRecord | None:
        """The deleted revision ``memory_id`` supersedes, if each names the other."""
        head = self._row(memory_id, user)
        previous = head.metadata.get("supersedes") if head else None
        if not isinstance(previous, str):
            return None
        record = self._row(previous, user)
        if record is None or not record.is_deleted:
            return None
        return record if record.metadata.get("superseded_by") == memory_id else None

    def _row(self, memory_id: str, user: str) -> SignatureRecord | None:
        """The signature row, deleted or not. A store that keeps revisions defines it."""
        raise NotImplementedError(f"{type(self).__name__} keeps no revisions")

    def write_links(self, user: str, rows: builtins.list[LinkRow]) -> int:
        """Store *rows*; the first write of a (pressure, neighbour, kind) stands. Returns how many are new."""
        raise NotImplementedError(f"{type(self).__name__} keeps no links")

    def links(
        self,
        user: str,
        ids: Sequence[str],
        *,
        side: str,
        kind: str | None = None,
    ) -> builtins.list[LinkRow]:
        """Links of *ids*: ``side="out"`` what they rest on or were used beside, ``"in"`` the reverse."""
        raise NotImplementedError(f"{type(self).__name__} keeps no links")

    def save_coverage_gap(
        self, user: str, source: str, gap_from: datetime, gap_to: datetime
    ) -> int:
        """Record that *source* did not report from *gap_from* to *gap_to*.

        Returns the verdicts the store amended itself: a server that settles its
        own claims counts them; a local store returns 0 and leaves the amending
        to :meth:`Memory.report_coverage_gap`.
        """
        raise NotImplementedError(f"{type(self).__name__} keeps no coverage gaps")

    def claims(
        self,
        user: str,
        *,
        verdict: str,
        source: str | None = None,
        due_by: datetime | None = None,
    ) -> builtins.list[SignatureRecord]:
        """Live claims of *user* holding *verdict* ("" while open), on *source* when given.

        With *due_by*, only claims whose stored due text sorts at or before
        ``due_by.isoformat()``: a text bound, so the caller widens it for offsets.
        """
        raise NotImplementedError(f"{type(self).__name__} keeps no claims")

    def coverage_gaps(self, user: str, source: str) -> builtins.list[tuple[datetime, datetime]]:
        """The gaps reported for *source*, as (from, to)."""
        raise NotImplementedError(f"{type(self).__name__} keeps no coverage gaps")

    def count_below_carried(self, user: str, theta: float) -> int:
        """Live rows whose carried number is under *theta*: silent without weighing.

        SQL drivers answer from the index; this fallback pages through :meth:`list`.
        """
        count, cursor = 0, None
        while True:
            page = self.list(user=user, limit=500, cursor_id=cursor)
            count += sum(1 for rec in page if carried_of(rec) < theta)
            if len(page) < 500:
                return count
            cursor = self.cursor_after(page[-1])

    @abstractmethod
    def list_drawers(self, user: str = "default") -> builtins.list[DrawerInfo]:
        """List all drawers with aggregate stats."""
        ...

    @abstractmethod
    def find_by_idempotency_key(
        self,
        idempotency_key: str,
        user: str = "default",
    ) -> SignatureRecord | None:
        """Return the live signature for ``idempotency_key``, if any."""
        ...

    def find_by_idempotency_keys(
        self,
        keys: builtins.list[str],
        user: str = "default",
    ) -> dict[str, SignatureRecord]:
        """Map idempotency_key → record. Default: loop find_by_idempotency_key."""
        result: dict[str, SignatureRecord] = {}
        for raw in keys:
            key = (raw or "").strip()
            if not key or key in result:
                continue
            rec = self.find_by_idempotency_key(key, user=user)
            if rec is not None:
                result[key] = rec
        return result

    @abstractmethod
    def find_by_hash(
        self, text_hash: str, user: str = "default"
    ) -> SignatureRecord | None:
        """Return the live signature matching content hash, if any."""
        ...

    def find_by_hashes(
        self,
        hashes: builtins.list[str],
        user: str = "default",
    ) -> dict[str, SignatureRecord]:
        """Map fact-hash → record for hashes that exist. Default: loop find_by_hash."""
        result: dict[str, SignatureRecord] = {}
        for text_hash in hashes:
            key = (text_hash or "").strip()
            if not key or key in result:
                continue
            rec = self.find_by_hash(key, user=user)
            if rec is not None:
                result[key] = rec
        return result

    @abstractmethod
    def ping(self) -> bool:
        """Lightweight storage connectivity check."""
        ...

    def count(self, user: str = "default") -> int:
        """Default: list + len (local drivers override with COUNT(*))."""
        return len(self.list(user=user, limit=10_000))

    @contextmanager
    def transaction(self) -> Generator[None]:
        yield

    @contextmanager
    def fact_lock(self, user: str, fact_hashes: Sequence[str]) -> Generator[None]:
        """
        Hold off other writers of the same facts while the caller checks and saves.

        Inside the block, a ``find_by_hash`` check and the insert after it are
        one step. Default: a plain transaction (SQLite takes its write lock at
        once); Postgres locks per user and fact.
        """
        with self.transaction():
            yield

    def close(self) -> None:
        pass
