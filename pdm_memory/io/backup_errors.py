# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Errors of the portable backup. None carries a recovery secret or memory text."""

from __future__ import annotations

from typing import Any


class BackupError(Exception):
    """Base of every backup error. ``code`` is stable; the message is for people."""

    code: str


class RecoverySecretError(BackupError):
    code = "secret_malformed"


class WrongSecretError(BackupError):
    code = "wrong_secret"

    def __init__(self) -> None:
        super().__init__(
            "This recovery secret does not open this file, or the start of the file is damaged."
        )


class NotABackupError(BackupError):
    code = "not_a_backup"


class UnsupportedBackupError(BackupError):
    code = "unsupported_version"


class DamagedBackupError(BackupError):
    code = "damaged"


class InvalidBackupError(BackupError):
    code = "invalid"


class BackupLimitError(BackupError):
    code = "limit_exceeded"


class BackupSourceError(BackupError):
    code = "source_unsupported"


class AlreadyRestoredError(BackupError):
    """A copy of this backup is at the destination; ``existing`` describes it."""

    code = "already_restored"

    def __init__(self, existing: Any) -> None:
        super().__init__(
            f"This backup is already restored at {existing.destination}. Nothing was written. "
            "To restore it again, first move or delete that copy."
        )
        self.existing = existing


class DestinationError(BackupError):
    code = "destination_refused"
