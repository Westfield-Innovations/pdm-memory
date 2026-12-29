"""A short word of a cue counts unless it is a function word."""

from __future__ import annotations

import pytest

from pdm_memory import Memory
from pdm_memory.core.retrieval import RetrievalEngine

TAGS = ["people", "team", "note"]


@pytest.fixture
def mem(tmp_path):
    with Memory(store=str(tmp_path / "m.db"), user="u") as m:
        yield m


@pytest.mark.parametrize(
    ("cue", "words"),
    [
        ("Who is Bo?", ["bo"]),
        ("is it up to me or to us", []),
        ("Bo's AI and QA", ["bo", "ai", "qa"]),
        ("Де Ян?", ["де", "ян"]),
        ("це не те, що ми", []),
        ("I am J", []),
    ],
)
def test_function_words_are_dropped_by_list_not_by_length(cue, words):
    assert RetrievalEngine._cue_words(cue) == words


@pytest.mark.parametrize(
    ("text", "cue"),
    [("Bo runs the night shift", "who is Bo"), ("Ян веде нічну зміну", "хто такий Ян")],
)
@pytest.mark.parametrize("call", ["recall", "retrieve"])
def test_a_two_letter_name_is_found(mem, text, cue, call):
    # Stronger rows that hold the letters only inside a word, more than one budget of them.
    mem.save_many([
        {"text": f"A robot box about lot {n}, вияни {n}", "tags": TAGS, "p_magnitude": 95}
        for n in range(250)
    ])
    mid = mem.save(text, tags=TAGS, p_magnitude=70)
    found = mem.recall(cue) if call == "recall" else mem.retrieve(cue).hits
    assert [hit.id for hit in found] == [mid]


def test_a_two_letter_tag_is_found_and_matches_no_longer_word(mem):
    mid = mem.save("Buttons are blue", tags=["ui", "color", "style"], p_magnitude=80)
    mem.save("The build is slow", tags=["ci", "speed", "work"], p_magnitude=80)
    assert [hit.id for hit in mem.recall("UI")] == [mid]
    assert mid not in [hit.id for hit in mem.recall("build guide")]


def test_a_short_word_does_not_break_a_continuation(mem):
    ids = {
        mem.save(f"{'Bo' if n % 3 else 'about'} note {n}", tags=TAGS, p_magnitude=80)
        for n in range(30)
    }
    seen, token = [], None
    while True:
        part = mem.retrieve("Bo", k=100, budget=7, continuation=token)
        seen += [hit.id for hit in part.hits]
        token = part.continuation
        if token is None:
            break
    assert len(seen) == len(set(seen)) == 20 and set(seen) <= ids
