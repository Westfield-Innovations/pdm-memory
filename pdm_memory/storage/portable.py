# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
A portable memory store: a folder holding one encrypted database.

Needs the ``portable`` extra. SQLCipher is used under its BSD-style licence, whose
notice any application that ships it must show.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from typing_extensions import Self

from pdm_memory.io.backup_errors import RecoverySecretError
from pdm_memory.io.recovery_secret import new_recovery_secret, normalize_recovery_secret
from pdm_memory.memory import Memory
from pdm_memory.storage.base import BaseStorage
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
    NotSavedError,
    SaveUncertainError,
    StoreDamagedError,
    StoreError,
    StoreExistsError,
    StoreInUseError,
    StoreMissingError,
    StoreNewerError,
    StoreOlderCopyError,
    UnknownCollectionError,
    WrongKeyError,
    WrongStoreError,
)
from pdm_memory.storage.schema import hash_fact_text

KEY_LABEL = "PDMKEY"
STORE_SCHEMA_VERSION = 1

_STORE_FILE = "store.json"
_DATABASE_FILE = "memory.pdmstore"
_FORMAT = "pdm-store"
_FORMAT_VERSION = 1
_JOURNAL_SUFFIX = "-journal"
_PAGE_SIZE = 4096  # of cipher format 4
_OWN_FILES = frozenset({_STORE_FILE, _DATABASE_FILE, _DATABASE_FILE + _JOURNAL_SUFFIX})
_ABANDONED_AFTER = 3600  # seconds; making a store takes a few
_NOT_READABLE = frozenset(
    {11, 26}
)  # corrupt, not a database: what a wrong key looks like

# Databases open in this program. POSIX drops a process's locks when any handle of the
# file is closed, so a second open must be refused before the file is touched.
_open_databases: set[str] = set()
_open_databases_lock = threading.Lock()

_NOT_ALLOWED = "This computer does not allow that on this drive or folder."
_OS_ERRORS: dict[int, type[StoreError]] = {
    errno.ENOSPC: DiskFullError,
    errno.EDQUOT: DiskFullError,
    errno.ENOENT: StoreMissingError,
    errno.ENOTDIR: StoreMissingError,
    errno.EIO: StoreMissingError,
    errno.ENODEV: StoreMissingError,
    errno.ENXIO: StoreMissingError,
    errno.EEXIST: StoreExistsError,
    errno.ENOTEMPTY: StoreExistsError,
}


def _os_error(error: OSError, otherwise: type[StoreError]) -> StoreError:
    """The store error for a refusal by the operating system."""
    if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return DriveUnsafeError(_NOT_ALLOWED)
    return _OS_ERRORS.get(error.errno or 0, otherwise)()


def _is_network_path(path: str) -> bool:
    """Whether a Windows path names a share, ``\\\\server\\share``."""
    path = path.replace("/", "\\").upper()
    if path.startswith(("\\\\?\\", "\\\\.\\")):  # the long form of a path
        return path[4:].startswith("UNC\\")
    return path.startswith("\\\\")


def _is_link(path: Path) -> bool:
    junction = getattr(os.path, "isjunction", None)  # Python 3.12 on
    return path.is_symlink() or bool(junction and junction(path))


def new_memory_key() -> str:
    return new_recovery_secret(label=KEY_LABEL)


def _normalized_key(memory_key: str) -> str:
    try:
        return normalize_recovery_secret(memory_key, label=KEY_LABEL)
    except RecoverySecretError:
        raise KeyMistypedError() from None


def _check_network_path(folder: Path, drive_facts: DriveFacts | None) -> None:
    """A share is refused even when nobody asked Windows about the drive."""
    if drive_facts is None and os.name == "nt" and _is_network_path(str(folder)):
        _check_drive_facts(DriveFacts(kind="network"))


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
    except OSError as error:
        raise _os_error(error, StoreMissingError) from None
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
    connection = open_connection(
        database, derive_database_key(memory_key, store_id), mode="rwc"
    )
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
            {"format": _FORMAT, "version": _FORMAT_VERSION, "store_id": str(store_id)},
            out,
        )
        out.flush()
        os.fsync(out.fileno())


def _remove_abandoned(folder: Path) -> None:
    """
    Remove what a killed create_store of this folder left beside it.

    Only a folder with the exact name it gives, holding nothing but its files and
    untouched for an hour. It never got its real name, so no memory was saved in it.
    """
    name = re.compile(rf"\.{re.escape(folder.name)}\.creating-[0-9a-f]{{32}}")
    with contextlib.suppress(OSError):  # tidying up never stops a create
        for path in folder.parent.iterdir():
            if (
                name.fullmatch(path.name)
                and not _is_link(path)
                and path.is_dir()
                and time.time() - path.stat().st_mtime > _ABANDONED_AFTER
                and all(f.name in _OWN_FILES and f.is_file() for f in path.iterdir())
            ):
                shutil.rmtree(path, ignore_errors=True)


def _flush_folder(folder: Path) -> None:
    """Ask for a folder's names to reach the drive. Windows offers no way to."""
    with contextlib.suppress(OSError):
        descriptor = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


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
    _check_network_path(folder, drive_facts)
    store_id = uuid.uuid4()
    dbapi2 = sqlcipher()
    building = None
    removed = False
    try:
        if os.path.lexists(folder):
            if _is_link(folder):
                raise StoreExistsError("This is a link. Choose a real folder.")
            if not folder.is_dir() or any(folder.iterdir()):
                raise StoreExistsError()
        _remove_abandoned(folder)
        temporary = folder.parent / f".{folder.name}.creating-{uuid.uuid4().hex}"
        # Not mkdtemp: its 0o700 mode limits a Windows folder to the current user
        # (Python 3.12.4 on), the rename keeps that, and another PC could not open it.
        os.mkdir(temporary)
        building = temporary
        _build(building, memory_key, store_id, collection)
        if folder.is_dir():
            folder.rmdir()  # Windows cannot rename over a folder
            removed = True
        os.replace(building, folder)
    except BaseException as error:
        if building is not None:
            shutil.rmtree(building, ignore_errors=True)
        if removed:  # the person's own empty folder goes back
            with contextlib.suppress(OSError):
                os.mkdir(folder)
        if isinstance(error, dbapi2.Error):
            raise translate_error(error) from None
        if isinstance(error, OSError):
            raise _os_error(error, NotSavedError) from None
        raise
    _flush_folder(folder.parent)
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
    size = database.stat().st_size
    unfinished = journal.is_file() and journal.stat().st_size
    # Any key "opens" an empty file. Only a journal can explain part of a page.
    if size == 0 or (size % _PAGE_SIZE and not unfinished):
        raise StoreDamagedError()
    try:
        _read_once(database, database_key, mode="ro&immutable=1")
        return
    except dbapi2.Error as error:
        if _code_of(error) not in _NOT_READABLE:
            raise
        if not unfinished:
            raise (
                WrongKeyError() if _code_of(error) == 26 else StoreDamagedError()
            ) from None
    # The first page may be half-written. Try the key where a rollback can do no harm.
    with tempfile.TemporaryDirectory() as folder:
        for source in (database, journal):
            shutil.copyfile(source, Path(folder) / source.name)
        copy = Path(folder) / database.name
        try:
            _read_once(copy, database_key, mode="rw")
        except dbapi2.Error as error:
            if _code_of(error) != 26:
                raise
            if copy.stat().st_size % _PAGE_SIZE:
                raise StoreDamagedError() from None
            raise WrongKeyError() from None


def _read_meta(connection: Any) -> tuple[str, int, int]:
    """The store ID, schema version and open count kept inside the database."""
    try:
        meta = dict(
            connection.execute("SELECT name, value FROM pdm_store_meta").fetchall()
        )
        return meta["store_id"], int(meta["schema_version"]), int(meta["open_count"])
    except (KeyError, ValueError):
        raise StoreDamagedError() from None
    except sqlcipher().Error as error:
        if _code_of(error) == 1:  # no such table
            raise StoreDamagedError() from None
        raise


def _set_meta(connection: Any, name: str, value: int) -> None:
    connection.execute(
        "UPDATE pdm_store_meta SET value = ? WHERE name = ?", (str(value), name)
    )


def _keep_a_copy(database: Path, version: int, open_count: int) -> None:
    """
    Copy the closed database aside before its tables are changed.

    The first copy of a version is never overwritten. A later attempt, after more
    openings, is copied under a name with the open count, so it is current too.
    """
    name = f"{database.stem}.before-{version}"
    target = database.with_name(f"{name}{database.suffix}")
    if target.exists():
        target = database.with_name(f"{name}.open-{open_count}{database.suffix}")
    temporary = target.with_name(f"{target.name}.copying")
    try:
        shutil.copyfile(database, temporary)
        with open(temporary, "r+b") as copied:
            os.fsync(copied.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _locked_connection(
    database: Path, database_key: bytes, store_id: uuid.UUID
) -> tuple[Any, int, int]:
    """A connection inside a write transaction, with the schema version and open count."""
    connection = open_connection(database, database_key, mode="rw")
    try:
        connection.execute("BEGIN IMMEDIATE")
        inside_id, version, open_count = _read_meta(connection)
        if inside_id != str(store_id):
            raise StoreDamagedError()
        if version > STORE_SCHEMA_VERSION:
            raise StoreNewerError()
    except BaseException:
        connection.close()
        raise
    return connection, version, open_count


def _take_lock(
    database: Path,
    database_key: bytes,
    store_id: uuid.UUID,
    last_open_count: int | None,
    accept_older_copy: bool,
) -> tuple[PortableSQLiteDriver, int]:
    """Check the inside, count this opening, keep the lock and bring the tables up to date."""
    connection, version, open_count = _locked_connection(
        database, database_key, store_id
    )
    try:
        older = last_open_count is not None and open_count < last_open_count
        if older and not accept_older_copy:
            raise StoreOlderCopyError()
        if version < STORE_SCHEMA_VERSION:
            connection.rollback()
            connection.execute("PRAGMA journal_mode=DELETE")  # one whole file to copy
            connection.close()
            _keep_a_copy(database, version, open_count)
            connection, _, count_now = _locked_connection(
                database, database_key, store_id
            )
            if count_now != open_count:  # another program opened it while it was closed
                raise StoreInUseError()
        open_count += 1
        _set_meta(connection, "open_count", open_count)
        connection.commit()  # exclusive locking mode keeps the lock from here
        driver = PortableSQLiteDriver(
            str(database), connection
        )  # updates the SDK's tables
        if version < STORE_SCHEMA_VERSION:
            with driver.transaction():
                _set_meta(connection, "schema_version", STORE_SCHEMA_VERSION)
        return driver, open_count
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
    _check_network_path(folder, drive_facts)
    database = folder / _DATABASE_FILE
    reserved = _reserve(database)
    try:
        store_id = read_store_id(folder)
        if expected_store_id is not None and store_id != expected_store_id:
            raise WrongStoreError()
        _check_drive_facts(drive_facts)
        try:
            if not stat.S_ISREG(os.stat(database).st_mode):
                raise StoreMissingError()
        except OSError as error:
            raise _os_error(error, StoreMissingError) from None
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
            raise _os_error(error, StoreMissingError) from None
    except BaseException:
        _release(reserved)
        raise
    return PortableStore(store_id, open_count, driver, reserved)


@dataclass(frozen=True)
class StoreCollection:
    id: str
    name: str
    created_at: datetime


def _stored_collection(row: tuple[str, str, str]) -> StoreCollection:
    return StoreCollection(row[0], row[1], datetime.fromisoformat(row[2]))


class _BlockStorage:
    """The driver as one use() block sees it: every call is refused after the block."""

    def __init__(self, driver: PortableSQLiteDriver) -> None:
        self._driver = driver
        self._ended = False

    def end(self) -> None:
        with self._driver._lock:  # a call already running finishes inside the block
            self._ended = True

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._driver, name)
        if not callable(value):
            return value

        def call(*args: Any, **kwargs: Any) -> Any:
            with self._driver._lock:
                if self._ended:
                    raise RuntimeError(
                        "this memory's use() block has ended; open a new block"
                    )
                return value(*args, **kwargs)

        return call


# Registered, not inherited: inherited methods would get past __getattr__.
BaseStorage.register(_BlockStorage)


class _BlockMemory(Memory):
    def close(self) -> None:
        """The connection is the store's: PortableStore.close() releases it."""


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
        self.driver = driver  # for backup and restore; read and write through use()
        self._reserved: str | None = reserved
        self._lock = threading.Lock()  # one connection, one caller at a time
        self._holder: int | None = None  # the thread inside use()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @contextmanager
    def _turn(self) -> Generator[None]:
        """The connection for one caller; a call from inside its own use() block has it."""
        # A thread reading a snapshot has the connection already. Waiting here for a
        # block that is itself waiting for the snapshot would never end.
        if self._holder == threading.get_ident() or self.driver.reading():
            yield
            return
        with self._lock:
            yield

    @contextmanager
    def _block(self) -> Generator[None]:
        """One transaction. The caller holds the lock."""
        try:
            with self.driver.transaction():
                yield
        except SaveUncertainError:
            self._close()  # nothing more is written until the drive is looked at again
            raise

    def _require(self, collection_id: str) -> None:
        query = "SELECT 1 FROM pdm_store_collections WHERE id = ?"
        if self.driver._conn().execute(query, (collection_id,)).fetchone() is None:
            raise UnknownCollectionError()

    def collections(self) -> list[StoreCollection]:
        with self._turn(), self.driver._call():
            rows = self.driver._conn().execute(
                "SELECT id, name, created_at FROM pdm_store_collections ORDER BY created_at, rowid"
            )
            return [_stored_collection(row) for row in rows.fetchall()]

    def create_collection(self, name: str) -> StoreCollection:
        name = _collection_name(name)
        with self._turn(), self._block():
            row = _insert_collection(self.driver, name)
        return _stored_collection(row)

    @contextmanager
    def use(self, collection_id: str) -> Generator[Memory]:
        """
        One collection's memory, for one all-or-nothing block.

        Leaving the block without an error means saved. If any write in the block
        raises, even where the error was caught, nothing from the block is saved and
        leaving it raises. Blocks take turns and do not nest.

        Threads started by the block may use its ``memory``, and join the block; wait
        for them before leaving it. They must not call the store, which is waiting for
        the block to end. The ``memory`` refuses to work after the block.
        """
        if self._holder == threading.get_ident():
            raise RuntimeError(
                "this thread is already inside a use() block of this store"
            )
        if self.driver.reading():
            raise RuntimeError("use() cannot be called inside a snapshot")
        with self._lock:
            self._holder = threading.get_ident()
            try:
                with self._block():
                    self._require(collection_id)
                    storage = _BlockStorage(self.driver)
                    try:
                        yield _BlockMemory(
                            storage=cast(BaseStorage, storage), user=collection_id
                        )
                    finally:
                        storage.end()
            finally:
                self._holder = None

    def find_save(
        self, collection_id: str, *, idempotency_key: str, text: str
    ) -> str | None:
        """The id of a save whose outcome was uncertain, or None if it is not here."""
        with self._turn(), self.driver._call():
            self._require(collection_id)
            key = idempotency_key.strip()
            found = (
                self.driver.find_by_idempotency_key(key, user=collection_id)
                if key
                else None
            )
            if found is None:
                # A save that repeats a text returns the first memory's id and keeps no key.
                found = self.driver.find_by_hash(
                    hash_fact_text(text.strip()[:500]), user=collection_id
                )
            return found.id if found else None

    def close(self) -> None:
        """Release the store. A second call does nothing."""
        if self._holder == threading.get_ident():
            raise RuntimeError("close() cannot be called inside a use() block")
        if self.driver.reading():
            raise RuntimeError("close() cannot be called inside a snapshot")
        with self._lock:
            self._close()

    def _close(self) -> None:
        if self._reserved is None:
            return
        try:
            if not self.driver.lost:
                with self.driver._lock:
                    self._check_and_tidy()
        finally:
            try:
                self.driver.close()
            finally:
                _release(self._reserved)
                self._reserved = None

    def _check_and_tidy(self) -> None:
        """Look for damage and, if there is none, leave a single file behind."""
        dbapi2 = sqlcipher()
        connection = self.driver._conn()
        try:
            if connection.in_transaction:
                connection.rollback()
            damaged = bool(
                connection.execute("PRAGMA cipher_integrity_check").fetchall()
            )
            quick = connection.execute("PRAGMA quick_check").fetchall()
            damaged = damaged or [row[0] for row in quick] != ["ok"]
        except dbapi2.Error as error:
            failure = translate_error(error)
            raise (
                failure
                if isinstance(failure, StoreMissingError)
                else StoreDamagedError()
            ) from None
        if damaged:  # SQLite refuses to write once it has seen damage
            raise StoreDamagedError()
        try:
            connection.execute("PRAGMA journal_mode=DELETE")
        except dbapi2.Error as error:
            raise translate_error(error) from None
