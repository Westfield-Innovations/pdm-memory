# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""One failed write, or a restarted server, must not break the calls after it."""

from __future__ import annotations

import os
import sqlite3
import uuid

import pytest

from pdm_memory import Memory
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver
from pdm_memory.storage.events import SourceEventRecord

DSN = os.environ.get("PDM_TEST_POSTGRES_URL")
OLD_INDEX = (
    "DROP INDEX idx_pdm_user_idempotency; "
    "CREATE UNIQUE INDEX idx_pdm_user_idempotency ON pdm_signatures "
    "({user}, idempotency_key) WHERE idempotency_key IS NOT NULL"
)


def _admin(sql: str, params: tuple = ()) -> None:
    import psycopg

    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(sql, params)


@pytest.fixture(params=["sqlite", "postgres"])
def open_driver(request, tmp_path):
    """Opens drivers on one new database, each with a connection of its own."""
    opened = []
    schema = f"s{uuid.uuid4().hex[:12]}"
    if request.param == "postgres":
        if not DSN:
            pytest.skip("PDM_TEST_POSTGRES_URL is not set")
        _admin(f"CREATE SCHEMA {schema}")

    def open_():
        if request.param == "sqlite":
            driver = EventfulSQLiteDriver(str(tmp_path / "memory.db"))
            driver._conn().execute("PRAGMA busy_timeout = 100")
        else:
            from pdm_memory.storage.eventful_postgres import EventfulPostgresDriver

            driver = EventfulPostgresDriver(f"{DSN}?options=-csearch_path%3D{schema}")
        opened.append(driver)
        return driver

    yield open_
    for driver in opened:
        driver.close()
    if request.param == "postgres":
        _admin(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture()
def user() -> str:
    return f"t{uuid.uuid4().hex[:12]}"


def _sig(user: str, **fields) -> SignatureRecord:
    return SignatureRecord(user=user, compressed_fact="A fact", intent_tags=["a"], **fields)


def test_a_deleted_memory_frees_its_idempotency_key(open_driver, user):
    memory = Memory(storage=open_driver(), user=user)
    first = memory.save("Invoice 7 is paid", idempotency_key="invoice-7")
    memory.delete(first)

    second = memory.save("Invoice 7 is paid", idempotency_key="invoice-7")

    assert second != first
    assert memory.save("Invoice 7 is paid", idempotency_key="invoice-7") == second


def test_calls_after_a_failed_write_work(open_driver, user):
    driver, other = open_driver(), open_driver()
    kept = driver.save(_sig(user, idempotency_key="key"))

    with pytest.raises(Exception, match="(?i)unique"):
        driver.save(_sig(user, idempotency_key="key"))

    assert driver.get(kept, user=user) is not None
    assert driver.save_batch([_sig(user)])[0].error is None
    other.save(_sig(user))  # nothing holds the write lock
    assert driver.count(user=user) == 3


def test_a_write_that_fails_half_way_saves_nothing(open_driver, user, monkeypatch):
    driver = open_driver()
    module = __import__(type(driver).__mro__[3].__module__, fromlist=["write_tags"])

    def broken(*args, **kwargs):
        raise RuntimeError("tags")

    with monkeypatch.context() as patch:
        patch.setattr(module, "write_tags", broken)
        with pytest.raises(RuntimeError, match="tags"):
            driver.save(_sig(user))
    driver.save(_sig(user))

    assert driver.count(user=user) == 1


def test_an_older_store_is_upgraded_when_opened(open_driver, user):
    driver = open_driver()
    column = driver._EVENT_USER_COLUMN
    for statement in OLD_INDEX.format(user=column).split("; "):
        driver._conn().execute(statement)
    driver._conn().commit()
    driver.close()

    memory = Memory(storage=open_driver(), user=user)
    memory.delete(memory.save("A fact", idempotency_key="key"))
    memory.save("A fact", idempotency_key="key")


def test_the_lock_is_free_for_another_connection(tmp_path, user):
    path = str(tmp_path / "memory.db")
    driver = EventfulSQLiteDriver(path)
    driver.save(_sig(user, id="same"))
    with pytest.raises(sqlite3.IntegrityError):
        driver.save(_sig(user, id="same"))

    outside = sqlite3.connect(path, timeout=0.1)
    outside.execute("BEGIN IMMEDIATE")
    outside.close()
    driver.close()


@pytest.mark.skipif(not DSN, reason="PDM_TEST_POSTGRES_URL is not set")
class TestLostPostgresConnection:
    @pytest.fixture()
    def driver(self):
        from pdm_memory.storage.eventful_postgres import EventfulPostgresDriver

        driver = EventfulPostgresDriver(DSN)
        yield driver
        driver.close()

    @staticmethod
    def _cut(driver) -> None:
        """What a server restart does to a connection."""
        pid = driver._local.conn.info.backend_pid
        _admin("SELECT pg_terminate_backend(%s, 5000)", (pid,))

    def test_the_next_call_reconnects(self, driver, user):
        kept = driver.save(_sig(user))
        self._cut(driver)
        assert driver.get(kept, user=user) is not None
        self._cut(driver)  # now with a read left open
        driver.save(_sig(user))
        self._cut(driver)
        driver.save_source_event(SourceEventRecord(user=user, raw_reference="chat:1"), payload="x")
        assert driver.count(user=user) == 2

    def test_a_failed_read_does_not_block_the_next_one(self, driver, user):
        with pytest.raises(Exception, match="does not exist"):
            driver._conn().execute("SELECT * FROM no_such_table")
        assert driver.count(user=user) == 0

    def test_a_failed_read_after_an_unsaved_write_does_not_block_the_next_call(self, driver, user):
        driver._write("DELETE FROM pdm_tags WHERE {user} = ?", (user,))
        with pytest.raises(Exception, match="does not exist"):
            driver._run("SELECT * FROM no_such_table")
        assert driver.count(user=user) == 0

    def test_a_write_lost_before_its_commit_is_an_error(self, driver, user, monkeypatch):
        commit = driver._commit_if_idle

        def cut_then_commit(conn):
            self._cut(driver)
            commit(driver._conn())

        event = SourceEventRecord(user=user, raw_reference="chat:1")
        with monkeypatch.context() as patch:
            patch.setattr(driver, "_commit_if_idle", cut_then_commit)
            with pytest.raises(Exception, match="(?i)terminat|closed|lost"):
                driver.save_source_event(event, payload="x")

        assert driver.save_source_event(event, payload="x")
        assert len(driver.list_source_events(user=user)) == 1
