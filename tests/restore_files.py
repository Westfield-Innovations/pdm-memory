"""Backup files for the restore tests."""

import io
import uuid
from datetime import datetime, timezone

from pdm_memory.io.backup import (
    BackupCollection,
    BackupRecord,
    new_recovery_secret,
    write_backup,
)
from tests import backup_records as build

SECRET = new_recovery_secret()
NOW = datetime(2026, 12, 21, 10, tzinfo=timezone.utc)
JAR = {"intent_tags": ["jar", "colour", "kitchen"]}


def file_of(path, records, collections=("c",), *, secret=SECRET, backup_id=None):
    out = io.BytesIO()
    names = {"c": "Personal", "id1": "Personal", "id2": "Work"}
    write_backup(
        out, secret,
        collections=[BackupCollection(item, names.get(item, item)) for item in collections],
        records=[BackupRecord(*record) for record in records],
        scope="all", producer="test/1", exported_at=NOW,
        backup_id=backup_id or str(uuid.uuid4()),
    )
    path.write_bytes(out.getvalue())
    return path


def one_memory_file(path):
    return file_of(path, [build.memory("m", compressed_fact="the jar is green", **JAR)])


def corrected_twice_records(collection="c"):
    return [
        build.old("a", "b", collection, compressed_fact="the jar is red", **JAR),
        build.old(
            "b", "c", collection, compressed_fact="the jar is blue", revision=2,
            supersedes="a", **JAR,
        ),
        build.memory(
            "c", collection, compressed_fact="the jar is green", revision=3,
            supersedes="b", **JAR,
        ),
    ]


def two_collection_records():
    return [
        build.drawer("general", "id1"),
        build.drawer("general", "id2"),
        build.memory("p", "id1", compressed_fact="the jar is green", **JAR),
        build.memory("w", "id2", compressed_fact="the jar is at the office", **JAR),
    ]
