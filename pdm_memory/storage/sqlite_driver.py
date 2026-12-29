# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
SQLite Storage Driver — Task 1.2

Zero external dependencies beyond Python stdlib.
Stores all PDM signatures in a single local .db file.

Privacy guarantee: raw compressed_fact is stored by default.
If store_raw=False, only the SHA-256 hash of the text is stored
(the memory is opaque even to someone with file access).

Schema is auto-created on first run.

Usage:
    driver = SQLiteDriver("./my_app.db")
    memory_id = driver.save(sig)
    hits = driver.list(user="alice", min_pressure=50)
"""

from __future__ import annotations

import builtins
import hashlib
import json
import logging
import sqlite3
import threading
from collections.abc import Generator, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from pdm_memory.core.signature import DrawerInfo, LinkRow, SignatureRecord
from pdm_memory.storage.base import (
    BACKUP_TABLES,
    BaseStorage,
    SaveBatchResult,
    StoreSnapshot,
    UpdateBatchResult,
)
from pdm_memory.storage.schema import (
    CARRIED_SQL,
    SCHEMA_SQLITE,
    apply_sqlite_migrations,
    claim_insert_values,
    increment_set_clause,
    like_patterns,
    link_insert_row,
    mapping_to_link,
    mapping_to_record,
    parse_dt,
    prepare_update_fields,
    signature_insert_row,
    tag_words,
    write_tags,
)

logger = logging.getLogger(__name__)


_INSERT_SIGNATURE_SQL = """
INSERT OR IGNORE INTO pdm_signatures (
    id, user, compressed_fact, compressed_fact_hash, source,
    p_magnitude, t_persistence, phase_privilege, effective_spike,
    intent_tags, question_regime, domain, drawer_domain,
    retrieval_count, last_retrieved, created_at,
    validation_prediction_total, validation_prediction_correct,
    decay_rate, t_deadline, t_event_at, urgency_rate, metadata,
    is_deleted, idempotency_key, validation_status,
    direction, outcome_source, due, watch_window, outcome, verdict, event_time, report_time
) VALUES (
    ?, ?, ?, ?, ?,
    ?, ?, ?, ?,
    ?, ?, ?, ?,
    ?, ?, ?,
    ?, ?,
    ?, ?, ?, ?, ?,
    ?, ?, ?,
    ?, ?, ?, ?, ?, ?, ?, ?
)
"""


_BULK_INSERT_SIGNATURE_SQL = """
INSERT INTO pdm_signatures (
    id, user, compressed_fact, compressed_fact_hash, source,
    p_magnitude, t_persistence, phase_privilege, effective_spike,
    intent_tags, question_regime, domain, drawer_domain,
    retrieval_count, last_retrieved, created_at,
    validation_prediction_total, validation_prediction_correct,
    decay_rate, t_deadline, t_event_at, urgency_rate, metadata,
    is_deleted, idempotency_key, validation_status,
    direction, outcome_source, due, watch_window, outcome, verdict, event_time, report_time
) VALUES (
    ?, ?, ?, ?, ?,
    ?, ?, ?, ?,
    ?, ?, ?, ?,
    ?, ?, ?,
    ?, ?,
    ?, ?, ?, ?, ?,
    ?, ?, ?,
    ?, ?, ?, ?, ?, ?, ?, ?
) ON CONFLICT(id) DO NOTHING
"""

_INSERT_DRAWER_SQL = """
INSERT OR IGNORE INTO pdm_drawers (domain, user, description)
VALUES (?, ?, ?)
"""


def _now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


class SQLiteDriver(BaseStorage):
    """
    SQLite-backed PDM storage.  Thread-safe (one connection per thread).

    Args:
        db_path:    Path to the .db file.  Created automatically.
        store_raw:  If False, only the SHA-256 hash of compressed_fact is
                    stored — the text itself never touches disk.
    """

    _CHUNK_SIZE = 500
    _JOURNAL_MODE = "WAL"

    def __init__(self, db_path: str = "./pdm_memory.db", store_raw: bool = True) -> None:
        self.db_path = db_path
        self.store_raw = store_raw
        self._local = threading.local()
        conn = self._conn()
        conn.execute(f"PRAGMA journal_mode={self._JOURNAL_MODE}")
        conn.executescript(SCHEMA_SQLITE)
        apply_sqlite_migrations(conn)
        conn.commit()
        logger.debug("[PDM-SQLite] Opened %s (store_raw=%s)", db_path, store_raw)

    @contextmanager
    def transaction(self) -> Generator[None]:
        """Atomic batch — defer commits until context exit."""
        conn = self._conn()
        depth = getattr(self._local, "txn_depth", 0)
        if depth == 0:
            conn.execute("BEGIN IMMEDIATE")
        self._local.txn_depth = depth + 1
        try:
            yield
            self._local.txn_depth = depth
            if depth == 0:
                conn.commit()
        except Exception:
            self._local.txn_depth = depth
            if depth == 0:
                conn.rollback()
            raise

    @contextmanager
    def read_snapshot(self) -> Generator[StoreSnapshot]:
        """A plain read transaction: no second connection and no journal mode change."""
        conn = self._conn()
        if getattr(self._local, "txn_depth", 0) or conn.in_transaction:
            raise RuntimeError("a snapshot cannot be taken inside an open transaction")
        (query_only,) = conn.execute("PRAGMA query_only").fetchone()
        conn.execute("PRAGMA query_only = ON")  # a save in the block raises, not vanishes
        conn.execute("BEGIN")
        self._local.txn_depth = 1  # nothing commits the read away
        try:
            # The first read is what fixes what the snapshot sees.
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }

            def fetch(table: str, user: str) -> Iterator[sqlite3.Row]:
                # ``+user`` keeps to the index of the order columns, so nothing is
                # sorted in memory. pdm_signatures and the gaps have an index for both.
                owner = "user" if table in ("pdm_signatures", "pdm_coverage_gaps") else "+user"
                yield from conn.execute(
                    f"SELECT * FROM {table} WHERE {owner} = ? ORDER BY {BACKUP_TABLES[table]}",
                    (user,),
                )

            yield StoreSnapshot(tables, fetch)
        finally:
            self._local.txn_depth = 0
            conn.rollback()
            conn.execute(f"PRAGMA query_only = {int(query_only)}")

    def _row(self, memory_id: str, user: str) -> SignatureRecord | None:
        query = "SELECT * FROM pdm_signatures WHERE id = ? AND user = ?"
        row = self._conn().execute(query, (memory_id, user)).fetchone()
        return mapping_to_record(row) if row else None

    @contextmanager
    def _saving(self) -> Generator[Any]:
        """
        The connection for one write: saved whole, or undone when anything fails.

        Without the rollback the failed write stays open and keeps the write lock
        from every other connection. Inside ``transaction()`` that block decides.
        """
        conn = self._conn()
        try:
            yield conn
            self._commit_if_idle(conn)
        except BaseException:
            if getattr(self._local, "txn_depth", 0) == 0:
                conn.rollback()
            raise

    def _commit_if_idle(self, conn: sqlite3.Connection) -> None:
        if getattr(self._local, "txn_depth", 0) == 0:
            conn.commit()

    def _find_existing_ids(
        self,
        conn: sqlite3.Connection,
        user: str,
        ids: builtins.list[str],
    ) -> set[str]:
        """Return existing signature IDs for *user* among *ids* in chunks."""
        if not ids:
            return set()

        existing_ids: set[str] = set()
        chunk_size = self._CHUNK_SIZE
        for chunk_start in range(0, len(ids), chunk_size):
            chunk_ids = ids[chunk_start : chunk_start + chunk_size]
            placeholders = ",".join("?" * len(chunk_ids))
            rows = conn.execute(
                f"SELECT id FROM pdm_signatures WHERE user = ? AND id IN ({placeholders})",
                [user, *chunk_ids],
            ).fetchall()
            existing_ids.update(row[0] for row in rows)
        return existing_ids


    # ------------------------------------------------------------------
    # Connection management (one connection per thread)
    # ------------------------------------------------------------------

    def _conn(self) -> sqlite3.Connection:
        if not hasattr(self._local, "conn") or self._local.conn is None:
            self._local.conn = sqlite3.connect(
                self.db_path,
                detect_types=sqlite3.PARSE_DECLTYPES,
                check_same_thread=False,
            )
            self._local.conn.row_factory = sqlite3.Row
            # Optimise connection performance pragmas
            self._local.conn.execute("PRAGMA synchronous=NORMAL")
            self._local.conn.execute("PRAGMA temp_store=MEMORY")
        return self._local.conn

    def close(self) -> None:
        if hasattr(self._local, "conn") and self._local.conn:
            self._local.conn.close()
            self._local.conn = None

    # ------------------------------------------------------------------
    # BaseStorage implementation
    # ------------------------------------------------------------------

    def save(self, sig: SignatureRecord) -> str:
        """Insert a new signature. Returns sig.id."""
        text = sig.compressed_fact or ""
        text_hash = hashlib.sha256(text.encode()).hexdigest()
        stored_text = text if self.store_raw else f"[HASH:{text_hash}]"

        with self._saving() as conn:
            conn.execute(
                """
                INSERT INTO pdm_signatures (
                    id, user, compressed_fact, compressed_fact_hash, source,
                    p_magnitude, t_persistence, phase_privilege, effective_spike,
                    intent_tags, question_regime, domain, drawer_domain,
                    retrieval_count, last_retrieved, created_at,
                    validation_prediction_total, validation_prediction_correct,
                    decay_rate, t_deadline, t_event_at, urgency_rate, metadata,
                    is_deleted, idempotency_key, validation_status,
                    direction, outcome_source, due, watch_window, outcome, verdict, event_time, report_time
                ) VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    sig.id,
                    sig.user,
                    stored_text,
                    text_hash,
                    sig.source,
                    sig.p_magnitude,
                    sig.t_persistence,
                    sig.phase_privilege,
                    sig.effective_spike,
                    json.dumps(sig.intent_tags),
                    sig.question_regime,
                    sig.domain,
                    sig.drawer_domain,
                    sig.retrieval_count,
                    sig.last_retrieved.isoformat() if sig.last_retrieved else None,
                    (sig.created_at or datetime.now(tz=timezone.utc)).isoformat(),
                    sig.validation_prediction_total,
                    sig.validation_prediction_correct,
                    sig.decay_rate,
                    sig.t_deadline.isoformat() if sig.t_deadline else None,
                    sig.t_event_at.isoformat() if sig.t_event_at else None,
                    sig.urgency_rate,
                    json.dumps(sig.metadata),
                    1 if sig.is_deleted else 0,
                    sig.idempotency_key,
                    sig.validation_status,
                    *claim_insert_values(sig),
                ),
            )
            write_tags(conn, [(sig.user, sig.id, sig.intent_tags)], dialect="sqlite")
            # Upsert drawer record
            conn.execute(
                "INSERT OR IGNORE INTO pdm_drawers (domain, user, description) VALUES (?, ?, ?)",
                (sig.drawer_domain, sig.user, ""),
            )
        logger.debug("[PDM-SQLite] Saved signature %s (P=%.1f)", sig.id, sig.p_magnitude)
        return sig.id

    def save_batch(self, sigs: builtins.list[SignatureRecord]) -> builtins.list[SaveBatchResult]:
        """Bulk-insert *sigs* in chunks of :attr:`_CHUNK_SIZE`.

        Strategy (SQLite-specific):

        1. **In-batch dedup** — duplicate *id* values within *sigs* itself are
           rejected early (``"Duplicate id in batch"``).
        2. **Pre-check SELECT** — for each chunk, one ``SELECT id … WHERE id IN
           (…)`` query discovers ids already present in the DB; those receive
           ``SaveBatchResult(id=None, error="Duplicate id already exists")``.
        3. **executemany INSERT … ON CONFLICT(id) DO NOTHING** — true bulk
           insert for the survivors.  The ``ON CONFLICT`` clause is a silent
           safety net for any rare race between steps 2 and 3; it prevents
           ``IntegrityError`` from aborting the whole transaction.
        4. If ``cur.rowcount`` for a chunk is less than expected (race
           occurred), a ``WARNING`` is emitted.  Per-row attribution is not
           possible without ``RETURNING`` per-row support in sqlite3.
        5. Drawers for inserted sigs are upserted via a single ``executemany``.
        """
        if not sigs:
            return []

        results = [SaveBatchResult(index=i, id=None) for i in range(len(sigs))]

        seen_ids: set[str] = set()
        pending: list[tuple[int, SignatureRecord]] = []
        for index, sig in enumerate(sigs):
            if sig.id in seen_ids:
                results[index] = SaveBatchResult(
                    index=index,
                    id=None,
                    error="Duplicate id in batch",
                )
                continue
            seen_ids.add(sig.id)
            pending.append((index, sig))

        if not pending:
            return results

        conn = self._conn()
        chunk_size = self._CHUNK_SIZE

        with self.transaction():
            seen_drawers: set[tuple[str, str]] = set()

            for chunk_start in range(0, len(pending), chunk_size):
                chunk = pending[chunk_start : chunk_start + chunk_size]

                chunk_by_user: dict[str, list[tuple[int, SignatureRecord]]] = {}
                for idx, sig in chunk:
                    chunk_by_user.setdefault(sig.user, []).append((idx, sig))

                existing_ids: set[str] = set()
                for user, user_items in chunk_by_user.items():
                    ids_for_user = [sig.id for _, sig in user_items]
                    existing_ids.update(self._find_existing_ids(conn, user, ids_for_user))

                to_insert: list[tuple[int, SignatureRecord]] = []
                for idx, sig in chunk:
                    if sig.id in existing_ids:
                        results[idx] = SaveBatchResult(
                            index=idx,
                            id=None,
                            error="Duplicate id already exists",
                        )
                    else:
                        to_insert.append((idx, sig))

                if not to_insert:
                    continue

                insert_rows = [
                    signature_insert_row(sig, store_raw=self.store_raw)
                    for _, sig in to_insert
                ]
                cur = conn.executemany(_BULK_INSERT_SIGNATURE_SQL, insert_rows)

                if cur.rowcount != len(to_insert):
                    logger.warning(
                        "[PDM-SQLite] save_batch chunk inserted %d/%d rows "
                        "(possible race on ids: %s)",
                        cur.rowcount,
                        len(to_insert),
                        [sig.id for _, sig in to_insert],
                    )

                write_tags(
                    conn,
                    [(sig.user, sig.id, sig.intent_tags) for _, sig in to_insert],
                    dialect="sqlite",
                )
                for idx, sig in to_insert:
                    results[idx] = SaveBatchResult(index=idx, id=sig.id)
                    drawer_key = (sig.drawer_domain, sig.user)
                    seen_drawers.add(drawer_key)

            if seen_drawers:
                conn.executemany(
                    _INSERT_DRAWER_SQL,
                    [(domain, user, "") for domain, user in seen_drawers],
                )

        return results

    def get(self, memory_id: str, user: str = "default") -> SignatureRecord | None:
        row = self._conn().execute(
            "SELECT * FROM pdm_signatures WHERE id = ? AND user = ? AND is_deleted = 0",
            (memory_id, user),
        ).fetchone()
        return mapping_to_record(row) if row else None

    def id_in_use(self, memory_id: str) -> bool:
        row = self._conn().execute(
            "SELECT 1 FROM pdm_signatures WHERE id = ? LIMIT 1", (memory_id,)
        ).fetchone()
        return row is not None

    def get_many(
        self,
        ids: builtins.list[str],
        user: str = "default",
    ) -> dict[str, SignatureRecord]:
        """Bulk-fetch via WHERE id IN (...), chunked by _CHUNK_SIZE.

        Strategy:
        1. De-dup *ids* (preserve order via dict.fromkeys).
        2. For each chunk of :attr:`_CHUNK_SIZE`, run one
           ``SELECT * … WHERE user = ? AND id IN (…) AND is_deleted = 0``.
           The ``idx_pdm_user_id`` covering index ensures O(k log N) lookup.
        3. Return a dict keyed by id; missing / foreign-user ids are simply
           absent — no error, since "not found" is an expected outcome here.
        """
        if not ids:
            return {}

        unique_ids = list(dict.fromkeys(ids))
        result: dict[str, SignatureRecord] = {}
        conn = self._conn()

        for start in range(0, len(unique_ids), self._CHUNK_SIZE):
            chunk = unique_ids[start : start + self._CHUNK_SIZE]
            placeholders = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"SELECT * FROM pdm_signatures WHERE user = ? AND id IN ({placeholders}) "
                "AND is_deleted = 0",
                [user, *chunk],
            ).fetchall()
            for row in rows:
                rec = mapping_to_record(row)
                result[rec.id] = rec

        return result

    # "+is_deleted" keeps SQLite off the (user, is_deleted) index, which it would
    # otherwise pick here and read every active row on each save.
    # The idempotency lookups leave it out: their index covers active rows only,
    # and SQLite uses it only for a plain "is_deleted = 0".
    def find_by_hash(self, text_hash: str, user: str = "default") -> SignatureRecord | None:
        row = self._conn().execute(
            "SELECT * FROM pdm_signatures WHERE user = ? AND compressed_fact_hash = ? "
            "AND +is_deleted = 0 LIMIT 1",
            (user, text_hash),
        ).fetchone()
        return mapping_to_record(row) if row else None

    def find_by_hashes(
        self,
        hashes: builtins.list[str],
        user: str = "default",
    ) -> dict[str, SignatureRecord]:
        cleaned = [h.strip() for h in hashes if h and h.strip()]
        if not cleaned:
            return {}
        # Deduplicate while preserving order for stable tests
        unique: list[str] = list(dict.fromkeys(cleaned))
        placeholders = ",".join("?" for _ in unique)
        rows = self._conn().execute(
            f"SELECT * FROM pdm_signatures WHERE user = ? AND +is_deleted = 0 "
            f"AND compressed_fact_hash IN ({placeholders})",
            [user, *unique],
        ).fetchall()
        result: dict[str, SignatureRecord] = {}
        for row in rows:
            rec = mapping_to_record(row)
            result[str(row["compressed_fact_hash"])] = rec
        return result

    def find_by_idempotency_key(
        self,
        idempotency_key: str,
        user: str = "default",
    ) -> SignatureRecord | None:
        row = self._conn().execute(
            "SELECT * FROM pdm_signatures WHERE user = ? AND idempotency_key = ? "
            "AND is_deleted = 0 LIMIT 1",
            (user, idempotency_key.strip()),
        ).fetchone()
        return mapping_to_record(row) if row else None

    def find_by_idempotency_keys(
        self,
        keys: builtins.list[str],
        user: str = "default",
    ) -> dict[str, SignatureRecord]:
        cleaned = [k.strip() for k in keys if k and str(k).strip()]
        if not cleaned:
            return {}
        unique: list[str] = list(dict.fromkeys(cleaned))
        placeholders = ",".join("?" for _ in unique)
        rows = self._conn().execute(
            f"SELECT * FROM pdm_signatures WHERE user = ? AND is_deleted = 0 "
            f"AND idempotency_key IN ({placeholders})",
            [user, *unique],
        ).fetchall()
        result: dict[str, SignatureRecord] = {}
        for row in rows:
            key = row["idempotency_key"]
            if key:
                result[str(key)] = mapping_to_record(row)
        return result

    def ping(self) -> bool:
        try:
            row = self._conn().execute("SELECT 1 AS ok").fetchone()
            return bool(row and row["ok"] == 1)
        except Exception as exc:
            logger.warning("[PDM-SQLite] ping failed: %s", exc)
            return False

    def update(self, memory_id: str, user: str = "default", **fields) -> None:
        """Update whitelisted columns for ``memory_id`` owned by ``user``."""
        prepared = prepare_update_fields(fields)
        if not prepared:
            return

        set_clause = ", ".join(f"{col} = ?" for col in prepared)
        values = list(prepared.values()) + [memory_id, user]
        with self._saving() as conn:
            cur = conn.execute(
                f"UPDATE pdm_signatures SET {set_clause} WHERE id = ? AND user = ?",
                values,
            )
            if cur.rowcount and "intent_tags" in fields:
                write_tags(conn, [(user, memory_id, fields["intent_tags"])], dialect="sqlite")
        if cur.rowcount == 0:
            logger.warning(
                "[PDM-SQLite] update(%s) affected 0 rows (missing or wrong user=%s)",
                memory_id,
                user,
            )

    def increment(
        self,
        memory_id: str,
        user: str = "default",
        deltas: dict[str, int] | None = None,
        *,
        expect_verdict: str | None = None,
        **fields,
    ) -> bool:
        """Add *deltas* to counters and set *fields* in one UPDATE."""
        set_clause, values = increment_set_clause(deltas or {}, fields, "?")
        if not set_clause:
            return self.get(memory_id, user=user) is not None
        where = 'id = ? AND user = ?'
        params = [memory_id, user]
        if expect_verdict is not None:
            where += " AND verdict = ?"
            params.append(expect_verdict)
        with self._saving() as conn:
            cur = conn.execute(
                f"UPDATE pdm_signatures SET {set_clause} WHERE {where}", values + params
            )
        return cur.rowcount > 0

    def update_batch(
        self,
        updates: builtins.list[tuple[str, dict]],
        user: str = "default",
    ) -> builtins.list[UpdateBatchResult]:
        """Batch-update with the same whitelist + user scope as :meth:`update`.

        Strategy (SQLite-specific — no per-row RETURNING from executemany):

        1. **Pre-check SELECT** — one query per chunk discovers which
           *memory_id* values actually exist in the DB for *user*.  Missing
           ids are immediately assigned
           ``UpdateBatchResult(error="Memory not found or wrong user")``.
        2. **executemany UPDATE** — runs only for confirmed-existing ids.
           A ``rowcount`` warning fires on the rare race between steps 1 and 2.
        """
        if not updates:
            return []

        results = [
            UpdateBatchResult(index=i, id=memory_id)
            for i, (memory_id, _) in enumerate(updates)
        ]
        index_map: dict[str, int] = {
            memory_id: i for i, (memory_id, _) in enumerate(updates)
        }
        grouped_updates: dict[tuple[str, ...], list[tuple[str, tuple]]] = {}
        for index, (memory_id, fields) in enumerate(updates):
            try:
                prepared = prepare_update_fields(fields)
                if not prepared:
                    continue
                columns = tuple(sorted(prepared))
                params = tuple(prepared[col] for col in columns) + (memory_id, user)
                grouped_updates.setdefault(columns, []).append((memory_id, params))
            except Exception as exc:
                results[index] = UpdateBatchResult(index=index, id=memory_id, error=str(exc))

        if not grouped_updates:
            return results

        all_ids: list[str] = list(
            {mid for entries in grouped_updates.values() for mid, _ in entries}
        )

        conn = self._conn()

        existing_ids = self._find_existing_ids(conn, user, all_ids)

        missing_ids = set(all_ids) - existing_ids
        for mid in missing_ids:
            idx = index_map[mid]
            results[idx] = UpdateBatchResult(
                index=idx,
                id=mid,
                error="Memory not found or wrong user",
            )
        with self.transaction():
            for columns, entries in grouped_updates.items():
                confirmed = [(mid, params) for mid, params in entries if mid in existing_ids]
                if not confirmed:
                    continue

                set_clause = ", ".join(f"{col} = ?" for col in columns)
                param_rows = [params for _, params in confirmed]
                cur = conn.executemany(
                    f"UPDATE pdm_signatures SET {set_clause} WHERE id = ? AND user = ?",
                    param_rows,
                )

                if cur.rowcount not in (-1, len(confirmed)):
                    logger.warning(
                        "[PDM-SQLite] update_batch touched %s/%s rows "
                        "(user=%s columns=%s); possible race on ids: %s",
                        cur.rowcount,
                        len(confirmed),
                        user,
                        list(columns),
                        [mid for mid, _ in confirmed],
                    )

            write_tags(
                conn,
                [
                    (user, mid, fields["intent_tags"])
                    for i, (mid, fields) in enumerate(updates)
                    if "intent_tags" in fields and mid in existing_ids and not results[i].error
                ],
                dialect="sqlite",
            )

        return results

    def delete(self, memory_id: str, user: str = "default") -> None:
        with self._saving() as conn:
            conn.execute(
                "UPDATE pdm_signatures SET is_deleted = 1 WHERE id = ? AND user = ? AND is_deleted = 0",
                (memory_id, user),
            )

    def hard_delete(self, memory_id: str, user: str = "default") -> None:
        with self._saving() as conn:
            conn.execute(
                "DELETE FROM pdm_signatures WHERE id = ? AND user = ?",
                (memory_id, user),
            )
            conn.execute(
                "DELETE FROM pdm_links WHERE user = ? AND (pressure_id = ? OR neighbor_id = ?)",
                (user, memory_id, memory_id),
            )
            conn.execute("DELETE FROM pdm_tags WHERE pressure_id = ? AND user = ?", (memory_id, user))

    def list(
        self,
        user: str = "default",
        limit: int = 100,
        min_pressure: float = 0.0,
        drawer: str | None = None,
        cursor_id: str | None = None,
        include_deleted: bool = False,
        tag_any: builtins.list[str] | tuple[str, ...] | None = None,
        min_carried: float = 0.0,
        fact_any: builtins.list[str] | tuple[str, ...] | None = None,
    ) -> builtins.list[SignatureRecord]:
        where = ["user = ?", "p_magnitude >= ?"]
        params: list = [user, min_pressure]
        if not include_deleted:
            where.append("is_deleted = 0")
        if min_carried > 0:
            where.append(f"{CARRIED_SQL} >= ?")
            params.append(min_carried)
        if drawer:
            where.append("drawer_domain = ?")
            params.append(drawer)
        tags = tag_words(tag_any)[:32]
        if tags:
            where.append(
                "id IN (SELECT pressure_id FROM pdm_tags WHERE user = ? "
                f"AND word IN ({', '.join('?' * len(tags))}))"
            )
            params.extend([user, *tags])
        patterns = like_patterns(fact_any)
        if patterns:
            either = " OR ".join(["compressed_fact LIKE ? ESCAPE '\\'"] * len(patterns))
            where.append(f"({either})")
            params.extend(patterns)
        if cursor_id:
            cursor = self._conn().execute(
                "SELECT p_magnitude FROM pdm_signatures WHERE id = ? AND user = ?",
                (cursor_id, user),
            ).fetchone()
            if cursor is not None:
                where.append("(p_magnitude < ? OR (p_magnitude = ? AND id < ?))")
                p_cursor = float(cursor["p_magnitude"])
                params.extend([p_cursor, p_cursor, cursor_id])

        query = (
            f"SELECT * FROM pdm_signatures WHERE {' AND '.join(where)} "
            "ORDER BY p_magnitude DESC, id DESC LIMIT ?"
        )
        params.append(limit)
        rows = self._conn().execute(query, params).fetchall()
        return [mapping_to_record(r) for r in rows]

    def write_links(self, user: str, rows: builtins.list[LinkRow]) -> int:
        if not rows:
            return 0
        with self._saving() as conn:
            cur = conn.cursor()
            cur.executemany(
                "INSERT OR IGNORE INTO pdm_links (user, pressure_id, neighbor_id, kind, status_at_write, "
                "v_at_write, written_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [link_insert_row(user, link) for link in rows],
            )
        return max(0, cur.rowcount)

    def links(
        self,
        user: str,
        ids: Sequence[str],
        *,
        side: str,
        kind: str | None = None,
    ) -> builtins.list[LinkRow]:
        column = "pressure_id" if side == "out" else "neighbor_id"
        ids = list(dict.fromkeys(ids))
        found: builtins.list[LinkRow] = []
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ", ".join("?" * len(chunk))
            sql = f"SELECT * FROM pdm_links WHERE user = ? AND {column} IN ({marks})"
            params: list[Any] = [user, *chunk]
            if kind:
                sql += " AND kind = ?"
                params.append(kind)
            found += [mapping_to_link(r) for r in self._conn().execute(sql, params)]
        return found

    def save_coverage_gap(
        self, user: str, source: str, gap_from: datetime, gap_to: datetime
    ) -> int:
        with self._saving() as conn:
            conn.execute(
                "INSERT INTO pdm_coverage_gaps (user, source, gap_from, gap_to) VALUES (?, ?, ?, ?)",
                (user, source, gap_from.isoformat(), gap_to.isoformat()),
            )
        return 0  # Memory.report_coverage_gap amends local verdicts itself

    def claims(
        self,
        user: str,
        *,
        verdict: str,
        source: str | None = None,
        due_by: datetime | None = None,
    ) -> builtins.list[SignatureRecord]:
        sql = (
            'SELECT * FROM pdm_signatures WHERE user = ? AND is_deleted = 0 '
            "AND direction != '' AND verdict = ?"
        )
        params: list[Any] = [user, verdict]
        if source is not None:
            sql += " AND outcome_source = ?"
            params.append(source)
        if due_by is not None:
            sql += " AND due <= ?"
            params.append(due_by.isoformat())
        return [mapping_to_record(r) for r in self._conn().execute(sql, params)]

    def coverage_gaps(self, user: str, source: str) -> builtins.list[tuple[datetime, datetime]]:
        rows = self._conn().execute(
            'SELECT gap_from, gap_to FROM pdm_coverage_gaps WHERE user = ? AND source = ?',
            (user, source),
        )
        return [(parse_dt(r["gap_from"]), parse_dt(r["gap_to"])) for r in rows]

    def count_below_carried(self, user: str, theta: float) -> int:
        row = self._conn().execute(
            "SELECT COUNT(*) FROM pdm_signatures WHERE user = ? AND is_deleted = 0 "
            f"AND {CARRIED_SQL} < ?",
            (user, theta),
        ).fetchone()
        return int(row[0]) if row else 0

    def list_drawers(self, user: str = "default") -> builtins.list[DrawerInfo]:
        rows = self._conn().execute(
            """
            SELECT
                d.domain,
                d.description,
                COUNT(s.id)       AS sig_count,
                AVG(s.p_magnitude) AS avg_pressure
            FROM pdm_drawers d
            LEFT JOIN pdm_signatures s
                ON s.drawer_domain = d.domain AND s.user = d.user AND s.is_deleted = 0
            WHERE d.user = ?
            GROUP BY d.domain, d.description
            ORDER BY d.domain
            """,
            (user,),
        ).fetchall()
        return [
            DrawerInfo(
                domain=r["domain"],
                signature_count=r["sig_count"] or 0,
                avg_pressure=round(r["avg_pressure"] or 0.0, 2),
                description=r["description"] or "",
            )
            for r in rows
        ]

    def count(self, user: str = "default") -> int:
        row = self._conn().execute(
            "SELECT COUNT(*) FROM pdm_signatures WHERE user = ? AND is_deleted = 0",
            (user,),
        ).fetchone()
        return row[0] if row else 0
