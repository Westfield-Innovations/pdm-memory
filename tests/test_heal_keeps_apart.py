"""heal merges one fact told twice, never two facts, and a merge loses nothing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from pdm_memory import Claim, Memory
from pdm_memory.core.reconcile import why_apart
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.event_log import EventLog
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver

USER = "u"
MARCH_3 = datetime(2027, 3, 3, 10, tzinfo=timezone.utc)
MARCH_9 = datetime(2027, 3, 9, 15, tzinfo=timezone.utc)


@pytest.fixture
def mem(tmp_path):
    with Memory(store=str(tmp_path / "h.db"), user=USER) as m:
        yield m


def _heal(mem):
    return mem.audit_and_heal(
        torsion_threshold=0.1, auto_reconcile_threshold=0.1, run_decay=False, merge_conflicts=True
    )


def _rec(mem, memory_id):
    return mem._storage.get(memory_id, user=USER)


def test_two_dentist_appointments_stay_two(mem):
    tags = ["dentist", "appointment", "family"]
    anna = mem.save("Dentist appointment for Anna at the clinic", tags=tags, drawer="family",
                    p_magnitude=80, deadline=MARCH_3)
    bob = mem.save("Dentist appointment for Bob at the clinic", tags=tags, drawer="family",
                   p_magnitude=80, deadline=MARCH_9)
    # The pair scores over the default bar, so only the guard keeps it whole.
    assert mem.detect_torsion()[0].torsion_score > 0.85
    summary = mem.audit_and_heal(run_decay=False)
    assert (summary["reconciled"], summary["skipped"]) == (0, 1)
    assert _rec(mem, anna).t_deadline == MARCH_3
    assert _rec(mem, bob).t_deadline == MARCH_9
    assert mem.audit_and_heal(run_decay=False, dry_run=True)["reconciled"] == 0


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Dentist appointment for Anna", "Dentist appointment for Bob"),
        ("dentist appointment for anna", "dentist appointment for bob"),
        ("Запис до лікаря для Анни", "Запис до лікаря для Богдана"),
        ("Anna has 5 days of leave", "Bob has 8 days of leave"),
        ("Pump P-101 runs at 50 bar", "Pump P-102 runs at 70 bar"),
        ("Pump 1 runs at 50 bar", "Pump 2 runs at 70 bar"),
        ("Sensor A reads 50", "Sensor B reads 70"),
        ("Review is on July 10", "Review is on July 15"),
        ("Release is on Friday", "Release is on Saturday"),
        ("Зустріч 10 липня", "Зустріч 15 липня"),
    ],
)
def test_other_entities_or_dates_are_kept_apart(a, b):
    left, right = SignatureRecord(compressed_fact=a), SignatureRecord(compressed_fact=b)
    assert why_apart(left, right) and why_apart(right, left)
    assert why_apart(left, left) is None


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Always deploy on green", "Never deploy on green"),
        ("The reactor limit is 50 bar", "The reactor limit is 70 bar"),
        ("Anna prefers tea", "Anna avoids tea"),
        ("Dentist appointment for Anna", "Dentist appointment for Anna is confirmed"),
    ],
)
def test_one_fact_told_twice_may_still_be_merged(a, b):
    assert why_apart(SignatureRecord(compressed_fact=a), SignatureRecord(compressed_fact=b)) is None


def test_a_merge_keeps_every_field_and_link(mem):
    base = mem.save("Supplier quote", tags=["supplier", "quote", "x"], p_magnitude=80)
    due = datetime.now(tz=timezone.utc) + timedelta(days=30)
    low = mem.save("The reactor limit is 50 bar", tags=["reactor", "limit", "bar"], p_magnitude=60,
                   deadline=MARCH_3, event_at=MARCH_9, metadata={"from": "log", "kept": 1},
                   rests_on=[base], claim=Claim("occurs", due, outcome_source="feed"))
    high = mem.save("The reactor limit is 70 bar", tags=["reactor", "limit", "bar"], p_magnitude=80,
                    metadata={"from": "manual"})
    above = mem.save("Order the valve", tags=["order", "valve", "x"], p_magnitude=80, rests_on=[low])
    mem.reinforce(low)
    mem.penalize(high)
    mem.touch([low])
    mem.touch([high])

    assert _heal(mem)["reconciled"] == 1
    assert _rec(mem, low) is None and _rec(mem, high) is None
    (merged,) = [r for r in mem._storage.list(user=USER) if r.source == "reconcile"]
    assert merged.compressed_fact == "The reactor limit is 70 bar"
    assert (merged.t_deadline, merged.t_event_at) == (MARCH_3, MARCH_9)
    assert merged.metadata["from"] == "manual" and merged.metadata["kept"] == 1
    assert (merged.validation_prediction_total, merged.validation_prediction_correct) == (2, 1)
    assert merged.retrieval_count == 2 and merged.last_retrieved is not None
    assert (merged.direction, merged.due, merged.outcome_source) == ("occurs", due, "feed")
    links = mem._storage.links
    assert [lk.neighbor_id for lk in links(USER, [merged.id], side="out", kind="support")] == [base]
    assert [lk.pressure_id for lk in links(USER, [merged.id], side="in", kind="support")] == [above]


def test_the_event_and_entity_of_a_fact_survive_a_merge(tmp_path):
    driver = EventfulSQLiteDriver(db_path=str(tmp_path / "e.db"))
    with Memory(storage=driver, user=USER) as mem:
        log = EventLog(mem)
        for value in (50, 70):
            log.ingest(
                event=log.event("report", raw_reference=f"r:{value}"),
                payload=f"Pump runs at {value} bar",
                facts=[{"text": f"Pump runs at {value} bar", "tags": ["pump", "bar", "plant"],
                        "about": "Main pump"}],
            )
        before = driver.provenance_of([r.id for r in driver.list(user=USER)], user=USER)
        assert len(before) == 2
        assert _heal(mem)["reconciled"] == 1
        (merged,) = driver.list(user=USER)
        event, entity = driver.provenance_of([merged.id], user=USER)[merged.id]
        assert event in {e for e, _ in before.values()}
        assert {entity} == {n for _, n in before.values()}


def test_facts_linked_to_different_entities_stay_apart(tmp_path):
    driver = EventfulSQLiteDriver(db_path=str(tmp_path / "e.db"))
    with Memory(storage=driver, user=USER) as mem:
        log = EventLog(mem)
        for value, about in ((50, "north"), (70, "south")):
            log.ingest(
                event=log.event("report", raw_reference=f"r:{value}"),
                payload=f"pump runs at {value} bar",
                facts=[{"text": f"pump runs at {value} bar", "tags": ["pump", "bar", "plant"],
                        "about": about}],
            )
        summary = _heal(mem)
        assert (summary["reconciled"], summary["skipped"]) == (0, 1)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Allergic to peanuts", "Not allergic to peanuts"),
        ("Room 12 rent paid 500", "Room 12 rent paid 900"),
    ],
)
def test_contradicting_facts_are_listed_and_both_kept(mem, a, b):
    tags = ["home", "note", "family"]
    ids = {mem.save(a, tags=tags, p_magnitude=90), mem.save(b, tags=tags, p_magnitude=60)}
    summary = mem.audit_and_heal(run_decay=False)
    assert (summary["reconciled"], summary["skipped"]) == (0, 1)
    (conflict,) = summary["conflicts"]
    assert set(conflict["ids"]) == ids and set(conflict["texts"]) == {a, b}
    assert "1 contradiction left for review" in summary["narrative"]
    assert {hit.text for hit in mem.list().items} == {a, b}

    allowed = mem.audit_and_heal(run_decay=False, merge_conflicts=True)
    assert (allowed["reconciled"], allowed["conflicts"]) == (1, [])
    assert [hit.text for hit in mem.list().items] == [a]
