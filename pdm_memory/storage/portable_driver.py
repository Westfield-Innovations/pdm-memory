# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
The event-aware SQLite driver on one SQLCipher connection.

Needs the ``portable`` extra; nothing else in the package imports this module.
"""

from __future__ import annotations

import functools
import inspect
import logging
import threading
import uuid
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pdm_memory.storage.base import StoreSnapshot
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
        # The format is pinned, whatever this build of SQLCipher takes by default.
        connection.execute("PRAGMA cipher_compatibility = 4")
        connection.row_factory = dbapi2.Row
        if not mode.startswith("ro"):
            for setting in _SETTINGS:
                connection.execute(f"PRAGMA {setting}")
    except BaseException:
        connection.close()
        raise
    return connection


# Methods that change nothing. Every other public method is taken to write, so one
# added to the SDK later is safe before anyone lists it here.
_READS = frozenset(
    [
        "check_integrity",
        "claims",
        "count",
        "count_below_carried",
        "coverage_gaps",
        "delete_source_event",
        "earlier_revision",
        "entities_visible_in",
        "entities_with_no_live_membership",
        "entity_ids_for_signatures",
        "fields_of",
        "find_by_hash",
        "find_by_hashes",
        "find_by_idempotency_key",
        "find_by_idempotency_keys",
        "find_event_by_hash",
        "get",
        "get_entity",
        "get_many",
        "get_mention",
        "get_source_event",
        "id_in_use",
        "iter_linked_signatures",
        "iter_mentions",
        "iter_source_events",
        "links",
        "list",
        "list_drawers",
        "list_entities",
        "list_for_field",
        "list_source_events",
        "members_of",
        "memberships_of",
        "mentions_for_entity",
        "partition_signatures_by_field",
        "ping",
        "related_entities",
        "relationships_of",
        "signature_fields",
        "signature_memberships_of",
        "signatures_for_entity",
        "signatures_for_event",
        "supports_events",
        "supports_fields",
        "trajectory",
        "unresolved_mentions",
        "update_source_event",
    ]
)
_OWN_TURN = frozenset(
    {"close", "read_snapshot", "reading", "transaction"}
)  # these take turns by themselves
_DONE = object()


def _one_at_a_time(method: Callable[..., Any], reads: bool) -> Callable[..., Any]:
    """The method with the connection to itself; a write is also whole or nothing."""
    if inspect.isgeneratorfunction(method):

        @functools.wraps(method)
        def each(
            self: PortableSQLiteDriver, *args: Any, **kwargs: Any
        ) -> Iterator[Any]:
            found = method(self, *args, **kwargs)
            while True:
                with self._call():
                    item = next(found, _DONE)
                if item is _DONE:
                    return
                yield item

        return each

    @functools.wraps(method)
    def call(self: PortableSQLiteDriver, *args: Any, **kwargs: Any) -> Any:
        if reads:
            with self._call():
                return method(self, *args, **kwargs)
        with self._lock, self.transaction():
            return method(self, *args, **kwargs)

    return call


def _serialised(cls: type[PortableSQLiteDriver]) -> type[PortableSQLiteDriver]:
    for name in dir(cls):
        if not name.startswith("_") and name not in _OWN_TURN:
            setattr(cls, name, _one_at_a_time(getattr(cls, name), name in _READS))
    return cls


@_serialised
class PortableSQLiteDriver(EventfulSQLiteDriver):
    """
    One connection for every thread; calls take turns.

    A transaction belongs to the connection, so whatever any thread writes while one
    is open is part of it. It is saved together or not at all: once any write inside
    it has raised, even where the error was caught, nothing in it is saved and leaving
    it raises. A write outside a transaction is a transaction of its own.
    """

    _JOURNAL_MODE = "PERSIST"

    def __init__(self, db_path: str, connection: Any) -> None:
        self.lost = False  # the drive stopped answering
        self._failed = False  # a write in the open transaction raised
        self._connection: Any | None = connection
        self._reader: int | None = None  # the thread inside read_snapshot()
        # Held for one call, never while an application's own code runs.
        self._lock = threading.RLock()
        super().__init__(db_path=db_path)
        # The base class keeps the transaction depth per thread; here there is one.
        self._local = SimpleNamespace(txn_depth=0)

    def _conn(self) -> Any:
        if self.lost or self._connection is None:
            raise StoreMissingError()
        return self._connection

    @contextmanager
    def _call(self) -> Generator[None]:
        """The connection for one read, with errors as store errors."""
        with self._lock:
            try:
                yield
            except sqlcipher().Error as error:
                raise self._noted(translate_error(error)) from None

    def reading(self) -> bool:
        """Whether this thread is inside read_snapshot()."""
        return self._reader == threading.get_ident()

    @contextmanager
    def read_snapshot(self) -> Generator[StoreSnapshot]:
        """
        One unchanging view, for a backup. Other threads' calls wait until it ends.

        It is refused while a transaction is open, and cannot be written through.
        Do not wait inside it for another thread that uses this store: that thread
        is waiting for the snapshot to end.
        """
        with self._call(), super().read_snapshot() as snapshot:
            self._reader = threading.get_ident()
            try:
                yield snapshot
            finally:
                self._reader = None

    @contextmanager
    def transaction(self) -> Generator[None]:
        """
        A block that is saved together or not at all.

        Leaving it without an error means saved. Only SaveUncertainError leaves that
        open. Inside an open transaction, from any thread, this joins it.
        """
        dbapi2 = sqlcipher()
        with self._lock:
            if self._reader is not None:  # the lock is held, so this is the reader
                raise RuntimeError("a snapshot is read only")
            joined = bool(self._local.txn_depth)
            if not joined:
                connection = self._conn()
                self._begin(connection)
        if joined:
            try:
                yield
            except BaseException as error:
                self._failed = True
                if isinstance(error, dbapi2.Error):
                    raise self._noted(translate_error(error)) from None
                raise
            return
        try:
            yield
        except BaseException as error:
            with self._lock:
                self._local.txn_depth = 0
                self._undo(connection)
            if isinstance(error, dbapi2.Error):
                raise self._noted(translate_error(error)) from None
            if isinstance(error, StoreError):
                self._noted(error)
            raise
        with self._lock:
            self._local.txn_depth = 0
            self._commit(connection)

    def _begin(self, connection: Any) -> None:
        dbapi2 = sqlcipher()
        try:
            if connection.in_transaction:
                connection.rollback()
            connection.execute("BEGIN IMMEDIATE")
            # SQLite can cancel a transaction by itself, and the next write then starts
            # another one. Only this savepoint tells the two apart before the commit.
            connection.execute(f"SAVEPOINT {_BLOCK}")
        except dbapi2.Error as error:
            raise self._noted(translate_error(error)) from None
        self._failed = False
        self._local.txn_depth = 1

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
        with self._lock:
            connection, self._connection = self._connection, None
            if connection is not None:
                connection.close()
