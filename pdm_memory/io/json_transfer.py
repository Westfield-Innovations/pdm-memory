# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""JSON export/import for PDM signatures — backup and cross-backend migration."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Sequence
from typing import Any

from pdm_memory.core.signature import SignatureRecord
from pdm_memory.core.text_limit import MAX_TEXT_LENGTH
from pdm_memory.storage.base import BaseStorage
from pdm_memory.storage.schema import hash_fact_text

_EXPORT_VERSION = "1"
_AGE_START = b"age-encryption.org/"


def _dt_to_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _iso_to_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def record_to_dict(rec: SignatureRecord) -> dict[str, Any]:
    """Serialize a SignatureRecord to a JSON-safe dict."""
    return {
        "id": rec.id,
        "user": rec.user,
        "compressed_fact": rec.compressed_fact,
        "source": rec.source,
        "p_magnitude": rec.p_magnitude,
        "t_persistence": rec.t_persistence,
        "phase_privilege": rec.phase_privilege,
        "effective_spike": rec.effective_spike,
        "intent_tags": list(rec.intent_tags or []),
        "question_regime": rec.question_regime,
        "domain": rec.domain,
        "drawer_domain": rec.drawer_domain,
        "retrieval_count": rec.retrieval_count,
        "last_retrieved": _dt_to_iso(rec.last_retrieved),
        "created_at": _dt_to_iso(rec.created_at),
        "validation_prediction_total": rec.validation_prediction_total,
        "validation_prediction_correct": rec.validation_prediction_correct,
        "decay_rate": rec.decay_rate,
        "t_deadline": _dt_to_iso(rec.t_deadline),
        "t_event_at": _dt_to_iso(rec.t_event_at),
        "urgency_rate": rec.urgency_rate,
        "metadata": dict(rec.metadata or {}),
        "validation_status": rec.validation_status,
        "direction": rec.direction,
        "outcome_source": rec.outcome_source,
        "due": _dt_to_iso(rec.due),
        "watch_window": rec.watch_window,
        "outcome": rec.outcome,
        "verdict": rec.verdict,
        "event_time": _dt_to_iso(rec.event_time),
        "report_time": _dt_to_iso(rec.report_time),
    }


def dict_to_record(data: dict[str, Any], *, user: str) -> SignatureRecord:
    """Deserialize a JSON dict into SignatureRecord."""
    text = str(data.get("compressed_fact") or data.get("text") or "").strip()
    tags = data.get("intent_tags") or data.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]

    return SignatureRecord(
        id=str(data.get("id") or ""),
        user=user,
        compressed_fact=text,
        source=str(data.get("source") or "import"),
        p_magnitude=float(data.get("p_magnitude", 50.0)),
        t_persistence=float(data.get("t_persistence", 30.0)),
        phase_privilege=float(data.get("phase_privilege", 1.0)),
        effective_spike=data.get("effective_spike"),
        intent_tags=list(tags),
        question_regime=str(data.get("question_regime") or "neutral"),
        domain=str(data.get("domain") or "insight"),
        drawer_domain=str(data.get("drawer_domain") or data.get("drawer") or "general"),
        retrieval_count=int(data.get("retrieval_count") or 0),
        last_retrieved=_iso_to_dt(data.get("last_retrieved")),
        created_at=_iso_to_dt(data.get("created_at")),
        validation_prediction_total=int(data.get("validation_prediction_total") or 0),
        validation_prediction_correct=int(data.get("validation_prediction_correct") or 0),
        decay_rate=float(data.get("decay_rate", 0.9)),
        t_deadline=_iso_to_dt(data.get("t_deadline")),
        t_event_at=_iso_to_dt(data.get("t_event_at")),
        urgency_rate=float(data.get("urgency_rate", 2.0)),
        metadata=dict(data.get("metadata") or {}),
        validation_status=str(data.get("validation_status") or "UNVALIDATED"),
        direction=str(data.get("direction") or ""),
        outcome_source=str(data.get("outcome_source") or ""),
        due=_iso_to_dt(data.get("due")),
        watch_window=data.get("watch_window"),
        outcome=str(data.get("outcome") or ""),
        verdict=str(data.get("verdict") or ""),
        event_time=_iso_to_dt(data.get("event_time")),
        report_time=_iso_to_dt(data.get("report_time")),
    )


def export_signatures_json(
    storage: BaseStorage,
    path: str | Path,
    *,
    user: str = "default",
    limit: int = 100_000,
) -> int:
    """
    Export all signatures for ``user`` to a JSON file.

    Returns:
        Number of signatures written.
    """
    records = storage.list(user=user, limit=limit)
    payload = {
        "version": _EXPORT_VERSION,
        "exported_at": datetime.now(tz=timezone.utc).isoformat(),
        "user": user,
        "count": len(records),
        "signatures": [record_to_dict(r) for r in records],
    }
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return len(records)


_FORMAT_KEYS = ("signatures", "records", "memories")


def _detect_items(raw: Any) -> tuple[str, list[Any]]:
    """Name the file's format and return its record list, or raise ValueError."""
    if not isinstance(raw, dict):
        raise ValueError(
            f"import file must be a JSON object with one of {list(_FORMAT_KEYS)}; "
            f"found {type(raw).__name__}"
        )
    key = next((k for k in _FORMAT_KEYS if k in raw), None)
    if key is None:
        raise ValueError(
            f"import file has none of the expected keys {list(_FORMAT_KEYS)}; "
            f"found keys {sorted(raw)}"
        )
    items = raw[key]
    if not isinstance(items, list):
        raise ValueError(f"'{key}' must be a list; found {type(items).__name__}")
    if "count" in raw:
        count = raw["count"]
        if isinstance(count, bool) or not isinstance(count, int) or count != len(items):
            raise ValueError(
                f"'count' is {count!r} but '{key}' holds {len(items)} records"
            )
    return key, items


WEBSITE_NOT_CARRIED = (
    "p_magnitude",
    "t_persistence",
    "intent_tags",
    "validation_prediction_total",
    "validation_prediction_correct",
    "verdict",
)

_WEBSITE_FIELDS = {
    "id": "id",
    "drawer": "drawer_domain",
    "source": "source",
    "event_time": "event_time",
    "recorded_at": "created_at",
}
_WEBSITE_METADATA = (
    "collection_id",
    "collection",
    "source_reference",
    "connection_id",
    "rests_on",
    "supersedes",
    "revision",
)


def _has_text(item: Any) -> bool:
    return isinstance(item, dict) and bool(str(item.get("text") or "").strip())


def _revision_key(entry: dict[str, Any]) -> int:
    revision = entry.get("revision")
    return revision if isinstance(revision, int) and not isinstance(revision, bool) else 0


def _website_items(items: list[Any]) -> tuple[list[dict[str, Any]], list[int], int, int]:
    """Convert website records to SDK-shaped dicts, folding earlier revisions.

    Returns ``(sdk_items, positions, skipped, errors)``, where ``positions`` holds each
    item's place in *items*. Current records become SDK items;
    superseded ones are skipped after being added to their current record's
    ``metadata["history"]``; anything unusable counts as an error.
    """
    by_id: dict[str, Any] = {
        str(i["id"]): i for i in items if isinstance(i, dict) and i.get("id")
    }
    converted: dict[int, dict[str, Any]] = {}
    for index, item in enumerate(items):
        if not (_has_text(item) and item.get("status") == "current"):
            continue
        out: dict[str, Any] = {"compressed_fact": str(item["text"]).strip()}
        for src, dst in _WEBSITE_FIELDS.items():
            if item.get(src) is not None:
                out[dst] = item[src]
        out["metadata"] = {k: item[k] for k in _WEBSITE_METADATA if item.get(k) is not None}
        converted[index] = out
    current_index = {
        str(items[i]["id"]): i for i in converted if items[i].get("id")
    }

    skipped = 0
    errors = 0
    for item in items:
        if isinstance(item, dict) and item.get("status") == "current":
            if not _has_text(item):
                errors += 1
            continue
        if not (_has_text(item) and item.get("status") == "superseded"):
            errors += 1
            continue
        seen = {str(item.get("id") or "")}
        target = item.get("superseded_by")
        owner: int | None = None
        while target is not None and str(target) not in seen:
            seen.add(str(target))
            if str(target) in current_index:
                owner = current_index[str(target)]
                break
            step = by_id.get(str(target))
            if not (_has_text(step) and step.get("status") == "superseded"):
                break
            target = step.get("superseded_by")
        if owner is None:
            errors += 1
            continue
        converted[owner]["metadata"].setdefault("history", []).append(
            {
                "id": item.get("id"),
                "text": str(item["text"]).strip(),
                "revision": item.get("revision"),
                "recorded_at": item.get("recorded_at"),
            }
        )
        skipped += 1

    for out in converted.values():
        history = out["metadata"].get("history")
        if history:
            history.sort(key=_revision_key)
    positions = sorted(converted)
    return [converted[place] for place in positions], positions, skipped, errors


def import_signatures_json(
    storage: BaseStorage,
    path: str | Path,
    *,
    user: str = "default",
    skip_duplicates: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Import signatures from a JSON export file.

    When ``skip_duplicates`` is True, skips rows whose id or fact hash already exist.
    When ``dry_run`` is True nothing is written; the counts are what a real run gives.
    """
    content = Path(path).read_bytes()  # once: a pipe cannot be opened again
    if content.startswith(_AGE_START):
        raise ValueError(
            "This is an encrypted backup, not a JSON export. "
            "Restore it with: pdm-cli restore <file>"
        )
    raw = json.loads(content.decode("utf-8"))
    fmt, raw_items = _detect_items(raw)
    items: list[Any] = raw_items
    saved = 0
    skipped = 0
    errors = 0
    too_long: list[int] = []
    id_taken: list[int] = []
    positions: Sequence[int] = range(len(raw_items))
    if fmt == "memories":
        items, positions, skipped, errors = _website_items(raw_items)

    pending_ids: set[str] = set()
    pending_hashes: set[str] = set()

    id_in_use = getattr(storage, "id_in_use", None)
    txn = getattr(storage, "transaction", None)
    if dry_run:
        from contextlib import nullcontext

        ctx = nullcontext()
    elif callable(txn):
        ctx = txn()
    else:
        from contextlib import nullcontext

        ctx = nullcontext()

    with ctx:
        for position, item in zip(positions, items):
            if not isinstance(item, dict):
                errors += 1
                continue
            try:
                rec = dict_to_record(item, user=user)
                if not rec.compressed_fact:
                    errors += 1
                    continue
                is_hash_only = rec.compressed_fact.startswith("[HASH:") and (
                    rec.compressed_fact.endswith("]")
                )
                if not is_hash_only and len(rec.compressed_fact.strip()) > MAX_TEXT_LENGTH:
                    errors += 1
                    too_long.append(position)
                    continue
                if not rec.id:
                    import uuid

                    rec.id = str(uuid.uuid4())

                active = rec.id in pending_ids or storage.get(rec.id, user=user) is not None
                if not active and id_in_use is not None and id_in_use(rec.id):
                    # Held by a forgotten memory or another user: the save would fail.
                    # Ids are unique in the whole store, so the row is refused, never
                    # moved or overwritten; only its position is reported.
                    errors += 1
                    id_taken.append(position)
                    continue

                if skip_duplicates:
                    if active:
                        skipped += 1
                        continue
                    fact = rec.compressed_fact
                    if fact.startswith("[HASH:") and fact.endswith("]"):
                        text_hash = fact[6:-1]
                    else:
                        text_hash = hash_fact_text(fact.strip())
                    if (
                        text_hash in pending_hashes
                        or storage.find_by_hash(text_hash, user=user) is not None
                    ):
                        skipped += 1
                        continue
                    if dry_run:
                        pending_ids.add(rec.id)
                        pending_hashes.add(text_hash)

                if not dry_run:
                    storage.save(rec)
                saved += 1
            except Exception:
                errors += 1

    if saved + skipped + errors != len(raw_items):
        raise ValueError(
            f"import accounted for {saved + skipped + errors} of {len(raw_items)} records"
        )
    result: dict[str, Any] = {
        "saved": saved,
        "skipped": skipped,
        "errors": errors,
        "format": fmt,
    }
    if too_long:
        result["too_long"] = too_long
    if id_taken:
        result["id_taken"] = id_taken
        result["reason"] = (
            f"{len(id_taken)} rows kept out: their ids are already held in this store, "
            "by another user's memory or a forgotten one. Ids are unique in a store, "
            "so nothing was overwritten or moved. Import into a store of its own, "
            "or save the texts again to get new ids."
        )
    if fmt == "memories":
        result["not_carried"] = list(WEBSITE_NOT_CARRIED)
    return result
