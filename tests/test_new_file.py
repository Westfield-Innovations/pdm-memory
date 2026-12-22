"""A finished file takes its name in one step, flushed, and over nothing."""

import errno
import os

import pytest

from pdm_memory.io._new_file import move_into_place
from pdm_memory.io.backup_errors import DestinationError


@pytest.fixture()
def names(tmp_path):
    temporary = tmp_path / ".new.writing-1"
    temporary.write_bytes(b"complete")
    return temporary, tmp_path / "new"


def no_links(*_):
    raise OSError(errno.EPERM, "no hard links here")


def only(path):
    return [item.name for item in path.parent.iterdir()] == [path.name]


def test_the_file_takes_its_name_without_an_empty_one_first(names, monkeypatch):
    temporary, destination = names

    def unexpected(*_):
        raise AssertionError("the name was claimed and then replaced")

    monkeypatch.setattr(os, "replace", unexpected)
    move_into_place(temporary, destination)
    assert destination.read_bytes() == b"complete" and only(destination)


def test_without_hard_links_the_name_is_claimed_first(names, monkeypatch):
    temporary, destination = names
    monkeypatch.setattr(os, "link", no_links)
    move_into_place(temporary, destination)
    assert destination.read_bytes() == b"complete" and only(destination)


@pytest.mark.parametrize("links", [True, False])
def test_an_existing_file_is_left_alone(names, monkeypatch, links):
    temporary, destination = names
    destination.write_bytes(b"keep")
    if not links:
        monkeypatch.setattr(os, "link", no_links)
    with pytest.raises(DestinationError):
        move_into_place(temporary, destination)
    assert destination.read_bytes() == b"keep"


def test_a_failed_replace_gives_the_claim_up(names, monkeypatch):
    temporary, destination = names
    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(os, "replace", no_links)
    with pytest.raises(OSError, match="no hard links"):
        move_into_place(temporary, destination)
    assert not destination.exists()


def test_the_file_is_flushed_before_it_is_named_and_the_folder_after(names, monkeypatch):
    temporary, destination = names
    file, folder = temporary.stat().st_ino, temporary.parent.stat().st_ino
    real, flushed = os.fsync, []

    def recording(descriptor):
        flushed.append((os.fstat(descriptor).st_ino, destination.exists()))
        real(descriptor)

    monkeypatch.setattr(os, "fsync", recording)
    move_into_place(temporary, destination)
    expected = [(file, False)] + ([(folder, True)] if os.name != "nt" else [])
    assert flushed == expected
