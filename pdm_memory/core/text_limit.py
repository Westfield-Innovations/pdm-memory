"""The length rule for a stored note: refuse a long text, or split it on purpose."""

from __future__ import annotations

MAX_TEXT_LENGTH = 500
MAX_TEXT_PARTS = 20

_SENTENCE_END = ".!?"
_MIN_CUT = MAX_TEXT_LENGTH // 2


class TextTooLong(ValueError):
    """A text is longer than a note may be. Nothing was saved."""

    def __init__(self, message: str, length: int) -> None:
        super().__init__(message)
        self.length = length


def require_text_fits(text: str) -> str:
    """Return the stripped text, or raise ``TextTooLong`` when it is over the limit."""
    stripped = text.strip()
    length = len(stripped)
    if length > MAX_TEXT_LENGTH:
        raise TextTooLong(
            f"This note is {length} characters; the limit is {MAX_TEXT_LENGTH}. "
            "Nothing was saved. Save it as shorter separate notes.",
            length,
        )
    return stripped


def _cut_point(window: str) -> int:
    """Where to cut a window of ``MAX_TEXT_LENGTH`` characters."""
    best = -1
    for index, char in enumerate(window[:-1]):
        if char in _SENTENCE_END and window[index + 1].isspace():
            best = index + 1
    newline = window.rfind("\n")
    if newline + 1 > best:
        best = newline + 1
    if best > _MIN_CUT:
        return best
    for index in range(len(window) - 1, 0, -1):
        if window[index].isspace():
            return index
    return len(window)


def split_text(text: str) -> list[str]:
    """Split a long text into parts of at most ``MAX_TEXT_LENGTH`` characters.

    Cuts after a sentence end or a line break past the middle of the window,
    else at the last space, else at the limit. Returns ``[]`` for blank text.
    """
    rest = text.strip()
    total = len(rest)
    parts: list[str] = []
    while len(rest) > MAX_TEXT_LENGTH:
        cut = _cut_point(rest[:MAX_TEXT_LENGTH])
        part = rest[:cut].strip()
        if part:
            parts.append(part)
        rest = rest[cut:].strip()
    if rest:
        parts.append(rest)
    if len(parts) > MAX_TEXT_PARTS:
        raise TextTooLong(
            f"This text is {total} characters and needs more than {MAX_TEXT_PARTS} "
            "parts. Nothing was saved.",
            total,
        )
    return parts
