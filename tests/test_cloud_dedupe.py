"""A cloud save with ``dedupe`` asks the server to check and save in one step."""

from __future__ import annotations

import pytest

from pdm_memory import Memory
from pdm_memory.storage.cloud_driver import CloudDriver
from tests.cloud_fake import auth


class _Answer:
    content = b"{}"

    def json(self) -> dict:
        return {"id": "stored-id"}


@pytest.fixture
def posted(monkeypatch):
    bodies: list[dict] = []

    def post(self, path, payload, *, timeout=None):
        bodies.append(payload)
        return _Answer()

    monkeypatch.setattr(CloudDriver, "_post", post)
    monkeypatch.setattr(CloudDriver, "find_by_hash", lambda self, *args, **kwargs: None)
    return bodies


def _save(**kwargs) -> str:
    memory = Memory(storage=CloudDriver(auth=auth(), base_url="http://cloud.test"), user="default")
    return memory.save("The gate opens at seven", tags=["gate", "open", "time"], **kwargs)


def test_a_save_with_dedupe_says_so(posted):
    assert _save(dedupe=True) == "stored-id"
    assert posted[-1]["dedupe"] is True


def test_a_save_without_dedupe_does_not(posted):
    _save(dedupe=False)
    assert "dedupe" not in posted[-1]
