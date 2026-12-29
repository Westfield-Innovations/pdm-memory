"""Several programs may open one PostgreSQL store at the same moment."""

from __future__ import annotations

import os
import threading

import pytest

from pdm_memory import Memory

DSN = os.environ.get("PDM_TEST_POSTGRES_URL", "")

pytestmark = pytest.mark.skipif(not DSN, reason="PDM_TEST_POSTGRES_URL is not set")


def test_stores_opened_at_once_all_open():
    Memory(store=DSN, user="opener").close()
    failures: list[str] = []
    for _ in range(3):
        start = threading.Barrier(6)

        def open_store(start=start):
            start.wait()
            try:
                Memory(store=DSN, user="opener").close()
            except Exception as exc:
                failures.append(f"{type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=open_store) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
    assert failures == []
