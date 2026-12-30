"""The store folder: create, open, use and close."""

import asyncio
import contextlib
import errno
import hashlib
import io
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid

import pytest

pytest.importorskip("sqlcipher3")

from pdm_memory import Memory
from pdm_memory.storage import portable
from pdm_memory.storage.drive_policy import DriveFacts
from pdm_memory.storage.portable import (
    create_store,
    new_memory_key,
    open_store,
    read_store_id,
)
from pdm_memory.storage.portable_errors import (
    DiskFullError,
    DriveUnsafeError,
    KeyMistypedError,
    NotSavedError,
    SaveUncertainError,
    StoreDamagedError,
    StoreExistsError,
    StoreInUseError,
    StoreMissingError,
    StoreNewerError,
    StoreOlderCopyError,
    UnknownCollectionError,
    WrongKeyError,
    WrongStoreError,
)

KEY = "PDMKEY-0123-4567-89AB-CDEF-GHJK-MNPQ-RS4S"

THIS_VERSION = portable.STORE_SCHEMA_VERSION
NEXT_VERSION = THIS_VERSION + 1

# SHA-256 of the schema of a new store, by STORE_SCHEMA_VERSION.
SCHEMA_FINGERPRINTS = {
    1: "1d88fd7dea8d27181f913bdbcc16247daaecc175ca48026bf15a20e14bca0bcb",
    2: "d1d7f7ac6757f8e3fa4e404eb131550b312f4be9ee744bd6b1e1eea678d3cee9",
    3: "ad5d7cafdaa4de2f29040718bc01876bb2421d831385b59f1b7eca376cefdd86",
    4: "ee009ba15846d6f32751af5b17c5773815a8f15014e100e213dae41b372fe281",
}


@pytest.fixture()
def store_folder(tmp_path):
    folder = tmp_path / "PDM Memory"
    create_store(folder, KEY)
    return folder


def contents(folder):
    return {path.name: path.read_bytes() for path in sorted(folder.iterdir())}


def test_a_new_memory_key_is_a_memory_key():
    assert (
        new_memory_key().startswith("PDMKEY-") and new_memory_key() != new_memory_key()
    )


@pytest.mark.parametrize("name", ["PDM Memory", "Mémoire #1 100%"])
def test_a_new_store_has_two_files_and_no_names(tmp_path, name):
    store_id = create_store(tmp_path / name, KEY, collection="Family")
    assert sorted(path.name for path in (tmp_path / name).iterdir()) == [
        "memory.pdmstore",
        "store.json",
    ]
    assert json.loads((tmp_path / name / "store.json").read_text("utf-8")) == {
        "format": "pdm-store",
        "version": 1,
        "store_id": str(store_id),
    }
    assert read_store_id(tmp_path / name) == store_id
    assert b"Family" not in (tmp_path / name / "memory.pdmstore").read_bytes()
    assert os.listdir(tmp_path) == [name]


def test_an_empty_folder_becomes_a_store(tmp_path):
    (tmp_path / "empty").mkdir()
    create_store(tmp_path / "empty", KEY)
    assert read_store_id(tmp_path / "empty")


def test_create_never_touches_a_folder_with_something_in_it(tmp_path, store_folder):
    other = tmp_path / "other"
    other.mkdir()
    (other / "holiday.jpg").write_bytes(b"not ours")
    for folder in (other, store_folder, other / "holiday.jpg"):
        before = contents(folder) if folder.is_dir() else folder.read_bytes()
        with pytest.raises(StoreExistsError):
            create_store(folder, KEY)
        assert (contents(folder) if folder.is_dir() else folder.read_bytes()) == before


def test_a_mistyped_key_creates_nothing(tmp_path):
    with pytest.raises(KeyMistypedError):
        create_store(tmp_path / "s", KEY[:-1])
    assert os.listdir(tmp_path) == []


def test_a_blank_collection_name_creates_nothing(tmp_path):
    with pytest.raises(ValueError):
        create_store(tmp_path / "s", KEY, collection="  ")
    assert os.listdir(tmp_path) == []


def test_a_refused_drive_creates_nothing(tmp_path):
    with pytest.raises(DriveUnsafeError, match="network"):
        create_store(tmp_path / "s", KEY, drive_facts=DriveFacts(kind="network"))
    assert os.listdir(tmp_path) == []


def test_a_failure_halfway_leaves_nothing(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("the drive went away")

    monkeypatch.setattr(os, "replace", fail)
    monkeypatch.setattr(os, "rename", fail)
    with pytest.raises(NotSavedError):
        create_store(tmp_path / "s", KEY)
    assert os.listdir(tmp_path) == []


def test_a_missing_parent_folder_is_a_store_error(tmp_path):
    with pytest.raises(StoreMissingError):
        create_store(tmp_path / "no" / "s", KEY)
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        (errno.EACCES, DriveUnsafeError),
        (errno.EROFS, DriveUnsafeError),
        (errno.ENOSPC, DiskFullError),
        (errno.EIO, StoreMissingError),
    ],
)
def test_a_folder_that_cannot_be_made_is_a_store_error(
    tmp_path, monkeypatch, code, kind
):
    def refuse(*args, **kwargs):
        raise OSError(code, "refused")

    monkeypatch.setattr(os, "mkdir", refuse)
    with pytest.raises(kind):
        create_store(tmp_path / "s", KEY)


def test_a_link_is_not_made_into_a_store(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    with pytest.raises(StoreExistsError):
        create_store(tmp_path / "link", KEY)
    assert (tmp_path / "link").is_symlink() and os.listdir(tmp_path / "real") == []


def test_a_rename_that_fails_leaves_the_empty_folder(tmp_path, monkeypatch):
    def refuse(*args):
        raise PermissionError(errno.EACCES, "in use")

    (tmp_path / "mine").mkdir()
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(DriveUnsafeError):
        create_store(tmp_path / "mine", KEY)
    assert os.listdir(tmp_path) == ["mine"] and os.listdir(tmp_path / "mine") == []


@pytest.mark.parametrize("name", ["store.json", "memory.pdmstore"])
def test_no_permission_is_not_reported_as_missing(store_folder, monkeypatch, name):
    real_stat, real_open = os.stat, open

    def refuse(path):
        if str(path).endswith(name):
            raise PermissionError(errno.EACCES, "denied")

    def stat(path, *args, **kwargs):
        refuse(path)
        return real_stat(path, *args, **kwargs)

    def opened(path, *args, **kwargs):
        refuse(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr("builtins.open", opened)
    monkeypatch.setattr(io, "open", opened)
    with pytest.raises(DriveUnsafeError):
        open_store(store_folder, KEY)


@pytest.mark.parametrize(
    ("path", "network"),
    [
        (r"\\server\share\PDM Memory", True),
        ("//server/share/PDM Memory", True),
        (r"\\?\UNC\server\share", True),
        (r"\\?\C:\PDM Memory", False),
        (r"E:\PDM Memory", False),
    ],
)
def test_a_network_path_is_recognised(path, network):
    assert portable._is_network_path(path) is network


@pytest.mark.skipif(sys.platform != "win32", reason="Windows network paths")
def test_a_network_path_is_refused_without_drive_facts():
    for call in (create_store, open_store):
        with pytest.raises(DriveUnsafeError, match="network"):
            call(r"\\localhost\no-such-share\PDM Memory", KEY)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        '{"format": "pdm-store", "version": 1}',
        '{"format": "pdm-store", "version": 2, "store_id": "00000000-0000-4000-8000-000000000001"}',
        '{"format": "pdm-store", "version": true, "store_id": "00000000-0000-4000-8000-000000000001"}',
        '{"format": "pdm-store", "version": 1, "store_id": "nonsense"}',
        (
            '{"format": "pdm-store", "version": 1, "name": "x",'
            ' "store_id": "00000000-0000-4000-8000-000000000001"}'
        ),
    ],
)
def test_a_store_file_that_is_not_the_format_is_damage(tmp_path, text):
    (tmp_path / "store.json").write_text(text, "utf-8")
    with pytest.raises(StoreDamagedError):
        read_store_id(tmp_path)


def test_no_store_file_is_a_missing_store(tmp_path):
    with pytest.raises(StoreMissingError):
        read_store_id(tmp_path)


def test_the_schema_has_not_changed_without_a_new_version(tmp_path):
    store_id = create_store(tmp_path / "s", KEY)
    connection = portable.open_connection(
        tmp_path / "s" / "memory.pdmstore",
        portable.derive_database_key(KEY, store_id),
        mode="ro&immutable=1",
    )
    statements = sorted(
        row[0]
        for row in connection.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL"
        )
    )
    connection.close()
    fingerprint = hashlib.sha256("\n".join(statements).encode()).hexdigest()
    assert fingerprint == SCHEMA_FINGERPRINTS[portable.STORE_SCHEMA_VERSION], (
        f"The schema changed. Raise STORE_SCHEMA_VERSION and add its fingerprint: {fingerprint}"
    )


def save_one(store, text):
    """One saved memory, without collections or blocks."""
    Memory(storage=store.driver, user="home").save(text, tags=["one", "two", "three"])


def texts(store):
    return [row.compressed_fact for row in store.driver.list(user="home")]


OPENER = """
import sys
from pdm_memory.storage.portable import open_store
from pdm_memory.storage.portable_errors import StoreError
try:
    open_store(sys.argv[1], sys.argv[2]).close()
    print("opened")
except StoreError as error:
    print(error.code)
"""


def open_elsewhere(folder, key=KEY):
    """What a second program gets."""
    done = subprocess.run(
        [sys.executable, "-c", OPENER, str(folder), key],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def test_a_store_opens_from_another_place(tmp_path, store_folder):
    with open_store(store_folder, KEY) as store:
        save_one(store, "the stop valve is under the stairs")
        store_id = store.store_id
    moved = tmp_path / "Another drive" / "memory"
    moved.parent.mkdir()
    shutil.move(store_folder, moved)
    with open_store(moved, KEY.lower(), expected_store_id=store_id) as store:
        assert store.store_id == store_id and store.open_count == 2
        assert texts(store) == ["the stop valve is under the stairs"]


def test_a_wrong_key_changes_nothing(store_folder, tmp_path):
    other = new_memory_key()
    create_store(tmp_path / "other", other)
    before = contents(store_folder)
    for key in (other, new_memory_key()):
        with pytest.raises(WrongKeyError):
            open_store(store_folder, key)
        assert contents(store_folder) == before
    with pytest.raises(KeyMistypedError):
        open_store(store_folder, KEY[:-1])
    open_store(store_folder, KEY).close()  # a refusal does not keep the folder


def test_a_missing_store_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("PDM_STORE", "cloud")
    monkeypatch.setenv("PDM_TOKEN", "a-token")
    monkeypatch.setenv("PDM_CLOUD_URL", "https://cloud.invalid")

    def no_network(*args, **kwargs):
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(socket, "socket", no_network)
    with pytest.raises(StoreMissingError):
        open_store(tmp_path / "absent", KEY)
    assert os.listdir(tmp_path) == []
    (tmp_path / "half").mkdir()
    (tmp_path / "half" / "store.json").write_text(
        json.dumps(
            {"format": "pdm-store", "version": 1, "store_id": str(uuid.uuid4())}
        ),
        "utf-8",
    )
    with pytest.raises(StoreMissingError):
        open_store(tmp_path / "half", KEY)
    assert os.listdir(tmp_path / "half") == ["store.json"]


def test_another_store_in_the_same_place_is_refused(store_folder):
    with pytest.raises(WrongStoreError):
        open_store(store_folder, KEY, expected_store_id=uuid.uuid4())


def test_swapped_store_ids_do_not_open(tmp_path, store_folder):
    create_store(tmp_path / "other", new_memory_key())
    shutil.copyfile(tmp_path / "other" / "store.json", store_folder / "store.json")
    with pytest.raises(WrongKeyError):
        open_store(store_folder, KEY)


def test_an_empty_database_file_is_damage_and_stays_empty(store_folder):
    (store_folder / "memory.pdmstore").write_bytes(b"")
    with pytest.raises(StoreDamagedError):
        open_store(store_folder, KEY)
    assert (store_folder / "memory.pdmstore").read_bytes() == b""


def test_a_newer_store_is_refused(store_folder, monkeypatch):
    monkeypatch.setattr(portable, "STORE_SCHEMA_VERSION", 0)
    with pytest.raises(StoreNewerError):
        open_store(store_folder, KEY)


def test_an_older_copy_is_noticed(store_folder):
    open_store(store_folder, KEY).close()
    for _ in range(2):  # refusing does not count as an opening
        with pytest.raises(StoreOlderCopyError):
            open_store(store_folder, KEY, last_open_count=5)
    with open_store(
        store_folder, KEY, last_open_count=5, accept_older_copy=True
    ) as store:
        assert store.open_count == 2


def test_a_refused_drive_is_not_opened(store_folder):
    with pytest.raises(DriveUnsafeError):
        open_store(store_folder, KEY, drive_facts=DriveFacts(kind="network"))


def test_a_second_program_is_refused(store_folder):
    with open_store(store_folder, KEY) as store:
        assert open_elsewhere(store_folder) == "store_in_use"
        save_one(store, "still the only writer")
        assert texts(store) == ["still the only writer"]
    assert open_elsewhere(store_folder) == "opened"


def test_a_second_open_here_is_refused_and_the_lock_stays(tmp_path, store_folder):
    (tmp_path / "link").symlink_to(store_folder, target_is_directory=True)
    with open_store(store_folder, KEY) as store:
        for folder in (store_folder, tmp_path / "link"):
            with pytest.raises(StoreInUseError):
                open_store(folder, KEY)
        assert open_elsewhere(store_folder) == "store_in_use"
        save_one(store, "kept")


def test_the_key_is_never_shown(store_folder, caplog):
    caplog.set_level(logging.DEBUG)
    shown = []
    for key in (new_memory_key(), KEY[:-1]):
        with pytest.raises((WrongKeyError, KeyMistypedError)) as caught:
            open_store(store_folder, key)
        shown.append(f"{caught.value!r} {caught.value}")
    with open_store(store_folder, KEY) as store:
        hex_key = portable.derive_database_key(KEY, store.store_id).hex()
        shown += [repr(store), repr(vars(store)), repr(vars(store.driver)), caplog.text]
    for text in shown:
        for secret in (KEY, KEY[7:11] + "-", "89AB", hex_key):
            assert secret not in text


@pytest.fixture()
def store(store_folder):
    with open_store(store_folder, KEY) as store:
        yield store


TAGS = ["one", "two", "three"]


def personal(store):
    return store.collections()[0].id


def test_a_new_store_has_its_first_collection_and_takes_more(store):
    family = store.create_collection("  Family ")
    again = store.create_collection("Family")
    assert [c.name for c in store.collections()] == ["Personal", "Family", "Family"]
    assert family.id != again.id and family.created_at.tzinfo is not None
    with pytest.raises(ValueError):
        store.create_collection("   ")


def test_collections_do_not_see_each_other(store):
    home, work = personal(store), store.create_collection("Work").id
    ids = []
    for collection, drawer in ((home, "kitchen"), (work, "plant")):
        with store.use(collection) as memory:
            ids.append(memory.save("the valve is blue", tags=TAGS, drawer=drawer))
    assert ids[0] != ids[1]
    with store.use(home) as memory:
        assert memory.count() == 1
        assert [hit.id for hit in memory.recall("valve", k=5)] == [ids[0]]
        assert [drawer.domain for drawer in memory.list_drawers()] == ["kitchen"]


def test_a_block_is_saved_together_or_not_at_all(store):
    with pytest.raises(KeyError), store.use(personal(store)) as memory:
        memory.save("first of two", tags=TAGS)
        raise KeyError("the app failed")
    with store.use(personal(store)) as memory:
        assert memory.count() == 0


def test_blocks_from_many_threads_take_turns(store):
    collection, errors = personal(store), []

    def work(worker):
        try:
            for number in range(25):
                with store.use(collection) as memory:
                    memory.save(f"worker {worker} fact {number}", tags=TAGS)
        except Exception as error:  # noqa: BLE001 - collected for the assertion
            errors.append(error)

    threads = [threading.Thread(target=work, args=(worker,)) for worker in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with store.use(collection) as memory:
        assert errors == [] and memory.count() == 200


def test_a_nested_block_is_refused(store):
    with store.use(personal(store)) as memory:
        memory.save("kept", tags=TAGS)
        with pytest.raises(RuntimeError), store.use(personal(store)):
            pass
        with pytest.raises(RuntimeError):
            store.close()
        assert store.collections() and memory.count() == 1
    with store.use(personal(store)) as memory:
        assert memory.count() == 1


def test_a_block_has_no_way_to_the_cloud(store):
    with store.use(personal(store)) as memory:
        assert memory._token is None and memory._storage._driver is store.driver


def test_find_save_by_key_and_by_text(store):
    home = personal(store)
    text = "the meter is in the hall"
    with store.use(home) as memory:
        saved = memory.save(text, tags=TAGS, idempotency_key="first")
    with store.use(home) as memory:
        assert memory.save(text, tags=TAGS, idempotency_key="second") == saved
    with pytest.raises(KeyError), store.use(home) as memory:
        memory.save("never kept", tags=TAGS, idempotency_key="third")
        raise KeyError
    assert store.find_save(home, idempotency_key="first", text="anything") == saved
    assert store.find_save(home, idempotency_key="second", text=f"  {text} ") == saved
    assert store.find_save(home, idempotency_key="third", text="never kept") is None


def test_an_unknown_collection_is_refused(store):
    with pytest.raises(UnknownCollectionError), store.use("no-such-collection"):
        pytest.fail("the block ran")
    with pytest.raises(UnknownCollectionError):
        store.find_save("no-such-collection", idempotency_key="a", text="b")
    assert store.collections()


def test_a_closed_store_refuses_work(store):
    collection = personal(store)
    store.close()
    for call in (store.collections, lambda: store.create_collection("late")):
        with pytest.raises(StoreMissingError):
            call()
    with pytest.raises(StoreMissingError), store.use(collection):
        pytest.fail("the block ran")


def test_a_closed_store_is_one_file_and_free(store_folder):
    store = open_store(store_folder, KEY)
    collection = personal(store)

    def work(number):
        with store.use(collection) as memory:
            memory.save(f"fact {number}", tags=TAGS)

    threads = [threading.Thread(target=work, args=(number,)) for number in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (store_folder / "memory.pdmstore-journal").exists()
    store.close()
    store.close()
    assert sorted(os.listdir(store_folder)) == ["memory.pdmstore", "store.json"]
    assert open_elsewhere(store_folder) == "opened"
    with pytest.raises(StoreMissingError), store.use(collection):
        pytest.fail("the block ran")


def test_damage_is_reported_and_the_store_still_closes(store_folder, tmp_path):
    with open_store(store_folder, KEY) as store, store.use(personal(store)) as memory:
        for number in range(200):
            memory.save(f"fact {number} " * 40, tags=TAGS)
    database = store_folder / "memory.pdmstore"
    with open(database, "r+b") as out:
        out.seek(-4000, os.SEEK_END)
        out.write(b"\x00" * 1000)

    store = open_store(store_folder, KEY)
    with pytest.raises(StoreDamagedError):
        store.close()
    store.close()
    database.rename(tmp_path / "moved away")


def test_a_lost_drive_still_closes(store):
    store.driver.lost = True
    store.close()
    store.close()


def test_a_drive_lost_while_closing_is_reported_and_let_go(store_folder):
    store = open_store(store_folder, KEY)
    real = store.driver._connection

    class Gone:
        def __getattr__(self, name):
            return getattr(real, name)

        def execute(self, sql, *args):
            if "journal_mode" in sql:
                error = portable.sqlcipher().OperationalError("gone")
                error.sqlite_errorcode = 10
                raise error
            return real.execute(sql, *args)

    store.driver._connection = Gone()
    with pytest.raises(StoreMissingError):
        store.close()
    assert open_elsewhere(store_folder) == "opened"


def schema_version(folder):
    store_id = read_store_id(folder)
    connection = portable.open_connection(
        folder / "memory.pdmstore",
        portable.derive_database_key(KEY, store_id),
        mode="ro&immutable=1",
    )
    query = "SELECT value FROM pdm_store_meta WHERE name = 'schema_version'"
    (version,) = connection.execute(query).fetchone()
    connection.close()
    return int(version)


def test_a_version_1_store_is_copied_and_gets_types_in_its_identity_index(store_folder):
    with open_store(store_folder, KEY) as store:
        save_one(store, "from version 1")
        person = store.driver.resolve_or_create_entity(user="home", surface_form="Acme")
    connection = portable.open_connection(
        store_folder / "memory.pdmstore",
        portable.derive_database_key(KEY, read_store_id(store_folder)),
        mode="rw",
    )
    connection.execute("DROP INDEX idx_pdm_entities_origin")
    connection.execute(
        "CREATE UNIQUE INDEX idx_pdm_entities_origin"
        " ON pdm_entities (user, canonical_norm, origin_field_id)"
    )
    connection.execute("ALTER TABLE pdm_signatures DROP COLUMN updated_at")
    connection.execute("DROP TABLE pdm_sync_state")
    connection.execute(
        "UPDATE pdm_store_meta SET value = '1' WHERE name = 'schema_version'"
    )
    connection.commit()
    connection.close()

    with open_store(store_folder, KEY) as store:
        assert texts(store) == ["from version 1"]
        kept = store.driver.resolve_or_create_entity(user="home", surface_form="Acme")
        organization = store.driver.resolve_or_create_entity(
            user="home", surface_form="Acme", entity_type="organization"
        )
    assert kept == person != organization
    assert schema_version(store_folder) == THIS_VERSION
    assert (store_folder / "memory.before-1.pdmstore").exists()


def test_an_update_keeps_a_copy_first(store_folder, tmp_path, monkeypatch):
    with open_store(store_folder, KEY) as store:
        save_one(store, "from before the update")
    monkeypatch.setattr(portable, "STORE_SCHEMA_VERSION", NEXT_VERSION)
    with open_store(store_folder, KEY) as store:
        assert open_elsewhere(store_folder) == "store_in_use"
        assert texts(store) == ["from before the update"]
    assert sorted(os.listdir(store_folder)) == [
        f"memory.before-{THIS_VERSION}.pdmstore",
        "memory.pdmstore",
        "store.json",
    ]
    assert schema_version(store_folder) == NEXT_VERSION

    old = tmp_path / "old"
    old.mkdir()
    shutil.copyfile(store_folder / "store.json", old / "store.json")
    shutil.copyfile(
        store_folder / f"memory.before-{THIS_VERSION}.pdmstore", old / "memory.pdmstore"
    )
    assert schema_version(old) == THIS_VERSION
    monkeypatch.setattr(portable, "STORE_SCHEMA_VERSION", THIS_VERSION)
    with open_store(old, KEY) as store:
        assert texts(store) == ["from before the update"]


def test_an_existing_copy_is_kept(store_folder, monkeypatch):
    (store_folder / f"memory.before-{THIS_VERSION}.pdmstore").write_bytes(
        b"an earlier copy"
    )
    monkeypatch.setattr(portable, "STORE_SCHEMA_VERSION", NEXT_VERSION)
    open_store(store_folder, KEY).close()
    assert (
        store_folder / f"memory.before-{THIS_VERSION}.pdmstore"
    ).read_bytes() == b"an earlier copy"
    assert (
        store_folder / f"memory.before-{THIS_VERSION}.open-0.pdmstore"
    ).stat().st_size > 1000


def test_an_update_after_a_failed_one_copies_the_current_memory(
    store_folder, tmp_path, monkeypatch
):
    with open_store(store_folder, KEY) as store:
        save_one(store, "old")

    def fail(*args):
        raise portable.sqlcipher().OperationalError("the update failed")

    real = portable.PortableSQLiteDriver
    monkeypatch.setattr(portable, "STORE_SCHEMA_VERSION", NEXT_VERSION)
    monkeypatch.setattr(portable, "PortableSQLiteDriver", fail)
    with pytest.raises(NotSavedError):
        open_store(store_folder, KEY)
    monkeypatch.setattr(portable, "STORE_SCHEMA_VERSION", THIS_VERSION)
    monkeypatch.setattr(portable, "PortableSQLiteDriver", real)
    with open_store(store_folder, KEY) as store:
        save_one(store, "written after the failed update")
    monkeypatch.setattr(portable, "STORE_SCHEMA_VERSION", NEXT_VERSION)
    open_store(store_folder, KEY).close()

    (copy,) = store_folder.glob(f"memory.before-{THIS_VERSION}.open-*.pdmstore")
    old = tmp_path / "old"
    old.mkdir()
    shutil.copyfile(store_folder / "store.json", old / "store.json")
    shutil.copyfile(copy, old / "memory.pdmstore")
    monkeypatch.setattr(portable, "STORE_SCHEMA_VERSION", THIS_VERSION)
    with open_store(old, KEY) as store:
        assert sorted(texts(store)) == ["old", "written after the failed update"]


def test_no_room_for_the_copy_means_no_update(store_folder, monkeypatch):
    def full(source, target):
        with open(target, "wb") as out:
            out.write(b"half")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(portable, "STORE_SCHEMA_VERSION", NEXT_VERSION)
    monkeypatch.setattr(shutil, "copyfile", full)
    before = contents(store_folder)
    with pytest.raises(DiskFullError):
        open_store(store_folder, KEY)
    assert contents(store_folder) == before


def test_an_opening_during_an_update_stops_the_update(store_folder, monkeypatch):
    def opened_meanwhile(database, version, open_count):
        connection = portable.open_connection(
            database,
            portable.derive_database_key(KEY, read_store_id(database.parent)),
            mode="rw",
        )
        connection.execute(
            "UPDATE pdm_store_meta SET value = '9' WHERE name = 'open_count'"
        )
        connection.commit()
        connection.close()

    monkeypatch.setattr(portable, "STORE_SCHEMA_VERSION", NEXT_VERSION)
    monkeypatch.setattr(portable, "_keep_a_copy", opened_meanwhile)
    with pytest.raises(StoreInUseError):
        open_store(store_folder, KEY)
    assert schema_version(store_folder) == THIS_VERSION


def test_closing_the_memory_of_a_block_does_not_close_the_store(store):
    with store.use(personal(store)) as memory:
        memory.save("saved before close", tags=TAGS)
        memory.close()
        with memory:
            memory.save("saved after close", tags=TAGS)
    with store.use(personal(store)) as memory:
        assert memory.count() == 2


def test_an_uncertain_save_closes_the_store(store_folder):
    store = open_store(store_folder, KEY)
    home = personal(store)
    real = store.driver._connection

    class CommitFails:
        def __getattr__(self, name):
            return getattr(real, name)

        def commit(self):
            real.commit()  # the drive took it and then stopped answering
            error = portable.sqlcipher().OperationalError("gone")
            error.sqlite_errorcode = 778
            raise error

    store.driver._connection = CommitFails()
    with pytest.raises(SaveUncertainError), store.use(home) as memory:
        memory.save("maybe saved", tags=TAGS, idempotency_key="unsure")
    with pytest.raises(StoreMissingError):
        store.collections()
    assert open_elsewhere(store_folder) == "opened"
    with open_store(store_folder, KEY) as again:
        assert again.find_save(home, idempotency_key="unsure", text="maybe saved")


def test_a_new_store_gets_the_usual_permissions_of_a_folder(tmp_path):
    (tmp_path / "usual").mkdir()
    create_store(tmp_path / "s", KEY)
    assert (tmp_path / "s").stat().st_mode == (tmp_path / "usual").stat().st_mode


def access_rules(path):
    """What Windows says may be done with a path, without the path itself."""
    done = subprocess.run(
        ["icacls", str(path)], capture_output=True, text=True, check=True
    )
    listed = done.stdout.replace(str(path), "").splitlines()
    return sorted(line.strip() for line in listed if ":(" in line)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access rules")
def test_another_windows_user_can_open_a_new_store(tmp_path):
    # pytest makes tmp_path private, so let every user of the computer in first.
    every_user = "*S-1-5-32-545:(OI)(CI)(M)"
    subprocess.run(
        ["icacls", str(tmp_path), "/grant", every_user], capture_output=True, check=True
    )
    (tmp_path / "usual").mkdir()
    (tmp_path / "usual" / "file").write_bytes(b"")
    create_store(tmp_path / "s", KEY)
    for made, usual in (
        (tmp_path / "s", tmp_path / "usual"),
        (tmp_path / "s" / "memory.pdmstore", tmp_path / "usual" / "file"),
        (tmp_path / "s" / "store.json", tmp_path / "usual" / "file"),
    ):
        rules = access_rules(made)
        assert rules and rules == access_rules(usual)
    if sys.version_info >= (3, 12, 4):  # the comparison does notice a private folder
        (tmp_path / "private").mkdir(mode=0o700)
        assert access_rules(tmp_path / "private") != access_rules(tmp_path / "usual")


def test_a_worker_of_the_block_uses_its_memory(store):
    home = personal(store)

    async def work(memory):
        await asyncio.gather(
            *(asyncio.to_thread(memory.save, f"fact {n}", tags=TAGS) for n in range(20))
        )

    with pytest.raises(KeyError), store.use(home) as memory:
        asyncio.run(work(memory))
        raise KeyError("the app failed")
    with store.use(home) as memory:
        assert memory.count() == 0
        asyncio.run(work(memory))
    with store.use(home) as memory:
        assert memory.count() == 20


def test_a_memory_is_refused_after_its_block(store):
    home = personal(store)
    with store.use(home) as old:
        first = old.save("kept", tags=TAGS)
    calls = (
        lambda: old.save("late", tags=TAGS),
        lambda: old.save_many([{"text": "late", "tags": TAGS}]),
        lambda: old.recall("kept"),
        lambda: old.delete(first),
        old.count,
    )
    for call in calls:
        with pytest.raises(RuntimeError, match="block has ended"):
            call()
    refused = []

    def late():
        try:
            old.save("late", tags=TAGS)
        except RuntimeError as error:
            refused.append(str(error))

    with pytest.raises(KeyError), store.use(home) as memory:
        memory.save("of the next block", tags=TAGS)
        thread = threading.Thread(target=late)
        thread.start()
        thread.join()
        raise KeyError("the app failed")
    with store.use(home) as memory:
        assert memory.count() == 1 and len(refused) == 1


def start(target):
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


def test_a_block_waits_for_a_snapshot_to_finish(store):
    home = personal(store)
    with store.use(home) as memory:
        memory.save("before", tags=TAGS)
    errors = []

    def save():
        try:
            with store.use(home) as memory:
                memory.save("after", tags=TAGS)
        except Exception as error:  # noqa: BLE001 - collected for the assertion
            errors.append(error)

    with store.driver.read_snapshot() as snapshot:
        assert len(list(snapshot.rows("pdm_signatures", home))) == 1
        thread = start(save)
        thread.join(0.3)
        assert thread.is_alive()
        # The one reading may still ask the store, though another caller is waiting.
        assert [c.name for c in store.collections()] == ["Personal"]
        assert store.find_save(home, idempotency_key="", text="before")
        assert len(list(snapshot.rows("pdm_signatures", home))) == 1
    thread.join(60)
    assert not thread.is_alive() and errors == []
    with store.use(home) as memory:
        assert memory.count() == 2


def test_a_snapshot_cannot_change_or_close_the_store(store):
    home = personal(store)
    with store.driver.read_snapshot():
        for call in (lambda: store.create_collection("late"), store.close):
            with pytest.raises(RuntimeError):
                call()
        with pytest.raises(RuntimeError, match="snapshot"), store.use(home):
            pytest.fail("the block ran")
    assert [c.name for c in store.collections()] == ["Personal"]


def test_a_snapshot_is_refused_while_a_block_is_open(store):
    refused = []

    def snapshot():
        try:
            with store.driver.read_snapshot():
                pass
        except RuntimeError as error:
            refused.append(error)

    with store.use(personal(store)) as memory:
        thread = start(snapshot)  # from a worker of the block, too: no waiting
        thread.join(60)
        assert not thread.is_alive() and len(refused) == 1
        memory.save("kept", tags=TAGS)
    with store.use(personal(store)) as memory:
        assert memory.count() == 1


def test_a_store_does_not_depend_on_the_cipher_defaults(tmp_path):
    """A build of SQLCipher with other defaults reads and writes the same format."""
    process = portable.sqlcipher().connect(":memory:")
    try:
        create_store(tmp_path / "usual", KEY)
        process.execute("PRAGMA cipher_default_compatibility = 3")
        create_store(tmp_path / "other", KEY)
        open_store(tmp_path / "usual", KEY).close()
        process.execute("PRAGMA cipher_default_compatibility = 4")
        open_store(tmp_path / "other", KEY).close()
    finally:
        process.execute("PRAGMA cipher_default_compatibility = 4")
        process.close()


def test_damage_to_the_first_page_does_not_blame_only_the_key(store_folder):
    database = store_folder / "memory.pdmstore"
    whole = database.read_bytes()
    database.write_bytes(bytes(4096) + whole[4096:])
    with pytest.raises(WrongKeyError, match="or the start of the file is damaged"):
        open_store(store_folder, KEY)


@pytest.mark.parametrize("size", [1000, 4096 * 3 + 1])
@pytest.mark.parametrize("journal", [False, True])
def test_a_file_that_ends_inside_a_page_is_damage(store_folder, size, journal):
    database = store_folder / "memory.pdmstore"
    database.write_bytes(database.read_bytes()[:size])
    if journal:  # what a store that was not closed cleanly leaves: nothing to undo
        (store_folder / "memory.pdmstore-journal").write_bytes(bytes(512))
    with pytest.raises(StoreDamagedError):
        open_store(store_folder, KEY)


def while_a_block_is_open(store, other_call, *, fail=False):
    """Call from another thread inside a block; it must still be waiting at its end."""
    home = personal(store)
    done = []
    thread = None
    with contextlib.suppress(KeyError), store.use(home) as memory:
        thread = start(lambda: done.append(other_call()))
        thread.join(0.3)
        assert thread.is_alive(), "it did not wait for the block"
        memory.save("of the block", tags=TAGS)
        if fail:
            raise KeyError("the app failed")
    thread.join(60)
    assert not thread.is_alive() and len(done) == 1
    return done[0]


def test_close_waits_for_an_open_block(store_folder):
    store = open_store(store_folder, KEY)
    home = personal(store)
    while_a_block_is_open(store, store.close)
    with open_store(store_folder, KEY) as again, again.use(home) as memory:
        assert memory.count() == 1


def test_another_thread_does_not_join_the_block_through_the_store(store):
    while_a_block_is_open(store, lambda: store.create_collection("Its own"), fail=True)
    assert [c.name for c in store.collections()] == ["Personal", "Its own"]


def test_a_database_that_belongs_to_another_store_id_is_damage(store_folder):
    store_id = read_store_id(store_folder)
    connection = portable.open_connection(
        store_folder / "memory.pdmstore",
        portable.derive_database_key(KEY, store_id),
        mode="rw",
    )
    connection.execute(
        "UPDATE pdm_store_meta SET value = ? WHERE name = 'store_id'",
        (str(uuid.uuid4()),),
    )
    connection.commit()
    connection.close()
    with pytest.raises(StoreDamagedError):
        open_store(store_folder, KEY)


def test_one_database_under_two_names_is_opened_once(tmp_path, store_folder):
    other = tmp_path / "other name"
    other.mkdir()
    shutil.copyfile(store_folder / "store.json", other / "store.json")
    os.link(store_folder / "memory.pdmstore", other / "memory.pdmstore")
    with open_store(store_folder, KEY):
        # A wrong key shows whether the file was read: it must be refused unread.
        for key in (KEY, new_memory_key()):
            with pytest.raises(StoreInUseError):
                open_store(other, key)
        assert open_elsewhere(store_folder) == "store_in_use"


def test_create_removes_only_its_own_abandoned_folders(tmp_path):
    def folder(name, *files, age=7200):
        path = tmp_path / name
        path.mkdir()
        for file in files:
            (path / file).write_bytes(b"x")
        os.utime(path, (time.time() - age, time.time() - age))
        return path

    ours = ".s.creating-" + "0" * 32
    abandoned = folder(ours, "memory.pdmstore", "memory.pdmstore-journal", "store.json")
    kept = [
        folder(".s.creating-" + "1" * 32, "memory.pdmstore", age=10),  # maybe running
        folder(".s.creating-" + "2" * 32, "memory.pdmstore", "holiday.jpg"),
        folder(".s.creating-notes", "store.json"),
        folder(".other.creating-" + "3" * 32, "store.json"),
    ]
    create_store(tmp_path / "s", KEY)
    assert not abandoned.exists()
    assert all(path.exists() for path in kept)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot open a folder")
def test_the_new_name_of_a_store_is_flushed(tmp_path, monkeypatch):
    real, flushed = os.fsync, []

    def note(descriptor):
        flushed.append(os.fstat(descriptor).st_ino)
        real(descriptor)

    monkeypatch.setattr(os, "fsync", note)
    create_store(tmp_path / "s", KEY)
    assert tmp_path.stat().st_ino in flushed


def test_find_save_does_not_match_a_note_that_only_starts_the_same(store):
    home = personal(store)
    with store.use(home) as memory:
        saved = memory.save("s" * 500, tags=TAGS)
    assert store.find_save(home, idempotency_key="none", text=" " + "s" * 500) == saved
    assert (
        store.find_save(
            home, idempotency_key="none", text="s" * 500 + " DO NOT RELEASE"
        )
        is None
    )
