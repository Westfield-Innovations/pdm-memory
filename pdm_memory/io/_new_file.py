# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Write beside a destination, then take its name without overwriting anything."""

from __future__ import annotations

import contextlib
import os
import secrets
from pathlib import Path

from pdm_memory.io.backup_errors import DestinationError


def temporary_name(destination: Path, purpose: str) -> Path:
    return destination.with_name(f".{destination.name}.{purpose}-{secrets.token_hex(4)}")


def _flush_to_disk(path: Path, flags: int) -> None:
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _claim_and_replace(temporary: Path, destination: Path) -> None:
    """Without hard links: take the free name, then move the file over it."""
    claim = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.close(claim)
        os.replace(temporary, destination)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(destination)
        raise


def move_into_place(temporary: Path, destination: Path) -> None:
    """Flush ``temporary`` to disk and give it the name ``destination``, if that is free."""
    _flush_to_disk(temporary, os.O_RDWR)
    try:
        try:
            os.link(temporary, destination)  # one step: no empty file is left by a kill
        except FileExistsError:
            raise
        except (OSError, NotImplementedError):
            _claim_and_replace(temporary, destination)
        else:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
    except FileExistsError:
        raise DestinationError(f"{destination} already exists. Nothing was overwritten.") from None
    # Makes the new name itself durable; Windows cannot open a folder this way.
    with contextlib.suppress(OSError):
        _flush_to_disk(destination.parent, os.O_RDONLY)
