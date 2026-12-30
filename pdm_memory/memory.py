# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
Memory — the main PDM SDK entry point.

Everything a developer touches goes through this class.

Quick start (local mode):
    from pdm_memory import Memory

    mem = Memory(store="./my_app.db")
    mem.save("User prefers metric units", source="manual", tags=["units", "formatting"])
    hits = mem.recall("how should I format the response?", k=5)

    for h in hits:
        print(h.text, h.pressure, h.last_reinforced)

Cloud mode:
    mem = Memory(store="cloud", token="eyJ...", cloud_url="https://api.azus.ai")

Hybrid:
    mem = Memory(store="./local.db")      # local SQLite
    mem.sync(direction="push")            # push to cloud (requires cloud configured)

Wrapper (zero-config LLM integration):
    from pdm_memory.integrations import wrap_openai
    client = wrap_openai(api_key="sk-...", memory=mem)
    reply = client.chat("What units should I use?")
"""

from __future__ import annotations

import builtins
import inspect
import itertools
import logging
import os
import uuid
import warnings
from collections.abc import Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from typing_extensions import Self

from pdm_memory.claims import (
    EXPIRED_UNOBSERVED,
    NOT_BY_DUE,
    Claim,
    ClaimResult,
    SettlementReport,
    counts_for,
    gap_touches,
    graded,
    is_duck,
    is_owl,
    observed_verdict,
    watch_window_end,
)
from pdm_memory.core.alignment import verify_records
from pdm_memory.core.math import (
    DEFAULT_MIN_P,
    MEMORY_SHAPE_KEY,
    SEARCH_FLOOR,
    SHAPE_HALF_LIVES,
    calculate_effective_spike,
    calculate_intent_weight,
    calculate_v,
    disuse_clock,
    half_life_for_signature,
    infer_domain,
    infer_shape,
    persistence_for_shape,
    resolve_memory_shape,
    weight_of,
)
from pdm_memory.core.reconcile import _utc, carried_state, merged_metadata, why_apart
from pdm_memory.core.record_ids import asked_ids, is_broad, names_any, names_record, record_tags
from pdm_memory.core.retrieval import (
    DEFAULT_DIVERSITY_BIAS,
    THETA_BASE_DEFAULT,
    RetrievalEngine,
)
from pdm_memory.core.text_limit import MAX_TEXT_LENGTH, TextTooLong, require_text_fits
from pdm_memory.core.signature import (
    REOPENED,
    UNVALIDATED,
    VALIDATED,
    ContraryEvidenceResult,
    DecaySnapshot,
    DrawerInfo,
    ExplainReport,
    LinkRow,
    MemoryHit,
    SignatureRecord,
)
from pdm_memory.core.wording import (
    FOUND,
    MISSING,
    UNCLEAR,
    AskResult,
    Fact,
    QuestionWords,
    Wording,
    WordingRefused,
    decide,
    is_status_word,
    meaning_of,
    read_question,
    shows_kind,
    stem_words,
    unexplained_by,
)
from pdm_memory.filters import FilterRefused, SaveFilter
from pdm_memory.models import (
    AlignmentReport,
    FieldStateSnapshot,
    MemoryListPage,
    ProjectionFan,
    RecordedProjection,
    RelationshipChannelResolution,
    RelationshipState,
    RetrieveResult,
    SurfaceReport,
    TorsionReport,
    Trajectory,
)
from pdm_memory.storage.base import BaseStorage, StoredWording, best_by_text
from pdm_memory.storage.errors import IDEMPOTENCY_KEY_TAKEN, IdempotencyKeyTaken
from pdm_memory.storage.schema import tag_words
from pdm_memory.types import (
    HookEvent,
    PostRecallHook,
    PostSaveHook,
    PreSaveHook,
    RecallHook,
    TorsionJudge,
)

if TYPE_CHECKING:
    from pdm_memory.io.backup import BackupManifest

logger = logging.getLogger(__name__)

MAX_QUESTION_LENGTH = 2_000
MAX_FACTS = 500
MAX_CANDIDATES = 5
MAX_WORDINGS = 1_000
MAX_WORDING_WORDS = 8
MAX_MEANING_WORDS = 3

# Kinds of torsion where the two facts say different things, so one of them is lost in a merge.
_CONTRADICTIONS = frozenset({"factual", "polarity", "attribute_clash", "entity_exclusion"})

# How many of the rows one touch used get coaccess links: the best-matching.
COACCESS_PER_TOUCH = 5
# Candidates a retrieve weighs exactly, unless the caller sets its budget.
DEFAULT_BUDGET = 200
# Under this many tagged candidates over the gate, the listing route joins.
LISTING_MIN = 50
# Columns only their own writer sets (PDM v1.9 change 3): P (and the spike derived
# from it) at ingest, the verdict counts at validate, the use clock at touch.
_WRITER_OWNED_FIELDS = frozenset({
    "p_magnitude",
    "effective_spike",
    "validation_prediction_correct",
    "validation_prediction_total",
    "last_retrieved",
    "retrieval_count",
})
ROUTE_TAGS = "tags"
ROUTE_AREA = "area"
ROUTE_LISTING = "listing"
ROUTE_TEXT = "text"
# Candidates the words of a cue reach through the text, whatever the tags say.
TEXT_CANDIDATES = 50


class Memory:
    """
    PDM Memory — persistent, pressure-driven memory for AI applications.

    Args:
        store:       SQLite path/URL, PostgreSQL DSN, ``"cloud"``, or a custom URL
                     registered via :func:`pdm_memory.storage.register_storage`.
        user:        User identifier to scope all memories. Required, and
                     keyword-only: against a cloud store it must be the
                     username the API token belongs to, because the server
                     takes the owner from the token and refuses a payload
                     that names anyone else. A default here was worse than
                     no value — it silently wrote every caller's memories
                     under one shared identity, and now it would simply be
                     rejected.
        token:       JWT access token (required when store="cloud").
        refresh_token: JWT refresh token for automatic renewal (cloud only).
        cloud_url:   AZUS Companion API base URL (cloud only).
        store_raw:   If False, only SHA-256 hashes of text are stored locally.
                     True by default for usability; set False for maximum privacy.
        engine:      Custom RetrievalEngine instance (override for testing).
        storage:     Pre-built :class:`BaseStorage` instance (bypasses ``store`` URL).
        torsion_judge: Optional callback to flag torsion pairs rules-only detection misses.
        filters:     Opt-in :class:`SaveFilter` passes every write must clear;
                     a refusal stores nothing and raises :class:`FilterRefused`.
    """

    def __init__(
        self,
        store: str = "./pdm_memory.db",
        *,
        user: str,
        token: str | None = None,
        refresh_token: str | None = None,
        cloud_url: str = "https://api.azus.ai",
        store_raw: bool = True,
        engine: RetrievalEngine | None = None,
        storage: BaseStorage | None = None,
        torsion_judge: TorsionJudge | None = None,
        filters: Sequence[SaveFilter] | None = None,
    ) -> None:
        self._user = user
        self._filters: list[SaveFilter] = list(filters or [])
        self._engine = engine or RetrievalEngine()
        self._torsion_judge = torsion_judge
        self._pre_save_hooks: list[PreSaveHook] = []
        self._post_save_hooks: list[PostSaveHook] = []
        self._post_recall_hooks: list[PostRecallHook] = []
        self._token = token
        self._refresh_token = refresh_token
        self._cloud_url = cloud_url
        self._cloud_driver: Any | None = None  # lazy init
        if storage is not None:
            if not isinstance(storage, BaseStorage):
                raise TypeError(
                    f"storage must be a BaseStorage instance, got {type(storage).__name__}"
                )
            self._storage = storage
        else:
            self._storage = self._init_storage(store, token, refresh_token, cloud_url, store_raw)
        logger.debug("[PDM] Memory initialised | user=%s store=%s", user, store)

    # ------------------------------------------------------------------
    # Internal hooks (Lean Core / Middleware)
    # ------------------------------------------------------------------

    def add_hook(self, event: HookEvent, hook: Any) -> None:
        """
        Register an internal hook for Memory middleware.

        Events:
            - pre_save:  (SignatureRecord) -> SignatureRecord | None
            - post_save: (SignatureRecord, memory_id) -> None
            - post_recall:(ctx dict) -> None
        """
        match event:
            case "pre_save":
                self._pre_save_hooks.append(hook)
            case "post_save":
                self._post_save_hooks.append(hook)
            case "post_recall":
                self._post_recall_hooks.append(hook)
            case _:
                raise ValueError(f"Unknown hook event: {event!r}")

    def add_filter(self, save_filter: SaveFilter) -> None:
        """Add a filter every later save, update(text=...), save_many and ingest must clear."""
        self._filters.append(save_filter)

    def _check_filters(self, text: str) -> dict[str, dict[str, Any]]:
        """
        Run every filter on the text as it will be stored.

        Raises FilterRefused on the first refusal; a filter that raises is not
        a pass, so its exception reaches the caller and nothing is written.
        Returns ``{name: verdict}`` marks, or ``{}`` when no filters are set.
        """
        marks: dict[str, dict[str, Any]] = {}
        for save_filter in self._filters:
            verdict = save_filter.check(text)
            if verdict.refuses:
                raise FilterRefused(verdict)
            marks[verdict.name] = verdict.as_metadata()
        return marks

    def _run_pre_save_hooks(self, sig: SignatureRecord) -> SignatureRecord:
        for hook in self._pre_save_hooks:
            updated = hook(sig)
            if updated is not None:
                sig = updated
        return sig

    def _run_post_save_hooks(self, sig: SignatureRecord, memory_id: str) -> None:
        for hook in self._post_save_hooks:
            hook(sig, memory_id)

    def _run_post_recall_hooks(self, ctx: dict[str, Any]) -> None:
        for hook in self._post_recall_hooks:
            hook(ctx)

    @classmethod
    def from_env(cls, *, prefix: str = "PDM", **kwargs: Any) -> Memory:
        """
        Construct Memory from environment variables (fail fast if missing).

        Reads:
            ``{prefix}_STORE`` (required)
            ``{prefix}_USER`` (default: ``default``)
            ``{prefix}_TOKEN`` (required when store is ``cloud``)
            ``{prefix}_REFRESH_TOKEN`` (optional)
            ``{prefix}_CLOUD_URL`` (default: ``https://api.azus.ai``)

        Example:
            export PDM_STORE=postgresql://localhost/pdm
            export PDM_USER=alice
            mem = Memory.from_env()
        """
        store = os.environ.get(f"{prefix}_STORE")
        if not store:
            raise ValueError(
                f"{prefix}_STORE environment variable is required for Memory.from_env()"
            )
        user = os.environ.get(f"{prefix}_USER")
        if not user:
            raise ValueError(
                f"{prefix}_USER environment variable is required for "
                f"Memory.from_env()"
            )
        token = os.environ.get(f"{prefix}_TOKEN")
        refresh_token = os.environ.get(f"{prefix}_REFRESH_TOKEN")
        cloud_url = os.environ.get(f"{prefix}_CLOUD_URL", "https://api.azus.ai")
        return cls(
            store=store,
            user=user,
            token=token,
            refresh_token=refresh_token,
            cloud_url=cloud_url,
            **kwargs,
        )

    # ------------------------------------------------------------------
    # Core API
    # ------------------------------------------------------------------

    def save(
        self,
        text: str,
        source: str = "manual",
        tags: builtins.list[str] | None = None,
        p_magnitude: float = 50.0,
        t_persistence: float = 30.0,
        drawer: str = "general",
        regime: str = "neutral",
        phase_privilege: float = 1.0,
        deadline: datetime | None = None,
        event_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
        *,
        shape: str | None = None,
        dedupe: bool = True,
        dedupe_reinforce: bool = False,
        idempotency_key: str | None = None,
        rests_on: Sequence[str] | None = None,
        claim: Claim | None = None,
    ) -> str:
        """
        Store a new memory.

        The raw text is compressed into a SignatureRecord with PDM pressure fields.
        Only the text you supply is stored — no AI call is made in this method.

        Args:
            text:           The memory content, at most 500 characters. Longer text raises
                            ``TextTooLong`` and nothing is saved.
            source:         Origin label: "manual", "azus_chat", "csv", etc.
                            Use ``azus_chat`` only for Companion chat extract.
            tags:           Intent tags (3+ recommended for best retrieval;
                            a cloud store requires at least 3 and raises
                            ``ValueError`` before sending otherwise).
            p_magnitude:    Initial pressure / importance (0–100).
            t_persistence:  Days this memory stays relevant before decaying.
            drawer:         Category drawer name (e.g. "preferences", "facts").
            regime:         Context regime: "neutral", "trading", "engineering", etc.
            phase_privilege: Nesting multiplier (usually 1.0).
            deadline:       Optional due datetime (PDM-T ``t_deadline`` — pressure cliff).
            event_at:       Optional event datetime (PDM-T ``t_event_at`` — when it
                            happened / will happen; powers "what was yesterday").
            metadata:       Arbitrary extra data attached to the memory.
            shape:          Memory shape half-life key: ``ephemeral`` / ``behavioral`` /
                            ``structural``. Stored in ``metadata[memory_shape]``. When
                            omitted, a tag that names a shape sets it; the text never does.
            dedupe:         If True, return existing ID when fact hash already stored.
            dedupe_reinforce: When dedupe hits, touch() the existing memory (a use, not a grade).
            idempotency_key:  If set, repeated saves with the same key return the existing ID.
            rests_on:       Ids this memory rests on: support links (PDM v1.9 change 7).
                            A correction to one re-opens this memory. Unknown ids and
                            the memory itself are skipped; ignored on a dedupe hit.
            claim:          A prediction on this memory: direction, due, bound source
                            (PDM v1.9 change 4). A claim is never deduped: each is its
                            own prediction.

        Returns:
            The new memory ID (UUID string), or existing ID if dedupe matched.
        """
        if not text or not text.strip():
            raise ValueError("Memory text cannot be empty.")

        text = require_text_fits(text)
        if claim is not None:
            dedupe = False

        if idempotency_key:
            key = idempotency_key.strip()
            if key:
                existing = self._storage.find_by_idempotency_key(key, user=self._user)
                if existing is not None:
                    logger.debug("[PDM] save() idempotency → %s", existing.id[:8])
                    return existing.id

        fact_hash = ""
        if dedupe:
            from pdm_memory.storage.schema import hash_fact_text

            fact_hash = hash_fact_text(text)
            existing = self._storage.find_by_hash(fact_hash, user=self._user)
            if existing is not None:
                if dedupe_reinforce:
                    self.touch([existing.id])
                logger.debug("[PDM] save() dedupe → %s", existing.id[:8])
                return existing.id

        marks = self._check_filters(text)
        if marks:
            metadata = {**(metadata or {}), "filters": marks}

        sig = self._build_signature_record(
            text=text,
            source=source,
            tags=tags,
            p_magnitude=p_magnitude,
            t_persistence=t_persistence,
            drawer=drawer,
            regime=regime,
            phase_privilege=phase_privilege,
            deadline=deadline,
            event_at=event_at,
            metadata=metadata,
            shape=shape,
            idempotency_key=idempotency_key,
        )
        if claim is not None:
            sig.direction = claim.direction
            sig.due = claim.due
            sig.outcome_source = (claim.outcome_source or "").strip()
            sig.watch_window = claim.watch_window_days
        sig = self._run_pre_save_hooks(sig)
        try:
            return self._save_built(sig, fact_hash, dedupe, dedupe_reinforce, rests_on)
        except IdempotencyKeyTaken:
            # A caller saving the same key at the same moment won; give its id.
            existing = self._storage.find_by_idempotency_key(
                str(idempotency_key).strip(), user=self._user
            )
            if existing is None:
                raise
            logger.debug("[PDM] save() idempotency → %s", existing.id[:8])
            return existing.id

    def _save_built(
        self,
        sig: SignatureRecord,
        fact_hash: str,
        dedupe: bool,
        dedupe_reinforce: bool,
        rests_on: Sequence[str] | None,
    ) -> str:
        if dedupe:
            # Check and insert as one step, so callers saving the same fact at once
            # leave one row. Everything that may call a model is already done.
            with self._storage.fact_lock(self._user, [fact_hash]):
                existing = self._storage.find_by_hash(fact_hash, user=self._user)
                if existing is None:
                    memory_id = self._store_new(sig, rests_on)
            if existing is not None:
                if dedupe_reinforce:
                    self.touch([existing.id])
                logger.debug("[PDM] save() dedupe → %s", existing.id[:8])
                return existing.id
        else:
            memory_id = self._store_new(sig, rests_on)
        self._run_post_save_hooks(sig, memory_id)
        logger.debug("[PDM] save() → %s (P=%.1f)", memory_id, sig.p_magnitude)
        return memory_id

    def _store_new(self, sig: SignatureRecord, rests_on: Sequence[str] | None) -> str:
        if rests_on and getattr(self._storage, "support_at_ingest", False):
            known = self._storage.get_many(
                [i for i in dict.fromkeys(str(x) for x in rests_on if x) if i != sig.id],
                user=self._user,
            )
            return self._storage.save(sig, rests_on=sorted(known))
        memory_id = self._storage.save(sig)
        if rests_on:
            self._write_support(memory_id, rests_on)
        return memory_id

    def save_many(
        self,
        items: builtins.list[dict[str, Any]],
        *,
        dedupe: bool = True,
        dedupe_reinforce: bool = False,
    ) -> dict[str, int]:
        """
        Batch-save multiple memories in one storage transaction when supported.

        Each item accepts the same keys as :meth:`save` (``text``, ``tags``,
        ``p_magnitude``, ``drawer``, ``source``, ``regime``, ``t_persistence``,
        ``metadata``, ``shape``, ``deadline``, ``event_at``).

        Returns:
            Dict with ``saved``, ``skipped``, ``errors`` counts, plus ``blocked``
            (items a filter refused) when the memory has filters, and
            ``too_long`` (positions of items over 500 characters, counted in
            ``errors``) when there are any.
        """
        from pdm_memory.storage.schema import hash_fact_text

        saved = 0
        skipped = 0
        errors = 0
        blocked = 0
        too_long: list[int] = []
        sigs_to_save: list[SignatureRecord] = []
        seen_idempotency_keys: set[str] = set()
        seen_hashes: set[str] = set()
        reinforce_ids: list[str] = []

        # Preload batch lookups once — avoids N× find_by_hash / idempotency RTTs.
        pending_keys: list[str] = []
        pending_hashes: list[str] = []
        for item in items:
            text = _item_text(item)
            if not text or len(text) > MAX_TEXT_LENGTH:
                continue
            key = str(item.get("idempotency_key") or "").strip()
            if key:
                pending_keys.append(key)
            if dedupe:
                pending_hashes.append(hash_fact_text(text))

        existing_by_key = (
            self._storage.find_by_idempotency_keys(pending_keys, user=self._user)
            if pending_keys
            else {}
        )
        existing_by_hash = (
            self._storage.find_by_hashes(pending_hashes, user=self._user)
            if pending_hashes
            else {}
        )

        txn = getattr(self._storage, "transaction", None)
        ctx: AbstractContextManager[None] = txn() if callable(txn) else nullcontext()

        with ctx:
            for position, item in enumerate(items):
                try:
                    text = _item_text(item)
                    if not text:
                        errors += 1
                        continue
                    try:
                        text = require_text_fits(text)
                    except TextTooLong:
                        errors += 1
                        too_long.append(position)
                        continue

                    idempotency_key = str(item.get("idempotency_key") or "").strip()
                    if idempotency_key:
                        if idempotency_key in seen_idempotency_keys:
                            skipped += 1
                            continue
                        if idempotency_key in existing_by_key:
                            skipped += 1
                            continue
                        seen_idempotency_keys.add(idempotency_key)

                    if dedupe:
                        fact_hash = hash_fact_text(text)
                        if fact_hash in seen_hashes:
                            skipped += 1
                            continue
                        existing = existing_by_hash.get(fact_hash)
                        if existing is not None:
                            if dedupe_reinforce:
                                reinforce_ids.append(existing.id)
                            skipped += 1
                            seen_hashes.add(fact_hash)
                            continue
                        seen_hashes.add(fact_hash)
                except Exception:
                    errors += 1
                    continue

                # Outside the per-item guard: a filter that raises is not a pass (see _check_filters).
                try:
                    marks = self._check_filters(text)
                except FilterRefused:
                    blocked += 1
                    continue

                try:
                    metadata = item.get("metadata")
                    if marks:
                        metadata = {**(metadata or {}), "filters": marks}
                    sig = self._build_signature_record(
                        text,
                        source=str(item.get("source") or "batch"),
                        tags=item.get("tags") or item.get("intent_tags"),
                        p_magnitude=float(item.get("p_magnitude", 50.0)),
                        t_persistence=float(item.get("t_persistence", 30.0)),
                        drawer=str(item.get("drawer") or item.get("drawer_domain") or "general"),
                        regime=str(item.get("regime") or item.get("question_regime") or "neutral"),
                        deadline=item.get("deadline") or item.get("t_deadline"),
                        event_at=item.get("event_at") or item.get("t_event_at"),
                        metadata=metadata,
                        shape=item.get("shape"),
                        phase_privilege=float(item.get("phase_privilege", 1.0)),
                        idempotency_key=idempotency_key or None,
                    )
                    sig = self._run_pre_save_hooks(sig)
                    sigs_to_save.append(sig)
                except Exception:
                    errors += 1

            if sigs_to_save:
                try:
                    with self._storage.fact_lock(
                        self._user,
                        [hash_fact_text(sig.compressed_fact) for sig in sigs_to_save]
                        if dedupe
                        else [],
                    ):
                        if dedupe:
                            before = len(sigs_to_save)
                            sigs_to_save, taken = self._drop_stored_facts(sigs_to_save)
                            skipped += before - len(sigs_to_save)
                            if dedupe_reinforce:
                                reinforce_ids.extend(taken)
                        save_results = (
                            self._storage.save_batch(sigs_to_save) if sigs_to_save else []
                        )
                except Exception as exc:
                    logger.warning("[PDM] save_many storage batch failed: %s", exc)
                    errors += len(sigs_to_save)
                else:
                    if len(save_results) != len(sigs_to_save):
                        logger.warning(
                            "[PDM] save_many result mismatch saved=%d returned=%d",
                            len(sigs_to_save),
                            len(save_results),
                        )
                    for sig, result in zip(sigs_to_save, save_results):
                        if result.error == IDEMPOTENCY_KEY_TAKEN:
                            skipped += 1
                        elif result.error is None:
                            saved += 1
                            self._run_post_save_hooks(sig, result.id or sig.id)
                        else:
                            errors += 1
                    if len(save_results) < len(sigs_to_save):
                        errors += len(sigs_to_save) - len(save_results)

        if reinforce_ids:
            try:
                self.touch(reinforce_ids)
            except Exception as exc:
                logger.warning("[PDM] save_many dedupe touch failed: %s", exc)

        logger.info(
            "[PDM] save_many saved=%d skipped=%d errors=%d blocked=%d",
            saved,
            skipped,
            errors,
            blocked,
        )
        result = {"saved": saved, "skipped": skipped, "errors": errors}
        if self._filters:
            result["blocked"] = blocked
        if too_long:
            result["too_long"] = too_long
        return result

    def _drop_stored_facts(
        self, sigs: builtins.list[SignatureRecord]
    ) -> tuple[builtins.list[SignatureRecord], builtins.list[str]]:
        """Split off the sigs whose fact is stored by now; also give the stored ids."""
        from pdm_memory.storage.schema import hash_fact_text

        stored = self._storage.find_by_hashes(
            [hash_fact_text(sig.compressed_fact) for sig in sigs], user=self._user
        )
        fresh = [sig for sig in sigs if hash_fact_text(sig.compressed_fact) not in stored]
        return fresh, [rec.id for rec in stored.values()]

    def export_json(
        self,
        path: str | Path,
        *,
        limit: int = 100_000,
    ) -> int:
        """Export all user signatures to JSON. Returns count written."""
        from pdm_memory.io.json_transfer import export_signatures_json

        count = export_signatures_json(
            self._storage,
            path,
            user=self._user,
            limit=limit,
        )
        logger.info("[PDM] export_json → %s (%d signatures)", path, count)
        return count

    def export_csv(
        self,
        path: str | Path,
        *,
        limit: int = 100_000,
    ) -> int:
        """Export all user signatures to a CSV file."""
        from pdm_memory.io.csv_transfer import export_signatures_csv

        count = export_signatures_csv(
            self._storage,
            path,
            user=self._user,
            limit=limit,
        )
        logger.info("[PDM] export_csv → %s (%d signatures)", path, count)
        return count

    def import_json(
        self,
        path: str | Path,
        *,
        skip_duplicates: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Import signatures from JSON export. Returns saved/skipped/errors counts.

        With ``dry_run=True`` nothing is written; the counts are what a real run gives.
        """
        from pdm_memory.io.json_transfer import import_signatures_json

        counts = import_signatures_json(
            self._storage,
            path,
            user=self._user,
            skip_duplicates=skip_duplicates,
            dry_run=dry_run,
        )
        if dry_run:
            logger.info("[PDM] import_json dry run ← %s %s", path, counts)
        else:
            logger.info("[PDM] import_json ← %s %s", path, counts)
        return counts

    def get(self, memory_id: str) -> MemoryHit | None:
        """
        Fetch a single memory by ID with live pressure metrics.

        Returns:
            MemoryHit with current P_effective, or None if not found.
        """
        rec = self._storage.get(memory_id, user=self._user)
        if rec is None:
            return None
        return self._record_to_hit(rec)

    def history(self, memory_id: str) -> builtins.list[SignatureRecord]:
        """The earlier revisions of a memory, oldest first.

        Raises:
            KeyError: no live memory has this id.
        """
        if self._storage.get(memory_id, user=self._user) is None:
            raise KeyError(memory_id)
        seen = {memory_id}
        earlier: builtins.list[SignatureRecord] = []
        current = memory_id
        while True:
            record = self._storage.earlier_revision(current, user=self._user)
            if record is None or record.id in seen:
                return earlier[::-1]
            seen.add(record.id)
            earlier.append(record)
            current = record.id

    def backup(self, path: str | Path, secret: str) -> BackupManifest:
        """Write an encrypted backup of this user's memories to a new file.

        See :func:`pdm_memory.io.store_backup.backup_store`.
        """
        from pdm_memory.io.backup import BackupCollection
        from pdm_memory.io.store_backup import backup_store

        return backup_store(
            self._storage, path, secret,
            collections=[BackupCollection(self._user, self._user)],
        )

    def update(
        self,
        memory_id: str,
        *,
        text: str | None = None,
        tags: builtins.list[str] | None = None,
        p_magnitude: float | None = None,
        t_persistence: float | None = None,
        drawer: str | None = None,
        regime: str | None = None,
        source: str | None = None,
        metadata: dict[str, Any] | None = None,
        shape: str | None = None,
        deadline: datetime | None = None,
        event_at: datetime | None = None,
    ) -> MemoryHit:
        """
        Update whitelisted fields on an existing memory.

        Args:
            memory_id:   Target signature UUID.
            text:        New fact text (max 500 chars; longer text is refused).
            tags:        Replacement intent tags (recomputes domain).
            p_magnitude: Refused: P is written only at ingest (PDM v1.9 change 3).
                         Kept so an old call fails with that reason.
            t_persistence: New persistence half-life in days.
            drawer:      New drawer / category name.
            regime:      New question regime.
            source:      New source label.
            metadata:    Shallow-merged into existing metadata dict.
            shape:       Set ``metadata[memory_shape]`` (ephemeral / behavioral / structural).
            deadline:    New ``t_deadline`` (pass to clear with care — use storage).
            event_at:    New ``t_event_at`` event timestamp.

        Returns:
            Updated MemoryHit with live P_effective.

        Raises:
            ValueError: Memory not found, no fields to update, or *p_magnitude* given.
        """
        rec = self._storage.get(memory_id, user=self._user)
        if rec is None:
            raise ValueError(f"Memory '{memory_id}' not found for user '{self._user}'")

        if text is not None and text.strip():
            marks = self._check_filters(require_text_fits(text))
            if marks:
                metadata = {**(metadata or {}), "filters": marks}

        fields = self._build_update_fields(
            rec,
            text=text,
            tags=tags,
            p_magnitude=p_magnitude,
            t_persistence=t_persistence,
            drawer=drawer,
            regime=regime,
            source=source,
            metadata=metadata,
            shape=shape,
            deadline=deadline,
            event_at=event_at,
        )
        if not fields:
            raise ValueError("At least one field must be provided to update()")

        self._storage.update(memory_id, user=self._user, **fields)
        updated = self._storage.get(memory_id, user=self._user)
        if updated is None:
            raise ValueError(f"Memory '{memory_id}' not found after update")
        logger.debug("[PDM] update(%s) fields=%s", memory_id[:8], sorted(fields))
        return self._record_to_hit(updated)

    def update_batch(
        self,
        updates: builtins.list[tuple[str, dict[str, Any]]],
    ) -> dict[str, int]:
        """
        Batch-update multiple memories in one storage batch when supported.

        Each tuple is ``(memory_id, fields)`` where ``fields`` may use the same
        public keys as :meth:`update` (``text``, ``tags``, ``drawer``, etc.) or
        storage-facing aliases such as ``compressed_fact`` / ``intent_tags``.

        Returns:
            Dict with ``updated``, ``skipped``, ``errors`` counts.
        """
        updated = 0
        skipped = 0
        errors = 0
        prepared_updates: list[tuple[str, dict[str, Any]]] = []

        ids = [memory_id for memory_id, _ in updates]
        records = self._storage.get_many(ids, user=self._user) if ids else {}

        for memory_id, raw_fields in updates:
            try:
                rec = records.get(memory_id)
                if rec is None:
                    errors += 1
                    continue

                fields = self._normalize_batch_update_fields(rec, raw_fields)
                if not fields:
                    skipped += 1
                    continue

                prepared_updates.append((memory_id, fields))
            except Exception:
                errors += 1

        if prepared_updates:
            results = self._storage.update_batch(prepared_updates, user=self._user)
            for res in results:
                if res.error is None:
                    updated += 1
                else:
                    errors += 1

        logger.info("[PDM] update_batch updated=%d skipped=%d errors=%d", updated, skipped, errors)
        return {"updated": updated, "skipped": skipped, "errors": errors}

    def update_many(self, items: builtins.list[dict[str, Any]]) -> dict[str, int]:
        """
        Convenience wrapper around :meth:`update_batch`.

        Each item must include ``id`` or ``memory_id`` plus any update fields.
        Returns:
            Dict with ``updated``, ``skipped``, ``errors`` counts.
        """
        updates: list[tuple[str, dict[str, Any]]] = []
        errors = 0

        for item in items:
            memory_id = str(item.get("memory_id") or item.get("id") or "").strip()
            if not memory_id:
                errors += 1
                continue
            fields = {k: v for k, v in item.items() if k not in {"id", "memory_id"}}
            updates.append((memory_id, fields))

        counts = self.update_batch(updates)
        counts["errors"] += errors
        return counts

    def recall(
        self,
        query: str,
        k: int = 5,
        min_pressure: float = 0.0,
        search_cost: float = 0.5,
        drawer: str | None = None,
        reinforce: bool = False,
        *,
        candidate_limit: int = 2_000,
        page_size: int = 500,
        diversity_bias: float | None = DEFAULT_DIVERSITY_BIAS,
        on_recall: RecallHook | None = None,
    ) -> builtins.list[MemoryHit]:
        """
        Retrieve the top-k most relevant memories for a query.

        :meth:`retrieve` in the PDM v1.9 order, returning only the hits:
        ``search_cost`` lowers the one weight gate θ (0.0 strict, 1.0 loose,
        never under 10 = 0.1 of full) and ``drawer`` is the area. Writes nothing.

        Args:
            query:       The recall query / current context.
            k:           Maximum number of memories to return.
            min_pressure: Only consider memories with p_magnitude >= this.
            search_cost: 0.0 = strict (high threshold), 1.0 = loose (low threshold).
            drawer:      Optional: filter by drawer name.
            reinforce:   Deprecated. Recall writes nothing (PDM v1.9 change 3); True
                         only touches the hits. Call :meth:`touch` with what you used.
            candidate_limit: Budget: max candidates weighed exactly (default 2_000).
            page_size:       Keyset page size when loading candidates (default 500).
            diversity_bias:  Max fraction of top-k from one drawer (default ``0.4``).
                             Pass ``None`` for pure score order.
            on_recall:       Optional callback invoked for each returned hit.

        Returns:
            List[MemoryHit] ranked by relevance, length ≤ k.
        """
        hits = self._retrieve(
            query,
            area=drawer,
            theta=self._engine._compute_threshold(THETA_BASE_DEFAULT, search_cost),
            k=k,
            budget=candidate_limit,
            min_pressure=min_pressure,
            page_size=page_size,
            diversity_bias=diversity_bias,
        ).hits

        if on_recall:
            for hit in hits:
                on_recall(hit)

        reinforced = bool(reinforce and hits)
        if reinforce:
            _warn_reinforce("recall")
        if reinforced:
            self.touch([hit.id for hit in hits])

        ctx = {
            "query": query,
            "k": k,
            "hits": hits,
            "reinforced": reinforced,
            "min_pressure": min_pressure,
            "search_cost": search_cost,
            "drawer": drawer,
            "diversity_bias": diversity_bias,
        }
        self._run_post_recall_hooks(ctx)
        return hits

    # ----- Asking about one record -------------------------------------------------

    def ask(self, question: str) -> AskResult:
        """
        Answer a question about one record only when one fact explains all of it.

        ``found`` carries the one memory that answers. ``unclear`` carries the
        candidates and the words nothing explains: show them to the person and
        ask which one they meant. ``missing`` says the record, or that fact of
        it, is not stored. Writes nothing; learning a wording takes
        :meth:`confirm_wording`.
        """
        return self._ask(question)[0]

    def _ask(
        self, question: str
    ) -> tuple[AskResult, QuestionWords | None, builtins.list[Wording], dict[str, Fact]]:
        if len(question) > MAX_QUESTION_LENGTH:
            raise ValueError(f"A question is at most {MAX_QUESTION_LENGTH} characters.")
        try:
            kept: builtins.list[Wording] | None = [
                Wording(frozenset(w.words), w.kind, frozenset(w.means))
                for w in self._storage.wordings(self._user)
            ]
        except NotImplementedError:
            kept = None
        checked = kept is not None
        wordings = kept or []

        def result(outcome, reason, hits, unexplained=()):
            return AskResult(outcome, reason, hits, tuple(unexplained), checked)

        ids = asked_ids(question)
        if len(ids) != 1 or is_broad(question):
            hits = self.recall(question, k=MAX_CANDIDATES)
            return result(UNCLEAR, "not_one_record", hits), None, wordings, {}
        (record_id,) = ids
        records: dict[str, SignatureRecord] = {}
        for found in (
            self._storage.list(user=self._user, limit=MAX_FACTS + 1, fact_any=[record_id]),
            self._storage.list(user=self._user, limit=MAX_FACTS + 1, tag_any=record_tags(record_id)),
        ):
            for rec in found:
                if names_record(rec.compressed_fact, rec.intent_tags, ids):
                    records.setdefault(rec.id, rec)
        facts = [
            Fact(
                rec.id,
                rec.compressed_fact,
                tuple(rec.intent_tags),
                _moment(rec),
                rec.validation_status == REOPENED,
                bool(asked_ids(rec.compressed_fact) - ids),
            )
            for rec in records.values()
        ]
        words = read_question(question)
        if len(facts) > MAX_FACTS:
            newest = sorted(records.values(), key=_moment, reverse=True)
            hits = [self._record_to_hit(rec) for rec in newest[:MAX_CANDIDATES]]
            return result(UNCLEAR, "too_many_facts", hits), words, wordings, {}
        decision = decide(words, facts, wordings)
        outcome, reason = decision.outcome, decision.reason
        # A fact of the kind asked may be the one meant, in other words: ask.
        if (
            outcome == UNCLEAR
            and reason == "unexplained"
            and not (words.kind and any(shows_kind(fact, words.kind) for fact in facts))
            and self._left_over_elsewhere(decision.unexplained, ids)
        ):
            outcome, reason = MISSING, "fact_missing"
        hits = [self._record_to_hit(records[fact_id]) for fact_id in decision.fact_ids]
        by_id = {fact.id: fact for fact in facts}
        return result(outcome, reason, hits, decision.unexplained), words, wordings, by_id

    def _left_over_elsewhere(self, words: Sequence[str], ids: frozenset[str]) -> bool:
        """Whether every word is in some other record's fact: known, but not of this record."""
        if not words:
            return False
        rows = self._storage.search_text(list(words), user=self._user, limit=50)
        elsewhere: set[str] = set()
        for rec in rows:
            if not names_any(rec.compressed_fact, rec.intent_tags, ids):
                elsewhere.update(stem_words(rec.compressed_fact))
        return all(word in elsewhere for word in words)

    def confirm_wording(
        self,
        question: str,
        memory_id: str,
        *,
        means: Sequence[str] | None = None,
        confirmed_by: str | None = None,
    ) -> StoredWording:
        """
        Keep what a person said: the words of *question* that nothing explained mean
        what the memory *memory_id* is about.

        Call it only after a person chose that memory in their own words. It asks
        again first and refuses with :class:`WordingRefused` (its ``reason`` names the
        rule) unless the memory is one of the candidates and something is left to
        learn. Stores the words, the kind asked and what they mean: never the
        question, the record id or the value.
        """
        asked, words, known, facts = self._ask(question)
        chosen = next((hit for hit in asked.hits if hit.id == memory_id), None)
        if (
            chosen is None
            or words is None
            or asked.reason in ("not_one_record", "too_many_facts")
        ):
            raise WordingRefused("not_a_candidate")
        if asked.outcome in (FOUND, MISSING):
            raise WordingRefused("nothing_to_learn")
        fact = facts.get(memory_id)
        if fact is None:
            raise WordingRefused("not_a_candidate")
        learn = tuple(
            word for word in unexplained_by(words, fact, known) if word in words.words
        )
        if not learn:
            raise WordingRefused("nothing_to_learn")
        if fact.in_doubt:
            raise WordingRefused("in_doubt")
        if any(is_status_word(word) for word in learn):
            raise WordingRefused("status_word")
        if means is None:
            meant = meaning_of(fact)
            if len(meant) > MAX_MEANING_WORDS:
                raise WordingRefused("note_covers_several_facts")
        else:
            meant = frozenset(word for text in means for word in stem_words(text))
            if not meant or not meant <= meaning_of(fact):
                raise WordingRefused("means_not_in_fact")
            if len(meant) > MAX_MEANING_WORDS:
                raise WordingRefused("wording_too_long")
        if not meant:
            raise WordingRefused("nothing_to_learn")
        if len(learn) > MAX_WORDING_WORDS:
            raise WordingRefused("wording_too_long")
        if not asked.wordings_checked:
            raise WordingRefused("store_keeps_no_wordings")
        if len(known) >= MAX_WORDINGS:
            raise WordingRefused("too_many_wordings")
        wording = StoredWording(
            uuid.uuid4().hex,
            tuple(sorted(learn)),
            words.kind,
            tuple(sorted(meant)),
            confirmed_by or "caller",
            datetime.now(tz=timezone.utc),
        )
        try:
            return self._storage.save_wording(self._user, wording)
        except NotImplementedError:
            raise WordingRefused("store_keeps_no_wordings") from None

    def wordings(self) -> builtins.list[StoredWording]:
        """The wordings confirmed on this store; none when it keeps none."""
        try:
            return self._storage.wordings(self._user)
        except NotImplementedError:
            return []

    def forget_wording(self, wording_id: str) -> bool:
        """Forget one confirmed wording. False when there is none by that id."""
        try:
            return self._storage.delete_wording(self._user, wording_id)
        except NotImplementedError:
            return False

    def retrieve(
        self,
        cue: str = "",
        *,
        area: str | None = None,
        min_p: float = DEFAULT_MIN_P,
        k: int = 5,
        budget: int = DEFAULT_BUDGET,
        as_of: datetime | None = None,
        continuation: str | None = None,
    ) -> RetrieveResult:
        """
        Qualified memories for *cue* (PDM v1.9 changes 12 and 14). Writes nothing.

        In order: activate ids by route (the cue's words in the text, best
        matches first; its words in the tag table; the area; the whole scope
        when the tags reach too few), keep those whose
        carried number may clear θ = *min_p* (0–100, default 30 = 0.3 of full),
        weigh each exactly at one as-of time while the *budget* lasts, rank the
        survivors by match score, and flag them. A result stopped on budget
        carries a continuation that resumes under the same as-of time and order.
        Call :meth:`touch` with what you used.
        """
        return self._retrieve(
            cue, area=area, theta=float(min_p), k=k, budget=budget,
            as_of=as_of, continuation=continuation,
        )

    def search(
        self,
        cue: str = "",
        *,
        min_p_lowered: float,
        area: str | None = None,
        k: int = 5,
        budget: int = DEFAULT_BUDGET,
        as_of: datetime | None = None,
        continuation: str | None = None,
    ) -> RetrieveResult:
        """
        As :meth:`retrieve`, with the weight gate lowered to *min_p_lowered* at every gate.

        Without a named *area* the gate never goes below 10 (0.1 of full), so
        the silent set stays out of an unnamed search; an area sets its own bound.
        Nothing else is loosened. Writes nothing.
        """
        theta = float(min_p_lowered)
        if not area:
            theta = max(theta, SEARCH_FLOOR)
        return self._retrieve(
            cue, area=area, theta=theta, k=k, budget=budget,
            as_of=as_of, continuation=continuation,
        )

    def _retrieve(
        self,
        cue: str,
        *,
        area: str | None,
        theta: float,
        k: int,
        budget: int,
        as_of: datetime | None = None,
        continuation: str | None = None,
        min_pressure: float = 0.0,
        page_size: int = 500,
        diversity_bias: float | None = DEFAULT_DIVERSITY_BIAS,
    ) -> RetrieveResult:
        resumed_at, phase, after = _resume(continuation)
        as_of = resumed_at or as_of or datetime.now(tz=timezone.utc)
        page_size = max(1, page_size)
        words = RetrievalEngine._cue_words(cue) if cue else []
        ids = asked_ids(cue)
        # A store written before ``fact_any`` is searched by tags, as before.
        by_text = "fact_any" in inspect.signature(self._storage.list).parameters

        def fetch(
            tags: builtins.list[str] | None,
            cursor: str | None,
            text: builtins.list[str] | None = None,
        ):
            while True:
                batch = self._storage.list(
                    user=self._user, limit=page_size, min_pressure=min_pressure,
                    drawer=area, cursor_id=cursor, tag_any=tags, min_carried=theta,
                    **({"fact_any": text} if text else {}),
                )
                yield from batch
                if len(batch) < page_size:
                    return
                cursor = self._storage.cursor_after(batch[-1])

        downloaded: builtins.list[SignatureRecord] = []
        source = fetch(None, None)

        def scan():
            """Every row over the gate in order, each downloaded once per question."""
            for place in itertools.count():
                if place == len(downloaded):
                    rec = next(source, None)
                    if rec is None:
                        return
                    downloaded.append(rec)
                yield downloaded[place]

        def pages_of_scan(
            tags: builtins.list[str] | None,
            cursor: str | None,
            text: builtins.list[str] | None = None,
        ):
            # A cursor whose row is gone starts over: a repeat is better than a gap.
            if cursor and any(self._storage.cursor_after(rec) == cursor for rec in scan()):
                rows = itertools.islice(
                    itertools.dropwhile(lambda rec: self._storage.cursor_after(rec) != cursor, scan()), 1, None
                )
            else:
                rows = scan()
            wanted = set(tags or ())
            for rec in rows:
                if wanted and not wanted & set(tag_words(rec.intent_tags)):
                    continue
                fact = (rec.compressed_fact or "").lower()
                if text and not any(word in fact for word in text):
                    continue
                yield rec

        # A store that filters after downloading would download its list again for
        # each route below.
        if getattr(self._storage, "filters_locally", False) and not getattr(
            self._storage, "filters_known", True
        ):
            # The first page tells whether the server filters; it costs no more
            # than the scan below would.
            next(scan(), None)
        pages = pages_of_scan if getattr(self._storage, "filters_locally", False) else fetch

        # The rows whose text answers the cue best go first: no number of rows
        # sharing one tag, nor the budget, can keep them out.
        terms = RetrievalEngine._cue_terms(cue) if words else []
        if not terms:
            best = []
        elif pages is fetch:
            best = self._storage.search_text(
                terms, user=self._user, limit=TEXT_CANDIDATES,
                min_pressure=min_pressure, drawer=area, min_carried=theta,
            )
        else:
            best = best_by_text(scan(), terms, TEXT_CANDIDATES)
        best_ids = {r.id for r in best}

        # Too few tagged rows over the gate: the whole scope joins, tagged rows first.
        probe: builtins.list[SignatureRecord] = []
        if words and phase in (None, "N", "I", "X", "P", "W", "L"):
            probe = list(itertools.islice(pages(words, None), LISTING_MIN))
        listing = not words or phase in ("P", "W", "L") or (
            phase in (None, "N", "I", "X") and len(probe) < LISTING_MIN
        )
        routes = ([ROUTE_TAGS] if words else []) + ([ROUTE_AREA] if area else [])
        cue_words = set(words)
        if any(cue_words.isdisjoint(tag_words(r.intent_tags)) for r in best):
            routes.append(ROUTE_TEXT)
        if listing:
            routes.append(ROUTE_LISTING)

        def rest(rows: builtins.list[SignatureRecord], step: str):
            """*rows*, or those after the last one a continuation of *step* has seen."""
            start = 0
            if phase == step and after:
                places = [r.id for r in rows]
                place, _, seen = after.partition(":")
                if not place.isdigit():
                    place, seen = "0", after
                # The last row seen is gone: the next one has taken its place.
                start = places.index(seen) + 1 if seen in places else int(place)
            return ((step, r) for r in rows[start:])

        def mark(step: str, rec: SignatureRecord) -> str:
            """Where *step* stopped, in a form that outlives *rec*."""
            if step not in ("X", "P"):
                return self._storage.cursor_after(rec)
            rows = best if step == "X" else probe
            return f"{[r.id for r in rows].index(rec.id)}:{rec.id}"

        def in_text(rec: SignatureRecord) -> bool:
            return by_text and names_any(rec.compressed_fact or "", (), ids)

        def says(rec: SignatureRecord) -> bool:
            # The store matches parts of words, which for a short one is mostly noise.
            return RetrievalEngine._says_any(rec.compressed_fact or "", words)

        def by_tag(rec: SignatureRecord) -> bool:
            return bool(ids & set(tag_words(rec.intent_tags)))

        def named_rows():
            """Rows naming the asked record, before any limit can fill up with others."""
            if by_text and phase in (None, "N"):
                yield from (("N", r) for r in pages(None, after, sorted(ids)) if in_text(r))
            yield from (
                ("I", r)
                for r in pages(sorted(ids), after if phase == "I" else None)
                if by_tag(r) and not in_text(r)
            )

        def stream():
            if ids and phase in (None, "N", "I"):
                yield from named_rows()
            if phase in (None, "N", "I", "X"):
                yield from ((s, r) for s, r in rest(best, "X") if not (in_text(r) or by_tag(r)))
            for step, rec in other_rows():
                if rec.id not in best_ids and not (in_text(rec) or by_tag(rec)):
                    yield step, rec

        def other_rows():
            if not listing:
                if phase != "F":
                    start_after = after if phase == "T" else None
                    yield from (("T", r) for r in pages(words, start_after))
                # Many rows carry the tag; one that only says the word still counts.
                if by_text:
                    first_words = set(words[:32])
                    yield from (
                        ("F", r)
                        for r in pages(None, after if phase == "F" else None, words)
                        if not first_words & set(tag_words(r.intent_tags)) and says(r)
                    )
                return
            if phase != "L":
                if phase != "W":
                    yield from rest(probe, "P")
            seen = {r.id for r in probe}
            # Rows that say a word of the cue come before the rest of the scope,
            # so a small budget is not spent before it reaches them.
            if by_text and words:
                if phase != "L":
                    for rec in pages(None, after if phase == "W" else None, words):
                        if rec.id not in seen and says(rec):
                            seen.add(rec.id)
                            yield "W", rec
                if phase in ("W", "L"):
                    # Those an earlier part of this question has read.
                    seen.update(r.id for r in pages(None, None, words) if says(r))
            yield from (
                ("L", r)
                for r in pages(None, after if phase == "L" else None)
                if r.id not in seen
            )

        survivors: builtins.list[SignatureRecord] = []
        evaluated, last, completed = 0, None, True
        for step, rec in stream():
            if evaluated >= budget:
                completed = False
                break
            evaluated += 1
            last = (step, rec)
            if weight_of(rec, as_of)[0] >= theta:
                survivors.append(rec)

        hits = self._engine.recall(
            records=survivors, query=cue, k=k, theta=theta, as_of=as_of,
            diversity_bias=diversity_bias,
        ) if survivors else []
        self._flag(hits, {r.id: r for r in survivors}, theta, as_of)
        return RetrieveResult(
            hits=hits,
            routes=routes,
            area=area,
            theta=theta,
            as_of=as_of,
            completed=completed,
            continuation=None if completed or last is None
            else f"{as_of.isoformat()}|{last[0]}|{mark(*last)}",
            evaluated=evaluated,
        )

    def _flag(
        self,
        hits: builtins.list[MemoryHit],
        records: dict[str, SignatureRecord],
        theta: float,
        as_of: datetime,
    ) -> None:
        """Owl, duck, STANDALONE / RECOVERY and support in doubt (changes 6, 8, 9)."""
        for hit in hits:
            hit.owl = is_owl(records[hit.id], as_of)
            hit.duck = is_duck(records[hit.id])
        if not hits:
            return
        try:
            links = self._storage.links(self._user, [h.id for h in hits], side="out")
        except NotImplementedError:
            # No links here: context stays None. A store may still say whether
            # the support is in doubt (the cloud server does).
            for hit in hits:
                hit.support_in_doubt = records[hit.id].support_in_doubt
            return
        neighbours = self._storage.get_many(
            list({link.neighbor_id for link in links}), user=self._user
        )
        loud = {nid for nid, rec in neighbours.items() if weight_of(rec, as_of)[0] >= theta}
        for hit in hits:
            mine = [link for link in links if link.pressure_id == hit.id]
            hit.context = "RECOVERY" if any(lk.neighbor_id in loud for lk in mine) else "STANDALONE"
            hit.support_in_doubt = any(
                _support_doubted(neighbours.get(lk.neighbor_id), lk)
                for lk in mine
                if lk.kind == "support"
            )

    def surface(
        self,
        query: str,
        k: int = 5,
        *,
        search_cost: float = 0.65,
        torsion_threshold: float = 0.70,
        min_goal_pressure: float = 60.0,
        reinforce: bool = False,
    ) -> SurfaceReport:
        """
        Lite agent loop — recall, torsion scan, and alignment gate in one call.

        Args:
            query:              Context / intent to evaluate.
            k:                  Max recall hits.
            search_cost:        TAS threshold looseness for recall.
            torsion_threshold:  Minimum torsion_score to count.
            min_goal_pressure:  Goal-anchor pressure floor for alignment.
            reinforce:          Deprecated; True only touches the hits.

        Returns:
            SurfaceReport with hits, torsion_count, and alignment status.
        """
        # One store load — recall / torsion / alignment share the same snapshot.
        records = self._storage.list(user=self._user, limit=10_000)
        hits = self._engine.recall(
            records=records,
            query=query,
            k=k,
            search_cost=search_cost,
            diversity_bias=DEFAULT_DIVERSITY_BIAS,
        )
        reinforced = bool(reinforce and hits)
        if reinforce:
            _warn_reinforce("surface")
        if reinforced:
            self.touch([hit.id for hit in hits])
        self._run_post_recall_hooks(
            {
                "query": query,
                "k": k,
                "hits": hits,
                "reinforced": reinforced,
                "min_pressure": 0.0,
                "search_cost": search_cost,
                "drawer": None,
                "diversity_bias": None,
            }
        )
        torsion_reports = self._engine.detect_torsion(
            records,
            threshold=torsion_threshold,
            judge=self._torsion_judge,
        )
        alignment = self._engine.verify_alignment(
            records,
            query,
            min_pressure=min_goal_pressure,
            torsion_threshold=torsion_threshold,
        )
        return SurfaceReport(
            hits=hits,
            torsion_count=len(torsion_reports),
            alignment=alignment.status,
            alignment_score=alignment.score,
            torsion_reports=torsion_reports,
        )

    def touch(
        self,
        ids: Sequence[str],
        *,
        match_scores: dict[str, float] | None = None,
    ) -> int:
        """Record that the caller used *ids*: resets their disuse clock. Returns how many.

        The only writer of ``last_retrieved`` and ``retrieval_count`` (PDM v1.9
        change 3). Never a grade: P and V stay where they are. Rows used together
        are linked as coaccess, the ``COACCESS_PER_TOUCH`` best by *match_scores*
        (else in the order given).
        """
        now = datetime.now(tz=timezone.utc)
        unique = list(dict.fromkeys(str(i) for i in ids if i))
        remote = getattr(self._storage, "touch", None)
        if callable(remote):
            # The server stamps and links in one call.
            return remote(self._user, unique) if unique else 0
        touched = 0
        for memory_id in unique:
            touched += self._storage.increment(
                memory_id, self._user, {"retrieval_count": 1}, last_retrieved=now
            )
        if len(unique) > 1:
            # Links are a side effect of the caller's use: log, never raise into it.
            try:
                self._write_coaccess(unique, match_scores or {}, now)
            except Exception as exc:
                logger.warning("[PDM] touch: coaccess links not written: %s", exc)
        return touched

    def root_count(self, memory_id: str) -> int:
        """How many memories rest directly on *memory_id*: a correction's first ring."""
        return len(self._storage.links(self._user, [memory_id], side="in", kind="support"))

    def _write_support(self, memory_id: str, rests_on: Sequence[str]) -> int:
        ids = [i for i in dict.fromkeys(str(x) for x in rests_on if x) if i != memory_id]
        supports = self._storage.get_many(ids, user=self._user)
        now = datetime.now(tz=timezone.utc)
        return self._storage.write_links(
            self._user,
            [_link(memory_id, rec, "support", now) for _, rec in sorted(supports.items())],
        )

    def _write_coaccess(
        self, ids: builtins.list[str], match_scores: dict[str, float], now: datetime
    ) -> int:
        order = {mid: i for i, mid in enumerate(ids)}
        top = sorted(ids, key=lambda i: (-float(match_scores.get(i, 0.0)), order[i]))
        used = self._storage.get_many(top[:COACCESS_PER_TOUCH], user=self._user)
        return self._storage.write_links(
            self._user,
            [
                _link(a, b, "coaccess", now)
                for a in used
                for b in used.values()
                if b.id != a
            ],
        )

    def _reopen_dependents(self, memory_id: str) -> set[str]:
        """Mark REOPENED everything resting on *memory_id* along support, however far up."""
        seen: set[str] = set()
        frontier = {memory_id}
        try:
            while frontier:
                ring = {
                    link.pressure_id
                    for link in self._storage.links(
                        self._user, sorted(frontier), side="in", kind="support"
                    )
                }
                frontier = ring - seen
                seen |= ring
        except NotImplementedError:
            return set()  # a store without links has nothing resting on anything
        affected = seen - {memory_id}
        if affected:
            self._storage.update_batch(
                [(mid, {"validation_status": REOPENED}) for mid in sorted(affected)],
                user=self._user,
            )
        return affected

    def report_coverage_gap(self, source: str, gap_from: datetime, gap_to: datetime) -> int:
        """
        Record that *source* did not report from *gap_from* to *gap_to* (PDM v1.9 change 4).

        A claim bound to *source* whose interval the gap touches is never settled
        by a missing report: every ``not_by_due`` verdict on that source whose
        interval the gap touches and whose watch window is still open is amended
        to ``expired_unobserved`` and its count restored (change 5). Dependents
        it re-opened stay re-opened. Returns how many verdicts were amended.
        """
        source = (source or "").strip()
        if not source:
            raise ValueError("A coverage gap names its source.")
        if gap_from.tzinfo is None or gap_to.tzinfo is None:
            raise ValueError("A coverage gap's bounds must be timezone-aware.")
        if gap_to <= gap_from:
            raise ValueError("A coverage gap ends after it starts.")
        amended = self._storage.save_coverage_gap(self._user, source, gap_from, gap_to)
        if self._is_cloud():
            return amended  # the server amends its own verdicts
        now = datetime.now(tz=timezone.utc)
        for rec in self._storage.claims(self._user, verdict=NOT_BY_DUE, source=source):
            if rec.due is None or now > watch_window_end(rec):
                continue
            if rec.created_at < gap_to and rec.due > gap_from:
                if self._write_verdict(rec, EXPIRED_UNOBSERVED, "", None, now):
                    amended += 1
        return amended

    def validate_claim(
        self,
        memory_id: str,
        outcome: str,
        *,
        event_time: datetime | None = None,
        report_time: datetime | None = None,
    ) -> ClaimResult | None:
        """
        Settle a claim on a supplied observation, or amend its one verdict (PDM v1.9 change 5).

        *outcome* is ``occurred``, ``observed_absent`` or ``unknown``.
        *event_time* is when it happened (default: the report time) and is read
        against the due; *report_time* is when the memory learned of it
        (default: now). ``occurred`` at or before the due is on time, inside the
        watch window late, past it outside the claim. ``unknown`` grades
        nothing. An observation that gives the verdict and outcome the claim
        already holds changes nothing, its stored times included. Returns None
        when the observation changes nothing.

        Raises:
            ValueError: No such claim, or an observation the claim cannot take.
            RuntimeError: Other writers kept changing the claim's verdict.
        """
        if self._is_cloud():
            # The server grades, and stamps the report time itself.
            data = self._storage.observe_claim(memory_id, outcome, event_time)
            if not data.get("changed"):
                return None
            return ClaimResult(
                verdict=str(data.get("verdict") or ""),
                reopened=int(data.get("reopened") or 0),
            )
        report_time = report_time or datetime.now(tz=timezone.utc)
        event_time = event_time or report_time
        if event_time.tzinfo is None or report_time.tzinfo is None:
            raise ValueError("An observation's times must be timezone-aware.")
        # A settlement pass may write between the read and the write: read again and regrade.
        for _ in range(3):
            rec = self._storage.get(memory_id, user=self._user)
            if rec is None or not rec.direction or rec.due is None:
                raise ValueError(f"No claim '{memory_id}' for user '{self._user}'.")
            verdict = observed_verdict(rec, outcome, event_time, report_time)
            if verdict is None:
                return None
            result = self._write_verdict(rec, verdict, outcome, event_time, report_time)
            if result is not None:
                return result if result.changed else None
        raise RuntimeError(f"Claim '{memory_id}' kept changing while it was observed.")

    def settle_due_claims(self, now: datetime | None = None) -> SettlementReport:
        """
        The settlement pass (PDM v1.9 change 5): every open claim whose due has come.

        A bound claim with nothing reported is ``not_by_due`` and graded,
        incorrect for occurs and correct for absent, unless a reported gap on
        its source touches its interval. That claim, and an unbound one, is
        ``expired_unobserved``: no longer live, V unchanged. A supplied
        observation may still amend either through :meth:`validate_claim`.
        Run it at least once per cycle; it visits only claims with no verdict.

        Raises:
            RuntimeError: In cloud mode, where the server runs the pass itself.
        """
        if self._is_cloud():
            raise RuntimeError("The cloud settles claims in its own cycle.")
        now = now or datetime.now(tz=timezone.utc)
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware.")
        report = SettlementReport()
        gaps: dict[str, builtins.list[tuple[datetime, datetime]]] = {}
        # A due is stored as ISO text in its own offset (at most 14 h from UTC), so
        # the index bound reaches 14 h past now and the exact test runs here.
        bound = (now + timedelta(hours=14)).astimezone(timezone.utc)
        open_claims = self._storage.claims(self._user, verdict="", due_by=bound)
        due = [r for r in open_claims if r.due and r.due <= now]
        for rec in sorted(due, key=lambda r: (r.due, r.id)):
            source = rec.outcome_source
            if source and source not in gaps:
                gaps[source] = self._storage.coverage_gaps(self._user, source)
            if source and not gap_touches(gaps[source], rec.created_at, rec.due):
                verdict = NOT_BY_DUE
            else:
                verdict = EXPIRED_UNOBSERVED
            try:
                result = self._write_verdict(rec, verdict, "", None, now)
            except Exception:
                logger.exception("[PDM] settling claim %s failed", rec.id)
                report.failed.append(rec.id)
                continue
            if result is None:
                continue  # an observation settled it first
            report.settled[verdict] = report.settled.get(verdict, 0) + 1
            report.reopened += result.reopened
        return report

    def _write_verdict(
        self,
        rec: SignatureRecord,
        verdict: str,
        outcome: str,
        event_time: datetime | None,
        report_time: datetime,
    ) -> ClaimResult | None:
        """
        Amend the claim's one verdict in place and move its one count; a correction re-opens dependents.

        The counts move from ``rec.verdict``, so the write lands only while the
        row still holds it. None when another writer changed it first.
        """
        if (rec.verdict, rec.outcome) == (verdict, outcome):
            return ClaimResult(verdict=verdict, changed=False)  # the first report's times stand
        old_correct, old_total = counts_for(rec.direction, rec.verdict)
        new_correct, new_total = counts_for(rec.direction, verdict)
        grade = graded(rec.direction, verdict)
        corrected = grade is False and rec.validation_status == VALIDATED
        fields: dict[str, Any] = {
            "verdict": verdict,
            "outcome": outcome,
            "event_time": event_time,
            "report_time": report_time,
        }
        if grade is True:
            fields["validation_status"] = VALIDATED
        elif corrected or (grade is None and graded(rec.direction, rec.verdict) is True):
            # A withdrawn grade leaves nothing validated, but corrects nothing either.
            fields["validation_status"] = UNVALIDATED
        with self._storage.transaction():
            written = self._storage.increment(
                rec.id,
                self._user,
                {
                    "validation_prediction_correct": new_correct - old_correct,
                    "validation_prediction_total": new_total - old_total,
                },
                expect_verdict=rec.verdict,
                **fields,
            )
            if not written:
                return None  # another writer moved the verdict since *rec* was read
            reopened = self._reopen_dependents(rec.id) if corrected else set()
        rec.verdict, rec.outcome = verdict, outcome
        rec.event_time, rec.report_time = event_time, report_time
        return ClaimResult(verdict=verdict, reopened=len(reopened))

    def _is_cloud(self) -> bool:
        from pdm_memory.storage.cloud_driver import CloudDriver

        return isinstance(self._storage, CloudDriver)

    def reinforce(self, memory_id: str, coupling_score: float = 0.5) -> set[str]:
        """
        Validate a memory's prediction as correct: ``correct + 1``, ``total + 1``.

        V rises; P and the disuse clock do not move (PDM v1.9 change 3).
        ``coupling_score`` is accepted for compatibility and ignored. Returns the
        ids a correction re-opened (none, on the correct path).

        Raises:
            ValueError: Memory not found.
        """
        found = self._storage.increment(
            memory_id,
            self._user,
            {"validation_prediction_total": 1, "validation_prediction_correct": 1},
            validation_status=VALIDATED,
        )
        if not found:
            raise ValueError(f"Memory '{memory_id}' not found for user '{self._user}'")
        return set()

    def penalize(self, memory_id: str, coupling_score: float = 0.5) -> set[str]:
        """
        Validate a memory's prediction as wrong: ``total + 1``, ``correct`` unchanged.

        V falls, so the weight falls; P and the disuse clock do not move (PDM
        v1.9 change 3). On a VALIDATED memory this is a correction: it leaves
        VALIDATED and everything resting on it is REOPENED (change 8).
        ``coupling_score`` is accepted and ignored. Returns the re-opened ids.
        """
        rec = self._storage.get(memory_id, user=self._user)
        if rec is None:
            logger.warning("[PDM] penalize(%s): not found", memory_id)
            return set()
        return self._apply_prediction_miss(rec)[1]

    def apply_contrary_evidence(
        self,
        target: str | SignatureRecord,
        evidence: str | SignatureRecord | Mapping[str, Any],
        *,
        coupling_score: float = 0.5,
        persist_evidence: bool = True,
        evidence_tags: builtins.list[str] | None = None,
        evidence_shape: str | None = None,
    ) -> ContraryEvidenceResult:
        """
        Immediately lower the weight of ``target`` when contrary evidence arrives.

        Records the same miss as :meth:`penalize` (V falls; P and the clock stay)
        without rewriting the target's ``compressed_fact``, ``created_at``, or
        ``validation_prediction_correct``. Optionally persists the evidence as a
        new signature linked via ``metadata["contrary_to"]``.

        Args:
            target:            Target memory id or loaded ``SignatureRecord``.
            evidence:          Contrary fact as text, record, or mapping with
                               ``text`` / ``tags`` / ``shape`` / ``metadata``.
            coupling_score:    Accepted for compatibility and ignored, as in ``penalize``.
            persist_evidence:  If True, ``save`` the evidence as a new signature.
            evidence_tags:     Tags for the evidence signature (overrides mapping).
            evidence_shape:    Optional shape for the evidence signature.

        Returns:
            :class:`ContraryEvidenceResult` with before/after pressure metrics.

        Raises:
            KeyError: Target memory not found.
            ValueError: Empty evidence text.
        """
        if isinstance(target, SignatureRecord):
            rec = target
            target_id = rec.id
            # Refresh so we operate on stored state
            stored = self._storage.get(target_id, user=self._user)
            if stored is None:
                raise KeyError(
                    f"Memory '{target_id}' not found for user '{self._user}'."
                )
            rec = stored
        else:
            target_id = str(target)
            rec = self._storage.get(target_id, user=self._user)
            if rec is None:
                raise KeyError(
                    f"Memory '{target_id}' not found for user '{self._user}'."
                )

        fact_before = rec.compressed_fact
        created_before = rec.created_at
        correct_before = int(rec.validation_prediction_correct or 0)
        p_before = float(rec.p_magnitude)
        v_before = calculate_v(
            rec.validation_prediction_correct,
            rec.validation_prediction_total,
        )

        # Persist the evidence first: a save the store refuses must not leave
        # the target already penalised.
        evidence_id: str | None = None
        if persist_evidence:
            text, tags, meta, shape = self._normalize_contrary_evidence(
                evidence,
                evidence_tags=evidence_tags,
                evidence_shape=evidence_shape,
            )
            if not tags:
                # About the same thing as its target; a cloud store needs tags.
                tags = list(rec.intent_tags or []) or None
            meta = {**(meta or {}), "contrary_to": target_id}
            evidence_id = self.save(
                text,
                tags=tags,
                metadata=meta,
                shape=shape,
                source="contrary_evidence",
                dedupe=False,
            )

        updated, _ = self._apply_prediction_miss(rec)
        v_after = calculate_v(
            updated.validation_prediction_correct,
            updated.validation_prediction_total,
        )
        snap = self.decay_at(updated)
        p_effective_after = snap.p_effective

        logger.info(
            "[PDM] apply_contrary_evidence(target=%s) P=%.1f→%.1f V=%.4f→%.4f evidence=%s",
            target_id[:8],
            p_before,
            updated.p_magnitude,
            v_before,
            v_after,
            (evidence_id or "")[:8] or "—",
        )
        return ContraryEvidenceResult(
            target_id=target_id,
            evidence_id=evidence_id,
            p_before=p_before,
            p_after=float(updated.p_magnitude),
            v_before=v_before,
            v_after=v_after,
            p_effective_after=p_effective_after,
            compressed_fact=fact_before,
            created_at=created_before,
            validation_prediction_correct=correct_before,
        )

    def _apply_prediction_miss(
        self, rec: SignatureRecord
    ) -> tuple[SignatureRecord, set[str]]:
        """Record a wrong prediction: ``total + 1``, re-opening on a correction. P, text, clock stay."""
        corrected = rec.validation_status == VALIDATED
        fields = {"validation_status": UNVALIDATED} if corrected else {}
        self._storage.increment(rec.id, self._user, {"validation_prediction_total": 1}, **fields)
        reopened = self._reopen_dependents(rec.id) if corrected else set()
        updated = self._storage.get(rec.id, user=self._user)
        if updated is None:
            rec.validation_prediction_total = (rec.validation_prediction_total or 0) + 1
            return rec, reopened
        return updated, reopened

    @staticmethod
    def _normalize_contrary_evidence(
        evidence: str | SignatureRecord | Mapping[str, Any],
        *,
        evidence_tags: builtins.list[str] | None = None,
        evidence_shape: str | None = None,
    ) -> tuple[str, builtins.list[str] | None, dict[str, Any] | None, str | None]:
        """Normalize evidence input → (text, tags, metadata, shape)."""
        if isinstance(evidence, SignatureRecord):
            text = evidence.compressed_fact
            tags = evidence_tags if evidence_tags is not None else list(evidence.intent_tags)
            meta = dict(evidence.metadata or {})
            shape = evidence_shape or resolve_memory_shape(
                evidence.metadata, evidence.intent_tags, evidence.compressed_fact
            )
        elif isinstance(evidence, Mapping):
            text = str(
                evidence.get("text")
                or evidence.get("compressed_fact")
                or ""
            ).strip()
            raw_tags = evidence_tags
            if raw_tags is None:
                raw_tags = evidence.get("tags") or evidence.get("intent_tags")
            tags = list(raw_tags) if raw_tags else None
            meta = dict(evidence.get("metadata") or {})
            shape = evidence_shape or evidence.get("shape")
        else:
            text = str(evidence).strip()
            tags = evidence_tags
            meta = {}
            shape = evidence_shape

        if not text:
            raise ValueError("Contrary evidence text cannot be empty.")
        return require_text_fits(text), tags, meta, shape

    def delete(self, memory_id: str) -> bool:

        """
        Soft-delete a signature (``is_deleted=True`` where supported).

        Returns:
            True if deleted, False if not found.
        """
        rec = self._storage.get(memory_id, user=self._user)
        if rec is None:
            logger.warning("[PDM] delete(%s): not found", memory_id)
            return False
        self._storage.delete(memory_id, user=self._user)
        logger.debug("[PDM] delete(%s)", memory_id)
        return True

    def reconcile_torsion(
        self,
        signature_a_id: str,
        signature_b_id: str,
        reconciled_text: str,
    ) -> str:
        """
        Replace a torsion pair with one authoritative signature.

        Saves the merged fact, then deletes both conflicting records. The new
        record keeps what either of them held: dates, metadata, claim, use and
        verdict counts, and links. Where they disagree, the one whose text
        *reconciled_text* repeats wins, else the one with the higher pressure.

        Returns:
            ID of the new reconciled signature.

        Raises:
            ValueError: Missing signatures or empty reconciled text.
        """
        rec_a = self._storage.get(signature_a_id, user=self._user)
        rec_b = self._storage.get(signature_b_id, user=self._user)
        if rec_a is None or rec_b is None:
            raise ValueError("One or both signatures not found")
        if not reconciled_text.strip():
            raise ValueError("reconciled_text cannot be empty")
        text = require_text_fits(reconciled_text)

        winner, other = sorted(
            (rec_a, rec_b),
            key=lambda r: ((r.compressed_fact or "").strip() == text, r.p_magnitude),
            reverse=True,
        )
        tags = sorted({t for t in rec_a.intent_tags + rec_b.intent_tags if t})
        drawer = rec_a.drawer_domain or rec_b.drawer_domain or "general"
        p_mag = min(100.0, max(rec_a.p_magnitude, rec_b.p_magnitude) + 8.0)
        predicts = winner if winner.direction else other
        claim = None
        if predicts.direction in ("occurs", "absent") and predicts.due is not None:
            due = predicts.due
            claim = Claim(
                predicts.direction,
                due if due.tzinfo else due.replace(tzinfo=timezone.utc),
                outcome_source=predicts.outcome_source or None,
                watch_window_days=predicts.watch_window,
            )

        txn = getattr(self._storage, "transaction", None)
        ctx: AbstractContextManager[None] = txn() if callable(txn) else nullcontext()
        with ctx:
            new_id = self.save(
                text,
                tags=tags,
                drawer=drawer,
                p_magnitude=p_mag,
                t_persistence=max(rec_a.t_persistence, rec_b.t_persistence),
                phase_privilege=max(rec_a.phase_privilege, rec_b.phase_privilege),
                regime=winner.question_regime,
                deadline=winner.t_deadline or other.t_deadline,
                event_at=winner.t_event_at or other.t_event_at,
                metadata=merged_metadata(winner, other),
                source="reconcile",
                dedupe=False,
                claim=claim,
            )
            self._storage.update(new_id, user=self._user, **carried_state(winner, other))
            self._move_links({signature_a_id, signature_b_id}, new_id)
            provenance = self._provenance([winner.id, other.id])
            if provenance:
                events, entities = zip(*(provenance.get(r.id, (None, None)) for r in (winner, other)))
                self._storage.link_signature(  # type: ignore[attr-defined]
                    new_id,
                    source_event_id=events[0] or events[1],
                    primary_entity_id=entities[0] or entities[1],
                    user=self._user,
                )
            self._storage.delete(signature_a_id, user=self._user)
            self._storage.delete(signature_b_id, user=self._user)
        logger.info(
            "[PDM] reconcile_torsion %s+%s → %s",
            signature_a_id[:8],
            signature_b_id[:8],
            new_id[:8],
        )
        return new_id

    def _provenance(self, ids: Sequence[str]) -> dict[str, tuple[str | None, str | None]]:
        """The (event, entity) of each of *ids*; empty for a store without an event layer."""
        read = getattr(self._storage, "provenance_of", None)
        return read(ids, user=self._user) if callable(read) else {}

    def _move_links(self, old_ids: set[str], new_id: str) -> None:
        """Give *new_id* the links *old_ids* have to and from every other memory."""
        try:
            ids = sorted(old_ids)
            out = self._storage.links(self._user, ids, side="out")
            into = self._storage.links(self._user, ids, side="in")
        except NotImplementedError:
            return  # a store without links has none to move
        moved = [replace(lk, pressure_id=new_id) for lk in out if lk.neighbor_id not in old_ids]
        moved += [replace(lk, neighbor_id=new_id) for lk in into if lk.pressure_id not in old_ids]
        if moved:
            self._storage.write_links(self._user, moved)

    def audit_and_heal(
        self,
        *,
        torsion_threshold: float = 0.70,
        auto_reconcile_threshold: float = 0.85,
        run_decay: bool = True,
        dry_run: bool = False,
        drawer: str | None = None,
        limit: int = 10_000,
        merge_conflicts: bool = False,
    ) -> dict[str, Any]:
        """
        Full-store self-maintenance: torsion scan, auto-reconcile, silent count.

        1. ``detect_torsion`` across the store (optional drawer filter).
        2. Auto-reconcile pairs with ``torsion_score > auto_reconcile_threshold``
           (default ``0.85``), highest score first; overlapping IDs skipped.
           A pair with different dates or about different entities is never
           merged here: it is counted in ``skipped`` and left as it was.
           A pair that contradicts itself ("paid 500" / "paid 900", "allergic" /
           "not allergic") may be two true facts, or the wrong one may weigh
           more. It is left as it was too, and listed in ``conflicts``, unless
           ``merge_conflicts`` is set: then the fact with the higher pressure stays.
        3. Optional count of the silent set (nothing is deleted).

        Returns:
            Dict with ``scanned_pairs``, ``reconciled``, ``skipped``,
            ``reconciled_ids``, ``conflicts``, ``decay``, ``narrative``,
            ``dry_run``. Each of ``conflicts`` has ``ids``, ``texts`` and ``kind``.
        """
        reports = self.detect_torsion(
            drawer=drawer,
            threshold=torsion_threshold,
            limit=limit,
        )
        # Strictly greater than threshold (architectural claim: score > 0.85)
        candidates = sorted(
            (r for r in reports if float(r.torsion_score) > float(auto_reconcile_threshold)),
            key=lambda r: float(r.torsion_score),
            reverse=True,
        )

        reconciled = 0
        skipped = 0
        reconciled_ids: list[str] = []
        reconciled_drawers: list[str] = []
        reconciled_kinds: list[str] = []
        consumed: set[str] = set()
        conflicts: builtins.list[dict[str, Any]] = []

        # Prefetch all records needed by the reconcile loop in one bulk query
        # (2*N get() calls → 1 get_many() call regardless of candidate count).
        all_ids: set[str] = set()
        for report in candidates:
            all_ids.add(report.signature_a_id)
            all_ids.add(report.signature_b_id)
        records = self._storage.get_many(list(all_ids), user=self._user)
        entities = {mid: entity for mid, (_, entity) in self._provenance(list(all_ids)).items()}

        for report in candidates:
            a_id = report.signature_a_id
            b_id = report.signature_b_id
            if a_id in consumed or b_id in consumed:
                skipped += 1
                continue
            rec_a = records.get(a_id)
            rec_b = records.get(b_id)
            if rec_a is None or rec_b is None:
                skipped += 1
                continue

            apart = why_apart(rec_a, rec_b)
            entity_a, entity_b = entities.get(a_id), entities.get(b_id)
            if entity_a and entity_b and entity_a != entity_b:
                apart = "different linked entities"
            if apart:
                logger.info("[PDM] audit_and_heal keeps %s and %s: %s", a_id[:8], b_id[:8], apart)
                skipped += 1
                continue

            if not merge_conflicts and report.conflict_kind in _CONTRADICTIONS:
                conflicts.append(
                    {
                        "ids": [a_id, b_id],
                        "texts": [report.signature_a_text, report.signature_b_text],
                        "kind": report.conflict_kind,
                    }
                )
                skipped += 1
                continue

            # Prefer the higher-pressure fact as the surviving narrative
            if float(rec_a.p_magnitude) >= float(rec_b.p_magnitude):
                text = (rec_a.compressed_fact or "").strip()
            else:
                text = (rec_b.compressed_fact or "").strip()
            if not text:
                skipped += 1
                continue

            if dry_run:
                reconciled += 1
                reconciled_ids.append(f"dry:{a_id[:8]}+{b_id[:8]}")
                reconciled_drawers.append(report.drawer or "general")
                reconciled_kinds.append(report.conflict_kind or "semantic")
                consumed.add(a_id)
                consumed.add(b_id)
                continue

            try:
                new_id = self.reconcile_torsion(a_id, b_id, text)
            except ValueError as exc:
                logger.warning(
                    "[PDM] audit_and_heal skip pair %s+%s: %s",
                    a_id[:8],
                    b_id[:8],
                    exc,
                )
                skipped += 1
                continue

            reconciled += 1
            reconciled_ids.append(new_id)
            reconciled_drawers.append(report.drawer or "general")
            reconciled_kinds.append(report.conflict_kind or "semantic")
            consumed.add(a_id)
            consumed.add(b_id)

        decay_counts: dict[str, int] | None = None
        if run_decay:
            decay_counts = self._silent_counts()

        narrative = self._heal_narrative(
            reconciled=reconciled,
            drawers=reconciled_drawers,
            kinds=reconciled_kinds,
            decay=decay_counts,
            conflicts=len(conflicts),
        )
        summary = {
            "scanned_pairs": len(reports),
            "auto_reconcile_threshold": float(auto_reconcile_threshold),
            "reconciled": reconciled,
            "skipped": skipped,
            "reconciled_ids": reconciled_ids,
            "conflicts": conflicts,
            "decay": decay_counts,
            "narrative": narrative,
            "dry_run": dry_run,
        }
        logger.info("[PDM] audit_and_heal %s", summary)
        return summary

    @staticmethod
    def _heal_narrative(
        *,
        reconciled: int,
        drawers: list[str],
        kinds: list[str],
        decay: dict[str, int] | None,
        conflicts: int = 0,
    ) -> str:
        """Human-readable heal summary for agents / CLI / ops dashboards."""
        parts: list[str] = []
        if reconciled > 0:
            drawer = drawers[0] if drawers else "general"
            # Prefer a single drawer label when all matches agree
            if drawers and len(set(drawers)) == 1:
                drawer = drawers[0]
            elif drawers and len(set(drawers)) > 1:
                drawer = ", ".join(sorted(set(drawers))[:3])
            kind = kinds[0] if kinds else "factual"
            if kinds and len(set(kinds)) > 1:
                kind = "mixed"
            noun = "contradiction" if reconciled == 1 else "contradictions"
            parts.append(f"Detected and resolved {reconciled} {kind} {noun} in '{drawer}'.")
        elif not conflicts:
            parts.append("No high-confidence torsion pairs required reconciliation.")
        if conflicts:
            noun = "contradiction" if conflicts == 1 else "contradictions"
            parts.append(f"{conflicts} {noun} left for review; both facts are kept.")

        if decay is not None:
            silent = int(decay.get("silent", 0) or 0)
            parts.append(f"{silent} silent below the default gate; nothing deleted.")

        return " ".join(parts)

    def verify_alignment(
        self,
        intent_text: str,
        *,
        min_pressure: float = 60.0,
        k_goals: int = 8,
        torsion_threshold: float = 0.70,
    ) -> AlignmentReport:
        """
        Goal-Anchor Alignment — final integrity gate before an agent ACT.

        Retrieves high-pressure Goal Signatures from stewardship / foundational
        drawers (ranked by IAW), then scores Resonance vs Torsion against
        ``intent_text``.

        Args:
            intent_text: Proposed action / intent to validate.
            min_pressure: Only consider goal anchors at/above this P.
            k_goals: Max anchors to evaluate.
            torsion_threshold: Peak torsion that escalates status to TORSION.

        Returns:
            AlignmentReport — use ``is_safe_to_act`` or ``status == "ALIGNED"``
            before triggering ACT.
        """
        records = self._storage.list(user=self._user, limit=10_000)
        report = verify_records(
            records,
            intent_text,
            engine=self._engine,
            min_pressure=min_pressure,
            k_goals=k_goals,
            torsion_threshold=torsion_threshold,
        )
        logger.debug(
            "[PDM] verify_alignment status=%s score=%.3f torsion=%.3f",
            report.status,
            report.score,
            report.torsion,
        )
        return report

    def decay_at(
        self,
        signature: SignatureRecord | str,
        now: datetime | None = None,
    ) -> DecaySnapshot:
        """
        Live shape-aware decay metrics for one signature (read-only).

        Does not mutate storage. Uses the same half-life law as ``recall`` /
        ``explain``. For the store-wide silent set, use :meth:`count_silent`.
        """
        as_of = now or datetime.now(tz=timezone.utc)
        if isinstance(signature, SignatureRecord):
            memory_id = signature.id
        else:
            memory_id = str(signature)
        rec = self._storage.get(memory_id, user=self._user)
        if rec is None:
            raise KeyError(
                f"Memory '{memory_id}' not found for user '{self._user}'."
            )

        days_since = self._days_since(disuse_clock(rec), as_of)
        days_since_created = self._days_since(rec.created_at, as_of)
        shape = resolve_memory_shape(
            rec.metadata, rec.intent_tags, rec.compressed_fact
        )
        domain = rec.domain or infer_domain(rec.intent_tags)
        half_life = half_life_for_signature(
            rec.domain,
            intent_tags=rec.intent_tags,
            metadata=rec.metadata,
            text=rec.compressed_fact,
        )
        p_eff, v, decay = weight_of(rec, as_of)
        return DecaySnapshot(
            memory_id=rec.id,
            shape=shape,
            domain=domain,
            half_life_days=half_life,
            decay_factor=decay,
            days_since_retrieved=days_since,
            days_since_created=days_since_created,
            p_magnitude=rec.p_magnitude,
            v_coefficient=v,
            p_effective=p_eff,
            as_of=as_of,
        )

    def count_silent(self, theta: float = DEFAULT_MIN_P, as_of: datetime | None = None) -> int:
        """
        How many live memories weigh under *theta* (0–100; default 30 = 0.3 of full).

        The silent set: below the default gate, still there for a search. Rows
        whose carried number is under θ count without weighing; the rest are
        weighed exactly at *as_of*. Writes nothing (PDM v1.9 change 3).
        """
        as_of = as_of or datetime.now(tz=timezone.utc)
        remote = getattr(self._storage, "count_silent", None)
        if callable(remote):
            return remote(self._user, theta, as_of)
        silent = self._storage.count_below_carried(self._user, theta)
        cursor: str | None = None
        while True:
            page = self._storage.list(
                user=self._user, limit=500, cursor_id=cursor, min_carried=theta
            )
            silent += sum(1 for rec in page if weight_of(rec, as_of)[0] < theta)
            if len(page) < 500:
                return silent
            cursor = self._storage.cursor_after(page[-1])

    def decay(self, dry_run: bool = False) -> dict[str, int]:
        """
        Deprecated: count the silent set; nothing is deleted (PDM v1.9).

        Returns ``decayed`` and ``deleted`` (always 0), ``skipped`` (live rows at
        or over the default gate) and ``silent``. Use :meth:`count_silent`.
        """
        warnings.warn(
            "decay() deletes nothing now; call Memory.count_silent().",
            DeprecationWarning,
            stacklevel=2,
        )
        return self._silent_counts()

    def _silent_counts(self) -> dict[str, int]:
        silent = self.count_silent()
        counts = {
            "decayed": 0,
            "deleted": 0,
            "skipped": max(0, self.count() - silent),
            "silent": silent,
        }
        logger.info("[PDM] silent set | %s", counts)
        return counts

    @staticmethod
    def _days_since(dt: datetime | None, now: datetime) -> float:
        if dt is None:
            return 0.0
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return max(0.0, (now - dt).total_seconds() / 86400.0)

    def _record_to_hit(self, rec: SignatureRecord) -> MemoryHit:
        """Build a MemoryHit with live decay / P_effective (no query coupling)."""
        now = datetime.now(tz=timezone.utc)
        p_eff, v, decay = weight_of(rec, now)
        e_temporal, is_urgent = self._engine._temporal_energy(rec, now)
        return MemoryHit.from_record(
            rec,
            p_eff,
            decay,
            1.0,
            v,
            e_temporal=e_temporal,
            is_urgent=is_urgent,
        )

    def detect_torsion(
        self,
        drawer: str | None = None,
        threshold: float = 0.7,
        *,
        apply_v_penalty: bool = False,
        limit: int = 10_000,
    ) -> builtins.list[TorsionReport]:
        """
        Detect Reverse Resonance — high topic similarity with opposing facts/pressure.

        Compares signatures within ``cluster_id`` buckets, ``drawer|domain``
        fallbacks, and auto-discovered virtual clusters (topic similarity > 0.85
        when ``cluster_id`` is absent). Writes nothing: a conflict is not a
        verdict, so grade a signature with :meth:`penalize` or :meth:`reinforce`
        once the world answers (PDM v1.9 change 3).

        Args:
            drawer:    Limit to one drawer (``drawer_domain``). None = all drawers.
            threshold: Minimum ``torsion_score`` to report (default 0.7).
            apply_v_penalty: Deprecated; True only warns. Torsion writes no verdict.
            limit:     Max signatures to load from storage.

        Returns:
            List of ``TorsionReport``, highest torsion first.
        """
        records = self._storage.list(
            user=self._user,
            limit=limit,
            drawer=drawer,
        )
        reports = self._engine.detect_torsion(
            records,
            threshold=threshold,
            judge=self._torsion_judge,
        )
        if apply_v_penalty:
            warnings.warn(
                "detect_torsion(apply_v_penalty=True) writes nothing now: verdict counts "
                "are written only at validate. Call Memory.penalize() or "
                "Memory.reinforce() when the outcome is known.",
                DeprecationWarning,
                stacklevel=2,
            )
        return reports

    def explain(self, memory_id: str, query: str | None = None) -> ExplainReport:
        """
        Return a detailed explanation of why a memory has its current pressure.

        Shows every component of P_effective and (if query given) the TAS
        coupling scores that led to resonance.

        Args:
            memory_id: The UUID of the memory to explain.
            query:     Optional: show resonance components for this query.

        Returns:
            ExplainReport (call .render() for a human-readable string).

        Raises:
            KeyError: If the memory is not found.
        """
        rec = self._storage.get(memory_id, user=self._user)
        if rec is None:
            raise KeyError(f"Memory '{memory_id}' not found for user '{self._user}'.")

        now = datetime.now(tz=timezone.utc)
        days_since = self._days_since(disuse_clock(rec), now)

        domain = rec.domain or infer_domain(rec.intent_tags)
        half_life = half_life_for_signature(
            rec.domain,
            intent_tags=rec.intent_tags,
            metadata=rec.metadata,
            text=rec.compressed_fact,
        )
        p_eff, v, decay = weight_of(rec, now)
        i_weight = calculate_intent_weight(rec.intent_tags, query) if query else None

        # TAS coupling for the query
        coupling_score = tag_overlap = domain_match = regime_match = press_prox = None
        if query:
            hits = self._engine.recall(records=[rec], query=query, k=1, search_cost=1.0)
            if hits:
                h = hits[0]
                coupling_score = h.coupling_score
                tag_overlap = h.tag_overlap
                domain_match = h.domain_match
                regime_match = h.regime_match
                press_prox = h.pressure_proximity

        return ExplainReport(
            memory_id=memory_id,
            compressed_fact=rec.compressed_fact,
            drawer=rec.drawer_domain,
            source=rec.source,
            p_magnitude=rec.p_magnitude,
            t_persistence=rec.t_persistence,
            effective_spike=rec.effective_spike or 0.0,
            created_at=rec.created_at,
            last_retrieved=rec.last_retrieved,
            retrieval_count=rec.retrieval_count,
            days_since_retrieved=round(days_since, 2),
            half_life_days=half_life,
            decay_factor=round(decay, 4),
            v_coefficient=round(v, 4),
            intent_weight=round(i_weight, 4) if i_weight is not None else None,
            quality=0.80,
            p_effective=round(p_eff, 2),
            coupling_score=coupling_score,
            tag_overlap=tag_overlap,
            domain_match=domain_match,
            regime_match=regime_match,
            pressure_proximity=press_prox,
            intent_tags=rec.intent_tags,
            domain=domain,
            memory_shape=resolve_memory_shape(
                rec.metadata, rec.intent_tags, rec.compressed_fact
            ),
        )

    def sync(
        self,
        direction: str = "push",
        cloud_url: str | None = None,
        token: str | None = None,
    ) -> Any:
        """
        Sync memories between a local storage backend and the AZUS cloud.

        Args:
            direction: "push" | "pull" | "bidirectional"
            cloud_url: Override cloud URL (if not already configured).
            token:     Override JWT token (if not already configured).

        Returns:
            SyncReport with pushed, pulled, conflicts counts.

        Raises:
            RuntimeError: If cloud driver is not configured or storage is cloud-only.
        """
        from pdm_memory.storage.cloud_driver import CloudDriver
        from pdm_memory.sync import MemorySync

        cloud = self._get_cloud_driver(cloud_url, token)
        if cloud is None:
            raise RuntimeError(
                "sync() requires cloud configuration. "
                "Pass token= and cloud_url= either to Memory() or to sync()."
            )

        if isinstance(self._storage, CloudDriver):
            raise RuntimeError(  # noqa: TRY004
                "sync() requires a local storage backend (SQLite, PostgreSQL, etc.). "
                "Cloud-only Memory cannot sync to itself."
            )

        syncer = MemorySync(local=self._storage, cloud=cloud)
        return syncer.sync(user=self._user, direction=direction)

    # ------------------------------------------------------------------
    # Ingestion (see pdm_memory.ingest for full API)
    # ------------------------------------------------------------------

    def ingest(
        self,
        data_source: Any,
        mapping: dict[str, str] | None = None,
        llm_client: Any | None = None,
        batch_size: int = 50,
        on_progress: Any | None = None,
        llm_model: str | None = None,
        *,
        dedupe: bool = True,
    ) -> dict[str, int]:
        """
        Ingest legacy data into PDM memory.

        Args:
            data_source: list[dict], list[str], a CSV file path, or CSV text
                         (a string with a line break). A path that cannot be
                         read raises ``OSError``.
            mapping:     Maps source field names → PDM field names.
                         Example: {"text": "compressed_fact", "importance": "p_magnitude"}
                         Defaults auto-detect common field names. ``deadline``,
                         ``event_at`` (ISO 8601), ``metadata`` (JSON), ``shape``
                         and ``idempotency_key`` are kept as in :meth:`save`; a
                         column that maps to nothing is named in a warning.
            llm_client:  Optional LLM client for auto-signature generation.
                         If None, raw text ingestion is used.
            batch_size:  Records per processing batch.
            on_progress: Optional callback(processed: int, total: int).
            llm_model:   Model for ``llm_client``. Default: a small one per provider.
            dedupe:      Skip a row whose text is already stored, as :meth:`save_many` does.

        Returns:
            Dict with keys: saved, skipped (no text, or already stored), errors, plus ``blocked`` (rows a
            filter refused) when the memory has filters.

        Raises:
            SignatureModelError: The provider refuses the model or the key. The
                import stops there; rows before that one are already saved.
        """
        from pdm_memory.ingest.batch import BatchProcessor
        from pdm_memory.ingest.ingester import DataIngester

        ingester = DataIngester(
            storage=self._storage,
            user=self._user,
            mapping=mapping,
            llm_client=llm_client,
            llm_model=llm_model,
            check=self._check_filters if self._filters else None,
            dedupe=dedupe,
        )
        processor = BatchProcessor(batch_size=batch_size)
        counts = processor.process(data_source, ingester, on_progress=on_progress)
        if self._filters:
            counts.setdefault("blocked", 0)
        return counts

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def list(
        self,
        limit: int = 50,
        min_pressure: float = 0.0,
        drawer: str | None = None,
        cursor_id: str | None = None,
    ) -> MemoryListPage:
        """
        Keyset-paginated list of memories ordered by pressure (desc).

        Args:
            limit:      Page size (default 50).
            min_pressure: Minimum stored p_magnitude.
            drawer:     Optional drawer filter.
            cursor_id:  ``next_cursor_id`` of the previous page.

        Returns:
            MemoryListPage with ``items`` and ``next_cursor_id`` when more pages exist.
        """
        records = self._storage.list(
            user=self._user,
            limit=limit,
            min_pressure=min_pressure,
            drawer=drawer,
            cursor_id=cursor_id,
        )
        hits = [self._record_to_hit(rec) for rec in records]
        next_cursor = self._storage.cursor_after(records[-1]) if len(records) == limit else None
        return MemoryListPage(items=hits, next_cursor_id=next_cursor)

    def list_drawers(self) -> builtins.list[DrawerInfo]:
        """Return all drawer categories with signature counts and avg pressure."""
        return self._storage.list_drawers(user=self._user)

    def current_resolution(
        self,
        observer: str = "principal",
        target: str = "operator",
        domain: str = "*",
    ) -> RelationshipChannelResolution:
        """
        Query the RelationshipChannel resolution matrix (ecosystem / cloud only).

        Thin client over Companion ``GET /api/v1/integrity/profile/`` with
        ``observer``, ``target``, and ``domain`` query params. Returns the
        multidomain channel vector — never a single flat percentage score.

        Requires ``store="cloud"`` or a JWT ``token`` (and optional ``cloud_url``)
        so the SDK can reach the Companion integrity API.
        """
        return self._require_cloud("current_resolution").current_resolution(
            observer=observer,
            target=target,
            domain=domain,
        )

    def relationship_state(
        self,
        source: str,
        target: str,
        at_time: datetime | None = None,
        domain: str | None = None,
    ) -> RelationshipState:
        """
        Point-in-time state of one relationship pair (spec §4.3, ecosystem /
        cloud only).

        Thin client over Companion ``GET /api/v1/pdm/relationships/state/``.
        ``at_time`` omitted means now; ``domain`` omitted means every domain
        (``"*"``). Returns which links were live, which channel measurements
        applied, and — only within the channel's own recency window — the
        current resolution vector; see :class:`RelationshipState` for the
        full shape and why that vector is withheld outside the window.

        Requires ``store="cloud"`` or a JWT ``token`` (and optional
        ``cloud_url``) so the SDK can reach the Companion relationships API.
        """
        return self._require_cloud("relationship_state").relationship_state(
            source,
            target,
            at_time=at_time,
            domain=domain,
        )

    def state_at(
        self,
        field_id: str,
        timestamp: datetime,
        cursor: str | None = None,
        limit: int | None = None,
        envelope: bool = True,
    ) -> FieldStateSnapshot:
        """
        A bounded field's reconciled state at a past moment (ecosystem / cloud only).

        Thin client over Companion ``GET /api/v1/pdm/field-state/``. Returns the
        memberships, relationships and visible entities of ``field_id`` as they
        stood, filtered to what this observer may reveal — there is no
        unfiltered mode. ``timestamp`` must carry a timezone and must not be
        past the server's Now.

        ``envelope=False`` returns the entities page alone; use it when
        following ``entities_next_cursor``.

        Requires ``store="cloud"`` or a JWT ``token`` (and optional ``cloud_url``).
        """
        return self._require_cloud("state_at").state_at(
            field_id,
            timestamp,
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
    ) -> FieldStateSnapshot:
        """
        A bounded field's state now (ecosystem / cloud only).

        Same route as :meth:`state_at` with the moment left out, so the server
        answers from its own clock. Sending ours would name a moment it reads
        as future whenever this machine runs ahead, and be refused for the skew.

        Requires ``store="cloud"`` or a JWT ``token`` (and optional ``cloud_url``).
        """
        return self._require_cloud("current_state").current_state(
            field_id,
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
        cursor: str | None = None,
        limit: int | None = None,
    ) -> Trajectory:
        """
        An ordered sequence of transitions for a field or entity, over
        ``[start, end)`` (spec §7, §3).

        Unlike :meth:`state_at` / :meth:`current_state`, this works against
        either driver: the membership, fact, and link tables it reads already
        exist locally (``storage.field_store.FieldStore``), so a local
        ``Memory`` answers from its own database without needing the cloud.
        A cloud-backed ``Memory`` reaches Companion's own
        ``GET /api/v1/pdm/field-state/trajectory/`` instead — and only that
        path can return ``grant_changed`` / ``projection_recorded`` /
        ``outcome_recorded`` steps; see ``FieldStore.trajectory``'s own
        docstring for why the local table set stops short of those.
        """
        trajectory_fn = getattr(self._storage, "trajectory", None)
        if trajectory_fn is None:
            raise RuntimeError(
                f"{type(self._storage).__name__} does not support "
                "trajectory(). Use Memory(storage=EventfulSQLiteDriver(...)) "
                "or Memory(storage=CloudDriver(...))."
            )
        return trajectory_fn(
            subject_id,
            start,
            end,
            after=cursor,
            limit=limit,
            user=self._user,
        )

    def project(
        self,
        *,
        horizon_days: int | None = None,
        record: bool = False,
    ) -> ProjectionFan:
        """
        The caller's forward fan — spec §7's ``project`` (ecosystem / cloud only).

        Thin client over Companion ``POST /api/v1/pdm/field-state/projection/``.
        Every branch is ``state_type="projected"`` and arrives as a
        :class:`ProjectionFan`, a type unrelated to :class:`FieldStateSnapshot`.

        §7 names ``project(field_id, horizon, constraints)``. There is no
        ``field_id`` here because the fan is built per domain off the
        observer's own channel, not per field, and the server takes none —
        accepting one would mean silently ignoring it. ``horizon_days`` is the
        only constraint the server honours, so it is a keyword rather than a
        dict whose other keys would go nowhere.

        ``record=True`` persists the fan so it can later be settled with
        :meth:`record_outcome`; see :class:`ProjectionFan` for why
        ``projection_ids`` can be empty on a same-day repeat.
        """
        return self._require_cloud("project").project(
            horizon_days=horizon_days, record=record
        )

    def projection(self, projection_id: str) -> RecordedProjection:
        """
        One recorded projection branch, with its outcome once settled
        (ecosystem / cloud only). Someone else's projection reads as not found.
        """
        return self._require_cloud("projection").projection(projection_id)

    def record_outcome(
        self,
        projection_id: str,
        observed_at: datetime | str,
        connection_geometry: str,
        meaning_propagation: str,
        model_update: str = "",
    ) -> RecordedProjection:
        """
        Settle a recorded projection against what actually happened (spec
        §13, ecosystem / cloud only).

        ``connection_geometry`` and ``meaning_propagation`` are each
        ``"correct"``, ``"partial"`` or ``"incorrect"``. ``timing`` is not a
        parameter: the server derives early / within / late from
        ``observed_at`` against the projection's own window.

        A projection settles once: a second outcome raises
        ``CloudConflictError`` (``error_code="ALREADY_SETTLED"``), one observed
        before the projection was made raises ``CloudStorageError`` with
        ``status_code=422``, and an unknown or foreign id raises
        ``CloudNotFoundError``.
        """
        return self._require_cloud("record_outcome").record_outcome(
            projection_id,
            observed_at=observed_at,
            connection_geometry=connection_geometry,
            meaning_propagation=meaning_propagation,
            model_update=model_update,
        )

    def count(self) -> int:
        """Return total number of memories for this user."""
        return self._storage.count(user=self._user)

    def close(self) -> None:
        """Release storage connections. Call when done with the Memory instance."""
        self._storage.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _build_signature_record(
        self,
        text: str,
        *,
        source: str = "manual",
        tags: builtins.list[str] | None = None,
        p_magnitude: float = 50.0,
        t_persistence: float = 30.0,
        drawer: str = "general",
        regime: str = "neutral",
        phase_privilege: float = 1.0,
        deadline: datetime | None = None,
        event_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
        shape: str | None = None,
        idempotency_key: str | None = None,
    ) -> SignatureRecord:
        resolved_tags = tags or []
        domain = infer_domain(resolved_tags)
        meta = self._metadata_with_shape(text, resolved_tags, metadata, shape)
        resolved_shape = resolve_memory_shape(meta, resolved_tags, text)
        # Shape half-life must not sit behind a longer grace window (e.g. default
        # t_persistence=30 would block ephemeral 2h decay for a month).
        resolved_t = persistence_for_shape(t_persistence, resolved_shape)
        eff_spike = calculate_effective_spike(p_magnitude, resolved_t, phase_privilege)

        # Companion parity: a future deadline without event_at still needs an
        # event timestamp for temporal-window recall.
        resolved_event = event_at
        if resolved_event is None and deadline is not None:
            resolved_event = deadline

        return SignatureRecord(
            user=self._user,
            compressed_fact=text,
            source=source,
            p_magnitude=p_magnitude,
            t_persistence=resolved_t,
            phase_privilege=phase_privilege,
            effective_spike=eff_spike,
            intent_tags=resolved_tags,
            question_regime=regime,
            domain=domain,
            drawer_domain=drawer,
            decay_rate=0.9,
            t_deadline=deadline,
            t_event_at=resolved_event,
            metadata=meta,
            idempotency_key=idempotency_key.strip() if idempotency_key else None,
        )

    @staticmethod
    def _validate_shape(shape: str) -> str:
        if shape not in SHAPE_HALF_LIVES:
            allowed = ", ".join(sorted(SHAPE_HALF_LIVES))
            raise ValueError(f"Unknown memory shape '{shape}'. Expected one of: {allowed}")
        return shape

    @classmethod
    def _metadata_with_shape(
        cls,
        text: str,
        tags: builtins.list[str],
        metadata: dict[str, Any] | None,
        shape: str | None,
    ) -> dict[str, Any]:
        """Merge explicit/inferred shape into metadata under ``memory_shape``."""
        meta = dict(metadata or {})
        if shape is not None:
            meta[MEMORY_SHAPE_KEY] = cls._validate_shape(shape)
        elif MEMORY_SHAPE_KEY not in meta:
            inferred = infer_shape(tags, text)
            if inferred is not None:
                meta[MEMORY_SHAPE_KEY] = inferred
        elif meta.get(MEMORY_SHAPE_KEY) is not None:
            cls._validate_shape(str(meta[MEMORY_SHAPE_KEY]))
        return meta

    def _build_update_fields(
        self,
        rec: SignatureRecord,
        *,
        text: str | None = None,
        tags: builtins.list[str] | None = None,
        p_magnitude: float | None = None,
        t_persistence: float | None = None,
        drawer: str | None = None,
        regime: str | None = None,
        source: str | None = None,
        metadata: dict[str, Any] | None = None,
        shape: str | None = None,
        deadline: datetime | None = None,
        event_at: datetime | None = None,
        extra_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        refused = sorted(_WRITER_OWNED_FIELDS & set(extra_fields or {}))
        if p_magnitude is not None:
            refused.insert(0, "p_magnitude")
        if refused:
            raise ValueError(
                f"update() cannot set {', '.join(refused)}: P is written only at ingest, "
                "verdict counts only at validate, the use clock only at touch "
                "(PDM v1.9 change 3). Save a new memory to state a new pressure."
            )
        fields: dict[str, Any] = dict(extra_fields or {})
        if text is not None:
            if not text.strip():
                raise ValueError("Memory text cannot be empty.")
            from pdm_memory.storage.schema import encode_compressed_fact

            trimmed = require_text_fits(text)
            store_raw = getattr(self._storage, "store_raw", True)
            stored, text_hash = encode_compressed_fact(trimmed, store_raw=store_raw)
            fields["compressed_fact"] = stored
            fields["compressed_fact_hash"] = text_hash
        if tags is not None:
            fields["intent_tags"] = tags
            fields["domain"] = infer_domain(tags)
        if t_persistence is not None:
            fields["t_persistence"] = t_persistence
        if drawer is not None:
            fields["drawer_domain"] = drawer
        if regime is not None:
            fields["question_regime"] = regime
        if source is not None:
            fields["source"] = source
        if metadata is not None or shape is not None:
            merged = {**(rec.metadata or {}), **(metadata or {})}
            if shape is not None:
                merged[MEMORY_SHAPE_KEY] = self._validate_shape(shape)
            elif MEMORY_SHAPE_KEY in merged and merged[MEMORY_SHAPE_KEY] is not None:
                self._validate_shape(str(merged[MEMORY_SHAPE_KEY]))
            fields["metadata"] = merged
            resolved_shape = resolve_memory_shape(
                merged,
                tags if tags is not None else rec.intent_tags,
                text if text is not None else rec.compressed_fact,
            )
            current_t = fields.get("t_persistence", rec.t_persistence)
            clamped_t = persistence_for_shape(current_t, resolved_shape)
            if clamped_t != current_t:
                fields["t_persistence"] = clamped_t
        if deadline is not None:
            fields["t_deadline"] = deadline
        if event_at is not None:
            fields["t_event_at"] = event_at
        elif deadline is not None and (
            rec.t_event_at is None or _utc(rec.t_event_at) == _utc(rec.t_deadline)
        ):
            # Same backfill rule as save(): the deadline is the event date unless
            # another was given, so a date save() filled in moves with it.
            fields["t_event_at"] = deadline

        if any(key in fields for key in ("t_persistence", "phase_privilege")):
            new_p = rec.p_magnitude
            new_t = fields.get("t_persistence", rec.t_persistence)
            new_phase = fields.get("phase_privilege", rec.phase_privilege)
            fields["effective_spike"] = calculate_effective_spike(new_p, new_t, new_phase)
        return fields

    def _normalize_batch_update_fields(
        self,
        rec: SignatureRecord,
        raw_fields: dict[str, Any],
    ) -> dict[str, Any]:
        fields = dict(raw_fields)
        text = fields.pop("text", None)
        if text is None and "compressed_fact" in fields:
            text = fields.pop("compressed_fact")

        tags = fields.pop("tags", None)
        if tags is None and "intent_tags" in fields:
            tags = fields.pop("intent_tags")

        drawer = fields.pop("drawer", None)
        if drawer is None and "drawer_domain" in fields:
            drawer = fields.pop("drawer_domain")

        regime = fields.pop("regime", None)
        if regime is None and "question_regime" in fields:
            regime = fields.pop("question_regime")

        deadline = fields.pop("deadline", None)
        if deadline is None and "t_deadline" in fields:
            deadline = fields.pop("t_deadline")

        event_at = fields.pop("event_at", None)
        if event_at is None and "t_event_at" in fields:
            event_at = fields.pop("t_event_at")

        source = fields.pop("source", None) if "source" in fields else None
        metadata = fields.pop("metadata", None) if "metadata" in fields else None
        shape = fields.pop("shape", None) if "shape" in fields else None

        return self._build_update_fields(
            rec,
            text=text,
            tags=tags,
            p_magnitude=fields.pop("p_magnitude", None),
            t_persistence=fields.pop("t_persistence", None),
            drawer=drawer,
            regime=regime,
            source=source,
            metadata=metadata,
            shape=shape,
            deadline=deadline,
            event_at=event_at,
            extra_fields=fields,
        )

    def _load_recall_candidates(
        self,
        *,
        query: str | None = None,
        min_pressure: float,
        drawer: str | None,
        candidate_limit: int,
        page_size: int,
    ) -> builtins.list[SignatureRecord]:
        """Load recall candidates via keyset pagination instead of one bulk query.

        When ``query`` has tokens, first page with ``tag_any`` prefilter. If that
        yields too few rows, fill remainder from pressure-ordered unfiltered pages.
        """
        if candidate_limit <= 0:
            return []

        page_size = max(1, min(page_size, candidate_limit))
        query_tokens = RetrievalEngine._cue_words(query) if query else []

        def _paginate(tag_any: builtins.list[str] | None) -> builtins.list[SignatureRecord]:
            records: list[SignatureRecord] = []
            cursor_id: str | None = None
            while len(records) < candidate_limit:
                batch_limit = min(page_size, candidate_limit - len(records))
                batch = self._storage.list(
                    user=self._user,
                    limit=batch_limit,
                    min_pressure=min_pressure,
                    drawer=drawer,
                    cursor_id=cursor_id,
                    tag_any=tag_any,
                )
                if not batch:
                    break
                records.extend(batch)
                if len(batch) < batch_limit:
                    break
                cursor_id = self._storage.cursor_after(batch[-1])
            return records

        if not query_tokens:
            return _paginate(None)

        tagged = _paginate(query_tokens)
        # Enough tag hits — prefer them (cheaper + more relevant).
        min_fill = min(candidate_limit, max(50, page_size))
        if len(tagged) >= min_fill:
            return tagged

        # Fallthrough: merge pressure-ordered fill for sparse tag indexes.
        by_id = {rec.id: rec for rec in tagged}
        for rec in _paginate(None):
            if rec.id not in by_id:
                by_id[rec.id] = rec
            if len(by_id) >= candidate_limit:
                break
        merged = list(by_id.values())
        merged.sort(key=lambda r: (r.p_magnitude, r.id), reverse=True)
        return merged[:candidate_limit]

    def _init_storage(
        self,
        store: str,
        token: str | None,
        refresh_token: str | None,
        cloud_url: str,
        store_raw: bool,
    ) -> BaseStorage:
        from pdm_memory.storage.factory import create_storage

        driver = create_storage(
            store,
            user=self._user,
            token=token,
            refresh_token=refresh_token,
            cloud_url=cloud_url,
            store_raw=store_raw,
        )
        if store.strip() == "cloud":
            self._cloud_driver = driver
        return driver

    def _require_cloud(self, operation: str) -> Any:
        """
        The CloudDriver behind this Memory, or a refusal naming what needs one.

        ``operation`` only shapes the message: a caller in local mode should
        learn which call they made needs the ecosystem, not that something
        somewhere did.
        """
        from pdm_memory.storage.cloud_driver import CloudDriver

        if isinstance(self._storage, CloudDriver):
            return self._storage
        if self._cloud_driver is not None and isinstance(
            self._cloud_driver, CloudDriver
        ):
            return self._cloud_driver

        resolved = self._get_cloud_driver(None, None)
        if isinstance(resolved, CloudDriver):
            self._cloud_driver = resolved
            return resolved

        raise RuntimeError(
            f"{operation} requires ecosystem/cloud mode: "
            "Memory(store='cloud', token=...) or Memory(..., token=..., cloud_url=...)."
        )

    def _get_cloud_driver(
        self,
        cloud_url: str | None,
        token: str | None,
    ) -> Any | None:
        own_credentials = cloud_url is None and token is None
        if self._cloud_driver and own_credentials:
            return self._cloud_driver
        resolved_url = cloud_url or self._cloud_url
        resolved_token = token or self._token
        if resolved_token and resolved_url:
            from pdm_memory.auth.jwt_handler import JWTAuth
            from pdm_memory.storage.cloud_driver import CloudDriver
            from pdm_memory.storage.factory import companion_token_refresh_url

            auth = JWTAuth(
                token=resolved_token,
                refresh_token=self._refresh_token,
                refresh_url=companion_token_refresh_url(resolved_url),
            )
            driver = CloudDriver(auth=auth, base_url=resolved_url, user=self._user)
            # Keep the session built from this Memory's own credentials. The
            # server rotates refresh tokens, so a fresh JWTAuth from the first
            # one fails as soon as any earlier call has refreshed.
            if own_credentials:
                self._cloud_driver = driver
            return driver
        return None


def _moment(rec: SignatureRecord) -> datetime:
    """When a fact last said what it says: its last edit, else when it was written."""
    when = _utc(rec.updated_at or rec.created_at)
    return when if when is not None else datetime.now(tz=timezone.utc)


def _item_text(item: dict[str, Any]) -> str:
    """The text of a batch item as :meth:`Memory.save` keeps it."""
    return str(item.get("text") or item.get("compressed_fact") or "").strip()


def _resume(token: str | None) -> tuple[datetime | None, str | None, str | None]:
    """``(as_of, phase, where it stopped)`` from a continuation this memory wrote."""
    if not token:
        return None, None, None
    as_of, _, rest = token.partition("|")
    phase, _, last = rest.partition("|")
    try:
        parsed = datetime.fromisoformat(as_of)
    except ValueError:
        parsed = None
    if parsed is None or phase not in ("N", "I", "X", "T", "F", "P", "W", "L") or not last:
        raise ValueError("Not a continuation this memory wrote.")
    return parsed, phase, last


def _support_doubted(support: SignatureRecord | None, link: LinkRow) -> bool:
    """Something rested on is REOPENED, or its V fell below the V on the link."""
    if support is None:
        return False
    if support.validation_status == REOPENED:
        return True
    v = calculate_v(support.validation_prediction_correct, support.validation_prediction_total)
    return v < link.v_at_write


def _link(pressure_id: str, neighbor: SignatureRecord, kind: str, now: datetime) -> LinkRow:
    return LinkRow(
        pressure_id=pressure_id,
        neighbor_id=neighbor.id,
        kind=kind,
        status_at_write=neighbor.validation_status,
        v_at_write=calculate_v(
            neighbor.validation_prediction_correct, neighbor.validation_prediction_total
        ),
        written_at=now,
    )


def _warn_reinforce(where: str) -> None:
    warnings.warn(
        f"{where}(reinforce=True) is deprecated: retrieve writes nothing. "
        "Call Memory.touch() with the ids you used.",
        DeprecationWarning,
        stacklevel=3,
    )
