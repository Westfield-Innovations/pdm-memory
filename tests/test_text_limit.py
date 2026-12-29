"""The length rule: a note over 500 characters is refused, never cut."""

from __future__ import annotations

import pytest

from pdm_memory import MAX_TEXT_LENGTH, Memory, TextTooLong
from pdm_memory.core.text_limit import MAX_TEXT_PARTS, require_text_fits, split_text

TAGS = ["budget", "planning", "finance"]
SENTENCE = "The budget accumulates every month without a review. "


def _long_note() -> str:
    return "a" * 501 + " DO NOT RELEASE"


@pytest.fixture
def mem(tmp_path):
    memory = Memory(store=str(tmp_path / "limit.db"), user="test_user")
    yield memory
    memory.close()


@pytest.mark.parametrize("length", [499, 500])
def test_text_at_the_limit_fits(length):
    assert require_text_fits(" " + "a" * length + "\n") == "a" * length


def test_text_over_the_limit_is_refused():
    with pytest.raises(TextTooLong) as caught:
        require_text_fits("aaa" + "b" * 498)
    assert caught.value.length == 501
    assert str(caught.value) == (
        "This note is 501 characters; the limit is 500. Nothing was saved. "
        "Save it as shorter separate notes."
    )
    assert "aaa" not in str(caught.value)
    assert isinstance(caught.value, ValueError)
    assert MAX_TEXT_LENGTH == 500


def test_split_keeps_every_word():
    text = (SENTENCE * 36).strip()
    parts = split_text(text)
    assert len(text) > 1700
    assert all(len(part) <= 500 for part in parts)
    assert " ".join(parts).split() == text.split()


def test_split_prefers_a_sentence_end():
    parts = split_text((SENTENCE * 36).strip())
    assert all(part.endswith(".") for part in parts[:-1])


def test_split_handles_text_without_spaces():
    assert [len(part) for part in split_text("x" * 1200)] == [500, 500, 200]


def test_split_refuses_more_than_twenty_parts():
    assert len(split_text("x" * 10_000)) == MAX_TEXT_PARTS
    with pytest.raises(TextTooLong, match="needs more than 20 parts"):
        split_text("x" * 10_001)


def test_split_of_blank_text_is_empty():
    assert split_text("  \n ") == []


def test_save_refuses_a_long_note(mem):
    with pytest.raises(TextTooLong, match="516 characters"):
        mem.save(_long_note(), tags=TAGS)
    assert mem.count() == 0


def test_save_refuses_a_long_retry_of_a_known_key(mem):
    mem.save("short", tags=TAGS, idempotency_key="k1")
    with pytest.raises(TextTooLong):
        mem.save(_long_note(), tags=TAGS, idempotency_key="k1")
    assert mem.count() == 1


def test_update_refuses_and_keeps_the_old_text(mem):
    memory_id = mem.save("The budget accumulates.", tags=TAGS)
    with pytest.raises(TextTooLong):
        mem.update(memory_id, text=_long_note())
    assert mem._storage.get(memory_id, user="test_user").compressed_fact == (
        "The budget accumulates."
    )


def test_update_many_reports_a_long_text(mem):
    long_id = mem.save("First budget fact.", tags=TAGS)
    short_id = mem.save("Second budget fact.", tags=TAGS)
    counts = mem.update_many(
        [{"id": long_id, "text": _long_note()}, {"id": short_id, "text": "Second, changed."}]
    )
    assert counts["updated"] == 1
    assert counts["errors"] == 1
    storage = mem._storage
    assert storage.get(long_id, user="test_user").compressed_fact == "First budget fact."
    assert storage.get(short_id, user="test_user").compressed_fact == "Second, changed."


def test_long_contrary_evidence_leaves_the_target_alone(mem):
    target_id = mem.save("User lives in Lviv", tags=["identity", "city", "bio"])
    before = mem._storage.get(target_id, user="test_user")
    with pytest.raises(TextTooLong):
        mem.apply_contrary_evidence(target_id, _long_note(), coupling_score=0.8)
    after = mem._storage.get(target_id, user="test_user")
    assert after.p_magnitude == before.p_magnitude
    assert after.validation_prediction_total == before.validation_prediction_total


def test_long_reconcile_text_keeps_both_originals(mem):
    first = mem.save("Fact A", tags=TAGS)
    second = mem.save("Fact B", tags=TAGS)
    with pytest.raises(TextTooLong):
        mem.reconcile_torsion(first, second, _long_note())
    assert mem.count() == 2


# ---------------------------------------------------------------------------
# Batches and imports
# ---------------------------------------------------------------------------

def _long_item() -> dict:
    return {"text": "a" * 501 + " DO NOT RELEASE", "tags": TAGS}


def test_save_many_saves_the_rest(mem):
    counts = mem.save_many(
        [
            {"text": "First budget fact.", "tags": TAGS},
            _long_item(),
            {"text": "Second budget fact.", "tags": TAGS},
        ]
    )
    assert (counts["saved"], counts["errors"], counts["too_long"]) == (2, 1, [1])
    assert mem.count() == 2


def test_save_many_has_no_too_long_key_when_all_fit(mem):
    counts = mem.save_many([{"text": "One fact.", "tags": TAGS}])
    assert "too_long" not in counts


def test_save_many_refuses_before_the_key_check(mem):
    long_item = {**_long_item(), "idempotency_key": "k1"}
    mem.save("short", tags=TAGS, idempotency_key="k1")
    counts = mem.save_many([long_item])
    assert (counts["errors"], counts["skipped"], counts["saved"]) == (1, 0, 0)
    assert counts["too_long"] == [0]


def test_csv_import_counts_a_long_row(mem, caplog):
    body = "a" * 501 + " DO NOT RELEASE"
    content = f"text,tags\nShort fact,budget planning finance\n{body},budget planning finance\n"
    with caplog.at_level("WARNING"):
        counts = mem.ingest(content)
    assert (counts["saved"], counts["errors"]) == (1, 1)
    assert "516" in caplog.text
    assert "Row 1" in caplog.text
    assert "DO NOT RELEASE" not in caplog.text
    assert "aaaa" not in caplog.text


def test_long_model_fact_is_a_failed_generation():
    import json
    from unittest.mock import MagicMock

    from pdm_memory.ingest.auto_signature import AutoSignatureGenerator

    reply = json.dumps(
        {"compressed_fact": "x" * 501, "intent_tags": TAGS, "p_magnitude": 50}
    )
    client = MagicMock(spec=["chat"])
    client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content=reply))]
    )
    assert AutoSignatureGenerator(client).generate("some raw text") is None


def _write_notes(tmp_path, notes):
    import json

    path = tmp_path / "notes.json"
    path.write_text(json.dumps({"records": [{"text": note} for note in notes]}))
    return path


def test_json_import_reports_both_long_notes(mem, tmp_path):
    prefix = "a " * 250
    path = _write_notes(tmp_path, [prefix + "first ending", prefix + "second ending", "fine"])
    counts = mem.import_json(path)
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (1, 0, 2)
    assert counts["too_long"] == [0, 1]


def test_json_import_dry_run_reports_the_same_counts(mem, tmp_path):
    prefix = "a " * 250
    path = _write_notes(tmp_path, [prefix + "first ending", prefix + "second ending", "fine"])
    dry = mem.import_json(path, dry_run=True)
    assert mem.count() == 0
    real = mem.import_json(path)
    assert dry == real


def test_json_import_without_long_notes_has_no_too_long_key(mem, tmp_path):
    counts = mem.import_json(_write_notes(tmp_path, ["fine"]))
    assert "too_long" not in counts


def test_backup_restore_keeps_an_old_long_record(tmp_path):
    from pdm_memory.core.signature import SignatureRecord
    from pdm_memory.io.backup import new_recovery_secret
    from pdm_memory.io.restore import prepare_restore

    secret = new_recovery_secret()
    long_text = "old " * 150
    with Memory(str(tmp_path / "src.db"), user="u") as source:
        source._storage.save(
            SignatureRecord(id="old", user="u", compressed_fact=long_text, intent_tags=TAGS)
        )
        source.backup(tmp_path / "b.pdmbackup", secret)
    with prepare_restore(tmp_path / "b.pdmbackup", secret, tmp_path / "copy.db") as prepared:
        prepared.commit()
    with Memory(str(tmp_path / "copy.db"), user="u") as copy:
        assert copy._storage.get("old", user="u").compressed_fact == long_text


def _model_client(reply):
    from unittest.mock import MagicMock

    client = MagicMock(spec=["chat"])
    client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content=reply))]
    )
    return client


def test_text_over_the_model_limit_is_refused_before_the_call():
    from pdm_memory.ingest.auto_signature import AutoSignatureGenerator

    client = _model_client("{}")
    with pytest.raises(TextTooLong) as refusal:
        AutoSignatureGenerator(client).generate("n" * 2001)
    assert refusal.value.length == 2001
    assert "2000" in str(refusal.value) and "nnn" not in str(refusal.value)
    client.chat.completions.create.assert_not_called()
    AutoSignatureGenerator(client).generate(" " + "n" * 2000 + " ")
    client.chat.completions.create.assert_called_once()


def test_an_unreadable_model_answer_is_not_logged(caplog):
    from pdm_memory.ingest.auto_signature import AutoSignatureGenerator

    answer = "The gate code is 4471"
    with caplog.at_level("DEBUG"):
        assert AutoSignatureGenerator(_model_client(answer)).generate("some text") is None
    assert "4471" not in caplog.text
    assert str(len(answer)) in caplog.text


@pytest.mark.parametrize(
    "answer",
    [
        '{"compressed_fact": "gate", "intent_tags": ["code-4471"], "p_magnitude": 50}',
        '{"compressed_fact": "gate", "intent_tags": ["a", "b", "c"], "p_magnitude": "code-4471"}',
    ],
)
def test_no_part_of_a_model_answer_is_logged(caplog, answer):
    from pdm_memory.ingest.auto_signature import AutoSignatureGenerator

    with caplog.at_level("DEBUG"):
        AutoSignatureGenerator(_model_client(answer)).generate("some text")
    assert caplog.text
    assert "4471" not in caplog.text
