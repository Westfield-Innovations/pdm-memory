from dataclasses import fields, replace

import pytest

from pdm_memory.storage.drive_policy import MIN_FREE_BYTES, DriveFacts, check_drive

GOOD = DriveFacts("removable", "exFAT", "usb", False, True, True, MIN_FREE_BYTES)


def test_a_usb_stick_and_an_inside_disk_are_allowed():
    assert check_drive(GOOD) is None
    assert (
        check_drive(replace(GOOD, kind="fixed", file_system="ntfs", bus="nvme")) is None
    )


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"kind": "network"}, "network"),
        ({"kind": "optical"}, "kind of drive"),
        ({"file_system": "NFS"}, "format"),
        ({"bus": "virtual"}, "sync program"),
        ({"cloud_folder": True}, "cloud"),
        ({"lock_works": False}, "two programs"),
        ({"write_works": False}, "written"),
        ({"free_bytes": MIN_FREE_BYTES - 1}, "32 MB"),
    ],
)
def test_an_unsafe_drive_is_refused_with_the_reason(change, word):
    assert word in check_drive(replace(GOOD, **change))


@pytest.mark.parametrize("field", [field.name for field in fields(DriveFacts)])
def test_an_unanswered_question_is_a_refusal(field):
    assert check_drive(replace(GOOD, **{field: None}))
