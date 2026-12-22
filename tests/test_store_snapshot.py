"""One-snapshot reads of a store, and the history of a memory."""

import sqlite3

import pytest

from pdm_memory import Memory
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.storage.base import BACKUP_TABLES
from pdm_memory.storage.sqlite_driver import SQLiteDriver
from tests.revisions import link_revisions


class OddError(Exception):
    pass


def record(text):
    return SignatureRecord(user="u", compressed_fact=text, intent_tags=["a", "b", "c"])


@pytest.fixture()
def driver(tmp_path):
    drv = SQLiteDriver(str(tmp_path / "s.db"))
    drv.save(record("one"))
    yield drv
    drv.close()


def texts(snapshot):
    return [row["compressed_fact"] for row in snapshot.rows("pdm_signatures", "u")]


def test_the_ten_tables():
    assert set(BACKUP_TABLES) == {
        "pdm_drawers", "pdm_source_events", "pdm_entities", "pdm_signatures",
        "pdm_entity_mentions", "pdm_links", "pdm_field_memberships",
        "pdm_signature_field_memberships", "pdm_relationships", "pdm_coverage_gaps",
    }


def test_a_snapshot_does_not_see_a_later_save(driver):
    writer = SQLiteDriver(driver.db_path)
    with driver.read_snapshot() as snapshot:
        writer.save(record("two"))  # before the first row is read
        assert texts(snapshot) == ["one"]
    assert driver.count("u") == 2
    writer.close()


def test_it_works_on_the_only_connection_without_wal(driver, monkeypatch):
    conn = driver._conn()
    conn.execute("PRAGMA journal_mode=PERSIST")
    conn.execute("PRAGMA locking_mode=EXCLUSIVE")

    def forbidden(*args, **kwargs):
        raise AssertionError("a second connection was opened")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    with driver.read_snapshot() as snapshot:
        assert texts(snapshot) == ["one"]
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "persist"


@pytest.mark.parametrize("error", [KeyboardInterrupt, OddError])
def test_the_read_ends_whatever_is_raised(driver, error):
    with pytest.raises(error), driver.read_snapshot() as snapshot:
        next(iter(snapshot.rows("pdm_signatures", "u")))
        raise error
    assert not driver._conn().in_transaction
    driver.save(record("two"))
    assert driver.count("u") == 2


def test_a_snapshot_inside_a_transaction_is_refused(driver):
    with driver.transaction(), pytest.raises(RuntimeError), driver.read_snapshot():
        pass


def test_tables_that_are_absent_and_names_that_are_unknown(driver):
    with driver.read_snapshot() as snapshot:  # a plain SQLiteDriver
        assert list(snapshot.rows("pdm_source_events", "u")) == []
        with pytest.raises(ValueError):
            list(snapshot.rows("sqlite_master", "u"))


def test_history_follows_only_links_that_agree(tmp_path):
    with Memory(str(tmp_path / "s.db"), user="u") as mem:
        link_revisions(mem, "a", "b", "c", texts=["red", "blue", "green"])
        assert [row.id for row in mem.history("c")] == ["a", "b"]
        assert [row.compressed_fact for row in mem.history("c")] == ["red", "blue"]
        with pytest.raises(KeyError):
            mem.history("b")  # not live
        # d names deleted e in `supersedes`, but e does not name d: not shown
        mem._storage.save(SignatureRecord(id="e", user="u", compressed_fact="e"))
        mem._storage.delete("e", user="u")
        mem._storage.save(SignatureRecord(
            id="d", user="u", compressed_fact="d", metadata={"supersedes": "e"}
        ))
        assert mem.history("d") == []


def test_history_of_a_loop_ends(tmp_path):
    with Memory(str(tmp_path / "s.db"), user="u") as mem:
        for memory_id, other in (("a", "b"), ("b", "a")):
            mem._storage.save(SignatureRecord(
                id=memory_id, user="u", compressed_fact=memory_id,
                metadata={"supersedes": other, "superseded_by": other},
            ))
        mem._storage.delete("a", user="u")
        assert [row.id for row in mem.history("b")] == ["a"]


def test_a_write_inside_a_snapshot_is_refused_not_lost(driver):
    with driver.read_snapshot(), pytest.raises(sqlite3.OperationalError, match="readonly"):
        driver.save(record("two"))
    driver.save(record("three"))
    assert driver.count("u") == 2


def test_a_snapshot_leaves_query_only_as_it_was(driver):
    driver._conn().execute("PRAGMA query_only = ON")
    with driver.read_snapshot():
        pass
    assert driver._conn().execute("PRAGMA query_only").fetchone()[0] == 1
