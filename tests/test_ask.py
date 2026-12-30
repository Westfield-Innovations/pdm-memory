"""``Memory.ask`` answers from one fact that explains the whole question, or asks."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from pdm_memory import Memory, WordingRefused
from pdm_memory.core.wording import FOUND, MISSING, UNCLEAR
from pdm_memory.storage.base import StoredWording

CONFIRMED_AT = datetime(2026, 12, 1, tzinfo=timezone.utc)
REWORDED = "When are they coming to get {job}?"
DIRECT = "What is the pickup time for job {job}?"


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "ask.db")


@pytest.fixture
def mem(path):
    memory = Memory(store=path, user="shop")
    yield memory
    memory.close()


def pickup(mem, job, hour=8, pressure=70):
    return mem.save(
        f"Job {job} pickup time is {hour}:00 Tuesday.",
        tags=[str(job), "pickup", "kind:time"],
        p_magnitude=pressure,
    )


def bay(mem, job, number=1):
    return mem.save(
        f"Job {job} is in bay {number}.", tags=[str(job), "bay", "kind:place"], p_magnitude=70
    )


def ids(result):
    return [hit.id for hit in result.hits]


def test_confirm_once_use_on_another_record(path):
    with Memory(store=path, user="shop") as mem:
        first, second = pickup(mem, 7718), pickup(mem, 7719, hour=9)
        asked = mem.ask(REWORDED.format(job=7718))
        assert (asked.outcome, asked.unexplained) == (UNCLEAR, ("coming", "get"))
        assert first in ids(asked)
        mem.confirm_wording(REWORDED.format(job=7718), first)
    with Memory(store=path, user="shop") as mem:
        found = mem.ask(REWORDED.format(job=7719))
        assert (found.outcome, ids(found)) == (FOUND, [second])
        assert found.hits[0].text == "Job 7719 pickup time is 9:00 Tuesday."
        assert found.wordings_checked is True


def test_forgetting_makes_it_unclear_again(mem):
    first = pickup(mem, 7718)
    saved = mem.confirm_wording(REWORDED.format(job=7718), first)
    assert mem.ask(REWORDED.format(job=7718)).outcome == FOUND
    assert mem.forget_wording(saved.id) is True
    assert mem.forget_wording(saved.id) is False
    assert mem.ask(REWORDED.format(job=7718)).outcome == UNCLEAR


def test_asking_again_teaches_nothing(mem):
    first = pickup(mem, 7718)
    outcomes = set()
    for _ in range(10):
        asked = mem.ask(REWORDED.format(job=7718))
        mem.touch([asked.hits[0].id])
        outcomes.add(asked.outcome)
    assert outcomes == {UNCLEAR}
    assert mem.wordings() == []
    assert first in ids(mem.ask(REWORDED.format(job=7718)))


def test_unknown_job_returns_no_other_job(mem):
    pickup(mem, 7718)
    asked = mem.ask(DIRECT.format(job=9999))
    assert (asked.outcome, asked.reason, asked.hits) == (MISSING, "no_record", [])


def test_known_word_without_the_fact_is_missing(mem):
    pickup(mem, 7718)
    bay(mem, 7720)
    asked = mem.ask("When is pickup for 7720?")
    assert (asked.outcome, asked.reason) == (MISSING, "fact_missing")
    assert asked.unexplained == ("pickup",)


def test_a_corrected_fact_gives_its_new_text(mem):
    first = pickup(mem, 7718)
    mem.update(first, text="Job 7718 pickup time is 10:30 Wednesday.")
    asked = mem.ask(DIRECT.format(job=7718))
    assert (asked.outcome, ids(asked)) == (FOUND, [first])
    assert asked.hits[0].text == "Job 7718 pickup time is 10:30 Wednesday."


def test_a_deleted_fact_is_not_used(mem):
    first = pickup(mem, 7718)
    bay(mem, 7718)
    mem.delete(first)
    asked = mem.ask(DIRECT.format(job=7718))
    assert asked.outcome != FOUND
    assert first not in ids(asked)


def test_a_reopened_fact_is_only_a_candidate(mem):
    first = pickup(mem, 7718)
    mem._storage.update(first, user="shop", validation_status="REOPENED")
    asked = mem.ask(DIRECT.format(job=7718))
    assert (asked.outcome, asked.reason, ids(asked)) == (UNCLEAR, "in_doubt", [first])


def test_600_facts_are_never_found(mem):
    pickup(mem, 7718)
    mem.save_many(
        [
            {"text": f"Job 7718 note {number}", "tags": ["7718", "note", "log"]}
            for number in range(600)
        ]
    )
    asked = mem.ask(DIRECT.format(job=7718))
    assert (asked.outcome, asked.reason) == (UNCLEAR, "too_many_facts")
    assert len(asked.hits) <= 5


def test_the_named_record_beats_2500_stronger_rows(mem):
    first = pickup(mem, 7718, pressure=60)
    mem.save_many(
        [
            {
                "text": f"Job {8000 + number} pickup time is 9:00 Monday.",
                "tags": [str(8000 + number), "pickup", "kind:time"],
                "p_magnitude": 98,
            }
            for number in range(2_500)
        ]
    )
    asked = mem.ask(DIRECT.format(job=7718))
    assert (asked.outcome, ids(asked)) == (FOUND, [first])


def test_each_refusal_names_its_reason(mem):
    first, other = pickup(mem, 7718), pickup(mem, 7719)
    reworded = REWORDED.format(job=7718)

    def refused(*args, **kwargs):
        with pytest.raises(WordingRefused) as caught:
            mem.confirm_wording(*args, **kwargs)
        return caught.value.reason

    assert refused(reworded, other) == "not_a_candidate"
    assert refused(DIRECT.format(job=7718), first) == "nothing_to_learn"
    assert refused(reworded, first, means=["bay"]) == "means_not_in_fact"
    assert refused("When was pickup cancelled for 7718?", first) == "status_word"
    nine = "When do alpha bravo charlie delta echo foxtrot golf hotel india 7718?"
    assert refused(nine, first, means=["pickup"]) == "wording_too_long"

    several = mem.save(
        "Job 7720 pickup moves to the north dock gate early, time is 8:00 Tuesday.",
        tags=["7720", "pickup", "kind:time"],
    )
    assert refused(REWORDED.format(job=7720), several) == "note_covers_several_facts"

    doubtful = pickup(mem, 7721)
    mem._storage.update(doubtful, user="shop", validation_status="REOPENED")
    assert refused(REWORDED.format(job=7721), doubtful) == "in_doubt"

    for number in range(1_000):
        mem._storage.save_wording(
            "shop",
            StoredWording(
                f"w{number}", (f"word{number}",), "time", ("pickup",), "caller", CONFIRMED_AT
            ),
        )
    assert refused(reworded, first) == "too_many_wordings"


def test_a_store_without_wordings_still_asks(mem, monkeypatch):
    first = pickup(mem, 7718)

    def keeps_none(*args, **kwargs):
        raise NotImplementedError("keeps no wordings")

    for name in ("wordings", "save_wording", "delete_wording"):
        monkeypatch.setattr(mem._storage, name, keeps_none)
    asked = mem.ask(REWORDED.format(job=7718))
    assert (asked.outcome, asked.wordings_checked) == (UNCLEAR, False)
    assert mem.ask(DIRECT.format(job=7718)).outcome == FOUND
    with pytest.raises(WordingRefused) as caught:
        mem.confirm_wording(REWORDED.format(job=7718), first)
    assert caught.value.reason == "store_keeps_no_wordings"


def _reads(mem, question, monkeypatch):
    calls = []
    for name in ("list", "search_text", "wordings", "get", "get_many"):
        original = getattr(mem._storage, name)

        def spy(*args, _name=name, _original=original, **kwargs):
            calls.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(mem._storage, name, spy)
    mem.ask(question)
    return sorted(calls)


def test_ask_reads_a_fixed_number_of_times(tmp_path, monkeypatch):
    counts = []
    for extra in (0, 400):
        with Memory(store=str(tmp_path / f"{extra}.db"), user="shop") as mem:
            pickup(mem, 7718)
            if extra:
                mem.save_many(
                    [
                        {"text": f"Job 7718 note {n}", "tags": ["7718", "note", "log"]}
                        for n in range(extra)
                    ]
                )
            counts.append(_reads(mem, REWORDED.format(job=7718), monkeypatch))
    assert counts[0] == counts[1]


def test_ask_changes_no_memory(mem):
    pickup(mem, 7718)
    bay(mem, 7718)
    before = mem._storage.list(user="shop", limit=100, include_deleted=True)
    for question in (REWORDED, DIRECT, "Where did we park {job}?"):
        mem.ask(question.format(job=7718))
    assert mem._storage.list(user="shop", limit=100, include_deleted=True) == before
    assert mem.wordings() == []


def test_a_long_question_is_refused_before_any_read(mem, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("read")

    monkeypatch.setattr(mem._storage, "list", fail)
    with pytest.raises(ValueError):
        mem.ask("When is pickup for 7718? " + "x" * 2_000)


# --- Which memories are about the record -------------------------------------------


@pytest.fixture
def shop(tmp_path):
    with Memory(store=str(tmp_path / "shop.db"), user="shop") as memory:
        yield memory


def test_an_amount_is_not_the_record(shop):
    shop.save("Job 9001 paid $7718 on Monday", tags=["9001"])
    asked = shop.ask("When was 7718 paid?")
    assert (asked.outcome, asked.reason, asked.hits) == ("missing", "no_record", [])


def test_a_cancellation_filed_under_a_job_tag_is_read(shop):
    shop.save("Job 7718 pickup time is 9:00 Tuesday.")
    shop.save("The pickup was cancelled.", tags=["job-7718"])
    assert shop.ask("When is pickup for 7718?").reason == "status_changed"


def test_a_note_on_two_jobs_is_only_a_candidate(shop):
    shop.save("7718 costs $180 and 7719 costs $290.")
    asked = shop.ask("How much does 7718 cost?")
    assert (asked.outcome, asked.reason, len(asked.hits)) == ("unclear", "several_records", 1)


def test_words_said_about_another_job_still_leave_a_question(shop):
    pickup = shop.save("Job 7718 pickup time is 9:00 Tuesday.")
    shop.save("Job 7719: they are coming to get parts")
    question = "When are they coming to get 7718?"
    assert shop.ask(question).outcome == "unclear"
    assert shop.confirm_wording(question, pickup).means == ("pickup",)


@pytest.mark.parametrize("means", [["is"], ["job"], ["7718", "9:00"], ["Tuesday"]])
def test_a_meaning_must_say_what_the_fact_is_about(shop, means):
    pickup = shop.save("Job 7718 pickup time is 9:00 Tuesday.")
    with pytest.raises(WordingRefused) as refused:
        shop.confirm_wording("When are they coming to get 7718?", pickup, means=means)
    assert refused.value.reason == "means_not_in_fact"
    assert shop.wordings() == []
