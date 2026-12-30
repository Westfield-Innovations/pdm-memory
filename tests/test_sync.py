"""sync carries edits and deletions both ways, whatever the size of the store."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from pdm_memory import Claim, Memory
from pdm_memory.auth.jwt_handler import JWTAuth
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.storage.cloud_driver import _API_PATCHABLE_FIELDS, CloudDriver
from pdm_memory.storage.errors import CloudNotFoundError, CloudStorageError
from pdm_memory.storage.sqlite_driver import SQLiteDriver
from pdm_memory.sync import MemorySync

USER = "u"
TAGS = ["meeting", "team", "plan"]


class _Response:
    status_code = 200
    content = b"{}"

    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakeCompanion(CloudDriver):
    """The real driver over a server that, like Companion, gives every row its own id."""

    def __init__(self):
        super().__init__(auth=JWTAuth(token="t"), base_url="https://cloud.test", user=USER)
        self.rows: dict[str, dict] = {}
        self.fail = False

    def _ingest(self, item):
        assert len(item["intent_tags"]) >= 3 and item["p_magnitude"] >= 50
        row_id = str(uuid.uuid4())
        kept = ("compressed_fact", "source", "p_magnitude", "t_persistence", "phase_privilege",
                "intent_tags", "urgency_rate", "t_deadline", "metadata", "drawer_domain",
                "idempotency_key")
        self.rows[row_id] = {
            "id": row_id, "user": USER, "is_deleted": False, "deleted_at": None,
            "created_at": datetime.now(tz=timezone.utc).isoformat(),
            **{k: item.get(k) for k in kept},
        }
        return row_id

    def _post(self, path, payload, *, timeout=None):
        if self.fail:
            raise CloudStorageError("down", status_code=503)
        if path.endswith("/ingest"):
            return _Response({"id": self._ingest(payload)})
        if path.endswith("/ingest/batch"):
            return _Response({"results": [
                {"index": i, "id": self._ingest(item)} for i, item in enumerate(payload["items"])
            ]})
        if path.endswith("/batch-update"):
            for item in payload["updates"]:
                self._patch(f"/{item['id']}", {k: v for k, v in item.items() if k != "id"})
            return _Response({"results": [
                {"index": i, "id": item["id"]} for i, item in enumerate(payload["updates"])
            ]})
        assert path.endswith("/batch-get")
        return _Response({"signatures": [self.rows[i] for i in payload["ids"] if i in self.rows]})

    def _get(self, path, params=None):
        if self.fail:
            raise CloudStorageError("down", status_code=503)
        if path.startswith("/api/v1/pdm/signatures/by-idempotency-key"):
            raise CloudNotFoundError("none", status_code=404)
        if path.startswith("/api/v1/pdm/signatures/"):
            row = self.rows.get(path.rsplit("/", 1)[1])
            if row is None:
                raise CloudNotFoundError("gone", status_code=404)
            return _Response(row)
        assert path == "/api/v1/pdm/signatures"
        rows = sorted(self.rows.values(), key=lambda r: (r["p_magnitude"], r["id"]), reverse=True)
        if params.get("cursor_id"):
            at = [r["id"] for r in rows].index(params["cursor_id"])
            rows = rows[at + 1 :]
        if params.get("include_deleted") != "true":
            rows = [r for r in rows if not r["is_deleted"]]
        return _Response({"signatures": rows[: params["limit"]]})

    def _patch(self, path, payload):
        assert set(payload) <= _API_PATCHABLE_FIELDS
        row = self.rows.get(path.rsplit("/", 1)[1])
        if row is None:
            raise CloudNotFoundError("gone", status_code=404)
        # The real server does not return t_event_at.
        row.update({k: v for k, v in payload.items() if k != "t_event_at"})
        row["is_deleted"] = bool(row["is_deleted"])
        now = datetime.now(tz=timezone.utc).isoformat()
        row["deleted_at"] = (row["deleted_at"] or now) if row["is_deleted"] else None
        return _Response(row)


@pytest.fixture(params=["store", "cloud"])
def far(request, tmp_path):
    side = SQLiteDriver(str(tmp_path / "far.db")) if request.param == "store" else FakeCompanion()
    yield side
    side.close()


@pytest.fixture
def mem(tmp_path):
    with Memory(store=str(tmp_path / "near.db"), user=USER) as m:
        yield m


def _sync(mem, far, direction="bidirectional"):
    return MemorySync(local=mem._storage, cloud=far).sync(user=USER, direction=direction)


def _counts(report):
    return (report.pushed, report.pulled, report.deleted, report.errors)


def _texts(side):
    return sorted(r.compressed_fact for r in side.list(user=USER, limit=100))


def _only(side):
    (rec,) = side.list(user=USER, limit=100)
    return rec


def test_an_edit_reaches_the_other_side_once(mem, far):
    when = datetime(2027, 3, 4, tzinfo=timezone.utc)
    mid = mem.save("Meeting on Monday", tags=TAGS)
    assert _counts(_sync(mem, far)) == (1, 0, 0, 0)
    assert _counts(_sync(mem, far)) == (0, 0, 0, 0)

    mem.update(mid, text="Meeting on Thursday", deadline=when, metadata={"room": "4"})
    report = _sync(mem, far)
    assert _counts(report) == (1, 0, 0, 0) and report.conflicts_resolved == 0
    there = _only(far)
    assert there.compressed_fact == "Meeting on Thursday"
    assert (there.t_deadline, there.t_event_at, there.metadata["room"]) == (when, when, "4")
    assert _counts(_sync(mem, far)) == (0, 0, 0, 0)


def test_an_edit_made_there_comes_back(mem, far):
    mid = mem.save("Meeting on Monday", tags=TAGS)
    _sync(mem, far)
    far.update(_only(far).id, user=USER, compressed_fact="Meeting on Friday")
    assert _counts(_sync(mem, far, "push")) == (0, 0, 0, 0)
    assert _counts(_sync(mem, far, "pull")) == (0, 1, 0, 0)
    assert mem.get(mid).text == "Meeting on Friday"
    # The stored hash moved with the text, so saving it again finds it.
    assert mem.save("Meeting on Friday", tags=TAGS) == mid
    assert _counts(_sync(mem, far)) == (0, 0, 0, 0)


def test_a_deletion_here_deletes_there(mem, far):
    mid = mem.save("Meeting on Monday", tags=TAGS)
    _sync(mem, far)
    mem.delete(mid)
    assert _counts(_sync(mem, far, "push")) == (0, 0, 1, 0)
    assert _texts(far) == []
    assert _counts(_sync(mem, far)) == (0, 0, 0, 0)
    assert mem.count() == 0


@pytest.mark.parametrize("erase", [False, True])
def test_a_deletion_there_deletes_here_and_is_not_undone(mem, far, erase):
    mem.save("Meeting on Monday", tags=TAGS)
    mem.save("Call the bank", tags=TAGS)
    _sync(mem, far)
    gone = next(r for r in far.list(user=USER) if r.compressed_fact == "Meeting on Monday")
    if not erase:
        far.delete(gone.id, user=USER)
    elif isinstance(far, FakeCompanion):
        del far.rows[gone.id]
    else:
        far.hard_delete(gone.id, user=USER)
    # push neither fails on the taken id nor saves the memory again
    assert _counts(_sync(mem, far, "push")) == (0, 0, 0, 0)
    assert _texts(far) == ["Call the bank"]
    assert _counts(_sync(mem, far)) == (0, 0, 1, 0)
    assert _texts(mem._storage) == ["Call the bank"]
    assert _counts(_sync(mem, far)) == (0, 0, 0, 0)


def test_a_row_erased_here_is_deleted_there(mem, far):
    mid = mem.save("Meeting on Monday", tags=TAGS)
    _sync(mem, far)
    mem._storage.hard_delete(mid, user=USER)
    assert _counts(_sync(mem, far)) == (0, 0, 1, 0)
    assert _texts(far) == [] and mem.count() == 0


def test_the_later_edit_wins_a_conflict(mem, tmp_path):
    far = SQLiteDriver(str(tmp_path / "far.db"))
    mid = mem.save("Meeting on Monday", tags=TAGS)
    _sync(mem, far)
    mem.update(mid, text="Meeting on Tuesday")
    far.update(mid, user=USER, compressed_fact="Meeting on Friday")
    report = _sync(mem, far)
    assert (report.pulled, report.conflicts_resolved) == (1, 1)
    assert _texts(mem._storage) == _texts(far) == ["Meeting on Friday"]

    far.delete(mid, user=USER)
    mem.update(mid, text="Meeting on Sunday")
    assert _sync(mem, far).pushed == 1
    assert _texts(mem._storage) == _texts(far) == ["Meeting on Sunday"]
    far.close()


def test_stores_synced_before_this_version_are_matched(mem, far):
    """No sync state yet, one edit since: it goes out, and nothing is copied again."""
    mid = mem.save("Meeting on Monday", tags=TAGS)
    _sync(mem, far)
    mem._storage._conn().execute("DELETE FROM pdm_sync_state")
    mem.update(mid, text="Meeting on Thursday")
    assert _counts(_sync(mem, far)) == (1, 0, 0, 0)
    assert _texts(far) == ["Meeting on Thursday"] and mem.count() == 1


def test_copies_an_older_sync_left_in_the_cloud(mem):
    far = FakeCompanion()
    mid = mem.save("Meeting on Monday", tags=TAGS)
    for _ in range(3):  # each push used to save the memory again
        far.save(mem._storage.get(mid, user=USER))
    assert _counts(_sync(mem, far)) == (0, 0, 0, 0)
    assert mem.count() == 1
    mem.update(mid, text="Meeting on Thursday")
    _sync(mem, far)
    assert _texts(far) == ["Meeting on Thursday"]


def test_a_cloud_that_cannot_be_read_changes_nothing(mem):
    far = FakeCompanion()
    mem.save("Meeting on Monday", tags=TAGS)
    _sync(mem, far)
    far.fail = True
    assert _counts(_sync(mem, far)) == (0, 0, 0, 1)
    assert mem.count() == 1


def test_a_second_machine(mem, tmp_path):
    far = FakeCompanion()
    mem.save("Meeting on Monday", tags=TAGS, idempotency_key="k")
    _sync(mem, far)
    with Memory(store=str(tmp_path / "second.db"), user=USER) as other:
        assert _sync(other, far).pulled == 1
        other.update(_only(other._storage).id, text="Meeting on Thursday")
        assert _sync(other, far).pushed == 1
        assert _counts(_sync(mem, far)) == (0, 1, 0, 0)
        assert _texts(mem._storage) == ["Meeting on Thursday"]
        assert mem.count() == 1 and len(far.rows) == 1
        assert _counts(_sync(other, far)) == (0, 0, 0, 0)


def test_a_store_without_texts_neither_leaks_nor_erases_one(tmp_path, far):
    with Memory(store=str(tmp_path / "hashed.db"), user=USER, store_raw=False) as hashed:
        far.save(SignatureRecord(user=USER, compressed_fact="Meeting on Monday", intent_tags=TAGS))
        assert _sync(hashed, far).pulled == 1
        far.update(_only(far).id, user=USER, compressed_fact="Meeting on Friday")
        assert _sync(hashed, far).pulled == 1
        assert _only(hashed._storage).compressed_fact.startswith("[HASH:")
        hashed.update(_only(hashed._storage).id, metadata={"room": "4"})
        assert _sync(hashed, far).pushed == 1
        assert _only(far).compressed_fact == "Meeting on Friday"
        assert _counts(_sync(hashed, far)) == (0, 0, 0, 0)


@pytest.mark.parametrize("direction", ["push", "pull"])
def test_ten_thousand_and_one(tmp_path, direction):
    near, far = (SQLiteDriver(str(tmp_path / f"{n}.db")) for n in ("near", "far"))
    source, target = (near, far) if direction == "push" else (far, near)
    source.save_batch([
        SignatureRecord(id=f"m{i:05}", user=USER, compressed_fact=f"Fact {i}", intent_tags=TAGS)
        for i in range(10_001)
    ])
    syncer = MemorySync(local=near, cloud=far)
    report = syncer.sync(user=USER, direction=direction)
    assert report.pushed + report.pulled == 10_001 and report.errors == 0
    assert target.count(USER) == 10_001
    source.delete("m00000", user=USER)  # the last row of the listing
    assert syncer.sync(user=USER, direction=direction).deleted == 1
    near.close()
    far.close()


def test_use_is_not_an_edit(mem):
    mid = mem.save("Meeting on Monday", tags=TAGS)
    mem.touch([mid])
    mem.reinforce(mid)
    assert mem._storage.get(mid, user=USER).updated_at is None
    mem.update(mid, text="Meeting on Thursday")
    stamped = mem._storage.get(mid, user=USER).updated_at
    assert datetime.now(tz=timezone.utc) - stamped < timedelta(minutes=1)


def test_an_older_database_gains_the_column_and_table(tmp_path):
    path = str(tmp_path / "old.db")
    SQLiteDriver(path).close()
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE pdm_signatures DROP COLUMN updated_at")
    conn.execute("DROP TABLE pdm_sync_state")
    conn.commit()
    conn.close()
    driver = SQLiteDriver(path)
    driver.save(SignatureRecord(id="a", user=USER, compressed_fact="x"))
    assert driver.get("a", user=USER).updated_at is None
    assert driver.sync_state(USER, "r") == []
    driver.close()


def test_an_unknown_direction_is_refused(mem, far):
    with pytest.raises(ValueError, match="direction"):
        _sync(mem, far, "sideways")


def test_a_changed_drawer_moves_between_own_stores(mem, tmp_path):
    far = SQLiteDriver(str(tmp_path / "far.db"))
    mid = mem.save("Meeting on Monday", tags=TAGS, drawer="work")
    _sync(mem, far)
    mem.update(mid, drawer="archive")
    assert _counts(_sync(mem, far)) == (1, 0, 0, 0)
    assert _only(far).drawer_domain == "archive"
    far.update(mid, user=USER, drawer_domain="team")
    assert _counts(_sync(mem, far)) == (0, 1, 0, 0)
    assert _only(mem._storage).drawer_domain == "team"
    assert _counts(_sync(mem, far)) == (0, 0, 0, 0)
    far.close()


def test_the_cloud_keeps_its_drawer_and_does_not_undo_ours(mem):
    far = FakeCompanion()
    mid = mem.save("Meeting on Monday", tags=TAGS, drawer="work")
    _sync(mem, far)
    mem.update(mid, drawer="archive")
    assert _counts(_sync(mem, far)) == (0, 0, 0, 0)
    far.update(_only(far).id, user=USER, compressed_fact="Meeting on Friday")
    assert _sync(mem, far).pulled == 1
    assert _only(mem._storage).drawer_domain == "archive"


def _claim(mem, **kwargs):
    due = datetime.now(tz=timezone.utc) + timedelta(days=1)
    mid = mem.save("Rain by tomorrow", tags=TAGS, claim=Claim("occurs", due, **kwargs))
    return mid, due


def _verdict(side):
    rec = _only(side)
    return (rec.verdict, rec.outcome, rec.validation_prediction_correct,
            rec.validation_prediction_total)


def test_a_verdict_moves_once_and_leaves_an_edit_alone(mem, tmp_path):
    far = SQLiteDriver(str(tmp_path / "far.db"))
    mid, _ = _claim(mem)
    _sync(mem, far)
    far.update(mid, user=USER, compressed_fact="Rain by tomorrow evening")
    mem.validate_claim(mid, "occurred")
    report = _sync(mem, far)
    assert report.errors == 0 and report.conflicts_resolved == 0
    for side in (mem._storage, far):
        assert _verdict(side) == ("on_time", "occurred", 1, 1)
        assert _texts(side) == ["Rain by tomorrow evening"]
    assert _counts(_sync(mem, far)) == (0, 0, 0, 0)
    far.close()


def test_a_settled_claim_alone_is_carried_and_counted(mem, tmp_path):
    far = SQLiteDriver(str(tmp_path / "far.db"))
    _, due = _claim(mem, outcome_source="feed")
    _sync(mem, far)
    mem.settle_due_claims(now=due + timedelta(days=1))
    assert _counts(_sync(mem, far, "pull")) == (0, 0, 0, 0)  # nothing to bring back
    assert _verdict(mem._storage)[0] == "not_by_due"
    assert _counts(_sync(mem, far)) == (1, 0, 0, 0)
    assert _verdict(far) == ("not_by_due", "", 0, 1)
    assert _counts(_sync(mem, far)) == (0, 0, 0, 0)
    far.close()


def test_an_observed_outcome_beats_a_later_settlement(mem, tmp_path):
    far = SQLiteDriver(str(tmp_path / "far.db"))
    mid, due = _claim(mem, outcome_source="feed")
    _sync(mem, far)
    with Memory(storage=far, user=USER) as other:
        other.validate_claim(mid, "occurred")
        mem.settle_due_claims(now=due + timedelta(days=1))
        assert _counts(_sync(mem, far)) == (0, 1, 0, 0)
        assert _verdict(mem._storage) == _verdict(far) == ("on_time", "occurred", 1, 1)
