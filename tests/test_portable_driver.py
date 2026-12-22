"""The encrypted driver: what is on disk, and what a save reports."""

import threading
import uuid

import pytest

pytest.importorskip("sqlcipher3")

from sqlcipher3 import dbapi2  # noqa: E402

from pdm_memory import Memory  # noqa: E402
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver  # noqa: E402
from pdm_memory.storage.portable_driver import (  # noqa: E402
    PortableSQLiteDriver,
    derive_database_key,
    open_connection,
)
from pdm_memory.storage.portable_errors import StoreMissingError  # noqa: E402

DATABASE_KEY = b"\x11" * 32


def make_driver(path):
    return PortableSQLiteDriver(str(path), open_connection(path, DATABASE_KEY, mode="rwc"))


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
    assert derive_database_key(
        "PDMKEY-0123-4567-89AB-CDEF-GHJK-MNPQ-RS4S", store_id
    ).hex() == "707192ef45d27a8fe12ae8cfc059dd5d4a59bcf50b312887a7a66a758449b416"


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
    first = memory.save("Pump 4 seal is Viton", tags=["pump", "seal", "viton"], drawer="plant", p_magnitude=90)
    second = memory.save(
        "Order spare Viton seals",
        tags=["order", "seal", "viton"],
        rests_on=[first],
        p_magnitude=20,
    )
    third = memory.save("The boiler room key hangs by the door", tags=["boiler", "key", "door"])
    memory.save_many([{"text": "Line 2 runs at 60 Hz", "tags": ["line", "motor", "speed"]}])
    memory.update(second, text="Order two spare Viton seals")
    memory.delete(third)
    return (
        [hit.text for hit in memory.recall("viton seal", k=5)],
        sorted((drawer.domain, drawer.signature_count) for drawer in memory.list_drawers()),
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
    thread = threading.Thread(target=lambda: seen.append((driver._conn(), driver.count("home"))))
    thread.start()
    thread.join()
    assert seen == [(driver._conn(), 1)]
    connection = driver._conn()
    driver.close()
    with pytest.raises(dbapi2.ProgrammingError):
        connection.execute("SELECT 1")
    with pytest.raises(StoreMissingError):
        driver._conn()
