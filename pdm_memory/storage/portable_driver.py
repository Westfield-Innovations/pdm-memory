# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
The event-aware SQLite driver on one SQLCipher connection.

Needs the ``portable`` extra; nothing else in the package imports this module.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver
from pdm_memory.storage.portable_errors import (
    DiskFullError,
    DriveUnsafeError,
    NotSavedError,
    SaveUncertainError,
    StoreDamagedError,
    StoreError,
    StoreInUseError,
    StoreMissingError,
)

logger = logging.getLogger(__name__)

_INSTALL_HINT = (
    'The portable store needs extra packages: pip install "pdm-memory[portable]"'
)
_KEY_INFO = b"pdm-store/v1/database-key"
_SETTINGS = (
    "locking_mode=EXCLUSIVE",
    "journal_mode=PERSIST",
    "synchronous=EXTRA",
    "temp_store=MEMORY",
    "foreign_keys=ON",
)

_FILE_MOVED = 1032  # SQLITE_READONLY_DBMOVED
_ERRORS: dict[int, type[StoreError]] = {
    5: StoreInUseError,  # busy
    6: StoreInUseError,  # locked
    8: DriveUnsafeError,  # read only
    10: StoreMissingError,  # input/output
    11: StoreDamagedError,  # corrupt
    13: DiskFullError,
    14: StoreMissingError,  # cannot open
    26: StoreDamagedError,  # not a database
}
_REFUSED_COMMIT = frozenset({5, 6, 13, 19})  # nothing was written
_BLOCK = "pdm_block"


def translate_error(error: Exception) -> StoreError:
    """The store error for a SQLCipher error, without its text or SQL."""
    if isinstance(error, StoreError):
        return error
    code = getattr(error, "sqlite_errorcode", None) or 0
    if code == _FILE_MOVED:
        return StoreMissingError()
    return _ERRORS.get(code & 0xFF, NotSavedError)()


def sqlcipher() -> Any:
    try:
        from sqlcipher3 import dbapi2
    except ImportError as error:
        raise ImportError(_INSTALL_HINT) from error
    return dbapi2


def derive_database_key(memory_key: str, store_id: uuid.UUID) -> bytes:
    """The raw SQLCipher key for a normalised memory key and its store."""
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    except ImportError as error:
        raise ImportError(_INSTALL_HINT) from error
    derivation = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=store_id.bytes, info=_KEY_INFO
    )
    return derivation.derive(memory_key.encode("ascii"))


def open_connection(path: str | Path, database_key: bytes, *, mode: str) -> Any:
    """Open the database. ``mode`` is the end of the URI: ro&immutable=1, rw or rwc."""
    dbapi2 = sqlcipher()
    # Not resolve(): it turns a mapped Windows drive into a network path.
    uri = f"{Path(path).absolute().as_uri()}?mode={mode}"
    connection = dbapi2.connect(
        uri,
        uri=True,
        timeout=2,
        detect_types=dbapi2.PARSE_DECLTYPES,
        check_same_thread=False,
    )
    try:
        connection.execute(f"PRAGMA key = \"x'{database_key.hex()}'\"")
        connection.row_factory = dbapi2.Row
        if not mode.startswith("ro"):
            for setting in _SETTINGS:
                connection.execute(f"PRAGMA {setting}")
    except BaseException:
        connection.close()
        raise
    return connection


class PortableSQLiteDriver(EventfulSQLiteDriver):
    """One connection for every thread; callers take turns."""

    _JOURNAL_MODE = "PERSIST"

    def __init__(self, db_path: str, connection: Any) -> None:
        self.lost = False  # the drive stopped answering
        self._failed = (
            False  # a write in the current block failed, even if the caller hid it
        )
        self._connection: Any | None = connection
        super().__init__(db_path=db_path)

    def _conn(self) -> Any:
        if self.lost or self._connection is None:
            raise StoreMissingError()
        return self._connection

    @contextmanager
    def transaction(self) -> Generator[None]:
        """
        A block that is saved together or not at all.

        Leaving it without an error means saved. Only SaveUncertainError leaves that open.
        """
        if getattr(self._local, "txn_depth", 0):
            with self._inner_transaction():
                yield
            return
        connection = self._conn()
        dbapi2 = sqlcipher()
        try:
            if connection.in_transaction:  # left by a write that failed outside a block
                connection.rollback()
            connection.execute("BEGIN IMMEDIATE")
            # SQLite can cancel a transaction by itself, and the next write then starts
            # another one. Only this savepoint tells the two apart before the commit.
            connection.execute(f"SAVEPOINT {_BLOCK}")
        except dbapi2.Error as error:
            raise self._noted(translate_error(error)) from None
        self._failed = False
        self._local.txn_depth = 1
        try:
            yield
        except BaseException as error:
            self._local.txn_depth = 0
            self._undo(connection)
            if isinstance(error, dbapi2.Error):
                raise self._noted(translate_error(error)) from None
            if isinstance(error, StoreError):
                self._noted(error)
            raise
        self._local.txn_depth = 0
        self._commit(connection)

    @contextmanager
    def _inner_transaction(self) -> Generator[None]:
        dbapi2 = sqlcipher()
        try:
            with super().transaction():
                yield
        except dbapi2.Error as error:
            # save_many catches this and carries on, so the outer block has to know.
            failure = self._noted(translate_error(error))
            self._failed |= isinstance(failure, (DiskFullError, StoreMissingError))
            raise

    def _commit(self, connection: Any) -> None:
        dbapi2 = sqlcipher()
        try:
            if self._failed or self.lost:
                raise NotSavedError()
            connection.execute(f"RELEASE {_BLOCK}")
        except (dbapi2.Error, NotSavedError):
            self._undo(connection)
            raise (StoreMissingError() if self.lost else NotSavedError()) from None
        try:
            connection.commit()
        except dbapi2.Error as error:
            refused = (
                getattr(error, "sqlite_errorcode", None) or 0
            ) & 0xFF in _REFUSED_COMMIT
            self._undo(connection)
            if refused:
                raise translate_error(error) from None
            self.lost = True
            raise SaveUncertainError() from None

    def _noted(self, error: StoreError) -> StoreError:
        if isinstance(error, StoreMissingError):
            self.lost = True
        return error

    def _undo(self, connection: Any) -> None:
        try:
            connection.rollback()
        except (
            sqlcipher().Error
        ):  # a drive that is gone cannot roll back; the journal does
            logger.debug("[PDM-Portable] rollback failed")

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()
