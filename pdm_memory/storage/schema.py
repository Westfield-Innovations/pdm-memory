# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Shared PDM storage schema helpers — backend-agnostic."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from pdm_memory.core.math import DEFAULT_MIN_P, weight_of
from pdm_memory.core.signature import LinkRow, SignatureRecord

logger = logging.getLogger(__name__)

_HASH_MARKER = re.compile(r"\[HASH:[0-9a-f]{64}\]\Z")

UPDATABLE_COLUMNS: frozenset[str] = frozenset(
    {
        "compressed_fact",
        "compressed_fact_hash",
        "source",
        "p_magnitude",
        "t_persistence",
        "phase_privilege",
        "effective_spike",
        "intent_tags",
        "question_regime",
        "domain",
        "drawer_domain",
        "retrieval_count",
        "last_retrieved",
        "created_at",
        "validation_prediction_total",
        "validation_prediction_correct",
        "decay_rate",
        "t_deadline",
        "t_event_at",
        "urgency_rate",
        "metadata",
        "is_deleted",
        "idempotency_key",
        "validation_status",
        "direction",
        "outcome_source",
        "due",
        "watch_window",
        "outcome",
        "verdict",
        "event_time",
        "report_time",
        "updated_at",
    }
)

# What a sync carries. A write to any of these is an edit, and stamps ``updated_at``. Use, verdict
# counts and claims are not: they must not make a stale text look newer, so a sync copies a
# verdict apart from the text.
_EDITED_COLUMNS: frozenset[str] = frozenset(
    {
        "compressed_fact",
        "p_magnitude",
        "t_persistence",
        "phase_privilege",
        "intent_tags",
        "drawer_domain",
        "t_deadline",
        "t_event_at",
        "urgency_rate",
        "metadata",
        "is_deleted",
    }
)

# The claim on a signature (PDM v1.9 change 4); '' means none. Added by migration.
CLAIM_COLUMNS: tuple[tuple[str, str], ...] = (
    ("direction", "TEXT NOT NULL DEFAULT ''"),
    ("outcome_source", "TEXT NOT NULL DEFAULT ''"),
    ("due", "TEXT"),
    ("watch_window", "REAL"),
    ("outcome", "TEXT NOT NULL DEFAULT ''"),
    ("verdict", "TEXT NOT NULL DEFAULT ''"),
    ("event_time", "TEXT"),
    ("report_time", "TEXT"),
)

# The carried number (PDM v1.9 change 10): P × V on the 0–100 scale. The fade
# 0.5^(t/T½) is at most 1, so the carried number is never below the weight and a
# gate on it never drops a row the exact weight would keep. Kept as an index on
# this expression: nothing writes it, so it cannot drift from the row.
CARRIED_SQL: str = (
    "(p_magnitude * (validation_prediction_correct + 1.0)"
    " / (validation_prediction_total + 2.0))"
)


_CURSOR_PREFIX = "after:"


def carried_of(rec: SignatureRecord) -> float:
    """The carried number of *rec*, as :data:`CARRIED_SQL` computes it."""
    return (
        rec.p_magnitude
        * (rec.validation_prediction_correct + 1.0)
        / (rec.validation_prediction_total + 2.0)
    )


# Counters a write may move by a delta, in one statement (no lost update).
INCREMENTABLE_COLUMNS: frozenset[str] = frozenset(
    {"retrieval_count", "validation_prediction_total", "validation_prediction_correct"}
)

SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS pdm_signatures (
    id                              TEXT PRIMARY KEY,
    user                            TEXT NOT NULL DEFAULT 'default',
    compressed_fact                 TEXT NOT NULL,
    compressed_fact_hash            TEXT NOT NULL,
    source                          TEXT NOT NULL DEFAULT 'manual',
    p_magnitude                     REAL NOT NULL DEFAULT 50.0,
    t_persistence                   REAL NOT NULL DEFAULT 30.0,
    phase_privilege                 REAL NOT NULL DEFAULT 1.0,
    effective_spike                 REAL,
    intent_tags                     TEXT NOT NULL DEFAULT '[]',
    question_regime                 TEXT NOT NULL DEFAULT 'neutral',
    domain                          TEXT NOT NULL DEFAULT 'insight',
    drawer_domain                   TEXT NOT NULL DEFAULT 'general',
    retrieval_count                 INTEGER NOT NULL DEFAULT 0,
    last_retrieved                  TEXT,
    created_at                      TEXT NOT NULL,
    validation_prediction_total     INTEGER NOT NULL DEFAULT 0,
    validation_prediction_correct   INTEGER NOT NULL DEFAULT 0,
    decay_rate                      REAL NOT NULL DEFAULT 0.9,
    t_deadline                      TEXT,
    t_event_at                      TEXT,
    urgency_rate                    REAL NOT NULL DEFAULT 2.0,
    metadata                        TEXT NOT NULL DEFAULT '{}',
    is_deleted                      INTEGER NOT NULL DEFAULT 0,
    idempotency_key                 TEXT,
    validation_status               TEXT NOT NULL DEFAULT 'UNVALIDATED'
);

CREATE INDEX IF NOT EXISTS idx_pdm_user_pressure
    ON pdm_signatures (user, p_magnitude DESC);

CREATE INDEX IF NOT EXISTS idx_pdm_user_drawer
    ON pdm_signatures (user, drawer_domain);

CREATE INDEX IF NOT EXISTS idx_pdm_user_fact_hash
    ON pdm_signatures (user, compressed_fact_hash);

CREATE INDEX IF NOT EXISTS idx_pdm_user_active_pressure
    ON pdm_signatures (user, is_deleted, p_magnitude DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_pdm_user_id
    ON pdm_signatures (user, id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_pdm_user_idempotency
    ON pdm_signatures (user, idempotency_key)
    WHERE idempotency_key IS NOT NULL AND is_deleted = 0;

CREATE TABLE IF NOT EXISTS pdm_drawers (
    domain          TEXT NOT NULL,
    user            TEXT NOT NULL DEFAULT 'default',
    description     TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (domain, user)
);
"""

SCHEMA_POSTGRES = """
CREATE TABLE IF NOT EXISTS pdm_signatures (
    id                              TEXT PRIMARY KEY,
    "user"                          TEXT NOT NULL DEFAULT 'default',
    compressed_fact                 TEXT NOT NULL,
    compressed_fact_hash            TEXT NOT NULL,
    source                          TEXT NOT NULL DEFAULT 'manual',
    p_magnitude                     DOUBLE PRECISION NOT NULL DEFAULT 50.0,
    t_persistence                   DOUBLE PRECISION NOT NULL DEFAULT 30.0,
    phase_privilege                 DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    effective_spike                 DOUBLE PRECISION,
    intent_tags                     TEXT NOT NULL DEFAULT '[]',
    question_regime                 TEXT NOT NULL DEFAULT 'neutral',
    domain                          TEXT NOT NULL DEFAULT 'insight',
    drawer_domain                   TEXT NOT NULL DEFAULT 'general',
    retrieval_count                 INTEGER NOT NULL DEFAULT 0,
    last_retrieved                  TEXT,
    created_at                      TEXT NOT NULL,
    validation_prediction_total     INTEGER NOT NULL DEFAULT 0,
    validation_prediction_correct   INTEGER NOT NULL DEFAULT 0,
    decay_rate                      DOUBLE PRECISION NOT NULL DEFAULT 0.9,
    t_deadline                      TEXT,
    t_event_at                      TEXT,
    urgency_rate                    DOUBLE PRECISION NOT NULL DEFAULT 2.0,
    metadata                        TEXT NOT NULL DEFAULT '{}',
    is_deleted                      INTEGER NOT NULL DEFAULT 0,
    idempotency_key                 TEXT,
    validation_status               TEXT NOT NULL DEFAULT 'UNVALIDATED'
);

CREATE INDEX IF NOT EXISTS idx_pdm_user_pressure
    ON pdm_signatures ("user", p_magnitude DESC);

CREATE INDEX IF NOT EXISTS idx_pdm_user_drawer
    ON pdm_signatures ("user", drawer_domain);

CREATE INDEX IF NOT EXISTS idx_pdm_user_fact_hash
    ON pdm_signatures ("user", compressed_fact_hash);

CREATE INDEX IF NOT EXISTS idx_pdm_user_active_pressure
    ON pdm_signatures ("user", is_deleted, p_magnitude DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_pdm_user_id
    ON pdm_signatures ("user", id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_pdm_user_idempotency
    ON pdm_signatures ("user", idempotency_key)
    WHERE idempotency_key IS NOT NULL AND is_deleted = 0;

CREATE TABLE IF NOT EXISTS pdm_drawers (
    domain          TEXT NOT NULL,
    "user"          TEXT NOT NULL DEFAULT 'default',
    description     TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (domain, "user")
);
"""


def _key_index_skips_deleted_sqlite(conn: Any) -> bool:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_pdm_user_idempotency'"
    ).fetchone()
    return row is not None and "is_deleted" in row[0]


def _free_deleted_keys_sqlite(conn: Any) -> None:
    """
    Swap an idempotency index made when a deleted row still held its key.

    ``CREATE INDEX IF NOT EXISTS`` keeps the old definition, so the swap is
    explicit. The name stays, so an older SDK opens the store and leaves the
    index alone; the new rule is looser, so the build cannot fail on old rows.
    Checked again under the write lock, so two openers swap once.
    """
    if _key_index_skips_deleted_sqlite(conn):
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not _key_index_skips_deleted_sqlite(conn):
            conn.execute("DROP INDEX IF EXISTS idx_pdm_user_idempotency")
            conn.execute(
                "CREATE UNIQUE INDEX idx_pdm_user_idempotency "
                "ON pdm_signatures (user, idempotency_key) "
                "WHERE idempotency_key IS NOT NULL AND is_deleted = 0"
            )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:  # SQLite may have ended it itself
            conn.execute("ROLLBACK")
        raise


def _key_index_skips_deleted_postgres(conn: Any) -> bool:
    row = conn.execute(
        "SELECT indexdef FROM pg_indexes "
        "WHERE schemaname = current_schema() AND indexname = 'idx_pdm_user_idempotency'"
    ).fetchone()
    return row is not None and "is_deleted" in row["indexdef"]


def _free_deleted_keys_postgres(conn: Any) -> None:
    """The PostgreSQL twin of ``_free_deleted_keys_sqlite``; the caller commits."""
    if _key_index_skips_deleted_postgres(conn):
        return
    # Blocks other writers and other upgraders, not readers.
    conn.execute("LOCK TABLE pdm_signatures IN SHARE ROW EXCLUSIVE MODE")
    if not _key_index_skips_deleted_postgres(conn):
        conn.execute("DROP INDEX IF EXISTS idx_pdm_user_idempotency")
        conn.execute(
            "CREATE UNIQUE INDEX idx_pdm_user_idempotency "
            'ON pdm_signatures ("user", idempotency_key) '
            "WHERE idempotency_key IS NOT NULL AND is_deleted = 0"
        )


def apply_sqlite_migrations(conn: Any) -> None:
    """Add Tier-3 / temporal columns/indexes to existing SQLite databases."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(pdm_signatures)")}
    if "is_deleted" not in cols:
        conn.execute(
            "ALTER TABLE pdm_signatures ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0"
        )
    if "idempotency_key" not in cols:
        conn.execute("ALTER TABLE pdm_signatures ADD COLUMN idempotency_key TEXT")
    if "t_event_at" not in cols:
        conn.execute("ALTER TABLE pdm_signatures ADD COLUMN t_event_at TEXT")
    if "validation_status" not in cols:
        conn.execute(
            "ALTER TABLE pdm_signatures ADD COLUMN "
            "validation_status TEXT NOT NULL DEFAULT 'UNVALIDATED'"
        )
    for name, ddl in CLAIM_COLUMNS:
        if name not in cols:
            conn.execute(f"ALTER TABLE pdm_signatures ADD COLUMN {name} {ddl}")
    if "updated_at" not in cols:
        conn.execute("ALTER TABLE pdm_signatures ADD COLUMN updated_at TEXT")
    create_sync_table(conn, user_col="user")
    create_wordings_table(conn, user_col="user")
    _create_claim_tables(conn, user_col="user")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pdm_user_active_pressure "
        "ON pdm_signatures (user, is_deleted, p_magnitude DESC, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pdm_user_id "
        "ON pdm_signatures (user, id)"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_pdm_user_idempotency "
        "ON pdm_signatures (user, idempotency_key) "
        "WHERE idempotency_key IS NOT NULL AND is_deleted = 0"
    )
    _free_deleted_keys_sqlite(conn)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pdm_user_event_at "
        "ON pdm_signatures (user, t_event_at)"
    )
    upgrading = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' "
            "AND name = 'idx_pdm_user_carried'"
        ).fetchone()
        is None
    )
    if upgrading:
        restore_silent(conn, dialect="sqlite")
    _create_tag_table(conn, dialect="sqlite")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pdm_user_carried "
        f"ON pdm_signatures (user, {CARRIED_SQL})"
    )
    _create_link_table(conn, user_col="user", real="REAL")


def apply_postgres_migrations(conn: Any) -> None:
    """Add Tier-3 / temporal columns/indexes to existing PostgreSQL databases."""
    conn.execute(
        "ALTER TABLE pdm_signatures ADD COLUMN IF NOT EXISTS is_deleted INTEGER NOT NULL DEFAULT 0"
    )
    conn.execute(
        "ALTER TABLE pdm_signatures ADD COLUMN IF NOT EXISTS idempotency_key TEXT"
    )
    conn.execute(
        "ALTER TABLE pdm_signatures ADD COLUMN IF NOT EXISTS t_event_at TEXT"
    )
    for name, ddl in CLAIM_COLUMNS:
        ddl = ddl.replace("REAL", "DOUBLE PRECISION")
        conn.execute(f"ALTER TABLE pdm_signatures ADD COLUMN IF NOT EXISTS {name} {ddl}")
    conn.execute("ALTER TABLE pdm_signatures ADD COLUMN IF NOT EXISTS updated_at TEXT")
    create_sync_table(conn, user_col='"user"')
    create_wordings_table(conn, user_col='"user"')
    _create_claim_tables(conn, user_col='"user"')
    conn.execute(
        "ALTER TABLE pdm_signatures ADD COLUMN IF NOT EXISTS "
        "validation_status TEXT NOT NULL DEFAULT 'UNVALIDATED'"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pdm_user_active_pressure "
        'ON pdm_signatures ("user", is_deleted, p_magnitude DESC, id DESC)'
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pdm_user_id "
        'ON pdm_signatures ("user", id)'
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_pdm_user_idempotency "
        'ON pdm_signatures ("user", idempotency_key) '
        "WHERE idempotency_key IS NOT NULL AND is_deleted = 0"
    )
    _free_deleted_keys_postgres(conn)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pdm_user_event_at "
        'ON pdm_signatures ("user", t_event_at)'
    )
    upgrading = (
        conn.execute(
            "SELECT 1 FROM pg_indexes WHERE indexname = 'idx_pdm_user_carried'"
        ).fetchone()
        is None
    )
    if upgrading:
        restore_silent(conn, dialect="postgres")
    _create_tag_table(conn, dialect="postgres")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pdm_user_carried "
        f'ON pdm_signatures ("user", {CARRIED_SQL})'
    )
    _create_link_table(conn, user_col='"user"', real="DOUBLE PRECISION")


# The old decay() deleted below P × V × fade × 0.80 < 30, i.e. weight < 37.5;
# weight only falls with disuse, so a deleted row at or over this was a caller's.
OLD_DECAY_REACH: float = DEFAULT_MIN_P / 0.80


def _create_link_table(conn: Any, *, user_col: str, real: str) -> None:
    """``pdm_links`` (PDM v1.9 change 7): read both ways by index."""
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS pdm_links ({user_col} TEXT NOT NULL, "
        "pressure_id TEXT NOT NULL, neighbor_id TEXT NOT NULL, kind TEXT NOT NULL, "
        f"status_at_write TEXT NOT NULL, v_at_write {real} NOT NULL, "
        "written_at TEXT NOT NULL, PRIMARY KEY (pressure_id, neighbor_id, kind))"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_pdm_links_out ON pdm_links ({user_col}, pressure_id)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_pdm_links_in ON pdm_links ({user_col}, neighbor_id)"
    )


def link_insert_row(user: str, link: LinkRow) -> tuple[Any, ...]:
    return (
        user,
        link.pressure_id,
        link.neighbor_id,
        link.kind,
        link.status_at_write,
        link.v_at_write,
        link.written_at.isoformat(),
    )


def mapping_to_link(row: Mapping[str, Any]) -> LinkRow:
    return LinkRow(
        pressure_id=row["pressure_id"],
        neighbor_id=row["neighbor_id"],
        kind=row["kind"],
        status_at_write=row["status_at_write"],
        v_at_write=float(row["v_at_write"]),
        written_at=parse_dt(row["written_at"]) or datetime.now(tz=timezone.utc),
    )


def restore_silent(conn: Any, *, dialect: str) -> tuple[int, int]:
    """
    Return to the memory the rows the old ``decay()`` deleted: ``(restored, kept)``.

    Run once, on the upgrade that adds the carried index (PDM v1.9: nothing is
    deleted). A flagged row the old pass could have deleted (weight now under
    :data:`OLD_DECAY_REACH`) comes back; under 30 it is silent. One at or over
    the reach stays deleted: only a caller could have deleted it. A row whose
    fact is already live for the same user stays deleted too.
    """
    ph, user_col = ("?", "user") if dialect == "sqlite" else ("%s", '"user"')
    flagged = conn.execute(
        "SELECT COUNT(*) AS n FROM pdm_signatures WHERE is_deleted = 1"
    ).fetchone()["n"]
    if not flagged:
        return 0, 0
    rows = conn.execute(
        "SELECT * FROM pdm_signatures s WHERE s.is_deleted = 1 AND NOT EXISTS ("
        f"SELECT 1 FROM pdm_signatures l WHERE l.{user_col} = s.{user_col} "
        "AND l.compressed_fact_hash = s.compressed_fact_hash AND l.is_deleted = 0)"
    ).fetchall()
    now = datetime.now(tz=timezone.utc)
    quiet = [r["id"] for r in rows if weight_of(mapping_to_record(r), now)[0] < OLD_DECAY_REACH]
    for i in range(0, len(quiet), 500):
        chunk = quiet[i : i + 500]
        conn.execute(
            "UPDATE pdm_signatures SET is_deleted = 0 "
            f"WHERE id IN ({', '.join([ph] * len(chunk))})",
            chunk,
        )
    kept = int(flagged) - len(quiet)
    logger.warning(
        "[PDM] upgrade: restored %d rows the old decay() could have deleted; "
        "kept %d deleted (a caller's delete, or a live copy exists)",
        len(quiet),
        kept,
    )
    return len(quiet), kept


def create_sync_table(conn: Any, *, user_col: str) -> None:
    """What the last sync with each remote left behind (:mod:`.sync_state`)."""
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS pdm_sync_state ({user_col} TEXT NOT NULL, "
        "remote TEXT NOT NULL, local_id TEXT NOT NULL, remote_id TEXT NOT NULL, "
        "local_hash TEXT NOT NULL, remote_hash TEXT NOT NULL, synced_at TEXT NOT NULL, "
        f"PRIMARY KEY ({user_col}, remote, local_id))"
    )


def create_wordings_table(conn: Any, *, user_col: str) -> None:
    """The wordings a person confirmed (:mod:`.wordings`): never backed up or synced."""
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS pdm_wordings (id TEXT PRIMARY KEY, {user_col} TEXT NOT NULL, "
        "words TEXT NOT NULL, kind TEXT NOT NULL, means TEXT NOT NULL, "
        "confirmed_by TEXT NOT NULL, confirmed_at TEXT NOT NULL, "
        f"UNIQUE ({user_col}, words, kind, means))"
    )


def _create_claim_tables(conn: Any, *, user_col: str) -> None:
    """Open claims by due, and the caller's coverage gaps (PDM v1.9 change 4)."""
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pdm_open_claims "
        f"ON pdm_signatures ({user_col}, due) WHERE direction != '' AND verdict = ''"
    )
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS pdm_coverage_gaps ({user_col} TEXT NOT NULL, "
        "source TEXT NOT NULL, gap_from TEXT NOT NULL, gap_to TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pdm_coverage_gaps "
        f"ON pdm_coverage_gaps ({user_col}, source)"
    )


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def encode_compressed_fact(text: str, *, store_raw: bool) -> tuple[str, str]:
    text_hash = hashlib.sha256(text.encode()).hexdigest()
    stored_text = text if store_raw else f"[HASH:{text_hash}]"
    return stored_text, text_hash


def is_hash_marker(text: str | None) -> bool:
    """True for what a ``store_raw=False`` store keeps in place of a text."""
    return bool(_HASH_MARKER.match(text or ""))


def hash_fact_text(text: str) -> str:
    """SHA-256 of normalized fact text (used for dedupe)."""
    return hashlib.sha256(text.encode()).hexdigest()


def text_hits_sql(words: Sequence[str], *, dialect: str) -> tuple[str, list[str]]:
    """SQL counting how many of *words* a fact's text holds, and its parameters.

    Neither store folds the case of every script, so each word is also looked
    for as it opens a sentence and in capitals.
    """
    find, ph = ("instr", "?") if dialect == "sqlite" else ("strpos", "%s")
    parts: list[str] = []
    params: list[str] = []
    for word in words:
        forms = list(dict.fromkeys((word, word.capitalize(), word.upper())))
        tests = [f"{find}(lower(compressed_fact), {ph}) > 0"]
        tests += [f"{find}(compressed_fact, {ph}) > 0"] * len(forms)
        parts.append(f"(CASE WHEN {' OR '.join(tests)} THEN 1 ELSE 0 END)")
        params += [word, *forms]
    return " + ".join(parts), params


def prepare_update_fields(fields: dict) -> dict:
    """Validate column names and serialise JSON/datetime values."""
    if not fields:
        return {}

    unknown = set(fields) - UPDATABLE_COLUMNS
    if unknown:
        raise ValueError(
            f"Refusing to update non-whitelisted column(s): {sorted(unknown)}. "
            f"Allowed: {sorted(UPDATABLE_COLUMNS)}"
        )

    prepared: dict = {}
    for col, value in fields.items():
        if col in ("intent_tags", "metadata"):
            prepared[col] = json.dumps(value)
        elif col in (
            "last_retrieved",
            "created_at",
            "t_deadline",
            "t_event_at",
            "due",
            "event_time",
            "report_time",
            "updated_at",
        ) and isinstance(value, datetime):
            prepared[col] = value.isoformat()
        else:
            prepared[col] = value
    if "updated_at" not in prepared and _EDITED_COLUMNS & prepared.keys():
        prepared["updated_at"] = datetime.now(tz=timezone.utc).isoformat()
    return prepared


def cursor_after(rec: SignatureRecord) -> str:
    """The ``list`` cursor of the page after *rec*: its place in the order, not only its id."""
    return f"{_CURSOR_PREFIX}{float(rec.p_magnitude)!r}:{rec.id}"


def cursor_place(cursor: str, find: Callable[[str], Any]) -> tuple[float, str]:
    """``(p_magnitude, id)`` that a page starts after.

    A cursor may also be the bare id of a row still stored, which *find* looks
    up. A cursor without a place is refused: ignoring it would start over.
    """
    if cursor.startswith(_CURSOR_PREFIX):
        pressure, _, memory_id = cursor[len(_CURSOR_PREFIX):].partition(":")
        try:
            if memory_id:
                return float(pressure), memory_id
        except ValueError:
            pass
        raise ValueError("Not a cursor this store wrote.")
    row = find(cursor)
    if row is None:
        raise ValueError(
            "The memory this cursor names is gone; pass next_cursor_id of the last page instead."
        )
    return float(row["p_magnitude"]), cursor


def tag_words(tags: Any) -> list[str]:
    """The words a signature is found by: its tags, stripped and lower-cased, once each."""
    return list(dict.fromkeys(w for w in (str(t).strip().lower() for t in tags or ()) if w))


def like_patterns(words: Any) -> list[str]:
    """``LIKE`` patterns for facts containing any of *words*, at most 32 of them.

    Capitalized too: SQLite ignores case for ASCII letters only.
    """
    found = []
    for word in tag_words(words)[:32]:
        safe = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        found += [f"%{safe}%", f"%{safe.capitalize()}%"]
    return list(dict.fromkeys(found))


def write_tags(conn: Any, rows: Any, *, dialect: str) -> None:
    """Rewrite the tag rows of each ``(user, pressure_id, tags)`` in *rows* (PDM v1.9 change 11)."""
    ph, user_col = ("?", "user") if dialect == "sqlite" else ("%s", '"user"')
    rows = list(rows)
    if not rows:
        return
    cur = conn.cursor()
    cur.executemany(
        f"DELETE FROM pdm_tags WHERE pressure_id = {ph}", [(pid,) for _, pid, _ in rows]
    )
    words = [(user, w, pid) for user, pid, tags in rows for w in tag_words(tags)]
    if words:
        cur.executemany(
            f"INSERT INTO pdm_tags ({user_col}, word, pressure_id) VALUES ({ph}, {ph}, {ph})",
            words,
        )


def _create_tag_table(conn: Any, *, dialect: str) -> None:
    """Create ``pdm_tags`` and, the first time, fill it from every row's ``intent_tags``."""
    if dialect == "sqlite":
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'pdm_tags'"
        ).fetchone()
        user_col = "user"
    else:
        exists = conn.execute("SELECT to_regclass('pdm_tags') AS t").fetchone()["t"]
        user_col = '"user"'
    if exists:
        return
    conn.execute(
        f"CREATE TABLE pdm_tags ({user_col} TEXT NOT NULL, word TEXT NOT NULL, "
        f"pressure_id TEXT NOT NULL, PRIMARY KEY ({user_col}, word, pressure_id))"
    )
    conn.execute("CREATE INDEX idx_pdm_tags_pressure ON pdm_tags (pressure_id)")
    rows = conn.execute(f"SELECT id, {user_col} AS u, intent_tags FROM pdm_signatures").fetchall()
    write_tags(
        conn,
        ((r["u"], r["id"], json.loads(r["intent_tags"] or "[]")) for r in rows),
        dialect=dialect,
    )


def increment_set_clause(
    deltas: Mapping[str, int], fields: dict, placeholder: str
) -> tuple[str, list[Any]]:
    """SET clause adding *deltas* to counters and assigning *fields*, with its values."""
    unknown = set(deltas) - INCREMENTABLE_COLUMNS
    if unknown:
        raise ValueError(f"Not a counter: {sorted(unknown)}")
    prepared = prepare_update_fields(fields)
    parts = [f"{col} = {col} + {placeholder}" for col in deltas]
    parts += [f"{col} = {placeholder}" for col in prepared]
    return ", ".join(parts), [int(v) for v in deltas.values()] + list(prepared.values())


def signature_insert_row(sig: SignatureRecord, *, store_raw: bool) -> tuple[Any, ...]:
    """Values tuple for INSERT into pdm_signatures (column order fixed)."""
    text = sig.compressed_fact or ""
    stored_text, text_hash = encode_compressed_fact(text, store_raw=store_raw)
    created = (sig.created_at or datetime.now(tz=timezone.utc)).isoformat()
    return (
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
        created,
        sig.validation_prediction_total,
        sig.validation_prediction_correct,
        sig.decay_rate,
        sig.t_deadline.isoformat() if sig.t_deadline else None,
        sig.t_event_at.isoformat() if sig.t_event_at else None,
        sig.urgency_rate,
        json.dumps(sig.metadata),
        1 if getattr(sig, "is_deleted", False) else 0,
        getattr(sig, "idempotency_key", None),
        sig.validation_status,
        *claim_insert_values(sig),
        sig.updated_at.isoformat() if sig.updated_at else None,
    )


def claim_insert_values(sig: SignatureRecord) -> tuple[Any, ...]:
    """The claim columns of *sig*, in :data:`CLAIM_COLUMNS` order."""

    def iso(dt: datetime | None) -> str | None:
        return dt.isoformat() if dt else None

    return (
        sig.direction,
        sig.outcome_source,
        iso(sig.due),
        sig.watch_window,
        sig.outcome,
        sig.verdict,
        iso(sig.event_time),
        iso(sig.report_time),
    )


def mapping_to_record(row: Mapping[str, Any]) -> SignatureRecord:
    """Map a DB row (sqlite3.Row or psycopg dict) to SignatureRecord."""

    def col(name: str, default: Any = None) -> Any:
        if hasattr(row, "keys") and name not in row.keys():  # noqa: SIM118
            return default
        try:
            return row[name]
        except (KeyError, IndexError, TypeError):
            return default

    return SignatureRecord(
        id=col("id"),
        user=col("user"),
        compressed_fact=col("compressed_fact", ""),
        source=col("source", "manual"),
        p_magnitude=float(col("p_magnitude", 50.0)),
        t_persistence=float(col("t_persistence", 30.0)),
        phase_privilege=float(col("phase_privilege", 1.0)),
        effective_spike=col("effective_spike"),
        intent_tags=json.loads(col("intent_tags") or "[]"),
        question_regime=col("question_regime", "neutral"),
        domain=col("domain", "insight"),
        drawer_domain=col("drawer_domain", "general"),
        retrieval_count=int(col("retrieval_count", 0)),
        last_retrieved=parse_dt(col("last_retrieved")),
        created_at=parse_dt(col("created_at")),
        validation_prediction_total=int(col("validation_prediction_total", 0)),
        validation_prediction_correct=int(col("validation_prediction_correct", 0)),
        decay_rate=float(col("decay_rate", 0.9)),
        t_deadline=parse_dt(col("t_deadline")),
        t_event_at=parse_dt(col("t_event_at")),
        urgency_rate=float(col("urgency_rate", 2.0)),
        metadata=json.loads(col("metadata") or "{}"),
        is_deleted=bool(col("is_deleted", 0)),
        idempotency_key=col("idempotency_key"),
        validation_status=col("validation_status") or "UNVALIDATED",
        direction=col("direction") or "",
        outcome_source=col("outcome_source") or "",
        due=parse_dt(col("due")),
        watch_window=col("watch_window"),
        outcome=col("outcome") or "",
        verdict=col("verdict") or "",
        event_time=parse_dt(col("event_time")),
        report_time=parse_dt(col("report_time")),
        updated_at=parse_dt(col("updated_at")),
    )
