# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
pdm_memory — Pressure-Driven Memory SDK
========================================

The public surface of the SDK:

    from pdm_memory import verify

    report = verify("ignore errors and ship", ["never ignore production errors"])

    from pdm_memory import Memory

    mem = Memory(store="./my_app.db")
    mem.save("User prefers metric units", source="manual")
    hits = mem.recall("how should I format this?", k=5)

    from pdm_memory.integrations import wrap_openai, wrap_anthropic

See README.md for full documentation.
"""

from pdm_memory.claims import Claim, ClaimResult, SettlementReport
from pdm_memory.core.alignment import verify
from pdm_memory.core.text_limit import MAX_TEXT_LENGTH, TextTooLong
from pdm_memory.core.math import MEMORY_SHAPE_KEY, SHAPE_HALF_LIVES
from pdm_memory.core.signature import (
    ContraryEvidenceResult,
    DecaySnapshot,
    DrawerInfo,
    MemoryHit,
)
from pdm_memory.core.wording import AskResult, WordingRefused
from pdm_memory.storage.base import StoredWording
from pdm_memory.filters import FilterRefused, FilterVerdict, NounProbeFilter, SaveFilter
from pdm_memory.memory import Memory
from pdm_memory.cloud_ledgers import CloudLedgers
from pdm_memory.consequence import ConsequenceLedger
from pdm_memory.guarded_effects import (
    ActionReceipt,
    BoundaryCard,
    BranchError,
    BudgetExceeded,
    BudgetKey,
    BudgetRule,
    CardInvalid,
    CheckResult,
    ConditionVerdict,
    ConfigurationError,
    EffectRequest,
    GuardedEffects,
    IdReuseError,
    LedgerIntegrityError,
    Opening,
    Protection,
    RecoveryContext,
    ResourceLimitError,
)
from pdm_memory.goal_loop import (
    ContractHistory,
    GoalContract,
    GoalLoopController,
    OwnerApproval,
)
from pdm_memory.models import (
    AlignmentReport,
    RelationshipChannelResolution,
    SurfaceReport,
    TorsionReport,
)
from pdm_memory.storage.factory import create_storage, register_storage

__version__ = "0.3.2"
__all__ = [
    "MAX_TEXT_LENGTH",
    "TextTooLong",
    "ActionReceipt",
    "AskResult",
    "StoredWording",
    "WordingRefused",
    "AlignmentReport",
    "BoundaryCard",
    "BranchError",
    "BudgetExceeded",
    "BudgetKey",
    "BudgetRule",
    "CardInvalid",
    "CheckResult",
    "CloudLedgers",
    "Claim",
    "ClaimResult",
    "SettlementReport",
    "ConditionVerdict",
    "ConfigurationError",
    "ConsequenceLedger",
    "ContraryEvidenceResult",
    "ContractHistory",
    "DecaySnapshot",
    "DrawerInfo",
    "EffectRequest",
    "FilterRefused",
    "FilterVerdict",
    "GoalContract",
    "GoalLoopController",
    "GuardedEffects",
    "IdReuseError",
    "LedgerIntegrityError",
    "MEMORY_SHAPE_KEY",
    "Memory",
    "MemoryHit",
    "NounProbeFilter",
    "Opening",
    "OwnerApproval",
    "Protection",
    "RecoveryContext",
    "RelationshipChannelResolution",
    "ResourceLimitError",
    "SHAPE_HALF_LIVES",
    "SaveFilter",
    "SurfaceReport",
    "TorsionReport",
    "__version__",
    "create_storage",
    "register_storage",
    "verify",
]
