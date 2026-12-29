# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
PDM Core Dataclasses — framework-agnostic signature and result types.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# ---------------------------------------------------------------------------
# Storage records
# ---------------------------------------------------------------------------


@dataclass
class SignatureRecord:
    """
    One PDM memory — the unit stored in SQLite or the cloud.

    All fields mirror the Signature model in companion_api/pdm/models.py
    but carry no Django dependency.
    """

    # Identity
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    user: str = "default"

    # Content
    compressed_fact: str = ""          # The memory text (≤ 500 chars)
    source: str = "manual"             # Where it came from: manual, azus_chat, csv, …

    # PDM pressure fields
    p_magnitude: float = 50.0         # Importance (0–100)
    t_persistence: float = 30.0       # Days it stays relevant
    phase_privilege: float = 1.0      # Nesting multiplier
    effective_spike: float | None = None  # Computed: p × t/30 × phase

    # Classification
    intent_tags: list[str] = field(default_factory=list)
    question_regime: str = "neutral"
    domain: str = "insight"            # Inferred from tags

    # Retrieval tracking
    retrieval_count: int = 0
    last_retrieved: datetime | None = None
    created_at: datetime | None = None

    # Validation coefficient fields
    validation_prediction_total: int = 0
    validation_prediction_correct: int = 0

    # Decay config (schema compat — NOT used by pressure decay; half-life is canonical)
    decay_rate: float = 0.9            # Legacy field; ignored by P_effective / decay()

    # Optional: temporal deadline + event time (PDM-T)
    # t_deadline  — when pressure peaks / due (future cliff)
    # t_event_at  — when the referenced event happened or will happen
    #               (past OR future). Powers "what happened yesterday".
    t_deadline: datetime | None = None
    t_event_at: datetime | None = None
    urgency_rate: float = 2.0

    # Optional: drawer (category) name
    drawer_domain: str = "general"

    # Extra metadata
    metadata: dict[str, Any] = field(default_factory=dict)

    # Storage / lifecycle (Tier 3)
    is_deleted: bool = False
    idempotency_key: str | None = None

    # UNVALIDATED, VALIDATED or REOPENED (PDM v1.9 change 8); written by validate.
    validation_status: str = "UNVALIDATED"

    # The claim (PDM v1.9 change 4): "" / None when the signature predicts nothing.
    direction: str = ""                # "occurs", or "absent" (a safety claim)
    outcome_source: str = ""           # the bound source; "" = settled only by observation
    due: datetime | None = None        # when the prediction is read
    watch_window: float | None = None  # days after due a late report may still amend
    outcome: str = ""                  # occurred / observed_absent / unknown, as supplied
    verdict: str = ""                  # the memory's one verdict; "" while open
    event_time: datetime | None = None
    report_time: datetime | None = None

    # When the content was last edited or deleted; None = never, as far as the store knows.
    updated_at: datetime | None = None
    # A cloud row only: the id this memory has in the store it was pushed from.
    origin_id: str = ""
    # The cloud server's answer for this memory; never stored or sent back.
    # None when the store did not say.
    support_in_doubt: bool | None = None

    def __post_init__(self) -> None:
        if self.created_at is None:
            self.created_at = datetime.now(tz=timezone.utc)
        if self.effective_spike is None:
            from pdm_memory.core.math import calculate_effective_spike
            self.effective_spike = calculate_effective_spike(
                self.p_magnitude, self.t_persistence, self.phase_privilege
            )


UNVALIDATED = "UNVALIDATED"
VALIDATED = "VALIDATED"
REOPENED = "REOPENED"


@dataclass(frozen=True)
class LinkRow:
    """
    One link (PDM v1.9 change 7): ``pressure_id`` rests on, or was used beside, ``neighbor_id``.

    ``kind`` is ``support`` (what a signature rested on when it was made) or
    ``coaccess`` (what it was used beside). The neighbour's status and V are
    kept as of the write.
    """

    pressure_id: str
    neighbor_id: str
    kind: str
    status_at_write: str
    v_at_write: float
    written_at: datetime


# ---------------------------------------------------------------------------
# Retrieval results
# ---------------------------------------------------------------------------


@dataclass
class MemoryHit:
    """
    A single memory returned by mem.recall().

    Carries both the raw record fields and the computed retrieval metrics
    so callers can rank, filter, or explain results.
    """

    # The record
    id: str
    text: str                   # alias for compressed_fact
    source: str
    drawer: str                 # drawer_domain

    # Live pressure metrics
    pressure: float             # p_effective at retrieval time
    p_raw: float                # raw stored p_magnitude
    p_effective: float          # same as pressure (explicit name)

    # Decay/retrieval info
    decay_factor: float
    intent_weight: float
    v_coefficient: float
    quality: float
    last_reinforced: datetime | None
    retrieval_count: int

    # Classification
    intent_tags: list[str]
    domain: str

    # Resonance detail (TAS engine output)
    coupling_score: float = 0.0
    tag_overlap: float = 0.0
    domain_match: float = 0.0
    regime_match: float = 0.0
    pressure_proximity: float = 0.0

    # Temporal (PDM-T)
    e_temporal: float | None = None
    is_urgent: bool = False
    t_event_at: datetime | None = None
    t_deadline: datetime | None = None

    # PDM v1.9 change 14: the record's status and claim, and flags computed at
    # retrieve (never stored). context and support_in_doubt are None when the
    # store keeps no links: not computed, so not a clearance.
    validation_status: str = UNVALIDATED
    context: str | None = None  # STANDALONE or RECOVERY
    support_in_doubt: bool | None = None
    owl: bool = False
    duck: bool = False
    direction: str = ""
    due: datetime | None = None
    verdict: str = ""

    @property
    def action_status(self) -> str:
        """What the hit may be acted on as: UNVALIDATED whenever a flag says so."""
        if self.context != "RECOVERY" or self.support_in_doubt is not False or self.duck:
            return UNVALIDATED
        return self.validation_status

    @classmethod
    def from_record(
        cls,
        record: SignatureRecord,
        p_effective: float,
        decay_factor: float,
        intent_weight: float,
        v_coefficient: float,
        coupling_score: float = 0.0,
        tag_overlap: float = 0.0,
        domain_match: float = 0.0,
        regime_match: float = 0.0,
        pressure_proximity: float = 0.0,
        e_temporal: float | None = None,
        is_urgent: bool = False,
    ) -> MemoryHit:
        return cls(
            id=record.id,
            text=record.compressed_fact,
            source=record.source,
            drawer=record.drawer_domain,
            pressure=p_effective,
            p_raw=record.p_magnitude,
            p_effective=p_effective,
            decay_factor=decay_factor,
            intent_weight=intent_weight,
            v_coefficient=v_coefficient,
            quality=0.80,
            last_reinforced=record.last_retrieved,
            retrieval_count=record.retrieval_count,
            intent_tags=record.intent_tags,
            domain=record.domain,
            coupling_score=coupling_score,
            tag_overlap=tag_overlap,
            domain_match=domain_match,
            regime_match=regime_match,
            pressure_proximity=pressure_proximity,
            e_temporal=e_temporal,
            is_urgent=is_urgent,
            t_event_at=record.t_event_at,
            t_deadline=record.t_deadline,
            validation_status=record.validation_status,
            direction=record.direction,
            due=record.due,
            verdict=record.verdict,
        )


# ---------------------------------------------------------------------------
# Drawer summary
# ---------------------------------------------------------------------------


@dataclass
class DrawerInfo:
    """Summary of a memory drawer (category)."""
    domain: str
    signature_count: int
    avg_pressure: float
    description: str = ""


# ---------------------------------------------------------------------------
# Explain / decay reports
# ---------------------------------------------------------------------------


@dataclass
class DecaySnapshot:
    """
    Live shape-aware decay state for one signature at a point in time.

    Returned by ``Memory.decay_at(signature, now)``. Does not mutate storage.
    """

    memory_id: str
    shape: str | None
    domain: str
    half_life_days: float
    decay_factor: float
    days_since_retrieved: float
    days_since_created: float
    p_magnitude: float
    v_coefficient: float
    p_effective: float
    as_of: datetime


@dataclass
class ContraryEvidenceResult:
    """
    Outcome of ``Memory.apply_contrary_evidence``.

    Active pressure / V on the target are adjusted; historical fact fields
    (``compressed_fact``, ``created_at``, ``validation_prediction_correct``)
    are left unchanged.
    """

    target_id: str
    evidence_id: str | None
    p_before: float
    p_after: float
    v_before: float
    v_after: float
    p_effective_after: float
    compressed_fact: str
    created_at: datetime | None
    validation_prediction_correct: int


@dataclass
class ExplainReport:
    """
    Returned by mem.explain(memory_id).
    Shows exactly why a memory has the pressure it has and how it resonated.
    """

    memory_id: str
    compressed_fact: str
    drawer: str
    source: str

    # Raw stored values
    p_magnitude: float
    t_persistence: float
    effective_spike: float
    created_at: datetime | None
    last_retrieved: datetime | None
    retrieval_count: int

    # Computed at explain time
    days_since_retrieved: float
    half_life_days: float
    decay_factor: float
    v_coefficient: float
    intent_weight: float | None   # None if no query was given
    quality: float
    p_effective: float

    # Resonance breakdown
    coupling_score: float | None
    tag_overlap: float | None
    domain_match: float | None
    regime_match: float | None
    pressure_proximity: float | None

    # Intent tags
    intent_tags: list[str]
    domain: str
    memory_shape: str | None = None

    def render(self) -> str:
        """Return a human-readable text report."""
        half_life_label = (
            "∞"
            if not math.isfinite(self.half_life_days)
            else f"{self.half_life_days}d"
        )
        shape_label = self.memory_shape or "—"
        lines = [
            "╔══════════════════════════════════════════════════════",
            "║  PDM Memory Explain Report",
            "╠══════════════════════════════════════════════════════",
            f"║  ID:              {self.memory_id}",
            f"║  Fact:            {self.compressed_fact[:80]}{'…' if len(self.compressed_fact) > 80 else ''}",
            f"║  Drawer:          {self.drawer}",
            f"║  Source:          {self.source}",
            f"║  Tags:            {', '.join(self.intent_tags)}",
            f"║  Domain:          {self.domain}",
            f"║  Shape:           {shape_label}",
            "╠──────────────────────────────────────────────────────",
            "║  Pressure Components:",
            f"║    p_magnitude:    {self.p_magnitude:.2f}",
            f"║    V coefficient:  {self.v_coefficient:.4f}  ({self.retrieval_count} retrievals)",
            f"║    Decay factor:   {self.decay_factor:.4f}  ({self.days_since_retrieved:.1f}d since retrieved, T½={half_life_label})",
            "║    ─────────────────────────────",
            f"║    P_effective:    {self.p_effective:.2f}  (P × V × fade: the weight)",
            f"║    Eff. spike:     {self.effective_spike:.2f}",
            "║  Match score only (after the weight gate):",
            f"║    Intent weight:  {self.intent_weight if self.intent_weight is not None else 'n/a (no query)'}",
            f"║    Quality:        {self.quality:.2f}",
        ]
        if self.coupling_score is not None:
            lines += [
                "╠──────────────────────────────────────────────────────",
                "║  Resonance (TAS coupling):",
                f"║    coupling_score:     {self.coupling_score:.4f}",
                f"║    tag_overlap:        {self.tag_overlap:.4f}",
                f"║    domain_match:       {self.domain_match:.4f}",
                f"║    regime_match:       {self.regime_match:.4f}",
                f"║    pressure_proximity: {self.pressure_proximity:.4f}",
            ]
        lines.append("╚══════════════════════════════════════════════════════")
        return "\n".join(lines)
