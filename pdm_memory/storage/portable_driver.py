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
from pathlib import Path
from typing import Any

from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver
from pdm_memory.storage.portable_errors import StoreError, StoreMissingError

logger = logging.getLogger(__name__)

_INSTALL_HINT = 'The portable store needs extra packages: pip install "pdm-memory[portable]"'
_KEY_INFO = b"pdm-store/v1/database-key"
_SETTINGS = (
    "locking_mode=EXCLUSIVE",
    "journal_mode=PERSIST",
    "synchronous=EXTRA",
    "temp_store=MEMORY",
    "foreign_keys=ON",
)


def _sqlcipher() -> Any:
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
    derivation = HKDF(algorithm=hashes.SHA256(), length=32, salt=store_id.bytes, info=_KEY_INFO)
    return derivation.derive(memory_key.encode("ascii"))


def open_connection(path: str | Path, database_key: bytes, *, mode: str) -> Any:
    """Open the database. ``mode`` is the end of the URI: ro&immutable=1, rw or rwc."""
    dbapi2 = _sqlcipher()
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
        self._connection: Any | None = connection
        super().__init__(db_path=db_path)

    def _conn(self) -> Any:
        if self.lost or self._connection is None:
            raise StoreMissingError()
        return self._connection

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()
