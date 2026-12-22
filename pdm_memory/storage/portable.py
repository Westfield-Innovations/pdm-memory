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
import uuid
from datetime import datetime, timezone
from pathlib import Path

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
    StoreMissingError,
)

KEY_LABEL = "PDMKEY"
STORE_SCHEMA_VERSION = 1

_STORE_FILE = "store.json"
_DATABASE_FILE = "memory.pdmstore"
_FORMAT = "pdm-store"
_FORMAT_VERSION = 1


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
