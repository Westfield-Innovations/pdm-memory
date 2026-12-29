"""A restore brings everything back into a new store."""

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from pdm_memory import Memory
from pdm_memory.claims import Claim
from pdm_memory.io import restore as restore_module
from pdm_memory.io.backup import (
    RECORD_TYPES,
    BackupCollection,
    InvalidBackupError,
    open_backup,
)
from pdm_memory.io.restore import (
    default_restore_name,
    prepare_restore,
    read_restore_info,
)
from pdm_memory.io.store_backup import backup_store
from pdm_memory.storage.base import BACKUP_TABLES
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver
from pdm_memory.storage.events import EntityMentionRecord, SourceEventRecord
from tests import backup_records as build
from tests.restore_files import (
    SECRET,
    corrected_twice_records,
    file_of,
    one_memory_file,
    two_collection_records,
)
from tests.revisions import link_revisions

LATER = datetime.now(tz=timezone.utc) + timedelta(days=20)


def restore(file, destination, **options):
    with prepare_restore(file, SECRET, destination, **options) as prepared:
        return prepared.commit()


def records_of(path):
    with open(path, "rb") as source, open_backup(source, SECRET) as reader:
        return list(reader)


def test_a_corrected_memory_returns_with_its_history(tmp_path):
    file = file_of(tmp_path / "f.pdmbackup", corrected_twice_records())
    result = restore(file, tmp_path / "new.db", user="me")
    with Memory(str(result.destination), user="me") as mem:
        assert [hit.text for hit in mem.recall("jar colour")] == ["the jar is green"]
        assert [row.compressed_fact for row in mem.history("c")] == [
            "the jar is red", "the jar is blue"
        ]
        assert mem.count() == 1
    assert result.users == {"c": "me"}
    assert result.restored == {"c": {"memory_superseded": 2, "memory_current": 1}}


@pytest.fixture()
def rich_store(tmp_path):
    with Memory(str(tmp_path / "rich.db"), user="u") as mem:
        base = mem.save("the pantry jar is green", tags=["jar", "colour", "pantry"])
        mem.save("jars are washed on Sunday", tags=["jar", "chore", "sunday"], shape="behavioral")
        resting = mem.save(
            "buy a green label for the jar", tags=["jar", "label", "shop"], rests_on=[base]
        )
        mem.save(
            "the sensor door will open", tags=["jar", "door", "sensor"],
            claim=Claim("occurs", datetime.now(tz=timezone.utc) + timedelta(days=1), "sensor"),
        )
        mem.report_coverage_gap(
            "sensor", datetime.now(tz=timezone.utc), datetime.now(tz=timezone.utc) + timedelta(1)
        )
        mem.reinforce(base)
        mem.reinforce(resting)
        mem.penalize(base)
        mem.touch([base, resting])
        mem._storage._conn().execute(
            "UPDATE pdm_drawers SET description = 'everyday things' WHERE user = 'u'"
        )
        mem._storage._conn().commit()
        yield mem


def comparable(result):
    return [
        (hit.id, hit.text, hit.pressure, hit.context, hit.support_in_doubt, hit.owl, hit.duck,
         hit.action_status, hit.verdict)
        for hit in result.hits
    ]


CUES = ["jar", "green jar colour", "door sensor", ""]


def test_recall_is_the_same_before_and_after(rich_store, tmp_path):
    before = [comparable(rich_store.retrieve(cue, as_of=LATER, k=20, min_p=0)) for cue in CUES]
    assert any(before)
    rich_store.backup(tmp_path / "b.pdmbackup", SECRET)
    restore(tmp_path / "b.pdmbackup", tmp_path / "copy.db")
    with Memory(str(tmp_path / "copy.db"), user="u") as copy:
        after = [comparable(copy.retrieve(cue, as_of=LATER, k=20, min_p=0)) for cue in CUES]
    assert after == before


@pytest.fixture()
def event_store(tmp_path):
    with Memory(storage=EventfulSQLiteDriver(str(tmp_path / "full.db")), user="u") as mem:
        store = mem._storage
        entities = []
        for name in ("Ann", "Bob"):
            event = store.save_source_event(
                SourceEventRecord(user="u", raw_reference=f"chat:{name}", provenance={"n": name}),
                payload=name,
            )
            entity = store.resolve_or_create_entity(user="u", surface_form=name, field_id="work")
            memory_id = mem.save(
                f"about {name}", tags=["about", name, "work"], idempotency_key=name,
                drawer=f"drawer-{name}", metadata={"note": name},
            )
            store.link_signature(
                memory_id, source_event_id=event, primary_entity_id=entity, user="u"
            )
            mention = store.record_mention(EntityMentionRecord(
                user="u", surface_form=name, source_event_id=event, signature_id=memory_id
            ))
            store.resolve_mention(mention, entity_id=entity, method="user_confirmed",
                                  confidence=0.75)
            store.file_signature_in_field(memory_id, "work", user="u")
            store.add_field_membership(entity, "work", user="u", role="member")
            entities.append(entity)
        store.link(*entities, "colleague", "symmetric", user="u")
        mem.save("rests on both", tags=["a", "b", "c"], rests_on=[memory_id])
        link_revisions(mem, "r1", "r2", texts=["older", "newer"])
        store.save_coverage_gap("u", "sensor", datetime(2026, 1, 1, tzinfo=timezone.utc),
                                datetime(2026, 1, 2, tzinfo=timezone.utc))
        store._conn().execute("UPDATE pdm_drawers SET description = 'mine'")
        store._conn().commit()
        yield mem


def rows_of(path):
    driver = EventfulSQLiteDriver(str(path))
    try:
        with driver.read_snapshot() as snapshot:
            tables = {}
            for table in BACKUP_TABLES:
                user = driver._conn().execute(f"SELECT user FROM {table} LIMIT 1").fetchone()
                assert user is not None, table
                tables[table] = [
                    {
                        # The order of metadata keys carries no meaning.
                        key: json.loads(row[key]) if key == "metadata" else row[key]
                        for key in row.keys()  # noqa: SIM118
                        # A backup carries no edit times: a sync after a restore
                        # must not take the restored text for the newer one.
                        if key not in ("user", "updated_at")
                    }
                    for row in snapshot.rows(table, user[0])
                ]
            return tables
    finally:
        driver.close()


def test_every_row_returns_and_a_second_round_is_identical(event_store, tmp_path):
    event_store.backup(tmp_path / "one.pdmbackup", SECRET)
    restore(tmp_path / "one.pdmbackup", tmp_path / "copy.db", user="me")
    assert rows_of(tmp_path / "copy.db") == rows_of(tmp_path / "full.db")
    with Memory(storage=EventfulSQLiteDriver(str(tmp_path / "copy.db")), user="me") as copy:
        backup_store(
            copy._storage, tmp_path / "two.pdmbackup", SECRET,
            collections=[BackupCollection("me", "u")],
        )
    first, second = records_of(tmp_path / "one.pdmbackup"), records_of(tmp_path / "two.pdmbackup")
    assert [(r.type, r.data) for r in second] == [(r.type, r.data) for r in first]


def test_validity_and_producer_state_survive_a_second_round(tmp_path):
    file = file_of(tmp_path / "f.pdmbackup", [build.memory(
        "m", valid_from="2026-01-01T00:00:00+00:00", valid_to="2026-02-01T00:00:00+02:00",
        extra={"server": {"rank": 2}}, revision=4,
    )])
    restore(file, tmp_path / "new.db", user="me")
    with Memory(str(tmp_path / "new.db"), user="me") as mem:
        mem.backup(tmp_path / "again.pdmbackup", SECRET)
    (data,) = [r.data for r in records_of(tmp_path / "again.pdmbackup") if r.type == "memory"]
    assert (data["valid_from"], data["valid_to"], data["extra"], data["revision"]) == (
        "2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+02:00", {"server": {"rank": 2}}, 4
    )
    assert data["metadata"] == {}


def test_half_a_character_in_a_tag_returns_unchanged(tmp_path):
    file = file_of(tmp_path / "f.pdmbackup", [
        build.memory("m", intent_tags=["\ud800", "jar"], metadata={"half": "\ud83d"})
    ])
    restore(file, tmp_path / "new.db", user="me")
    driver = EventfulSQLiteDriver(str(tmp_path / "new.db"))
    record = driver.get("m", user="me")
    assert record.intent_tags == ["\ud800", "jar"] and record.metadata == {"half": "\ud83d"}
    driver.close()


def test_the_preview_writes_no_destination(tmp_path):
    file = one_memory_file(tmp_path / "f.pdmbackup")
    folder = tmp_path / "out"
    folder.mkdir()
    with prepare_restore(file, SECRET, folder / "new.db") as prepared:
        assert prepared.preview.manifest.counts["c"]["memory_current"] == 1
        assert not prepared.preview.partial and not (folder / "new.db").exists()
    assert list(folder.iterdir()) == []


def test_a_partial_restore_is_labelled_everywhere(tmp_path):
    file = file_of(tmp_path / "f.pdmbackup", two_collection_records(), ("id1", "id2"))
    with open(file, "rb") as source, open_backup(source, SECRET) as reader:
        header = reader.header
    name = default_restore_name(header, ["id1"])
    assert name == f"pdm-restored-{header.backup_id[:8]}-partial.db"
    assert default_restore_name(header) == f"pdm-restored-{header.backup_id[:8]}.db"
    assert default_restore_name(header, ["id2", "id1"]) == default_restore_name(header)
    with prepare_restore(file, SECRET, tmp_path / name, collections=["id1"]) as prepared:
        assert prepared.preview.partial
        assert [item.name for item in prepared.preview.not_restored] == ["Work"]
        result = prepared.commit()
        assert prepared.commit() is result
    assert result.partial and result.skipped == {"id2": {"drawer": 1, "memory_current": 1}}
    assert result.restored == {"id1": {"drawer": 1, "memory_current": 1}}
    assert read_restore_info(tmp_path / name) == result


def test_collections_stay_apart(tmp_path):
    file = file_of(tmp_path / "f.pdmbackup", two_collection_records(), ("id1", "id2"))
    result = restore(file, tmp_path / "new.db")
    assert result.users == {"id1": "id1", "id2": "id2"} and not result.partial
    for user, text in (("id1", "the jar is green"), ("id2", "the jar is at the office")):
        with Memory(str(tmp_path / "new.db"), user=user) as mem:
            assert [hit.text for hit in mem.recall("jar colour")] == [text]


def test_user_needs_exactly_one_collection(tmp_path):
    file = file_of(tmp_path / "f.pdmbackup", two_collection_records(), ("id1", "id2"))
    for options in ({"user": "me"}, {"collections": ["id3"]}, {"collections": []}):
        with pytest.raises(ValueError):
            prepare_restore(file, SECRET, tmp_path / "new.db", **options)
    result = restore(file, tmp_path / "new.db", user="me", collections=["id2"])
    assert result.users == {"id2": "me"}


def test_a_hash_only_copy_still_finds_duplicates(tmp_path):
    digest = hashlib.sha256(b"secret text").hexdigest()
    file = file_of(tmp_path / "f.pdmbackup", [
        build.memory("m", compressed_fact=None, text_sha256=digest)
    ])
    restore(file, tmp_path / "new.db", user="me")
    driver = EventfulSQLiteDriver(str(tmp_path / "new.db"))
    assert driver.find_by_hash(digest, user="me").compressed_fact == f"[HASH:{digest}]"
    driver.close()


def test_the_result_is_one_file(tmp_path):
    file = one_memory_file(tmp_path / "f.pdmbackup")
    folder = tmp_path / "out"
    folder.mkdir()
    restore(file, folder / "new.db")
    assert [item.name for item in folder.iterdir()] == ["new.db"]


def test_a_row_the_store_refuses_is_invalid(tmp_path):
    class Refusing(EventfulSQLiteDriver):
        """A store with a rule of its own, which the file cannot know."""

        def _run(self, statement, values=()):
            if "pdm_entities" in statement:
                raise sqlite3.IntegrityError("refused")
            return super()._run(statement, values)

    file = file_of(tmp_path / "f.pdmbackup", [build.entity("p"),
                   build.memory("m", primary_entity_id="p")])
    folder = tmp_path / "out"
    folder.mkdir()
    with pytest.raises(InvalidBackupError):
        prepare_restore(file, SECRET, folder / "new.db", store_factory=Refusing)
    assert list(folder.iterdir()) == []


def test_a_factory_opens_every_store(tmp_path):
    class OddError(Exception):
        pass

    opened, closed = [], []

    class Recording(EventfulSQLiteDriver):
        def close(self):
            closed.append(self.db_path)
            super().close()

    def factory(path):
        opened.append(path)
        return Recording(path, store_raw=False)

    file = one_memory_file(tmp_path / "f.pdmbackup")
    result = restore(file, tmp_path / "new.db", store_factory=factory)
    assert len(opened) == 1 and ".new.db.restoring-" in opened[0]
    assert read_restore_info(tmp_path / "new.db", store_factory=factory) == result
    assert opened[-1] == str(tmp_path / "new.db") and closed[-1] == opened[-1]
    # A restore keeps the text even when the factory's driver would hash it on save.
    with Memory(str(tmp_path / "new.db"), user="c") as mem:
        assert mem.get("m").text == "the jar is green"

    def refuse(path):
        raise OddError

    with pytest.raises(OddError):
        read_restore_info(tmp_path / "new.db", store_factory=refuse)


def test_reading_info_changes_nothing(tmp_path):
    def never(path):
        raise AssertionError("the factory was called")

    (tmp_path / "text.db").write_text("not a store")
    (tmp_path / "empty.db").write_bytes(b"")
    with Memory(str(tmp_path / "plain.db"), user="u") as mem:
        mem.save("x", tags=["a", "b", "c"])
    before = {item.name: item.read_bytes() for item in tmp_path.iterdir()}
    assert read_restore_info(tmp_path / "missing.db", store_factory=never) is None
    for name in ("text.db", "empty.db", "plain.db"):
        assert read_restore_info(tmp_path / name) is None
    assert {item.name: item.read_bytes() for item in tmp_path.iterdir()} == before


def test_the_label_holds_no_memory_text(tmp_path):
    file = one_memory_file(tmp_path / "f.pdmbackup")
    result = restore(file, tmp_path / "new.db")
    info = EventfulSQLiteDriver(str(tmp_path / "new.db"))
    (label,) = info._conn().execute("SELECT info FROM pdm_restores").fetchone()
    assert "green" not in label and json.loads(label)["backup_id"] == result.backup_id
    info.close()


EVERY_KIND = [
    build.drawer("general"), build.drawer("empty"), build.source_event("e"), build.entity("p"),
    build.entity("q"), build.old("a", "b"), build.memory("b", revision=2, supersedes="a"),
    build.memory("n"), build.mention("t"), build.link("b", "n"),
    build.field_membership("f", "p"), build.memory_field("g", "n"),
    build.relationship("r", "p", "q"), build.coverage_gap("sensor"),
]


@pytest.mark.parametrize("lost", [
    *((kind, None) for kind in RECORD_TYPES if kind != "memory"),
    ("memory", "current"), ("memory", "superseded"),
], ids=lambda lost: "-".join(filter(None, lost)))
def test_a_row_of_any_type_lost_while_loading_is_noticed(lost, tmp_path, monkeypatch):
    real = restore_module._Loader.add

    def losing(self, record):
        name = record.data.get("domain")
        # The general drawer comes back with its memories; the empty one does not.
        if (record.type, record.data.get("status")) != lost or name == "general":
            real(self, record)

    file = file_of(tmp_path / "f.pdmbackup", EVERY_KIND)
    monkeypatch.setattr(restore_module._Loader, "add", losing)
    with pytest.raises(InvalidBackupError, match="does not match"):
        prepare_restore(file, SECRET, tmp_path / "new.db")
    assert [item.name for item in tmp_path.iterdir()] == ["f.pdmbackup"]
