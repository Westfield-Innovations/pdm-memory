"""The store folder: create, open, use and close."""

import hashlib
import json
import os

import pytest

pytest.importorskip("sqlcipher3")

from pdm_memory.storage import portable  # noqa: E402
from pdm_memory.storage.drive_policy import DriveFacts  # noqa: E402
from pdm_memory.storage.portable import create_store, new_memory_key, read_store_id  # noqa: E402
from pdm_memory.storage.portable_errors import (  # noqa: E402
    DriveUnsafeError,
    KeyMistypedError,
    StoreDamagedError,
    StoreExistsError,
    StoreMissingError,
)

KEY = "PDMKEY-0123-4567-89AB-CDEF-GHJK-MNPQ-RS4S"

# SHA-256 of the schema of a new store, by STORE_SCHEMA_VERSION.
SCHEMA_FINGERPRINTS = {1: "1d88fd7dea8d27181f913bdbcc16247daaecc175ca48026bf15a20e14bca0bcb"}


@pytest.fixture()
def store_folder(tmp_path):
    folder = tmp_path / "PDM Memory"
    create_store(folder, KEY)
    return folder


def contents(folder):
    return {path.name: path.read_bytes() for path in sorted(folder.iterdir())}


def test_a_new_memory_key_is_a_memory_key():
    assert new_memory_key().startswith("PDMKEY-") and new_memory_key() != new_memory_key()


@pytest.mark.parametrize("name", ["PDM Memory", "Mémoire #1 100%"])
def test_a_new_store_has_two_files_and_no_names(tmp_path, name):
    store_id = create_store(tmp_path / name, KEY, collection="Family")
    assert sorted(path.name for path in (tmp_path / name).iterdir()) == [
        "memory.pdmstore",
        "store.json",
    ]
    assert json.loads((tmp_path / name / "store.json").read_text("utf-8")) == {
        "format": "pdm-store",
        "version": 1,
        "store_id": str(store_id),
    }
    assert read_store_id(tmp_path / name) == store_id
    assert b"Family" not in (tmp_path / name / "memory.pdmstore").read_bytes()
    assert os.listdir(tmp_path) == [name]


def test_an_empty_folder_becomes_a_store(tmp_path):
    (tmp_path / "empty").mkdir()
    create_store(tmp_path / "empty", KEY)
    assert read_store_id(tmp_path / "empty")


def test_create_never_touches_a_folder_with_something_in_it(tmp_path, store_folder):
    other = tmp_path / "other"
    other.mkdir()
    (other / "holiday.jpg").write_bytes(b"not ours")
    for folder in (other, store_folder, other / "holiday.jpg"):
        before = contents(folder) if folder.is_dir() else folder.read_bytes()
        with pytest.raises(StoreExistsError):
            create_store(folder, KEY)
        assert (contents(folder) if folder.is_dir() else folder.read_bytes()) == before


def test_a_mistyped_key_creates_nothing(tmp_path):
    with pytest.raises(KeyMistypedError):
        create_store(tmp_path / "s", KEY[:-1])
    assert os.listdir(tmp_path) == []


def test_a_blank_collection_name_creates_nothing(tmp_path):
    with pytest.raises(ValueError):
        create_store(tmp_path / "s", KEY, collection="  ")
    assert os.listdir(tmp_path) == []


def test_a_refused_drive_creates_nothing(tmp_path):
    with pytest.raises(DriveUnsafeError, match="network"):
        create_store(tmp_path / "s", KEY, drive_facts=DriveFacts(kind="network"))
    assert os.listdir(tmp_path) == []


def test_a_failure_halfway_leaves_nothing(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("the drive went away")

    monkeypatch.setattr(os, "replace", fail)
    monkeypatch.setattr(os, "rename", fail)
    with pytest.raises(OSError, match="went away"):
        create_store(tmp_path / "s", KEY)
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        '{"format": "pdm-store", "version": 1}',
        '{"format": "pdm-store", "version": 2, "store_id": "00000000-0000-4000-8000-000000000001"}',
        '{"format": "pdm-store", "version": true, "store_id": "00000000-0000-4000-8000-000000000001"}',
        '{"format": "pdm-store", "version": 1, "store_id": "nonsense"}',
        '{"format": "pdm-store", "version": 1, "store_id": "00000000-0000-4000-8000-000000000001",'
        ' "name": "x"}',
    ],
)
def test_a_store_file_that_is_not_the_format_is_damage(tmp_path, text):
    (tmp_path / "store.json").write_text(text, "utf-8")
    with pytest.raises(StoreDamagedError):
        read_store_id(tmp_path)


def test_no_store_file_is_a_missing_store(tmp_path):
    with pytest.raises(StoreMissingError):
        read_store_id(tmp_path)


def test_the_schema_has_not_changed_without_a_new_version(tmp_path):
    store_id = create_store(tmp_path / "s", KEY)
    connection = portable.open_connection(
        tmp_path / "s" / "memory.pdmstore",
        portable.derive_database_key(KEY, store_id),
        mode="ro&immutable=1",
    )
    statements = sorted(
        row[0] for row in connection.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
    )
    connection.close()
    fingerprint = hashlib.sha256("\n".join(statements).encode()).hexdigest()
    assert fingerprint == SCHEMA_FINGERPRINTS[portable.STORE_SCHEMA_VERSION], (
        f"The schema changed. Raise STORE_SCHEMA_VERSION and add its fingerprint: {fingerprint}"
    )
