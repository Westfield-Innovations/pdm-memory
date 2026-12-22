# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
A portable memory store: a folder holding one encrypted database.

Needs the ``portable`` extra. SQLCipher is used under its BSD-style licence, whose
notice any application that ships it must show.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pdm_memory.io.backup_errors import RecoverySecretError
from pdm_memory.io.recovery_secret import new_recovery_secret, normalize_recovery_secret
from pdm_memory.storage.drive_policy import DriveFacts, check_drive
from pdm_memory.storage.portable_driver import (
    PortableSQLiteDriver,
    derive_database_key,
    open_connection,
    sqlcipher,
    translate_error,
)
from pdm_memory.storage.portable_errors import (
    DiskFullError,
    DriveUnsafeError,
    KeyMistypedError,
    StoreDamagedError,
    StoreExistsError,
    StoreInUseError,
    StoreMissingError,
    StoreNewerError,
    StoreOlderCopyError,
    WrongKeyError,
    WrongStoreError,
)

KEY_LABEL = "PDMKEY"
STORE_SCHEMA_VERSION = 1

_STORE_FILE = "store.json"
_DATABASE_FILE = "memory.pdmstore"
_FORMAT = "pdm-store"
_FORMAT_VERSION = 1
_JOURNAL_SUFFIX = "-journal"
_NOT_READABLE = frozenset({11, 26})  # corrupt, not a database: what a wrong key looks like

# Databases open in this program. POSIX drops a process's locks when any handle of the
# file is closed, so a second open must be refused before the file is touched.
_open_databases: set[str] = set()
_open_databases_lock = threading.Lock()


def new_memory_key() -> str:
    return new_recovery_secret(label=KEY_LABEL)


def _normalized_key(memory_key: str) -> str:
    try:
        return normalize_recovery_secret(memory_key, label=KEY_LABEL)
    except RecoverySecretError:
        raise KeyMistypedError() from None


def _check_drive_facts(drive_facts: DriveFacts | None) -> None:
    reason = check_drive(drive_facts) if drive_facts is not None else None
    if reason:
        raise DriveUnsafeError(reason)


def _collection_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise ValueError("a collection needs a name")
    return name


def read_store_id(folder: str | Path) -> uuid.UUID:
    """The store ID of a folder, without unlocking it."""
    try:
        with open(Path(folder) / _STORE_FILE, "rb") as source:
            data = source.read(1024)
    except OSError:
        raise StoreMissingError() from None
    try:
        info = json.loads(data.decode("utf-8"))
        store_id = uuid.UUID(info["store_id"])
        exact = info == {
            "format": _FORMAT,
            "version": _FORMAT_VERSION,
            "store_id": str(store_id),
        }
        if not exact or type(info["version"]) is not int or store_id.version != 4:
            raise ValueError("not a store file")
    except (ValueError, TypeError, KeyError, AttributeError):
        raise StoreDamagedError() from None
    return store_id


def _insert_collection(driver: PortableSQLiteDriver, name: str) -> tuple[str, str, str]:
    row = (str(uuid.uuid4()), name, datetime.now(tz=timezone.utc).isoformat())
    driver._conn().execute("INSERT INTO pdm_store_collections VALUES (?, ?, ?)", row)
    return row


def _build(folder: Path, memory_key: str, store_id: uuid.UUID, collection: str) -> None:
    """Make a whole, cleanly closed store in an empty folder."""
    database = folder / _DATABASE_FILE
    connection = open_connection(database, derive_database_key(memory_key, store_id), mode="rwc")
    driver = None
    try:
        driver = PortableSQLiteDriver(str(database), connection)
        with driver.transaction():
            connection.execute(
                "CREATE TABLE pdm_store_meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE pdm_store_collections "
                "(id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
            connection.executemany(
                "INSERT INTO pdm_store_meta VALUES (?, ?)",
                [
                    ("store_id", str(store_id)),
                    ("schema_version", str(STORE_SCHEMA_VERSION)),
                    ("open_count", "0"),
                ],
            )
            _insert_collection(driver, collection)
        connection.execute("PRAGMA journal_mode=DELETE")
    finally:
        connection.close()
    # Written last: a folder with this file holds a finished database.
    with open(folder / _STORE_FILE, "x", encoding="utf-8") as out:
        json.dump(
            {"format": _FORMAT, "version": _FORMAT_VERSION, "store_id": str(store_id)}, out
        )
        out.flush()
        os.fsync(out.fileno())


def create_store(
    folder: str | Path,
    memory_key: str,
    *,
    collection: str = "Personal",
    drive_facts: DriveFacts | None = None,
) -> uuid.UUID:
    """
    Make a new store in a folder that is absent or empty: a whole store or nothing.

    The key is the caller's, so a person can write it down before anything exists.
    """
    memory_key = _normalized_key(memory_key)
    collection = _collection_name(collection)
    _check_drive_facts(drive_facts)
    folder = Path(folder).absolute()
    if os.path.lexists(folder) and (not folder.is_dir() or any(folder.iterdir())):
        raise StoreExistsError()
    store_id = uuid.uuid4()
    dbapi2 = sqlcipher()
    building = None
    try:
        building = Path(tempfile.mkdtemp(prefix=f".{folder.name}.creating-", dir=folder.parent))
        _build(building, memory_key, store_id, collection)
        if folder.is_dir():
            folder.rmdir()  # Windows cannot rename over a folder
        os.replace(building, folder)
    except BaseException as error:
        if building is not None:
            shutil.rmtree(building, ignore_errors=True)
        if isinstance(error, dbapi2.Error):
            raise translate_error(error) from None
        if isinstance(error, OSError) and error.errno == errno.ENOSPC:
            raise DiskFullError() from None
        raise
    return store_id


def _same_file(first: str, second: str) -> bool:
    """Whether two paths are one file, asked without opening it."""
    if first == second:
        return True
    try:
        one, other = os.stat(first), os.stat(second)
    except OSError:
        return False
    return one.st_ino != 0 and os.path.samestat(one, other)


def _reserve(database: Path) -> str:
    path = os.path.normcase(os.path.realpath(database))
    with _open_databases_lock:
        if any(_same_file(path, other) for other in _open_databases):
            raise StoreInUseError()
        _open_databases.add(path)
    return path


def _release(path: str) -> None:
    with _open_databases_lock:
        _open_databases.discard(path)


def _read_once(path: Path, database_key: bytes, *, mode: str) -> None:
    connection = open_connection(path, database_key, mode=mode)
    try:
        (objects,) = connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    finally:
        connection.close()
    if not objects:
        raise StoreDamagedError()


def _code_of(error: Exception) -> int:
    return (getattr(error, "sqlite_errorcode", None) or 0) & 0xFF


def _check_key(database: Path, database_key: bytes) -> None:
    """Refuse a wrong key without writing to the drive, journal left by a crash included."""
    dbapi2 = sqlcipher()
    journal = database.with_name(database.name + _JOURNAL_SUFFIX)
    if database.stat().st_size == 0:  # any key "opens" an empty file
        raise StoreDamagedError()
    try:
        _read_once(database, database_key, mode="ro&immutable=1")
        return
    except dbapi2.Error as error:
        if _code_of(error) not in _NOT_READABLE:
            raise
        if not (journal.is_file() and journal.stat().st_size):
            raise (WrongKeyError() if _code_of(error) == 26 else StoreDamagedError()) from None
    # The first page may be half-written. Try the key where a rollback can do no harm.
    with tempfile.TemporaryDirectory() as folder:
        for source in (database, journal):
            shutil.copyfile(source, Path(folder) / source.name)
        try:
            _read_once(Path(folder) / database.name, database_key, mode="rw")
        except dbapi2.Error as error:
            if _code_of(error) != 26:
                raise
            raise WrongKeyError() from None


def _read_meta(connection: Any) -> tuple[str, int, int]:
    """The store ID, schema version and open count kept inside the database."""
    try:
        meta = dict(connection.execute("SELECT name, value FROM pdm_store_meta").fetchall())
        return meta["store_id"], int(meta["schema_version"]), int(meta["open_count"])
    except (KeyError, ValueError):
        raise StoreDamagedError() from None
    except sqlcipher().Error as error:
        if _code_of(error) == 1:  # no such table
            raise StoreDamagedError() from None
        raise


def _set_meta(connection: Any, name: str, value: int) -> None:
    connection.execute("UPDATE pdm_store_meta SET value = ? WHERE name = ?", (str(value), name))


def _take_lock(
    database: Path,
    database_key: bytes,
    store_id: uuid.UUID,
    last_open_count: int | None,
    accept_older_copy: bool,
) -> tuple[PortableSQLiteDriver, int]:
    """Connect for writing, check the inside, count this opening and keep the lock."""
    connection = open_connection(database, database_key, mode="rw")
    try:
        connection.execute("BEGIN IMMEDIATE")
        inside_id, version, open_count = _read_meta(connection)
        if inside_id != str(store_id):
            raise StoreDamagedError()
        if version > STORE_SCHEMA_VERSION:
            raise StoreNewerError()
        older = last_open_count is not None and open_count < last_open_count
        if older and not accept_older_copy:
            raise StoreOlderCopyError()
        open_count += 1
        _set_meta(connection, "open_count", open_count)
        connection.commit()  # exclusive locking mode keeps the lock from here
        return PortableSQLiteDriver(str(database), connection), open_count
    except BaseException:
        connection.close()
        raise


def open_store(
    folder: str | Path,
    memory_key: str,
    *,
    expected_store_id: uuid.UUID | None = None,
    last_open_count: int | None = None,
    accept_older_copy: bool = False,
    drive_facts: DriveFacts | None = None,
) -> PortableStore:
    """Unlock a store and become its only writer. No call here creates a file in it."""
    memory_key = _normalized_key(memory_key)
    folder = Path(folder).absolute()
    database = folder / _DATABASE_FILE
    reserved = _reserve(database)
    try:
        store_id = read_store_id(folder)
        if expected_store_id is not None and store_id != expected_store_id:
            raise WrongStoreError()
        _check_drive_facts(drive_facts)
        if not database.is_file():
            raise StoreMissingError()
        dbapi2 = sqlcipher()
        database_key = derive_database_key(memory_key, store_id)
        try:
            _check_key(database, database_key)
            driver, open_count = _take_lock(
                database, database_key, store_id, last_open_count, accept_older_copy
            )
        except dbapi2.Error as error:
            raise translate_error(error) from None
        except OSError as error:
            kind = DiskFullError if error.errno == errno.ENOSPC else StoreMissingError
            raise kind() from None
    except BaseException:
        _release(reserved)
        raise
    return PortableStore(store_id, open_count, driver, reserved)


class PortableStore:
    """An open store. Leaving it as a context manager closes it."""

    def __init__(
        self,
        store_id: uuid.UUID,
        open_count: int,
        driver: PortableSQLiteDriver,
        reserved: str,
    ) -> None:
        self.store_id = store_id
        self.open_count = open_count
        self.driver = driver  # for backup and restore
        self._reserved: str | None = reserved

    def __enter__(self) -> PortableStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Release the store. A second call does nothing."""
        if self._reserved is None:
            return
        try:
            self.driver.close()
        finally:
            _release(self._reserved)
            self._reserved = None
