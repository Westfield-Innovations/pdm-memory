# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
PostgreSQL Storage Driver — server-grade PDM backend.

Requires: pip install "pdm-memory[postgres]"  (psycopg >= 3.1)

Usage:
    driver = PostgresDriver("postgresql://user:pass@localhost:5432/pdm")
    mem = Memory(store="postgresql://user:pass@localhost:5432/pdm")
"""

from __future__ import annotations

import builtins
import hashlib
import logging
import threading
import uuid
from collections.abc import Generator, Iterator, Sequence
from contextlib import contextmanager, suppress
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
from pdm_memory.storage.errors import IDEMPOTENCY_KEY_TAKEN, IdempotencyKeyTaken
from pdm_memory.storage.schema import (
    CARRIED_SQL,
    SCHEMA_POSTGRES,
    apply_postgres_migrations,
    cursor_after,
    cursor_place,
    increment_set_clause,
    like_patterns,
    link_insert_row,
    mapping_to_link,
    mapping_to_record,
    parse_dt,
    prepare_update_fields,
    signature_insert_row,
    tag_words,
    text_hits_sql,
    write_tags,
)
from pdm_memory.storage.sync_state import SyncStateMixin
from pdm_memory.storage.wordings import WordingsMixin

logger = logging.getLogger(__name__)

_INSERT_SIGNATURE_SQL = """
INSERT INTO pdm_signatures (
    id, "user", compressed_fact, compressed_fact_hash, source,
    p_magnitude, t_persistence, phase_privilege, effective_spike,
    intent_tags, question_regime, domain, drawer_domain,
    retrieval_count, last_retrieved, created_at,
    validation_prediction_total, validation_prediction_correct,
    decay_rate, t_deadline, t_event_at, urgency_rate, metadata,
    is_deleted, idempotency_key, validation_status,
    direction, outcome_source, due, watch_window, outcome, verdict, event_time, report_time,
    updated_at
) VALUES (
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s, %s,
    %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s,
    %s, %s, %s, %s, %s, %s, %s, %s,
    %s
)
ON CONFLICT (id) DO NOTHING
RETURNING id
"""

_INSERT_DRAWER_SQL = """
INSERT INTO pdm_drawers (domain, "user", description)
VALUES (%s, %s, %s)
ON CONFLICT (domain, "user") DO NOTHING
"""


_KEY_INDEX = "idx_pdm_user_idempotency"
_KEY_TAKEN = object()  # marks a row of a batch that a taken idempotency key kept out


def _key_taken(exc: Exception) -> bool:
    """Whether *exc* is the unique index on user and idempotency key."""
    diag = getattr(exc, "diag", None)
    return getattr(diag, "constraint_name", None) == _KEY_INDEX


class PostgresDriver(SyncStateMixin, WordingsMixin, BaseStorage):
    _SYNC_PLACEHOLDER = "%s"
    _SYNC_USER_COLUMN = '"user"'
    _CHUNK_SIZE = 500
    """
    PostgreSQL-backed PDM storage.

    Args:
        dsn:       psycopg connection string (postgresql://…).
        store_raw: If False, only SHA-256 hashes of text are persisted.
    """

    def __init__(self, dsn: str, store_raw: bool = True) -> None:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise ImportError(
                'PostgreSQL storage requires psycopg. '
                'Install with: pip install "pdm-memory[postgres]"'
            ) from exc

        self.dsn = dsn
        self.store_raw = store_raw
        self._local = threading.local()
        self._psycopg = psycopg
        self._dict_row = dict_row
        conn = self._conn()
        self._lock_setup(conn)
        for statement in SCHEMA_POSTGRES.split(";"):
            stmt = statement.strip()
            if stmt:
                conn.execute(stmt)
        apply_postgres_migrations(conn)
        self._commit_if_idle(conn)
        logger.debug("[PDM-Postgres] Connected (store_raw=%s)", store_raw)

    @contextmanager
    def transaction(self) -> Generator[None]:
        conn = self._conn()
        depth = getattr(self._local, "txn_depth", 0)
        if depth == 0:
            conn.execute("BEGIN")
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

    @staticmethod
    def _lock_setup(conn: Any) -> None:
        """
        Let one opener at a time change the tables, until its transaction ends.

        Two at once deadlock, or both create the same table. ``DO`` and not
        ``SELECT``: ``_end_reads`` commits after a lone SELECT, which would
        release the lock at once.
        """
        conn.execute("DO $$ BEGIN PERFORM pg_advisory_xact_lock(hashtext('pdm_memory_setup')); END $$")

    _MAX_FACT_LOCKS = 256

    @contextmanager
    def fact_lock(self, user: str, fact_hashes: Sequence[str]) -> Generator[None]:
        """
        A transaction that holds an advisory lock per user and fact until it ends.

        It must run inside ``transaction()``: a lone SELECT is committed by
        ``_end_reads``, which would release the lock at once. Keys are taken in
        order so two batches cannot wait on each other. A very large batch locks
        a fixed set of buckets instead of one key per fact, to spare the lock table.
        """
        names = sorted(set(fact_hashes))
        if len(names) > self._MAX_FACT_LOCKS:
            names = sorted({f"bucket-{int(name[:8], 16) % self._MAX_FACT_LOCKS}" for name in names})
        keys = sorted(
            {
                int.from_bytes(
                    hashlib.blake2b(f"{user}\0{name}".encode(), digest_size=8).digest(),
                    "big",
                    signed=True,
                )
                for name in names
            }
        )
        with self.transaction():
            conn = self._conn()
            for key in keys:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (key,))
            yield

    @contextmanager
    def read_snapshot(self) -> Generator[StoreSnapshot]:
        """One REPEATABLE READ, READ ONLY transaction, read through server-side cursors."""
        conn = self._conn()
        if getattr(self._local, "txn_depth", 0):
            raise RuntimeError("a snapshot cannot be taken inside an open transaction")
        conn.commit()  # leave any idle read, so the next statement opens the snapshot
        try:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            self._local.txn_depth = 1  # nothing commits the read away
            # The first read is what fixes what the snapshot sees.
            tables = {
                table
                for table in BACKUP_TABLES
                if conn.execute("SELECT to_regclass(%s) AS t", (table,)).fetchone()["t"]
            }

            def fetch(table: str, user: str) -> Iterator[Any]:
                with conn.cursor(name=f"pdm_backup_{table}_{uuid.uuid4().hex}") as cursor:
                    cursor.itersize = self._CHUNK_SIZE
                    cursor.execute(
                        f'SELECT * FROM {table} WHERE "user" = %s ORDER BY {BACKUP_TABLES[table]}',
                        (user,),
                    )
                    yield from cursor

            yield StoreSnapshot(tables, fetch)
        finally:
            self._local.txn_depth = 0
            conn.rollback()

    def _row(self, memory_id: str, user: str) -> SignatureRecord | None:
        query = 'SELECT * FROM pdm_signatures WHERE id = %s AND "user" = %s'
        row = self._conn().execute(query, (memory_id, user)).fetchone()
        return mapping_to_record(row) if row else None

    def _conn(self) -> Any:
        conn = getattr(self._local, "conn", None)
        if conn is not None and getattr(self._local, "txn_depth", 0) == 0:
            status = conn.info.transaction_status.name
            if status == "INERROR":  # a failed read; its error was already raised
                with suppress(Exception):
                    conn.rollback()
            if status in ("IDLE", "INERROR"):
                self._local.unsaved = False
            if getattr(self._local, "unsaved", False):
                # Not swapped before the commit, or a lost write would look saved.
                self._local.unsaved = not conn.closed
            elif self._lost(conn):
                conn = None
        if conn is None:
            conn = self._local.conn = self._psycopg.connect(
                self.dsn,
                autocommit=False,
                row_factory=self._dict_row,
            )
            self._end_reads(conn)
        return conn

    @staticmethod
    def _lost(conn: Any) -> bool:
        """
        Whether the server has closed *conn*. No round trip: this reads what has
        already arrived. The server's goodbye comes first and only then the end,
        hence twice.
        """
        with suppress(Exception):
            conn.pgconn.consume_input()
            conn.pgconn.consume_input()
        return conn.closed

    @contextmanager
    def _saving(self) -> Generator[Any]:
        """
        The connection for one write: saved whole, or undone when anything fails.

        Without the rollback the failed write stays open and the server refuses
        every later call. Inside ``transaction()`` that block decides.
        """
        conn = self._conn()
        try:
            yield conn
            self._commit_if_idle(conn)
        except BaseException:
            if getattr(self._local, "txn_depth", 0) == 0:
                with suppress(Exception):  # a lost connection has nothing to undo
                    conn.rollback()
            raise

    def _end_reads(self, conn: Any) -> None:
        """
        Close the transaction that a read outside any other one opens.

        Left open, it holds the table locks that a second ``Memory`` needs to
        start, and keeps the server from cleaning up old rows. The rows are
        already in the client by then, so nothing is lost.
        """
        idle = self._psycopg.pq.TransactionStatus.IDLE
        execute = conn.execute

        def execute_and_end(query: Any, *args: Any, **kwargs: Any) -> Any:
            alone = (
                conn.info.transaction_status == idle
                and isinstance(query, str)
                and query.lstrip()[:6].upper() == "SELECT"
                and "FOR UPDATE" not in query
            )
            try:
                return execute(query, *args, **kwargs)
            finally:
                if alone and not conn.closed:
                    conn.commit()

        conn.execute = execute_and_end

    def _commit_if_idle(self, conn: Any) -> None:
        if getattr(self._local, "txn_depth", 0) == 0:
            self._local.unsaved = False
            conn.commit()

    def close(self) -> None:
        if hasattr(self._local, "conn") and self._local.conn is not None:
            self._local.conn.close()
            self._local.conn = None

    def save(self, sig: SignatureRecord) -> str:
        with self._saving() as conn:
            try:
                # A savepoint, so a taken key leaves the caller's transaction usable.
                with self._savepoint(conn):
                    cur = conn.execute(
                        _INSERT_SIGNATURE_SQL, signature_insert_row(sig, store_raw=self.store_raw)
                    )
            except self._psycopg.errors.UniqueViolation as exc:
                if _key_taken(exc):
                    raise IdempotencyKeyTaken(
                        f"unique idempotency key already used: {sig.idempotency_key}"
                    ) from exc
                raise
            row = cur.fetchone() if hasattr(cur, "fetchone") else None
            if not row and hasattr(cur, "rowcount") and cur.rowcount == 0:
                raise ValueError(f"Signature record with id '{sig.id}' already exists")
            write_tags(conn, [(sig.user, sig.id, sig.intent_tags)], dialect="postgres")
            conn.execute(_INSERT_DRAWER_SQL, (sig.drawer_domain, sig.user, ""))
        logger.debug("[PDM-Postgres] Saved signature %s (P=%.1f)", sig.id, sig.p_magnitude)
        return sig.id

    def save_batch(self, sigs: builtins.list[SignatureRecord]) -> builtins.list[SaveBatchResult]:
        if not sigs:
            return []

        results = [SaveBatchResult(index=i, id=None) for i in range(len(sigs))]
        seen_ids: set[str] = set()
        pending: list[tuple[int, SignatureRecord]] = []
        for index, sig in enumerate(sigs):
            if sig.id in seen_ids:
                results[index] = SaveBatchResult(
                    index=index, id=None, error="Duplicate id in batch",
                )
                continue
            seen_ids.add(sig.id)
            pending.append((index, sig))

        if not pending:
            return results

        conn = self._conn()
        with self.transaction():
            seen_drawers: set[tuple[str, str]] = set()

            for start in range(0, len(pending), self._CHUNK_SIZE):
                chunk = pending[start:start + self._CHUNK_SIZE]
                params = [
                    signature_insert_row(sig, store_raw=self.store_raw)
                    for _, sig in chunk
                ]

                try:
                    with self._savepoint(conn):  # a taken key undoes only this chunk
                        cur = conn.cursor()
                        cur.executemany(_INSERT_SIGNATURE_SQL, params, returning=True)
                        rows: list[Any] = []
                        while True:
                            row = cur.fetchone()
                            rows.append(row)
                            if not cur.nextset():
                                break
                except self._psycopg.errors.UniqueViolation as exc:
                    if not _key_taken(exc):
                        raise
                    rows = [self._insert_alone(conn, one) for one in params]
                    for (index, _), row in zip(chunk, rows):
                        if row is _KEY_TAKEN:
                            results[index] = SaveBatchResult(
                                index=index, id=None, error=IDEMPOTENCY_KEY_TAKEN
                            )

                write_tags(
                    conn,
                    [
                        (sig.user, sig.id, sig.intent_tags)
                        for (_, sig), row in zip(chunk, rows)
                        if row is not None and row is not _KEY_TAKEN
                    ],
                    dialect="postgres",
                )
                drawer_rows: list[tuple[str, str, str]] = []
                for (index, sig), row in zip(chunk, rows):
                    if row is _KEY_TAKEN:
                        continue
                    if row is not None:
                        drawer_key = (sig.drawer_domain, sig.user)
                        if drawer_key not in seen_drawers:
                            drawer_rows.append((sig.drawer_domain, sig.user, ""))
                            seen_drawers.add(drawer_key)
                        results[index] = SaveBatchResult(index=index, id=sig.id)
                    else:
                        results[index] = SaveBatchResult(
                            index=index, id=None, error="Duplicate id already exists",
                        )

                if drawer_rows:
                    conn.cursor().executemany(_INSERT_DRAWER_SQL, drawer_rows)

        return results

    @contextmanager
    def _savepoint(self, conn: Any) -> Generator[None]:
        """
        Undo only this block when it fails, and leave the transaction around it usable.

        Not ``conn.transaction()``: outside a transaction that one commits at its
        end, which would save a half-finished write.
        """
        name = f"pdm_{uuid.uuid4().hex}"
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            with suppress(Exception):  # a lost connection has nothing to undo
                conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
            raise
        conn.execute(f"RELEASE SAVEPOINT {name}")

    def _insert_alone(self, conn: Any, params: Any) -> Any:
        """Insert one row of a batch in its own savepoint; ``_KEY_TAKEN`` if its key is used."""
        try:
            with self._savepoint(conn):
                return conn.execute(_INSERT_SIGNATURE_SQL, params).fetchone()
        except self._psycopg.errors.UniqueViolation as exc:
            if not _key_taken(exc):
                raise
            return _KEY_TAKEN

    def get(self, memory_id: str, user: str = "default") -> SignatureRecord | None:
        row = self._conn().execute(
            'SELECT * FROM pdm_signatures WHERE id = %s AND "user" = %s AND is_deleted = 0',
            (memory_id, user),
        ).fetchone()
        return mapping_to_record(row) if row else None

    def id_in_use(self, memory_id: str) -> bool:
        row = self._conn().execute(
            "SELECT 1 FROM pdm_signatures WHERE id = %s LIMIT 1", (memory_id,)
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
           ``SELECT * … WHERE "user" = %s AND id IN (…) AND is_deleted = 0``.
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
            placeholders = ", ".join(["%s"] * len(chunk))
            rows = conn.execute(
                f'SELECT * FROM pdm_signatures WHERE "user" = %s AND id IN ({placeholders}) '
                "AND is_deleted = 0",
                [user, *chunk],
            ).fetchall()
            for row in rows:
                rec = mapping_to_record(row)
                result[rec.id] = rec

        return result

    def find_by_hash(self, text_hash: str, user: str = "default") -> SignatureRecord | None:
        row = self._conn().execute(
            'SELECT * FROM pdm_signatures WHERE "user" = %s AND compressed_fact_hash = %s '
            "AND is_deleted = 0 LIMIT 1",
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
        unique: list[str] = list(dict.fromkeys(cleaned))
        placeholders = ",".join("%s" for _ in unique)
        rows = self._conn().execute(
            f'SELECT * FROM pdm_signatures WHERE "user" = %s AND is_deleted = 0 '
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
            'SELECT * FROM pdm_signatures WHERE "user" = %s AND idempotency_key = %s '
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
        placeholders = ",".join("%s" for _ in unique)
        rows = self._conn().execute(
            f'SELECT * FROM pdm_signatures WHERE "user" = %s AND is_deleted = 0 '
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
            logger.warning("[PDM-Postgres] ping failed: %s", exc)
            return False

    def update(self, memory_id: str, user: str = "default", **fields) -> None:
        prepared = prepare_update_fields(fields)
        if not prepared:
            return

        set_clause = ", ".join(f"{col} = %s" for col in prepared)
        values = list(prepared.values()) + [memory_id, user]
        with self._saving() as conn:
            cur = conn.execute(
                f'UPDATE pdm_signatures SET {set_clause} WHERE id = %s AND "user" = %s',
                values,
            )
            if cur.rowcount and "intent_tags" in fields:
                write_tags(conn, [(user, memory_id, fields["intent_tags"])], dialect="postgres")
        if cur.rowcount == 0:
            logger.warning(
                "[PDM-Postgres] update(%s) affected 0 rows (missing or wrong user=%s)",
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
        set_clause, values = increment_set_clause(deltas or {}, fields, "%s")
        if not set_clause:
            return self.get(memory_id, user=user) is not None
        where = 'id = %s AND "user" = %s'
        params = [memory_id, user]
        if expect_verdict is not None:
            where += " AND verdict = %s"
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
        if not updates:
            return []

        results = [UpdateBatchResult(index=i, id=memory_id) for i, (memory_id, _) in enumerate(updates)]
        index_map = {memory_id: i for i, (memory_id, _) in enumerate(updates)}

        grouped: dict[tuple[str, ...], list[tuple[str, tuple]]] = {}
        for index, (memory_id, fields) in enumerate(updates):
            try:
                prepared = prepare_update_fields(fields)
                if not prepared:
                    continue
                columns = tuple(sorted(prepared))
                params = tuple(prepared[c] for c in columns) + (memory_id, user)
                grouped.setdefault(columns, []).append((memory_id, params))
            except Exception as exc:
                results[index] = UpdateBatchResult(index=index, id=memory_id, error=str(exc))

        if not grouped:
            return results

        conn = self._conn()
        with self.transaction():
            for columns, entries in grouped.items():
                set_clause = ", ".join(f"{col} = %s" for col in columns)
                sql = (
                    f'UPDATE pdm_signatures SET {set_clause} '
                    f'WHERE id = %s AND "user" = %s RETURNING id'
                )

                for start in range(0, len(entries), self._CHUNK_SIZE):
                    chunk = entries[start:start + self._CHUNK_SIZE]
                    params_list = [p for _, p in chunk]

                    cur = conn.cursor()
                    cur.executemany(sql, params_list, returning=True)

                    touched: set[str] = set()
                    while True:
                        row = cur.fetchone()
                        if row is not None:
                            mid = row["id"] if isinstance(row, dict) or hasattr(row, "keys") else row[0]
                            touched.add(mid)
                        if not hasattr(cur, "nextset") or not cur.nextset():
                            break

                    if len(touched) != len(chunk):
                        missing = [mid for mid, _ in chunk if mid not in touched]
                        for mid in missing:
                            idx = index_map[mid]
                            results[idx] = UpdateBatchResult(index=idx, id=mid, error="Memory not found or wrong user")
                        logger.warning(
                            "[PDM-Postgres] update_batch: %s/%s rows touched "
                            "(user=%s columns=%s); missing ids: %s",
                            len(touched), len(chunk), user, list(columns), missing[:20],
                        )

            write_tags(
                conn,
                [
                    (user, mid, fields["intent_tags"])
                    for i, (mid, fields) in enumerate(updates)
                    if "intent_tags" in fields and not results[i].error
                ],
                dialect="postgres",
            )

        return results

    def delete(self, memory_id: str, user: str = "default") -> None:
        with self._saving() as conn:
            conn.execute(
                'UPDATE pdm_signatures SET is_deleted = 1, updated_at = %s '
                'WHERE id = %s AND "user" = %s AND is_deleted = 0',
                (datetime.now(tz=timezone.utc).isoformat(), memory_id, user),
            )

    def hard_delete(self, memory_id: str, user: str = "default") -> None:
        with self._saving() as conn:
            conn.execute(
                'DELETE FROM pdm_signatures WHERE id = %s AND "user" = %s',
                (memory_id, user),
            )
            conn.execute(
                'DELETE FROM pdm_links WHERE "user" = %s AND (pressure_id = %s OR neighbor_id = %s)',
                (user, memory_id, memory_id),
            )
            conn.execute(
                'DELETE FROM pdm_tags WHERE pressure_id = %s AND "user" = %s', (memory_id, user)
            )

    def cursor_after(self, rec: SignatureRecord) -> str:
        return cursor_after(rec)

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
        where = ['"user" = %s', "p_magnitude >= %s"]
        params: list[Any] = [user, min_pressure]
        if not include_deleted:
            where.append("is_deleted = 0")
        if min_carried > 0:
            where.append(f"{CARRIED_SQL} >= %s")
            params.append(min_carried)
        if drawer:
            where.append("drawer_domain = %s")
            params.append(drawer)
        tags = tag_words(tag_any)[:32]
        if tags:
            # An array, not IN (subquery): the planner then reads the tag rows once
            # whatever its statistics say. Right after a bulk import, with none, the
            # subquery became a nested loop that took seconds.
            where.append(
                'id = ANY(ARRAY(SELECT pressure_id FROM pdm_tags WHERE "user" = %s '
                "AND word = ANY(%s)))"
            )
            params.extend([user, tags])
        patterns = like_patterns(fact_any)
        if patterns:
            where.append("compressed_fact ILIKE ANY(%s)")
            params.append(patterns)
        if cursor_id:
            pressure, last_id = cursor_place(cursor_id, lambda memory_id: self._conn().execute(
                'SELECT p_magnitude FROM pdm_signatures WHERE id = %s AND "user" = %s',
                (memory_id, user),
            ).fetchone())
            where.append("(p_magnitude < %s OR (p_magnitude = %s AND id < %s))")
            params.extend([pressure, pressure, last_id])

        query = (
            f'SELECT * FROM pdm_signatures WHERE {" AND ".join(where)} '
            "ORDER BY p_magnitude DESC, id DESC LIMIT %s"
        )
        params.append(limit)
        rows = self._conn().execute(query, params).fetchall()
        return [mapping_to_record(r) for r in rows]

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
        if not words:
            return []
        hits, params = text_hits_sql(words[:16], dialect="postgres")
        where = ['"user" = %s', "is_deleted = 0", "p_magnitude >= %s"]
        scope: list[Any] = [user, min_pressure]
        if min_carried > 0:
            where.append(f"{CARRIED_SQL} >= %s")
            scope.append(min_carried)
        if drawer:
            where.append("drawer_domain = %s")
            scope.append(drawer)
        rows = self._conn().execute(
            f"SELECT * FROM (SELECT *, {hits} AS text_hits FROM pdm_signatures "
            f"WHERE {' AND '.join(where)}) AS found WHERE text_hits > 0 "
            "ORDER BY text_hits DESC, p_magnitude DESC, id DESC LIMIT %s",
            [*params, *scope, limit],
        )
        return [mapping_to_record(r) for r in rows.fetchall()]

    @property
    def sync_key(self) -> str:
        # The DSN may hold a password, so only its hash is kept.
        return f"postgres:{hashlib.sha256(self.dsn.encode()).hexdigest()}"

    def write_links(self, user: str, rows: builtins.list[LinkRow]) -> int:
        if not rows:
            return 0
        with self._saving() as conn:
            cur = conn.cursor()
            cur.executemany(
                'INSERT INTO pdm_links ("user", pressure_id, neighbor_id, kind, status_at_write, '
                "v_at_write, written_at) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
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
            sql = f'SELECT * FROM pdm_links WHERE "user" = %s AND {column} = ANY(%s)'
            params: list[Any] = [user, chunk]
            if kind:
                sql += " AND kind = %s"
                params.append(kind)
            found += [mapping_to_link(r) for r in self._conn().execute(sql, params)]
        return found

    def save_coverage_gap(
        self, user: str, source: str, gap_from: datetime, gap_to: datetime
    ) -> int:
        with self._saving() as conn:
            conn.execute(
                'INSERT INTO pdm_coverage_gaps ("user", source, gap_from, gap_to) VALUES (%s, %s, %s, %s)',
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
        sql = 'SELECT * FROM pdm_signatures WHERE "user" = %s AND is_deleted = 0 AND direction != \'\''
        params: list[Any] = [user]
        if verdict == "":
            # A literal, so a prepared (generic) plan still matches the open-claims partial index.
            sql += " AND verdict = ''"
        else:
            sql += " AND verdict = %s"
            params.append(verdict)
        if source is not None:
            sql += " AND outcome_source = %s"
            params.append(source)
        if due_by is not None:
            sql += " AND due <= %s"
            params.append(due_by.isoformat())
        return [mapping_to_record(r) for r in self._conn().execute(sql, params)]

    def coverage_gaps(self, user: str, source: str) -> builtins.list[tuple[datetime, datetime]]:
        rows = self._conn().execute(
            'SELECT gap_from, gap_to FROM pdm_coverage_gaps WHERE "user" = %s AND source = %s',
            (user, source),
        )
        return [(parse_dt(r["gap_from"]), parse_dt(r["gap_to"])) for r in rows]

    def count_below_carried(self, user: str, theta: float) -> int:
        row = self._conn().execute(
            'SELECT COUNT(*) AS n FROM pdm_signatures WHERE "user" = %s AND is_deleted = 0 '
            f"AND {CARRIED_SQL} < %s",
            (user, theta),
        ).fetchone()
        return int(row["n"]) if row else 0

    def list_drawers(self, user: str = "default") -> builtins.list[DrawerInfo]:
        rows = self._conn().execute(
            """
            SELECT
                d.domain,
                d.description,
                COUNT(s.id)        AS sig_count,
                AVG(s.p_magnitude) AS avg_pressure
            FROM pdm_drawers d
            LEFT JOIN pdm_signatures s
                ON s.drawer_domain = d.domain AND s."user" = d."user" AND s.is_deleted = 0
            WHERE d."user" = %s
            GROUP BY d.domain, d.description
            ORDER BY d.domain
            """,
            (user,),
        ).fetchall()
        return [
            DrawerInfo(
                domain=r["domain"],
                signature_count=r["sig_count"] or 0,
                avg_pressure=round(float(r["avg_pressure"] or 0.0), 2),
                description=r["description"] or "",
            )
            for r in rows
        ]

    def count(self, user: str = "default") -> int:
        row = self._conn().execute(
            'SELECT COUNT(*) AS cnt FROM pdm_signatures WHERE "user" = %s AND is_deleted = 0',
            (user,),
        ).fetchone()
        return int(row["cnt"]) if row else 0
