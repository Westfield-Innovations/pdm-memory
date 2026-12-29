# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Which conflicting pairs may be merged unasked, and what the merged memory keeps.

Two facts that differ in a date or in whom they are about are usually two facts,
not one fact told twice. A wrong "keep apart" leaves a pair for a person to
settle; a wrong merge deletes a memory. So every doubt here keeps them apart.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from pdm_memory.core.signature import REOPENED, SignatureRecord

_WORD = re.compile(r"[^\W\d_][\w'’-]*")
# P-101, Room4: a name that carries a number ("50C" is a value, not a name).
_NUMBERED_NAME = re.compile(r"\b[^\W\d_]+[-_]?\d[\w-]*")
_NAMED_NUMBER = re.compile(r"\b([^\W\d_]{2,})\s+#?(\d+)\b(?![.,:/%]\d)")
# Whom or what a fact is for, also when it is typed in lower case.
_FOR_WHOM = re.compile(r"\b(?:for|with|для)\s+([^\W\d_][\w'’-]*)", re.IGNORECASE)
_NUMERIC_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})\b")
_CLOCK = re.compile(r"\b\d{1,2}:\d{2}\b")

_MONTH = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
    r"січ\w+|лют(?:ого|ий)|берез(?:ня|ень)|квіт(?:ня|ень)|трав(?:ня|ень)|черв(?:ня|ень)|"
    r"лип(?:ня|ень)|серп(?:ня|ень)|верес(?:ня|ень)|жовт(?:ня|ень)|листопада?|груд(?:ня|ень)|"
    r"январ[ья]|феврал[ья]|марта?|апрел[ья]|ма[йя]|июн[ья]|июл[ья]|августа?|"
    r"сентябр[ья]|октябр[ья]|ноябр[ья]|декабр[ья]"
)
_DAY = (
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|today|tomorrow|yesterday|"
    r"понеділ\w+|вівтор\w+|серед[ауи]|четвер\w*|п['’]ятниц\w+|субот\w+|неділ\w+|"
    r"сьогодні|завтра|вчора|понедельник\w*|вторник\w*|сред[ауы]|четверг\w*|пятниц\w+|"
    r"суббот\w+|воскресень\w+|сегодня|вчера"
)
_WORDED_DATE = re.compile(
    rf"\b(?:(\d{{1,2}})(?:st|nd|rd|th)?\s+)?({_MONTH})\b(?:\s+(\d{{1,2}})(?:st|nd|rd|th)?\b)?"
    rf"|\b({_DAY})\b",
    re.IGNORECASE,
)
_CALENDAR = re.compile(rf"(?:{_MONTH}|{_DAY})\Z", re.IGNORECASE)
# Sentence openers that state the rule itself: a pair differing here is one fact, reversed.
_NOT_A_NAME: frozenset[str] = frozenset(
    ["a", "an", "the", "this", "that", "i", "we", "you", "he", "she", "it", "they", "my", "our", "your", "always", "never", "not", "no", "do", "don't", "dont", "use", "avoid", "prefer", "enable", "disable", "allow", "forbid", "like", "love", "hate", "all", "any", "every", "there", "я", "ми", "ви", "він", "вона", "воно", "вони", "не", "ні", "ніколи", "завжди", "використовуй", "уникай", "мы", "вы", "он", "она", "они", "нет", "никогда", "всегда", "используй", "избегай"]
)


def why_apart(a: SignatureRecord, b: SignatureRecord) -> str | None:
    """Why *a* and *b* must not be merged unasked, or None when they may be."""
    for name in ("t_deadline", "t_event_at", "due"):
        left, right = _utc(getattr(a, name)), _utc(getattr(b, name))
        if left and right and left != right:
            return f"different {name}"
    if a.direction and b.direction and _claim(a) != _claim(b):
        return "different claims"
    text_a, text_b = a.compressed_fact or "", b.compressed_fact or ""
    dates_a, dates_b = _dates(text_a), _dates(text_b)
    if dates_a and dates_b and dates_a != dates_b:
        return "different dates in the text"
    if _name_other_things(text_a, text_b):
        return "different entities"
    return None


def merged_metadata(winner: SignatureRecord, other: SignatureRecord) -> dict[str, Any]:
    """Both metadata, *winner* first. The revision chain names the old ids, so it stays there."""
    merged = {**(other.metadata or {}), **(winner.metadata or {})}
    for key in ("supersedes", "superseded_by", "revision"):
        merged.pop(key, None)
    return merged


def carried_state(winner: SignatureRecord, other: SignatureRecord) -> dict[str, Any]:
    """The columns ``Memory.save`` does not take: use, verdict counts, status and outcome."""
    claim = winner if winner.direction or not other.direction else other
    used = [t for t in (_utc(winner.last_retrieved), _utc(other.last_retrieved)) if t]
    reopened = REOPENED in (winner.validation_status, other.validation_status)
    return {
        "urgency_rate": winner.urgency_rate,
        "retrieval_count": winner.retrieval_count + other.retrieval_count,
        "last_retrieved": max(used, default=None),
        "validation_prediction_total": (
            winner.validation_prediction_total + other.validation_prediction_total
        ),
        "validation_prediction_correct": (
            winner.validation_prediction_correct + other.validation_prediction_correct
        ),
        "validation_status": REOPENED if reopened else winner.validation_status,
        "outcome": claim.outcome,
        "verdict": claim.verdict,
        "event_time": claim.event_time,
        "report_time": claim.report_time,
    }


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _claim(rec: SignatureRecord) -> tuple[Any, ...]:
    return rec.direction, _utc(rec.due), rec.outcome_source, rec.verdict


def _dates(text: str) -> set[str]:
    found = set(_NUMERIC_DATE.findall(text)) | set(_CLOCK.findall(text))
    for before, month, after, day in _WORDED_DATE.findall(text):
        found.add((day or f"{month[:3]} {before or after}").casefold().strip())
    return found


def _name_other_things(text_a: str, text_b: str) -> bool:
    words_a, words_b = _words(text_a), _words(text_b)
    names_a, names_b = _names(text_a), _names(text_b)
    return bool(names_a - words_b and names_b - words_a)


def _words(text: str) -> set[str]:
    return {_bare(w) for w in _WORD.findall(text)} | _numbered(text)


def _names(text: str) -> set[str]:
    words = _WORD.findall(text)
    names = {w for w in words if w[0].isupper()} | set(_FOR_WHOM.findall(text))
    # "Sensor A" is a name; "A sensor" is not.
    letters = {w.casefold() for w in words[1:] if len(w) == 1 and w.isupper() and w != "I"}
    return letters | {
        bare
        for w in names
        if (bare := _bare(w)) not in _NOT_A_NAME and not _CALENDAR.match(bare)
    } | _numbered(text)


def _numbered(text: str) -> set[str]:
    found = {name.casefold() for name in _NUMBERED_NAME.findall(text)}
    # "Pump 1" and "Pump 2" are two pumps; "is 50" and "July 10" name nothing.
    found |= {
        f"{word} {number}".casefold()
        for word, number in _NAMED_NUMBER.findall(text)
        if word[0].isupper() and not _CALENDAR.match(word)
    }
    return found


def _bare(word: str) -> str:
    return re.sub(r"['’]s?\Z", "", word.casefold())
