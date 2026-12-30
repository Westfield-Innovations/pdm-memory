"""A question about one record finds that record, however many others compete."""

from __future__ import annotations

import inspect

import pytest

from pdm_memory import Memory
from pdm_memory.core.record_ids import asked_ids
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.event_log import EventLog
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver


@pytest.fixture
def mem(tmp_path):
    memory = Memory(store=str(tmp_path / "m.db"), user="shop")
    yield memory
    memory.close()


def _fill(mem, count, *, tags=("pickup", "trailer", "yard"), pressure=95):
    mem.save_many(
        [
            {
                "text": f"Trailer {8000 + number} pickup is at bay {number % 7}",
                "tags": list(tags),
                "p_magnitude": pressure,
            }
            for number in range(count)
        ]
    )


@pytest.mark.parametrize("competitors", [49, 50, 51, 2_100])
@pytest.mark.parametrize("tags", [["dispatch", "gate", "driver"], ["7718", "gate", "driver"]])
def test_the_asked_record_comes_first(mem, competitors, tags):
    target = mem.save("Trailer 7718 pickup is Wednesday at 9:30", tags=tags, p_magnitude=70)
    _fill(mem, competitors)

    for hits in (
        mem.recall("When is the pickup for trailer 7718?"),
        mem.retrieve("When is the pickup for trailer 7718?").hits,
        mem.recall("What happened to 7718?"),
    ):
        assert [hit.id for hit in hits] == [target]


@pytest.mark.parametrize("competitors", [49, 50, 51])
def test_a_fact_that_says_the_word_without_the_tag_is_still_found(mem, competitors):
    target = mem.save("Pickup moved to the north gate", tags=["dispatch", "gate", "yard"], p_magnitude=98)
    _fill(mem, competitors, pressure=60)
    assert target in [hit.id for hit in mem.recall("pickup", k=64, diversity_bias=None)]


def test_a_record_known_only_by_its_tag(mem):
    target = mem.save("Wash complete.", tags=["7718", "wash", "bay"], p_magnitude=70)
    _fill(mem, 60, tags=("wash", "trailer", "yard"))
    assert mem.recall("Did trailer 7718 get a wash?")[0].id == target


def test_a_tag_that_contains_the_number(mem):
    target = mem.save("Wash complete.", tags=["job-7718", "wash", "bay"], p_magnitude=70)
    assert mem.recall("Did job 7718 get a wash?")[0].id == target


def test_an_unknown_record_brings_no_other_record(mem):
    _fill(mem, 60)
    limit = mem.save("Every pickup needs a signed form", tags=["pickup", "rule", "form"], p_magnitude=80)
    assert [hit.id for hit in mem.recall("Who did the pickup for job 9999?")] == [limit]


def test_a_longer_number_is_another_record(mem):
    mem.save("Trailer 77180 pickup is Monday", tags=["pickup", "gate", "yard"], p_magnitude=90)
    assert mem.recall("When is the pickup for trailer 7718?") == []


def test_a_comparison_still_reaches_other_records(mem):
    mem.save("Trailer 7718 pickup is Monday", tags=["pickup", "gate", "yard"], p_magnitude=70)
    _fill(mem, 5)
    assert len(mem.recall("Which other pickups are there besides trailer 7718?")) > 1


def test_a_search_stopped_on_budget_resumes_without_repeats(mem):
    mine = {
        mem.save(f"Trailer 7718 pickup note {letter}", tags=tags, p_magnitude=70)
        for letter, tags in (
            ("one", ["pickup", "gate", "yard"]),
            ("two", ["dispatch", "gate", "yard"]),
        )
    }
    mine.add(mem.save("Pickup signed", tags=["7718", "pickup", "form"], p_magnitude=70))
    _fill(mem, 60)
    seen, token = [], None
    for _ in range(100):
        result = mem.retrieve("pickup for trailer 7718", budget=1, continuation=token, k=5)
        seen += [hit.id for hit in result.hits]
        token = result.continuation
        if token is None:
            break
    assert token is None
    assert sorted(seen) == sorted(mine)


def test_a_store_without_a_text_filter_still_answers(mem, monkeypatch):
    target = mem.save("Trailer 7718 pickup is Monday", tags=["pickup", "gate", "yard"], p_magnitude=70)
    original = mem._storage.list

    def older_list(user="default", limit=100, min_pressure=0.0, drawer=None, cursor_id=None,
                   include_deleted=False, tag_any=None, min_carried=0.0):
        return original(user, limit, min_pressure, drawer, cursor_id, include_deleted, tag_any,
                        min_carried)

    monkeypatch.setattr(mem._storage, "list", older_list)
    assert mem.recall("When is the pickup for trailer 7718?")[0].id == target


@pytest.mark.parametrize(
    ("cue", "ids"),
    [
        ("Status of JOB-7718", {"7718"}),
        ("Is WO-7718 done?", {"7718"}),
        ("Call 555-7718", set()),
        ("Who washed trailer 7718?", {"7718"}),
        ("work order #42", {"42"}),
        ("jobs 7718, 7719 and 7720", {"7718", "7719", "7720"}),
        ("Did we get paid for 7718?", {"7718"}),
        ("Хто помив причеп 7718?", {"7718"}),
        ("What did we plan for 2026?", set()),
        ("Who approved $7500?", set()),
        ("It took 1500 minutes", set()),
        ("call 555-1234", set()),
        ("Which invoices 2025 are unpaid?", set()),
        ("unpaid invoice 1500 usd", set()),
        ("Які рахунки 2025 року не оплачені?", set()),
        ("Хто виставив рахунок 1500 грн?", set()),
        ("Хто виставив рахунок 1500 гривень?", set()),
        ("invoice #2025", {"2025"}),
        ("JOB-2025", {"2025"}),
        ("Рахунок № 1500", {"1500"}),
        ("invoice 131", {"131"}),
        ("Які замовлення 12 січня?", set()),
        ("orders 12 and 14 January", set()),
        ("Which orders 30 days late?", set()),
        ("замовлення 30 днів тому", set()),
        ("visit 10:30", set()),
        ("visit 10 am", set()),
        ("рахунок 12.05.2026", set()),
        ("invoice 15 000 usd", set()),
        ("invoice 1500.50 usd", set()),
        ("рахунок 1500 тис грн", set()),
        ("рахунок 1500 злотих", set()),
        ("ticket 50 euros", set()),
        ("order #12 days late?", {"12"}),
        ("job 12 may be late", {"12"}),
        ("order 7718, 12 January", {"7718"}),
        ("invoice 131, 2 days late", {"131"}),
    ],
)
def test_which_numbers_are_records(cue, ids):
    assert asked_ids(cue) == ids


@pytest.mark.parametrize(
    "cue",
    [
        "Which invoices 2025 are unpaid?",
        "unpaid invoice 1500 usd",
        "Which invoices 12 January are unpaid?",
        "Which invoices 30 days late are unpaid?",
    ],
)
def test_a_year_or_an_amount_hides_no_record(mem, cue):
    ids = {
        mem.save(f"Invoice {number} from the {who} is unpaid", tags=["invoice", "unpaid", who])
        for number, who in ((118, "host"), (131, "phone"))
    }
    assert {hit.id for hit in mem.recall(cue)} == ids
    assert len(mem.recall("Is invoice 131 unpaid?")) == 1


def test_text_filter_in_any_case_and_literal_wildcards(tmp_path):
    store = EventfulSQLiteDriver(db_path=str(tmp_path / "app.db"))
    texts = ("Trailer 7718 washed", "Причеп помито", "Load is 50% done", "Load is 500 done")
    ids = {text: store.save(SignatureRecord(user="u", compressed_fact=text)) for text in texts}
    for words, expected in (
        (["7718"], [texts[0]]),
        (["причеп"], [texts[1]]),
        (["50%"], [texts[2]]),
        (["trailer", "причеп"], [texts[0], texts[1]]),
    ):
        for found in (
            store.list(user="u", fact_any=words),
            store.list_for_field("small", user="u", fact_any=words),
        ):
            assert {rec.id for rec in found} == {ids[text] for text in expected}
    store.close()


def test_recall_in_a_field_finds_the_asked_record(tmp_path):
    store = EventfulSQLiteDriver(db_path=str(tmp_path / "app.db"))
    memory = Memory(user="u", storage=store)
    target = memory.save(
        "Trailer 7718 pickup is Wednesday", tags=["dispatch", "gate", "yard"], p_magnitude=70
    )
    _fill(memory, 600)
    log = EventLog(memory)
    hits = log.recall("When is the pickup for trailer 7718?", field="yard", candidate_limit=50)
    assert [hit.id for hit in hits] == [target]
    store.close()


def test_a_store_that_filters_locally_is_read_once(mem, monkeypatch):
    target = mem.save("Trailer 7718 pickup is Monday", tags=["dispatch", "gate", "yard"], p_magnitude=70)
    _fill(mem, 1_200)
    expected = [hit.id for hit in mem.recall("When is the pickup for trailer 7718?")]
    calls = []
    original = mem._storage.list

    def counted(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(mem._storage, "list", counted)
    monkeypatch.setattr(mem._storage, "filters_locally", True, raising=False)
    # The signature check reads the wrapper, so say what the store supports.
    counted.__signature__ = inspect.signature(original)
    assert [hit.id for hit in mem.recall("When is the pickup for trailer 7718?")] == expected
    assert expected == [target]
    assert len(calls) == 3  # 1,201 rows in pages of 500
    assert not any(call["tag_any"] or call.get("fact_any") for call in calls)


def test_a_local_scan_resumes_like_a_filtered_one(mem, monkeypatch):
    for number in range(4):
        mem.save(f"Trailer 7718 pickup note {number}", tags=["gate", f"n{number}", "yard"], p_magnitude=70)
    _fill(mem, 60)
    monkeypatch.setattr(mem._storage, "filters_locally", True, raising=False)
    first = mem.retrieve("pickup for trailer 7718", budget=2, k=5)
    second = mem.retrieve(
        "pickup for trailer 7718", budget=2, k=5, continuation=first.continuation
    )
    assert len({hit.id for hit in first.hits + second.hits}) == 4


def test_strip_record_names_leaves_the_other_words():
    from pdm_memory.core.record_ids import strip_record_names

    assert strip_record_names("When is pickup for job 7718?").split() == ["When", "is", "pickup", "for", "?"]
    assert "7718" not in strip_record_names("When are they coming to get 7718?")
    assert strip_record_names("Job 7718 pickup at 8:00").split() == ["pickup", "at", "8:00"]
