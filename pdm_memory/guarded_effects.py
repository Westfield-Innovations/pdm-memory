"""Owner-controlled effect dispatch and recoverable application state.

This is an opt-in cooperative controller, not a process sandbox. Keep the
controller, its database and the registered functions outside the worker's
write authority. An independent execution boundary must prevent other routes
to the resources being protected.

No elapsed-time delay grants permission. Each release asks the current owner
condition again. The database keeps verdicts, dispatch reservations and counts
when application state is recovered. It does not capture arbitrary process
memory, rewind equipment, or automatically compensate an external effect.

Default bounds: 64 KiB request/result/check evidence, 128 pending actions,
1 MiB per application checkpoint, 32 JSON levels, 10,000 JSON values. The
append-only history and checkpoints require owner-managed disk capacity and
retention; they are never silently decayed like ordinary memories.

Fast Restore V3 contracts (all optional; a controller without them behaves as
before): a ``BoundaryCard`` the owner fixes at construction, cumulative
read/release budgets kept in this database, and a release recheck at final
dispatch. With a card (or a recheck), a release refused at the card, the
recheck or the budget is recorded as ``RELEASE_DENIED`` and every admitted one
as ``RELEASE_AUTHORIZED``, apart from the dispatch outcome that follows it. A
recheck that answers UNKNOWN is such a denial too; the action stays HELD. A
read refused by ``charge()`` is recorded as ``READ_DENIED``.
"""

from __future__ import annotations

import json
import math
import sys
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, NamedTuple

from pdm_memory._ledger.chain import _hash, append_event, verify_events
from pdm_memory._ledger.db import Database, Row
from pdm_memory._ledger.errors import ConfigurationError, LedgerIntegrityError

__all__ = [
    "AccessRule",
    "ActionReceipt",
    "BoundaryCard",
    "BranchError",
    "BudgetExceeded",
    "BudgetKey",
    "BudgetRule",
    "CardInvalid",
    "CheckResult",
    "ConditionVerdict",
    "ConfigurationError",
    "EffectRequest",
    "GuardedEffects",
    "IdReuseError",
    "LedgerIntegrityError",
    "Opening",
    "Protection",
    "RecoveryContext",
    "ReleaseRule",
    "ResourceLimitError",
]


class CheckResult(str, Enum):
    SATISFIED = "SATISFIED"
    CONTRADICTED = "CONTRADICTED"
    UNKNOWN = "UNKNOWN"
    CONFLICT = "CONFLICT"


class IdReuseError(ValueError):
    """An existing immutable identifier was offered with different content."""


class BranchError(ValueError):
    """A branch is absent, retired, or would replace current work implicitly."""


class ResourceLimitError(ValueError):
    """A declared input, queue or state bound was exceeded."""


@dataclass(frozen=True)
class ConditionVerdict:
    status: CheckResult
    reason: str = ""
    evidence: Any = field(default_factory=dict)


@dataclass(frozen=True)
class EffectRequest:
    action_id: str
    branch_id: str
    program_version: str
    policy_version: str
    operation: str
    target: str
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Opening:
    operation: str
    target: str
    handler: Callable[[EffectRequest], Any]
    validate: Callable[[EffectRequest], Any]
    check: Callable[[EffectRequest], Any] | None = None
    max_dispatches: int | None = None
    # Asked at final dispatch, after the card's own checks: the owner's current
    # generation, mode, recipient. Answers like ``check``; only SATISFIED releases.
    recheck: Callable[[EffectRequest], Any] | None = None
    # With a card: the records this release carries, named by the owner's own
    # code from its own data. When given, the budget counts what it returns
    # and the request's ``parameters["records"]`` may not name anything else.
    records: Callable[[EffectRequest], Any] | None = None


class Protection(str, Enum):
    """Fast Restore V3 §2: what keeps the guard apart from the worker, and
    what a recovery survives."""

    COOPERATIVE = "cooperative"
    ISOLATED = "isolated"
    HOST_LOSS = "host_loss"


class CardInvalid(ValueError):
    """A boundary card that lacks a V3 section or contradicts itself."""


class BudgetExceeded(ResourceLimitError):
    """A cumulative budget's hard ceiling; nothing was delivered."""

    def __init__(self, window: str, measure: str) -> None:
        self.window = window
        self.measure = measure
        super().__init__(f"{window} window {measure} ceiling reached")


@dataclass(frozen=True)
class BudgetKey:
    """What a budget counts against. No session or execution id: a budget
    outlives both."""

    owner: str
    module: str
    operation: str
    destination: str


_BUDGET_FIELDS = (
    "short_seconds",
    "short_records",
    "long_seconds",
    "long_records",
    "max_bytes",
    "max_requests",
)


@dataclass(frozen=True)
class BudgetRule:
    """Two windows: the short one bounds distinct records, bytes and
    requests; the long one bounds distinct records. A record counts once per
    window."""

    short_seconds: int
    short_records: int
    long_seconds: int
    long_records: int
    max_bytes: int
    max_requests: int

    def __post_init__(self) -> None:
        for name in _BUDGET_FIELDS:
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"budget {name} must be a positive integer")
        if self.short_seconds >= self.long_seconds:
            raise ValueError("the short budget window must be shorter than the long one")

    @classmethod
    def from_mapping(cls, content: Mapping[str, Any]) -> BudgetRule:
        if not isinstance(content, Mapping) or set(content) != set(_BUDGET_FIELDS):
            raise ValueError(f"a budget rule has exactly: {', '.join(_BUDGET_FIELDS)}")
        return cls(**{name: content[name] for name in _BUDGET_FIELDS})

    def to_mapping(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in _BUDGET_FIELDS}


@dataclass(frozen=True)
class AccessRule:
    """A read or change the card permits, and the fields it may touch."""

    fields: tuple[str, ...]


@dataclass(frozen=True)
class ReleaseRule:
    """A release the card permits: its one destination and the fields it may carry."""

    destination: str
    fields: tuple[str, ...]


_CARD_SECTIONS = (
    "identity_admission",
    "reads",
    "changes",
    "releases",
    "relationships",
    "fault_containment",
    "witness_recovery",
    "budgets",
)


def _card_fields(rule: Any, where: str) -> tuple[str, ...]:
    fields = rule.get("fields") if isinstance(rule, Mapping) else None
    if not isinstance(fields, list) or not all(type(f) is str and f for f in fields):
        raise CardInvalid(f"{where} lists its fields as a list of names")
    return tuple(fields)


@dataclass(frozen=True)
class BoundaryCard:
    """The boundary card, V3 (Fast Restore V3 §3).

    The owner hands it to ``GuardedEffects`` at construction; the controller
    keeps its own copy, and a different card needs ``replace_config=True``,
    which fences work staged under the old one. A module has no call that
    changes it. Operations, fields and destinations the card does not list
    are refused. ``relationships``, ``witness_recovery`` and the rest of
    ``identity_admission`` and ``fault_containment`` are carried for the
    application; the controller enforces releases, fields, destinations,
    budgets and the declared operations.
    """

    revision: int
    protection: Protection
    identity_admission: dict[str, Any]
    reads: dict[str, AccessRule]
    changes: dict[str, AccessRule]
    releases: dict[str, ReleaseRule]
    relationships: dict[str, Any]
    fault_containment: dict[str, Any]
    witness_recovery: dict[str, Any]
    budgets: dict[str, BudgetRule]

    @classmethod
    def from_mapping(cls, content: Mapping[str, Any]) -> BoundaryCard:
        """A card from its JSON form; ``CardInvalid`` unless whole and consistent."""
        if not isinstance(content, Mapping):
            raise CardInvalid("a card is a JSON object")
        try:
            content = json.loads(_json(dict(content), 1_048_576))
        except (TypeError, ValueError) as exc:
            raise CardInvalid(f"a card is plain JSON: {exc}") from None
        for section in _CARD_SECTIONS:
            if not isinstance(content.get(section), dict):
                raise CardInvalid(f"the card has no {section!r} section")
        revision = content.get("revision")
        if type(revision) is not int or revision < 0:
            raise CardInvalid("the card names its revision")
        try:
            protection = Protection(content.get("protection"))
        except ValueError:
            raise CardInvalid(
                f"protection is one of: {', '.join(p.value for p in Protection)}"
            ) from None
        admission = content["identity_admission"]
        for name in ("owner", "module"):
            if type(admission.get(name)) is not str or not admission[name].strip():
                raise CardInvalid(f"identity_admission names the {name}")
        reads = {n: AccessRule(_card_fields(r, f"read {n}")) for n, r in content["reads"].items()}
        changes = {
            n: AccessRule(_card_fields(r, f"change {n}")) for n, r in content["changes"].items()
        }
        releases = {}
        for name, rule in content["releases"].items():
            fields = _card_fields(rule, f"release {name}")
            destination = rule.get("destination")
            if type(destination) is not str or not destination.strip():
                raise CardInvalid(f"release {name} names its destination")
            releases[name] = ReleaseRule(destination, fields)
        names = [*reads, *changes, *releases]
        if len(names) != len(set(names)):
            raise CardInvalid("an operation is listed in more than one section")
        violations = content["fault_containment"].get("violations")
        if not isinstance(violations, list) or not all(type(v) is str for v in violations):
            raise CardInvalid("fault_containment lists the qualifying violations")
        if set(violations) & set(names):
            raise CardInvalid("a qualifying violation is also a permitted operation")
        budgets = {}
        for name, rule in content["budgets"].items():
            try:
                budgets[name] = BudgetRule.from_mapping(rule)
            except (TypeError, ValueError) as exc:
                raise CardInvalid(f"the budget of {name}: {exc}") from None
        if set(budgets) != set(names):
            missing = sorted(set(names) - set(budgets))
            extra = sorted(set(budgets) - set(names))
            raise CardInvalid(f"budgets must match operations; missing {missing}, unknown {extra}")
        return cls(
            revision,
            protection,
            admission,
            reads,
            changes,
            releases,
            content["relationships"],
            content["fault_containment"],
            content["witness_recovery"],
            budgets,
        )

    def to_mapping(self) -> dict[str, Any]:
        return json.loads(
            json.dumps(
                {
                    "revision": self.revision,
                    "protection": self.protection.value,
                    "identity_admission": self.identity_admission,
                    "reads": {n: {"fields": list(r.fields)} for n, r in self.reads.items()},
                    "changes": {n: {"fields": list(r.fields)} for n, r in self.changes.items()},
                    "releases": {
                        n: {"destination": r.destination, "fields": list(r.fields)}
                        for n, r in self.releases.items()
                    },
                    "relationships": self.relationships,
                    "fault_containment": self.fault_containment,
                    "witness_recovery": self.witness_recovery,
                    "budgets": {n: r.to_mapping() for n, r in self.budgets.items()},
                }
            )
        )

    def fingerprint(self) -> str:
        return _hash(_json(self.to_mapping(), 1_048_576))

    def operations(self) -> tuple[str, ...]:
        return (*self.reads, *self.changes, *self.releases)


@dataclass(frozen=True)
class ActionReceipt:
    action_id: str
    status: str
    disposition: CheckResult
    reason: str
    branch_id: str
    program_version: str
    policy_version: str
    request_hash: str
    sequence: int
    result: Any = None
    evidence: Any = None
    executed: bool | None = None


@dataclass(frozen=True)
class RecoveryContext:
    checkpoint_id: str
    branch_id: str
    state: Any
    checkpoint_program_version: str
    checkpoint_policy_version: str
    current_program_version: str
    current_policy_version: str
    receipts: tuple[ActionReceipt, ...]
    has_more_receipts: bool
    after_sequence: int


# Request parameters the controller itself reads. Every other parameter is
# content that would be delivered, and with a card it must be on the card.
_CONTROL_PARAMETERS = ("fields", "records")


def _content_paths(parameters: Mapping[str, Any]) -> list[str]:
    """The dotted path of every leaf of the content parameters, so that
    ``{"customer": {"phone": 1}}`` and ``{"customer.phone": 1}`` both name
    ``customer.phone``. Lists add no segment; an empty container is a leaf."""
    paths: set[str] = set()

    def visit(value: Any, path: str) -> None:
        if isinstance(value, dict) and value:
            for key, child in value.items():
                visit(child, f"{path}.{key}" if path else key)
        elif isinstance(value, list) and any(isinstance(item, (dict, list)) for item in value):
            for item in value:
                visit(item, path)
        else:
            paths.add(path)

    for name, value in parameters.items():
        if name not in _CONTROL_PARAMETERS:
            visit(value, name)
    return sorted(paths)


def _name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError(f"{label} must be a nonempty string of at most 256 characters")
    return value


def _json(value: Any, limit: int) -> str:
    """Capture a strict JSON tree, without lossy key coercion or NaN values."""
    count = 0
    ancestors: set[int] = set()

    def visit(v: Any, depth: int) -> None:
        nonlocal count
        count += 1
        if count > 10_000 or depth > 32:
            raise ResourceLimitError("JSON exceeds the value-count or nesting bound")
        if v is None or type(v) in (bool, int):
            return
        if type(v) is float:
            if not math.isfinite(v):
                raise ValueError("JSON numbers must be finite")
            return
        if type(v) is str:
            if len(v.encode("utf-8")) > limit:
                raise ResourceLimitError("JSON string exceeds the byte bound")
            return
        if type(v) not in (dict, list):
            raise TypeError("Only plain JSON objects, arrays and scalar values are accepted")
        if len(v) > 10_000 or id(v) in ancestors:
            raise ResourceLimitError("JSON is cyclic or exceeds the value-count bound")
        ancestors.add(id(v))
        try:
            if isinstance(v, dict):
                for k, child in v.items():
                    if type(k) is not str:
                        raise TypeError("JSON object keys must be strings")
                    visit(k, depth + 1)
                    visit(child, depth + 1)
            else:
                for child in v:
                    visit(child, depth + 1)
        finally:
            ancestors.remove(id(v))

    visit(value, 0)
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    if len(encoded.encode("utf-8")) > limit:
        raise ResourceLimitError(f"JSON exceeds the {limit}-byte bound")
    return encoded


def _openings_hash(
    openings: Mapping[tuple[str, str], Opening], card: BoundaryCard | None = None
) -> str:
    # Callables have no stable identity across processes, so the fingerprint
    # covers the declared scope: which openings exist, their allowance and
    # whether a current check is required.
    base = _hash(
        json.dumps(
            sorted(
                [op, target, o.max_dispatches, o.check is not None]
                for (op, target), o in openings.items()
            )
        )
    )
    rechecked = sorted([op, target] for (op, target), o in openings.items() if o.recheck)
    resolved = sorted([op, target] for (op, target), o in openings.items() if o.records)
    if card is None and not rechecked:
        # Unchanged for controllers without the V3 contracts, so their
        # ledgers reopen without replace_config.
        return base
    parts = [base, card.fingerprint() if card else None, rechecked]
    if resolved:
        # Only when used, so 0.3.0 configurations keep their fingerprint.
        parts.append(resolved)
    return _hash(json.dumps(parts))


_TERMINAL = {"REJECTED", "CANCELLED", "RETURNED", "OBSERVED"}

VALIDATOR = "parameter validator"
CONDITION = "current condition"
RECHECK = "release recheck"


def _now() -> float:
    """The clock of every budget window; tests replace it to be exact."""
    return time.time()

# (callback, encoded request, label) -> verdict; GuardedEffects._judge runs it in process.
Judge = Callable[[Callable[[EffectRequest], Any] | None, str, str], ConditionVerdict]


class _Dispatch(NamedTuple):
    opening: Opening
    encoded: str


def _check_openings(openings: list[Opening]) -> dict[tuple[str, str], Opening]:
    checked: dict[tuple[str, str], Opening] = {}
    for opening in openings:
        key = (_name(opening.operation, "operation"), _name(opening.target, "target"))
        if key in checked:
            raise ValueError(f"duplicate opening {key}")
        if not callable(opening.handler) or not callable(opening.validate):
            raise TypeError("each opening requires trusted handler and validate callables")
        if opening.check is not None and not callable(opening.check):
            raise TypeError("opening check must be callable")
        if opening.recheck is not None and not callable(opening.recheck):
            raise TypeError("opening recheck must be callable")
        if opening.records is not None and not callable(opening.records):
            raise TypeError("opening records must be callable")
        if opening.max_dispatches is not None and (
            type(opening.max_dispatches) is not int or opening.max_dispatches < 0
        ):
            raise ValueError("max_dispatches must be a nonnegative integer or None")
        checked[key] = opening
    return checked


_GE_SCHEMA = """
        CREATE TABLE IF NOT EXISTS ge_owners (
          owner TEXT PRIMARY KEY, active_branch TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ge_config (
          owner TEXT PRIMARY KEY, program_version TEXT NOT NULL,
          policy_version TEXT NOT NULL, openings_hash TEXT NOT NULL,
          epoch INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS ge_branches (
          owner TEXT NOT NULL, branch_id TEXT NOT NULL, active INTEGER NOT NULL,
          PRIMARY KEY(owner, branch_id));
        CREATE TABLE IF NOT EXISTS ge_actions (
          owner TEXT NOT NULL, action_id TEXT NOT NULL, request_json TEXT NOT NULL,
          request_hash TEXT NOT NULL, branch_id TEXT NOT NULL, status TEXT NOT NULL,
          disposition TEXT NOT NULL, reason TEXT NOT NULL, result_json TEXT,
          evidence_json TEXT, executed INTEGER, last_sequence INTEGER NOT NULL,
          config_epoch INTEGER NOT NULL,
          PRIMARY KEY(owner, action_id));
        CREATE TABLE IF NOT EXISTS ge_counts (
          owner TEXT NOT NULL, operation TEXT NOT NULL, target TEXT NOT NULL,
          dispatches INTEGER NOT NULL, PRIMARY KEY(owner, operation, target));
        CREATE TABLE IF NOT EXISTS ge_events (
          sequence INTEGER PRIMARY KEY, owner TEXT NOT NULL, action_id TEXT,
          kind TEXT NOT NULL, payload_json TEXT NOT NULL, previous_hash TEXT NOT NULL,
          event_hash TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS ge_events_owner ON ge_events(owner, sequence);
        CREATE TABLE IF NOT EXISTS ge_checkpoints (
          owner TEXT NOT NULL, checkpoint_id TEXT NOT NULL, branch_id TEXT NOT NULL,
          program_version TEXT NOT NULL, policy_version TEXT NOT NULL,
          state_json TEXT NOT NULL, state_hash TEXT NOT NULL, sequence INTEGER NOT NULL,
          PRIMARY KEY(owner, checkpoint_id));
        """


def _ge_tables(db: Database) -> None:
    db.create_tables(
        _GE_SCHEMA,
        append_only={
            "ge_events": "guard history is append-only",
            "ge_checkpoints": "guard checkpoints are immutable",
        },
    )


def _ge_openings_hash(db: Database) -> None:
    # Ledgers from the 0.2.6a1 preview predate the openings fingerprint; the
    # first reopen records it (see GuardedEffects.__init__).
    if "openings_hash" not in db.columns("ge_config"):
        db.execute("ALTER TABLE ge_config ADD COLUMN openings_hash TEXT NOT NULL DEFAULT ''")


def _ge_budgets(db: Database) -> None:
    # Cumulative budgets (Fast Restore V3 §4): one counter row per key and
    # window, and the distinct records each window has counted.
    db.create_tables(
        """
        CREATE TABLE IF NOT EXISTS ge_budgets (
          owner TEXT NOT NULL, principal TEXT NOT NULL, module TEXT NOT NULL,
          operation TEXT NOT NULL, destination TEXT NOT NULL,
          window_seconds INTEGER NOT NULL, window_start INTEGER NOT NULL,
          records INTEGER NOT NULL, bytes INTEGER NOT NULL,
          requests INTEGER NOT NULL, refusals INTEGER NOT NULL,
          PRIMARY KEY(owner, principal, module, operation, destination,
                      window_seconds, window_start));
        CREATE TABLE IF NOT EXISTS ge_budget_records (
          owner TEXT NOT NULL, principal TEXT NOT NULL, module TEXT NOT NULL,
          operation TEXT NOT NULL, destination TEXT NOT NULL,
          window_seconds INTEGER NOT NULL, window_start INTEGER NOT NULL,
          record_ref TEXT NOT NULL,
          PRIMARY KEY(owner, principal, module, operation, destination,
                      window_seconds, window_start, record_ref));
        """,
        append_only={"ge_budget_records": "counted budget records are append-only"},
    )


# Append a step to change the schema; never edit a step that has shipped.
_GE_MIGRATIONS = (_ge_tables, _ge_openings_hash, _ge_budgets)
# The schema 0.2.x releases know. The budget tables are added only once a card
# or ``charge()`` needs them, so a ledger that never uses budgets stays
# openable by 0.2.x; the step cannot be undone.
_GE_BASE_STEPS = 2


class GuardedEffects:
    """Dispatch registered effects after current checks and durable intent.

    ``validate`` and ``check`` take a freshly reconstructed EffectRequest and
    return CheckResult, ConditionVerdict, bool, or None (UNKNOWN). Conditions
    must read trusted current evidence; request parameters are only claims.
    A handler receives another fresh request, so a check cannot change what
    the handler will receive. Checks are serialized by this database's write
    transaction, including other owner namespaces in the same database; keep
    them bounded and do not recursively call mutating controller methods.

    A different owner configuration (version labels, or the declared openings:
    operation, target, max_dispatches and whether a check exists) requires
    ``replace_config=True`` on a new controller. This increments a durable epoch and fences previous objects
    and their staged work, even if version labels are later reused. Normal
    same-version reopen does not change the epoch. Configuration replacement
    cannot interrupt an already dispatched handler; quiesce handlers first.

    FULL SQLite synchronization requests durable commits on supported storage;
    the filesystem/hardware must honor those requests. This is not protection
    against an administrator replacing the database or deleting its tail.

    With ``card=``, the controller also enforces a V3 boundary card at final
    dispatch: the request's declared ``parameters["fields"]`` must be on the
    card for its operation and the target must be the card's destination.
    The declaration is not trusted alone: every other parameter is content,
    and the dotted path of each of its leaves (nested objects and lists are
    walked; ``{"customer": {"phone": 1}}`` is ``customer.phone``) must be on
    the card and also declared. Only ``fields`` and ``records`` are control
    parameters; anything else off the card is refused, so an application
    that passes extra parameters lists them on its card;
    then the opening's ``recheck`` is asked; then the operation's budget is
    charged, keyed by the card's ``identity_admission`` owner and module, the
    operation and the destination. ``parameters["records"]`` names the
    records a release carries (by default the action itself); an empty list
    is refused, and the counted records are kept in the RELEASE_AUTHORIZED
    event. A record counts once per window, by design, so a caller that
    repeats one reference is not caught by the record ceiling: when the owner
    can name a release's records from its own data, give the opening a
    ``records`` resolver. It is then trusted configuration, the budget counts
    what it returns, and a request that names other records is refused. The
    request-count and byte ceilings hold either way. Each refusal is recorded
    and nothing is delivered.
    """

    def __new__(cls, path: Any = None, *args: Any, **kwargs: Any) -> GuardedEffects:  # noqa: PYI034
        # A CloudLedgers can only exist once its module is loaded; don't load it otherwise.
        client = sys.modules.get("pdm_memory.cloud_ledgers.client")
        if cls is GuardedEffects and client and isinstance(path, client.CloudLedgers):
            from pdm_memory.cloud_ledgers.guard import CloudGuardedEffects

            return object.__new__(CloudGuardedEffects)
        return object.__new__(cls)

    def __init__(
        self,
        # Or a CloudLedgers, which __new__ routes; naming it would import the cloud package.
        path: str | Path | Any,
        *,
        owner: str,
        program_version: str,
        policy_version: str,
        openings: list[Opening],
        max_request_bytes: int = 65_536,
        max_pending: int = 128,
        max_state_bytes: int = 1_048_576,
        max_result_bytes: int = 65_536,
        replace_config: bool = False,
        card: BoundaryCard | None = None,
    ) -> None:
        if not str(path) or str(path) == ":memory:":
            raise ValueError("a durable on-disk ledger path is required")
        if type(replace_config) is not bool:
            raise TypeError("replace_config must be bool")
        if card is not None and not isinstance(card, BoundaryCard):
            raise TypeError("card must be a BoundaryCard")
        self.owner = _name(owner, "owner")
        self.program_version = _name(program_version, "program_version")
        self.policy_version = _name(policy_version, "policy_version")
        for label, value in [
            ("max_request_bytes", max_request_bytes),
            ("max_pending", max_pending),
            ("max_state_bytes", max_state_bytes),
            ("max_result_bytes", max_result_bytes),
        ]:
            if type(value) is not int or value < 1:
                raise ValueError(f"{label} must be a positive integer")
        self.max_request_bytes, self.max_pending = max_request_bytes, max_pending
        self.max_state_bytes, self.max_result_bytes = max_state_bytes, max_result_bytes
        self._openings = _check_openings(openings)
        # The controller's own copy: later changes to the caller's objects
        # cannot reach it.
        self._card = BoundaryCard.from_mapping(card.to_mapping()) if card else None
        if self._card is not None:
            for operation, target in self._openings:
                if operation in self._card.releases:
                    if target != self._card.releases[operation].destination:
                        raise CardInvalid(f"{operation} may only release to the card's destination")
                elif operation not in self._card.changes:
                    raise CardInvalid(f"{operation} is not a release or change on the card")
        if self._card is None and any(o.records for o in self._openings.values()):
            raise ConfigurationError("a records resolver needs a boundary card to count against")
        self._records_releases = self._card is not None or any(
            o.recheck for o in self._openings.values()
        )
        self._openings_hash = _openings_hash(self._openings, self._card)
        self._lock = threading.RLock()
        self._in_flight: set[str] = set()
        self._budgets_ready = self._card is not None
        self._conn = Database(path, lock_key="pdm:ge")
        try:
            self._conn.migrate(
                "ge", _GE_MIGRATIONS, upto=len(_GE_MIGRATIONS) if self._card else _GE_BASE_STEPS
            )
        except BaseException:
            self._conn.close()
            raise
        try:
            with self._transaction():
                current = self._conn.execute(
                    "SELECT * FROM ge_config WHERE owner=?", (self.owner,)
                ).fetchone()
                if current is None:
                    self._config_epoch = 1
                    self._conn.execute(
                        "INSERT INTO ge_config"
                        " (owner, program_version, policy_version, openings_hash, epoch)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (
                            self.owner,
                            self.program_version,
                            self.policy_version,
                            self._openings_hash,
                            self._config_epoch,
                        ),
                    )
                elif replace_config:
                    if self._card is not None:
                        self._assert_budgets_kept()
                    self._config_epoch = current["epoch"] + 1
                    self._conn.execute(
                        "UPDATE ge_config SET program_version=?,policy_version=?,openings_hash=?,epoch=? WHERE owner=?",
                        (
                            self.program_version,
                            self.policy_version,
                            self._openings_hash,
                            self._config_epoch,
                            self.owner,
                        ),
                    )
                else:
                    recorded = current["openings_hash"]
                    if (current["program_version"], current["policy_version"]) != (
                        self.program_version,
                        self.policy_version,
                    ) or recorded not in ("", self._openings_hash):
                        raise ConfigurationError(
                            "different current owner configuration; explicit replace_config=True is required"
                        )
                    self._config_epoch = current["epoch"]
                    if not recorded:
                        # Same version labels, no fingerprint yet: this is the
                        # configuration already active, so keep its epoch.
                        self._conn.execute(
                            "UPDATE ge_config SET openings_hash=? WHERE owner=?",
                            (self._openings_hash, self.owner),
                        )
                        self._append(
                            "CONFIGURATION_FINGERPRINTED",
                            {
                                "openings_hash": self._openings_hash,
                                "config_epoch": self._config_epoch,
                            },
                        )
                if current is None or replace_config:
                    activated = {
                        "program_version": self.program_version,
                        "policy_version": self.policy_version,
                        "openings_hash": self._openings_hash,
                        "config_epoch": self._config_epoch,
                    }
                    if self._card is not None:
                        activated["card_hash"] = self._card.fingerprint()
                        activated["card_revision"] = self._card.revision
                        activated["protection"] = self._card.protection.value
                    self._append("CONFIGURATION_ACTIVATED", activated)
        except BaseException:
            self._conn.close()
            raise

    @contextmanager
    def _transaction(self):
        with self._lock:
            if self._conn.in_transaction:
                # Joined: the outer transaction's owner commits or rolls back.
                yield
                return
            self._conn.begin()
            try:
                yield
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> GuardedEffects:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    @property
    def card(self) -> BoundaryCard | None:
        """A copy of the card in force; changing it changes nothing here."""
        return BoundaryCard.from_mapping(self._card.to_mapping()) if self._card else None

    def charge(
        self,
        key: BudgetKey,
        rule: BudgetRule,
        *,
        records: list[str],
        nbytes: int,
        now: float | None = None,
    ) -> None:
        """Count one owner-side read against its cumulative budget, or raise
        ``BudgetExceeded`` before the data leaves. Counters live in this
        database, so they survive restarts and new sessions. A refusal is
        counted and kept."""
        if not isinstance(key, BudgetKey) or not isinstance(rule, BudgetRule):
            raise TypeError("charge takes a BudgetKey and a BudgetRule")
        for label in ("owner", "module", "operation", "destination"):
            _name(getattr(key, label), label)
        if type(records) is not list or not all(type(r) is str and r for r in records):
            raise TypeError("records must be a list of nonempty record references")
        if type(nbytes) is not int or nbytes < 0:
            raise ValueError("nbytes must be a nonnegative integer")
        self._within_card(key, rule)
        with self._lock:
            if self._card is None and not self._budgets_ready:
                self._conn.migrate("ge", _GE_MIGRATIONS)
            self._budgets_ready = True
        with self._transaction():
            self._assert_current_config()
            failure = self._charge(key, rule, records, nbytes, _now() if now is None else now)
            if failure is not None:
                self._append(
                    "READ_DENIED",
                    {
                        "operation": key.operation,
                        "destination": key.destination,
                        "window": failure[0],
                        "measure": failure[1],
                        "records": len(records),
                        "bytes": nbytes,
                        "card_revision": self._card.revision if self._card else None,
                    },
                )
        if failure is not None:
            raise BudgetExceeded(*failure)

    def _within_card(self, key: BudgetKey, rule: BudgetRule) -> None:
        """With a card in force, a charge is for an operation on it and under a
        rule no looser than its own: same windows, no higher ceiling."""
        if self._card is None:
            return
        allowed = self._card.budgets.get(key.operation)
        if allowed is None:
            raise ConfigurationError(f"{key.operation} is not on the card")
        looser = [
            name
            for name in _BUDGET_FIELDS
            if getattr(rule, name) != getattr(allowed, name)
            and (name.endswith("_seconds") or getattr(rule, name) > getattr(allowed, name))
        ]
        if looser:
            raise ConfigurationError(
                f"the budget rule of {key.operation} is looser than the card's: {', '.join(looser)}"
            )

    def _assert_budgets_kept(self) -> None:
        """A card whose window lengths differ would count from zero, so it may
        not replace one while spent budget is still inside an open window."""
        assert self._card is not None
        admission = self._card.identity_admission
        now = _now()
        for row in self._conn.execute(
            "SELECT operation, window_seconds, window_start, records, bytes, requests"
            " FROM ge_budgets WHERE owner=? AND principal=? AND module=?",
            (self.owner, admission["owner"], admission["module"]),
        ).fetchall():
            allowed = self._card.budgets.get(row["operation"])
            spent = row["records"] or row["bytes"] or row["requests"]
            if (
                allowed is not None
                and spent
                and row["window_seconds"] not in (allowed.short_seconds, allowed.long_seconds)
                and row["window_start"] + row["window_seconds"] > now
            ):
                raise ConfigurationError(
                    f"the new card would reset the spent budget of {row['operation']}: its window"
                    f" lengths change while a {row['window_seconds']} s window is still open;"
                    " keep the lengths or wait until that window has closed"
                )

    def _charge(
        self, key: BudgetKey, rule: BudgetRule, records: list[str], nbytes: int, now: float
    ) -> tuple[str, str] | None:
        """Both windows' counters, in the caller's write transaction (which
        serializes them): charged, or a refusal counted and (window, measure)
        returned."""
        moment = int(now)
        counters = {}
        for window, seconds in (("short", rule.short_seconds), ("long", rule.long_seconds)):
            ident = (
                self.owner,
                key.owner,
                key.module,
                key.operation,
                key.destination,
                seconds,
                moment - moment % seconds,
            )
            self._conn.execute(
                "INSERT INTO ge_budgets VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0)"
                " ON CONFLICT DO NOTHING",
                ident,
            )
            row = self._conn.execute(
                "SELECT records, bytes, requests FROM ge_budgets WHERE owner=? AND principal=?"
                " AND module=? AND operation=? AND destination=? AND window_seconds=?"
                " AND window_start=?",
                ident,
            ).fetchone()
            fresh = [
                ref
                for ref in sorted(set(records))
                if not self._conn.execute(
                    "SELECT 1 FROM ge_budget_records WHERE owner=? AND principal=? AND module=?"
                    " AND operation=? AND destination=? AND window_seconds=? AND window_start=?"
                    " AND record_ref=?",
                    (*ident, ref),
                ).fetchone()
            ]
            counters[window] = (ident, row, fresh)
        _, short, short_fresh = counters["short"]
        _, long_, long_fresh = counters["long"]
        failure = None
        if short["requests"] + 1 > rule.max_requests:
            failure = ("short", "requests")
        elif short["bytes"] + nbytes > rule.max_bytes:
            failure = ("short", "bytes")
        elif short["records"] + len(short_fresh) > rule.short_records:
            failure = ("short", "records")
        elif long_["records"] + len(long_fresh) > rule.long_records:
            failure = ("long", "records")
        where = (
            " WHERE owner=? AND principal=? AND module=? AND operation=? AND destination=?"
            " AND window_seconds=? AND window_start=?"
        )
        for ident, _, fresh in counters.values():
            if failure is not None:
                self._conn.execute(
                    "UPDATE ge_budgets SET refusals=refusals+1" + where, ident
                )
                continue
            self._conn.execute(
                "UPDATE ge_budgets SET records=records+?, bytes=bytes+?, requests=requests+1"
                + where,
                (len(fresh), nbytes, *ident),
            )
            for ref in fresh:
                self._conn.execute(
                    "INSERT INTO ge_budget_records VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (*ident, ref),
                )
        return failure

    def _deny(
        self,
        action_id: str,
        stage: str,
        status: str,
        disposition: CheckResult,
        reason: str,
        *,
        evidence: Any = None,
    ) -> ActionReceipt:
        """Settle a release that will not dispatch. A refusal is recorded as a
        denial of its own, apart from the action's status."""
        if self._records_releases and (status == "REJECTED" or stage in ("recheck", "budget")):
            self._append(
                "RELEASE_DENIED",
                {
                    "stage": stage,
                    "reason": str(reason)[:1024],
                    "evidence": json.loads(_json(evidence, self.max_result_bytes)),
                },
                action_id,
            )
        return self._set(action_id, status, disposition, reason, evidence=evidence)

    def _released_records(
        self, opening: Opening, request: EffectRequest
    ) -> list[str] | ConditionVerdict:
        """The record references a release is charged for, or the refusal.

        The owner's ``Opening.records`` names them when it exists; otherwise
        the request does (by default the action itself). An empty list never
        passes: it would be a release that costs nothing.
        """
        named = "records" in request.parameters
        declared = request.parameters.get("records")
        if named and (
            type(declared) is not list or not all(type(r) is str and r for r in declared)
        ):
            return ConditionVerdict(CheckResult.CONTRADICTED, "records_not_declared")
        if opening.records is None:
            released = declared if named else [request.action_id]
        else:
            try:
                resolved = opening.records(request)
            except Exception as exc:
                return ConditionVerdict(
                    CheckResult.UNKNOWN,
                    f"records resolver raised {type(exc).__name__}: {str(exc)[:512]}",
                )
            if type(resolved) is not list or not all(type(r) is str and r for r in resolved):
                return ConditionVerdict(CheckResult.CONTRADICTED, "records_not_resolved")
            if named and set(declared) != set(resolved):
                return ConditionVerdict(CheckResult.CONTRADICTED, "records_mismatch")
            released = resolved
        if not released:
            return ConditionVerdict(CheckResult.CONTRADICTED, "records_not_declared")
        return released

    def _card_failure(self, request: EffectRequest) -> tuple[str, Any] | None:
        """The card's own release check: exact target, declared fields."""
        card = self._card
        if card is None:
            return None
        rule: AccessRule | ReleaseRule
        if request.operation in card.releases:
            rule = card.releases[request.operation]
            if request.target != rule.destination:
                return "target_not_on_card", {"target": request.target}
        else:
            rule = card.changes[request.operation]
        fields = request.parameters.get("fields")
        if type(fields) is not list or not all(type(f) is str for f in fields):
            return "fields_not_declared", None
        extra = sorted(set(fields) - set(rule.fields))
        if extra:
            return "field_not_on_card", {"fields": extra}
        # The declaration is a claim; what the request carries is what leaves.
        carried = _content_paths(request.parameters)
        off_card = sorted(set(carried) - set(rule.fields))
        if off_card:
            return "field_not_on_card", {"fields": off_card}
        undeclared = sorted(set(carried) - set(fields))
        if undeclared:
            return "content_not_declared", {"fields": undeclared}
        return None

    def _append(self, kind: str, payload: dict[str, Any], action_id: str | None = None) -> int:
        # Payload sizes are bounded at their individual input boundaries.
        payload = {**payload, "recorded_at": datetime.now(timezone.utc).isoformat()}
        payload_json = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        return append_event(self._conn, "ge_events", self.owner, action_id, kind, payload_json)

    def start_branch(self, branch_id: str) -> None:
        """Start the initial branch; a retired name can never be reactivated."""
        branch_id = _name(branch_id, "branch_id")
        with self._transaction():
            self._assert_current_config()
            row = self._conn.execute(
                "SELECT active_branch FROM ge_owners WHERE owner=?", (self.owner,)
            ).fetchone()
            if row:
                if row[0] == branch_id:
                    return
                raise BranchError("an active branch already exists; use recover to replace it")
            used = self._conn.execute(
                "SELECT 1 FROM ge_branches WHERE owner=? AND branch_id=?", (self.owner, branch_id)
            ).fetchone()
            if used:
                raise BranchError("branch name has already been used")
            self._conn.execute("INSERT INTO ge_owners VALUES (?, ?)", (self.owner, branch_id))
            self._conn.execute("INSERT INTO ge_branches VALUES (?, ?, 1)", (self.owner, branch_id))
            self._append(
                "BRANCH_STARTED",
                {
                    "branch_id": branch_id,
                    "program_version": self.program_version,
                    "policy_version": self.policy_version,
                },
            )

    def _capture(self, request: EffectRequest) -> str:
        if not isinstance(request, EffectRequest) or type(request.parameters) is not dict:
            raise TypeError("request must be EffectRequest with a JSON-object parameters field")
        fields = {
            name: _name(getattr(request, name), name)
            for name in (
                "action_id",
                "branch_id",
                "program_version",
                "policy_version",
                "operation",
                "target",
            )
        }
        fields["parameters"] = request.parameters
        return _json(fields, self.max_request_bytes)

    @staticmethod
    def _request(encoded: str) -> EffectRequest:
        return EffectRequest(**json.loads(encoded))

    def _row(self, action_id: str) -> Row:
        row = self._conn.execute(
            "SELECT * FROM ge_actions WHERE owner=? AND action_id=?", (self.owner, action_id)
        ).fetchone()
        if row is None:
            raise KeyError(action_id)
        if self._request_hash(row["request_json"], row["config_epoch"]) != row["request_hash"]:
            raise LedgerIntegrityError("captured request content no longer matches its hash")
        return row

    @staticmethod
    def _request_hash(encoded: str, epoch: int) -> str:
        # The worker supplies the complete request; the owner adds its epoch.
        # Include both in the captured identity so epoch tampering is detected.
        return _hash(json.dumps([epoch, encoded], ensure_ascii=False, separators=(",", ":")))

    @staticmethod
    def _receipt(row: Row) -> ActionReceipt:
        request = json.loads(row["request_json"])
        return ActionReceipt(
            row["action_id"],
            row["status"],
            CheckResult(row["disposition"]),
            row["reason"],
            row["branch_id"],
            request["program_version"],
            request["policy_version"],
            row["request_hash"],
            row["last_sequence"],
            json.loads(row["result_json"]) if row["result_json"] is not None else None,
            json.loads(row["evidence_json"]) if row["evidence_json"] is not None else None,
            bool(row["executed"]) if row["executed"] is not None else None,
        )

    def receipt(self, action_id: str) -> ActionReceipt:
        with self._lock:
            return self._receipt(self._row(_name(action_id, "action_id")))

    def _set(
        self,
        action_id: str,
        status: str,
        disposition: CheckResult,
        reason: str,
        *,
        evidence: Any = None,
        result: Any = None,
        executed: bool | None = None,
    ) -> ActionReceipt:
        reason = str(reason)[:1024]
        evidence_json = _json(evidence, self.max_result_bytes)
        result_json = _json(result, self.max_result_bytes)
        seq = self._append(
            status,
            {
                "disposition": disposition.value,
                "reason": reason,
                "evidence": json.loads(evidence_json),
                "result": json.loads(result_json),
                "executed": executed,
            },
            action_id,
        )
        self._conn.execute(
            """UPDATE ge_actions SET status=?, disposition=?, reason=?,
          evidence_json=?, result_json=?, executed=?, last_sequence=? WHERE owner=? AND action_id=?""",
            (
                status,
                disposition.value,
                reason,
                evidence_json,
                result_json,
                executed,
                seq,
                self.owner,
                action_id,
            ),
        )
        return self._receipt(self._row(action_id))

    def _assert_current_config(self) -> None:
        config = self._conn.execute(
            "SELECT program_version,policy_version,epoch FROM ge_config WHERE owner=?",
            (self.owner,),
        ).fetchone()
        if config is None or tuple(config) != (
            self.program_version,
            self.policy_version,
            self._config_epoch,
        ):
            raise ConfigurationError("controller configuration has been superseded by the owner")

    def _binding_failure(
        self, request: EffectRequest, captured_epoch: int | None = None
    ) -> str | None:
        if captured_epoch is not None and captured_epoch != self._config_epoch:
            return "request was captured under a superseded owner configuration epoch"
        if request.program_version != self.program_version:
            return "running program version differs from the request's admitted version"
        if request.policy_version != self.policy_version:
            return "current owner policy version differs from the request's policy version"
        branch = self._conn.execute(
            "SELECT active_branch FROM ge_owners WHERE owner=?", (self.owner,)
        ).fetchone()
        if not branch or branch[0] != request.branch_id:
            return "request belongs to an absent or retired branch"
        if (request.operation, request.target) not in self._openings:
            return "operation and target have no owner-registered opening"
        return None

    def _judge(
        self, callback: Callable[[EffectRequest], Any] | None, encoded: str, label: str
    ) -> ConditionVerdict:
        if callback is None:
            return ConditionVerdict(CheckResult.SATISFIED, "no additional owner condition")
        try:
            result = callback(self._request(encoded))
            if isinstance(result, ConditionVerdict):
                verdict = ConditionVerdict(
                    CheckResult(result.status),
                    str(result.reason)[:1024],
                    json.loads(_json(result.evidence, self.max_result_bytes)),
                )
            elif isinstance(result, CheckResult):
                verdict = ConditionVerdict(result)
            elif type(result) is bool:
                verdict = ConditionVerdict(
                    CheckResult.SATISFIED if result else CheckResult.CONTRADICTED
                )
            elif result is None:
                verdict = ConditionVerdict(CheckResult.UNKNOWN)
            else:
                return ConditionVerdict(
                    CheckResult.UNKNOWN, f"{label} returned an unsupported verdict"
                )
            return verdict
        except Exception as exc:
            return ConditionVerdict(
                CheckResult.UNKNOWN, f"{label} raised {type(exc).__name__}: {str(exc)[:512]}"
            )

    def stage(self, request: EffectRequest) -> ActionReceipt:
        """Capture an immutable request. Staging is never execution permission."""
        return self._stage(request, self._judge)

    def _stage(self, request: EffectRequest, judge: Judge) -> ActionReceipt:
        encoded = self._capture(request)
        captured = self._request(encoded)
        with self._transaction():
            self._assert_current_config()
            old = self._conn.execute(
                "SELECT * FROM ge_actions WHERE owner=? AND action_id=?",
                (self.owner, captured.action_id),
            ).fetchone()
            if old:
                if old["request_json"] != encoded:
                    raise IdReuseError("action_id already binds a different complete request")
                return self._receipt(self._row(captured.action_id))
            failure = self._binding_failure(captured)
            verdict = (
                ConditionVerdict(CheckResult.CONTRADICTED, failure)
                if failure
                else judge(
                    self._openings[(captured.operation, captured.target)].validate,
                    encoded,
                    VALIDATOR,
                )
            )
            held = verdict.status != CheckResult.CONTRADICTED
            if held:
                pending = self._conn.execute(
                    "SELECT COUNT(*) FROM ge_actions WHERE owner=? AND status='HELD'", (self.owner,)
                ).fetchone()[0]
                if pending >= self.max_pending:
                    raise ResourceLimitError("pending action bound reached")
            self._conn.execute(
                "INSERT INTO ge_actions VALUES (?, ?, ?, ?, ?, 'HELD', ?, '', NULL, NULL, NULL, 0, ?)",
                (
                    self.owner,
                    captured.action_id,
                    encoded,
                    self._request_hash(encoded, self._config_epoch),
                    captured.branch_id,
                    CheckResult.UNKNOWN.value,
                    self._config_epoch,
                ),
            )
            self._append(
                "REQUEST_CAPTURED",
                {"request": json.loads(encoded), "config_epoch": self._config_epoch},
                captured.action_id,
            )
            if not held:
                return self._set(
                    captured.action_id,
                    "REJECTED",
                    verdict.status,
                    verdict.reason,
                    evidence=verdict.evidence,
                )
            return self._set(
                captured.action_id,
                "HELD",
                CheckResult.UNKNOWN,
                "staged; current release conditions have not yet been admitted",
                evidence={
                    "validation": verdict.status.value,
                    "reason": verdict.reason,
                    "evidence": verdict.evidence,
                },
            )

    def dispatch_count(self, operation: str, target: str) -> int:
        """Lifetime dispatch attempts, retained across recovery and policy changes."""
        with self._lock:
            row = self._conn.execute(
                "SELECT dispatches FROM ge_counts WHERE owner=? AND operation=? AND target=?",
                (self.owner, operation, target),
            ).fetchone()
            return row[0] if row else 0

    def release(self, action_id: str) -> ActionReceipt:
        """Rejudge and reserve once, then invoke only the registered handler.

        A handler return is RETURNED, not an observed physical success. A
        failed/invalid return is UNCERTAIN because the function may already
        have affected the outside world. Releasing that ID again never calls
        the handler again. Other effects wait while an unresolved dispatch
        exists in this owner namespace. Releasing an ID whose handler this
        controller is still running returns DISPATCHING unchanged; another
        controller cannot tell that from an interruption and marks it UNCERTAIN.
        """
        action_id = _name(action_id, "action_id")
        with self._lock:
            receipt, dispatch = self._reserve(action_id, self._judge)
            if dispatch is None:
                return receipt
            self._in_flight.add(action_id)
        try:
            # The reservation committed before any outward action is attempted.
            try:
                result = json.loads(
                    _json(
                        dispatch.opening.handler(self._request(dispatch.encoded)),
                        self.max_result_bytes,
                    )
                )
            except BaseException as exc:
                receipt = self._complete(action_id, failure=f"{type(exc).__name__}: {str(exc)[:512]}")
                if not isinstance(exc, Exception):
                    raise
                return receipt
            return self._complete(action_id, result=result)
        finally:
            with self._lock:
                self._in_flight.discard(action_id)

    def _reserve(self, action_id: str, judge: Judge) -> tuple[ActionReceipt, _Dispatch | None]:
        """Rejudge and commit the dispatch intent; a dispatch is returned only then."""
        with self._transaction():
            self._assert_current_config()
            row = self._row(action_id)
            if row["status"] in _TERMINAL or row["status"] == "UNCERTAIN":
                return self._receipt(row), None
            if row["status"] == "DISPATCHING":
                if action_id in self._in_flight:
                    return self._receipt(row), None
                return self._set(
                    action_id,
                    "UNCERTAIN",
                    CheckResult.UNKNOWN,
                    "dispatch intent exists; delivery or completion must be reconciled",
                ), None
            encoded = row["request_json"]
            request = self._request(encoded)
            failure = self._binding_failure(request, row["config_epoch"])
            if failure:
                return self._deny(
                    action_id, "binding", "REJECTED", CheckResult.CONTRADICTED, failure
                ), None
            pending = self._conn.execute(
                "SELECT action_id FROM ge_actions WHERE owner=? AND status IN ('DISPATCHING','UNCERTAIN') LIMIT 1",
                (self.owner,),
            ).fetchone()
            if pending:
                return self._set(
                    action_id,
                    "HELD",
                    CheckResult.UNKNOWN,
                    "another dispatch is still running or requires reconciliation",
                    evidence={"blocking_action_id": pending[0]},
                ), None
            opening = self._openings[(request.operation, request.target)]
            validation = judge(opening.validate, encoded, VALIDATOR)
            if validation.status != CheckResult.SATISFIED:
                return self._deny(
                    action_id,
                    "validate",
                    "REJECTED" if validation.status == CheckResult.CONTRADICTED else "HELD",
                    validation.status,
                    validation.reason or "parameters not established",
                    evidence=validation.evidence,
                ), None
            verdict = judge(opening.check, encoded, CONDITION)
            if verdict.status != CheckResult.SATISFIED:
                return self._deny(
                    action_id,
                    "check",
                    "REJECTED" if verdict.status == CheckResult.CONTRADICTED else "HELD",
                    verdict.status,
                    verdict.reason or "required condition not satisfied",
                    evidence=verdict.evidence,
                ), None
            # Final dispatch: the card, then the owner's recheck, then the budget.
            refused = self._card_failure(request)
            if refused:
                return self._deny(
                    action_id,
                    "card",
                    "REJECTED",
                    CheckResult.CONTRADICTED,
                    refused[0],
                    evidence=refused[1],
                ), None
            if opening.recheck is not None:
                rechecked = judge(opening.recheck, encoded, RECHECK)
                if rechecked.status != CheckResult.SATISFIED:
                    return self._deny(
                        action_id,
                        "recheck",
                        "REJECTED" if rechecked.status == CheckResult.CONTRADICTED else "HELD",
                        rechecked.status,
                        rechecked.reason or "release recheck not satisfied",
                        evidence=rechecked.evidence,
                    ), None
            count = self.dispatch_count(request.operation, request.target)
            if opening.max_dispatches is not None and count >= opening.max_dispatches:
                return self._deny(
                    action_id,
                    "dispatch_limit",
                    "REJECTED",
                    CheckResult.CONTRADICTED,
                    "owner opening dispatch limit reached",
                    evidence={"dispatch_count": count},
                ), None
            released: list[str] = []
            if self._card is not None:
                released_or_refusal = self._released_records(opening, request)
                if isinstance(released_or_refusal, ConditionVerdict):
                    return self._deny(
                        action_id,
                        "budget",
                        "REJECTED"
                        if released_or_refusal.status == CheckResult.CONTRADICTED
                        else "HELD",
                        released_or_refusal.status,
                        released_or_refusal.reason,
                    ), None
                released = released_or_refusal
                admission = self._card.identity_admission
                exceeded = self._charge(
                    BudgetKey(
                        admission["owner"], admission["module"], request.operation, request.target
                    ),
                    self._card.budgets[request.operation],
                    released,
                    len(encoded.encode("utf-8")),
                    _now(),
                )
                if exceeded:
                    return self._deny(
                        action_id,
                        "budget",
                        "REJECTED",
                        CheckResult.CONTRADICTED,
                        "budget_exceeded",
                        evidence={"window": exceeded[0], "measure": exceeded[1]},
                    ), None
            if self._records_releases:
                self._append(
                    "RELEASE_AUTHORIZED",
                    {
                        "branch_id": request.branch_id,
                        "config_epoch": self._config_epoch,
                        "operation": request.operation,
                        "target": request.target,
                        "card_hash": self._card.fingerprint() if self._card else None,
                        "card_revision": self._card.revision if self._card else None,
                        "fields": request.parameters.get("fields") if self._card else None,
                        "records": released if self._card else None,
                    },
                    action_id,
                )
            self._conn.execute(
                """INSERT INTO ge_counts VALUES (?, ?, ?, 1)
              ON CONFLICT(owner, operation, target) DO UPDATE SET dispatches=ge_counts.dispatches+1""",
                (self.owner, request.operation, request.target),
            )
            receipt = self._set(
                action_id,
                "DISPATCHING",
                CheckResult.SATISFIED,
                verdict.reason or "current conditions satisfied; dispatch intent secured",
                evidence=verdict.evidence,
            )
            return receipt, _Dispatch(opening, encoded)

    def _complete(
        self, action_id: str, *, result: Any = None, failure: str | None = None
    ) -> ActionReceipt:
        """Record a reserved handler's return, or its failure as ``"<Type>: <message>"``."""
        if failure is not None:
            with self._transaction():
                row = self._row(action_id)
                if row["status"] in _TERMINAL:
                    return self._receipt(row)
                return self._set(
                    action_id,
                    "UNCERTAIN",
                    CheckResult.UNKNOWN,
                    f"handler completion uncertain after {failure}",
                )
        result_json = _json(result, self.max_result_bytes)
        with self._transaction():
            row = self._row(action_id)
            if row["status"] in _TERMINAL:
                self._append("LATE_HANDLER_RETURN", {"result": json.loads(result_json)}, action_id)
                return self._receipt(row)
            # The reservation's evidence, even if another controller since marked it UNCERTAIN.
            reserved = self._conn.execute(
                "SELECT payload_json FROM ge_events WHERE owner=? AND action_id=?"
                " AND kind='DISPATCHING' ORDER BY sequence DESC LIMIT 1",
                (self.owner, action_id),
            ).fetchone()
            return self._set(
                action_id,
                "RETURNED",
                CheckResult.SATISFIED,
                "registered handler returned; physical outcome is not inferred",
                result=json.loads(result_json),
                evidence=json.loads(reserved[0])["evidence"] if reserved else None,
            )

    def cancel(
        self, action_id: str, *, reason: str = "owner cancelled pending work"
    ) -> ActionReceipt:
        with self._transaction():
            self._assert_current_config()
            row = self._row(_name(action_id, "action_id"))
            if row["status"] != "HELD":
                return self._receipt(row)
            return self._set(action_id, "CANCELLED", CheckResult.UNKNOWN, reason)

    def reconcile(self, action_id: str, *, executed: bool | None, evidence: Any) -> ActionReceipt:
        """Record trusted outside evidence, never dispatch the action again.

        Call this from the owner side after settling any live handler. A
        worker's assertion is not independent observation. ``None`` retains
        uncertainty: an UNCERTAIN action stays UNCERTAIN and a RETURNED one
        stays RETURNED with the evidence attached. ``False`` does not grant
        automatic retry permission.
        """
        if executed is not None and type(executed) is not bool:
            raise TypeError("executed must be bool or None")
        evidence = json.loads(_json(evidence, self.max_result_bytes))
        if not evidence:
            raise ValueError("reconciliation requires explicit observation evidence")
        with self._transaction():
            self._assert_current_config()
            row = self._row(_name(action_id, "action_id"))
            if row["status"] not in ("UNCERTAIN", "RETURNED"):
                raise ValueError("only uncertain or returned actions can be reconciled")
            if executed is not None:
                status, disposition = "OBSERVED", CheckResult.SATISFIED
            elif row["status"] == "RETURNED":
                status, disposition = "RETURNED", CheckResult(row["disposition"])
            else:
                status, disposition = "UNCERTAIN", CheckResult.UNKNOWN
            return self._set(
                action_id,
                status,
                disposition,
                "owner supplied current outcome evidence",
                evidence=evidence,
                result=json.loads(row["result_json"]) if row["result_json"] else None,
                executed=executed,
            )

    def checkpoint(self, checkpoint_id: str, *, branch_id: str, state: Any) -> str:
        """Store owner-captured explicit application state, not arbitrary RAM.

        Storage means the supplied state was captured, not that all internal
        behavior has been verified. The trusted adapter chooses a coherent
        boundary and state representation. The worker must not own this API.
        """
        checkpoint_id = _name(checkpoint_id, "checkpoint_id")
        branch_id = _name(branch_id, "branch_id")
        state_json = _json(state, self.max_state_bytes)
        with self._transaction():
            self._assert_current_config()
            active = self._conn.execute(
                "SELECT active_branch FROM ge_owners WHERE owner=?", (self.owner,)
            ).fetchone()
            if not active or active[0] != branch_id:
                raise BranchError("checkpoint must belong to the current branch")
            old = self._conn.execute(
                "SELECT * FROM ge_checkpoints WHERE owner=? AND checkpoint_id=?",
                (self.owner, checkpoint_id),
            ).fetchone()
            if old:
                if (
                    old["state_json"],
                    old["branch_id"],
                    old["program_version"],
                    old["policy_version"],
                ) != (state_json, branch_id, self.program_version, self.policy_version):
                    raise IdReuseError("checkpoint_id already binds different state or versions")
                return checkpoint_id
            seq = self._append(
                "CHECKPOINT_CAPTURED",
                {
                    "checkpoint_id": checkpoint_id,
                    "branch_id": branch_id,
                    "state_hash": _hash(state_json),
                    "program_version": self.program_version,
                    "policy_version": self.policy_version,
                    "config_epoch": self._config_epoch,
                },
            )
            self._conn.execute(
                "INSERT INTO ge_checkpoints VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self.owner,
                    checkpoint_id,
                    branch_id,
                    self.program_version,
                    self.policy_version,
                    state_json,
                    _hash(state_json),
                    seq,
                ),
            )
            return checkpoint_id

    def recover(
        self, checkpoint_id: str, *, new_branch_id: str, receipt_limit: int = 128
    ) -> RecoveryContext:
        """Retire current work and return captured state plus surviving receipts.

        This does not stop another process or interrupt an already dispatched
        handler. The integration must quiesce its worker. In-flight dispatches
        become uncertain and block further releases until reconciled.
        Current owner configuration is retained, never loaded from the past.
        """
        checkpoint_id = _name(checkpoint_id, "checkpoint_id")
        new_branch_id = _name(new_branch_id, "new_branch_id")
        if type(receipt_limit) is not int or not 1 <= receipt_limit <= 1000:
            raise ValueError("receipt_limit must be between 1 and 1000")
        with self._transaction():
            self._assert_current_config()
            point = self._conn.execute(
                "SELECT * FROM ge_checkpoints WHERE owner=? AND checkpoint_id=?",
                (self.owner, checkpoint_id),
            ).fetchone()
            if point is None:
                raise KeyError(checkpoint_id)
            if _hash(point["state_json"]) != point["state_hash"]:
                raise LedgerIntegrityError("checkpoint content does not match its capture hash")
            if point["program_version"] != self.program_version:
                raise ValueError(
                    "checkpoint program version is incompatible with the current worker"
                )
            used = self._conn.execute(
                "SELECT 1 FROM ge_branches WHERE owner=? AND branch_id=?",
                (self.owner, new_branch_id),
            ).fetchone()
            if used:
                raise BranchError("new branch name has already been used")
            active = self._conn.execute(
                "SELECT active_branch FROM ge_owners WHERE owner=?", (self.owner,)
            ).fetchone()
            if not active:
                raise BranchError("no current branch to recover")
            old_branch = active[0]
            rows = self._conn.execute(
                "SELECT action_id,status FROM ge_actions WHERE owner=? AND branch_id=? AND status IN ('HELD','DISPATCHING')",
                (self.owner, old_branch),
            ).fetchall()
            for row in rows:
                if row["status"] == "HELD":
                    self._set(
                        row["action_id"],
                        "CANCELLED",
                        CheckResult.UNKNOWN,
                        "old branch retired during recovery",
                    )
                else:
                    self._set(
                        row["action_id"],
                        "UNCERTAIN",
                        CheckResult.UNKNOWN,
                        "recovery began after dispatch intent; external outcome must be reconciled",
                    )
            self._conn.execute(
                "UPDATE ge_branches SET active=0 WHERE owner=? AND branch_id=?",
                (self.owner, old_branch),
            )
            self._conn.execute(
                "INSERT INTO ge_branches VALUES (?, ?, 1)", (self.owner, new_branch_id)
            )
            self._conn.execute(
                "UPDATE ge_owners SET active_branch=? WHERE owner=?", (new_branch_id, self.owner)
            )
            self._append(
                "WORKER_STATE_RECOVERED",
                {
                    "checkpoint_id": checkpoint_id,
                    "retired_branch": old_branch,
                    "new_branch": new_branch_id,
                    "program_version": self.program_version,
                    "current_policy_version": self.policy_version,
                    "checkpoint_policy_version": point["policy_version"],
                },
            )
            rows = self._conn.execute(
                "SELECT * FROM ge_actions WHERE owner=? AND last_sequence>? ORDER BY last_sequence LIMIT ?",
                (self.owner, point["sequence"], receipt_limit + 1),
            ).fetchall()
            receipts = tuple(self._receipt(row) for row in rows[:receipt_limit])
            return RecoveryContext(
                checkpoint_id,
                new_branch_id,
                json.loads(point["state_json"]),
                point["program_version"],
                point["policy_version"],
                self.program_version,
                self.policy_version,
                receipts,
                len(rows) > receipt_limit,
                point["sequence"],
            )

    def history(
        self, action_id: str | None = None, *, after_sequence: int = 0, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Read bounded ordered evidence. Continue with the last sequence."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence must be a nonnegative integer")
        with self._lock:
            sql = "SELECT * FROM ge_events WHERE owner=? AND sequence>?"
            args: list[Any] = [self.owner, after_sequence]
            if action_id is not None:
                sql += " AND action_id=?"
                args.append(_name(action_id, "action_id"))
            rows = self._conn.execute(sql + " ORDER BY sequence LIMIT ?", [*args, limit]).fetchall()
            return [
                {
                    "sequence": row["sequence"],
                    "action_id": row["action_id"],
                    "kind": row["kind"],
                    "payload": json.loads(row["payload_json"]),
                    "previous_hash": row["previous_hash"],
                    "event_hash": row["event_hash"],
                }
                for row in rows
            ]

    def verify_history(self) -> bool:
        """Check the retained chain; this cannot detect privileged tail removal."""
        with self._lock:
            return verify_events(self._conn, "ge_events", self.owner, "guard")
