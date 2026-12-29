"""Callers that save the same thing at the same moment must not leave copies."""

from __future__ import annotations

import os
import threading
import time
import uuid

import pytest

from pdm_memory import Memory

DSN = os.environ.get("PDM_TEST_POSTGRES_URL")
KINDS = [
    "sqlite",
    pytest.param(
        "postgres", marks=pytest.mark.skipif(not DSN, reason="set PDM_TEST_POSTGRES_URL")
    ),
]
CALLERS = 8
TAGS = ["alpha", "beta", "gamma"]


@pytest.fixture(params=KINDS)
def mem(request, tmp_path):
    if request.param == "postgres":
        memory = Memory(store=DSN, user=f"par-{uuid.uuid4().hex[:8]}")
    else:
        memory = Memory(store=str(tmp_path / "m.db"), user="shop")
    yield memory
    memory.close()


def _together(work, callers=CALLERS):
    """Run ``work(i)`` in ``callers`` threads released at once; return results."""
    barrier = threading.Barrier(callers)
    results: list = [None] * callers

    def run(i):
        barrier.wait()
        try:
            results[i] = work(i)
        except BaseException as exc:  # reported by the test, not lost in the thread
            results[i] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(callers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def _rows(mem):
    return len(mem.list(limit=1000).items)


def test_parallel_saves_of_one_fact_leave_one_row(mem):
    ids = _together(lambda i: mem.save("The spare key is in box nine", tags=TAGS))
    assert all(isinstance(x, str) for x in ids), ids
    assert len(set(ids)) == 1
    assert _rows(mem) == 1


def test_parallel_save_many_of_one_fact_leaves_one_row(mem):
    items = [{"text": "The spare key is in box nine", "tags": TAGS}]
    results = _together(lambda i: mem.save_many(items))
    assert all(isinstance(x, dict) for x in results), results
    assert sum(x["saved"] for x in results) == 1
    assert sum(x["errors"] for x in results) == 0
    assert _rows(mem) == 1


def test_parallel_saves_without_dedupe_may_repeat(mem):
    _together(lambda i: mem.save("The spare key is in box nine", tags=TAGS, dedupe=False))
    assert _rows(mem) == CALLERS


def test_different_facts_all_stay(mem):
    _together(lambda i: mem.save(f"Fact number {i} is on the shelf", tags=TAGS))
    assert _rows(mem) == CALLERS


@pytest.mark.skipif(not DSN, reason="set PDM_TEST_POSTGRES_URL")
def test_postgres_different_facts_do_not_wait_on_each_other():
    holder = Memory(store=DSN, user=f"par-{uuid.uuid4().hex[:8]}")
    other = Memory(store=DSN, user=holder._user)
    try:
        from pdm_memory.storage.schema import hash_fact_text

        with holder._storage.fact_lock(holder._user, [hash_fact_text("held fact")]):
            started = time.monotonic()
            other.save("a different fact entirely", tags=TAGS)
            assert time.monotonic() - started < 2
            blocked = threading.Event()

            def same():
                other.save("held fact", tags=TAGS)
                blocked.set()

            thread = threading.Thread(target=same)
            thread.start()
            time.sleep(0.5)
            assert not blocked.is_set()  # the same fact does wait
        thread.join(5)
        assert blocked.is_set()
    finally:
        holder.close()
        other.close()


def test_parallel_saves_with_one_key_all_get_the_existing_id(mem):
    ids = _together(
        lambda i: mem.save(f"Order {i} was packed", tags=TAGS, idempotency_key="order-77")
    )
    assert all(isinstance(x, str) for x in ids), ids
    assert len(set(ids)) == 1
    assert _rows(mem) == 1


def test_parallel_save_many_with_one_key_leaves_one_row(mem):
    results = _together(
        lambda i: mem.save_many(
            [
                {"text": f"Order {i} was packed", "tags": TAGS, "idempotency_key": "order-77"},
                {"text": f"Order {i} is on the shelf", "tags": TAGS},
            ]
        )
    )
    assert all(isinstance(x, dict) for x in results), results
    assert sum(x["errors"] for x in results) == 0
    assert _rows(mem) == 1 + CALLERS


def test_a_key_stored_between_check_and_insert_returns_the_stored_id(mem, monkeypatch):
    first = mem.save("Order 1 was packed", tags=TAGS, idempotency_key="k1")
    real = mem._storage.find_by_idempotency_key
    calls = []

    def once_blind(*args, **kwargs):
        calls.append(1)
        return None if len(calls) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(mem._storage, "find_by_idempotency_key", once_blind)
    assert mem.save("Order 2 was packed", tags=TAGS, idempotency_key="k1") == first
    assert _rows(mem) == 1


def test_the_callers_transaction_stays_usable_after_a_repeated_key(mem, monkeypatch):
    first = mem.save("Order 1 was packed", tags=TAGS, idempotency_key="k1")
    real = mem._storage.find_by_idempotency_key
    calls = []

    def once_blind(*args, **kwargs):
        calls.append(1)
        return None if len(calls) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(mem._storage, "find_by_idempotency_key", once_blind)
    with mem._storage.transaction():
        assert mem.save("Order 2 was packed", tags=TAGS, idempotency_key="k1") == first
        other = mem.save("Order 3 was packed", tags=TAGS)
    assert other != first
    assert _rows(mem) == 2


def test_a_key_of_a_deleted_memory_can_be_used_again(mem):
    first = mem.save("Order 1 was packed", tags=TAGS, idempotency_key="k1")
    mem.delete(first)
    second = mem.save("Order 2 was packed", tags=TAGS, idempotency_key="k1")
    assert second != first


def test_other_integrity_errors_still_surface(mem):
    from pdm_memory.storage.errors import IdempotencyKeyTaken

    sig = mem._build_signature_record(
        "Order 1 was packed", source="manual", tags=TAGS, p_magnitude=50, t_persistence=30,
        drawer="general", regime="neutral", phase_privilege=1.0, deadline=None, event_at=None,
        metadata=None, shape=None, idempotency_key=None,
    )
    mem._storage.save(sig)
    with pytest.raises(Exception) as caught:
        mem._storage.save(sig)  # the same id again
    assert not isinstance(caught.value, IdempotencyKeyTaken)
