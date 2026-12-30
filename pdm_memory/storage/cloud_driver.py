# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
Cloud Storage Driver

Implements BaseStorage by making HTTP requests to the AZUS Companion API
instead of reading/writing a local file.

Requires: httpx (listed as a main dependency in pyproject.toml).

Fail-fast: transport / auth / 5xx / unexpected 4xx raise CloudStorageError.
Only HTTP 404 on get() is soft (returns None) so sync can distinguish
"missing" from "API is down" (which must NOT trigger duplicate saves).
"""

from __future__ import annotations

import builtins
import json
import logging
import threading
from dataclasses import replace
from datetime import datetime, timezone
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Any
from urllib.parse import quote, urlencode

from pdm_memory.auth.jwt_handler import JWTAuth
from pdm_memory.core.math import MEMORY_SHAPE_KEY
from pdm_memory.core.signature import DrawerInfo, SignatureRecord
from pdm_memory.core.wording import WordingRefused
from pdm_memory.storage.base import (
    BaseStorage,
    SaveBatchResult,
    StoredWording,
    UpdateBatchResult,
    best_by_text,
)
from pdm_memory.storage.errors import (
    CloudConflictError,
    CloudNotFoundError,
    CloudStorageError,
)
from pdm_memory.storage.schema import carried_of, tag_words

logger = logging.getLogger(__name__)

# Default AZUS Companion API base URL
DEFAULT_CLOUD_URL = "https://api.azus.ai"

# Match companion_api.pdm.signature_mutations.MAX_BATCH_SIZE
_API_BATCH_MAX = 100
# Must match companion_api.pdm.apis.pdm_views._RETRIEVE_MAX_PAGE_SIZE
_API_PAGE_MAX = 200
# Most values of one filter a request carries; the SQL stores read as many.
_FILTER_VALUES_MAX = 32
# The server refuses a longer word, and web servers a request line over about 4 KB.
_FILTER_WORD_MAX = 128
_FILTER_BYTES_MAX = 3_000
_API_DECAY_RATE_MIN = 0.01
_API_DECAY_RATE_MAX = 0.5
_API_URGENCY_MIN = 1.0
_API_URGENCY_MAX = 10.0
_API_P_MAGNITUDE_MIN = 50.0
_API_P_MAGNITUDE_MAX = 100.0
_API_INTENT_TAGS_MIN = 3

# The server builds the signature while the request waits (6-14 s observed), so
# the default request timeout would give up on work the server then finishes.
_EXTRACT_TIMEOUT = 60.0
# companion Signature.SOURCE_CHOICES
_API_SOURCES = frozenset(
    {
        "azus_chat",
        "companion_app",
        "junior_clipboard",
        "slack",
        "manual",
        "docvault",
        "operator_accumulation",
        "autonomous_web",
        "resonance_mesh",
        "contrary_evidence",
    }
)
_API_DEFAULT_SOURCE = "manual"
# companion_api.pdm.signature_mutations.PATCHABLE_FIELDS — only these may appear
# in PATCH / batch-update. Client-derived fields not on the allowlist (e.g.
# effective_spike) are stripped; the API recomputes them server-side.
_API_PATCHABLE_FIELDS = frozenset(
    {
        "compressed_fact",
        "p_magnitude",
        "t_persistence",
        "intent_tags",
        "question_regime",
        "source",
        "phase_privilege",
        "retrieval_count",
        "last_retrieved",
        "t_deadline",
        "t_event_at",
        "urgency_rate",
        "decay_rate",
        "is_deleted",
        "is_complete",
        "validation_prediction_total",
        "validation_prediction_correct",
        "metadata",
    }
)
_API_PATCH_DATETIME_FIELDS = frozenset(
    {"last_retrieved", "created_at", "t_deadline", "t_event_at"}
)


def _sanitise_patch_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Keep only Companion PATCH-allowlisted keys; ISO-serialise datetimes.

    Dropping client-derived fields (e.g. ``effective_spike``) is intentional:
    the API recomputes spike when ``p_magnitude`` / ``t_persistence`` /
    ``phase_privilege`` change. V-counters are patchable and are kept.
    """
    body = dict(fields)
    body.pop("user", None)
    body.pop("id", None)
    dropped = [k for k in body if k not in _API_PATCHABLE_FIELDS]
    if dropped:
        logger.debug(
            "[PDM-Cloud] stripping non-PATCH fields from update: %s",
            sorted(dropped),
        )
        for k in dropped:
            body.pop(k, None)
    for key in _API_PATCH_DATETIME_FIELDS:
        if key in body and isinstance(body[key], datetime):
            body[key] = body[key].isoformat()
    return body


_WORDINGS_PATH = "/api/v1/pdm/wordings"


class CloudDriver(BaseStorage):
    """
    HTTP-backed PDM storage driver targeting the AZUS Companion API.

    All network calls use httpx (sync).  Timeout is configurable.
    On 401 responses, automatically attempts token refresh if JWTAuth
    was constructed with a refresh_token.

    Args:
        auth:     JWTAuth instance carrying the user's access token.
        base_url: Base URL of the AZUS Companion API.
        timeout:  Request timeout in seconds.
        user:     Username to scope all requests (overrides token claim).
    """

    def __init__(
        self,
        auth: JWTAuth,
        base_url: str = DEFAULT_CLOUD_URL,
        timeout: float = 15.0,
        user: str = "default",
    ) -> None:
        try:
            import httpx  # noqa: F401 — guard for optional dep
        except ImportError as exc:
            raise ImportError(
                "httpx is required for cloud mode. Install it: pip install httpx"
            ) from exc
        self._auth = auth
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._user = user
        # Whether the server lists ``filters_applied`` (None until a list answered),
        # and the filters it was asked for and left out.
        self._server_filters: bool | None = None
        self._refused: frozenset[str] = frozenset()
        self._local = threading.local()

    # ------------------------------------------------------------------
    # BaseStorage
    # ------------------------------------------------------------------

    #: The server writes support links at ingest (``rests_on``); Memory passes them here.
    support_at_ingest = True
    @property
    def filters_locally(self) -> bool:
        """Whether tags, weight and text are matched here and not by the server.

        True until a response lists ``filters_applied`` and has not left out a
        filter that was asked; an older server never lists them.
        """
        return not (self._server_filters and not self._refused)

    @property
    def filters_known(self) -> bool:
        """Whether a response has told this driver what the server filters."""
        return self._server_filters is not None

    def _learn_filters(self, data: dict, asked: set[str]) -> None:
        """Note from a list response whether the server filters, and what it left out."""
        applied = data.get("filters_applied")
        self._server_filters = isinstance(applied, builtins.list)
        if self._server_filters:
            names = {str(name) for name in applied}
            self._refused = frozenset((self._refused | asked) - names)

    @contextmanager
    def fact_lock(self, user: str, fact_hashes: Sequence[str]) -> Generator[None]:
        """
        Ask the server to check and save in one step inside the block.

        ``save`` then sends ``dedupe``; an older server ignores it and saves as
        before. A batch does not: only single saves are guarded.
        """
        self._local.dedupe = True
        try:
            yield
        finally:
            self._local.dedupe = False

    def save(self, sig: SignatureRecord, *, rests_on: builtins.list[str] | None = None) -> str:
        """POST /api/v1/pdm/ingest — create a new signature in the cloud."""
        payload = self._record_to_payload(sig)
        if rests_on:
            payload["rests_on"] = list(rests_on)
        if getattr(self._local, "dedupe", False):
            payload["dedupe"] = True
        resp = self._post("/api/v1/pdm/ingest", payload)
        data = resp.json()
        cloud_id = data.get("id") or data.get("signature_id") or sig.id
        logger.debug("[PDM-Cloud] Saved signature %s", cloud_id)
        return str(cloud_id)

    def save_batch(
        self, sigs: builtins.list[SignatureRecord]
    ) -> builtins.list[SaveBatchResult]:
        """
        Bulk create via POST /api/v1/pdm/ingest/batch.

        Semantics mirror SQLite/Postgres:
        - empty input → []
        - per-index SaveBatchResult with id or error (partial success)
        - client pre-validation errors without HTTP
        - bulk route errors (including 404) propagate as CloudStorageError 
        """
        if not sigs:
            return []

        results: list[SaveBatchResult] = [
            SaveBatchResult(index=i, id=None) for i in range(len(sigs))
        ]
        # Build payloads first so invalid rows never hit the network, and
        # keep valid ones in request order for index alignment.
        pending: list[tuple[int, dict]] = []
        for index, sig in enumerate(sigs):
            try:
                pending.append((index, self._record_to_payload(sig)))
            except Exception as exc:
                results[index] = SaveBatchResult(
                    index=index, id=None, error=str(exc)
                )

        if not pending:
            return results

        for start in range(0, len(pending), _API_BATCH_MAX):
            chunk = pending[start : start + _API_BATCH_MAX]
            items = [payload for _, payload in chunk]
            resp = self._post(
                "/api/v1/pdm/ingest/batch",
                {"items": items},
            )
            data = resp.json() if resp.content else {}
            api_results = data.get("results") if isinstance(data, dict) else None
            if not isinstance(api_results, list):
                raise CloudStorageError(
                    "Batch ingest response missing 'results' list",
                    path="/api/v1/pdm/ingest/batch",
                    status_code=getattr(resp, "status_code", None),
                )
            for entry in api_results:
                if not isinstance(entry, dict):
                    continue
                local_i = entry.get("index")
                if not isinstance(local_i, int) or not (
                    0 <= local_i < len(chunk)
                ):
                    continue
                orig_index = chunk[local_i][0]
                err = entry.get("error")
                cid = entry.get("id")
                if err:
                    results[orig_index] = SaveBatchResult(
                        index=orig_index, id=None, error=str(err)
                    )
                elif cid:
                    results[orig_index] = SaveBatchResult(
                        index=orig_index, id=str(cid)
                    )
                else:
                    results[orig_index] = SaveBatchResult(
                        index=orig_index,
                        id=None,
                        error="Batch ingest returned no id",
                    )

        return results

    def get(self, memory_id: str, user: str = "default") -> SignatureRecord | None:
        """
        GET /api/v1/pdm/signatures/<id>

        Returns:
            SignatureRecord, or None if the cloud returns 404.

        Raises:
            CloudStorageError: On network / auth / non-404 HTTP failures.
        """
        try:
            resp = self._get(f"/api/v1/pdm/signatures/{memory_id}")
            rec = self._payload_to_record(resp.json())
            if self._record_deleted(rec):
                return None
            return rec
        except CloudNotFoundError:
            return None

    def get_many(
        self,
        ids: builtins.list[str],
        user: str = "default",
    ) -> dict[str, SignatureRecord]:
        """
        Bulk-fetch via POST /api/v1/pdm/signatures/batch-get.

        Same contract as SQLite/Postgres: dict keyed by id; missing ids
        omitted. Bulk route errors (including 404) raise.
        """
        result: dict[str, SignatureRecord] = {}
        for item in self._batch_get(ids):
            rec = self._payload_to_record(item)
            if not self._record_deleted(rec):
                result[rec.id] = rec
        return result

    def _batch_get(self, ids: builtins.list[str]) -> builtins.list[dict[str, Any]]:
        """The rows of *ids* as the API returns them."""
        unique_ids = list(dict.fromkeys(str(i) for i in ids if i))
        rows: list[dict[str, Any]] = []
        for start in range(0, len(unique_ids), _API_BATCH_MAX):
            chunk = unique_ids[start : start + _API_BATCH_MAX]
            resp = self._post(
                "/api/v1/pdm/signatures/batch-get",
                {"ids": chunk},
            )
            data = resp.json() if resp.content else {}
            if not isinstance(data, dict):
                raise CloudStorageError(
                    f"Unexpected batch-get body type: {type(data).__name__}",
                    path="/api/v1/pdm/signatures/batch-get",
                )
            items = data.get("signatures")
            if not isinstance(items, list):
                raise CloudStorageError(
                    "Batch-get response missing 'signatures' list",
                    path="/api/v1/pdm/signatures/batch-get",
                )
            rows.extend(item for item in items if isinstance(item, dict))
        return rows

    def find_by_idempotency_key(
        self,
        idempotency_key: str,
        user: str = "default",
    ) -> SignatureRecord | None:
        """
        GET /api/v1/pdm/signatures/by-idempotency-key?key=...

        Server-side lookup. Missing key → None.
        """
        key = (idempotency_key or "").strip()
        if not key:
            return None
        try:
            resp = self._get(
                "/api/v1/pdm/signatures/by-idempotency-key",
                params={"key": key},
            )
            data = resp.json() if resp.content else {}
            if not isinstance(data, dict) or not data.get("id"):
                return None
            rec = self._payload_to_record(data)
            if self._record_deleted(rec):
                return None
            return rec
        except CloudNotFoundError:
            return None
        except CloudStorageError as exc:
            if exc.status_code == 404:
                return None
            raise

    def find_by_hash(
        self, text_hash: str, user: str = "default"
    ) -> SignatureRecord | None:
        """
        GET /api/v1/pdm/signatures/by-hash?hash=...

        Server-side content-hash lookup for Memory.save(dedupe=True).
        Missing / invalid hash → None. Avoids list-scan BaseStorage default.
        """
        digest = (text_hash or "").strip().lower()
        if not digest:
            return None
        try:
            resp = self._get(
                "/api/v1/pdm/signatures/by-hash",
                params={"hash": digest},
            )
            data = resp.json() if resp.content else {}
            if not isinstance(data, dict) or not data.get("id"):
                return None
            rec = self._payload_to_record(data)
            if self._record_deleted(rec):
                return None
            return rec
        except CloudNotFoundError:
            return None
        except CloudStorageError as exc:
            if exc.status_code == 404:
                return None
            raise

    def ping(self) -> bool:
        try:
            self._get("/api/v1/pdm/retrieve", params={"limit": 1, "min_p": 0})
            return True
        except Exception as exc:
            logger.warning("[PDM-Cloud] ping failed: %s", exc)
            return False

    def update(self, memory_id: str, user: str = "default", **fields) -> None:
        """PATCH /api/v1/pdm/signatures/<id> — raises on failure.

        Non-PATCH fields (e.g. ``effective_spike``) are dropped; the API
        recomputes derived values from accepted inputs.
        """
        body = _sanitise_patch_fields(fields)
        if not body:
            return
        if self._needs_bag(fields):
            row = self._get(f"/api/v1/pdm/signatures/{memory_id}").json()
            body["metadata"] = self._patched_metadata(row, fields)
        self._patch(f"/api/v1/pdm/signatures/{memory_id}", body)

    def update_batch(
        self,
        updates: builtins.list[tuple[str, dict]],
        user: str = "default",
    ) -> builtins.list[UpdateBatchResult]:
        """
        Bulk PATCH via POST /api/v1/pdm/signatures/batch-update.

        Per-index UpdateBatchResult with id + optional error, like local drivers.
        Bulk route errors (including 404) raise. Payload keys outside Companion
        PATCH allowlist are stripped (same as ``update``).
        """
        if not updates:
            return []

        results: list[UpdateBatchResult] = [
            UpdateBatchResult(index=i, id=memory_id)
            for i, (memory_id, _) in enumerate(updates)
        ]

        rows = {
            str(row.get("id")): row
            for row in self._batch_get(
                [memory_id for memory_id, fields in updates if self._needs_bag(fields)]
            )
        }
        prepared: list[tuple[int, str, dict]] = []
        for index, (memory_id, fields) in enumerate(updates):
            try:
                body = _sanitise_patch_fields(fields)
                if not body:
                    # Nothing left after stripping derived-only updates.
                    continue
                if self._needs_bag(fields):
                    if memory_id not in rows:
                        raise CloudNotFoundError(f"Memory '{memory_id}' not found")
                    body["metadata"] = self._patched_metadata(rows[memory_id], fields)
                prepared.append((index, memory_id, body))
            except Exception as exc:
                results[index] = UpdateBatchResult(
                    index=index, id=memory_id, error=str(exc)
                )

        if not prepared:
            return results

        for start in range(0, len(prepared), _API_BATCH_MAX):
            chunk = prepared[start : start + _API_BATCH_MAX]
            payload = {
                "updates": [
                    {"id": memory_id, **fields}
                    for _, memory_id, fields in chunk
                ]
            }
            resp = self._post(
                "/api/v1/pdm/signatures/batch-update",
                payload,
            )
            data = resp.json() if resp.content else {}
            api_results = data.get("results") if isinstance(data, dict) else None
            if not isinstance(api_results, list):
                raise CloudStorageError(
                    "Batch-update response missing 'results' list",
                    path="/api/v1/pdm/signatures/batch-update",
                )
            for entry in api_results:
                if not isinstance(entry, dict):
                    continue
                local_i = entry.get("index")
                if not isinstance(local_i, int) or not (
                    0 <= local_i < len(chunk)
                ):
                    continue
                orig_index = chunk[local_i][0]
                mid = chunk[local_i][1]
                err = entry.get("error")
                if err:
                    results[orig_index] = UpdateBatchResult(
                        index=orig_index, id=mid, error=str(err)
                    )
                else:
                    results[orig_index] = UpdateBatchResult(
                        index=orig_index, id=str(entry.get("id") or mid)
                    )

        return results

    # The API moves no memory to another drawer, and grades and settles claims itself.
    takes_drawer_and_verdict = False

    @property
    def sync_key(self) -> str:
        return f"cloud:{self._base_url}|{self._auth.account()}"

    def overwrite(self, memory_id: str, sig: SignatureRecord, user: str = "default") -> None:
        # A metadata PATCH replaces the whole bag, and the bag alone carries the
        # origin id and t_event_at back, so it is written again with the content.
        super().overwrite(
            memory_id,
            replace(
                sig,
                urgency_rate=self._clamp_api_urgency(sig.urgency_rate),
                metadata=self._metadata_with_bag(sig),
            ),
            user=user,
        )

    def delete(self, memory_id: str, user: str = "default") -> None:
        """
        Soft-delete a signature: PATCH /api/v1/pdm/signatures/<id>
        with ``{"is_deleted": true}``.

        Permanent removal is ``hard_delete()`` → DELETE the same path.
        """
        self.update(memory_id, user=user, is_deleted=True)

    def hard_delete(self, memory_id: str, user: str = "default") -> None:
        """
        DELETE /api/v1/pdm/signatures/<id>?permanent=true — permanent removal.

        Without the flag the same route only marks the row deleted, so the
        flag is what makes this the explicit request the server requires. A
        server that predates the flag ignores it and marks the row.
        """
        self._delete(f"/api/v1/pdm/signatures/{memory_id}?permanent=true")

    def list(
        self,
        user: str = "default",
        limit: int = 100,
        min_pressure: float = 0.0,
        drawer: str | None = None,
        cursor_id: str | None = None,
        include_deleted: bool = False,
        tag_any: builtins.list[str] | tuple[str, ...] | None = None,
        min_carried: float = 0.0,
        fact_any: builtins.list[str] | tuple[str, ...] | None = None,
    ) -> builtins.list[SignatureRecord]:
        """
        GET /api/v1/pdm/signatures — keyset list, mirrors Postgres/SQLite.

        Storage scan endpoint (no retrieve side effects). Pages transparently
        when ``limit`` exceeds ``_API_PAGE_MAX`` (server max page size).
        Optional ``tag_any``, ``min_carried`` and ``fact_any`` are sent to the server
        and checked here too. A server that does not say it applied one
        (``filters_applied``) is read in larger pages and filtered here.
        """
        if limit <= 0:
            return []

        tag_list = tag_words(tag_any)[:_FILTER_VALUES_MAX]
        tags = set(tag_list)
        # Over-fetch when tag-filtering so callers can still fill ``limit`` matches.
        words = tag_words(fact_any)[:_FILTER_VALUES_MAX]
        asked = {
            name
            for name, value in (
                ("tag_any", tags),
                ("fact_any", words),
                ("min_carried", min_carried > 0),
            )
            if value
        }

        # A filter that does not fit the address is left out and applied here only.
        filters: dict = {}
        room = _FILTER_BYTES_MAX
        for name, values in (("tag_any", tag_list), ("fact_any", words)):
            size = len(urlencode({name: values}, doseq=True))
            if values and size <= room and max(map(len, values)) <= _FILTER_WORD_MAX:
                filters[name] = values
                room -= size
        if min_carried > 0:
            filters["min_carried"] = min_carried
        sent = set(filters)

        records: builtins.list[SignatureRecord] = []
        next_cursor = cursor_id
        path = "/api/v1/pdm/signatures"

        while True:
            exact = bool(self._server_filters) and asked == sent and not asked & self._refused
            need = limit if exact or not asked else min(max(limit * 5, limit), 2_000)
            if len(records) >= need:
                break
            page_limit = min(need - len(records), _API_PAGE_MAX)
            params: dict = {"limit": page_limit, "min_p": min_pressure}
            if drawer:
                params["drawer"] = drawer
            if next_cursor:
                params["cursor_id"] = next_cursor
            if include_deleted:
                params["include_deleted"] = "true"
            params.update(filters)

            resp = self._get(path, params=params)
            data = resp.json()
            if not isinstance(data, dict):
                raise CloudStorageError(
                    f"Unexpected list body type: {type(data).__name__}",
                    path=path,
                )
            items = data.get("signatures")
            if not isinstance(items, list):
                raise CloudStorageError(
                    "List response missing 'signatures' list",
                    path=path,
                )
            self._learn_filters(data, sent)

            page_records = [
                self._payload_to_record(item)
                for item in items
                if isinstance(item, dict)
            ]
            raw_count = len(page_records)
            if not include_deleted:
                page_records = [
                    rec for rec in page_records if not self._record_deleted(rec)
                ]
            if tags:
                page_records = [
                    rec
                    for rec in page_records
                    if {tag.lower() for tag in (rec.intent_tags or []) if tag} & tags
                ]
            if words:
                page_records = [
                    rec
                    for rec in page_records
                    if any(word in (rec.compressed_fact or "").lower() for word in words)
                ]
            if min_carried > 0:
                page_records = [rec for rec in page_records if carried_of(rec) >= min_carried]

            if raw_count == 0:
                break

            if page_records:
                records.extend(page_records)

            next_cursor = data.get("next_cursor_id")
            if not next_cursor and page_records:
                next_cursor = page_records[-1].id
            if raw_count < page_limit:
                break
            if not next_cursor:
                break

        return records[:limit]

    def search_text(
        self,
        words: Sequence[str],
        user: str = "default",
        *,
        limit: int = 50,
        min_pressure: float = 0.0,
        drawer: str | None = None,
        min_carried: float = 0.0,
    ) -> builtins.list[SignatureRecord]:
        """The *limit* rows whose text holds the most of *words*, as the SQL stores answer.

        The server lists the rows that hold any word, strongest first. Rows that
        hold every word come before all others and the list is in pressure order,
        so reading stops once *limit* of them are in. A server without ``fact_any``
        is read as the base class does.
        """
        words = tag_words(words)[:16]
        if not words:
            return []
        rows: builtins.list[SignatureRecord] = []
        whole = 0
        cursor: str | None = None
        page_size = 500
        while True:
            page = self.list(
                user=user, limit=page_size, min_pressure=min_pressure, drawer=drawer,
                cursor_id=cursor, min_carried=min_carried, fact_any=words,
            )
            if not self._server_filters or "fact_any" in self._refused:
                return super().search_text(
                    words, user, limit=limit, min_pressure=min_pressure, drawer=drawer,
                    min_carried=min_carried,
                )
            rows.extend(page)
            whole += sum(
                all(word in (rec.compressed_fact or "").lower() for word in words)
                for rec in page
            )
            if len(page) < page_size or whole >= limit:
                return best_by_text(rows, words, limit)
            cursor = self.cursor_after(page[-1])

    def count(self, user: str = "default") -> int:
        """
        Live signature count from list ``pagination.total_count``.

        One cheap page request (size 1) — not ``len(list(...))``.
        """
        path = "/api/v1/pdm/signatures"
        params = {
            "limit": 1,
            "min_p": 0.0,
        }
        resp = self._get(path, params=params)
        data = resp.json()
        if not isinstance(data, dict):
            raise CloudStorageError(
                f"Unexpected list body type: {type(data).__name__}",
                path=path,
            )
        pagination = (
            data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
        )
        try:
            return int(pagination.get("total_count") or 0)
        except (TypeError, ValueError) as exc:
            raise CloudStorageError(
                "List response missing valid pagination.total_count",
                path=path,
            ) from exc

    def touch(self, user: str, ids: builtins.list[str]) -> int:
        """POST /api/v1/pdm/touch: the server stamps the rows and links them as coaccess."""
        resp = self._post("/api/v1/pdm/touch", {"ids": list(ids)})
        return int(resp.json().get("touched", 0) or 0)

    def save_coverage_gap(
        self, user: str, source: str, gap_from: datetime, gap_to: datetime
    ) -> int:
        """POST /api/v1/pdm/coverage-gaps; returns how many verdicts the server amended."""
        resp = self._post(
            "/api/v1/pdm/coverage-gaps",
            {"source": source, "from": gap_from.isoformat(), "to": gap_to.isoformat()},
        )
        return int(resp.json().get("amended", 0) or 0)

    def observe_claim(
        self, memory_id: str, outcome: str, event_time: datetime | None
    ) -> dict:
        """POST /api/v1/pdm/claims/<id>/observe: the server grades it; the report time is its own."""
        payload: dict[str, Any] = {"outcome": outcome}
        if event_time is not None:
            payload["event_time"] = event_time.isoformat()
        return self._post(f"/api/v1/pdm/claims/{memory_id}/observe", payload).json()

    def count_silent(self, user: str, theta: float, as_of: datetime) -> int:
        """GET /api/v1/pdm/count-silent: counted by the server, from its own index."""
        resp = self._get(
            "/api/v1/pdm/count-silent", params={"theta": theta, "as_of": as_of.isoformat()}
        )
        return int(resp.json().get("silent", 0) or 0)

    def list_drawers(self, user: str = "default") -> builtins.list[DrawerInfo]:
        """GET /api/v1/pdm/drawers — raises on failure."""
        resp = self._get("/api/v1/pdm/drawers")
        data = resp.json()
        if not isinstance(data, dict):
            raise CloudStorageError(
                f"Unexpected drawers body type: {type(data).__name__}",
                path="/api/v1/pdm/drawers",
            )
        items = data.get("drawers")
        if not isinstance(items, list):
            raise CloudStorageError(
                "Drawers response missing 'drawers' list",
                path="/api/v1/pdm/drawers",
            )
        return [
            DrawerInfo(
                domain=item.get("domain", ""),
                signature_count=item.get("signature_count", 0),
                avg_pressure=float(item.get("avg_pressure", 0.0)),
                description=item.get("description", ""),
            )
            for item in items
        ]

    def current_resolution(
        self,
        observer: str = "principal",
        target: str = "operator",
        domain: str = "*",
    ) -> Any:
        """
        Query RelationshipChannel resolution via Companion integrity profile.

        GET /api/v1/integrity/profile/?observer=&target=&domain=
        """
        from pdm_memory.models import RelationshipChannelResolution

        path = "/api/v1/integrity/profile/"
        params = {
            "observer": observer,
            "target": target,
            "domain": domain,
        }
        resp = self._get(path, params=params)
        data = resp.json()
        if not isinstance(data, dict):
            raise CloudStorageError(
                f"Unexpected integrity profile body type: {type(data).__name__}",
                path=path,
            )
        channel = data.get("relationship_channel")
        if not isinstance(channel, dict):
            raise CloudStorageError(
                "Integrity profile response missing 'relationship_channel' object",
                path=path,
            )
        return RelationshipChannelResolution.from_payload(channel)

    def relationship_state(
        self,
        source: str,
        target: str,
        at_time: datetime | str | None = None,
        domain: str | None = None,
        *,
        user: str = "default",
    ) -> Any:
        """
        Point-in-time state of one relationship pair (spec §4.3).

        GET /api/v1/pdm/relationships/state/?source=&target=&at=&domain=
        ``at_time`` omitted asks for now; the server refuses one later than
        its own clock (``AT_FUTURE``) rather than reading yours as authoritative.
        """
        from pdm_memory.models import RelationshipState

        path = "/api/v1/pdm/relationships/state/"
        params: dict[str, Any] = {"source": source, "target": target}
        stamp = self._stamp(at_time)
        if stamp is not None:
            params["at"] = stamp
        if domain is not None:
            params["domain"] = domain

        resp = self._get(path, params=params)
        data = resp.json()
        if not isinstance(data, dict):
            raise CloudStorageError(
                f"Unexpected relationship state body type: {type(data).__name__}",
                path=path,
            )
        return RelationshipState.from_payload(data)

    def state_at(
        self,
        field_id: str,
        timestamp: datetime,
        cursor: str | None = None,
        limit: int | None = None,
        envelope: bool = True,
    ) -> Any:
        """
        A field's reconciled state at a past moment.

        GET /api/v1/pdm/field-state/?field_id=&at_time=&cursor=&page_size=
        """
        return self._field_state(
            field_id,
            at_time=self._iso(timestamp),
            cursor=cursor,
            limit=limit,
            envelope=envelope,
        )

    def current_state(
        self,
        field_id: str,
        cursor: str | None = None,
        limit: int | None = None,
        envelope: bool = True,
    ) -> Any:
        """
        A field's state now, answered from the server's clock.

        GET /api/v1/pdm/field-state/?field_id= — same route, at_time omitted.
        Sending our own "now" would name a moment the server reads as future
        whenever this machine's clock runs ahead, and be refused for the skew.
        """
        return self._field_state(
            field_id,
            at_time=None,
            cursor=cursor,
            limit=limit,
            envelope=envelope,
        )

    def trajectory(
        self,
        subject_id: str,
        start: datetime,
        end: datetime,
        *,
        after: str | None = None,
        limit: int | None = None,
        user: str = "default",
    ) -> Any:
        """
        The ordered transitions for a field or entity over a time window.

        GET /api/v1/pdm/field-state/trajectory/?subject_id=&start=&end=&cursor=&page_size=
        Self-view only on the server today: an entity ``subject_id`` must be
        the caller's own — see that endpoint's own docstring for why.
        """
        from pdm_memory.models import Trajectory

        path = "/api/v1/pdm/field-state/trajectory/"
        params: dict[str, Any] = {
            "subject_id": subject_id,
            "start": self._iso(start),
            "end": self._iso(end),
        }
        if after:
            params["cursor"] = after
        if limit is not None:
            params["page_size"] = limit

        resp = self._get(path, params=params)
        data = resp.json()
        if not isinstance(data, dict):
            raise CloudStorageError(
                f"Unexpected trajectory body type: {type(data).__name__}",
                path=path,
            )
        return Trajectory.from_payload(data)

    # ------------------------------------------------------------------
    # Projections — the forward fan and its settlement (spec §4.6, §13)
    # ------------------------------------------------------------------

    def project(self, *, horizon_days: int | None = None, record: bool = False) -> Any:
        """
        POST /api/v1/pdm/field-state/projection/

        The caller's own fan. ``horizon_days`` narrows the window and is
        clamped to the server's reach; ``record=True`` persists it.
        """
        from pdm_memory.models import ProjectionFan

        path = "/api/v1/pdm/field-state/projection/"
        payload: dict[str, Any] = {"record": bool(record)}
        if horizon_days is not None:
            payload["horizon_days"] = horizon_days

        data = self._post(path, payload).json()
        if not isinstance(data, dict):
            raise CloudStorageError(
                f"Unexpected projection body type: {type(data).__name__}",
                path=path,
            )
        return ProjectionFan.from_payload(data)

    def projection(self, projection_id: str) -> Any:
        """GET /api/v1/pdm/projections/<id> — one recorded branch, with its outcome."""
        from pdm_memory.models import RecordedProjection

        path = f"/api/v1/pdm/projections/{projection_id}"
        data = self._get(path).json()
        if not isinstance(data, dict):
            raise CloudStorageError(
                f"Unexpected projection body type: {type(data).__name__}",
                path=path,
            )
        return RecordedProjection.from_payload(data)

    def record_outcome(
        self,
        projection_id: str,
        *,
        observed_at: datetime | str,
        connection_geometry: str,
        meaning_propagation: str,
        model_update: str = "",
    ) -> Any:
        """
        POST /api/v1/pdm/projections/<id>/outcome

        No ``timing``: the server derives it from ``observed_at`` against the
        projection's own window and refuses to take it from the caller.
        """
        from pdm_memory.models import RecordedProjection

        path = f"/api/v1/pdm/projections/{projection_id}/outcome"
        data = self._post(
            path,
            {
                "observed_at": self._stamp(observed_at),
                "connection_geometry": connection_geometry,
                "meaning_propagation": meaning_propagation,
                "model_update": model_update,
            },
        ).json()
        if not isinstance(data, dict):
            raise CloudStorageError(
                f"Unexpected outcome body type: {type(data).__name__}",
                path=path,
            )
        return RecordedProjection.from_payload(data)

    # ------------------------------------------------------------------
    # Fields and links — who belongs where, and beside whom
    # ------------------------------------------------------------------

    def supports_fields(self) -> bool:
        return True

    @staticmethod
    def _stamp(value: datetime | str | None) -> str | None:
        """
        ``valid_from`` / ``valid_to`` / ``at`` arrive as ``datetime | str | None``
        on the ``EventLog`` surface — unlike ``_iso``, which only ever sees a
        ``datetime`` — so a caller passing an already-ISO string is not forced
        through a parse just to be reserialised.
        """
        if value is None:
            return None
        return value.isoformat() if isinstance(value, datetime) else str(value)

    def add_field_membership(
        self,
        entity_id: str,
        field_id: str,
        valid_from: datetime | str | None = None,
        valid_to: datetime | str | None = None,
        *,
        role: str = "",
        derived_by: str = "sdk",
        user: str = "default",
    ) -> str:
        """
        POST /api/v1/pdm/field-memberships.

        The server accepts only the caller's own subject as ``entity_id`` —
        recording someone else's membership is an authority event, not a
        declaration — so this succeeds only when *entity_id* names the
        token's own subject. ``derived_by`` has no field on this route; the
        server always treats a self-declared membership as the caller's own.
        """
        payload: dict[str, Any] = {"entity_id": entity_id, "field_id": field_id}
        if role:
            payload["role"] = role
        stamp = self._stamp(valid_from)
        if stamp is not None:
            payload["valid_from"] = stamp
        stamp = self._stamp(valid_to)
        if stamp is not None:
            payload["valid_to"] = stamp
        resp = self._post("/api/v1/pdm/field-memberships", payload)
        return str(resp.json()["id"])

    def end_field_membership(
        self,
        membership_id: str,
        at: datetime | str | None = None,
        *,
        state: str = "expired",
        user: str = "default",
    ) -> None:
        """
        No route. Companion deliberately exposes no HTTP surface for closing a
        ``FieldMembership`` — closing one is an authority event
        (``employment_end``, ``role_change``, …), applied through
        ``pdm.services.authority.apply()`` server-side, not a declaration a
        client can make for itself. Use the local drivers, or close it through
        Companion's own authority-event path.
        """
        raise NotImplementedError(
            "end_field_membership has no cloud route — closing a FieldMembership "
            "is an authority event on the server, not something this client can "
            "declare. See Companion's pdm.services.authority."
        )

    def file_signature_in_field(
        self,
        signature_id: str,
        field_id: str,
        valid_from: datetime | str | None = None,
        valid_to: datetime | str | None = None,
        *,
        weight: float = 1.0,
        confidence: float = 1.0,
        derived_by: str = "sdk",
        user: str = "default",
    ) -> str:
        """POST /api/v1/pdm/signature-field-memberships."""
        payload: dict[str, Any] = {
            "signature_id": signature_id,
            "field_id": field_id,
            "weight": weight,
            "confidence": confidence,
            "derived_by": derived_by,
        }
        stamp = self._stamp(valid_from)
        if stamp is not None:
            payload["valid_from"] = stamp
        stamp = self._stamp(valid_to)
        if stamp is not None:
            payload["valid_to"] = stamp
        resp = self._post("/api/v1/pdm/signature-field-memberships", payload)
        return str(resp.json()["id"])

    def unfile_signature(
        self,
        membership_id: str,
        at: datetime | str | None = None,
        *,
        user: str = "default",
    ) -> None:
        """
        PATCH /api/v1/pdm/signature-field-memberships/<id>.

        ``at`` defaults to now, same as the local drivers — the server's own
        serializer requires ``valid_to`` in the body, so an omitted ``at`` has
        to be resolved before the request rather than left for the server to
        fill in.
        """
        payload = {"valid_to": self._stamp(at) or self._stamp(datetime.now(timezone.utc))}
        self._patch(
            f"/api/v1/pdm/signature-field-memberships/{membership_id}", payload
        )

    def signature_fields(
        self,
        signature_id: str,
        at: datetime | str | None = None,
        *,
        user: str = "default",
    ) -> builtins.list[str]:
        """GET /api/v1/pdm/signature-field-memberships?signature_id=&at=."""
        rows = self._paginate_field_rows(
            "/api/v1/pdm/signature-field-memberships",
            key="signature_field_memberships",
            params={"signature_id": signature_id},
            at=at,
        )
        return sorted({str(row["field_id"]) for row in rows if "field_id" in row})

    def fields_of(
        self,
        entity_id: str,
        at: datetime | str | None = None,
        *,
        user: str = "default",
    ) -> builtins.list[str]:
        """
        GET /api/v1/pdm/field-memberships?entity_id=&at=.

        Answers only for the caller's own subject: Companion refuses
        ``entity_id`` naming anyone else with ``ENTITY_NOT_ACCEPTED`` rather
        than answering with someone else's memberships.
        """
        rows = self._paginate_field_rows(
            "/api/v1/pdm/field-memberships",
            key="field_memberships",
            params={"entity_id": entity_id},
            at=at,
        )
        return sorted({str(row["field_id"]) for row in rows if "field_id" in row})

    def members_of(
        self,
        field_id: str,
        at: datetime | str | None = None,
        *,
        user: str = "default",
    ) -> builtins.list[str]:
        """
        No route. ``GET .../field-memberships`` answers only the caller's own
        record, deliberately: a field has a roster nowhere in Companion's API,
        and "who else is in this field" needs an authorisation model this
        route does not carry. See ``ARCH-REG-006``'s open gap on the point.
        """
        raise NotImplementedError(
            "members_of has no cloud route — GET .../field-memberships answers "
            "only the caller's own membership, never a field's roster."
        )

    def link(
        self,
        source_entity_id: str,
        target_entity_id: str,
        relationship_type: str,
        directionality: str = "directed",
        valid_from: datetime | str | None = None,
        valid_to: datetime | str | None = None,
        *,
        state: str = "active",
        derived_by: str = "sdk",
        user: str = "default",
    ) -> str:
        """POST /api/v1/pdm/relationships."""
        payload: dict[str, Any] = {
            "source_entity_id": source_entity_id,
            "target_entity_id": target_entity_id,
            "relationship_type": relationship_type,
            "directionality": directionality,
            "derived_by": derived_by,
        }
        stamp = self._stamp(valid_from)
        if stamp is not None:
            payload["valid_from"] = stamp
        stamp = self._stamp(valid_to)
        if stamp is not None:
            payload["valid_to"] = stamp
        resp = self._post("/api/v1/pdm/relationships", payload)
        return str(resp.json()["id"])

    def end_relationship(
        self,
        relationship_id: str,
        at: datetime | str | None = None,
        *,
        state: str = "expired",
        user: str = "default",
    ) -> None:
        """
        PATCH /api/v1/pdm/relationships/<id>. ``at`` defaults to now — see
        ``unfile_signature`` on why that has to happen client-side.
        """
        payload: dict[str, Any] = {
            "valid_to": self._stamp(at) or self._stamp(datetime.now(timezone.utc))
        }
        if state:
            payload["state"] = state
        self._patch(f"/api/v1/pdm/relationships/{relationship_id}", payload)

    def apply_relationship_evidence(
        self,
        relationship_id: str,
        *,
        kind: str,
        signature_id: str | None = None,
        source_event_id: str | None = None,
        user: str = "default",
    ) -> dict[str, Any]:
        """
        Cite an existing signature or source event as reinforcing or
        contrary evidence toward one relationship's channel (spec §4.4).

        POST /api/v1/pdm/relationships/<id>/evidence
        Exactly one of *signature_id*/*source_event_id* is required — the
        server refuses a bare kind with nothing behind it (400
        ``NO_EVIDENCE_SOURCE``) and refuses both at once (400
        ``AMBIGUOUS_EVIDENCE_SOURCE``). Resubmitting the same
        (relationship, kind, citation) triple is refused with 409
        ``EVIDENCE_ALREADY_APPLIED`` (surfaced as ``CloudConflictError``) —
        it must not count the same evidence twice.
        """
        payload: dict[str, Any] = {"kind": kind}
        if signature_id is not None:
            payload["signature_id"] = signature_id
        if source_event_id is not None:
            payload["source_event_id"] = source_event_id
        resp = self._post(
            f"/api/v1/pdm/relationships/{relationship_id}/evidence", payload
        )
        return resp.json()

    def related_entities(
        self,
        entity_id: str,
        at: datetime | str | None = None,
        *,
        relationship_type: str | None = None,
        user: str = "default",
    ) -> set[str]:
        """
        Entities reachable from *entity_id* by a live link at *at*, over
        ``GET /api/v1/pdm/relationships?entity_id=&at=``.

        One hop, matching the local drivers: a directed link is followed one
        way, a symmetric one both ways, and neither is chased past its own
        far end.

        Scoped to the account behind the token, not to *entity_id* — the route
        answers "links this account recorded", and ``entity_id`` only narrows
        further within those. A relationship one account recorded about a pair
        is invisible to the other party's own token unless *they* recorded it
        too, even when they are the far end of it — ``Relationship.user`` on
        the server is "whose record this is", not "who is a party to it".
        This differs from the local drivers, where one ``Memory`` speaks for
        one account and every row it can see is already its own. Confirmed
        against a live server: two real accounts, one directed and one
        symmetric link, the symmetric one reachable from both only because
        each side happened to record its own.
        """
        rows = self._paginate_field_rows(
            "/api/v1/pdm/relationships",
            key="relationships",
            params={"entity_id": entity_id},
            at=at,
        )
        reachable: set[str] = set()
        for row in rows:
            kind = row.get("relationship_type")
            if relationship_type and kind != relationship_type:
                continue
            source = row.get("source_entity_id")
            target = row.get("target_entity_id")
            if source == entity_id and target:
                reachable.add(str(target))
            elif (
                target == entity_id
                and source
                and row.get("directionality") == "symmetric"
            ):
                reachable.add(str(source))
        return reachable

    def extract_signatures(
        self,
        event_id: str,
        text: str | None = None,
        *,
        force: bool = False,
        user: str = "default",
    ) -> dict[str, Any]:
        """
        POST /api/v1/pdm/source-events/<event_id>/extract.

        Not a wrapper around a local method the way the field/link calls
        above are backed by a local table this driver also carries: this
        driver has no event table of its own (see ``EventLog.__init__``'s
        own docstring on why), so there is nothing to check locally before
        the request. The server holds the event, checks *text* against its
        own content_hash, and decides ``PAYLOAD_UNAVAILABLE`` /
        ``PAYLOAD_MISMATCH`` — this call is a direct pass-through to that
        decision, not a re-implementation of it.

        Returns the server's own ``{"event_id", "signature_ids", "count"}``
        as a plain dict, not ``list[SignatureRecord]``: this driver has no
        local Signature rows to read the extracted facts back from, and
        fetching each returned id individually would turn one call into
        one-plus-N HTTP round trips for information the response already
        carries.
        """
        payload: dict[str, Any] = {}
        if text is not None:
            payload["text"] = text
        if force:
            payload["force"] = True
        resp = self._post(
            f"/api/v1/pdm/source-events/{event_id}/extract",
            payload,
            timeout=max(self._timeout, _EXTRACT_TIMEOUT),
        )
        return resp.json()

    def save_source_event(self, event: Any, *, payload: str = "") -> str:
        """
        POST /api/v1/pdm/source-events — record *event*, or find it.

        The hash is computed here, by the SDK's own contract, and *payload* is
        never sent: the server keeps no payload, and given one it rehashes
        with ``occurred_at`` always included — which disagrees with a hash
        that held a defaulted ``occurred_at`` out, refusing the event as a
        mismatch. Sets ``event.id`` and ``event.was_deduplicated`` from the
        server's answer, as the local drivers do.
        """
        event.ensure_content_hash(payload=payload)
        block: dict[str, Any] = {
            "event_type": event.event_type,
            "occurred_at": self._iso(event.occurred_at),
            "observed_at": self._iso(event.observed_at),
            "source_system": event.source_system,
            "raw_reference": event.raw_reference,
            "provenance": dict(event.provenance or {}),
            "content_hash": event.content_hash,
            "capture_authority_state": event.capture_authority_state,
            "compliance_state": event.compliance_state,
            "source_actor_ids": list(event.source_actor_ids or []),
        }
        if event.owner_entity_id:
            block["owner_entity_id"] = event.owner_entity_id

        data = self._post("/api/v1/pdm/source-events", block).json()
        event.id = str(data["id"])
        event.was_deduplicated = bool(data.get("deduplicated"))
        return event.id

    def attach_signature(
        self,
        event_id: str,
        signature_id: str,
        *,
        entities: builtins.list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """
        POST /api/v1/pdm/source-events/<event_id>/signatures

        Links *signature_id* to the event unless it already came from one
        (``linked: false`` then, with the event it keeps), and records a
        mention per entry in *entities*. Returns the server's
        ``{signature_id, source_event_id, linked, mentions}``.
        """
        body: dict[str, Any] = {"signature_id": signature_id}
        if entities:
            body["entities"] = entities
        return self._post(
            f"/api/v1/pdm/source-events/{event_id}/signatures", body
        ).json()

    def _paginate_field_rows(
        self,
        path: str,
        *,
        key: str,
        params: dict[str, Any],
        at: datetime | str | None,
        page_size: int = _API_PAGE_MAX,
        max_pages: int = 100,
    ) -> builtins.list[dict[str, Any]]:
        """
        Walk one of the field/relationship list routes to exhaustion.

        Shared by every read in this section: all three share one cursor
        convention (``cursor_id`` in, ``next_cursor_id`` out) and one page
        cap. ``max_pages`` is a caller-can't-loop-forever backstop, not a
        limit these tables are expected to reach — a subject's own field
        history is not the growth axis the substrate spec's "bounded query"
        invariant is about.
        """
        stamp = self._stamp(at)
        query = dict(params)
        query["page_size"] = page_size
        if stamp is not None:
            query["at"] = stamp

        rows: builtins.list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(max_pages):
            page_params = dict(query)
            if cursor:
                page_params["cursor_id"] = cursor
            resp = self._get(path, params=page_params)
            data = resp.json()
            if not isinstance(data, dict):
                raise CloudStorageError(
                    f"Unexpected {path} body type: {type(data).__name__}",
                    path=path,
                )
            items = data.get(key)
            if not isinstance(items, list):
                raise CloudStorageError(
                    f"{path} response missing {key!r} list", path=path
                )
            rows.extend(item for item in items if isinstance(item, dict))
            cursor = data.get("next_cursor_id")
            if not cursor:
                break
        return rows

    def _field_state(
        self,
        field_id: str,
        at_time: str | None,
        cursor: str | None,
        limit: int | None,
        envelope: bool,
    ) -> Any:
        from pdm_memory.models import FieldStateSnapshot

        path = "/api/v1/pdm/field-state/"
        params: dict[str, Any] = {
            "field_id": field_id,
            # Spelled out rather than left to bool serialisation: the server
            # rejects anything outside its table instead of guessing.
            "envelope": "true" if envelope else "false",
        }
        if at_time is not None:
            params["at_time"] = at_time
        if cursor:
            params["cursor"] = cursor
        if limit is not None:
            params["page_size"] = limit

        resp = self._get(path, params=params)
        data = resp.json()
        if not isinstance(data, dict):
            raise CloudStorageError(
                f"Unexpected field-state body type: {type(data).__name__}",
                path=path,
            )
        return FieldStateSnapshot.from_payload(data)

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _post(self, path: str, payload: dict, *, timeout: float | None = None):
        import httpx

        self._auth.ensure_fresh()
        try:
            resp = httpx.post(
                f"{self._base_url}{path}",
                json=payload,
                headers=self._auth.headers(),
                timeout=self._timeout if timeout is None else timeout,
            )
        except httpx.HTTPError as exc:
            raise CloudStorageError(f"Cloud POST failed: {exc}", path=path) from exc
        self._handle_auth_retry(resp, "POST", path, payload)
        # After auth retry the response object is mutated in place
        self._raise_for_status(resp, path)
        return resp

    def _get(self, path: str, params: dict | None = None):
        import httpx

        self._auth.ensure_fresh()
        try:
            resp = httpx.get(
                f"{self._base_url}{path}",
                params=params,
                headers=self._auth.headers(),
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise CloudStorageError(f"Cloud GET failed: {exc}", path=path) from exc
        self._handle_auth_retry(resp, "GET", path, params=params)
        self._raise_for_status(resp, path)
        return resp

    def _patch(self, path: str, payload: dict):
        import httpx

        self._auth.ensure_fresh()
        try:
            resp = httpx.patch(
                f"{self._base_url}{path}",
                json=payload,
                headers=self._auth.headers(),
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise CloudStorageError(f"Cloud PATCH failed: {exc}", path=path) from exc
        self._handle_auth_retry(resp, "PATCH", path, payload)
        self._raise_for_status(resp, path)
        return resp

    def _delete(self, path: str):
        import httpx

        self._auth.ensure_fresh()
        try:
            resp = httpx.delete(
                f"{self._base_url}{path}",
                headers=self._auth.headers(),
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise CloudStorageError(f"Cloud DELETE failed: {exc}", path=path) from exc
        self._handle_auth_retry(resp, "DELETE", path)
        self._raise_for_status(resp, path)
        return resp

    def _handle_auth_retry(
        self,
        resp,
        method: str,
        path: str,
        payload=None,
        params=None,
    ) -> None:
        """On 401, attempt one token refresh and retry in-place."""
        import httpx

        if resp.status_code != 401:
            return
        if not self._auth.refresh():
            return

        if method == "POST":
            resp2 = httpx.post(
                f"{self._base_url}{path}",
                json=payload,
                headers=self._auth.headers(),
                timeout=self._timeout,
            )
        elif method == "GET":
            resp2 = httpx.get(
                f"{self._base_url}{path}",
                params=params,
                headers=self._auth.headers(),
                timeout=self._timeout,
            )
        elif method == "PATCH":
            resp2 = httpx.patch(
                f"{self._base_url}{path}",
                json=payload,
                headers=self._auth.headers(),
                timeout=self._timeout,
            )
        elif method == "DELETE":
            resp2 = httpx.delete(
                f"{self._base_url}{path}",
                headers=self._auth.headers(),
                timeout=self._timeout,
            )
        else:
            return
        resp.__dict__.update(resp2.__dict__)

    @staticmethod
    def _raise_for_status(resp, path: str) -> None:
        status = getattr(resp, "status_code", None)
        if status == 404:
            raise CloudNotFoundError(
                f"Cloud resource not found: {path}",
                status_code=404,
                path=path,
            )
        if status == 409:
            # The field/relationship routes answer a conflict with a JSON body
            # carrying error_code (MEMBERSHIP_REFUSED, RELATIONSHIP_REFUSED,
            # MEMBERSHIP_ALREADY_CLOSED, …) — surfaced on the exception rather
            # than left for a caller to parse out of prose.
            error_code = None
            detail = None
            try:
                body = resp.json()
                if isinstance(body, dict):
                    error_code = body.get("error_code") or body.get("code")
                    raw_detail = body.get("detail")
                    detail = str(raw_detail) if raw_detail else None
            except Exception as err:
                logger.debug("[PDM-Cloud] error reading conflict body: %s", err)
            raise CloudConflictError(
                f"Cloud HTTP 409 for {path}"
                + (f" ({error_code})" if error_code else "")
                + (f": {detail[:300]}" if detail else ""),
                error_code=error_code,
                path=path,
                detail=detail,
            )
        if status is not None and status >= 400:
            detail = ""
            try:
                detail = f" body={resp.text[:300]}"
            except Exception as err:
                logger.debug("[PDM-Cloud] error reading body: %s", err)
            raise CloudStorageError(
                f"Cloud HTTP {status} for {path}{detail}",
                status_code=status,
                path=path,
            )

    # ------------------------------------------------------------------
    # Wordings (the server's own list: own ones and those a teammate shares)
    # ------------------------------------------------------------------

    def wordings(self, user: str) -> builtins.list[StoredWording]:
        """GET /api/v1/pdm/wordings. A server without them answers 404: it keeps none."""
        try:
            data = self._get(_WORDINGS_PATH).json()
        except CloudNotFoundError:
            raise NotImplementedError("this server keeps no wordings") from None
        items = data.get("wordings") if isinstance(data, dict) else None
        if not isinstance(items, builtins.list):
            raise CloudStorageError("Wordings response missing 'wordings' list", path=_WORDINGS_PATH)
        kept = []
        for item in items:
            try:
                kept.append(self._payload_to_wording(item))
            except (KeyError, TypeError, ValueError):
                logger.warning("[PDM-Cloud] a wording from the server was set aside")
        return kept

    def save_wording(self, user: str, wording: StoredWording) -> StoredWording:
        """POST /api/v1/pdm/wordings: 201 when new, 200 when it was already there."""
        payload = {
            "words": sorted(wording.words),
            "kind": wording.kind,
            "means": sorted(wording.means),
        }
        try:
            data = self._post(_WORDINGS_PATH, payload).json()
        except CloudNotFoundError:
            raise NotImplementedError("this server keeps no wordings") from None
        except CloudConflictError as exc:
            if exc.error_code == "too_many_wordings":
                raise WordingRefused("too_many_wordings") from None
            raise
        except CloudStorageError as exc:
            if exc.status_code == 400:
                raise WordingRefused("invalid_wording") from None
            # The body may repeat the words that were sent.
            raise CloudStorageError(
                "The server did not keep the wording", status_code=exc.status_code, path=_WORDINGS_PATH
            ) from None
        except ValueError:
            data = None
        try:
            return self._payload_to_wording(data)
        except (KeyError, TypeError, ValueError):
            raise CloudStorageError("Wording response not understood", path=_WORDINGS_PATH) from None

    def delete_wording(self, user: str, wording_id: str) -> bool:
        """DELETE /api/v1/pdm/wordings/<id>: 204, or 404 when absent or not theirs to remove."""
        try:
            self._delete(f"{_WORDINGS_PATH}/{quote(str(wording_id), safe='')}")
        except CloudNotFoundError:
            return False
        return True

    @staticmethod
    def _payload_to_wording(data: Any) -> StoredWording:
        """A wording as the server sends it; fields it adds are ignored."""
        when = str(data["confirmed_at"]).replace("Z", "+00:00")
        return StoredWording(
            id=str(data["id"]),
            words=tuple(str(word) for word in data["words"]),
            kind=str(data["kind"]),
            means=tuple(str(word) for word in data["means"]),
            confirmed_by=str(data["confirmed_by"]),
            confirmed_at=datetime.fromisoformat(when),
        )

    # ------------------------------------------------------------------
    # Serialisation helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _iso(dt: datetime | None) -> str | None:
        if dt is None:
            return None
        return dt.isoformat()

    @classmethod
    def _clamp_api_decay_rate(cls, decay_rate: float) -> float:
        """SDK legacy default 0.9 is invalid for Companion PDM-T ingest (max 0.5)."""
        if _API_DECAY_RATE_MIN <= decay_rate <= _API_DECAY_RATE_MAX:
            return decay_rate
        return 0.05

    @classmethod
    def _clamp_api_urgency(cls, urgency_rate: float) -> float:
        return max(_API_URGENCY_MIN, min(_API_URGENCY_MAX, float(urgency_rate)))

    @classmethod
    def _map_api_source(cls, source: str | None) -> str:
        """Map SDK source to a Companion SOURCE_CHOICES value."""
        if source and source in _API_SOURCES:
            return source
        # SDK legacy "chat" / unknown labels → manual (not azus_chat —
        # that label is only for real Companion chat provenance).
        return _API_DEFAULT_SOURCE

    @classmethod
    def _validate_ingest_record(cls, sig: SignatureRecord) -> None:
        """Fail before HTTP when payload cannot pass Companion ingest rules."""
        tags = list(sig.intent_tags or [])
        if len(tags) < _API_INTENT_TAGS_MIN:
            raise ValueError(
                f"Companion ingest requires at least {_API_INTENT_TAGS_MIN} "
                f"intent_tags (got {len(tags)})."
            )
        p = float(sig.p_magnitude)
        if p < _API_P_MAGNITUDE_MIN or p > _API_P_MAGNITUDE_MAX:
            raise ValueError(
                f"Companion ingest requires p_magnitude in "
                f"[{_API_P_MAGNITUDE_MIN}, {_API_P_MAGNITUDE_MAX}] (got {p})."
            )

    @classmethod
    def _metadata_with_bag(cls, sig: SignatureRecord) -> dict[str, Any]:
        """The metadata of *sig*, with the SDK's own fields the API would not return."""
        meta: dict[str, Any] = dict(sig.metadata or {})
        if sig.idempotency_key:
            meta["_idempotency_key"] = sig.idempotency_key
        # Preserve SDK-only fields that the public response serializer may omit
        sdk_bag: dict[str, Any] = {
            "client_id": sig.origin_id or sig.id,
            "domain": sig.domain,
            "validation_prediction_total": sig.validation_prediction_total,
            "validation_prediction_correct": sig.validation_prediction_correct,
            "retrieval_count": sig.retrieval_count,
            "last_retrieved": cls._iso(sig.last_retrieved),
            "created_at": cls._iso(sig.created_at),
            "effective_spike": sig.effective_spike,
            "decay_rate_sdk": sig.decay_rate,
            "t_event_at": cls._iso(sig.t_event_at),
            "source_sdk": sig.source,
            "updated_at": cls._iso(sig.updated_at),
        }
        if sig.direction:
            # The response serializer omits the claim; keep it for the round trip.
            sdk_bag["claim"] = {
                "direction": sig.direction,
                "due": cls._iso(sig.due),
                "outcome_source": sig.outcome_source,
                "watch_window": sig.watch_window,
            }
        shape = meta.get(MEMORY_SHAPE_KEY)
        if isinstance(shape, str) and shape:
            sdk_bag[MEMORY_SHAPE_KEY] = shape
        meta["_pdm_sdk"] = sdk_bag
        return meta

    @staticmethod
    def _needs_bag(fields: dict[str, Any]) -> bool:
        """
        Whether a PATCH of *fields* must write ``_pdm_sdk`` too.

        The API replaces metadata whole, and returns the event date only there.
        """
        metadata = fields.get("metadata")
        if metadata is None:
            return "metadata" in fields or "t_event_at" in fields
        return "_pdm_sdk" not in metadata

    @classmethod
    def _patched_metadata(cls, row: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
        """The metadata of *row* after *fields*, with what the SDK keeps there still in it."""
        old = cls._payload_to_record(row)
        new = replace(
            old,
            metadata=dict(fields.get("metadata", old.metadata) or {}),
            t_event_at=fields.get("t_event_at", old.t_event_at),
            updated_at=datetime.now(tz=timezone.utc),
        )
        stored = row.get("metadata")
        if isinstance(stored, str):
            stored = json.loads(stored or "{}")
        bag = (stored or {}).get("_pdm_sdk")
        before = cls._metadata_with_bag(old)["_pdm_sdk"]
        metadata = cls._metadata_with_bag(new)
        # Only what this edit changes: the rest of the bag stays as it was written.
        changed = {k: v for k, v in metadata["_pdm_sdk"].items() if v != before.get(k)}
        metadata["_pdm_sdk"] = {**(bag if isinstance(bag, dict) else {}), **changed}
        return metadata

    @classmethod
    def _record_to_payload(cls, sig: SignatureRecord) -> dict:
        """
        Full signature dump for ingest / sync.

        Includes fields the Companion ingest serializer accepts today
        (t_deadline, urgency_rate, decay_rate, …) plus SDK extras. Unknown
        keys are ignored by DRF; accepted keys must not be silently dropped
        on our side.

        Validates Companion invariants (tags count, p_magnitude range) and
        maps unknown SDK source labels (e.g. chat) to manual when needed.
        """
        cls._validate_ingest_record(sig)

        meta = cls._metadata_with_bag(sig)

        payload = {
            "id": sig.id,
            "user": sig.user,
            "compressed_fact": sig.compressed_fact,
            "source": cls._map_api_source(sig.source),
            "p_magnitude": sig.p_magnitude,
            "t_persistence": sig.t_persistence,
            "phase_privilege": sig.phase_privilege,
            "effective_spike": sig.effective_spike,
            "intent_tags": list(sig.intent_tags or []),
            "question_regime": sig.question_regime,
            "domain": sig.domain,
            "drawer_domain": sig.drawer_domain,
            "retrieval_count": sig.retrieval_count,
            "last_retrieved": cls._iso(sig.last_retrieved),
            "created_at": cls._iso(sig.created_at),
            "validation_prediction_total": sig.validation_prediction_total,
            "validation_prediction_correct": sig.validation_prediction_correct,
            "decay_rate": cls._clamp_api_decay_rate(sig.decay_rate),
            "t_deadline": cls._iso(sig.t_deadline),
            "t_event_at": cls._iso(sig.t_event_at),
            "urgency_rate": cls._clamp_api_urgency(sig.urgency_rate),
            "metadata": meta,
            # Companion ingest alias some clients use
            "related_tickers": list(meta.get("related_tickers") or []),
        }
        if sig.idempotency_key:
            payload["idempotency_key"] = sig.idempotency_key
        if sig.direction:
            payload["direction"] = sig.direction
            payload["due"] = cls._iso(sig.due)
            if sig.outcome_source:
                payload["outcome_source"] = sig.outcome_source
            if sig.watch_window is not None:
                payload["watch_window_days"] = sig.watch_window
        return payload

    @staticmethod
    def _record_deleted(rec: SignatureRecord) -> bool:
        if rec.is_deleted:
            return True
        meta = rec.metadata or {}
        return bool(meta.get("_pdm_is_deleted"))

    @classmethod
    def _payload_to_record(cls, data: dict) -> SignatureRecord:
        tags = data.get("intent_tags") or []
        if isinstance(tags, str):
            try:
                tags = json.loads(tags)
            except (ValueError, json.JSONDecodeError):
                tags = []

        def _dt(val: Any) -> datetime | None:
            if not val:
                return None
            if isinstance(val, datetime):
                return val
            try:
                return datetime.fromisoformat(str(val).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return None

        meta = data.get("metadata") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except (ValueError, json.JSONDecodeError):
                meta = {}
        sdk_bag = meta.get("_pdm_sdk") if isinstance(meta, dict) else None
        if not isinstance(sdk_bag, dict):
            sdk_bag = {}

        record_id = str(data.get("id") or sdk_bag.get("client_id") or "")
        domain = (
            data.get("domain")
            or sdk_bag.get("domain")
            or data.get("drawer")
            or data.get("drawer_domain")
            or "insight"
        )

        kwargs: dict[str, Any] = {
            "user": str(data.get("user", "default")),
            "compressed_fact": data.get("compressed_fact", ""),
            "source": data.get("source", "manual"),
            "p_magnitude": float(data.get("p_magnitude", 50.0)),
            "t_persistence": float(data.get("t_persistence", 30.0)),
            "phase_privilege": float(data.get("phase_privilege", 1.0)),
            "effective_spike": (
                data.get("effective_spike")
                if data.get("effective_spike") is not None
                else sdk_bag.get("effective_spike")
            ),
            "intent_tags": tags,
            "question_regime": data.get("question_regime", "neutral"),
            "domain": str(domain),
            "drawer_domain": str(
                data.get("drawer_domain") or data.get("drawer") or "general"
            ),
            "retrieval_count": int(
                data.get("retrieval_count", sdk_bag.get("retrieval_count", 0)) or 0
            ),
            "last_retrieved": _dt(
                data.get("last_retrieved") or sdk_bag.get("last_retrieved")
            ),
            "created_at": _dt(data.get("created_at") or sdk_bag.get("created_at")),
            "validation_prediction_total": int(
                data.get(
                    "validation_prediction_total",
                    sdk_bag.get("validation_prediction_total", 0),
                )
                or 0
            ),
            "validation_prediction_correct": int(
                data.get(
                    "validation_prediction_correct",
                    sdk_bag.get("validation_prediction_correct", 0),
                )
                or 0
            ),
            "decay_rate": float(
                sdk_bag.get("decay_rate_sdk", data.get("decay_rate", 0.9)) or 0.9
            ),
            "t_deadline": _dt(data.get("t_deadline")),
            "t_event_at": _dt(
                data.get("t_event_at") or sdk_bag.get("t_event_at")
            ),
            "urgency_rate": float(data.get("urgency_rate", 2.0) or 2.0),
            "metadata": (
                {k: v for k, v in meta.items() if k != "_pdm_sdk"}
                if isinstance(meta, dict)
                else {}
            ),
            "is_deleted": bool(data.get("is_deleted"))
            or bool(isinstance(meta, dict) and meta.get("_pdm_is_deleted")),
            "idempotency_key": data.get("idempotency_key")
            or (meta.get("_idempotency_key") if isinstance(meta, dict) else None),
            "validation_status": str(data.get("validation_status") or "UNVALIDATED"),
        }
        doubt = data.get("support_in_doubt")
        if isinstance(doubt, bool):
            kwargs["support_in_doubt"] = doubt
        claim = sdk_bag.get("claim") if isinstance(sdk_bag.get("claim"), dict) else {}
        direction = data.get("direction") or claim.get("direction") or ""
        if direction:
            watch = data.get("watch_window_days", claim.get("watch_window"))
            kwargs.update(
                direction=str(direction),
                due=_dt(data.get("due") or claim.get("due")),
                outcome_source=str(data.get("outcome_source") or claim.get("outcome_source") or ""),
                watch_window=float(watch) if watch is not None else None,
                outcome=str(data.get("outcome") or ""),
                verdict=str(data.get("verdict") or ""),
                event_time=_dt(data.get("event_time")),
                report_time=_dt(data.get("report_time")),
            )
        if record_id:
            kwargs["id"] = record_id
        kwargs["origin_id"] = str(sdk_bag.get("client_id") or "")
        kwargs["updated_at"] = _dt(
            data.get("updated_at")
            or (data.get("deleted_at") if kwargs["is_deleted"] else None)
            or sdk_bag.get("updated_at")
        )
        # Restore shape from SDK bag when top-level metadata was stripped.
        out_meta = kwargs["metadata"]
        if (
            isinstance(out_meta, dict)
            and MEMORY_SHAPE_KEY not in out_meta
            and isinstance(sdk_bag.get(MEMORY_SHAPE_KEY), str)
        ):
            out_meta[MEMORY_SHAPE_KEY] = sdk_bag[MEMORY_SHAPE_KEY]
        return SignatureRecord(**kwargs)
