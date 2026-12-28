"""Save one chat turn for the adapters: whole text, in parts when it is long."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from pdm_memory.core.text_limit import split_text

logger = logging.getLogger(__name__)

CHAT_PRESSURE = 50.0

_ROLE_TAGS = {
    "user_input": ["conversation", "user_input", "chat"],
    "ai_reply": ["conversation", "ai_reply", "chat"],
}


@dataclass(frozen=True)
class TurnSaveError:
    role: str  # "user_input" or "ai_reply"
    part: int  # 1-based; 0 when the text could not be split
    parts: int  # 0 when the text could not be split
    error: Exception


def _save_side(memory, role: str, text: str, source: str) -> list[TurnSaveError]:
    errors: list[TurnSaveError] = []
    try:
        pieces = split_text(text)
    except Exception as error:
        logger.warning(
            "[PDM] Could not split a chat turn: role=%s error=%s",
            role, type(error).__name__,
        )
        return [TurnSaveError(role, 0, 0, error)]
    total = len(pieces)
    for index, piece in enumerate(pieces, start=1):
        extra = {"metadata": {"part": index, "parts": total}} if total > 1 else {}
        try:
            memory.save(
                text=piece,
                source=source,
                tags=list(_ROLE_TAGS[role]),
                p_magnitude=CHAT_PRESSURE,
                **extra,
            )
        except Exception as error:
            logger.warning(
                "[PDM] Failed to save a chat turn: role=%s part=%d parts=%d error=%s",
                role, index, total, type(error).__name__,
            )
            errors.append(TurnSaveError(role, index, total, error))
    return errors


def save_turn(
    memory, user_message: str, assistant_reply: str, *, source: str
) -> list[TurnSaveError]:
    """Save both sides of a turn. A failure on one part never stops the others."""
    errors = _save_side(memory, "user_input", user_message, source)
    errors += _save_side(memory, "ai_reply", assistant_reply, source)
    return errors
