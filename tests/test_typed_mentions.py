"""A name has a type, and the type is part of what makes an identity."""

import sqlite3
import threading
from types import SimpleNamespace

import pytest

from pdm_memory import Memory
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.event_log import EventLog
from pdm_memory.io.backup import BackupCollection
from pdm_memory.io.recovery_secret import new_recovery_secret
from pdm_memory.io.restore import prepare_restore
from pdm_memory.io.store_backup import backup_store
from pdm_memory.storage import events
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


def test_a_failed_index_upgrade_reports_its_own_error():
    class LostTransaction:
        """SQLite ends the transaction itself after some errors, such as a full disk."""

        in_transaction = False

        def execute(self, statement):
            if statement.startswith("PRAGMA"):
                return SimpleNamespace(fetchall=list)
            if statement.startswith("CREATE"):
                raise sqlite3.OperationalError("disk is full")
            if statement == "ROLLBACK":
                raise sqlite3.OperationalError("no transaction is active")

    with pytest.raises(sqlite3.OperationalError, match="disk is full"):
        events._upgrade_origin_index_sqlite(LostTransaction())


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


# ---------------------------------------------------------------------------
# Local ingest and mention
# ---------------------------------------------------------------------------


@pytest.fixture()
def log(store):
    return EventLog(Memory(user="u", storage=store))


def ingest(log, facts, reference="m:1", field_id="work"):
    return log.ingest(
        event=log.event(raw_reference=reference), payload="p", field_id=field_id, facts=facts
    )


def counts(store):
    return (
        len(store.list_entities(user="u")),
        len(list(store.iter_mentions(user="u"))),
        len(store.list(user="u")),
        len(store.list_source_events(user="u")),
    )


ACME = {"name": "Acme", "entity_type": "organization"}
RIGA = {"name": "Riga", "entity_type": "place"}


def test_a_fact_names_an_organization_and_a_place(log, store):
    out = ingest(log, [{"text": "Acme opened a plant in Riga", "about": [ACME, RIGA]}])
    acme, riga = out["fact_entity_ids"][0]
    assert [store.get_entity(i).entity_type for i in (acme, riga)] == ["organization", "place"]
    assert out["entity_ids"] == {"Acme": acme, "Riga": riga}
    mentions = {m.surface_form: m for m in store.iter_mentions(user="u")}
    assert mentions["Acme"].entity_id == acme and mentions["Riga"].entity_id == riga
    assert {m.signature_id for m in mentions.values()} == {out["signature_ids"][0]}
    assert [r.id for r in log.about(acme)] == out["signature_ids"]  # the main subject
    assert log.about(riga) == []


def test_a_plain_name_is_one_person_and_one_mention(log, store):
    out = ingest(log, [{"text": "Alex owns it", "about": "Alex"}])
    assert set(out) == {
        "source_event_id", "signature_ids", "signatures_reused", "entity_ids",
        "deduplicated",
    }
    (entity_id,) = out["entity_ids"].values()
    assert list(out["entity_ids"]) == ["Alex"]
    assert out["signatures_reused"] == 0 and out["deduplicated"] is False
    assert store.get_entity(entity_id).entity_type == "person"
    assert len(list(store.iter_mentions(user="u"))) == 1


def test_the_same_event_saved_twice_adds_nothing(log, store):
    facts = [{"text": "Acme opened a plant in Riga", "about": [ACME, RIGA]}]
    first = ingest(log, facts)
    before = counts(store)
    second = ingest(log, facts)
    assert counts(store) == before
    assert second["fact_entity_ids"] == first["fact_entity_ids"]
    assert second["deduplicated"] is True


def test_one_name_with_two_types_in_two_facts_is_two_ids(log):
    out = ingest(log, [
        {"text": "Apple sells phones", "about": {"name": "Apple", "entity_type": "organization"}},
        {"text": "The apple is ripe", "about": {"name": "Apple", "entity_type": "artifact"}},
    ])
    (first,), (second,) = out["fact_entity_ids"]
    assert first != second


def test_two_spellings_of_one_name_are_two_mentions_and_one_identity(log, store):
    out = ingest(log, [{"text": "Acme and ACME", "about": ("Acme", {"name": "ACME"})}])
    assert len(set(out["fact_entity_ids"][0])) == 1 and len(out["fact_entity_ids"][0]) == 2
    assert sorted(m.surface_form for m in store.iter_mentions(user="u")) == ["ACME", "Acme"]
    assert len(store.list_entities(user="u")) == 1


def test_an_exact_repeat_of_a_name_is_one_mention(log, store):
    out = ingest(log, [{"text": "Alex twice", "about": ["Alex", "Alex", {"name": "Alex"}]}])
    assert len(out["fact_entity_ids"][0]) == 1
    assert len(list(store.iter_mentions(user="u"))) == 1


@pytest.mark.parametrize("about", [None, ""])
def test_no_name_means_no_mention_and_no_per_fact_key(log, store, about):
    out = ingest(log, [{"text": "nobody here", "about": about}])
    assert "fact_entity_ids" not in out and out["entity_ids"] == {}
    assert list(store.iter_mentions(user="u")) == []


def test_an_empty_list_means_no_mention_but_has_the_per_fact_key(log, store):
    out = ingest(log, [{"text": "nobody here", "about": []}])
    assert out["fact_entity_ids"] == [[]] and out["entity_ids"] == {}
    assert list(store.iter_mentions(user="u")) == []


def test_only_plain_names_return_exactly_the_old_keys(log):
    out = ingest(log, [{"text": "one", "about": "Alex"}, {"text": "two"}])
    assert "fact_entity_ids" not in out


def test_a_plain_name_and_a_list_return_the_per_fact_key_for_both(log):
    out = ingest(log, [{"text": "one", "about": "Alex"}, {"text": "two", "about": [ACME]}])
    assert len(out["fact_entity_ids"]) == 2
    assert all(len(ids) == 1 for ids in out["fact_entity_ids"])


BAD_ABOUT = [
    {"name": "Acme", "entity_type": "company"},
    {"name": "Acme", "entity_type": None},
    {"name": "Acme", "entity_type": ["place"]},
    {"entity_type": "place"},
    {"name": "  "},
    {"name": "Acme", "type": "place"},
    42,
    [["Acme"]],
    ["Acme", {"name": "acme", "entity_type": "organization"}],
    [{"name": "Acme", "entity_type": "organization"}, {"name": "acme"}],
    ["Acme", 7],
]


@pytest.mark.parametrize("about", BAD_ABOUT)
def test_a_bad_name_is_refused_before_anything_is_written(log, store, about):
    before = counts(store)
    facts = [{"text": "fine fact one", "about": "Alex"}, {"text": "secret text 99", "about": about}]
    with pytest.raises(ValueError, match=r"facts\[1\]") as caught:
        ingest(log, facts)
    assert "secret text 99" not in str(caught.value)
    assert counts(store) == before


def test_facts_given_as_a_generator_are_all_saved(log):
    out = ingest(log, ({"text": text, "about": "Alex"} for text in ("fact one", "fact two")))
    assert len(out["signature_ids"]) == 2


def test_a_fact_on_file_from_an_earlier_event_keeps_its_main_subject(log, store):
    first = ingest(log, [{"text": "Acme opened a plant", "about": ACME}], reference="m:1")
    second = ingest(log, [{"text": "Acme opened a plant", "about": [RIGA, ACME]}], reference="m:2")
    assert second["signatures_reused"] == 1
    riga, acme = second["fact_entity_ids"][0]
    assert acme == first["fact_entity_ids"][0][0]
    assert [r.id for r in log.about(acme)] == first["signature_ids"]
    assert log.about(riga) == []
    assert len(list(store.iter_mentions(user="u"))) == 3


def test_a_corrected_type_makes_a_second_identity_the_mention_follows(log, store):
    old = ingest(log, [{"text": "Mercury leads", "about": {"name": "Mercury"}}])
    new = ingest(log, [{"text": "Mercury leads", "about": {"name": "Mercury", "entity_type": "place"}}])
    ((old_id,),), ((new_id,),) = old["fact_entity_ids"], new["fact_entity_ids"]
    assert old_id != new_id
    (mention,) = list(store.iter_mentions(user="u"))
    assert mention.entity_id == new_id
    assert [r.id for r in log.about(old_id)] == old["signature_ids"]
    log.merge(new_id, old_id)
    assert [r.id for r in log.about(new_id)] == old["signature_ids"]


def test_a_confirmed_mention_keeps_its_identity_when_saved_again(log, store):
    facts = [{"text": "Mercury leads", "about": {"name": "Mercury", "entity_type": "place"}}]
    out = ingest(log, facts)
    other = resolve(store, "Mercury", "project", field_id="elsewhere")
    (mention,) = list(store.iter_mentions(user="u"))
    log.confirm(mention.id, other)
    ingest(log, facts)
    (again,) = list(store.iter_mentions(user="u"))
    assert again.entity_id == other != out["fact_entity_ids"][0][0]


def test_mention_takes_a_type(log, store):
    entity_id = log.mention("Acme", field_id="work", entity_type="organization")
    assert store.get_entity(entity_id).entity_type == "organization"


def test_mention_refuses_an_unknown_type_and_writes_nothing(log, store):
    with pytest.raises(ValueError, match="entity_type"):
        log.mention("Acme", field_id="work", entity_type="company")
    assert counts(store) == (0, 0, 0, 0)


def test_an_unresolved_mention_cannot_keep_a_type(log, store):
    with pytest.raises(ValueError, match="entity_type"):
        log.mention("Acme", entity_type="organization", resolve=False)
    assert list(store.iter_mentions(user="u")) == []
    assert log.mention("Acme", resolve=False) is None
    assert len(list(store.iter_mentions(user="u"))) == 1


# ---------------------------------------------------------------------------
# The field comes before the candidate limit
# ---------------------------------------------------------------------------


def save_filed(log, store, text, field_id, pressure, *, tags=("valve",)):
    memory_id = log._memory.save(
        text, tags=list(tags), p_magnitude=pressure, dedupe=False
    )
    if field_id:
        store.file_signature_in_field(memory_id, field_id, user="u")
    return memory_id


def test_list_for_field_returns_this_field_and_unfiled_facts_only(log, store):
    here = save_filed(log, store, "valve one here", "small", 50)
    nowhere = save_filed(log, store, "valve two nowhere", "", 40)
    save_filed(log, store, "valve three elsewhere", "big", 90)
    found = store.list_for_field("small", user="u")
    assert [record.id for record in found] == [here, nowhere]


def test_list_for_field_follows_the_instant(log, store):
    memory_id = save_filed(log, store, "valve one here", "", 50)
    store.file_signature_in_field(
        memory_id, "small", "2020-01-01T00:00:00+00:00", "2030-01-01T00:00:00+00:00", user="u"
    )
    during, after = "2029-06-01T00:00:00+00:00", "2031-01-01T00:00:00+00:00"
    assert [r.id for r in store.list_for_field("small", during, user="u")] == [memory_id]
    assert store.list_for_field("other", during, user="u") == []
    # After the end the fact is filed nowhere, so any field may see it.
    assert [r.id for r in store.list_for_field("other", after, user="u")] == [memory_id]


def test_list_for_field_pages_over_equal_strength_without_loss_or_repeat(log, store):
    ids = {save_filed(log, store, f"valve number {number}", "small", 50) for number in range(11)}
    seen, cursor = [], None
    while True:
        page = store.list_for_field("small", user="u", limit=4, cursor_id=cursor)
        seen += [record.id for record in page]
        if len(page) < 4:
            break
        cursor = page[-1].id
    assert len(seen) == len(set(seen)) == 11 and set(seen) == ids


def test_list_for_field_filters_by_pressure_tags_and_deletion(log, store):
    keep = save_filed(log, store, "valve keep", "small", 60, tags=("valve",))
    save_filed(log, store, "weak valve", "small", 5, tags=("valve",))
    save_filed(log, store, "pump other", "small", 60, tags=("pump",))
    gone = save_filed(log, store, "valve gone", "small", 60, tags=("valve",))
    store.delete(gone, user="u")
    found = store.list_for_field("small", user="u", min_pressure=10, tag_any=["valve"])
    assert [record.id for record in found] == [keep]


def test_a_small_field_is_not_crowded_out_by_a_big_one(log, store):
    for number in range(40):
        save_filed(log, store, f"valve reading {number} in the plant", "big", 90)
    wanted = save_filed(log, store, "valve in the small field is stuck", "small", 60)
    hits = log.recall("which valve is stuck", k=3, field="small", candidate_limit=20)
    assert [hit.id for hit in hits] == [wanted]


def test_recall_reads_on_when_a_whole_page_is_out_of_scope(log, store):
    """600 unfiled facts about someone in another field: more than one page of 500."""
    outsider = resolve(store, "Alex", field_id="big")
    log.add_field_membership(outsider, "big")
    with store.transaction():
        for number in range(600):
            memory_id = save_filed(log, store, f"valve reading {number}", "", 90)
            store.link_signature(memory_id, primary_entity_id=outsider, user="u")
    wanted = save_filed(log, store, "valve in the small field is stuck", "small", 60)
    hits = log.recall("which valve is stuck", k=3, field="small", candidate_limit=20)
    assert [hit.id for hit in hits] == [wanted]


def test_weak_matches_stay_when_stronger_facts_fill_the_limit(log, store):
    weak = {
        save_filed(log, store, f"valve number {number} is stuck", "small", 40)
        for number in range(3)
    }
    for number in range(30):
        save_filed(log, store, f"lunch menu {number}", "small", 90, tags=("lunch",))
    hits = log.recall("which valve is stuck", k=5, field="small", candidate_limit=20)
    assert weak <= {hit.id for hit in hits}


def test_only_the_main_subject_brings_an_unfiled_fact_into_a_field(log, store):
    acme, riga = resolve(store, "Acme", "organization"), resolve(store, "Riga", "place")
    log.add_field_membership(acme, "big")
    log.add_field_membership(riga, "small")
    out = log.ingest(
        event=log.event(raw_reference="m:1"),
        payload="p",
        facts=[{"text": "Acme opened a plant in Riga", "tags": ["plant"]}],
    )
    (fact,) = out["signature_ids"]
    log.mention("Riga", field_id="work", signature_id=fact, entity_type="place")
    store.link_signature(fact, primary_entity_id=acme, user="u")
    assert log.recall("which plant opened", field="small") == []
    assert [hit.id for hit in log.recall("which plant opened", field="big")] == [fact]


def test_a_question_without_usable_words_still_applies_the_field(log, store):
    save_filed(log, store, "valve in the big field", "big", 90)
    wanted = save_filed(log, store, "valve in the small field", "small", 60)
    hits = log.recall("the a of", k=5, field="small", candidate_limit=20)
    assert [hit.id for hit in hits] == [wanted]


def test_a_zero_candidate_limit_gives_an_empty_list(log, store):
    save_filed(log, store, "valve in the small field", "small", 60)
    assert log.recall("valve", k=5, field="small", candidate_limit=0) == []


def test_recall_on_a_cloud_store_is_refused(log):
    log._cloud_events = True
    with pytest.raises(RuntimeError, match="local"):
        log.recall("valve", field="small")
