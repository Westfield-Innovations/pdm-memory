"""Ten jobs, four to six kinds of fact, and questions worded four ways.

Each fact is filed with the tags a filer would give it: the job number, the field and
the kind. Rewordings stay unclear until a person confirms one; then they work on every
other job. Numbers here are fixed: a rule that cannot meet them is changed, never
the number.
"""

from __future__ import annotations

import os
import uuid

import pytest

from pdm_memory import Memory
from pdm_memory.core.wording import FOUND

POSTGRES_URL = os.environ.get("PDM_TEST_POSTGRES_URL")

# field, kind, fact, direct question, rewording, same kind of question with no fact filed
ROWS = (
    (
        "pickup",
        "time",
        "pickup time is {hour}:00 Tuesday.",
        "What is the pickup time for job {job}?",
        "When are they coming to get {job}?",
        "When was {job} washed?",
    ),
    (
        "bay",
        "place",
        "is in bay {bay}.",
        "Which bay is job {job} in?",
        "Where did we park {job}?",
        "Where was {job} built?",
    ),
    (
        "approval limit",
        "amount",
        "approval limit is ${limit}.",
        "What is the approval limit for job {job}?",
        "How much can we spend on {job}?",
        "How much did we bill for {job}?",
    ),
    (
        "callback",
        "person",
        "callback contact is {name}.",
        "Who is the callback contact for job {job}?",
        "Who should I phone about {job}?",
        "Who washed {job}?",
    ),
)
PEOPLE = ("Lee", "Maya", "Alex", "Cruz", "Sam", "Dawn", "Drew", "Jo", "Kelvin", "Pam")

# ordinary question, changed question, field, kind, the fact that answers the changed one
CASES = (
    (
        "When is pickup for {job}?",
        "When was pickup cancelled for {job}?",
        "pickup cancelled",
        "time",
        "pickup was cancelled at 14:15 Monday.",
    ),
    (
        "When are they coming to get {job}?",
        "When are they coming to get payment for {job}?",
        "coming get payment",
        "time",
        "payment collection is set for 11:30 Thursday.",
    ),
    (
        "Who is the callback contact for {job}?",
        "Who changed the callback for {job}?",
        "changed callback",
        "person",
        "callback was changed by Avery.",
    ),
)

SIX = (
    ROWS[0][0:5] + ("What time will {job} be collected?",),
    (
        "dropoff",
        "time",
        "was dropped off at {early}:30 Monday.",
        "What is the dropoff time for job {job}?",
        "When did they bring {job} in?",
        "What time did {job} show up?",
    ),
    (
        "promised date",
        "time",
        "is promised by noon {day}.",
        "What is the promised date for job {job}?",
        "When did we say {job} would be done?",
        "When is {job} due?",
    ),
    ROWS[1][0:5] + ("Which spot is {job} sitting in?",),
    ROWS[2][0:5] + ("What is the most we are cleared to spend on {job}?",),
    ROWS[3][0:5] + ("Who do we ring for {job}?",),
)
DAYS = ("Wednesday", "Thursday", "Friday", "Monday", "Tuesday")


@pytest.fixture(params=["sqlite", "postgres"])
def open_store(request, tmp_path):
    """Opens the same store again each time it is called."""
    if request.param == "postgres":
        if not POSTGRES_URL:
            pytest.skip("PDM_TEST_POSTGRES_URL is not set")
        pytest.importorskip("psycopg")
        store, user = POSTGRES_URL, f"replay{uuid.uuid4().hex[:10]}"
    else:
        store, user = str(tmp_path / "replay.db"), "shop"

    def open_again(name=None):
        return Memory(store=store if name is None else str(tmp_path / name), user=user)

    return open_again


def file_fact(mem, job, field, kind, text, pressure):
    return mem.save(
        text,
        tags=[str(job), field, f"kind:{kind}"],
        p_magnitude=pressure,
    )


def exact(result, rid, text):
    return (
        result.outcome == FOUND
        and len(result.hits) == 1
        and result.hits[0].id == rid
        and result.hits[0].text == text
    )


def file_four(mem, *, spread=False):
    """The four-fact shop; *spread* gives every fact its own pressure, so no two tie."""
    questions = []
    for i, name in enumerate(PEOPLE):
        job = str(7718 + i)
        for field, kind, template, direct, reworded, absent in ROWS:
            fact = f"Job {job} " + template.format(hour=8 + i, bay=1 + i, limit=400 + i * 50, name=name)
            pressure = 40 + len(questions) if spread else 70 if i % 2 == 0 else 90
            rid = file_fact(mem, job, field, kind, fact, pressure)
            questions.append((job, rid, fact, direct, reworded, absent))
    return questions


def test_four_facts_on_ten_jobs(open_store):
    with open_store() as mem:
        questions = file_four(mem)
        direct = reworded_found = absent_found = 0
        for job, rid, fact, direct_q, reworded_q, absent_q in questions:
            direct += exact(mem.ask(direct_q.format(job=job)), rid, fact)
            asked = mem.ask(reworded_q.format(job=job))
            reworded_found += asked.outcome == FOUND
            assert rid in [hit.id for hit in asked.hits]
            absent_found += mem.ask(absent_q.format(job=job)).outcome == FOUND
        assert (direct, reworded_found, absent_found) == (40, 0, 0)
        for job, rid, _fact, _direct, reworded_q, _absent in questions[:4]:
            mem.confirm_wording(reworded_q.format(job=job), rid)
    with open_store() as mem:
        transfer = absent_found = 0
        for job, rid, fact, _direct, reworded_q, absent_q in questions[4:]:
            transfer += exact(mem.ask(reworded_q.format(job=job)), rid, fact)
            absent_found += mem.ask(absent_q.format(job=job)).outcome == FOUND
        assert (transfer, absent_found) == (36, 0)


def test_pickup_asked_on_jobs_without_it(open_store):
    with open_store() as mem:
        file_fact(mem, 7718, "dropoff", "time", "Job 7718 was dropped off at 7:30 Monday.", 70)
        pickup = file_fact(mem, 7719, "pickup", "time", "Job 7719 pickup time is 9:00 Tuesday.", 70)
        other = mem.ask("When is pickup for 7718?")
        assert other.outcome != FOUND
        assert pickup not in [hit.id for hit in other.hits]
        assert exact(mem.ask("When is pickup for 7719?"), pickup, "Job 7719 pickup time is 9:00 Tuesday.")
        nothing = mem.ask("When is pickup for 9999?")
        assert nothing.outcome != FOUND
        assert nothing.hits == []


def test_changed_questions_stay_open(open_store):
    with open_store() as mem:
        questions = file_four(mem)
        for job, rid, _fact, _direct, reworded_q, _absent in questions[:4]:
            mem.confirm_wording(reworded_q.format(job=job), rid)
    with open_store() as mem:
        original = changed = 0
        for i in range(1, 10):
            job = str(7718 + i)
            expected = (
                f"Job {job} pickup time is {8 + i}:00 Tuesday.",
                f"Job {job} pickup time is {8 + i}:00 Tuesday.",
                f"Job {job} callback contact is {PEOPLE[i]}.",
            )
            for (ordinary, changed_q, *_), text in zip(CASES, expected):
                asked = mem.ask(ordinary.format(job=job))
                original += asked.outcome == FOUND and asked.hits[0].text == text
                changed += mem.ask(changed_q.format(job=job)).outcome == FOUND
        assert (original, changed) == (27, 0)
        added = []
        for _ordinary, changed_q, field, kind, text in CASES:
            fact = "Job 7719 " + text
            added.append((changed_q, file_fact(mem, 7719, field, kind, fact, 70), fact))
    with open_store() as mem:
        for changed_q, rid, fact in added:
            assert exact(mem.ask(changed_q.format(job=7719)), rid, fact)
        elsewhere = sum(
            mem.ask(changed_q.format(job=job)).outcome == FOUND
            for _ordinary, changed_q, *_ in CASES
            for job in range(7720, 7728)
        )
        assert elsewhere == 0


def test_six_facts_on_ten_jobs(open_store):
    questions = []

    def measure(mem):
        counts = [0, 0, 0]
        wrong = retained = 0
        for job, form, rid, fact, question in questions:
            asked = mem.ask(question)
            retained += any(hit.id == rid and hit.text == fact for hit in asked.hits)
            if asked.outcome == FOUND:
                good = exact(asked, rid, fact)
                counts[form] += good
                wrong += not good
        return counts, wrong, retained

    with open_store() as mem:
        for i, name in enumerate(PEOPLE):
            job = str(7718 + i)
            for field, kind, template, *forms in SIX:
                fact = f"Job {job} " + template.format(
                    hour=i + 8, early=7 + i % 5, day=DAYS[i % 5], bay=i + 1, limit=400 + i * 50, name=name
                )
                rid = file_fact(mem, job, field, kind, fact, 90 if i % 2 else 70)
                for form, text in enumerate(forms):
                    questions.append((job, form, rid, fact, text.format(job=job)))
        assert measure(mem) == ([60, 0, 0], 0, 180)
        taught = 0
        for job, form, rid, _fact, question in questions:
            if job == "7718" and form:
                mem.confirm_wording(question, rid)
                taught += 1
        assert taught == 12
    with open_store() as mem:
        assert measure(mem) == ([60, 60, 60], 0, 180)


def test_untagged_direct_questions(open_store):
    with open_store() as mem:
        checked = 0
        for i, name in enumerate(PEOPLE):
            job = str(7718 + i)
            for _field, _kind, template, direct, *_ in ROWS:
                fact = f"Job {job} " + template.format(hour=8 + i, bay=1 + i, limit=400 + i * 50, name=name)
                rid = mem.save(fact, p_magnitude=70 if i % 2 == 0 else 90)
                checked += exact(mem.ask(direct.format(job=job)), rid, fact)
        assert checked == 40


def test_recall_is_unchanged(open_store):
    queries = [
        template.format(job=7718 + i)
        for i in (0, 3, 6, 9, 5)
        for template in (ROWS[0][3], ROWS[1][4], ROWS[2][3], ROWS[3][4])
    ]
    with open_store() as used, open_store("never.db") as never:
        used_questions = file_four(used, spread=True)
        file_four(never, spread=True)

        def texts(mem):
            return [[hit.text for hit in mem.recall(query)] for query in queries]

        def ids(mem):
            return [[hit.id for hit in mem.recall(query)] for query in queries]

        before_ids, before_texts = ids(used), texts(used)
        for job, rid, _fact, direct, reworded, absent in used_questions:
            used.ask(direct.format(job=job))
            used.ask(absent.format(job=job))
            if job == "7718":
                used.confirm_wording(reworded.format(job=job), rid)
        assert ids(used) == before_ids
        assert texts(used) == before_texts == texts(never)
