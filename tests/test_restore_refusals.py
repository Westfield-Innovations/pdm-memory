"""What a restore refuses, and that it always cleans up after itself."""

import contextlib
import logging
import os
import sqlite3
import time
from pathlib import Path

import pytest

from pdm_memory import Memory
from pdm_memory.io import restore as restore_module
from pdm_memory.io.backup import (
    AlreadyRestoredError,
    BackupError,
    DamagedBackupError,
    DestinationError,
    InvalidBackupError,
    WrongSecretError,
    new_recovery_secret,
    open_backup,
)
from pdm_memory.io.restore import prepare_restore, read_restore_info
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver
from tests import backup_records as build
from tests.restore_files import SECRET, file_of, one_memory_file, two_collection_records
from tests.test_backup import HEADER, MEMORY, raw_file


class OddError(Exception):
    pass


def restore(file, destination, **options):
    with prepare_restore(file, SECRET, destination, **options) as prepared:
        return prepared.commit()


def contents(folder):
    return {
        item.name: item.read_bytes() if item.is_file() else None for item in folder.iterdir()
    }


@contextlib.contextmanager
def untouched(folder):
    before = contents(folder)
    yield
    assert contents(folder) == before


def remove_store(path):
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


@pytest.fixture()
def file(tmp_path_factory):
    return one_memory_file(tmp_path_factory.mktemp("files") / "f.pdmbackup")


@pytest.fixture()
def folder(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    return out


def test_a_second_restore_is_refused_and_names_the_first(file, folder):
    first = restore(file, folder / "new.db", user="me")
    with Memory(str(first.destination), user="me") as mem:
        added = mem.save("written since", tags=["a", "b", "c"])
    with untouched(folder), pytest.raises(AlreadyRestoredError) as caught:
        prepare_restore(file, SECRET, folder / "new.db", user="me")
    assert caught.value.existing.backup_id == first.backup_id
    assert str(first.destination) in str(caught.value)
    with Memory(str(first.destination), user="me") as mem:
        assert mem.get(added) is not None
    remove_store(first.destination)
    restore(file, folder / "new.db", user="me")


def test_another_selection_of_the_same_backup_is_refused_too(tmp_path, folder):
    file = file_of(tmp_path / "f.pdmbackup", two_collection_records(), ("id1", "id2"))
    restore(file, folder / "new.db", collections=["id1"])
    with untouched(folder), pytest.raises(AlreadyRestoredError):
        prepare_restore(file, SECRET, folder / "new.db")


def ordinary_store(path):
    with Memory(str(path), user="u") as mem:
        mem.save("x", tags=["a", "b", "c"])


def other_backup_restored(path):
    file = one_memory_file(path.parent.parent / "other.pdmbackup")
    restore(file, path)


def text_file(path):
    path.write_text("not a store")


def empty_file(path):
    path.write_bytes(b"")


def a_folder(path):
    path.mkdir()


def a_dangling_link(path):
    path.symlink_to(path.parent / "nowhere")


@pytest.mark.parametrize("make", [
    ordinary_store, other_backup_restored, text_file, empty_file, a_folder, a_dangling_link
])
def test_a_destination_holding_something_else_is_refused(file, folder, make):
    make(folder / "new.db")
    before = sorted(item.name for item in folder.iterdir())
    with pytest.raises(DestinationError):
        prepare_restore(file, SECRET, folder / "new.db")
    assert sorted(item.name for item in folder.iterdir()) == before


def test_a_destination_the_factory_cannot_open_is_refused(file, folder):
    (folder / "new.db").write_text("locked")

    def factory(path):
        raise OddError

    with untouched(folder), pytest.raises(DestinationError):
        prepare_restore(file, SECRET, folder / "new.db", store_factory=factory)


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_leftover_sqlite_files_are_refused(file, folder, suffix):
    (folder / f"new.db{suffix}").write_bytes(b"old")
    with untouched(folder), pytest.raises(DestinationError):
        prepare_restore(file, SECRET, folder / "new.db")


def test_a_missing_folder_is_refused_and_not_created(file, folder):
    with pytest.raises(DestinationError):
        prepare_restore(file, SECRET, folder / "missing" / "new.db")
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("name", ["new.db", "new.db-wal"])
def test_something_that_appears_before_commit_is_kept(file, folder, name):
    with prepare_restore(file, SECRET, folder / "new.db") as prepared:
        (folder / name).write_bytes(b"theirs")
        with pytest.raises(DestinationError):
            prepared.commit()
    assert contents(folder) == {name: b"theirs"}


def test_a_copy_that_appears_before_commit_is_named(file, folder):
    with prepare_restore(file, SECRET, folder / "new.db") as prepared:
        restore(file, folder / "new.db")
        with pytest.raises(AlreadyRestoredError):
            prepared.commit()
    assert [item.name for item in folder.iterdir()] == ["new.db"]


def wrong_secret(sealed):
    return sealed, new_recovery_secret(), WrongSecretError


def cut_in_half(sealed):
    return sealed[: len(sealed) // 2], SECRET, DamagedBackupError


def flipped_last_byte(sealed):
    return sealed[:-1] + bytes([sealed[-1] ^ 1]), SECRET, DamagedBackupError


def missing_record(sealed):
    end = {"type": "end", "counts": {"c": {"memory_current": 2}}, "omitted": {}}
    return raw_file([HEADER, MEMORY, end]), None, InvalidBackupError


def broken_link(sealed):
    end = {"type": "end", "counts": {"c": {"memory_current": 1, "link": 1}}, "omitted": {}}
    bad = {"type": "link", "collection": "c", "data": build.link("m", "gone")[2]}
    return raw_file([HEADER, MEMORY, bad, end]), None, InvalidBackupError


@pytest.mark.parametrize("damage", [
    wrong_secret, cut_in_half, flipped_last_byte, missing_record, broken_link
])
def test_a_bad_file_leaves_everything_as_it_was(tmp_path, damage):
    from tests.test_backup import SECRET as RAW_SECRET

    ordinary_store(tmp_path / "source.db")
    records = [build.memory(f"m{n}", compressed_fact=os.urandom(400).hex()) for n in range(600)]
    good = file_of(tmp_path / "f.pdmbackup", records)
    changed, secret, error = damage(good.read_bytes())
    good.write_bytes(changed)
    with untouched(tmp_path), pytest.raises(error):
        prepare_restore(good, secret or RAW_SECRET, tmp_path / "new.db")


MOMENTS = {
    "open": (restore_module.PreparedRestore, "_open_store"),
    "load": (restore_module._Loader, "add"),
    "count": (restore_module.PreparedRestore, "_check_counts"),
    "label": (restore_module.PreparedRestore, "_write_label"),
    "checkpoint": (restore_module.PreparedRestore, "_checkpoint"),
    "close": (EventfulSQLiteDriver, "close"),
    "move": (restore_module, "move_into_place"),
}


@pytest.mark.parametrize("error", [
    OSError(28, "No space left on device"), KeyboardInterrupt(), OddError()
])
@pytest.mark.parametrize("moment", list(MOMENTS))
def test_any_exception_removes_the_temporary_store(file, folder, monkeypatch, error, moment):
    closed = []
    close = EventfulSQLiteDriver.close

    def recording_close(driver):
        closed.append(driver)
        close(driver)

    monkeypatch.setattr(EventfulSQLiteDriver, "close", recording_close)
    unlink = os.unlink

    def unlink_after_close(name):
        assert moment == "open" or closed, "deleted while still open"
        unlink(name)

    monkeypatch.setattr(restore_module.os, "unlink", unlink_after_close)
    target, name = MOMENTS[moment]
    original = getattr(target, name)
    calls = []

    def fail_once(*args, **kwargs):
        if calls:
            return original(*args, **kwargs)
        calls.append(1)
        raise error

    monkeypatch.setattr(target, name, fail_once)
    with pytest.raises(type(error)) as caught:
        restore(file, folder / "new.db")
    assert caught.value is error
    assert list(folder.iterdir()) == []


def test_a_failing_cleanup_does_not_hide_the_first_error(file, folder, monkeypatch, caplog):
    def refuse(name):
        raise PermissionError(13, "held by another program")

    def fail(*args):
        raise OddError("first")

    monkeypatch.setattr(restore_module.os, "unlink", refuse)
    monkeypatch.setattr(restore_module.PreparedRestore, "_check_counts", fail)
    with pytest.raises(OddError, match="first"):
        prepare_restore(file, SECRET, folder / "new.db")
    assert "PermissionError" in caplog.text


def test_old_temporary_stores_of_this_destination_are_removed(file, folder):
    now = time.time()
    ages = {
        ".new.db.restoring-aaaaaaaa": 25,
        ".new.db.restoring-aaaaaaaa-wal": 25,
        ".new.db.restoring-aaaaaaaa-journal": 25,
        ".new.db.restoring-cccccccc": 1,
        ".new.db.restoring-dddddddd": 25,
        ".new.db.restoring-dddddddd-wal": 1,  # still being written
        ".other.db.restoring-bbbbbbbb": 24 * 7,
    }
    for name, hours in ages.items():
        (folder / name).write_bytes(b"old")
        os.utime(folder / name, (now - hours * 3600,) * 2)
    with prepare_restore(file, SECRET, folder / "new.db"):
        pass
    assert sorted(item.name for item in folder.iterdir()) == [
        ".new.db.restoring-cccccccc",
        ".new.db.restoring-dddddddd",
        ".new.db.restoring-dddddddd-wal",
        ".other.db.restoring-bbbbbbbb",
    ]


def test_nothing_secret_is_logged_or_raised(caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    secret, other = new_recovery_secret(), new_recovery_secret()
    text = "the combination is 4711"
    shown = []
    with Memory(str(tmp_path / "s.db"), user="u") as mem:
        mem.save(text, tags=["a", "b", "c"])
        mem.backup(tmp_path / "b.pdmbackup", secret)
    with prepare_restore(tmp_path / "b.pdmbackup", secret, tmp_path / "new.db") as prepared:
        shown.append(repr(prepared) + repr(prepared.preview))
        shown.append(repr(prepared.commit()))
    with open(tmp_path / "b.pdmbackup", "rb") as source, open_backup(source, secret) as reader:
        shown.append(repr(reader) + repr(list(reader)))
    sealed = (tmp_path / "b.pdmbackup").read_bytes()
    (tmp_path / "cut.pdmbackup").write_bytes(sealed[:-3])
    for path, used in ((tmp_path / "b.pdmbackup", other), (tmp_path / "cut.pdmbackup", secret)):
        with pytest.raises(BackupError) as caught:
            prepare_restore(path, used, tmp_path / "again.db")
        shown += [str(caught.value), repr(caught.value)]
    shown.append(caplog.text)
    everything = "\n".join(shown)
    for value in (secret, other):
        for spelled in (value, value[4:], value.replace("-", ""), value[4:].replace("-", "")):
            assert spelled not in everything
    assert "4711" not in everything
    assert read_restore_info(tmp_path / "new.db") is not None
    with contextlib.closing(sqlite3.connect(tmp_path / "new.db")) as connection:
        (label,) = connection.execute("SELECT info FROM pdm_restores").fetchone()
    assert "4711" not in label


def test_abandoned_stores_go_even_when_the_destination_is_taken(file, folder):
    abandoned = folder / ".new.db.restoring-0123abcd"
    abandoned.write_bytes(b"readable text")
    day_old = time.time() - 25 * 60 * 60
    os.utime(abandoned, (day_old, day_old))
    (folder / "new.db").write_bytes(b"something else")
    with pytest.raises(DestinationError):
        prepare_restore(file, SECRET, folder / "new.db")
    assert [item.name for item in folder.iterdir()] == ["new.db"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_the_temporary_and_restored_stores_are_private(file, folder):
    old_mask = os.umask(0o022)
    try:
        with prepare_restore(file, SECRET, folder / "new.db") as prepared:
            modes = {item.name: item.stat().st_mode & 0o777 for item in folder.iterdir()}
            assert modes and set(modes.values()) == {0o600}
            prepared.commit()
    finally:
        os.umask(old_mask)
    assert (folder / "new.db").stat().st_mode & 0o777 == 0o600
