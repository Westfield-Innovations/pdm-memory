# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""The wordings a person confirmed, kept beside the memories they were confirmed on.

A wording is words, the kind of question asked, and what the words mean. It holds
no question, no record id and no value. It is not part of a backup, a sync or an
export.
"""

from __future__ import annotations

import builtins
from datetime import datetime

from pdm_memory.storage.base import StoredWording

__all__ = ["WordingsMixin"]

_COLUMNS = "id, words, kind, means, confirmed_by, confirmed_at"


def _from_row(row: object) -> StoredWording:
    return StoredWording(
        id=row["id"],  # type: ignore[index]
        words=tuple(row["words"].split()),  # type: ignore[index]
        kind=row["kind"],  # type: ignore[index]
        means=tuple(row["means"].split()),  # type: ignore[index]
        confirmed_by=row["confirmed_by"],  # type: ignore[index]
        confirmed_at=datetime.fromisoformat(row["confirmed_at"]),  # type: ignore[index]
    )


class WordingsMixin:
    """``pdm_wordings`` for the SQL drivers, which name their placeholder and user column."""

    def wordings(self, user: str) -> builtins.list[StoredWording]:
        ph, owner = self._SYNC_PLACEHOLDER, self._SYNC_USER_COLUMN  # type: ignore[attr-defined]
        rows = self._conn().execute(  # type: ignore[attr-defined]
            f"SELECT {_COLUMNS} FROM pdm_wordings WHERE {owner} = {ph} "
            "ORDER BY confirmed_at, id",
            (user,),
        )
        return [_from_row(row) for row in rows.fetchall()]

    def save_wording(self, user: str, wording: StoredWording) -> StoredWording:
        ph, owner = self._SYNC_PLACEHOLDER, self._SYNC_USER_COLUMN  # type: ignore[attr-defined]
        words = " ".join(sorted(wording.words))
        means = " ".join(sorted(wording.means))
        conn = self._conn()  # type: ignore[attr-defined]
        conn.execute(
            f"INSERT INTO pdm_wordings (id, {owner}, words, kind, means, confirmed_by, "
            f"confirmed_at) VALUES ({', '.join([ph] * 7)}) "
            f"ON CONFLICT ({owner}, words, kind, means) DO NOTHING",
            (
                wording.id,
                user,
                words,
                wording.kind,
                means,
                wording.confirmed_by,
                wording.confirmed_at.isoformat(),
            ),
        )
        self._commit_if_idle(conn)  # type: ignore[attr-defined]
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM pdm_wordings WHERE {owner} = {ph} AND words = {ph} "
            f"AND kind = {ph} AND means = {ph}",
            (user, words, wording.kind, means),
        ).fetchone()
        return _from_row(row)

    def delete_wording(self, user: str, wording_id: str) -> bool:
        ph, owner = self._SYNC_PLACEHOLDER, self._SYNC_USER_COLUMN  # type: ignore[attr-defined]
        conn = self._conn()  # type: ignore[attr-defined]
        cursor = conn.execute(
            f"DELETE FROM pdm_wordings WHERE {owner} = {ph} AND id = {ph}",
            (user, wording_id),
        )
        removed = bool(cursor.rowcount)
        self._commit_if_idle(conn)  # type: ignore[attr-defined]
        return removed
