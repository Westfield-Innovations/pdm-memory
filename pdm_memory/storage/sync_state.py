# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""What a local store remembers of each sync: ids and content hashes, never text.

A memory changed since the last sync is one whose hash is no longer the stored
one. A memory that is gone but still has its row here was deleted; without the
row it would look new to the other side.
"""

from __future__ import annotations

import builtins
from collections.abc import Sequence
from datetime import datetime, timezone

from pdm_memory.storage.base import SyncedRow

__all__ = ["SyncStateMixin"]


class SyncStateMixin:
    """``pdm_sync_state`` for the SQL drivers, which name their placeholder and user column."""

    _SYNC_PLACEHOLDER = "?"
    _SYNC_USER_COLUMN = "user"

    def sync_state(self, user: str, remote: str) -> builtins.list[SyncedRow]:
        ph, owner = self._SYNC_PLACEHOLDER, self._SYNC_USER_COLUMN
        rows = self._conn().execute(  # type: ignore[attr-defined]
            "SELECT local_id, remote_id, local_hash, remote_hash FROM pdm_sync_state "
            f"WHERE {owner} = {ph} AND remote = {ph}",
            (user, remote),
        )
        return [
            SyncedRow(r["local_id"], r["remote_id"], r["local_hash"], r["remote_hash"])
            for r in rows.fetchall()
        ]

    def save_sync_state(self, user: str, remote: str, rows: Sequence[SyncedRow]) -> None:
        if not rows:
            return
        ph, owner = self._SYNC_PLACEHOLDER, self._SYNC_USER_COLUMN
        now = datetime.now(tz=timezone.utc).isoformat()
        conn = self._conn()  # type: ignore[attr-defined]
        conn.cursor().executemany(
            f"INSERT INTO pdm_sync_state ({owner}, remote, local_id, remote_id, local_hash, "
            f"remote_hash, synced_at) VALUES ({', '.join([ph] * 7)}) "
            f"ON CONFLICT ({owner}, remote, local_id) DO UPDATE SET "
            "remote_id = excluded.remote_id, local_hash = excluded.local_hash, "
            "remote_hash = excluded.remote_hash, synced_at = excluded.synced_at",
            [
                (user, remote, r.local_id, r.remote_id, r.local_hash, r.remote_hash, now)
                for r in rows
            ],
        )
        self._commit_if_idle(conn)  # type: ignore[attr-defined]

    def drop_sync_state(self, user: str, remote: str, local_ids: Sequence[str]) -> None:
        if not local_ids:
            return
        ph, owner = self._SYNC_PLACEHOLDER, self._SYNC_USER_COLUMN
        conn = self._conn()  # type: ignore[attr-defined]
        conn.cursor().executemany(
            f"DELETE FROM pdm_sync_state WHERE {owner} = {ph} AND remote = {ph} "
            f"AND local_id = {ph}",
            [(user, remote, local_id) for local_id in local_ids],
        )
        self._commit_if_idle(conn)  # type: ignore[attr-defined]
