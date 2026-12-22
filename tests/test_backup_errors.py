from pathlib import Path
from types import SimpleNamespace

from pdm_memory.io.backup_errors import (
    AlreadyRestoredError,
    BackupError,
    WrongSecretError,
)


def test_every_error_has_the_documented_code():
    assert {kind.__name__: kind.code for kind in BackupError.__subclasses__()} == {
        "RecoverySecretError": "secret_malformed",
        "WrongSecretError": "wrong_secret",
        "NotABackupError": "not_a_backup",
        "UnsupportedBackupError": "unsupported_version",
        "DamagedBackupError": "damaged",
        "InvalidBackupError": "invalid",
        "BackupLimitError": "limit_exceeded",
        "BackupSourceError": "source_unsupported",
        "AlreadyRestoredError": "already_restored",
        "DestinationError": "destination_refused",
    }


def test_the_two_fixed_messages():
    assert str(WrongSecretError()) == (
        "This recovery secret does not open this file, or the start of the file is damaged."
    )
    copy = SimpleNamespace(destination=Path("/drive/pdm-restored-1.db"))
    error = AlreadyRestoredError(copy)
    assert error.existing is copy
    assert str(error) == (
        "This backup is already restored at /drive/pdm-restored-1.db. Nothing was written. "
        "To restore it again, first move or delete that copy."
    )
