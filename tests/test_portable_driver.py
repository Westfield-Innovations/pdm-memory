"""The encrypted driver: what is on disk, and what a save reports."""

import threading
import uuid

import pytest

pytest.importorskip("sqlcipher3")

from sqlcipher3 import dbapi2

from pdm_memory import Memory
from pdm_memory.io.backup import BackupCollection
from pdm_memory.io.recovery_secret import new_recovery_secret
from pdm_memory.io.store_backup import backup_store
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver
from pdm_memory.storage.portable_driver import (
    PortableSQLiteDriver,
    derive_database_key,
    open_connection,
    translate_error,
)
from pdm_memory.storage.portable_errors import (
    DiskFullError,
    NotSavedError,
    SaveUncertainError,
    StoreInUseError,
    StoreMissingError,
)

DATABASE_KEY = b"\x11" * 32


def make_driver(path):
    return PortableSQLiteDriver(
        str(path), open_connection(path, DATABASE_KEY, mode="rwc")
    )


@pytest.fixture()
def path(tmp_path):
    return tmp_path / "memory.pdmstore"


@pytest.fixture()
def driver(path):
    drv = make_driver(path)
    yield drv
    drv.close()


def setting(driver, name):
    return driver._conn().execute(f"PRAGMA {name}").fetchone()[0]


def test_the_database_key_never_changes():
    store_id = uuid.UUID("00000000-0000-4000-8000-000000000001")
    assert (
        derive_database_key("PDMKEY-0123-4567-89AB-CDEF-GHJK-MNPQ-RS4S", store_id).hex()
        == "707192ef45d27a8fe12ae8cfc059dd5d4a59bcf50b312887a7a66a758449b416"
    )


def test_settings(driver):
    assert (setting(driver, "journal_mode"), setting(driver, "locking_mode")) == (
        "persist",
        "exclusive",
    )
    assert setting(driver, "synchronous") == 3
    assert (setting(driver, "foreign_keys"), setting(driver, "temp_store")) == (1, 2)


def test_nothing_readable_is_on_disk(driver, tmp_path):
    memory = Memory(storage=driver, user="home")
    memory.save("Pump 4 seal is Viton", tags=["pump", "seal", "viton"])
    for file in tmp_path.iterdir():
        assert b"Viton" not in file.read_bytes()
        assert b"SQLite format" not in file.read_bytes()


def _a_working_day(memory):
    first = memory.save(
        "Pump 4 seal is Viton",
        tags=["pump", "seal", "viton"],
        drawer="plant",
        p_magnitude=90,
    )
    second = memory.save(
        "Order spare Viton seals",
        tags=["order", "seal", "viton"],
        rests_on=[first],
        p_magnitude=20,
    )
    third = memory.save(
        "The boiler room key hangs by the door", tags=["boiler", "key", "door"]
    )
    memory.save_many(
        [{"text": "Line 2 runs at 60 Hz", "tags": ["line", "motor", "speed"]}]
    )
    memory.update(second, text="Order two spare Viton seals")
    memory.delete(third)
    return (
        [hit.text for hit in memory.recall("viton seal", k=5)],
        sorted(
            (drawer.domain, drawer.signature_count) for drawer in memory.list_drawers()
        ),
        memory.count(),
        memory.explain(second).compressed_fact,
        len(memory._storage.links("home", [first, second], side="out")),
    )


def test_memory_works_as_on_an_ordinary_store(driver, tmp_path):
    plain = EventfulSQLiteDriver(str(tmp_path / "plain.db"))
    ordinary = _a_working_day(Memory(storage=plain, user="home"))
    plain.close()
    assert _a_working_day(Memory(storage=driver, user="home")) == ordinary


def test_a_second_thread_uses_the_same_connection(path):
    driver = make_driver(path)
    Memory(storage=driver, user="home").save("one fact", tags=["a", "b", "c"])
    seen = []
    thread = threading.Thread(
        target=lambda: seen.append((driver._conn(), driver.count("home")))
    )
    thread.start()
    thread.join()
    assert seen == [(driver._conn(), 1)]
    connection = driver._conn()
    driver.close()
    with pytest.raises(dbapi2.ProgrammingError):
        connection.execute("SELECT 1")
    with pytest.raises(StoreMissingError):
        driver._conn()


LONG_ITEMS = [
    {"text": f"fact {number} " * 40, "tags": ["one", "two", "three"]}
    for number in range(400)
]
IOERR_WRITE = 778
FULL = 13


def fill_the_disk(driver):
    pages = setting(driver, "page_count")
    driver._conn().execute(f"PRAGMA max_page_count = {pages}")


def make_room(driver):
    driver._conn().execute("PRAGMA max_page_count = 1000000")


@pytest.fixture()
def memory(driver):
    memory = Memory(storage=driver, user="home")
    memory.save("the first fact", tags=["one", "two", "three"])
    return memory


def test_a_full_disk_saves_nothing_and_recovers(driver, memory):
    fill_the_disk(driver)
    with pytest.raises(DiskFullError), driver.transaction():
        for item in LONG_ITEMS:
            memory.save(item["text"], tags=item["tags"])
    assert memory.count() == 1
    make_room(driver)
    with driver.transaction():
        memory.save("after there is room", tags=["one", "two", "three"])
    assert memory.count() == 2


def test_a_hidden_disk_full_is_still_reported(driver, memory):
    fill_the_disk(driver)
    with pytest.raises(NotSavedError), driver.transaction():
        result = memory.save_many(LONG_ITEMS)  # returns errors, does not raise
    assert result["saved"] == 0 and memory.count() == 1


def test_saves_after_a_hidden_disk_full_are_not_reported_saved(driver, memory):
    fill_the_disk(driver)
    with pytest.raises(NotSavedError), driver.transaction():
        memory.save_many(LONG_ITEMS)
        make_room(driver)
        memory.save(
            "written after the block was cancelled", tags=["one", "two", "three"]
        )
    assert memory.count() == 1
    with driver.transaction():
        memory.save("the next block works", tags=["one", "two", "three"])
    assert memory.count() == 2


class Failing:
    """The driver's connection, with a drive that fails where told to."""

    def __init__(self, connection, *, code, statement=None, commit=False):
        self._real = connection
        self._code = code
        self._statement = statement
        self._commit = commit

    def __getattr__(self, name):
        return getattr(self._real, name)

    def _fail(self):
        error = dbapi2.OperationalError("the drive failed")
        error.sqlite_errorcode = self._code
        raise error

    def execute(self, sql, *args):
        if self._statement and self._statement in sql:
            self._fail()
        return self._real.execute(sql, *args)

    def executemany(self, sql, *args):
        if self._statement and self._statement in sql:
            self._fail()
        return self._real.executemany(sql, *args)

    def commit(self):
        if self._commit:
            self._fail()
        self._real.commit()


def test_an_insert_that_fails_alone_still_fails_the_block(driver, memory):
    # SQLite may undo one statement and keep the transaction; a caller can hide that too.
    real = driver._connection
    with pytest.raises(NotSavedError), driver.transaction():
        memory.save("kept by the transaction", tags=["one", "two", "three"])
        driver._connection = Failing(
            real, code=FULL, statement="INSERT INTO pdm_signatures"
        )
        memory.save_many(LONG_ITEMS[:2])
        driver._connection = real
    assert memory.count() == 1


def test_a_failure_during_commit_is_uncertain(driver, memory):
    driver._connection = Failing(driver._connection, code=IOERR_WRITE, commit=True)
    with pytest.raises(SaveUncertainError), driver.transaction():
        memory.save("maybe saved", tags=["one", "two", "three"])
    assert driver.lost is True
    with pytest.raises(StoreMissingError):
        memory.count()


def test_a_failure_before_commit_is_not_saved(driver, memory, path):
    driver._connection = Failing(
        driver._connection, code=IOERR_WRITE, statement="INSERT INTO pdm_signatures"
    )
    with pytest.raises(StoreMissingError), driver.transaction():
        memory.save("never written", tags=["one", "two", "three"])
    assert driver.lost is True
    driver.close()
    again = make_driver(path)
    assert again.count("home") == 1
    again.close()


def test_an_error_in_the_block_undoes_the_block(driver, memory):
    with pytest.raises(KeyError), driver.transaction():
        memory.save("undone", tags=["one", "two", "three"])
        raise KeyError("not the store's")
    assert memory.count() == 1
    with driver.transaction():
        memory.save("the next one", tags=["one", "two", "three"])
    assert memory.count() == 2


def test_a_failed_save_outside_a_block_does_not_stop_the_next(driver, memory):
    fill_the_disk(driver)
    with pytest.raises(DiskFullError):
        for item in LONG_ITEMS:
            memory.save(item["text"], tags=item["tags"])
    make_room(driver)
    before = memory.count()
    with driver.transaction():
        memory.save("after", tags=["one", "two", "three"])
    assert memory.count() == before + 1


def test_a_snapshot_reads_this_store_and_refuses_writes(driver, memory):
    with driver.read_snapshot() as snapshot:
        rows = list(snapshot.rows("pdm_signatures", "home"))
        with pytest.raises(RuntimeError, match="read only"):
            memory.save("not inside a snapshot", tags=["one", "two", "three"])
    assert [row["compressed_fact"] for row in rows] == ["the first fact"]
    with driver.transaction():
        memory.save("after the snapshot", tags=["one", "two", "three"])
    assert memory.count() == 2


def test_this_store_can_be_backed_up(driver, memory, tmp_path):
    target = tmp_path / "home.pdmbackup"
    manifest = backup_store(
        driver,
        target,
        new_recovery_secret(),
        collections=[BackupCollection("home", "Personal")],
    )
    assert manifest.counts["home"]["memory_current"] == 1
    assert b"the first fact" not in target.read_bytes()


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        (13, "disk_full"),
        (5, "store_in_use"),
        (6, "store_in_use"),
        (8, "drive_unsafe"),
        (1032, "store_missing"),
        (10, "store_missing"),
        (778, "store_missing"),
        (14, "store_missing"),
        (11, "store_damaged"),
        (26, "store_damaged"),
        (1, "not_saved"),
    ],
)
def test_each_sqlite_code_has_a_store_error_without_sql(code, kind):
    error = dbapi2.OperationalError("near SELECT: the secret text")
    error.sqlite_errorcode = code
    translated = translate_error(error)
    assert translated.code == kind
    assert "secret" not in str(translated) and "SELECT" not in str(translated)


def test_a_commit_that_is_refused_saves_nothing_and_keeps_the_store(driver, memory):
    real = driver._connection
    driver._connection = Failing(real, code=5, commit=True)
    with pytest.raises(StoreInUseError), driver.transaction():
        memory.save("refused", tags=["one", "two", "three"])
    driver._connection = real
    assert driver.lost is False and memory.count() == 1


TAGS = ["one", "two", "three"]
BROKEN_TAGS = ["ok", "half \ud800", "x"]  # SQLite refuses the second tag


def stored(driver):
    """Each memory with the number of its tags, so half a memory shows."""
    query = (
        "SELECT compressed_fact, (SELECT COUNT(*) FROM pdm_tags WHERE pressure_id = id) "
        "FROM pdm_signatures ORDER BY compressed_fact"
    )
    return [tuple(row) for row in driver._conn().execute(query)]


def test_a_batch_that_fails_late_stores_nothing_and_says_so(driver):
    memory = Memory(storage=driver, user="home")
    items = [{"text": f"fact {number}", "tags": TAGS} for number in range(501)]
    items[500]["metadata"] = {"not json": object()}
    with pytest.raises(NotSavedError), driver.transaction():
        result = memory.save_many(items)
    assert (result["saved"], result["errors"]) == (0, 501)
    assert stored(driver) == []


def test_a_batch_outside_a_block_never_reports_what_it_did_not_store(driver):
    memory = Memory(storage=driver, user="home")
    with pytest.raises(NotSavedError):
        memory.save_many(
            [{"text": "good", "tags": TAGS}, {"text": "bad", "tags": BROKEN_TAGS}]
        )
    assert stored(driver) == []


def test_a_failed_save_that_the_app_catches_stores_no_part_of_the_block(driver):
    memory = Memory(storage=driver, user="home")
    with pytest.raises(NotSavedError), driver.transaction():
        memory.save("before", tags=TAGS)
        with pytest.raises(UnicodeEncodeError):
            memory.save("half", tags=BROKEN_TAGS, drawer="plant")
        memory.save("after", tags=TAGS)
    assert stored(driver) == []
    assert memory.list_drawers() == []


def test_a_failed_save_outside_a_block_leaves_no_part_behind(driver):
    memory = Memory(storage=driver, user="home")
    with pytest.raises(UnicodeEncodeError):
        memory.save("half", tags=BROKEN_TAGS, drawer="plant")
    memory.save("whole", tags=TAGS)  # must not take the half one with it
    assert stored(driver) == [("whole", 3)]


def test_a_failed_update_outside_a_block_changes_nothing(driver):
    memory = Memory(storage=driver, user="home")
    first = memory.save("old text", tags=TAGS)
    with pytest.raises(UnicodeEncodeError):
        memory.update(first, text="new text", tags=BROKEN_TAGS)
    memory.save("zz", tags=TAGS)
    assert stored(driver) == [("old text", 3), ("zz", 3)]


def run_in_threads(*targets):
    """Run each in its own thread; a thread still running after a minute is stuck."""
    errors = []

    def guarded(target):
        try:
            target()
        except BaseException as error:  # noqa: BLE001 - collected for the assertion
            errors.append(error)

    threads = [
        threading.Thread(target=guarded, args=(target,), daemon=True)
        for target in targets
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not any(thread.is_alive() for thread in threads), "deadlock"
    return errors


@pytest.mark.parametrize("fails", [False, True])
def test_a_worker_thread_joins_the_open_block(driver, fails):
    memory = Memory(storage=driver, user="home")

    def block():
        with driver.transaction():
            memory.save("from the block", tags=TAGS)
            assert run_in_threads(lambda: memory.save("from a worker", tags=TAGS)) == []
            if fails:
                raise KeyError("the app failed")

    if fails:
        with pytest.raises(KeyError):
            block()
        assert stored(driver) == []
    else:
        block()
        assert stored(driver) == [("from a worker", 3), ("from the block", 3)]


def test_many_workers_write_in_one_block_without_a_deadlock(driver):
    memory = Memory(storage=driver, user="home")

    def work(worker):
        for number in range(10):
            memory.save(f"{worker} save {number}", tags=TAGS)
            memory.save_many([{"text": f"{worker} many {number}", "tags": TAGS}])
            memory.recall("save", k=3)
            with driver.transaction():
                memory.save(f"{worker} nested {number}", tags=TAGS)

    with driver.transaction():
        workers = [lambda worker=worker: work(worker) for worker in range(8)]
        assert run_in_threads(*workers) == []
    assert [tags for _, tags in stored(driver)] == [3] * 240


@pytest.mark.parametrize(
    "read",
    [
        lambda driver: driver.count("home"),
        lambda driver: driver.list(user="home"),
        lambda driver: list(driver.iter_source_events(user="home")),
    ],
)
def test_a_read_from_a_pulled_drive_is_a_store_error(driver, memory, read):
    driver._connection = Failing(driver._connection, code=IOERR_WRITE, statement="FROM")
    with pytest.raises(StoreMissingError):
        read(driver)
    assert driver.lost is True


def test_a_read_that_fails_in_a_block_is_a_store_error(driver, memory):
    real = driver._connection
    with pytest.raises(StoreMissingError), driver.transaction():
        driver._connection = Failing(real, code=IOERR_WRITE, statement="SELECT")
        with pytest.raises(StoreMissingError):
            memory.count()
    assert driver.lost is True


def test_a_snapshot_of_a_pulled_drive_is_a_store_error(driver, memory):
    real = driver._connection
    driver._connection = Failing(real, code=IOERR_WRITE, statement="FROM pdm_")
    with pytest.raises(StoreMissingError):
        with driver.read_snapshot() as snapshot:
            list(snapshot.rows("pdm_signatures", "home"))
    assert driver.lost is True


def test_a_backup_of_a_lost_drive_says_the_memory_is_not_there(
    driver, memory, tmp_path
):
    driver._connection = Failing(driver._connection, code=IOERR_WRITE, statement="FROM")
    with pytest.raises(StoreMissingError):
        backup_store(
            driver,
            tmp_path / "home.pdmbackup",
            new_recovery_secret(),
            collections=[BackupCollection("home", "Personal")],
        )
