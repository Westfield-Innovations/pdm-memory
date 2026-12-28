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
