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
# "invoice 1500 usd" is an amount, with the noun or without it, and so are
# "15 000 usd" and "1500 тис".
_CURRENCY = (
    r"(?:%|(?:tons?|lbs?|kg|dollars?|euros?|pounds?|usd|eur|uah|gbp|pln|zł|"
    r"грн|гривен\w*|гривн\w*|руб(?:л\w*)?|долар\w*|доллар\w*|євро|евро|"
    r"злот\w*|фунт\w*|кг|тис(?:яч\w*)?|тыс(?:яч\w*)?|млн|thousand|million)\b|"
    r"[$€£₴₽](?![0-9]))"
)
_AMOUNT = rf"(?:(?:[ .,][0-9]{{3}})*(?:[.,][0-9]{{1,2}})?\s*{_CURRENCY})"
# "orders 12 January", "orders 30 days late" and "visits 10:30" give a date, a
# span or a time. Four digits and more stay an id: "job 7718 hours".
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|june?|july?|"
    r"aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
    # "Is job 12 may be late" is no date.
    r"may(?=\s*(?:[?.,!]|[0-9]|$))|"
    r"січ(?:ня|ень)|лют(?:ого|ий)|берез(?:ня|ень)|квіт(?:ня|ень)|"
    r"трав(?:ня|ень)|черв(?:ня|ень)|лип(?:ня|ень)|серп(?:ня|ень)|"
    r"верес(?:ня|ень)|жовт(?:ня|ень)|листопада?|груд(?:ня|ень)|"
    r"январ[яь]|феврал[яь]|марта?|апрел[яь]|ма[яй]|июн[яь]|июл[яь]|августа?|"
    r"сентябр[яь]|октябр[яь]|ноябр[яь]|декабр[яь])"
)
_SPAN = (
    r"(?:hours?|hrs?|minutes?|mins?|days?|weeks?|months?|years?|miles?|km|feet|"
    r"ft|am|pm|pcs|pieces|годин\w*|хвилин\w*|дн(?:і|ів|я|ей)|день|"
    r"тиж(?:день|ні|нів|ня)|місяц\w*|рок(?:и|ів|у)|час(?:а|ов)|минут\w*|"
    r"недел\w*|месяц\w*|лет|год(?:а|у)?|штук\w*|шт|км)"
)
_COUNTED = (
    r"(?:[0-9]{1,3}(?:\s*(?:-|–|and|or|і|й|та|и|або|или)\s*[0-9]{1,3})*"
    rf"\s*(?:(?:of\s+)?{_MONTH}|{_SPAN})\b"
    r"|[0-9]{1,2}[:.][0-9]{2}\b"
    r"|[0-9]{1,2}[-/.][0-9]{1,2}[-/.][0-9]{2,4}\b)"
)
# "job #7718", "JOB-7718": marked as a number, whatever it looks like. A dash counts
# only when it is tight. Unmarked, "invoices 2025" is a year.
_NUMBER_MARK = (
    r"(?:-|\s*(?:no\.?|number|№|#)\s*|"
    rf"\s*(?!(?:19|20)\d\d\b|{_COUNTED}))"
)
_ID = rf"\d{{2,}}\b(?!{_AMOUNT})"
_MORE_IDS = rf"(?:\s*(?:,|and|or|&|і|й|та|и|або|или)\s*(?:#|(?!{_COUNTED})){_ID})*"
_NAMED_RE = re.compile(rf"\b{_NOUN}{_NUMBER_MARK}({_ID}{_MORE_IDS})", re.IGNORECASE)
# A bare number of four digits or more: not a year, an amount, a measure, or part
# of a longer number.
_BARE_RE = re.compile(
    rf"(?<![\w$€£₴₽.,:/-])#?(?!(?:19|20)\d\d\b)(\d{{4,}})\b(?![.,]\d|[-/:]\d|\s*{_MEASURE}|{_AMOUNT})",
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


_NOUN_RE = re.compile(rf"\b{_NOUN}\b", re.IGNORECASE)


_MONEY_RE = re.compile(rf"[$€£₴₽]\s?\d[\d.,]*|(?<!\d)\d+{_AMOUNT}", re.IGNORECASE)
_TAG_NOUNS = (
    "job", "order", "invoice", "ticket", "trailer", "truck", "unit", "load", "visit",
    "shipment", "vehicle", "wo", "po", "inv", "tkt",
)


def strip_record_names(text: str, *, lone_nouns: bool = True) -> str:
    """
    *text* without the records it names: "job 7718" and a bare 7718.

    A noun with no number goes too, unless *lone_nouns* is False: in "when do we
    load the paint" it is a word of its own. A lone "job" always goes.
    """
    text = _NAMED_RE.sub(" ", text)
    text = _BARE_RE.sub(" ", text)
    if lone_nouns:
        return _NOUN_RE.sub(" ", text)
    return re.sub(r"\bjobs?\b", " ", text, flags=re.IGNORECASE)


def names_record(text: str, tags: Collection[str], ids: Collection[str]) -> bool:
    """:func:`names_any`, without reading an amount ("$7718") as the record."""
    return names_any(_MONEY_RE.sub(" ", text), tags, ids)


def record_tags(record_id: str) -> list[str]:
    """The tags a record is commonly filed under: "7718", "#7718", "job-7718"."""
    forms = [f"{noun}{mark}{record_id}" for noun in _TAG_NOUNS for mark in ("-", " ", ":", "_", "")]
    return [record_id, f"#{record_id}", *forms]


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
