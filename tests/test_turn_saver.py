"""Chat adapters save whole turns, split on purpose, and report what failed."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest

from pdm_memory import Memory
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.core.text_limit import MAX_TEXT_LENGTH, TextTooLong
from pdm_memory.integrations.anthropic_adapter import PDMAnthropicClient
from pdm_memory.integrations.gemini_adapter import PDMGeminiClient
from pdm_memory.integrations.groq_adapter import PDMGroqClient
from pdm_memory.integrations.ollama_adapter import PDMOllamaClient
from pdm_memory.integrations.openai_adapter import PDMOpenAIClient
from pdm_memory.integrations.turn_saver import CHAT_PRESSURE, TurnSaveError, save_turn
from pdm_memory.storage.cloud_driver import CloudDriver

LONG_REPLY = " ".join(f"word{index}" for index in range(220))  # about 1,300 characters


def _memory() -> MagicMock:
    return MagicMock(spec=Memory)


def test_turn_passes_the_cloud_check():
    memory = _memory()
    save_turn(memory, "hello there", "hi, how can I help", source="openai_chat")
    assert memory.save.call_count == 2
    for call in memory.save.call_args_list:
        record = SignatureRecord(
            compressed_fact=call.kwargs["text"],
            source=call.kwargs["source"],
            intent_tags=call.kwargs["tags"],
            p_magnitude=call.kwargs["p_magnitude"],
        )
        CloudDriver._validate_ingest_record(record)


def test_turn_tags_and_pressure():
    memory = _memory()
    save_turn(memory, "question", "answer", source="groq_chat")
    user_call, reply_call = memory.save.call_args_list
    assert user_call.kwargs["tags"] == ["conversation", "user_input", "chat"]
    assert reply_call.kwargs["tags"] == ["conversation", "ai_reply", "chat"]
    assert user_call.kwargs["p_magnitude"] == CHAT_PRESSURE == 50.0
    assert reply_call.kwargs["p_magnitude"] == 50.0
    assert user_call.kwargs["source"] == "groq_chat"


def test_long_reply_is_saved_whole_in_parts():
    memory = _memory()
    assert len(LONG_REPLY) > 1_000
    errors = save_turn(memory, "question", LONG_REPLY, source="openai_chat")
    assert errors == []
    reply_calls = [
        call for call in memory.save.call_args_list if "ai_reply" in call.kwargs["tags"]
    ]
    parts = len(reply_calls)
    assert parts >= 3
    saved_words = " ".join(call.kwargs["text"] for call in reply_calls).split()
    assert saved_words == LONG_REPLY.split()
    for index, call in enumerate(reply_calls, start=1):
        assert len(call.kwargs["text"]) <= MAX_TEXT_LENGTH
        assert call.kwargs["metadata"] == {"part": index, "parts": parts}


def test_short_turn_has_no_metadata_argument():
    memory = _memory()
    save_turn(memory, "question", "answer", source="openai_chat")
    for call in memory.save.call_args_list:
        assert "metadata" not in call.kwargs


def test_blank_side_is_not_saved():
    memory = _memory()
    assert save_turn(memory, "   ", "answer", source="openai_chat") == []
    assert memory.save.call_count == 1
    assert "ai_reply" in memory.save.call_args.kwargs["tags"]
    memory.save.reset_mock()
    save_turn(memory, "question", "", source="openai_chat")
    assert memory.save.call_count == 1


def test_one_failed_part_does_not_stop_the_rest():
    memory = _memory()
    reply = " ".join(["alpha beta gamma delta"] * 50)  # three parts
    calls = {"count": 0}

    def fail_second_reply_part(**kwargs):
        if "ai_reply" in kwargs["tags"]:
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("store down")
        return "id"

    memory.save.side_effect = fail_second_reply_part
    errors = save_turn(memory, "question", reply, source="openai_chat")
    assert memory.save.call_count == 4  # user message plus all three reply parts tried
    assert len(errors) == 1
    assert (errors[0].role, errors[0].part, errors[0].parts) == ("ai_reply", 2, 3)
    assert isinstance(errors[0].error, RuntimeError)


def test_reply_too_long_to_split_is_reported():
    memory = _memory()
    errors = save_turn(memory, "question", "x" * 10_001, source="openai_chat")
    assert memory.save.call_count == 1
    assert "user_input" in memory.save.call_args.kwargs["tags"]
    assert len(errors) == 1
    assert (errors[0].role, errors[0].part, errors[0].parts) == ("ai_reply", 0, 0)
    assert isinstance(errors[0].error, TextTooLong)


def test_log_has_no_message_text(caplog):
    memory = _memory()
    secret = "the secret note text"
    memory.save.side_effect = RuntimeError(f"cannot save: {secret}")
    with caplog.at_level(logging.DEBUG):
        errors = save_turn(memory, secret, "reply", source="openai_chat")
    assert errors and secret in str(errors[0].error)
    assert caplog.records
    for record in caplog.records:
        assert secret not in record.getMessage()
        assert secret not in str(record.exc_info)


def _openai():
    client = MagicMock()
    client.chat.completions.create.return_value.choices = [
        MagicMock(message=MagicMock(content="a reply"))
    ]
    return PDMOpenAIClient(client, memory=None)


def _anthropic():
    client = MagicMock()
    client.messages.create.return_value.content = [MagicMock(type="text", text="a reply")]
    return PDMAnthropicClient(client, memory=None)


def _gemini():
    client = MagicMock()
    client.models.generate_content.return_value.text = "a reply"
    return PDMGeminiClient(client, memory=None)


def _groq():
    client = MagicMock()
    client.chat.completions.create.return_value.choices = [
        MagicMock(message=MagicMock(content="a reply"))
    ]
    return PDMGroqClient(client, memory=None)


def _ollama():
    client = MagicMock()
    client.chat.return_value = {"message": {"role": "assistant", "content": "a reply"}}
    return PDMOllamaClient(client, memory=None)


@pytest.mark.parametrize(
    "build",
    [_openai, _anthropic, _gemini, _groq, _ollama],
    ids=["openai", "anthropic", "gemini", "groq", "ollama"],
)
def test_adapter_returns_the_reply_and_lists_the_failure(build):
    adapter = build()
    memory = _memory()
    memory.recall.return_value = []
    adapter._memory = memory
    assert adapter.save_errors == []

    memory.save.side_effect = RuntimeError("store down")
    assert adapter.chat("a question") == "a reply"
    assert len(adapter.save_errors) == 2
    assert all(isinstance(item, TurnSaveError) for item in adapter.save_errors)

    memory.save.side_effect = None
    assert adapter.chat("another question") == "a reply"
    assert adapter.save_errors == []
