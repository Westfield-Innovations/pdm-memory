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
