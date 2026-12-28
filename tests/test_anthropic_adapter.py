# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""The README's Anthropic example and signature generation, with a stand-in client."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pdm_memory import Memory
from pdm_memory.ingest import AutoSignatureGenerator, SignatureModelError
from pdm_memory.integrations import PDMAnthropicClient, wrap_anthropic

# https://platform.claude.com/docs/en/about-claude/model-deprecations, 2026-12-28
RETIRED = {
    "claude-3-haiku-20240307",
    "claude-3-5-haiku-20241022",
    "claude-3-opus-20240229",
    "claude-3-sonnet-20240229",
    "claude-3-5-sonnet-20240620",
    "claude-3-5-sonnet-20241022",
    "claude-3-7-sonnet-20250219",
    "claude-sonnet-4-20250514",
    "claude-sonnet-4-5-20250929",
    "claude-opus-4-20250514",
    "claude-opus-4-1-20250805",
}
SIGNATURE = json.dumps(
    {"compressed_fact": "Uses metric", "intent_tags": ["units", "metric", "prefs"], "p_magnitude": 70}
)


class _Refused(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"status {status_code}")
        self.status_code = status_code


class _Client:
    """Answers like a current model: a thinking block, then the text."""

    def __init__(self, text: str = "Metric.", error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.text, self.error = text, error
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        blocks = [SimpleNamespace(type="thinking", thinking="")]
        if self.text:
            blocks.append(SimpleNamespace(type="text", text=self.text))
        return SimpleNamespace(content=blocks, stop_reason="end_turn")


@pytest.fixture()
def memory(tmp_path):
    with Memory(store=str(tmp_path / "m.db"), user="alice") as mem:
        yield mem


def test_the_default_model_is_not_retired(memory):
    client = _Client()
    assert PDMAnthropicClient(client, memory).chat("What units?") == "Metric."
    AutoSignatureGenerator(client).generate("text")
    models = {call["model"] for call in client.calls}
    assert wrap_anthropic(api_key="test", memory=memory)._model in models
    assert not models & RETIRED


def test_a_reply_without_text_is_empty_and_logged(memory, caplog):
    assert PDMAnthropicClient(_Client(text=""), memory).chat("What units?") == ""
    assert "No text in the reply" in caplog.text


def test_signature_is_read_past_the_thinking():
    result = AutoSignatureGenerator(_Client(SIGNATURE)).generate("I like metric")
    assert result is not None and result.compressed_fact == "Uses metric"


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_refused_model_is_not_hidden(memory, status):
    client = _Client(error=_Refused(status))
    with pytest.raises(SignatureModelError, match=str(status)):
        memory.ingest([{"note": "one"}, {"note": "two"}], llm_client=client)
    assert len(client.calls) == 1  # neither retried nor asked again for the next row


def test_a_passing_error_costs_one_row_only(memory):
    assert AutoSignatureGenerator(_Client(error=_Refused(529))).generate("text") is None


def test_ingest_uses_the_callers_model(memory):
    client = _Client(SIGNATURE)
    counts = memory.ingest([{"note": "one"}], llm_client=client, llm_model="my-model")
    assert counts["saved"] == 1
    assert {call["model"] for call in client.calls} == {"my-model"}
