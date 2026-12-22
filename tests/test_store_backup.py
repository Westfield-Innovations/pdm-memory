"""What a local backup carries, and what stays behind."""

import dataclasses
import hashlib
import json
from datetime import datetime, timezone

import pytest

from pdm_memory import Memory
from pdm_memory.core.signature import LinkRow, SignatureRecord
from pdm_memory.io import store_backup
from pdm_memory.io.backup import (
    BackupCollection,
    BackupSourceError,
    DestinationError,
    InvalidBackupError,
    new_recovery_secret,
    open_backup,
    verify_backup,
)
from pdm_memory.io.restore import prepare_restore
from pdm_memory.io.store_backup import backup_store
from pdm_memory.storage.cloud_driver import CloudDriver
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver
from pdm_memory.storage.events import EntityMentionRecord, SourceEventRecord
from pdm_memory.storage.sqlite_driver import SQLiteDriver
from tests.revisions import link_revisions

SECRET = new_recovery_secret()
START = datetime(2026, 12, 1, tzinfo=timezone.utc)
END = datetime(2026, 12, 2, tzinfo=timezone.utc)
TAGS = ["jar", "colour", "kitchen"]


class OddError(Exception):
    pass


@pytest.fixture()
def mem(tmp_path):
    with Memory(str(tmp_path / "s.db"), user="u") as memory:
        yield memory


def records_of(path):
    with open(path, "rb") as source, open_backup(source, SECRET) as reader:
        return list(reader)


def text_of(path):
    return json.dumps([(r.type, r.collection, r.data) for r in records_of(path)])


def memories(path):
    return {r.data["id"]: r.data for r in records_of(path) if r.type == "memory"}


def backup(mem, tmp_path, name="b.pdmbackup"):
    mem.backup(tmp_path / name, SECRET)
    return tmp_path / name


def row(memory_id, text, user="u", **changes):
    return SignatureRecord(
        id=memory_id, user=user, compressed_fact=text, intent_tags=TAGS, **changes
    )


def test_a_store_backs_up_with_reconciled_counts(mem, tmp_path):
    first = mem.save("first", tags=TAGS)
    mem.save("second", tags=TAGS, rests_on=[first])
    manifest = mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert manifest.counts == {"u": {"drawer": 1, "memory_current": 2, "link": 1}}
    assert manifest.header.collections == (BackupCollection("u", "u"),)
    assert manifest.header.scope == "all"
    with open(tmp_path / "b.pdmbackup", "rb") as source:
        assert verify_backup(source, SECRET) == manifest
    assert not [item for item in tmp_path.iterdir() if item.name.startswith(".")]


def test_forgetting_a_corrected_memory_takes_its_history_with_it(mem, tmp_path):
    link_revisions(mem, "a", "b", "c", texts=["old one", "old two", "newest"])
    before = memories(backup(mem, tmp_path, "before.pdmbackup"))
    assert {key: (data["status"], data["revision"]) for key, data in before.items()} == {
        "a": ("superseded", 1), "b": ("superseded", 2), "c": ("current", 3)
    }
    assert (before["b"]["supersedes"], before["b"]["superseded_by"]) == ("a", "c")
    assert before["b"]["metadata"] == {}
    mem.delete("c")
    text = text_of(backup(mem, tmp_path))
    words = ("old one", "old two", "newest", '"a"', '"b"', '"c"')
    assert not [word for word in words if word in text]


@pytest.mark.parametrize("stored, numbered", [
    ((None, 5, 6), (1, 5, 6)),
    ((None, None, None), (1, 2, 3)),
    ((4, 4, 9), (1, 2, 3)),
])
def test_revision_numbers_are_kept_unless_they_do_not_rise(mem, tmp_path, stored, numbered):
    link_revisions(mem, "a", "b", "c", texts=["one", "two", "three"])
    for memory_id, revision in zip("abc", stored):
        record = mem._storage.list("u", include_deleted=True)
        metadata = next(item.metadata for item in record if item.id == memory_id)
        metadata.pop("revision", None)
        if revision is not None:
            metadata["revision"] = revision
        mem._storage.update(memory_id, user="u", metadata=metadata)
    found = memories(backup(mem, tmp_path))
    assert tuple(found[key]["revision"] for key in "abc") == numbered


@pytest.fixture()
def event_store(tmp_path):
    driver = EventfulSQLiteDriver(str(tmp_path / "events.db"))
    yield driver
    driver.close()


def _with_evidence(store, memory_id, name, field):
    """A memory with its own event, mention, entity, drawer, field rows and relationship."""
    event = store.save_source_event(
        SourceEventRecord(user="u", raw_reference=f"chat:{name}"), payload=name
    )
    entity = store.resolve_or_create_entity(user="u", surface_form=name, field_id=field)
    store.save(row(memory_id, f"about {name}", drawer_domain=f"drawer-{name}"))
    store.link_signature(memory_id, source_event_id=event, primary_entity_id=entity, user="u")
    mention = store.record_mention(EntityMentionRecord(
        user="u", surface_form=name, source_event_id=event, signature_id=memory_id
    ))
    store.resolve_mention(mention, entity_id=entity, method="user_confirmed")
    filed = store.file_signature_in_field(memory_id, field, user="u")
    joined = store.add_field_membership(entity, field, user="u")
    return event, entity, mention, filed, joined


def test_nothing_known_only_from_a_forgotten_memory_leaves(event_store, tmp_path):
    kept = _with_evidence(event_store, "kept", "Ann", "work")
    gone = _with_evidence(event_store, "gone", "Zelda", "secret-project")
    related = event_store.link(kept[1], gone[1], "colleague", user="u")
    nameless = event_store.record_mention(EntityMentionRecord(
        user="u", surface_form="Ben", source_event_id=kept[0]
    ))
    event_store.delete("gone", user="u")

    path = tmp_path / "b.pdmbackup"
    manifest = backup_store(event_store, path, SECRET, collections=[BackupCollection("u", "u")])
    text = text_of(path)
    for absent in (*gone, related, "Zelda", "secret-project", "gone"):
        assert absent not in text
    for present in (*kept, nameless):
        assert present in text
    assert manifest.counts["u"] == {
        "drawer": 1, "source_event": 1, "entity": 1, "memory_current": 1, "mention": 2,
        "field_membership": 1, "memory_field": 1,
    }


def test_an_entity_a_carried_one_was_merged_into_is_carried(event_store, tmp_path):
    loser = event_store.resolve_or_create_entity(user="u", surface_form="Al", field_id="work")
    survivor = event_store.resolve_or_create_entity(user="u", surface_form="Alex", field_id="w2")
    event_store.merge_entities(survivor, loser, method="user_confirmed")
    # merge_entities repoints what exists; a later link may still name the merged row
    event_store.save(row("m", "about Al"))
    event_store.link_signature("m", primary_entity_id=loser, user="u")
    path = tmp_path / "b.pdmbackup"
    backup_store(event_store, path, SECRET, collections=[BackupCollection("u", "u")])
    entities = {r.data["id"]: r.data for r in records_of(path) if r.type == "entity"}
    assert set(entities) == {loser, survivor}
    assert entities[loser]["merged_into"] == survivor


def test_references_to_what_stays_behind_are_removed_and_counted(mem, tmp_path):
    mem._storage.save(row("gone", "gone"))
    mem._storage.save(row("kept", "kept"))
    mem._storage.save(row("m", "m", metadata={
        "contrary_to": "gone", "rests_on": ["kept", "gone"], "connection_id": "conn-1"
    }))
    mem._storage.write_links("u", [LinkRow("m", "gone", "support", "UNVALIDATED", 0.5, START)])
    mem._storage.delete("gone", user="u")
    manifest = mem.backup(tmp_path / "b.pdmbackup", SECRET)
    data = memories(tmp_path / "b.pdmbackup")["m"]
    assert data["metadata"] == {"rests_on": ["kept"]}
    assert "link" not in manifest.counts["u"]
    assert manifest.omitted == {"outside_references": 3}
    assert data["validation_status"] == "UNVALIDATED"
    assert "conn-1" not in text_of(tmp_path / "b.pdmbackup")


@pytest.mark.parametrize("forgotten, status", [(False, "REOPENED"), (True, "VALIDATED")])
def test_a_left_out_support_link(tmp_path, forgotten, status):
    """A support in another collection reopens; a forgotten one is no longer a support."""
    storage = SQLiteDriver(str(tmp_path / "s.db"))
    storage.save(row("claim", "claim", user="id1", validation_status="VALIDATED"))
    owner = "id1" if forgotten else "id2"
    storage.save(row("support", "support", user=owner))
    storage.write_links(
        "id1", [LinkRow("claim", "support", "support", "VALIDATED", 0.5, START)]
    )
    if forgotten:
        storage.delete("support", user="id1")
    path = tmp_path / "b.pdmbackup"
    manifest = backup_store(
        storage, path, SECRET,
        collections=[BackupCollection("id1", "Personal"), BackupCollection("id2", "Work")],
    )
    assert not any("link" in counts for counts in manifest.counts.values())
    assert memories(path)["claim"]["validation_status"] == status


def test_odd_metadata_survives(mem, tmp_path):
    saved = mem.save("x", tags=TAGS, metadata={"half": "\ud83d", "number": float("nan")})
    # The stored JSON allows half a character; the tag index does not, so write it directly.
    mem._storage._conn().execute(
        "UPDATE pdm_signatures SET intent_tags = ? WHERE id = ?", (json.dumps(["\ud800"]), saved)
    )
    mem._storage._conn().commit()
    manifest = mem.backup(tmp_path / "b.pdmbackup", SECRET)
    (memory,) = [r for r in records_of(tmp_path / "b.pdmbackup") if r.type == "memory"]
    assert memory.data["intent_tags"] == ["\ud800"]
    assert memory.data["metadata"]["half"] == "\ud83d"
    assert memory.data["metadata"]["number"] is None
    assert manifest.omitted["non_finite_values"] == 1


def test_an_equal_coverage_gap_is_written_once(mem, tmp_path):
    mem.save("x", tags=TAGS)
    for _ in range(2):
        mem._storage.save_coverage_gap("u", "sensor", START, END)
    assert mem.backup(tmp_path / "b.pdmbackup", SECRET).counts["u"]["coverage_gap"] == 1


def test_a_selection_carries_the_gaps_of_its_claims_only(mem, tmp_path):
    mem._storage.save(row(
        "claim", "claim", direction="occurs", outcome_source="sensor", due=END
    ))
    mem._storage.save_coverage_gap("u", "sensor", START, END)
    mem._storage.save_coverage_gap("u", "unrelated", START, END)
    path = tmp_path / "b.pdmbackup"
    backup_store(
        mem._storage, path, SECRET, collections=[BackupCollection("u", "u")], scope="selection"
    )
    assert [r.data["source"] for r in records_of(path) if r.type == "coverage_gap"] == ["sensor"]


def test_a_hash_only_store_carries_hashes(tmp_path):
    with Memory(str(tmp_path / "s.db"), user="u", store_raw=False) as memory:
        memory.save("secret text", tags=TAGS)
        path = backup(memory, tmp_path)
    (data,) = memories(path).values()
    assert data["compressed_fact"] is None
    assert data["text_sha256"] == hashlib.sha256(b"secret text").hexdigest()
    assert "secret text" not in text_of(path)


def test_two_named_collections_in_one_snapshot(tmp_path):
    storage = SQLiteDriver(str(tmp_path / "s.db"))
    for user, text in (("id1", "first text"), ("id2", "second text"), ("id3", "third text")):
        storage.save(row(user + "-m", text, user=user))
    path = tmp_path / "b.pdmbackup"
    manifest = backup_store(
        storage, path, SECRET, scope="selection",
        collections=[BackupCollection("id1", "Personal"), BackupCollection("id2", "Work")],
    )
    assert manifest.counts == {
        name: {"drawer": 1, "memory_current": 1} for name in ("id1", "id2")
    }
    assert "third text" not in text_of(path)


def test_a_save_during_the_backup_is_not_in_it(mem, tmp_path, monkeypatch):
    mem._storage.save(row("one", "one"))
    other = SQLiteDriver(str(tmp_path / "s.db"))
    write = store_backup.write_backup

    def write_while_another_saves(out, secret, *, records, **options):
        def changing():
            for index, record in enumerate(records):
                yield record
                if not index:
                    other.save(row("two", "two"))
                    other.update("one", user="u", compressed_fact="changed")

        return write(out, secret, records=changing(), **options)

    monkeypatch.setattr(store_backup, "write_backup", write_while_another_saves)
    path = backup(mem, tmp_path)
    assert [data["compressed_fact"] for data in memories(path).values()] == ["one"]
    assert other.count("u") == 2
    other.close()


def test_an_existing_file_is_not_overwritten(mem, tmp_path):
    (tmp_path / "b.pdmbackup").write_bytes(b"keep")
    with pytest.raises(DestinationError):
        mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert (tmp_path / "b.pdmbackup").read_bytes() == b"keep"


def test_a_file_that_appears_while_writing_is_not_overwritten(mem, tmp_path, monkeypatch):
    mem.save("x", tags=TAGS)
    verify = store_backup.verify_backup

    def appear_then_verify(source, secret):
        (tmp_path / "b.pdmbackup").write_bytes(b"theirs")
        return verify(source, secret)

    monkeypatch.setattr(store_backup, "verify_backup", appear_then_verify)
    with pytest.raises(DestinationError):
        mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert (tmp_path / "b.pdmbackup").read_bytes() == b"theirs"
    assert not [item for item in tmp_path.iterdir() if ".writing-" in item.name]


@pytest.mark.parametrize("where", ["write_backup", "verify_backup", "move_into_place"])
@pytest.mark.parametrize("error", [OSError(28, "full"), KeyboardInterrupt(), OddError()])
def test_a_failure_leaves_no_file(mem, tmp_path, monkeypatch, where, error):
    mem.save("x", tags=TAGS)

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(store_backup, where, fail)
    target = tmp_path / "out"
    target.mkdir()
    with pytest.raises(type(error)) as caught:
        mem.backup(target / "b.pdmbackup", SECRET)
    assert caught.value is error
    assert list(target.iterdir()) == []


def test_a_cloud_or_custom_store_is_refused(tmp_path):
    cloud = CloudDriver.__new__(CloudDriver)  # no network: only the missing method matters
    for storage in (cloud, object()):
        with pytest.raises(BackupSourceError):
            backup_store(
                storage, tmp_path / "b.pdmbackup", SECRET,
                collections=[BackupCollection("u", "u")],
            )
    assert list(tmp_path.iterdir()) == []


def test_an_earlier_revisions_key_is_kept_without_breaking_the_rule(mem, tmp_path):
    link_revisions(mem, "a", "b", texts=["old one", "newest"])
    mem.save("no key to speak of", tags=TAGS, idempotency_key="")
    conn = mem._storage._conn()
    conn.execute("UPDATE pdm_signatures SET idempotency_key = 'first-key' WHERE id = 'a'")
    conn.execute("UPDATE pdm_signatures SET idempotency_key = 'last-key' WHERE id = 'b'")
    conn.commit()
    written = backup(mem, tmp_path)
    found = memories(written)
    assert found["a"]["idempotency_key"] is None
    assert found["a"]["extra"] == {"pdm-memory": {"idempotency_key": "first-key"}}
    assert found["b"]["idempotency_key"] == "last-key"
    assert [data["idempotency_key"] for data in found.values()].count("") == 0

    with prepare_restore(written, SECRET, tmp_path / "copy.db") as prepared:
        prepared.commit()
    with Memory(str(tmp_path / "copy.db"), user="u") as copy:
        again = memories(backup(copy, tmp_path, "again.pdmbackup"))
    assert again == found


def test_mentions_made_identical_by_a_cleared_event_are_merged(tmp_path):
    driver = EventfulSQLiteDriver(str(tmp_path / "s.db"))
    driver.save(row("m", "the jar is green"))
    for mention_id, event_id in (("m1", "gone-1"), ("m2", "gone-2")):
        driver.record_mention(EntityMentionRecord(
            id=mention_id, user="u", surface_form="Alex", signature_id="m",
            source_event_id=event_id,
        ))
    target = tmp_path / "b.pdmbackup"
    manifest = backup_store(driver, target, SECRET, collections=[BackupCollection("u", "u")])
    driver.close()
    assert manifest.counts["u"]["mention"] == 1
    assert manifest.omitted["duplicate_mentions"] == 1
    with prepare_restore(target, SECRET, tmp_path / "copy.db") as prepared:
        prepared.commit()


def test_the_resolved_one_of_two_merged_mentions_is_kept(tmp_path):
    driver = EventfulSQLiteDriver(str(tmp_path / "s.db"))
    driver.save(row("m", "the jar is green"))
    entity_id = driver.resolve_or_create_entity(user="u", surface_form="Alex", field_id="work")
    for mention_id, event_id, entity in (("m1", "gone-1", None), ("m2", "gone-2", entity_id)):
        driver.record_mention(EntityMentionRecord(
            id=mention_id, user="u", surface_form="Alex", signature_id="m",
            source_event_id=event_id, entity_id=entity,
        ))
    target = tmp_path / "b.pdmbackup"
    backup_store(driver, target, SECRET, collections=[BackupCollection("u", "u")])
    driver.close()
    kept = [r.data for r in records_of(target) if r.type == "mention"]
    assert [(data["id"], data["entity_id"]) for data in kept] == [("m2", entity_id)]


@pytest.mark.parametrize("value", [1, "draft 2", 0, 2.5])
def test_a_callers_own_revision_key_is_counted_when_it_cannot_be_carried(mem, tmp_path, value):
    mem.save("fact", tags=TAGS, metadata={"revision": value})
    manifest = mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert manifest.omitted["metadata_revision"] == 1


def test_a_revision_number_that_comes_back_is_not_counted(mem, tmp_path):
    mem.save("fact", tags=TAGS, metadata={"revision": 4})
    link_revisions(mem, "a", "b", texts=["old one", "newest"])
    manifest = mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert "metadata_revision" not in manifest.omitted


def test_a_file_that_reads_back_differently_is_not_offered(mem, tmp_path, monkeypatch):
    real = store_backup.write_backup

    def misreporting(*args, **kwargs):
        return dataclasses.replace(real(*args, **kwargs), omitted={"something": 1})

    mem.save("fact", tags=TAGS)
    monkeypatch.setattr(store_backup, "write_backup", misreporting)
    with pytest.raises(InvalidBackupError, match="does not read back"):
        mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert not list(tmp_path.glob("*b.pdmbackup*"))


def test_the_same_coverage_gap_in_two_collections_is_two_rows(tmp_path):
    driver = SQLiteDriver(str(tmp_path / "s.db"))
    for user in ("u", "v"):
        driver.save_coverage_gap(user, "sensor", START, END)
    manifest = backup_store(
        driver, tmp_path / "b.pdmbackup", SECRET,
        collections=[BackupCollection("u", "u"), BackupCollection("v", "v")],
    )
    driver.close()
    assert manifest.counts == {"u": {"coverage_gap": 1}, "v": {"coverage_gap": 1}}


def test_an_earlier_revision_that_is_not_there_is_counted(mem, tmp_path):
    mem.save("fact", tags=TAGS, metadata={"supersedes": "not-in-the-store"})
    manifest = mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert manifest.omitted == {"outside_references": 1}


@pytest.mark.parametrize("column", [
    "p_magnitude", "t_persistence", "phase_privilege", "decay_rate", "urgency_rate",
])
def test_an_infinite_number_names_the_memory_and_changes_nothing(mem, tmp_path, column):
    mem._storage.save(row("odd-one", "the combination is 4711"))
    conn = mem._storage._conn()
    conn.execute(f"UPDATE pdm_signatures SET {column} = 9e999 WHERE id = 'odd-one'")
    conn.commit()
    with pytest.raises(BackupSourceError) as caught:
        mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert "odd-one" in str(caught.value) and column in str(caught.value)
    assert "4711" not in str(caught.value)
    assert not list(tmp_path.glob("*b.pdmbackup*"))
    kept = conn.execute(f"SELECT {column} FROM pdm_signatures WHERE id = 'odd-one'").fetchone()
    assert kept[0] == float("inf")


def test_a_leftover_open_transaction_is_a_source_error(mem, tmp_path):
    mem.save("fact", tags=TAGS)
    conn = mem._storage._conn()
    conn.execute("UPDATE pdm_signatures SET retrieval_count = 1")
    assert conn.in_transaction
    with pytest.raises(BackupSourceError, match="open transaction"):
        mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert conn.in_transaction and not list(tmp_path.glob("*b.pdmbackup*"))
    conn.rollback()


@pytest.mark.parametrize("depth", [3_000, 200_000])
def test_deeply_nested_metadata_names_the_memory(mem, tmp_path, depth):
    mem._storage.save(row("deep-one", "fact"))
    conn = mem._storage._conn()
    conn.execute(
        "UPDATE pdm_signatures SET metadata = ?",
        ('{"k": ' + "[" * depth + "]" * depth + "}",),
    )
    conn.commit()
    with pytest.raises(BackupSourceError, match="deep-one"):
        mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert not list(tmp_path.glob("*b.pdmbackup*"))


def test_an_unreadable_end_time_stops_the_backup_rather_than_vanishing(tmp_path):
    driver = EventfulSQLiteDriver(str(tmp_path / "s.db"))
    driver.save(row("m", "the jar is green"))
    driver.file_signature_in_field(user="u", signature_id="m", field_id="work")
    driver._conn().execute(
        "UPDATE pdm_signature_field_memberships SET valid_to = '2026-01-01T00:00:00+24:00'"
    )
    driver._conn().commit()
    with pytest.raises(InvalidBackupError, match="valid_to"):
        backup_store(
            driver, tmp_path / "b.pdmbackup", SECRET, collections=[BackupCollection("u", "u")]
        )
    driver.close()
