# © 2026 Westfield Innovations LLC. Patent Pending.

"""The block a budget is set for is the block the model gets."""

from __future__ import annotations

import pytest

from pdm_memory import Memory
from pdm_memory.integrations import ContextWindowManager


@pytest.mark.parametrize("budget", [0, 30, 100, 400])
def test_the_formatted_block_stays_within_the_budget(tmp_path, budget) -> None:
    manager = ContextWindowManager(max_tokens=budget)
    manager._encoder = None  # the same count with or without tiktoken
    with Memory(store=str(tmp_path / "m.db"), user="u") as mem:
        for n in range(21):
            mem.save(f"Pump {n} is on.", tags=["pump", "site", "state"], p_magnitude=60 + n)
        hits = mem.recall("pump", k=21)
    assert len(hits) == 21

    kept = manager.fit(hits)
    block = manager.format_for_prompt(kept)

    assert not block or manager.count_tokens(block) <= budget
    assert [h.id for h in kept] == [h.id for h in hits][: len(kept)]
    assert bool(kept) is (budget >= 100)


def test_a_large_budget_keeps_every_memory(tmp_path) -> None:
    with Memory(store=str(tmp_path / "m.db"), user="u") as mem:
        mem.save("Pump one is on.", tags=["pump", "site", "state"], p_magnitude=80)
        hits = mem.recall("pump", k=5)
    assert ContextWindowManager(max_tokens=1500).fit(hits) == hits
