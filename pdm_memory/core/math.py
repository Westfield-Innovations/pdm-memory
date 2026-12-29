# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
PDM Core Math — Pure Python, zero external dependencies.

All formulas are ported faithfully from companion_api/pdm/kernel.py
and companion_api/pdm/models.py.  No Django, no ORM, no Celery.

Formula reference (ONE canonical decay law):
  effective_spike = min(100, P_magnitude × (t_persistence/30) × phase_privilege)
  decay_factor    = 1 - exp(-λ × t)     where λ = ln2 / half_life
  V               = (correct + 1) / (total + 2)   [Laplace smoothing]
  weight          = P × V × (1 - decay_factor)        [PDM v1.9: P_effective]
  match score     = weight × intent_weight × quality × comparator  (after the gate)

  Grace: if days_since_created ≤ t_persistence → decay_factor = 0.
  Surviving fraction = (1 - decay_factor) = exp(-λ × t).
  Half-life clock: memory_shape overrides domain when set; structural shape → T½ = ∞.
  The clock runs from the later of created_at and last_retrieved.

  Legacy power-law (p × decay_rate^days) is REMOVED — it double-penalized recall.
"""

from __future__ import annotations

import math
import warnings
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:
    from pdm_memory.core.signature import SignatureRecord

# ---------------------------------------------------------------------------
# Domain half-lives (ported from kernel.py DOMAIN_HALF_LIVES)
# ---------------------------------------------------------------------------

DOMAIN_HALF_LIVES: dict[str, float] = {
    "market_signal": 1.0,    # 1 day
    "pattern": 14.0,         # 2 weeks
    "structural": 90.0,      # 3 months
    "core_fact": 365.0,      # 1 year
    "reminder": 7.0,         # 1 week
    "insight": 30.0,         # 1 month
    "warning": 3.0,          # 3 days
}

DEFAULT_HALF_LIFE: float = 30.0

# ---------------------------------------------------------------------------
# Memory-shape half-lives (orthogonal to domain; shape wins when present)
# ---------------------------------------------------------------------------

MEMORY_SHAPE_KEY: str = "memory_shape"

SHAPE_HALF_LIVES: dict[str, float] = {
    "ephemeral": 2.0 / 24.0,  # 2 hours
    "behavioral": 90.0,       # 90 days
    "structural": math.inf,   # zero decay
}

# Pressure constants. The spec states pressure as a fraction of full (0–1);
# this module keeps 0–100, so every threshold is the spec value × 100.
P_MAX: float = 100.0
P_FLOOR: float = 0.0
FULL_SCALE: float = P_MAX

# Default weight gate (min_P): 30 = 0.3 of full.
DEFAULT_MIN_P: float = 30.0
# Lowest a search may lower the gate without naming an area: 10 = 0.1 of full.
SEARCH_FLOOR: float = 0.1 * FULL_SCALE

# Kept for SignatureRecord/schema backward-compat only — NOT used by pressure decay.
DEFAULT_DECAY_RATE: float = 0.9



def calculate_effective_spike(
    p_magnitude: float,
    t_persistence: float,
    phase_privilege: float = 1.0,
) -> float:
    """
    Calculate effective_spike = p_magnitude × (t_persistence / 30) × phase_privilege.
    Capped at 100.

    Args:
        p_magnitude:    Raw pressure (0–100).
        t_persistence:  How many days the memory stays relevant.
        phase_privilege: Nesting/context multiplier, typically 1.0.

    Returns:
        effective_spike in [0, 100].
    """
    raw = p_magnitude * (t_persistence / 30.0) * phase_privilege
    return min(P_MAX, max(P_FLOOR, raw))


def resolve_half_life(
    domain: str | None,
    shape: str | None = None,
) -> float:
    """
    Resolve the decay half-life in days.

    ``shape`` (ephemeral / behavioral / structural) overrides ``domain`` when
    recognised. Otherwise falls back to ``DOMAIN_HALF_LIVES`` / default.
    """
    if shape and shape in SHAPE_HALF_LIVES:
        return SHAPE_HALF_LIVES[shape]
    if not domain:
        return DEFAULT_HALF_LIFE
    return DOMAIN_HALF_LIVES.get(domain, DEFAULT_HALF_LIFE)


def calculate_decay_factor(
    days_since_retrieved: float,
    half_life: float = DEFAULT_HALF_LIFE,
    *,
    days_since_created: float | None = None,
    t_persistence: float = 0.0,
) -> float:
    """
    Canonical exponential decay factor based on time since last retrieval.

    decay_factor = 1 - exp(-λ × t)   where λ = ln2 / half_life

    Grace window: if ``days_since_created`` is provided and
    ``days_since_created <= t_persistence``, returns 0.0 (no decay yet).

    Infinite (or non-positive) half-life → 0.0 (no temporal decay).
    Sub-day half-lives (e.g. ephemeral 2h) are supported as-is.

    A decay_factor close to 0 means the memory is fresh (little decay).
    A decay_factor close to 1 means the memory is very stale.
    """
    if days_since_created is not None and days_since_created <= max(0.0, t_persistence):
        return 0.0

    if not math.isfinite(half_life) or half_life <= 0.0:
        return 0.0

    days = max(0.0, float(days_since_retrieved))
    lam = math.log(2) / float(half_life)
    return 1.0 - math.exp(-lam * days)


def calculate_v(correct: int, total: int) -> float:
    """
    Validation Coefficient with Laplace smoothing.
    V = (correct + 1) / (total + 2)

    0.5 with no history; approaches 1.0 when always correct, 0 when always wrong.

    Args:
        correct: Number of correct predictions.
        total:   Total predictions made.

    Returns:
        V between 0 and 1.
    """
    return round((correct + 1) / (total + 2), 6)


def calculate_intent_weight(
    intent_tags: list[str],
    query: str | None = None,
) -> float:
    """
    Intent match weight: 0.8 base + 0.2 boost proportional to tag-query overlap.

    Args:
        intent_tags: Tags associated with the memory.
        query:       The recall query string.

    Returns:
        Weight in [0.8, 1.0] — 1.0 when query is absent or all tags match.
    """
    if not query or not intent_tags:
        return 1.0
    query_lower = query.lower()
    matches = sum(1 for tag in intent_tags if tag.lower() in query_lower)
    return round(0.8 + 0.2 * (matches / len(intent_tags)), 6)


def calculate_p_effective(
    p_magnitude: float,
    v: float = 0.75,
    decay_factor: float = 0.0,
    intent_weight: float = 1.0,
    quality: float = 0.80,
    comparator: float = 1.0,
) -> float:
    """
    Match-score pressure: the weight times the retrieve-time modifiers.

    P_eff = P_magnitude × V × (1 - decay_factor) × intent_weight × quality × comparator

    Not the weight: the weight gate reads :func:`calculate_weight`, and these
    modifiers apply only after it (PDM v1.9 change 2).

    Args:
        p_magnitude:  Raw stored pressure (0–100).
        v:            Validation coefficient (Laplace, between 0 and 1).
        decay_factor: Exponential decay (0=fresh, 1=fully decayed).
        intent_weight: Tag-query match weight (0.8–1.0).
        quality:      Signal quality score (0–1), default 0.80.
        comparator:   Optional UCA-style proxy multiplier (0.85–1.15).

    Returns:
        P_effective in [0, 100].
    """
    p_eff = (
        p_magnitude
        * v
        * (1.0 - decay_factor)
        * intent_weight
        * quality
        * comparator
    )
    return round(min(P_MAX, max(P_FLOOR, p_eff)), 6)


def calculate_weight(p_magnitude: float, v: float, decay_factor: float) -> float:
    """Weight (PDM v1.9 change 2): ``P × V × (1 - decay_factor)``, 0–100. V applies once."""
    return round(min(P_MAX, max(P_FLOOR, p_magnitude * v * (1.0 - decay_factor))), 6)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _days(later: datetime, earlier: datetime | None) -> float:
    if earlier is None:
        return 0.0
    return max(0.0, (_aware(later) - _aware(earlier)).total_seconds() / 86400.0)


def disuse_clock(rec: SignatureRecord) -> datetime | None:
    """Where disuse decay starts: the later of ``created_at`` and ``last_retrieved``."""
    created, used = rec.created_at, rec.last_retrieved
    if used is None or (created is not None and _aware(created) >= _aware(used)):
        return created
    return used


def weight_of(rec: SignatureRecord, as_of: datetime) -> tuple[float, float, float]:
    """``(weight, V, decay_factor)`` of *rec* at *as_of*."""
    clock = disuse_clock(rec)
    half_life = half_life_for_signature(
        rec.domain,
        intent_tags=rec.intent_tags,
        metadata=rec.metadata,
        text=rec.compressed_fact,
    )
    decay = calculate_decay_factor(
        _days(as_of, clock),
        half_life,
        days_since_created=_days(as_of, rec.created_at),
        t_persistence=rec.t_persistence,
    )
    v = calculate_v(rec.validation_prediction_correct, rec.validation_prediction_total)
    return calculate_weight(rec.p_magnitude, v, decay), v, decay


# ---------------------------------------------------------------------------
# Maintenance projection of stored pressure (same half-life law as P_effective)
# ---------------------------------------------------------------------------


def calculate_half_life_pressure(
    p_magnitude: float,
    days_since_retrieved: float,
    half_life: float,
    t_persistence: float,
    phase_privilege: float = 1.0,
    *,
    days_since_created: float | None = None,
) -> tuple[float, float]:
    """
    Project stored pressure after canonical half-life decay.

    Uses the SAME law as live scoring:
        new_p = p_magnitude × (1 - decay_factor) = p_magnitude × exp(-λ × t)

    Prefer deleting by live ``P_effective`` over rewriting ``p_magnitude``.
    This helper exists for maintenance tooling / tests that need a projected P.

    Returns:
        Tuple (projected_p_magnitude, new_effective_spike).
    """
    created_days = (
        days_since_created
        if days_since_created is not None
        else days_since_retrieved
    )
    decay = calculate_decay_factor(
        days_since_retrieved,
        half_life,
        days_since_created=created_days,
        t_persistence=t_persistence,
    )
    new_p = max(P_FLOOR, min(P_MAX, p_magnitude * (1.0 - decay)))
    new_spike = calculate_effective_spike(new_p, t_persistence, phase_privilege)
    return round(new_p, 6), round(new_spike, 6)


def calculate_incremental_decay(
    p_magnitude: float,
    days_elapsed: float,
    t_persistence: float,
    phase_privilege: float = 1.0,
    decay_per_day: float = DEFAULT_DECAY_RATE,
    half_life: float = DEFAULT_HALF_LIFE,
) -> tuple[float, float]:
    """
    DEPRECATED alias for :func:`calculate_half_life_pressure`.

    The old power-law ``p × decay_per_day^days`` double-counted with live
    half-life scoring and is no longer applied. ``decay_per_day`` is ignored.
    """
    warnings.warn(
        "calculate_incremental_decay is deprecated; use calculate_half_life_pressure "
        "(canonical domain half-life). decay_per_day is ignored.",
        DeprecationWarning,
        stacklevel=2,
    )
    return calculate_half_life_pressure(
        p_magnitude=p_magnitude,
        days_since_retrieved=max(0.0, days_elapsed - max(0.0, t_persistence)),
        half_life=half_life,
        t_persistence=t_persistence,
        phase_privilege=phase_privilege,
        days_since_created=days_elapsed,
    )


# ---------------------------------------------------------------------------
# Task 1.3: Temporal geometry (PDM-T), ported from models.py
# ---------------------------------------------------------------------------


def calculate_temporal_geometry(
    c_base: float,
    s_base: float,
    p_base: float,          # p_magnitude / 100.0
    urgency_rate: float,
    t_remaining_days: float,
    persist_days: float,
    decay_rate: float = 0.05,
    temporal_weight: float = 1.0,
) -> dict:
    """
    PDM-T Temporal Deformation Geometry.

    Pre-deadline:
        C_T = c_base × (1 + persist / T_remaining)
        S_T = s_base / (1 + urgency_rate × (1 - T_remaining / persist))
        P_T = p_base × urgency_rate^(1 / T_remaining_days)
        E_T = C_T × transmission × P_T   (normalized via asymptotic scaling)

    Post-deadline:
        E_T = 0, weight = temporal_weight × (1 − decay_rate)^days_past.
        The weight is a function of days_past alone, so repeated calls with
        the same ``now`` agree however often they run.

    Args:
        c_base:          Initial curvature (0–1).
        s_base:          Initial membrane thickness (0–1).
        p_base:          Normalized pressure (p_magnitude / 100).
        urgency_rate:    Pressure multiplier ramp (1–10).
        t_remaining_days: Days to deadline (negative = past deadline).
        persist_days:    t_persistence value.
        decay_rate:      Post-deadline fade rate per day.
        temporal_weight: Base weight the post-deadline fade starts from
                         (default 1.0). Pass the base, not a weight this
                         function returned earlier: feeding the result back
                         compounds the fade on every call.

    Returns:
        dict with keys: c_temporal, s_temporal, p_temporal, e_temporal,
                        is_urgent, temporal_weight, status.
    """
    if t_remaining_days <= 0:
        days_past = abs(t_remaining_days)
        new_weight = temporal_weight * (1 - decay_rate) ** days_past
        return {
            "c_temporal": 0.0,
            "s_temporal": 1.0,
            "p_temporal": 0.0,
            "e_temporal": 0.0,
            "is_urgent": False,
            "temporal_weight": max(0.0, new_weight),
            "status": "EXPIRED",
        }

    t_rem = max(0.1, t_remaining_days)
    persist = max(1.0, persist_days)

    c_t = min(5.0, c_base * (1 + persist / t_rem))
    time_factor = max(0.0, min(1.0, 1 - (t_rem / persist)))
    s_t = max(0.01, s_base / (1 + urgency_rate * time_factor))
    p_t = min(10.0, p_base * (urgency_rate ** (1 / t_rem)))

    transmission = 1.0 / s_t
    raw_e_t = c_t * transmission * p_t
    e_t = min(1.0, max(0.0, raw_e_t / (raw_e_t + 10.0)))

    return {
        "c_temporal": round(c_t, 4),
        "s_temporal": round(s_t, 4),
        "p_temporal": round(p_t, 4),
        "e_temporal": round(e_t, 4),
        "is_urgent": e_t > 0.75,
        "temporal_weight": temporal_weight,
        "status": "URGENT" if e_t > 0.75 else "ACTIVE",
    }


# ---------------------------------------------------------------------------
# Domain / regime / shape inference helpers (ported from kernel.py + TAS engine)
# ---------------------------------------------------------------------------


def infer_domain(tags: list[str]) -> str:
    """Infer memory domain from intent tags."""
    if not tags:
        return "insight"
    tag_str = " ".join(tags).lower()
    if any(k in tag_str for k in ["market", "signal", "price", "trade", "stock"]):
        return "market_signal"
    if any(k in tag_str for k in ["pattern", "historical", "analogue"]):
        return "pattern"
    if any(k in tag_str for k in ["structure", "structural", "model"]):
        return "structural"
    if any(k in tag_str for k in ["remind", "deadline", "due", "by "]):
        return "reminder"
    if any(k in tag_str for k in ["warning", "risk", "danger"]):
        return "warning"
    if any(k in tag_str for k in ["fact", "law", "rule", "principle"]):
        return "core_fact"
    return "insight"


def infer_regime(tags: list[str]) -> str:
    """Infer question regime from intent tags."""
    tag_str = " ".join(tags).lower()
    if any(k in tag_str for k in ["trade", "stock", "market", "price"]):
        return "trading"
    if any(k in tag_str for k in ["code", "engineer", "deploy", "bug", "api"]):
        return "engineering"
    if any(k in tag_str for k in ["personal", "health", "family"]):
        return "personal"
    if any(k in tag_str for k in ["patent", "ip", "monetize", "license"]):
        return "ip_monetize"
    return "neutral"


# Tags that state how long a fact lasts. A topic word, such as "status", does not.
SHAPE_TAGS: dict[str, str] = {
    "ephemeral": "ephemeral",
    "temporary": "ephemeral",
    "behavioral": "behavioral",
    "habit": "behavioral",
    "structural": "structural",
}


def infer_shape(tags: list[str] | None = None, text: str = "") -> str | None:
    """
    The memory shape that a tag states: ``ephemeral`` / ``behavioral`` /
    ``structural``, or ``None`` (caller then uses domain half-life).

    Only a whole tag counts. *text* is accepted for older callers and never
    decides: one word in it says nothing about how long the fact lasts.
    """
    stated = {SHAPE_TAGS.get(str(tag).strip().lower()) for tag in tags or []}
    return next((shape for shape in ("ephemeral", "behavioral", "structural") if shape in stated), None)


def persistence_for_shape(t_persistence: float, shape: str | None) -> float:
    """Keep shape half-lives usable despite the default 30-day grace window."""
    half_life = SHAPE_HALF_LIVES.get(shape) if shape else None
    if half_life is None or not math.isfinite(half_life):
        return t_persistence
    if shape == "ephemeral":
        # Status-like memories must start decaying immediately; a grace equal
        # to T½ would push the first half-life out to ~4 hours.
        return 0.0
    return min(float(t_persistence), float(half_life))


def resolve_memory_shape(
    metadata: Mapping[str, Any] | None = None,
    tags: list[str] | None = None,
    text: str = "",
) -> str | None:
    """
    Resolve memory shape: explicit ``metadata[memory_shape]`` wins, else a tag.

    Unknown explicit values are ignored so callers fall back to domain half-life.
    """
    if metadata:
        raw = metadata.get(MEMORY_SHAPE_KEY)
        if isinstance(raw, str) and raw in SHAPE_HALF_LIVES:
            return raw
    return infer_shape(tags, text)


def half_life_for_signature(
    domain: str | None = None,
    *,
    intent_tags: list[str] | None = None,
    metadata: Mapping[str, Any] | None = None,
    text: str = "",
) -> float:
    """
    Half-life days for a stored signature: shape overrides domain when present.
    """
    tags = list(intent_tags or [])
    shape = resolve_memory_shape(metadata, tags, text)
    domain_key = domain or infer_domain(tags)
    return resolve_half_life(domain_key, shape=shape)
