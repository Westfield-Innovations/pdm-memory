# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
Data Ingester — Task 3.1

Convert any legacy data source (list[dict], CSV, raw messages) into
PDM SignatureRecords.

Usage (via Memory):
    mem.ingest(
        data_source=[
            {"text": "User dislikes long responses", "importance": 70},
            {"message": "Prefers Python over JS"},
        ],
        mapping={"text": "compressed_fact", "importance": "p_magnitude"},
    )

Usage (standalone):
    from pdm_memory.ingest.ingester import DataIngester
    ingester = DataIngester(storage=driver, user="alice")
    count = ingester.ingest_rows(rows)
"""

from __future__ import annotations

import csv
import json
import logging
import math
import os
from collections.abc import Callable
from datetime import date, datetime, time, timezone
from io import StringIO
from typing import Any

from pdm_memory.core.math import (
    MEMORY_SHAPE_KEY,
    SHAPE_HALF_LIVES,
    SHAPE_TAGS,
    calculate_effective_spike,
    infer_domain,
    persistence_for_shape,
    resolve_memory_shape,
)
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.core.text_limit import require_text_fits
from pdm_memory.filters import FilterRefused
from pdm_memory.ingest.auto_signature import AutoSignatureGenerator, SignatureModelError
from pdm_memory.storage.base import BaseStorage
from pdm_memory.storage.schema import hash_fact_text

logger = logging.getLogger(__name__)


# The names ``Memory.save`` uses, understood with and without an explicit mapping.
_SAVE_NAMES: dict[str, str] = {
    "deadline": "t_deadline",
    "event_at": "t_event_at",
    "memory_shape": "shape",
}

_KNOWN_FIELDS = frozenset({
    "compressed_fact", "p_magnitude", "t_persistence", "phase_privilege", "intent_tags",
    "drawer_domain", "source", "question_regime", "t_deadline", "t_event_at", "metadata",
    "shape", "idempotency_key",
})

# Auto-detect common field name aliases
_FIELD_ALIASES: dict[str, str] = {
    **_SAVE_NAMES,
    # compressed_fact aliases
    "text": "compressed_fact",
    "content": "compressed_fact",
    "message": "compressed_fact",
    "body": "compressed_fact",
    "fact": "compressed_fact",
    "memory": "compressed_fact",
    "summary": "compressed_fact",
    # p_magnitude aliases
    "importance": "p_magnitude",
    "priority": "p_magnitude",
    "pressure": "p_magnitude",
    "score": "p_magnitude",
    "weight": "p_magnitude",
    # intent_tags aliases
    "tags": "intent_tags",
    "labels": "intent_tags",
    "categories": "intent_tags",
    "keywords": "intent_tags",
    # drawer aliases
    "category": "drawer_domain",
    "drawer": "drawer_domain",
    "topic": "drawer_domain",
    "domain": "drawer_domain",
    # source aliases
    "origin": "source",
    "channel": "source",
    # regime aliases
    "context": "question_regime",
    "regime": "question_regime",
}


class DataIngester:
    """
    Converts structured rows into SignatureRecords and saves them.

    Args:
        storage:    The active BaseStorage backend.
        user:       User identifier.
        mapping:    Optional explicit field mapping (source_key → pdm_field).
                    If None, auto-detect via _FIELD_ALIASES.
        llm_client: Optional LLM client for auto-signature generation.
                    If provided, missing fields are filled via the LLM.
        llm_model:  Model for ``llm_client``. Default: a small one per provider.
        check:      Optional ``text -> marks`` gate run before each save; it raises
                    FilterRefused for a row that must not be stored (counted as
                    ``blocked``), and its marks land in ``metadata["filters"]``.
        dedupe:     Skip a row whose text is already stored.
    """

    def __init__(
        self,
        storage: BaseStorage,
        user: str = "default",
        mapping: dict[str, str] | None = None,
        llm_client: Any | None = None,
        check: Callable[[str], dict[str, Any]] | None = None,
        llm_model: str | None = None,
        dedupe: bool = True,
    ) -> None:
        self._storage = storage
        self._user = user
        self._mapping = mapping
        self._llm_client = llm_client
        self._llm_model = llm_model
        self._check = check
        self._dedupe = dedupe
        self._ignored: set[str] = set()  # columns already warned about

    def ingest_rows(self, rows: list[dict[str, Any]]) -> dict[str, int]:
        """
        Ingest a list of dicts.  Returns {'saved': N, 'skipped': N, 'errors': N},
        plus 'blocked' when a check is set.
        """
        counts = {"saved": 0, "skipped": 0, "errors": 0}
        if self._check is not None:
            counts["blocked"] = 0

        for i, row in enumerate(rows):
            try:
                sig = self._row_to_signature(row)
                if sig is None or self._is_stored(sig):
                    counts["skipped"] += 1
                    continue
                if self._check is not None:
                    marks = self._check(sig.compressed_fact)
                    if marks:
                        sig.metadata = {**sig.metadata, "filters": marks}
                self._storage.save(sig)
                counts["saved"] += 1
            except FilterRefused:
                counts["blocked"] += 1
            except SignatureModelError:
                raise  # every other row would fail the same way
            except Exception as e:
                logger.warning("[PDM-Ingest] Row %d failed: %s", i, e)
                counts["errors"] += 1

        return counts

    def ingest_csv(self, csv_path_or_content: str) -> dict[str, int]:
        """
        Ingest from a CSV file path or raw CSV string (see :func:`read_csv_rows`).
        """
        return self.ingest_rows(read_csv_rows(csv_path_or_content))

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _is_stored(self, sig: SignatureRecord) -> bool:
        """Same checks as ``Memory.save``; rows of this run saved earlier count too."""
        if sig.idempotency_key and self._storage.find_by_idempotency_key(
            sig.idempotency_key, user=self._user
        ):
            return True
        return self._dedupe and self._storage.find_by_hash(
            hash_fact_text(sig.compressed_fact), user=self._user
        ) is not None

    def _row_to_signature(self, row: dict[str, Any]) -> SignatureRecord | None:
        """Map one row to a SignatureRecord using auto-detect or explicit mapping."""
        # Build effective mapping
        field_map = self._build_field_map(row)

        # Extract compressed_fact (required)
        text = field_map.get("compressed_fact", "")
        if not text:
            # Try LLM fallback
            if self._llm_client:
                raw_data = " | ".join(f"{k}: {v}" for k, v in row.items())
                text = self._generate_fact_via_llm(raw_data)
            if not text:
                logger.debug("[PDM-Ingest] Skipping row with no text: %s", row)
                return None

        text = require_text_fits(str(text))
        if not text:
            return None

        # Extract other fields with defaults
        p_mag = _safe_float(field_map.get("p_magnitude"), default=50.0, min_v=0, max_v=100)
        t_pers = _safe_float(field_map.get("t_persistence"), default=30.0, min_v=1, max_v=365)
        phase = _safe_float(field_map.get("phase_privilege"), default=1.0)
        tags = _parse_tags(field_map.get("intent_tags"))
        drawer = str(field_map.get("drawer_domain") or "general").strip()
        source = str(field_map.get("source") or "csv").strip()
        regime = str(field_map.get("question_regime") or "neutral").strip()

        # Auto-generate tags via LLM if none found
        if not tags and self._llm_client:
            tags = self._generate_tags_via_llm(text)

        # Auto-generate tags (minimum 3 recommended)
        if not tags:
            tags = self._auto_tags_from_text(text)

        metadata = _parse_metadata(field_map.get("metadata"))
        shape = str(field_map.get("shape") or "").strip()
        if shape:
            if shape not in SHAPE_HALF_LIVES:
                raise ValueError(f"unknown memory shape {shape!r}")
            metadata[MEMORY_SHAPE_KEY] = shape
        t_pers = persistence_for_shape(t_pers, resolve_memory_shape(metadata, tags))
        deadline = _parse_when(field_map.get("t_deadline"))
        # As save() does: the deadline is the event date unless another is given.
        event_at = _parse_when(field_map.get("t_event_at")) or deadline

        domain = infer_domain(tags)
        eff_spike = calculate_effective_spike(p_mag, t_pers, phase)

        return SignatureRecord(
            user=self._user,
            compressed_fact=text,
            source=source,
            p_magnitude=p_mag,
            t_persistence=t_pers,
            phase_privilege=phase,
            effective_spike=eff_spike,
            intent_tags=tags,
            question_regime=regime,
            domain=domain,
            drawer_domain=drawer,
            t_deadline=deadline,
            t_event_at=event_at,
            metadata=metadata,
            idempotency_key=str(field_map.get("idempotency_key") or "").strip() or None,
        )

    def _build_field_map(self, row: dict[str, Any]) -> dict[str, Any]:
        """Apply explicit or auto mapping to a row."""
        result: dict[str, Any] = {}

        if self._mapping:
            # Explicit mapping
            for src_key, pdm_key in self._mapping.items():
                if src_key in row:
                    result[_FIELD_ALIASES.get(pdm_key, pdm_key)] = row[src_key]
            # Also pass through keys that directly match PDM fields
            for k, v in row.items():
                if k not in self._mapping:
                    result.setdefault(_SAVE_NAMES.get(k, k), v)
        else:
            # Auto-detect
            for k, v in row.items():
                canonical = _FIELD_ALIASES.get(k.lower(), k.lower())
                result[canonical] = v

        ignored = {str(k) for k in result if k not in _KNOWN_FIELDS} - self._ignored
        if ignored:
            self._ignored |= ignored
            logger.warning(
                "[PDM-Ingest] Columns not imported, no memory field matches: %s",
                ", ".join(sorted(ignored)),
            )
        return result

    def _generate_fact_via_llm(self, raw: str) -> str:
        """Ask the LLM to compress raw data into a ≤500 char fact."""
        gen = AutoSignatureGenerator(self._llm_client, model=self._llm_model)
        result = gen.generate(raw)
        return result.compressed_fact if result else ""

    def _generate_tags_via_llm(self, text: str) -> list[str]:
        """Ask the LLM to generate 3+ tags for a text."""
        gen = AutoSignatureGenerator(self._llm_client, model=self._llm_model)
        result = gen.generate(text)
        return result.intent_tags if result else []

    @staticmethod
    def _auto_tags_from_text(text: str) -> list[str]:
        """Extract simple keyword tags from text without an LLM."""
        import re
        words = re.findall(r"\b[a-zA-Z]{4,}\b", text.lower())
        stopwords = {
            "this", "that", "with", "from", "have", "been", "will",
            "which", "when", "they", "their", "there", "about",
            *SHAPE_TAGS,  # as a tag, such a word would set how long the row lasts
        }
        seen = set()
        tags = []
        for w in words:
            if w not in stopwords and w not in seen:
                seen.add(w)
                tags.append(w)
            if len(tags) >= 5:
                break
        return tags[:5]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def read_csv_rows(source: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Rows of a CSV file, or of CSV text: a string with a line break, or a blank one.

    Any other string is a path, and one that cannot be read raises ``OSError``.
    The byte-order mark Excel writes is dropped.
    """
    if isinstance(source, str) and ("\n" in source or "\r" in source or not source.strip()):
        content = source.removeprefix("\ufeff")
    else:
        with open(source, newline="", encoding="utf-8-sig") as f:
            content = f.read()
    return list(csv.DictReader(StringIO(content, newline="")))


def _safe_float(val: Any, default: float = 0.0, min_v: float | None = None, max_v: float | None = None) -> float:
    try:
        v = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v):
        raise ValueError(f"{val!r} is not a finite number")
    if min_v is not None:
        v = max(min_v, v)
    if max_v is not None:
        v = min(max_v, v)
    return v


def _parse_when(val: Any) -> datetime | None:
    """A date cell; without a zone it is UTC. One that cannot be read fails the row."""
    if val is None or (isinstance(val, str) and not val.strip()):
        return None
    if isinstance(val, datetime):
        when = val
    elif isinstance(val, date):
        when = datetime.combine(val, time())
    else:
        text = str(val).strip()
        when = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1] in "Zz" else text)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _parse_metadata(val: Any) -> dict[str, Any]:
    """A mapping, or a cell holding a JSON object."""
    if val is None or (isinstance(val, str) and not val.strip()):
        return {}
    parsed = json.loads(val) if isinstance(val, str) else val
    if not isinstance(parsed, dict):
        raise ValueError("metadata is not a JSON object")
    return dict(parsed)


def _parse_tags(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, list):
        return [str(t).strip() for t in val if t]
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [str(t).strip() for t in parsed if t]
        except (json.JSONDecodeError, ValueError):
            pass
        # Comma or space separated
        return [t.strip() for t in val.replace(",", " ").split() if t.strip()]
    return []
