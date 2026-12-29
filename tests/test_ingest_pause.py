"""The pause between ingest batches is for a model's rate limit; no model, no pause."""

from __future__ import annotations

import time

from pdm_memory import Memory
from pdm_memory.ingest import batch as batch_module
from pdm_memory.ingest.batch import BatchProcessor


class _Ingester:
    def __init__(self, llm_client=None):
        self._llm_client = llm_client

    def ingest_rows(self, rows):
        return {"saved": len(rows), "skipped": 0, "errors": 0}


def _sleeps(monkeypatch, processor, ingester, rows=120):
    slept: list[float] = []
    monkeypatch.setattr(batch_module.time, "sleep", slept.append)
    processor.process([{"text": f"row {i}"} for i in range(rows)], ingester)
    return slept


def test_no_model_client_means_no_pause(monkeypatch):
    assert _sleeps(monkeypatch, BatchProcessor(batch_size=50), _Ingester()) == []


def test_a_model_client_keeps_the_default_pause(monkeypatch):
    assert _sleeps(monkeypatch, BatchProcessor(batch_size=50), _Ingester(object())) == [0.2, 0.2]


def test_a_pause_the_caller_sets_is_kept_without_a_client(monkeypatch):
    processor = BatchProcessor(batch_size=50, delay_seconds=0.3)
    assert _sleeps(monkeypatch, processor, _Ingester()) == [0.3, 0.3]


def test_a_pause_of_zero_stays_zero_with_a_client(monkeypatch):
    processor = BatchProcessor(batch_size=50, delay_seconds=0)
    assert _sleeps(monkeypatch, processor, _Ingester(object())) == []


def test_ingest_without_a_client_does_not_sleep(tmp_path):
    memory = Memory(store=str(tmp_path / "m.db"), user="shop")
    started = time.monotonic()
    counts = memory.ingest([{"text": f"Note number {i} is filed"} for i in range(200)])
    elapsed = time.monotonic() - started
    memory.close()
    assert counts["saved"] == 200
    assert elapsed < 0.5
