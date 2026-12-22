# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Errors of the portable store. None carries a key or memory text."""

from __future__ import annotations


class StoreError(RuntimeError):
    """Base of every portable store error. ``code`` is stable; the message is for people."""

    code: str
    message: str

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(detail or self.message)


class KeyMistypedError(StoreError):
    code = "key_mistyped"
    message = "That memory key has a typing mistake. Check it and try again."


class WrongKeyError(StoreError):
    code = "wrong_key"
    message = (
        "Wrong key, or the start of the file is damaged. Nothing was changed."
    )


class StoreMissingError(StoreError):
    code = "store_missing"
    message = "The memory is not there. Connect its drive and try again."


class StoreExistsError(StoreError):
    code = "store_exists"
    message = "This folder is not empty. Choose another place for a new memory."


class WrongStoreError(StoreError):
    code = "wrong_store"
    message = "This is a different memory from the one you asked for."


class StoreInUseError(StoreError):
    code = "store_in_use"
    message = "This memory is already open in another program. Close it there first."


class StoreNewerError(StoreError):
    code = "store_newer_than_app"
    message = (
        "A newer version of PDM Memory made this memory. Update PDM Memory to open it."
    )


class StoreOlderCopyError(StoreError):
    code = "store_older_copy"
    message = "This is an older copy of a memory you have used here since."


class StoreDamagedError(StoreError):
    code = "store_damaged"
    message = "This memory is damaged."


class DriveUnsafeError(StoreError):
    code = "drive_unsafe"
    message = "This drive cannot hold a memory safely."


class DiskFullError(StoreError):
    code = "disk_full"
    message = "The drive is full. Nothing was saved. Earlier memories are safe."


class NotSavedError(StoreError):
    code = "not_saved"
    message = "Nothing was saved. Earlier memories are safe."


class SaveUncertainError(StoreError):
    code = "save_uncertain"
    message = (
        "The drive stopped answering during a save. It may or may not have been saved."
    )


class UnknownCollectionError(StoreError):
    code = "unknown_collection"
    message = "There is no such collection in this memory."
