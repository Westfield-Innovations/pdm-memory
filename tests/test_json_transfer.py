"""Import tests for the JSON transfer: SDK export, older records, website download."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pdm_memory import Memory


@pytest.fixture
def mem(tmp_path):
    m = Memory(store=str(tmp_path / "t.db"), user="u")
    yield m
    m.close()


def _write(tmp_path: Path, payload: Any) -> Path:
    path = tmp_path / "in.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@pytest.mark.parametrize("payload", [{"items": []}, {"signatures": {"a": 1}}, [], "x", 3])
def test_an_unreadable_structure_raises(mem, tmp_path, payload):
    with pytest.raises(ValueError):
        mem.import_json(_write(tmp_path, payload))


@pytest.mark.parametrize("count", [2, 0, "1", True, None])
def test_a_wrong_total_raises(mem, tmp_path, count):
    payload = {"count": count, "signatures": [{"id": "a", "compressed_fact": "one"}]}
    with pytest.raises(ValueError):
        mem.import_json(_write(tmp_path, payload))


@pytest.mark.parametrize(
    "payload",
    [{"count": 0, "memories": []}, {"memories": []}, {"count": 0, "signatures": []}],
)
def test_an_empty_collection_imports_as_empty(mem, tmp_path, payload):
    counts = mem.import_json(_write(tmp_path, payload))
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (0, 0, 0)
    assert mem.count() == 0


def test_an_sdk_export_imports_as_before(tmp_path):
    export_path = tmp_path / "backup.json"
    with Memory(store=str(tmp_path / "src.db"), user="u") as src:
        first = src.save("first fact", tags=["a", "b"], p_magnitude=77)
        second = src.save("second fact", tags=["c"], p_magnitude=77)
        src.export_json(export_path)
        originals = {mid: src._storage.get(mid, user="u") for mid in (first, second)}
    with Memory(store=str(tmp_path / "dst.db"), user="u") as dst:
        counts = dst.import_json(export_path)
        assert (counts["saved"], counts["skipped"], counts["errors"]) == (2, 0, 0)
        assert counts["format"] == "signatures"
        for mid, original in originals.items():
            rec = dst._storage.get(mid, user="u")
            assert rec.compressed_fact == original.compressed_fact
            assert rec.intent_tags == original.intent_tags
            assert rec.p_magnitude == original.p_magnitude == 77


def test_a_records_file_without_count_imports(mem, tmp_path):
    counts = mem.import_json(_write(tmp_path, {"records": [{"text": "old file"}]}))
    assert (counts["saved"], counts["format"]) == (1, "records")
