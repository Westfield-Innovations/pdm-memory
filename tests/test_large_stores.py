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
