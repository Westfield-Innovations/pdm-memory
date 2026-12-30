"""Confirmed wordings live in the local stores and stay apart from the memories."""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from pdm_memory.core.signature import SignatureRecord
from pdm_memory.storage.base import BaseStorage, StoredWording
from pdm_memory.storage.sqlite_driver import SQLiteDriver

POSTGRES_URL = os.environ.get("PDM_TEST_POSTGRES_URL")
WHEN = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def _open(kind, path):
    if kind == "sqlite":
        return SQLiteDriver(str(path))
    pytest.importorskip("psycopg")
    from pdm_memory.storage.postgres_driver import PostgresDriver

    return PostgresDriver(dsn=POSTGRES_URL)


@pytest.fixture(params=["sqlite", "postgres"])
def kind(request):
    if request.param == "postgres" and not POSTGRES_URL:
        pytest.skip("PDM_TEST_POSTGRES_URL is not set")
    return request.param


@pytest.fixture
def user():
    return f"u{uuid.uuid4().hex[:10]}"


@pytest.fixture
def driver(kind, tmp_path):
    drv = _open(kind, tmp_path / "w.db")
    yield drv
    drv.close()


def wording(words=("coming", "get"), kind="time", means=("pickup",), *, at=WHEN):
    return StoredWording(uuid.uuid4().hex, tuple(words), kind, tuple(means), "caller", at)


def test_a_wording_survives_a_restart(kind, tmp_path, user):
    first = _open(kind, tmp_path / "w.db")
    saved = first.save_wording(user, wording())
    first.close()
    second = _open(kind, tmp_path / "w.db")
    try:
        assert second.wordings(user) == [saved]
    finally:
        second.close()


def test_saving_twice_keeps_one_row(driver, user):
    first = driver.save_wording(user, wording(at=WHEN))
    again = driver.save_wording(user, wording(words=("get", "coming"), at=WHEN + timedelta(days=1)))
    assert again.id == first.id
    assert again.confirmed_at == first.confirmed_at
    assert driver.wordings(user) == [first]


def test_two_writers_keep_one_row(kind, tmp_path, user):
    drivers = [_open(kind, tmp_path / "w.db"), _open(kind, tmp_path / "w.db")]
    gate = threading.Barrier(2)
    saved: list[StoredWording] = []

    def write(drv):
        gate.wait()
        saved.append(drv.save_wording(user, wording()))

    threads = [threading.Thread(target=write, args=(drv,)) for drv in drivers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    try:
        assert len(drivers[0].wordings(user)) == 1
        assert saved[0].id == saved[1].id
    finally:
        for drv in drivers:
            drv.close()


def test_another_user_sees_nothing(driver, user):
    driver.save_wording(user, wording())
    assert driver.wordings(user + "x") == []


def test_another_user_cannot_delete(driver, user):
    saved = driver.save_wording(user, wording())
    assert driver.delete_wording(user + "x", saved.id) is False
    assert driver.wordings(user) == [saved]
    assert driver.delete_wording(user, saved.id) is True
    assert driver.delete_wording(user, saved.id) is False
    assert driver.wordings(user) == []


def test_an_older_store_gains_the_table(tmp_path):
    path = str(tmp_path / "old.db")
    first = SQLiteDriver(path)
    first.save(SignatureRecord(id="a", user="u", compressed_fact="kept"))
    first.close()
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE pdm_wordings")
    conn.commit()
    conn.close()
    driver = SQLiteDriver(path)
    try:
        saved = driver.save_wording("u", wording())
        assert driver.wordings("u") == [saved]
        assert driver.get("a", user="u").compressed_fact == "kept"
    finally:
        driver.close()


def test_a_store_without_wordings_says_so():
    store = object()  # the defaults only name the type in their message
    for call in (
        lambda: BaseStorage.wordings(store, "u"),
        lambda: BaseStorage.save_wording(store, "u", wording()),
        lambda: BaseStorage.delete_wording(store, "u", "x"),
    ):
        with pytest.raises(NotImplementedError):
            call()
