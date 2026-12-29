"""recall finds the memory whose text answers, however many others share a tag."""

from __future__ import annotations

import pytest

from pdm_memory import Memory

USER = "u"
CUE = "passport expires March 2027"
FACT = "My passport expires on 4 March 2027"


@pytest.fixture
def mem(tmp_path):
    with Memory(store=str(tmp_path / "t.db"), user=USER) as m:
        yield m


def _notes(mem, n, p=80, text="Passport photo note {}", tags=("passport", "note", "photo")):
    mem.save_many([
        {"text": text.format(i), "tags": [*tags, f"n{i}"], "p_magnitude": p} for i in range(n)
    ])


@pytest.mark.parametrize("p", [60, 90, 100])
@pytest.mark.parametrize("text", ["Passport photo note {}", "Queue number {} at the office"])
def test_the_exact_match_is_first_among_sixty_tagged_notes(mem, p, text):
    _notes(mem, 60, p=p, text=text)
    exact = mem.save(FACT, tags=["documents"], p_magnitude=90)
    assert mem.recall(CUE)[0].id == exact
    result = mem.retrieve(CUE)
    assert result.hits[0].id == exact
    assert result.routes == ["tags", "text"]


def test_a_quieter_exact_match_is_still_first(mem):
    _notes(mem, 60, p=100)
    exact = mem.save(FACT, tags=["documents"], p_magnitude=65)
    assert mem.recall(CUE)[0].id == exact


def test_the_budget_cannot_cut_it_off(mem):
    _notes(mem, 300, p=95)
    exact = mem.save(FACT, tags=["passport", "documents"], p_magnitude=70)
    assert mem.retrieve(CUE, budget=20).hits[0].id == exact


def test_the_text_is_found_in_cyrillic_whatever_the_case(mem):
    _notes(mem, 60, text="Черга {}", tags=("паспорт", "черга"))
    exact = mem.save("Паспорт дійсний до БЕРЕЗНЯ 2027", tags=["документи"], p_magnitude=90)
    assert mem.recall("паспорт дійсний березня 2027")[0].id == exact


def test_a_continuation_through_the_text_route_repeats_nothing(mem):
    _notes(mem, 60)
    for i in range(20):
        mem.save(f"{FACT}, copy {i}", tags=["documents"], p_magnitude=90)
    whole = {h.id for h in mem.retrieve(CUE, k=1000, budget=1000).hits}
    seen, token = [], None
    while True:
        part = mem.retrieve(CUE, k=1000, budget=7, continuation=token)
        seen += [h.id for h in part.hits]
        if part.completed:
            break
        token = part.continuation
    assert len(seen) == len(set(seen)) == 80
    assert set(seen) == whole


def test_scope_and_gate_hold_for_the_text_route(mem):
    _notes(mem, 60)
    mem.save(FACT, tags=["documents"], p_magnitude=90, drawer="papers")
    quiet = mem.save("Old passport expires March 2027", tags=["documents"], p_magnitude=20)
    gone = mem.save("Lost passport expires March 2027", tags=["documents"], p_magnitude=90)
    mem.delete(gone)
    ids = {h.id for h in mem.recall(CUE, k=100)}
    assert quiet not in ids and gone not in ids
    assert all(h.drawer == "general" for h in mem.recall(CUE, k=100, drawer="general"))
