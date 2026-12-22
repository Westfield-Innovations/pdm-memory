"""The backup format API."""

import io
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timezone

import pytest

from pdm_memory.io._age import AgeWriter
from pdm_memory.io._backup_lines import LineWriter
from pdm_memory.io.backup import (
    BackupCollection,
    BackupLimitError,
    BackupLimits,
    BackupRecord,
    InvalidBackupError,
    NotABackupError,
    RecoverySecretError,
    UnsupportedBackupError,
    WrongSecretError,
    new_recovery_secret,
    open_backup,
    remap_record,
    verify_backup,
    write_backup,
)
from tests import backup_records as build

SECRET = new_recovery_secret()
NOW = datetime(2026, 12, 21, 10, tzinfo=timezone.utc)
BACKUP_ID = "6f1c2f3e-8a53-4d0e-9d55-0b6f4a2d9c11"
NAMESPACE = uuid.UUID(int=1)


def new(old_id):
    return str(uuid.uuid5(NAMESPACE, old_id))


def record(*args, **changes):
    return BackupRecord(*build.memory(*args, **changes))


def of(builder, *args, **changes):
    return BackupRecord(*builder(*args, **changes))


RECORDS = [
    of(build.drawer, "general"),
    of(build.old, "a", "b"),
    record("b", revision=2, supersedes="a"),
]
COMMON = {
    "collections": [BackupCollection("c", "Personal")],
    "scope": "all",
    "producer": "test/1",
    "exported_at": NOW,
}

HEADER = {
    "type": "header",
    "format": "pdm-backup",
    "schema_version": 1,
    "backup_id": BACKUP_ID,
    "exported_at": NOW.isoformat(),
    "producer": "test/1",
    "scope": "all",
    "collections": [{"id": "c", "name": "Personal"}],
}
MEMORY = {"type": "memory", "collection": "c", "data": build.memory("m")[2]}
END = {"type": "end", "counts": {}, "omitted": {}}
END_ONE = END | {"counts": {"c": {"memory_current": 1}}}


def sealed(records, **changes):
    out = io.BytesIO()
    write_backup(out, SECRET, records=records, **(COMMON | changes))
    return out.getvalue()


def raw_file(lines):
    """An authentic file holding any lines, the ones ``write_backup`` would refuse included."""
    out = io.BytesIO()
    age = AgeWriter(out, SECRET)
    writer = LineWriter(age.write)
    for line in lines:
        writer.write(line)
    writer.finish()
    age.finish()
    return out.getvalue()


def test_a_file_reads_back_with_its_manifest():
    out = io.BytesIO()
    written = write_backup(
        out, SECRET, collections=[BackupCollection("c", "Personal")], records=iter(RECORDS),
        scope="selection", producer="test/1", exported_at=NOW, backup_id=BACKUP_ID,
        omitted={"location": 2},
    )
    assert written.header.backup_id == BACKUP_ID and written.header.exported_at == NOW
    with open_backup(io.BytesIO(out.getvalue()), SECRET) as reader:
        assert reader.header == written.header
        with pytest.raises(RuntimeError):
            _ = reader.manifest
        records = list(reader)
        assert reader.manifest == written
    assert [(r.data["id"], r.original_id) for r in records if r.type == "memory"] == [
        ("a", "a"), ("b", "b")
    ]
    assert verify_backup(io.BytesIO(out.getvalue()), SECRET) == written
    assert written.omitted == {"location": 2}
    assert written.counts == {"c": {"drawer": 1, "memory_superseded": 1, "memory_current": 1}}


def test_a_record_does_not_print_its_text():
    assert "fact" not in repr(record("b"))


def test_omitted_is_read_after_the_records():
    omitted = {}

    def records():
        yield from RECORDS
        omitted["outside_references"] = 3

    written = write_backup(io.BytesIO(), SECRET, records=records(), omitted=omitted, **COMMON)
    assert written.omitted == {"outside_references": 3}


class OnlyWrite:
    def __init__(self):
        self.data = bytearray()

    def write(self, piece):
        self.data += piece


class OnlyRead:
    def __init__(self, data):
        self._inner = io.BytesIO(data)

    def read(self, size):
        return self._inner.read(size)


def test_the_reader_needs_only_read_and_the_writer_only_write():
    out = OnlyWrite()
    written = write_backup(out, SECRET, records=RECORDS, **COMMON)
    assert verify_backup(OnlyRead(bytes(out.data)), SECRET) == written


def test_a_bad_secret_or_version_is_known_before_reading_records():
    data = sealed(RECORDS)
    with pytest.raises(WrongSecretError):
        open_backup(io.BytesIO(data), new_recovery_secret())
    with pytest.raises(RecoverySecretError):
        open_backup(io.BytesIO(data), "my own words")
    with pytest.raises(RecoverySecretError):
        write_backup(io.BytesIO(), "my own words", records=[], **COMMON)
    with pytest.raises(UnsupportedBackupError):
        open_backup(io.BytesIO(raw_file([HEADER | {"schema_version": 2}])), SECRET)
    with pytest.raises(UnsupportedBackupError):
        open_backup(io.BytesIO(raw_file([HEADER | {"surprise": 1}])), SECRET)


@pytest.mark.parametrize("lines", [
    [], [MEMORY, END], [HEADER | {"format": "other"}, END], [[1]],
])
def test_a_file_without_a_backup_header_is_not_a_backup(lines):
    with pytest.raises(NotABackupError):
        open_backup(io.BytesIO(raw_file(lines)), SECRET)


@pytest.mark.parametrize("changes", [
    {"backup_id": "../../elsewhere"},
    {"exported_at": "yesterday"},
    {"scope": "some"},
    {"collections": [{"id": "", "name": "x"}]},
    {"collections": [{"id": "c", "name": "x"}, {"id": "c", "name": "y"}]},
])
def test_a_bad_header_is_invalid(changes):
    with pytest.raises(InvalidBackupError):
        open_backup(io.BytesIO(raw_file([HEADER | changes, END])), SECRET)


@pytest.mark.parametrize("lines", [
    [HEADER],
    [HEADER, MEMORY],
    [HEADER, END | {"counts": {"c": {"memory_current": 1}}}],
    [HEADER, MEMORY, END],
    [HEADER, MEMORY, END_ONE, MEMORY],
    [HEADER, HEADER, END],
    [HEADER, MEMORY | {"collection": "other"}, END_ONE],
    [HEADER, MEMORY, END_ONE | {"omitted": {"x": "secret"}}],
])
def test_an_authentic_but_incomplete_file_is_refused(lines):
    with pytest.raises(InvalidBackupError):
        verify_backup(io.BytesIO(raw_file(lines)), SECRET)


def test_max_records():
    with pytest.raises(BackupLimitError):
        verify_backup(io.BytesIO(sealed(RECORDS)), SECRET, limits=BackupLimits(max_records=1))


def test_remap_changes_ids_and_references_and_keeps_the_original():
    before = record(
        "b", supersedes="a", source_event_id="e", extra={"x": {"id": "a"}},
        metadata={"contrary_to": "a", "rests_on": ["a", "z"], "note": "a"},
    )
    after = remap_record(before, NAMESPACE)
    assert after.original_id == "b" and after.data["id"] == new("b")
    assert (after.data["supersedes"], after.data["source_event_id"]) == (new("a"), new("e"))
    assert after.data["metadata"] == {
        "contrary_to": new("a"), "rests_on": [new("a"), new("z")], "note": "a"
    }
    assert after.data["extra"] == {"x": {"id": "a"}}
    assert before.data["id"] == "b" and before.data["metadata"]["contrary_to"] == "a"
    assert remap_record(before, NAMESPACE) == after
    assert remap_record(after, uuid.UUID(int=2)).original_id == "b"


def test_remapping_only_events_leaves_memory_ids():
    after = remap_record(
        record("b", supersedes="a", source_event_id="e"), NAMESPACE, only={"source_event"}
    )
    assert (after.data["id"], after.data["supersedes"], after.data["source_event_id"]) == (
        "b", "a", new("e")
    )


def test_an_event_shared_by_two_collections_can_be_written_once_in_each():
    collections = [BackupCollection("c", "Personal"), BackupCollection("d", "Work")]
    records = [
        of(build.source_event, "e", "c"),
        of(build.source_event, "e", "d"),
        record("m", "c", source_event_id="e"),
        record("n", "d", source_event_id="e"),
    ]
    with pytest.raises(InvalidBackupError):
        sealed(records, collections=collections)
    apart = [
        remap_record(item, uuid.uuid5(NAMESPACE, item.collection), only={"source_event"})
        for item in records
    ]
    assert verify_backup(
        io.BytesIO(sealed(apart, collections=collections)), SECRET
    ).counts == {name: {"source_event": 1, "memory_current": 1} for name in ("c", "d")}


def test_a_remapped_file_still_verifies():
    records = [
        of(build.drawer, "general"),
        of(build.source_event, "e"),
        of(build.entity, "p"),
        of(build.entity, "q", merged_into="p"),
        of(build.old, "a", "b"),
        record("b", revision=2, supersedes="a", source_event_id="e", primary_entity_id="p",
               metadata={"contrary_to": "n", "rests_on": ["n"]}),
        record("n"),
        of(build.mention, "t", source_event_id="e", signature_id="b", entity_id="p"),
        of(build.link, "b", "n"),
        of(build.field_membership, "f", "p"),
        of(build.memory_field, "g", "b"),
        of(build.relationship, "r", "p", "q"),
        of(build.coverage_gap, "sensor"),
    ]
    remapped = [remap_record(item, NAMESPACE) for item in records]
    assert remapped[7].data["signature_id"] == new("b")
    manifest = verify_backup(io.BytesIO(sealed(remapped)), SECRET)
    assert sum(manifest.counts["c"].values()) == len(records)


def test_importing_works_without_cryptography():
    script = """
import io, sys
sys.modules["cryptography"] = None
from datetime import datetime, timezone
from pdm_memory.io import backup
import pdm_memory.io.backup_errors
secret = backup.new_recovery_secret()
try:
    backup.write_backup(io.BytesIO(), secret, collections=[backup.BackupCollection("c", "c")],
                        records=[], scope="all", producer="t",
                        exported_at=datetime.now(timezone.utc))
except ImportError as error:
    print(error)
"""
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert "pdm-memory[backup]" in done.stdout


HALF = "\udcff"


@pytest.mark.parametrize("changes", [
    {"collections": [BackupCollection(HALF, "Personal")]},
    {"collections": [BackupCollection("c", HALF)]},
    {"producer": HALF},
    {"omitted": {HALF: 1}},
])
def test_half_characters_outside_the_records_are_invalid(changes):
    with pytest.raises(InvalidBackupError):
        sealed([], **changes)


@pytest.mark.parametrize("lines", [
    [HEADER | {"collections": [{"id": HALF, "name": "n"}]}, END],
    [HEADER | {"collections": [{"id": "c", "name": HALF}]}, END],
    [HEADER | {"producer": HALF}, END],
    [HEADER, END | {"omitted": {HALF: 1}}],
])
def test_half_characters_in_a_file_do_not_verify(lines):
    with pytest.raises(InvalidBackupError):
        verify_backup(io.BytesIO(raw_file(lines)), SECRET)


def test_a_reader_works_on_another_thread():
    reader = open_backup(io.BytesIO(sealed([record("a")])), SECRET)
    seen: list = []
    worker = threading.Thread(target=lambda: seen.extend(item.data["id"] for item in reader))
    worker.start()
    worker.join()
    assert seen == ["a"]
