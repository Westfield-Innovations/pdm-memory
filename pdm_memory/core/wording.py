"""
Whether one fact explains a whole question about one record.

Plain functions over plain data: no storage, no model, no clock. A question is
answered only when a fact of the named record explains every word in it and
shows the kind of thing asked (a time, a place, an amount, a person). A wording
a person has confirmed explains the words it was confirmed for.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise

from pdm_memory.core.record_ids import strip_record_names
from pdm_memory.core.signature import MemoryHit

FOUND, UNCLEAR, MISSING = "found", "unclear", "missing"
KINDS = ("time", "place", "amount", "person", "reason", "way")

MAX_CANDIDATES = 5


def _stem(word: str) -> str:
    """One final "s" off a word of four letters or more, unless it ends in "ss"."""
    if len(word) >= 4 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _words(text: str) -> list[str]:
    """The words of *text*: casefolded, "n't" as "not", no "'s", plural "s" off."""
    folded = text.casefold().replace("\u2019", "'")
    folded = re.sub(r"\bcan't\b", "can not", folded)
    folded = re.sub(r"\bwon't\b", "will not", folded)
    folded = re.sub(r"\bshan't\b", "shall not", folded)
    folded = re.sub(r"n't\b", " not", folded)
    folded = re.sub(r"'s\b", "", folded)
    return [_stem(word) for word in re.findall(r"[^\W_]+", folded)]


def _word_set(text: str) -> frozenset[str]:
    return frozenset(_words(text))


_FRAME = _word_set(
    "a an the of to for on in at by with about from into is are was were be been am "
    "do does did has have had can could should would will shall may might must we "
    "they it i you he she them us me my our their your its this that these those "
    "there here and or but so if who whom whose what which when where why how much "
    "many please tell"
)
_OVERVIEW = _word_set(
    "happened happening going know status news update latest anything everything all"
)
_STATUS = _word_set(
    "cancelled canceled changed denied refused rejected declined postponed "
    "rescheduled delayed requested not never no without"
)
_GENERIC = _word_set("time date contact number name place set")
_ASKS_A_DAY = frozenset({"time", "date", "day"})
_US = _word_set("i we me us my our")
_THEM = _word_set("they them their he him his she her")
_PLACE_WORDS = ("in", "at", "on", "to", "from")
_WEEKDAYS = _word_set("monday tuesday wednesday thursday friday saturday sunday")
_MONTHS = _word_set(
    "january february march april may june july august september october "
    "november december jan feb mar apr jun jul aug sep sept oct nov dec"
)
_RECORD_NOUNS = _word_set(
    "job order invoice ticket trailer truck unit load visit shipment vehicle"
)


@dataclass(frozen=True)
class Fact:
    id: str
    text: str
    tags: tuple[str, ...]
    created_at: datetime
    in_doubt: bool = False
    several_records: bool = False  # its value may belong to another record it names


@dataclass(frozen=True)
class Wording:
    words: frozenset[str]
    kind: str  # "" when no kind was asked
    means: frozenset[str]


@dataclass(frozen=True)
class QuestionWords:
    words: tuple[str, ...]
    kind: str
    kind_word: str
    names: tuple[str, ...]
    tokens: tuple[str, ...] = ()


@dataclass(frozen=True)
class Decision:
    outcome: str
    reason: str
    fact_ids: tuple[str, ...]
    unexplained: tuple[str, ...]


@dataclass(frozen=True)
class AskResult:
    """What ``Memory.ask`` found: the outcome, why, the memories it rests on, what is left."""

    outcome: str
    reason: str
    hits: list[MemoryHit]
    unexplained: tuple[str, ...]
    wordings_checked: bool


class WordingRefused(ValueError):
    """A wording was not kept. ``reason`` says which rule refused it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def stem_words(text: str) -> tuple[str, ...]:
    """The words of *text* as the decision reads them, once each, in order."""
    return tuple(dict.fromkeys(_words(text)))


def is_status_word(word: str) -> bool:
    """Whether *word* says something was cancelled, changed, denied or never."""
    return word in _STATUS


# --- Reading a question ---------------------------------------------------------


def _kind_asked(tokens: Sequence[str]) -> tuple[str, str, frozenset[str]]:
    """The kind a question asks, the word that asks it, and the words it uses up."""
    pairs = list(pairwise(tokens))
    if "when" in tokens:
        return "time", "when", frozenset()
    if "what" in tokens or "which" in tokens:
        start = tokens.index("what" if "what" in tokens else "which")
        for word in tokens[start + 1 : start + 6]:
            if word in _ASKS_A_DAY:
                return "time", word, frozenset()
    for first, second in pairs:
        if first == "how" and second in ("soon", "late"):
            return "time", f"how {second}", frozenset({second})
    if "where" in tokens:
        return "place", "where", frozenset()
    if any(word in tokens for word in ("who", "whom", "whose")):
        word = next(word for word in tokens if word in ("who", "whom", "whose"))
        return "person", word, frozenset()
    for first, second in pairs:
        if first == "how" and second in ("much", "many"):
            return "amount", f"how {second}", frozenset()
    if "why" in tokens:
        return "reason", "why", frozenset()
    if "how" in tokens:
        return "way", "how", frozenset()
    return "", "", frozenset()


def _names(text: str) -> tuple[str, ...]:
    """Capitalised words other than the first, in the order written."""
    if not any(char.islower() for char in text):
        return ()
    names: list[str] = []
    raw = re.findall(r"[^\W_]+(?:['\u2019][^\W_]+)?", text)
    for position, token in enumerate(raw):
        if position == 0 or not token[0].isupper():
            continue
        for word in _words(token):
            if word in _FRAME or word in _STATUS or word in _WEEKDAYS or word in _MONTHS:
                continue
            if word not in names:
                names.append(word)
    return tuple(names)


def read_question(question: str) -> QuestionWords:
    """The words a question needs explained, the kind it asks and the names in it."""
    stripped = strip_record_names(question, lone_nouns=False)
    tokens = _words(stripped)
    kind, kind_word, used = _kind_asked(tokens)
    words: list[str] = []
    for token in tokens:
        if token in _FRAME or token in used or token in words:
            continue
        words.append(token)
    if words and all(word in _OVERVIEW for word in words):
        words = []
    return QuestionWords(tuple(words), kind, kind_word, _names(stripped), tuple(tokens))


# --- Reading a fact -------------------------------------------------------------

_CLOCK_RE = re.compile(r"\b\d{1,2}:\d{2}\b")
_NUMERIC_DATE_RE = re.compile(r"\b\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}\b")
_MONTH_NAMES = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
    r"aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_MONTH_DAY_RE = re.compile(
    rf"\b{_MONTH_NAMES}\.?\s+\d{{1,2}}\b|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH_NAMES}\b",
    re.IGNORECASE,
)
_DAYTIME_RE = re.compile(
    r"\b(?:noon|midnight|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)
_UNITS = (
    r"(?:usd|eur|gbp|dollars?|euros?|pounds?|kg|lbs?|tons?|miles?|km|hours?|hrs?|"
    r"minutes?|mins?|days?|pcs|pieces|units?)"
)
_AMOUNT_RE = re.compile(
    rf"[$\u20ac\u00a3]\s?\d|\d[\d.,]*\s*(?:%|{_UNITS}\b)",
    re.IGNORECASE,
)


def _kinds_in_text(text: str) -> frozenset[str]:
    """The kinds of value a fact's own text shows."""
    kinds: set[str] = set()
    if (
        _CLOCK_RE.search(text)
        or _NUMERIC_DATE_RE.search(text)
        or _MONTH_DAY_RE.search(text)
        or _DAYTIME_RE.search(text)
    ):
        kinds.add("time")
    if _AMOUNT_RE.search(text):
        kinds.add("amount")
    raw = re.findall(r"[^\W_]+", text)
    in_place = False  # inside "at Miller Yard": no word of it is a person
    for position, token in enumerate(raw):
        before = raw[position - 1].casefold() if position else ""
        folded = _words(token)
        in_place = token[0].isupper() and (in_place or before in _PLACE_WORDS)
        if token[0].isupper() and position and folded and not in_place:
            word = folded[0]
            if word not in _WEEKDAYS and word not in _MONTHS and word not in _RECORD_NOUNS:
                kinds.add("person")
        if before in ("in", "at", "on", "to") and not token[0].isdigit() and folded:
            word = folded[0]
            if word not in _WEEKDAYS and word not in _MONTHS and token.casefold() not in (
                "noon",
                "midnight",
            ):
                kinds.add("place")
    return frozenset(kinds)


def _tagged_kinds(tags: Iterable[str]) -> frozenset[str]:
    return frozenset(
        str(tag).strip()[5:].strip().casefold()
        for tag in tags
        if str(tag).strip().casefold().startswith("kind:")
    )


def shows_kind(fact: Fact, kind: str) -> bool:
    """Whether *fact* holds a value of *kind*, by its ``kind:`` tag or its text."""
    if not kind:
        return True
    tagged = _tagged_kinds(fact.tags)
    if tagged:
        return kind in tagged
    return kind in _kinds_in_text(fact.text)


def _fact_words(fact: Fact) -> frozenset[str]:
    """The words a fact's text and tags hold."""
    words = set(_words(fact.text))
    for tag in fact.tags:
        if not str(tag).strip().casefold().startswith("kind:"):
            words.update(_words(str(tag)))
    return frozenset(words)


def _unexplained(
    question: QuestionWords,
    fact: Fact,
    fact_words: frozenset[str],
    wordings: Sequence[Wording],
) -> tuple[str, ...]:
    asked = frozenset(question.words)
    explained = set(fact_words)
    proved = shows_kind(fact, question.kind)
    for wording in wordings:
        if wording.kind == question.kind and wording.words <= asked and wording.means <= fact_words:
            explained.update(wording.words)
            # Text can show a time, a place, an amount or a name; it cannot show these.
            proved = proved or question.kind in ("reason", "way")
    if question.kind == "time" and proved:
        explained.update(_ASKS_A_DAY)
    missing = tuple(word for word in question.words if word not in explained)
    if missing:
        return missing
    if not proved:
        return (question.kind_word,)
    return ()


def unexplained_by(
    question: QuestionWords, fact: Fact, wordings: Sequence[Wording]
) -> tuple[str, ...]:
    """What *fact* leaves unexplained: words in question order, or the kind word alone."""
    return _unexplained(question, fact, _fact_words(fact), wordings)


def meaning_of(fact: Fact) -> frozenset[str]:
    """What a fact is about: its words, without the value, ids, names and generic words."""
    text = strip_record_names(fact.text)
    for pattern in (_AMOUNT_RE, _CLOCK_RE, _NUMERIC_DATE_RE, _MONTH_DAY_RE):
        text = pattern.sub(" ", text)
    kept: set[str] = set()
    for position, token in enumerate(re.findall(r"[^\W_]+(?:['\u2019][^\W_]+)?", text)):
        if any(char.isdigit() for char in token) or (position and token[0].isupper()):
            continue
        for word in _words(token):
            if word in _FRAME or word in _GENERIC or word in _WEEKDAYS or word in _MONTHS:
                continue
            if word in ("noon", "midnight"):
                continue
            kept.add(word)
    return frozenset(kept)


# --- Deciding -------------------------------------------------------------------


@dataclass(frozen=True)
class _Row:
    fact: Fact
    words: frozenset[str]
    missing: tuple[str, ...]
    shows_kind: bool
    odd_status: bool

    @property
    def explained(self) -> bool:
        return not self.missing


def _row(
    question: QuestionWords, fact: Fact, wordings: Sequence[Wording]
) -> _Row:
    fact_words = _fact_words(fact)
    missing = _unexplained(question, fact, fact_words, wordings)
    odd_status = bool((fact_words & _STATUS) - set(question.words))
    return _Row(fact, fact_words, missing, shows_kind(fact, question.kind), odd_status)


def _sides(tokens: Sequence[str]) -> list[str]:
    """Who stands first, "us" or "them", when both are named."""
    sides = ["us" if token in _US else "them" for token in tokens if token in _US | _THEM]
    return list(dict.fromkeys(sides))


def _in_order(question: QuestionWords, row: _Row) -> bool:
    """The names, the pronouns and from/to stand in the fact the way they were asked."""
    tokens = _words(row.fact.text)
    asked, said = _sides(question.tokens), _sides(tokens)
    if len(asked) == 2 and len(said) == 2 and asked != said:
        return False
    if question.kind == "place":
        ways = [
            {word for word in ("from", "to") if word in words}
            for words in (question.tokens, tokens)
        ]
        if len(ways[0]) == 1 and ways[1] and not ways[0] & ways[1]:
            return False
    if len(question.names) < 2:
        return True
    places = [tokens.index(name) for name in question.names if name in tokens]
    return places == sorted(places)


def _touches(question: QuestionWords, row: _Row) -> bool:
    """
    Whether a cancellation, a change or a denial is about what was asked: it
    explains the words, with or without a value, or it is about the whole record.
    """
    return set(row.missing) <= {question.kind_word} or not meaning_of(row.fact) - _STATUS


def _newest_first(rows: Iterable[_Row]) -> list[_Row]:
    return sorted(rows, key=lambda row: row.fact.created_at.timestamp(), reverse=True)


def _ids(rows: Iterable[_Row]) -> tuple[str, ...]:
    return tuple(row.fact.id for row in list(rows)[:MAX_CANDIDATES])


def decide(
    question: QuestionWords, facts: Sequence[Fact], wordings: Sequence[Wording]
) -> Decision:
    """Found, unclear or missing, for a question about the record *facts* belong to."""
    if not facts:
        return Decision(MISSING, "no_record", (), ())
    rows = [_row(question, fact, wordings) for fact in facts]
    if not set(question.words) - _ASKS_A_DAY:
        return Decision(UNCLEAR, "overview", _ids(_newest_first(rows)), ())

    fits = [
        row
        for row in rows
        if row.explained
        and not row.fact.in_doubt
        and not row.fact.several_records
        and not row.odd_status
        and _in_order(question, row)
    ]
    if len(fits) == 1:
        fit = fits[0]
        newer = [
            row
            for row in rows
            if row is not fit
            and row.odd_status
            and _touches(question, row)
            and row.fact.created_at.timestamp() > fit.fact.created_at.timestamp()
        ]
        if newer:
            return Decision(UNCLEAR, "status_changed", _ids([fit, *_newest_first(newer)]), ())
        return Decision(FOUND, "", (fit.fact.id,), ())
    if fits:
        return Decision(UNCLEAR, "several_fit", _ids(_newest_first(fits)), ())

    explained = [row for row in rows if row.explained]
    if explained:
        for reason, chosen in (
            ("status_changed", [row for row in explained if row.odd_status]),
            ("in_doubt", [row for row in explained if row.fact.in_doubt]),
            ("several_records", [row for row in explained if row.fact.several_records]),
            ("direction", explained),
        ):
            if chosen:
                return Decision(UNCLEAR, reason, _ids(_newest_first(chosen)), ())

    ranked = sorted(
        rows,
        key=lambda row: (
            len(row.missing),
            not row.shows_kind,
            -row.fact.created_at.timestamp(),
        ),
    )
    return Decision(UNCLEAR, "unexplained", _ids(ranked), _what_is_left(question, rows, ranked))


def _what_is_left(
    question: QuestionWords, rows: Sequence[_Row], ranked: Sequence[_Row]
) -> tuple[str, ...]:
    """The words no fact explains; else what the closest fact leaves."""
    nowhere = tuple(
        word
        for word in question.words
        if all(word in row.missing for row in rows)
    )
    return nowhere or ranked[0].missing
