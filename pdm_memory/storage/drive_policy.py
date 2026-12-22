# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Which drives may hold a portable store: facts in, a plain reason out."""

from __future__ import annotations

from dataclasses import dataclass

MIN_FREE_BYTES = 32 * 1024 * 1024

_KINDS = frozenset({"fixed", "removable"})
_FILE_SYSTEMS = frozenset({"ntfs", "exfat", "fat32", "refs"})
_BUSES = frozenset({"usb", "sata", "ata", "nvme", "sd", "mmc", "sas", "scsi", "raid"})

_OTHER_KIND = "This kind of drive cannot hold a memory."


@dataclass(frozen=True)
class DriveFacts:
    """What the operating system said. None means it did not answer."""

    kind: str | None = None  # "fixed", "removable", "network", "optical", "ramdisk"
    file_system: str | None = (
        None  # as Windows names it: "NTFS", "exFAT", "FAT32", "ReFS"
    )
    bus: str | None = (
        None  # "usb", "sata", "ata", "nvme", "sd", "mmc", "sas", "scsi", "raid", "virtual"
    )
    cloud_folder: bool | None = None
    lock_works: bool | None = None
    write_works: bool | None = None
    free_bytes: int | None = None


def check_drive(facts: DriveFacts) -> str | None:
    """Why the drive is refused, or None. An unanswered question is a refusal."""
    if facts.kind == "network":
        return (
            "This is a network drive. Use a drive that is plugged into this computer."
        )
    if facts.kind not in _KINDS:
        return _OTHER_KIND
    if (facts.file_system or "").lower() not in _FILE_SYSTEMS:
        return "This drive's format is not supported. Use exFAT or NTFS."
    if facts.bus not in _BUSES:
        return "This is not a real drive. It may belong to a sync program."
    if facts.cloud_folder is not False:
        return "This folder is copied to the cloud. Choose one that is not."
    if facts.lock_works is not True:
        return "This drive cannot stop two programs from writing at once."
    if facts.write_works is not True:
        return "This drive cannot be written to."
    if facts.free_bytes is None or facts.free_bytes < MIN_FREE_BYTES:
        return "This drive is almost full. Free at least 32 MB."
    return None
