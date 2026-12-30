"""A fact answers a question only when it explains every word of it."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from pdm_memory.core.wording import (
    FOUND,
    MISSING,
    UNCLEAR,
    Fact,
    Wording,
    decide,
    meaning_of,
    read_question,
)

BASE = datetime(2026, 12, 1, tzinfo=timezone.utc)
PICKUP = "Job 7718 pickup time is 8:00 Tuesday."
CANCELLED = "Job 7718 pickup was cancelled at 14:15 Monday."
COMING_GET = Wording(frozenset({"coming", "get"}), "time", frozenset({"pickup"}))
_counter = iter(range(1, 1000))


def fact(text, *tags, days=0, in_doubt=False):
    return Fact(f"f{next(_counter)}", text, tuple(tags), BASE + timedelta(days=days), in_doubt)


def ask(question, facts, wordings=()):
    return decide(read_question(question), facts, wordings)


def test_direct_question_is_found():
    pickup = fact(PICKUP)
    result = ask("What is the pickup time for job 7718?", [pickup])
    assert (result.outcome, result.fact_ids) == (FOUND, (pickup.id,))


def test_new_wording_is_unclear():
    result = ask("When are they coming to get 7718?", [fact(PICKUP)])
    assert result.outcome == UNCLEAR
    assert result.unexplained == ("coming", "get")


def test_confirmed_wording_is_found():
    result = ask("When are they coming to get 7718?", [fact(PICKUP)], [COMING_GET])
    assert result.outcome == FOUND


def test_extra_word_keeps_it_open():
    result = ask("When are they coming to get payment for 7718?", [fact(PICKUP)], [COMING_GET])
    assert result.outcome == UNCLEAR
    assert result.unexplained == ("payment",)


def test_changed_event_is_unclear():
    result = ask("When was pickup cancelled for 7718?", [fact(PICKUP)])
    assert result.outcome == UNCLEAR
    assert result.unexplained == ("cancelled",)


def test_only_a_cancellation_is_not_a_pickup_time():
    cancelled = fact(CANCELLED)
    result = ask("When is pickup for 7718?", [cancelled])
    assert (result.outcome, result.reason) == (UNCLEAR, "status_changed")
    assert result.fact_ids == (cancelled.id,)


def test_newer_cancellation_blocks_the_time():
    pickup, cancelled = fact(PICKUP), fact(CANCELLED, days=1)
    result = ask("When is pickup for 7718?", [pickup, cancelled])
    assert (result.outcome, result.reason) == (UNCLEAR, "status_changed")
    assert set(result.fact_ids) == {pickup.id, cancelled.id}


def test_older_change_does_not_block():
    pickup, cancelled = fact(PICKUP, days=1), fact(CANCELLED)
    result = ask("When is pickup for 7718?", [pickup, cancelled])
    assert (result.outcome, result.fact_ids) == (FOUND, (pickup.id,))


def test_paid_is_not_pickup():
    result = ask("Did we get paid for 7718?", [fact(PICKUP)], [COMING_GET])
    assert result.outcome == UNCLEAR
    assert result.unexplained == ("get", "paid")


def test_wrong_kind_is_unclear():
    result = ask("Where was 7718 washed?", [fact("Job 7718 washed at 9:00 Tuesday.")])
    assert result.outcome == UNCLEAR
    assert result.unexplained == ("where",)


def test_kind_tag_proves_the_kind():
    waiting = fact("Job 7718 waiting on parts", "kind:reason")
    assert ask("Why is 7718 waiting?", [waiting]).outcome == FOUND


def test_swapped_names_are_unclear():
    result = ask("Did Lee pay Maya for job 7718?", [fact("Job 7718: Maya did pay Lee $50.")])
    assert (result.outcome, result.reason) == (UNCLEAR, "direction")


def test_denial_is_never_dropped():
    result = ask("Didn\u2019t they approve 7718?", [fact("Job 7718 approve limit is $400.")])
    assert result.outcome == UNCLEAR
    assert "not" in result.unexplained


def test_punctuation_and_case_do_not_matter():
    assert ask("WHEN IS PICKUP FOR 7718???", [fact(PICKUP)]).outcome == FOUND


def test_two_fits_are_unclear():
    result = ask(
        "When is pickup for 7718?",
        [fact(PICKUP), fact("Job 7718 pickup time is 9:30 Friday.", days=1)],
    )
    assert (result.outcome, result.reason) == (UNCLEAR, "several_fit")


def test_disagreeing_wordings_are_unclear():
    dropoff = Wording(frozenset({"coming", "get"}), "time", frozenset({"dropoff"}))
    result = ask(
        "When are they coming to get 7718?",
        [fact(PICKUP), fact("Job 7718 dropoff time is 7:30 Monday.")],
        [COMING_GET, dropoff],
    )
    assert (result.outcome, result.reason) == (UNCLEAR, "several_fit")


def test_doubtful_fact_is_only_a_candidate():
    doubtful = fact(PICKUP, in_doubt=True)
    result = ask("When is pickup for 7718?", [doubtful])
    assert (result.outcome, result.reason) == (UNCLEAR, "in_doubt")
    assert result.fact_ids == (doubtful.id,)


def test_overview_is_not_a_fact_question():
    result = ask("What happened with job 7718?", [fact(PICKUP)])
    assert (result.outcome, result.reason) == (UNCLEAR, "overview")


def test_no_facts():
    result = ask("When is pickup for 9999?", [])
    assert (result.outcome, result.reason) == (MISSING, "no_record")


def test_meaning_leaves_out_the_value():
    assert meaning_of(fact(PICKUP)) == {"pickup"}
    assert meaning_of(fact("Job 7718 is in bay 1.")) == {"bay"}
    assert meaning_of(fact("Job 7718 approval limit is $400.")) == {"approval", "limit"}
    assert meaning_of(fact("Job 7718 callback contact is Lee.")) == {"callback"}
