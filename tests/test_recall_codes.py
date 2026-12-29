"""A code that mixes letters and digits is a word of the question, like any other."""

from __future__ import annotations

import os
import uuid

import pytest

from pdm_memory import Memory
from pdm_memory.core.retrieval import RetrievalEngine

DSN = os.environ.get("PDM_TEST_POSTGRES_URL")
KINDS = ["sqlite", "local", pytest.param("postgres", marks=pytest.mark.skipif(not DSN, reason="set PDM_TEST_POSTGRES_URL"))]


@pytest.fixture(params=KINDS)
def mem(request, tmp_path, monkeypatch):
    if request.param == "postgres":
        memory = Memory(store=DSN, user=f"codes-{uuid.uuid4().hex[:8]}")
    else:
        memory = Memory(store=str(tmp_path / "m.db"), user="shop")
    if request.param == "local":
        monkeypatch.setattr(memory._storage, "filters_locally", True, raising=False)
    yield memory
    memory.close()


def _crowd(mem, count=60):
    mem.save_many(
        [
            {"text": f"The unit {number} part list is on the shelf", "tags": ["unit", "part", "list"],
             "p_magnitude": 95}
            for number in range(count)
        ]
    )


@pytest.mark.parametrize("cue", ["zq91", "where is zq91", "unit zq91", "part zq91", "ZQ91?"])
def test_a_code_in_the_text_finds_its_note_first_whatever_its_pressure(mem, cue):
    _crowd(mem)
    note = mem.save("Spare keys sit in box zq91", tags=["keys"], p_magnitude=60)
    assert mem.recall(cue, k=3)[0].id == note
    assert mem.retrieve(cue, k=3).hits[0].id == note


@pytest.mark.parametrize("code", ["AB-1204X", "ab_12"])
def test_a_code_in_the_tags_or_the_text_finds_its_note(mem, code):
    _crowd(mem)
    tagged = mem.save("Spare keys sit in the van", tags=["keys", code], p_magnitude=60)
    assert mem.recall(code, k=3)[0].id == tagged
    mem.delete(tagged)
    texted = mem.save(f"Spare keys sit in {code.lower()}", tags=["keys"], p_magnitude=60)
    assert mem.recall(f"where is {code}", k=3)[0].id == texted


def test_the_note_with_the_whole_code_beats_one_with_a_longer_code(mem):
    mem.save("Spare keys sit in box zq910", tags=["keys"], p_magnitude=95)
    note = mem.save("Spare keys sit in box zq91", tags=["keys"], p_magnitude=60)
    assert mem.recall("zq91", k=3)[0].id == note


def test_a_code_nothing_matches_returns_what_an_unknown_word_returns(mem):
    _crowd(mem)
    mem.save("Spare keys sit in box zq91", tags=["keys"], p_magnitude=60)
    assert mem.recall("frobnicate") == []
    assert mem.recall("zq99") == []


@pytest.mark.parametrize(
    "cue, words",
    [
        ("Q3 v2 H1", []),
        ("Q3 budget", ["budget"]),
        ("trip of 50km on 4-Mar-2027", ["trip", "mar"]),
        ("pay $50k in 3rd round", ["pay", "round"]),
        ("Q3-2027 plan", ["plan"]),
        ("zq91", ["zq91"]),
        ("where is AB-1204X", ["ab-1204x"]),
        ("find ab_12", ["find", "ab_12"]),
    ],
)
def test_only_a_code_is_a_cue_word(cue, words):
    assert RetrievalEngine._cue_words(cue) == words


def test_an_unknown_code_does_not_ask_for_its_two_letter_prefix(tmp_path):
    memory = Memory(store=str(tmp_path / "prefix.db"), user="reader")
    memory.save("Filter AB-1204X fits the pump", tags=["filter"])
    memory.save("AB is the blood group on file", tags=["health"])
    assert memory.recall("AB-9999Z") == []
    assert [hit.text for hit in memory.recall("AB-1204X")] == ["Filter AB-1204X fits the pump"]
    assert "AB is the blood group on file" in [hit.text for hit in memory.recall("AB")]
