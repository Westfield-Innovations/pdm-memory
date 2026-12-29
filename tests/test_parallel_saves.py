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
