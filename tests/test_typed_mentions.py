"""A name has a type, and the type is part of what makes an identity."""

import sqlite3
import threading

import pytest

from pdm_memory.core.signature import SignatureRecord
from pdm_memory.io.backup import BackupCollection
from pdm_memory.io.recovery_secret import new_recovery_secret
from pdm_memory.io.restore import prepare_restore
from pdm_memory.io.store_backup import backup_store
from pdm_memory.storage.event_sync import EventSync
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver
from pdm_memory.storage.events import ENTITY_TYPES, EntityMentionRecord, SourceEventRecord

INDEX = "idx_pdm_entities_origin"
OLD_INDEX = "CREATE UNIQUE INDEX idx_pdm_entities_origin ON pdm_entities (user, canonical_norm, origin_field_id)"


@pytest.fixture()
def store(tmp_path):
    driver = EventfulSQLiteDriver(db_path=str(tmp_path / "app.db"))
    yield driver
    driver.close()


def resolve(store, name, entity_type="person", field_id="work", user="u"):
    return store.resolve_or_create_entity(
        user=user, surface_form=name, field_id=field_id, entity_type=entity_type
    )


def index_columns(path):
    conn = sqlite3.connect(path)
    try:
        return [row[2] for row in conn.execute(f"PRAGMA index_info({INDEX})")]
    finally:
        conn.close()


def make_old_store(path):
    first = EventfulSQLiteDriver(db_path=str(path))
    apple = resolve(first, "Apple", "organization")
    first.close()
    conn = sqlite3.connect(path)
    conn.execute(f"DROP INDEX {INDEX}")
    conn.execute(OLD_INDEX)
    conn.commit()
    conn.close()
    return apple


def test_the_six_types():
    assert ENTITY_TYPES == {"person", "organization", "project", "place", "artifact", "other"}


def test_one_name_with_two_types_is_two_identities(store):
    organization = resolve(store, "Apple", "organization")
    artifact = resolve(store, "Apple", "artifact")
    assert organization != artifact
    assert resolve(store, "apple", "organization") == organization
    assert {
        store.get_entity(organization).entity_type,
        store.get_entity(artifact).entity_type,
    } == {"organization", "artifact"}


def test_no_type_means_person(store):
    organization = resolve(store, "Acme", "organization")
    assert store.get_entity(resolve(store, "Acme")).entity_type == "person"
    assert resolve(store, "Acme") != organization


def test_a_type_merged_into_another_resolves_to_the_survivor(store):
    person, organization = resolve(store, "Acme"), resolve(store, "Acme", "organization")
    store.merge_entities(organization, person, method="user_confirmed")
    assert resolve(store, "Acme") == organization


def test_two_threads_naming_two_types_make_two_identities(store):
    barrier = threading.Barrier(8)
    errors = []

    def work(entity_type):
        try:
            barrier.wait()
            resolve(store, "Apple", entity_type)
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [
        threading.Thread(target=work, args=(("organization", "artifact")[number % 2],))
        for number in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(store.list_entities(user="u")) == 2


def test_an_old_store_gets_the_new_index(tmp_path):
    path = tmp_path / "old.db"
    apple = make_old_store(path)
    assert index_columns(path) == ["user", "canonical_norm", "origin_field_id"]
    store = EventfulSQLiteDriver(db_path=str(path))
    try:
        assert index_columns(path) == [
            "user", "canonical_norm", "origin_field_id", "entity_type",
        ]
        assert resolve(store, "Apple", "organization") == apple
        assert resolve(store, "Apple", "artifact") != apple
    finally:
        store.close()


def test_two_openers_upgrade_an_old_store_once(tmp_path):
    path = tmp_path / "old.db"
    make_old_store(path)
    barrier = threading.Barrier(2)
    errors = []

    def open_it():
        try:
            barrier.wait()
            EventfulSQLiteDriver(db_path=str(path)).close()
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=open_it) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert index_columns(path)[-1] == "entity_type"


def test_an_older_sdk_can_still_open_the_store(store, tmp_path):
    resolve(store, "Apple", "organization")
    resolve(store, "Apple", "artifact")
    assert len(store.list_entities(user="u")) == 2
    conn = store._conn()
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_pdm_entities_origin "
        "ON pdm_entities (user, canonical_norm, origin_field_id)"
    )
    conn.commit()


def test_sync_keeps_two_types_apart(store, tmp_path):
    resolve(store, "Apple", "organization")
    resolve(store, "Apple", "artifact")
    far = EventfulSQLiteDriver(db_path=str(tmp_path / "far.db"))
    try:
        EventSync(store, far).sync(user="u")
        assert {entity.entity_type for entity in far.list_entities(user="u")} == {
            "organization", "artifact",
        }
    finally:
        far.close()


def _two_types_with_evidence(driver):
    for entity_type in ("organization", "artifact"):
        event = driver.save_source_event(
            SourceEventRecord(user="u", raw_reference=f"chat:{entity_type}"),
            payload=entity_type,
        )
        entity = resolve(driver, "Apple", entity_type)
        memory_id = f"fact-{entity_type}"
        driver.save(_row(memory_id))
        driver.link_signature(memory_id, source_event_id=event, primary_entity_id=entity, user="u")
        mention = driver.record_mention(EntityMentionRecord(
            user="u", surface_form="Apple", source_event_id=event, signature_id=memory_id
        ))
        driver.resolve_mention(mention, entity_id=entity, method="user_confirmed")


def _row(memory_id):
    return SignatureRecord(
        id=memory_id, user="u", compressed_fact=f"about {memory_id}",
        intent_tags=["one", "two", "three"],
    )


def _backup_then_restore(driver, tmp_path):
    secret = new_recovery_secret()
    target = tmp_path / "x.pdmbackup"
    backup_store(driver, target, secret, collections=[BackupCollection("u", "u")])
    with prepare_restore(target, secret, tmp_path / "copy.db", user="u") as prepared:
        prepared.commit()
    copy = EventfulSQLiteDriver(db_path=str(tmp_path / "copy.db"))
    try:
        return sorted(
            (entity.canonical_name, entity.entity_type) for entity in copy.list_entities(user="u")
        )
    finally:
        copy.close()


def test_a_backup_with_two_types_restores(store, tmp_path):
    _two_types_with_evidence(store)
    assert _backup_then_restore(store, tmp_path) == [
        ("Apple", "artifact"), ("Apple", "organization"),
    ]


def test_a_backup_with_two_types_restores_from_an_encrypted_store(tmp_path):
    pytest.importorskip("sqlcipher3")
    from pdm_memory.storage.portable_driver import PortableSQLiteDriver, open_connection

    path = tmp_path / "memory.pdmstore"
    driver = PortableSQLiteDriver(str(path), open_connection(path, b"\x11" * 32, mode="rwc"))
    try:
        _two_types_with_evidence(driver)
        assert _backup_then_restore(driver, tmp_path) == [
            ("Apple", "artifact"), ("Apple", "organization"),
        ]
    finally:
        driver.close()
