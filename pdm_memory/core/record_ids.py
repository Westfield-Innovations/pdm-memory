"""
The record a question names: "job 7718", "trailer #42", "7718".

A number like this is an identity, not a word. Job 7719 shares every word with a
question about job 7718 and is still the wrong answer.
"""

from __future__ import annotations

import re
from collections.abc import Collection

_NOUN = (
    r"(?:jobs?|work\s+orders?|orders?|invoices?|tickets?|trailers?|trucks?|units?|"
    r"loads?|visits?|shipments?|vehicles?|wo|po|inv|tkt|"
    r"причеп\w*|замовлен\w*|рахун\w*|заявк\w*|прицеп\w*|заказ\w*|сч[её]т\w*)"
)
_MEASURE = (
    r"(?:%|hours?|hrs?|minutes?|mins?|days?|miles?|km|tons?|lbs?|kg|feet|ft|"
    r"dollars?|usd|eur|uah|годин|хвилин|дн|грн|час|минут|руб)"
)
# "job #7718", "JOB-7718": marked as a number, whatever it looks like. A dash counts
# only when it is tight. Unmarked, "invoices 2025" is a year.
_NUMBER_MARK = (
    r"(?:-|\s*(?:no\.?|number|№|#)\s*|\s*(?!(?:19|20)\d\d\b))"
)
# "invoice 1500 usd" is an amount, with the noun or without it.
_AMOUNT = (
    r"(?:%|(?:tons?|lbs?|kg|dollars?|usd|eur|uah|грн|гривен\w*|гривн\w*|руб(?:л\w*)?|"
    r"долар\w*|доллар\w*|євро|евро|кг)\b|[$€£₴₽](?!\d))"
)
_ID = rf"\d{{2,}}\b(?!\s*{_AMOUNT})"
_MORE_IDS = rf"(?:\s*(?:,|and|or|&|і|й|та|и|або|или)\s*#?{_ID})*"
_NAMED_RE = re.compile(rf"\b{_NOUN}{_NUMBER_MARK}({_ID}{_MORE_IDS})", re.IGNORECASE)
# A bare number of four digits or more: not a year, an amount, a measure, or part
# of a longer number.
_BARE_RE = re.compile(
    rf"(?<![\w$€£₴₽.,:/-])#?(?!(?:19|20)\d\d\b)(\d{{4,}})\b(?![.,]\d|[-/:]\d|\s*{_MEASURE}|\s*{_AMOUNT})",
    re.IGNORECASE,
)
# "What else is due besides job 7718?" asks about more than that job.
_BROAD_RE = re.compile(
    r"\b(?:others?|another|else|besides|except|next|compared?|similar|than|versus|vs|"
    r"інш\w*|крім|наступн\w*|порівн\w*|друг(?:ие|их|ой|ая)|кроме|следующ\w*|сравн\w*)\b",
    re.IGNORECASE,
)


def _named(text: str) -> set[str]:
    """Ids written after a record noun, lists included."""
    return {num for run in _NAMED_RE.findall(text) for num in re.findall(r"\d{2,}", run)}


def asked_ids(cue: str | None) -> frozenset[str]:
    """The record ids *cue* asks about."""
    text = cue or ""
    return frozenset(_named(text) | set(_BARE_RE.findall(text)))


def names_any(text: str, tags: Collection[str], ids: Collection[str]) -> bool:
    """Whether a fact carries one of *ids*, as a whole number in its text or tags."""
    if any(re.search(rf"(?<![\d.,]){re.escape(num)}(?!\d|[.,]\d)", text) for num in ids):
        return True
    return any(num in re.findall(r"\d+", str(tag)) for tag in tags for num in ids)


def about_other_record(text: str) -> bool:
    """Whether *text* names some record, by noun or by opening with its number."""
    return bool(_named(text) or _BARE_RE.match(text.strip()))


def is_broad(cue: str | None) -> bool:
    """Whether *cue* reaches past the record it names."""
    return bool(_BROAD_RE.search(cue or ""))
