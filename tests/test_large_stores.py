"""What only shows on a full store: search order, index use, open transactions."""

from __future__ import annotations

import os
import uuid

import pytest

from pdm_memory import Memory

DSN = os.environ.get("PDM_TEST_POSTGRES_URL")


@pytest.fixture
def mem(tmp_path):
    memory = Memory(store=str(tmp_path / "m.db"), user="shop")
    yield memory
    memory.close()


@pytest.mark.skipif(not DSN, reason="set PDM_TEST_POSTGRES_URL")
def test_a_read_leaves_no_transaction_open():
    from psycopg.pq import TransactionStatus

    memory = Memory(store=DSN, user=f"read-{uuid.uuid4().hex[:8]}")
    driver = memory._storage
    try:
        memory_id = memory.save("The gate code is 4411", tags=["gate"])
        assert memory.recall("gate code")
        memory.get(memory_id)
        assert driver._conn().info.transaction_status == TransactionStatus.IDLE
        # Inside a transaction a read must not commit what came before it.
        with pytest.raises(RuntimeError), driver.transaction():
            driver.update(memory_id, user=memory._user, p_magnitude=11)
            driver.get(memory_id, user=memory._user)
            raise RuntimeError
        assert driver.get(memory_id, user=memory._user).p_magnitude != 11
    finally:
        memory.close()


def test_contrary_evidence_takes_the_tags_of_its_target(mem):
    target = mem.save("The gate code is 4411", tags=["gate", "code", "yard"])
    result = mem.apply_contrary_evidence(target, "The gate code was changed")
    assert set(mem.get(result.evidence_id).intent_tags) == {"gate", "code", "yard"}
    named = mem.apply_contrary_evidence(target, "The keypad is gone", evidence_tags=["keypad"])
    assert mem.get(named.evidence_id).intent_tags == ["keypad"]


def test_the_duplicate_check_uses_its_index(mem):
    conn = mem._storage._conn()
    queries: list[str] = []
    conn.set_trace_callback(queries.append)
    mem.save("The gate code is 4411", tags=["gate"], idempotency_key="k1")
    mem._storage.find_by_hashes(["h1", "h2"], user="shop")
    mem._storage.find_by_idempotency_keys(["k1", "k2"], user="shop")
    conn.set_trace_callback(None)
    checks = [
        q
        for q in queries
        if q.startswith("SELECT * FROM pdm_signatures")
        and ("compressed_fact_hash" in q or "idempotency_key" in q)
    ]
    assert len(checks) >= 3
    for query in checks:
        plan = " ".join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {query}"))
        assert "idx_pdm_user_fact_hash" in plan or "idx_pdm_user_idempotency" in plan


def _fill(mem, count):
    mem.save_many(
        [
            {"text": f"Note {number}", "tags": ["misc", "daily", "log"], "p_magnitude": 90}
            for number in range(count)
        ]
    )


@pytest.mark.parametrize("filters_locally", [False, True])
def test_a_word_in_the_text_is_reached_within_the_budget(mem, filters_locally, monkeypatch):
    monkeypatch.setattr(mem._storage, "filters_locally", filters_locally, raising=False)
    target = mem.save("The violin is in the marina locker", tags=["storage"], p_magnitude=75)
    _fill(mem, 60)
    found = mem.retrieve("violin marina", budget=5)
    assert not found.completed
    assert target in [hit.id for hit in found.hits]


@pytest.mark.parametrize("budget", [1, 2, 3, 7])
def test_a_search_with_text_matches_resumes_without_gaps_or_repeats(mem, budget):
    _fill(mem, 9)
    for number in range(4):
        mem.save(f"The violin was seen {number} times", tags=["storage"], p_magnitude=60)
    mem.save("Tuned by the luthier", tags=["violin"], p_magnitude=60)
    evaluated, token, seen = 0, None, []
    while True:
        page = mem.retrieve("violin", budget=budget, k=50, continuation=token)
        evaluated += page.evaluated
        seen += [hit.id for hit in page.hits]
        token = page.continuation
        if page.completed:
            break
    assert evaluated == 14
    assert len(seen) == len(set(seen))
