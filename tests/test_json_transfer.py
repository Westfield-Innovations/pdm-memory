"""Import tests for the JSON transfer: SDK export, older records, website download."""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from typing import Any

import pytest

from pdm_memory import Memory
from pdm_memory.io.json_transfer import WEBSITE_NOT_CARRIED


@pytest.fixture
def mem(tmp_path):
    m = Memory(store=str(tmp_path / "t.db"), user="u")
    yield m
    m.close()


def _write(tmp_path: Path, payload: Any) -> Path:
    path = tmp_path / "in.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "payload", [{"items": []}, {"signatures": {"a": 1}}, [], "x", 3]
)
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


def _corrected_twice() -> dict[str, Any]:
    return {
        "count": 3,
        "memories": [
            {
                "id": "r3",
                "text": "third",
                "status": "current",
                "revision": 3,
                "supersedes": "r2",
                "recorded_at": "2026-03-01T00:00:00+00:00",
            },
            {
                "id": "r1",
                "text": "first",
                "status": "superseded",
                "revision": 1,
                "superseded_by": "r2",
                "recorded_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "id": "r2",
                "text": "second",
                "status": "superseded",
                "revision": 2,
                "supersedes": "r1",
                "superseded_by": "r3",
                "recorded_at": "2026-02-01T00:00:00+00:00",
            },
        ],
    }


def test_the_issue_fixture_gives_one_recovered_item(mem, tmp_path):
    payload = {
        "count": 1,
        "memories": [{"id": "x", "text": "blue jar", "status": "current"}],
    }
    counts = mem.import_json(_write(tmp_path, payload))
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (1, 0, 0)
    assert counts["format"] == "memories"
    assert counts["not_carried"] == list(WEBSITE_NOT_CARRIED)
    assert mem.get("x").text == "blue jar"


def test_a_memory_corrected_twice_comes_back_once_with_its_history(mem, tmp_path):
    counts = mem.import_json(_write(tmp_path, _corrected_twice()))
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (1, 2, 0)
    assert mem.count() == 1
    rec = mem._storage.get("r3", user="u")
    assert [h["id"] for h in rec.metadata["history"]] == ["r1", "r2"]
    assert rec.metadata["supersedes"] == "r2" and rec.metadata["revision"] == 3


def test_website_fields_land_where_the_spec_says(mem, tmp_path):
    record = {
        "id": "w1",
        "text": "everything set",
        "status": "current",
        "drawer": "health",
        "source": "website",
        "event_time": "2026-04-01T10:00:00+00:00",
        "recorded_at": "2026-04-02T10:00:00+00:00",
        "collection_id": "c-1",
        "collection": "Work",
        "source_reference": "https://example.com/doc",
        "connection_id": "conn-1",
        "rests_on": ["p1", "p2"],
        "supersedes": None,
        "revision": 1,
    }
    mem.import_json(_write(tmp_path, {"count": 1, "memories": [record]}))
    rec = mem._storage.get("w1", user="u")
    assert rec.compressed_fact == "everything set"
    assert rec.drawer_domain == "health"
    assert rec.source == "website"
    assert rec.event_time == datetime(2026, 4, 1, 10, tzinfo=timezone.utc)
    assert rec.created_at == datetime(2026, 4, 2, 10, tzinfo=timezone.utc)
    assert rec.metadata["collection_id"] == "c-1"
    assert rec.metadata["collection"] == "Work"
    assert rec.metadata["source_reference"] == "https://example.com/doc"
    assert rec.metadata["connection_id"] == "conn-1"
    assert rec.metadata["rests_on"] == ["p1", "p2"]
    assert rec.metadata["revision"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        {
            "id": "o",
            "text": "orphan",
            "status": "superseded",
            "superseded_by": "missing",
        },
        {"id": "l1", "text": "loop", "status": "superseded", "superseded_by": "l1"},
        {"id": "f", "text": "gone", "status": "forgotten"},
        {"id": "b", "text": "   ", "status": "current"},
        "not an object",
    ],
)
def test_an_unusable_website_record_counts_as_failed(mem, tmp_path, bad):
    payload = {
        "count": 2,
        "memories": [{"id": "ok", "text": "fine", "status": "current"}, bad],
    }
    counts = mem.import_json(_write(tmp_path, payload))
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (1, 0, 1)


def test_a_two_record_loop_counts_both_as_failed(mem, tmp_path):
    payload = {
        "count": 2,
        "memories": [
            {"id": "a", "text": "a", "status": "superseded", "superseded_by": "b"},
            {"id": "b", "text": "b", "status": "superseded", "superseded_by": "a"},
        ],
    }
    counts = mem.import_json(_write(tmp_path, payload))
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (0, 0, 2)


def test_importing_the_same_download_twice_saves_nothing_new(mem, tmp_path):
    path = _write(tmp_path, _corrected_twice())
    mem.import_json(path)
    counts = mem.import_json(path)
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (0, 3, 0)


@pytest.mark.parametrize("payload_name", ["corrected_twice", "sdk_with_duplicate_text"])
def test_a_dry_run_predicts_the_real_counts_and_writes_nothing(tmp_path, payload_name):
    if payload_name == "corrected_twice":
        payload = _corrected_twice()
    else:
        payload = {
            "count": 2,
            "signatures": [
                {"id": "d1", "compressed_fact": "same words"},
                {"id": "d2", "compressed_fact": "same words"},
            ],
        }
    path = _write(tmp_path, payload)
    with (
        Memory(store=str(tmp_path / "a.db"), user="u") as dry,
        Memory(store=str(tmp_path / "b.db"), user="u") as real,
    ):
        predicted = dry.import_json(path, dry_run=True)
        actual = real.import_json(path)
        assert predicted == actual
        assert dry.count() == 0
        assert real.count() == 1


def test_an_unedited_website_download_accounts_for_every_record(mem):
    path = Path(__file__).parent / "fixtures" / "website_download.json"
    total = len(json.loads(path.read_text())["memories"])
    counts = mem.import_json(path)
    assert counts["saved"] + counts["skipped"] + counts["errors"] == total
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (4, 2, 0)
    assert mem.count() == 4


@pytest.mark.parametrize("dry_run", [True, False])
def test_an_id_held_by_a_forgotten_memory_counts_as_failed(tmp_path, dry_run):
    path = _write(
        tmp_path, {"count": 1, "signatures": [{"id": "kept", "compressed_fact": "x"}]}
    )
    with Memory(store=str(tmp_path / "t.db"), user="u") as mem:
        mem.import_json(path)
        assert mem.delete("kept")
        counts = mem.import_json(path, dry_run=dry_run)
        assert (counts["saved"], counts["skipped"], counts["errors"]) == (0, 0, 1)


def test_an_id_held_by_another_user_counts_as_failed(tmp_path):
    path = _write(
        tmp_path, {"count": 1, "signatures": [{"id": "shared", "compressed_fact": "x"}]}
    )
    store = str(tmp_path / "t.db")
    with Memory(store=store, user="first") as first:
        first.import_json(path)
    with Memory(store=store, user="second") as second:
        predicted = second.import_json(path, dry_run=True)
        actual = second.import_json(path)
    assert predicted == actual
    assert (actual["saved"], actual["errors"]) == (0, 1)


def _cli(tmp_path: Path, *args: str) -> str:
    from unittest.mock import patch

    from pdm_memory.tools.cli import main

    store = str(tmp_path / "cli.db")
    out = StringIO()
    argv = ["pdm-cli", "--user", "u", "--store", store, "import", *args]
    with patch("sys.argv", argv), patch("sys.stdout", out):
        main()
    return out.getvalue()


def test_the_cli_dry_run_reports_and_writes_nothing(tmp_path):
    path = _write(tmp_path, _corrected_twice())
    printed = _cli(tmp_path, str(path), "--dry-run")
    assert "Dry run" in printed and "saved=1 skipped=2 errors=0" in printed
    assert "format=memories" in printed
    assert "Not in this file: p_magnitude, t_persistence" in printed
    with Memory(store=str(tmp_path / "cli.db"), user="u") as mem:
        assert mem.count() == 0


def test_the_cli_turns_an_unreadable_file_into_one_line(tmp_path, capsys):
    path = _write(tmp_path, {"items": []})
    with pytest.raises(SystemExit) as exit_info:
        _cli(tmp_path, str(path))
    assert exit_info.value.code == 1
    assert "Import failed:" in capsys.readouterr().err


def test_a_backup_file_points_to_restore(tmp_path):
    from pdm_memory import Memory
    from pdm_memory.io.backup import new_recovery_secret

    with Memory(str(tmp_path / "s.db"), user="u") as mem:
        mem.save("x", tags=["a", "b", "c"])
        mem.backup(tmp_path / "b.pdmbackup", new_recovery_secret())
        with pytest.raises(ValueError, match="pdm-cli restore"):
            mem.import_json(tmp_path / "b.pdmbackup")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_an_export_can_be_imported_from_a_pipe(mem, tmp_path):
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    records = [{"compressed_fact": "from a pipe", "intent_tags": ["a", "b", "c"]}]
    text = json.dumps({"version": "1", "records": records})
    writer = threading.Thread(target=pipe.write_text, args=(text,), daemon=True)
    writer.start()
    done: list = []
    reader = threading.Thread(target=lambda: done.append(mem.import_json(pipe)), daemon=True)
    reader.start()
    reader.join(5)
    if reader.is_alive():  # a second open waits for a second writer: let it end
        pipe.write_text("{}")
        reader.join(5)
    assert mem.count() == 1


def test_website_import_reports_positions_in_the_file(mem, tmp_path):
    notes = [
        {"id": "old", "text": "blue jar", "status": "superseded", "superseded_by": "new"},
        {"id": "new", "text": "red jar", "status": "current"},
        {"id": "long", "text": "z" * 501, "status": "current"},
    ]
    path = tmp_path / "website.json"
    path.write_text(json.dumps({"memories": notes}), encoding="utf-8")
    counts = mem.import_json(str(path))
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (1, 1, 1)
    assert counts["too_long"] == [2]


def test_an_import_under_another_user_says_why_its_ids_are_refused(tmp_path):
    export_path = tmp_path / "backup.json"
    db = str(tmp_path / "shared.db")
    with Memory(store=db, user="alice") as alice:
        first = alice.save("Alice keeps the red folder", tags=["a", "b"], p_magnitude=77)
        alice.save("Alice pays rent on the 3rd", tags=["c"], p_magnitude=77)
        alice.export_json(export_path)
        before = alice._storage.get(first, user="alice").compressed_fact
    with Memory(store=db, user="bob") as bob:
        counts = bob.import_json(export_path)
        assert (counts["saved"], counts["errors"]) == (0, 2)
        assert counts["id_taken"] == [0, 1]
        assert "id" in counts["reason"]
        assert "Alice" not in str(counts)  # nothing of the other user's content
        assert bob._storage.get(first, user="bob") is None
    with Memory(store=db, user="alice") as alice:
        assert alice._storage.get(first, user="alice").compressed_fact == before
