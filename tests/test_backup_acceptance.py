"""Acceptance at full size, through the public API."""

import hashlib
import sqlite3
import subprocess
import sys
import tracemalloc
import uuid
from datetime import datetime, timezone

from pdm_memory import Memory
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.io import store_backup
from pdm_memory.io.backup import (
    BackupCollection,
    BackupRecord,
    new_recovery_secret,
    write_backup,
)
from pdm_memory.io.restore import prepare_restore

SECRET = new_recovery_secret()


def fill(path, count):
    memory = Memory(str(path), user="u")
    for start in range(0, count, 1000):
        results = memory._storage.save_batch([
            SignatureRecord(
                id=str(uuid.uuid4()), user="u", compressed_fact=f"fact {number}",
                intent_tags=["fact", "bulk", "test"],
            )
            for number in range(start, min(start + 1000, count))
        ])
        assert not [result for result in results if result.error]
    return memory


def restore(file, destination):
    with prepare_restore(file, SECRET, destination) as prepared:
        return prepared.commit()


def fingerprint(memory):
    digest, count = hashlib.sha256(), 0
    query = "SELECT id, compressed_fact FROM pdm_signatures WHERE is_deleted = 0 ORDER BY id"
    for memory_id, text in memory._storage._conn().execute(query):
        digest.update(f"{memory_id}\0{text}\n".encode())
        count += 1
    return count, digest.hexdigest()


def test_100_001_records_restore_completely(tmp_path):
    with fill(tmp_path / "s.db", 100_001) as source:
        manifest = source.backup(tmp_path / "b.pdmbackup", SECRET)
        result = restore(tmp_path / "b.pdmbackup", tmp_path / "copy.db")
        assert manifest.counts["u"]["memory_current"] == 100_001
        assert result.restored == manifest.counts
        with Memory(str(tmp_path / "copy.db"), user="u") as copy:
            assert copy.count() == 100_001
            assert fingerprint(copy) == fingerprint(source)


def traced_peak(action):
    tracemalloc.start()
    try:
        action()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def peaks_of(folder, count):
    folder.mkdir()
    with fill(folder / "s.db", count) as source:
        backed_up = traced_peak(lambda: source.backup(folder / "b.pdmbackup", SECRET))
    restored = traced_peak(lambda: restore(folder / "b.pdmbackup", folder / "copy.db"))
    return backed_up, restored


def test_memory_use_does_not_grow_with_the_store(tmp_path):
    peaks_of(tmp_path / "warm", 10)  # imports and caches are not the store's size
    small = peaks_of(tmp_path / "small", 2_000)
    large = peaks_of(tmp_path / "large", 20_000)
    print(f"peak bytes, backup and restore: 2,000 {small}, 20,000 {large}")
    for few, many in zip(small, large):
        assert many - few < 6_000_000


def test_a_server_file_restores_with_only_the_sdk(tmp_path):
    now = datetime(2026, 12, 21, 10, tzinfo=timezone.utc)

    def memory(memory_id, collection, text, **changes):
        return BackupRecord("memory", collection, {
            "id": memory_id, "status": "current", "compressed_fact": text,
            "created_at": now.isoformat(), "p_magnitude": 80.0, "drawer_domain": "general",
            "intent_tags": ["jar", "colour", "kitchen"], **changes,
        })

    def old(memory_id, next_id, text, **changes):
        return memory(
            memory_id, "c1", text, status="superseded", superseded_by=next_id, **changes
        )

    with open(tmp_path / "server.pdmbackup", "wb") as out:
        write_backup(
            out, SECRET,
            collections=[BackupCollection("c1", "Personal"), BackupCollection("c2", "Work")],
            records=[
                old("1", "2", "the jar is red"),
                old("2", "3", "the jar is blue", revision=2, supersedes="1"),
                memory(
                    "3", "c1", "the jar is green", revision=3, supersedes="2",
                    extra={"server": {"pinned": True}},
                ),
                memory("4", "c2", "the printer is out of paper"),
            ],
            scope="all", producer="server/1", exported_at=now,
        )
    script = """
import sys
from pdm_memory import Memory
from pdm_memory.io.restore import prepare_restore

file, destination, secret = sys.argv[1], sys.argv[2], sys.stdin.read()
with prepare_restore(file, secret, destination) as prepared:
    prepared.commit()
with Memory(destination, user="c1") as mem:
    print([hit.text for hit in mem.recall("jar colour")])
    print([row.compressed_fact for row in mem.history("3")])
"""
    done = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "server.pdmbackup"),
         str(tmp_path / "new.db")],
        input=SECRET, capture_output=True, text=True, check=True,
    )
    assert done.stdout.splitlines() == [
        "['the jar is green']", "['the jar is red', 'the jar is blue']"
    ]


def test_selecting_what_may_leave_takes_linear_work(tmp_path, monkeypatch):
    """Counted in SQLite steps, so a slow machine does not change the answer."""
    real_connect, steps = sqlite3.connect, []

    def counting(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        connection.set_progress_handler(lambda: steps.append(None), 1000)
        return connection

    def steps_for(count):
        with fill(tmp_path / f"{count}.db", count) as source:
            steps.clear()
            with monkeypatch.context() as patch:
                patch.setattr(store_backup.sqlite3, "connect", counting)
                source.backup(tmp_path / f"{count}.pdmbackup", SECRET)
        return len(steps)

    assert steps_for(4_000) < 8 * steps_for(1_000)
