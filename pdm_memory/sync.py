# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
Memory Sync Utility

mem.sync() copies signatures between a local SQLite store and the AZUS cloud.

Direction options:
  "push"          — local → cloud
  "pull"          — cloud → local
  "bidirectional" — both directions

What moves: new memories, edits (text, tags, pressure, dates, metadata) and
deletions. Between two stores of your own a changed drawer and the verdict of a
claim move too. The cloud takes neither: its API moves no memory to another
drawer, and it grades claims itself.

The local store keeps the content hash each side had after the last sync, so a
side whose hash changed is the side that was edited.

When both sides changed, the later change wins. A side with a known change time
beats one without: the cloud reports the time of a deletion and of an edit made
through this SDK, but not of an edit made elsewhere. With no time on either side
a deletion wins, then the higher p_magnitude, then the side being copied from
(local for "bidirectional").

Usage:
    mem.sync(direction="push")
    mem.sync(direction="pull")

Or standalone:
    from pdm_memory.sync import MemorySync
    syncer = MemorySync(local=sqlite_driver, cloud=cloud_driver)
    report = syncer.sync(direction="bidirectional")
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from pdm_memory.claims import counts_for
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.storage.base import BaseStorage, SyncedRow
from pdm_memory.storage.errors import CloudStorageError
from pdm_memory.storage.schema import hash_fact_text, is_hash_marker

logger = logging.getLogger(__name__)

_PAGE = 500
_GONE = ""  # the hash of a memory that is deleted, or not there
_PUSH, _PULL = "push", "pull"


@dataclass
class SyncReport:
    direction: str
    pushed: int = 0
    pulled: int = 0
    deleted: int = 0
    conflicts_resolved: int = 0
    errors: int = 0

    def __str__(self) -> str:
        return (
            f"SyncReport(direction={self.direction}, "
            f"pushed={self.pushed}, pulled={self.pulled}, deleted={self.deleted}, "
            f"conflicts={self.conflicts_resolved}, errors={self.errors})"
        )


@dataclass
class _Pair:
    """One memory on both sides, and how the last sync left it."""

    local: SignatureRecord | None
    remote: SignatureRecord | None
    base: SyncedRow | None = None


class MemorySync:
    """
    Sync between a local BaseStorage and a CloudDriver (or any other store).

    ``pushed`` and ``pulled`` count new and edited memories, ``deleted`` the
    deletions carried either way, ``conflicts_resolved`` those of all of them
    where both sides had changed.
    """

    def __init__(self, local: BaseStorage, cloud: BaseStorage) -> None:
        """
        Args:
            local: Local storage backend (SQLite, PostgreSQL, …).
            cloud: CloudDriver instance.
        """
        self._local = local
        self._cloud = cloud

    def sync(
        self,
        user: str = "default",
        direction: str = "bidirectional",
        batch_size: int = 50,
    ) -> SyncReport:
        """
        Sync memories between local and cloud storage.

        Args:
            user:       User whose memories to sync.
            direction:  "push" | "pull" | "bidirectional"
            batch_size: New records per batch (avoids large payloads).

        Returns:
            SyncReport with counts.
        """
        if direction not in (_PUSH, _PULL, "bidirectional"):
            raise ValueError(f"direction is push, pull or bidirectional, not {direction!r}")
        report = SyncReport(direction=direction)
        try:
            # Both sides are read whole before the first write: a side that
            # cannot be read must not look like a side where all was deleted.
            local = _read_all(self._local, user)
            remote = _read_all(self._cloud, user)
            base = self._state(user)
            pairs, copies = _match(local, remote, base)
            self._confirm_gone(pairs, user)
        except Exception as e:
            logger.error("[PDM-Sync] %s failed before any write: %s", direction, e)
            report.errors += 1
            return report

        _Run(self._local, self._cloud, user, max(1, batch_size), report).apply(
            pairs, copies, keep_state=base is not None
        )
        logger.info("[PDM-Sync] %s", report)
        return report

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _state(self, user: str) -> list[SyncedRow] | None:
        try:
            return self._local.sync_state(user, self._cloud.sync_key)
        except NotImplementedError:
            return None  # such a store syncs edits by time and pressure alone

    def _confirm_gone(self, pairs: list[_Pair], user: str) -> None:
        """Drop the pairs whose cloud row the listing missed but which is still there."""
        missing = [p.base.remote_id for p in pairs if p.base and p.remote is None and p.local]
        if missing:
            there = self._cloud.get_many(missing, user=user)
            pairs[:] = [p for p in pairs if not (p.base and p.remote is None
                                                 and p.base.remote_id in there)]


class _Run:
    """The writes of one sync."""

    def __init__(
        self,
        local: BaseStorage,
        cloud: BaseStorage,
        user: str,
        batch_size: int,
        report: SyncReport,
    ) -> None:
        self._local = local
        self._cloud = cloud
        self._user = user
        self._batch_size = batch_size
        self._report = report
        self._whole = local.takes_drawer_and_verdict and cloud.takes_drawer_and_verdict
        # What to remember of each memory, and which way it was just written.
        self._done: list[tuple[SyncedRow, str | None]] = []
        self._forget: list[str] = []

    def apply(
        self,
        pairs: Sequence[_Pair],
        copies: dict[str, list[SignatureRecord]],
        *,
        keep_state: bool,
    ) -> None:
        allowed = {_PUSH, _PULL} if self._report.direction == "bidirectional" else {
            self._report.direction
        }
        new_local: list[SignatureRecord] = []
        new_remote: list[SignatureRecord] = []
        for pair in pairs:
            graded = self._move_verdict(pair, allowed) if self._whole else None
            action, conflict = _decide(
                pair, prefer=min(allowed, key=lambda d: d != _PUSH), drawer=self._whole
            )
            if graded and action not in allowed:
                self._count(graded)
            if action is None:
                self._settle(pair)
                continue
            if action not in allowed:
                continue
            source, target = (
                (pair.local, pair.remote) if action == _PUSH else (pair.remote, pair.local)
            )
            self._report.conflicts_resolved += conflict
            if source is not None and not source.is_deleted and target is None:
                (new_remote if action == _PUSH else new_local).append(source)
                if action == _PULL and pair.base and pair.base.local_id != source.id:
                    self._forget.append(pair.base.local_id)
                continue
            store = self._cloud if action == _PUSH else self._local
            try:
                self._change(store, source, target)
                if action == _PUSH and pair.local is not None:
                    for copy in copies.get(pair.local.id, ()):
                        store.delete(copy.id, user=self._user)
            except Exception as e:
                self._failed(action, pair, e)
                continue
            self._settle(pair, wrote=action)

        # A key can be held once, and a deleted row still holds its own.
        keys = {p.local.idempotency_key for p in pairs if p.local}
        self._add(new_remote, self._cloud, _PUSH)
        self._add(
            [
                replace(
                    rec,
                    user=self._user,
                    origin_id="",
                    idempotency_key=None if rec.idempotency_key in keys else rec.idempotency_key,
                )
                for rec in new_local
            ],
            self._local,
            _PULL,
        )
        if keep_state:
            self._save_state()

    def _mark(self, rec: SignatureRecord | None) -> str:
        return _fingerprint(rec, self._whole)

    def _move_verdict(self, pair: _Pair, allowed: set[str]) -> str | None:
        """
        Give a claim the verdict the other side has; which way it went, or None.

        A verdict is no edit: it moves apart from the text, so that settling a
        claim here does not undo a change of its text there.
        """
        here, there = pair.local, pair.remote
        if here is None or there is None or here.is_deleted or there.is_deleted:
            return None
        if not here.direction or (here.direction, _utc(here.due)) != (
            there.direction, _utc(there.due)
        ):
            return None
        if (here.verdict, here.outcome) == (there.verdict, there.outcome):
            return None
        action = _PUSH if _verdict_rank(here) >= _verdict_rank(there) else _PULL
        if action not in allowed:
            return None
        store, source, target = (
            (self._cloud, here, there) if action == _PUSH else (self._local, there, here)
        )
        old_correct, old_total = counts_for(target.direction, target.verdict)
        new_correct, new_total = counts_for(source.direction, source.verdict)
        deltas = {
            "validation_prediction_correct": new_correct - old_correct,
            "validation_prediction_total": new_total - old_total,
        }
        fields = {
            name: getattr(source, name)
            for name in ("verdict", "outcome", "event_time", "report_time", "validation_status")
        }
        try:
            # Not written when the claim was graded meanwhile: the next sync compares again.
            if not store.increment(
                target.id, self._user, deltas, expect_verdict=target.verdict, **fields
            ):
                return None
        except Exception as e:
            self._failed(action, pair, e)
            return None
        # An edit of the same memory is written after this, from these records.
        for name, value in fields.items():
            setattr(target, name, value)
        for name, delta in deltas.items():
            setattr(target, name, getattr(target, name) + delta)
        return action

    def _change(
        self,
        store: BaseStorage,
        source: SignatureRecord | None,
        target: SignatureRecord | None,
    ) -> None:
        if target is None:
            return
        if source is None or source.is_deleted:
            store.delete(target.id, user=self._user)
            self._report.deleted += 1
            return
        # The verdict counts of the side that has seen more of them.
        graded = max(source, target, key=lambda r: r.validation_prediction_total)
        store.overwrite(
            target.id,
            replace(
                source,
                origin_id=target.origin_id or source.origin_id,
                idempotency_key=target.idempotency_key,
                drawer_domain=source.drawer_domain if self._whole else target.drawer_domain,
                metadata={**(target.metadata or {}), **(source.metadata or {})},
                validation_prediction_total=graded.validation_prediction_total,
                validation_prediction_correct=graded.validation_prediction_correct,
            ),
            user=self._user,
        )
        self._count(_PUSH if store is self._cloud else _PULL)

    def _add(self, records: list[SignatureRecord], store: BaseStorage, action: str) -> None:
        for start in range(0, len(records), self._batch_size):
            batch = records[start : start + self._batch_size]
            try:
                results = [(r.id, r.error) for r in store.save_batch(batch)]
            except CloudStorageError as e:
                # The cloud may have kept part of it: the next sync finds those
                # rows by their origin id, while a retry here would copy them.
                logger.warning("[PDM-Sync] %s error for %d memories: %s", action, len(batch), e)
                self._report.errors += len(batch)
                continue
            except Exception as e:
                logger.debug("[PDM-Sync] batch refused, saving one by one: %s", e)
                results = [_save_one(store, rec) for rec in batch]
            for rec, (new_id, error) in zip(batch, results):
                if error or not new_id:
                    logger.warning("[PDM-Sync] %s error for %s: %s", action, rec.id, error)
                    self._report.errors += 1
                    continue
                self._count(action)
                mark = self._mark(rec)
                ids = (rec.id, new_id) if action == _PUSH else (new_id, rec.id)
                self._done.append((SyncedRow(*ids, mark, mark), action))

    def _count(self, action: str) -> None:
        if action == _PUSH:
            self._report.pushed += 1
        else:
            self._report.pulled += 1

    def _failed(self, action: str, pair: _Pair, error: Exception) -> None:
        rec = pair.local or pair.remote
        logger.warning("[PDM-Sync] %s error for %s: %s", action, rec.id if rec else "?", error)
        self._report.errors += 1

    def _settle(self, pair: _Pair, wrote: str | None = None) -> None:
        """Note that both sides of *pair* now agree."""
        if pair.local is None or pair.remote is None:
            # One side has no row left, so there is nothing to compare again.
            if pair.base:
                self._forget.append(pair.base.local_id)
            return
        left, right = self._mark(pair.local), self._mark(pair.remote)
        if wrote == _PUSH:
            right = left
        elif wrote == _PULL:
            left = right
        row = SyncedRow(pair.local.id, pair.remote.id, left, right)
        if row != pair.base:
            self._done.append((row, wrote))

    def _save_state(self) -> None:
        """
        Store what each side holds now.

        The side just written is read back, as a store may keep a value its own
        way. The other is not: an edit made there meanwhile must still be seen.
        """
        try:
            wrote = {_PUSH: [], _PULL: []}  # type: dict[str, list[str]]
            for row, action in self._done:
                if action and row.local_hash != _GONE:
                    wrote[action].append(row.remote_id if action == _PUSH else row.local_id)
            pushed = self._cloud.get_many(wrote[_PUSH], user=self._user) if wrote[_PUSH] else {}
            pulled = self._local.get_many(wrote[_PULL], user=self._user) if wrote[_PULL] else {}
            rows = []
            for row, action in self._done:
                if action == _PUSH and row.remote_id in pushed:
                    row = replace(row, remote_hash=self._mark(pushed[row.remote_id]))
                elif action == _PULL and row.local_id in pulled:
                    row = replace(row, local_hash=self._mark(pulled[row.local_id]))
                rows.append(row)
            key = self._cloud.sync_key
            self._local.save_sync_state(self._user, key, rows)
            self._local.drop_sync_state(self._user, key, self._forget)
        except Exception as e:
            logger.warning("[PDM-Sync] the state of this sync was not kept: %s", e)
            self._report.errors += 1


def _read_all(store: BaseStorage, user: str) -> list[SignatureRecord]:
    """Every row of *user*, deleted ones included, however many there are."""
    found: dict[str, SignatureRecord] = {}
    cursor: str | None = None
    while True:
        page = store.list(user=user, limit=_PAGE, cursor_id=cursor, include_deleted=True)
        new = [rec for rec in page if rec.id not in found]
        found.update((rec.id, rec) for rec in new)
        if len(page) < _PAGE or not new:
            return list(found.values())
        cursor = store.cursor_after(page[-1])


def _match(
    local: list[SignatureRecord],
    remote: list[SignatureRecord],
    base: list[SyncedRow] | None,
) -> tuple[list[_Pair], dict[str, list[SignatureRecord]]]:
    """
    Pair the rows of both sides, and list the spare cloud copies by local id.

    The cloud gives a memory an id of its own, so after the ids the last sync
    noted, and equal ids, a row is known by the origin id it was pushed with,
    then by its idempotency key. Syncs before this one could push the same
    memory many times over; those spare copies are not pulled back.
    """
    left = {rec.id: rec for rec in local}
    right = {rec.id: rec for rec in remote}
    pairs = [
        _Pair(left.pop(row.local_id, None), right.pop(row.remote_id, None), row)
        for row in base or ()
    ]
    paired = {p.local.id for p in pairs if p.local}
    for memory_id in [i for i in left if i in right]:
        pairs.append(_Pair(left.pop(memory_id), right.pop(memory_id)))
        paired.add(memory_id)

    keys: tuple[Callable[[SignatureRecord], str], Callable[[SignatureRecord], str]]
    for keys in (
        (lambda rec: rec.id, lambda rec: rec.origin_id),
        (lambda rec: rec.idempotency_key or "", lambda rec: rec.idempotency_key or ""),
    ):
        wanted = {key: rec for rec in left.values() if (key := keys[0](rec))}
        # A live copy first, so a deleted one does not delete the memory.
        for rec in sorted(right.values(), key=lambda r: r.is_deleted):
            mine = wanted.pop(keys[1](rec), None)
            if mine is not None:
                pairs.append(_Pair(left.pop(mine.id), right.pop(rec.id)))
                paired.add(mine.id)

    copies: dict[str, list[SignatureRecord]] = {}
    for rec in list(right.values()):
        if rec.origin_id in paired:
            del right[rec.id]
            if not rec.is_deleted:
                copies.setdefault(rec.origin_id, []).append(rec)

    pairs += [_Pair(rec, None) for rec in left.values()]
    pairs += [_Pair(None, rec) for rec in right.values()]
    return pairs, copies


def _verdict_rank(rec: SignatureRecord) -> tuple[bool, bool, datetime]:
    """An observed outcome beats a claim settled unseen, that beats an open one, then the later."""
    return (
        bool(rec.outcome),
        bool(rec.verdict),
        _utc(rec.report_time) or datetime.min.replace(tzinfo=timezone.utc),
    )


def _decide(pair: _Pair, *, prefer: str, drawer: bool) -> tuple[str | None, bool]:
    """Which way *pair* must be copied (None: no way), and whether both sides changed."""
    left, right = _fingerprint(pair.local, drawer), _fingerprint(pair.remote, drawer)
    if left == right:
        return None, False
    if pair.base:
        left_changed = left != pair.base.local_hash
        right_changed = right != pair.base.remote_hash
        if left_changed != right_changed:
            return (_PUSH if left_changed else _PULL), False
        if not left_changed:
            return None, False
    elif pair.local is None:
        return _PULL, False
    elif pair.remote is None:
        return _PUSH, False

    changed_left, changed_right = _changed_at(pair.local), _changed_at(pair.remote)
    if changed_left != changed_right:
        if changed_left and changed_right:
            return (_PUSH if changed_left > changed_right else _PULL), True
        return (_PUSH if changed_left else _PULL), True
    if _GONE in (left, right):
        return (_PUSH if left == _GONE else _PULL), True
    p_left = pair.local.p_magnitude if pair.local else 0.0
    p_right = pair.remote.p_magnitude if pair.remote else 0.0
    if p_left != p_right:
        return (_PUSH if p_left > p_right else _PULL), True
    return prefer, True


def _changed_at(rec: SignatureRecord | None) -> datetime | None:
    return _utc(rec.updated_at) if rec else None


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _fingerprint(rec: SignatureRecord | None, drawer: bool) -> str:
    """A hash of what a sync carries, the same whichever store the memory is read from."""
    if rec is None or rec.is_deleted:
        return _GONE
    text = (rec.compressed_fact or "").strip()
    content: list[Any] = [
        # A store that keeps only hashes holds this very hash in its marker.
        text[len("[HASH:") : -1] if is_hash_marker(text) else hash_fact_text(text),
        sorted({str(tag).strip() for tag in rec.intent_tags or ()}),
        [round(float(n), 6) for n in (rec.p_magnitude, rec.t_persistence, rec.phase_privilege)],
        round(max(1.0, min(10.0, float(rec.urgency_rate))), 6),  # the range the cloud keeps
        [t.isoformat() if t else None for t in (_utc(rec.t_deadline), _utc(rec.t_event_at))],
        # Keys with an underscore are the transport's own.
        {k: v for k, v in (rec.metadata or {}).items() if not str(k).startswith("_")},
    ]
    if drawer:
        content.append(rec.drawer_domain)
    raw = json.dumps(content, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _save_one(store: BaseStorage, rec: SignatureRecord) -> tuple[str | None, str | None]:
    try:
        return store.save(rec), None
    except Exception as e:
        return None, str(e)
