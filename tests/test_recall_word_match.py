"""recall keeps a record that says the asked word, whatever domain its tags infer."""

from __future__ import annotations

import pytest

from pdm_memory import Memory

USER = "u"


@pytest.fixture
def mem(tmp_path):
    with Memory(store=str(tmp_path / "t.db"), user=USER) as m:
        yield m


@pytest.mark.parametrize("pressure", [50, 75, 90])
@pytest.mark.parametrize("tags", [["stock"], ["parts", "shelf", "stock"]])
def test_a_word_in_the_text_stays_in_when_the_tags_infer_another_domain(mem, pressure, tags):
    note = mem.save("The violin is in the marina locker", tags=tags, p_magnitude=pressure)
    assert note in [hit.id for hit in mem.recall("violin")]


def test_a_word_in_the_tags_stays_in_when_the_tags_infer_another_domain(mem):
    note = mem.save("Kept at the marina", tags=["stock", "violin"], p_magnitude=90)
    assert note in [hit.id for hit in mem.recall("violin")]


def test_a_note_that_shares_no_word_is_still_dropped(mem):
    mem.save("The cello is in the marina locker", tags=["stock"], p_magnitude=90)
    assert mem.recall("violin") == []
