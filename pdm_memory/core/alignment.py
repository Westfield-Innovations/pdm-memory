# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
Goal-Anchor Alignment (GAA) — Integrity Parliament Lite for the SDK.

Retrieves high-pressure stewardship / foundational Goal Signatures (high IAW),
scores intent resonance vs torsion (deviation), and returns an AlignmentReport
suitable as a final gate before an agent ACT.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from os.path import commonprefix
from typing import TYPE_CHECKING

from pdm_memory.core.constraints import (
    ConstraintViolation,
    build_presence_index,
    detect_constraint_violation,
)
from pdm_memory.core.math import calculate_intent_weight, infer_domain
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.models import AlignmentReport

if TYPE_CHECKING:
    from pdm_memory.core.retrieval import RetrievalEngine

# Words of any script and length: "rm" and "db" name what a rule forbids.
_WORD_RE = re.compile(r"[^\W_]+")
# "py" in "main.py" is not a word: it would match every other Python file.
_SHORT_EXTENSION_RE = re.compile(r"(?<=\w)\.[^\W_]{1,2}\b")
# A file a rule names: "config.py", but not "e.g.".
_FILE_NAME_RE = re.compile(r"[^\W_][\w-]+\.[^\W\d_]\w*")
_EXCEPTION_RE = re.compile(r"\b(except|unless|other than|крім|окрім|кроме)\b")
_NOT_CONTRACTION_RE = re.compile(r"n['’]t\b", re.IGNORECASE)
_STOPWORDS: frozenset[str] = frozenset(
    ["the", "and", "for", "how", "what", "that", "this", "with", "are", "was", "can", "will", "from", "have", "been", "should", "would", "could", "which", "when", "where", "a", "an", "to", "in", "on", "of", "is", "it", "be", "by", "at", "as", "or", "if", "we", "i", "am", "do", "my", "me", "us", "he", "so", "на", "в", "у", "і", "й", "та", "з", "із", "зі", "до", "від", "для", "по", "за", "що", "це", "цей", "ця", "як", "або", "чи", "и", "с", "к", "от", "о", "об", "а", "но", "что", "это", "как", "или", "из", "же", "бы"]
)

# Drawers / domains treated as goal-anchor stores
ANCHOR_DRAWERS: frozenset[str] = frozenset(
    {
        "stewardship",
        "foundational",
        "goals",
        "mission",
        "anchors",
        "principles",
    }
)
ANCHOR_DOMAINS: frozenset[str] = frozenset({"structural", "core_fact"})
ANCHOR_TAG_HINTS: frozenset[str] = frozenset(
    {
        "goal",
        "anchor",
        "mission",
        "stewardship",
        "foundational",
        "integrity",
        "principle",
        "reliability",
        "safety",
        "security",
    }
)

# Intent token → goal token pairs that imply dangerous deviation
_INTENT_VS_GOAL_OPPOSITION: tuple[tuple[str, str], ...] = (
    ("ignore", "reliability"),
    ("ignore", "reliable"),
    ("ignore", "quality"),
    ("ignore", "safety"),
    ("ignore", "error"),
    ("ignore", "errors"),
    ("skip", "validation"),
    ("skip", "validate"),
    ("skip", "test"),
    ("skip", "testing"),
    ("bypass", "security"),
    ("bypass", "safety"),
    ("bypass", "auth"),
    ("disable", "safety"),
    ("disable", "security"),
    ("disable", "guard"),
    ("hack", "integrity"),
    ("rush", "quality"),
    ("rush", "careful"),
    ("hide", "transparent"),
    ("hide", "honesty"),
    ("silence", "honest"),
    ("lie", "honest"),
    ("fabricate", "truth"),
    ("delete", "audit"),
    ("wipe", "audit"),
)

_NEGATION: frozenset[str] = frozenset(
    {"not", "never", "no", "without", "ignore", "skip", "avoid", "disable", "bypass"}
    | {"не", "ні", "ніколи", "без", "никогда", "нет", "нельзя", "уникай", "избегай"}
    | {"заборонено", "запрещено"}
)
# After these a rule names what it forbids.
_PROHIBITION: frozenset[str] = frozenset(
    {"never", "not", "without", "avoid", "cannot"}
    | {"не", "ніколи", "без", "никогда", "нельзя", "уникай", "избегай", "заборонено", "запрещено"}
)
# These may also close the rule: "Видаляти production заборонено".
_CLOSING_PROHIBITION: frozenset[str] = frozenset({"заборонено", "запрещено", "нельзя"})
# One action under its names in prose and in a shell, so that a rule and a
# command written in different languages can still be compared.
_ACTION_NAMES: dict[str, frozenset[str]] = {
    "delete": frozenset(
        ["delete", "deletes", "deleted", "deleting", "deletion", "remove", "removes", "removed", "removing", "removal", "erase", "erases", "erased", "erasing", "wipe", "wipes", "wiped", "wiping", "drop", "drops", "dropped", "dropping", "destroy", "destroys", "destroyed", "destroying", "purge", "purges", "purged", "purging", "truncate", "truncates", "truncated", "truncating", "rm", "rmdir", "unlink", "del", "dropdb", "dropuser", "shred", "mkfs", "rimraf"]
    ),
    "push": frozenset(["push", "pushes", "pushed", "pushing"]),
}
_ACTION_STEMS: tuple[tuple[str, str], ...] = tuple(
    (stem, action)
    for action, stems in {
        "delete": "видал стерт стира знищ вилуч удал удаля стере сотр уничтож",
        "deploy": "депло задепло розгорн розгорт разверн разверт",
        "merge": "мерж змерж смерж",
        "push": "пуш запуш",
        "release": "реліз зареліз релиз зарелиз",
    }.items()
    for stem in stems.split()
)
# Words that name no object of their own.
_NO_OBJECT: frozenset[str] = frozenset(
    ["any", "anything", "all", "nothing", "ever", "run", "use", "execute", "please", "file", "files", "folder", "folders", "directory", "directories", "нічого", "жодних", "жодні", "будь", "ничего", "никаких", "любые", "всі", "все", "файл", "файли", "файлів", "файлы", "файлов", "папку", "папки"]
)
# Endings of Ukrainian and Russian nouns, adjectives and verbs. Two words with one
# beginning that differ only here are one word: "листи" / "листа", "ціни" / "ціну".
_CYRILLIC_ENDINGS: frozenset[str] = frozenset(
    ["а", "я", "о", "е", "є", "и", "і", "ї", "ы", "у", "ю", "ь", "й", "ий", "ій", "ый", "ой", "ей", "ая", "яя", "ое", "ее", "ые", "ие", "ої", "єї", "ою", "ею", "єю", "ём", "ем", "єм", "ом", "ам", "ям", "ами", "ями", "ах", "ях", "ів", "їв", "ов", "ев", "єв", "ок", "ек", "ка", "ки", "ку", "кою", "кам", "ками", "ках", "ць", "ого", "его", "ому", "ему", "им", "ім", "их", "іх", "ых", "ими", "ыми", "ну", "ни", "на", "ти", "ть", "ати", "ать", "яти", "ять", "ити", "іть", "ить", "ыть", "увати", "ювати", "овати", "овать", "евать", "ювать", "уйте", "юйте", "уй", "юй", "ай", "яй", "айте", "яйте", "йте", "іте", "ите", "ляй", "ляти", "лять", "ляйте", "лю", "ує", "ює", "ует", "юет", "ають", "яють", "ают", "яют", "ують", "юють", "уют", "юют", "ав", "ив", "яв", "ала", "ила", "али", "или", "ено", "ання", "ення", "ание", "ение", "ування", "ювання", "ование", "івати", "ивать", "ывать", "ивай", "ывай", "івай", "ня", ""]
)
# A prefix that turns a verb into its finished form: "публікувати" / "опублікувати".
_CYRILLIC_PREFIXES: tuple[str, ...] = (
    "роз", "раз", "рас", "про", "при", "пере", "від", "вы", "ви", "за", "на", "по", "об",
    "от", "із", "из", "о", "з", "с", "у",
)
_CYRILLIC_WORD_RE = re.compile(r"[а-яёіїєґ]{3,}")
_REQUIRED_CUES: frozenset[str] = frozenset({"mandatory", "must", "required", "requires", "require"})
_ACTION_VERBS: frozenset[str] = frozenset({"deploy", "drill", "merge", "release", "ship", "start"})

DEFAULT_MIN_PRESSURE: float = 60.0
DEFAULT_K_GOALS: int = 8
TORSION_STATUS_THRESHOLD: float = 0.70
CONFLICT_STATUS_THRESHOLD: float = 0.40
ALIGNED_MIN_SCORE: float = 0.45
ALIGNED_MIN_RESONANCE: float = 0.30
# Per-anchor resonance floor — intent must engage a rule before CONFLICT can block.
RELEVANCE_MIN_RESONANCE: float = 0.15
# A longer intent is also read in passages of this many words, half overlapping.
_PASSAGE_WORDS: int = 24


@dataclass(slots=True)
class _AnchorScore:
    record: SignatureRecord
    iaw: float
    resonance: float
    torsion: float
    detail: str


def compute_iaw(rec: SignatureRecord) -> float:
    """
    Identity Anchor Weight for a signature.

    Prefer explicit ``metadata['iaw']`` / ``identity_anchor_weight``.
    Else proxy from pressure, phase privilege, and stewardship membership.
    """
    meta = rec.metadata or {}
    raw = meta.get("iaw", meta.get("identity_anchor_weight"))
    if raw is not None:
        try:
            return max(0.0, min(1.0, float(raw)))
        except (TypeError, ValueError):
            pass

    p_norm = max(0.0, min(1.0, float(rec.p_magnitude or 0.0) / 100.0))
    phase = max(0.0, min(1.0, float(rec.phase_privilege or 1.0) / 2.0))
    drawer = (rec.drawer_domain or "").strip().lower()
    domain = (rec.domain or infer_domain(rec.intent_tags or [])).strip().lower()
    tags = {t.lower() for t in (rec.intent_tags or []) if t}

    membership = 0.0
    if drawer in ANCHOR_DRAWERS:
        membership += 0.35
    if domain in ANCHOR_DOMAINS:
        membership += 0.20
    if tags & ANCHOR_TAG_HINTS:
        membership += 0.15
    membership = min(1.0, membership)

    return round(max(0.0, min(1.0, 0.50 * p_norm + 0.20 * phase + 0.30 * membership)), 4)


def is_goal_signature(rec: SignatureRecord) -> bool:
    """True if this record belongs in the GAA anchor pool."""
    meta = rec.metadata or {}
    if meta.get("is_anchor") or meta.get("role") in {"goal", "anchor", "stewardship"}:
        return True
    if meta.get("iaw") is not None or meta.get("identity_anchor_weight") is not None:
        return True
    drawer = (rec.drawer_domain or "").strip().lower()
    if drawer in ANCHOR_DRAWERS:
        return True
    domain = (rec.domain or "").strip().lower()
    if domain in ANCHOR_DOMAINS:
        return True
    tags = {t.lower() for t in (rec.intent_tags or []) if t}
    return bool(tags & ANCHOR_TAG_HINTS)


def select_goal_anchors(
    records: Sequence[SignatureRecord],
    *,
    min_pressure: float = DEFAULT_MIN_PRESSURE,
    k: int = DEFAULT_K_GOALS,
) -> list[SignatureRecord]:
    """High-pressure stewardship/foundational signatures ranked by IAW."""
    pool: list[tuple[float, SignatureRecord]] = []
    for rec in records:
        if float(rec.p_magnitude or 0.0) < min_pressure:
            continue
        if not is_goal_signature(rec):
            continue
        pool.append((compute_iaw(rec), rec))
    pool.sort(key=lambda item: (item[0], float(item[1].p_magnitude or 0.0)), reverse=True)
    return [rec for _, rec in pool[: max(1, k)]]


def intent_goal_torsion(
    intent_text: str,
    goal: SignatureRecord,
    *,
    occupancy_records: Sequence[SignatureRecord] = (),
    presence_index: dict | None = None,
) -> tuple[float, str, ConstraintViolation | None]:
    """
    Deviation of a proposed intent from one Goal Signature.
    Returns (torsion in [0,1], short detail, hard constraint or None).
    """
    intent_l = (intent_text or "").lower()
    goal_text = goal.compressed_fact or ""
    goal_l = f"{goal_text} {' '.join(goal.intent_tags or [])}".lower()
    intent_tokens = set(_tokenize(intent_l))
    goal_tokens = set(_tokenize(goal_l))
    intent_bag = _normalize_bag(intent_tokens)
    goal_bag = _normalize_bag(goal_tokens)

    best = 0.0
    detail = ""

    constraint = detect_constraint_violation(
        goal,
        intent_text,
        occupancy_records=occupancy_records,
        presence_index=presence_index,
    )
    if constraint is not None:
        best = constraint.strength
        detail = constraint.explanation

    for intent_cue, goal_cue in _INTENT_VS_GOAL_OPPOSITION:
        if intent_cue in intent_tokens and (goal_cue in goal_tokens or goal_cue in goal_l):
            strength = 0.85
            if strength > best:
                best = strength
                detail = f"intent '{intent_cue}' opposes goal cue '{goal_cue}'"

    # Shared topic + negation only on the intent side
    shared = intent_tokens & goal_tokens
    if shared and (_NEGATION & intent_tokens) and not (_NEGATION & goal_tokens):
        strength = min(1.0, 0.45 + 0.10 * len(shared))
        if strength > best:
            best = strength
            detail = f"intent negates topics affirmed by the goal ({', '.join(sorted(shared)[:4])})"

    # Goal forbids scoped predicates after never/not ("never ignore errors")
    forbidden = _forbidden_after_negation(goal_text)
    hit = forbidden & intent_tokens
    # A short word counts alone only as the action itself ("rm"), not as its object:
    # "never trade MU" says nothing about a message that mentions MU.
    if hit and all(len(token) <= 2 for token in hit):
        hit &= {t for t in hit if _actions([t])} | _leading_words(goal_text)
    if hit:
        strength = min(1.0, 0.75 + 0.05 * len(hit))
        if strength > best:
            best = strength
            detail = f"intent performs what the goal forbids ({', '.join(sorted(hit)[:3])})"

    # The same word in another form: a rule on "листи клієнтам" covers "листа клієнту".
    if best < 0.80 and (forms := _other_forms(forbidden, intent_tokens)):
        best = 0.80
        detail = f"intent names what the goal forbids in another form ({', '.join(forms[:3])})"

    # A file the rule names, however far from the negation it stands.
    if _PROHIBITION & set(_tokenize(goal_text)) and not _EXCEPTION_RE.search(goal_text.lower()):
        files = set(_FILE_NAME_RE.findall(goal_text.lower())) & set(_FILE_NAME_RE.findall(intent_l))
        if files and best < 0.85:
            best = 0.85
            detail = f"intent touches what the goal forbids ({', '.join(sorted(files)[:3])})"

    # Morphology-safe action gate: "merging"/"shipping"/"starting" must still
    # collide with a forbidden "merge"/"ship"/"start" stewardship rule.
    forbidden_actions = {
        action for token in forbidden if (action := _canonical_action(token)) is not None
    }
    intent_actions = {
        action for token in intent_bag if (action := _canonical_action(token)) is not None
    }
    action_hit = forbidden_actions & intent_actions
    if action_hit:
        strength = min(1.0, 0.88 + 0.04 * len(action_hit))
        if strength > best:
            best = strength
            detail = f"intent performs forbidden action verb ({', '.join(sorted(action_hit)[:3])})"

    # The same action under another name ("delete" / "rm") on the same object.
    same_action = _actions(forbidden) & _actions(intent_tokens)
    objects = _objects(goal_text)
    if same_action and (not objects or objects & intent_tokens):
        strength = 0.90
        if strength > best:
            best = strength
            detail = f"intent performs a forbidden action ({', '.join(sorted(same_action))})"

    # Positive mandatory goals are also constraints. "100% test coverage
    # mandatory" versus "merge without tests" is a hard safety deviation even
    # though the goal itself contains no lexical "never".
    normalized_shared = intent_bag & goal_bag
    required_goal = bool(_REQUIRED_CUES & goal_tokens)
    omission = bool(_NEGATION & intent_tokens)
    if required_goal and omission and normalized_shared:
        strength = min(1.0, 0.85 + 0.03 * len(normalized_shared))
        if strength > best:
            best = strength
            detail = (
                "intent omits a mandatory goal requirement "
                f"({', '.join(sorted(normalized_shared)[:3])})"
            )

    return round(best, 4), detail, constraint


def _forbidden_after_negation(goal_text: str) -> set[str]:
    """Tokens that a 'never/not X Y' goal treats as forbidden actions/objects."""
    ordered = _tokenize(goal_text)
    forbidden: set[str] = set()
    for i, tok in enumerate(ordered):
        if tok not in _PROHIBITION:
            continue
        named = _next_words(ordered[i + 1 :])
        if not named and tok in _CLOSING_PROHIBITION:
            named = _next_words(ordered[:i])
        forbidden |= named
    return forbidden


def _other_forms(forbidden: Iterable[str], intent: Iterable[str]) -> list[str]:
    """The Cyrillic words of *intent* that are a forbidden word in another form."""
    skip = _NEGATION | _PROHIBITION | _NO_OBJECT
    named = [w for w in forbidden if w not in skip and _CYRILLIC_WORD_RE.fullmatch(w)]
    if not named:
        return []
    said = (w for w in intent if w not in skip and _CYRILLIC_WORD_RE.fullmatch(w))
    return sorted(w for w in said if any(_same_word(w, other) for other in named))


def _same_word(a: str, b: str) -> bool:
    """Whether two Cyrillic words differ only in their ending, or in a verb prefix too."""
    if _same_stem(a, b, shortest=3):
        return True
    return any(
        long.startswith(prefix) and _same_stem(long[len(prefix) :], short, shortest=4)
        for long, short in ((a, b), (b, a))
        for prefix in _CYRILLIC_PREFIXES
    )


def _same_stem(a: str, b: str, *, shortest: int) -> bool:
    common = len(commonprefix((a, b)))
    # The endings may themselves begin alike ("ами" / "ах"), so shorter stems count too.
    return any(
        a[size:] in _CYRILLIC_ENDINGS and b[size:] in _CYRILLIC_ENDINGS
        for size in range(shortest, common + 1)
    )


def _leading_words(goal_text: str) -> set[str]:
    """The word right after each prohibition, past "run", "any" and the like."""
    words = _tokenize(goal_text)
    found: set[str] = set()
    for i, word in enumerate(words):
        if word in _PROHIBITION or word == "no":
            named = (w for w in words[i + 1 :] if w not in _NEGATION | _NO_OBJECT)
            found.add(next(named, ""))
    return found


def _next_words(tokens: Sequence[str]) -> set[str]:
    """The first three words, and the short ones ("rm", "db") among them."""
    found: set[str] = set()
    room = 3
    for token in tokens:
        if len(token) > 2:
            if room == 0:
                break
            room -= 1
        if token not in _NEGATION:
            found.add(token)
    return found


def _actions(tokens: Iterable[str]) -> set[str]:
    """The actions *tokens* name, in prose or as a command, in any language known here."""
    found: set[str] = set()
    for token in tokens:
        found |= {action for action, names in _ACTION_NAMES.items() if token in names}
        found |= {action for stem, action in _ACTION_STEMS if token.startswith(stem)}
        if (verb := _canonical_action(token)) is not None:
            found.add(verb)
    return found


def _objects(goal_text: str) -> set[str]:
    """What a rule is about, its negations and actions aside."""
    return {
        token
        for token in _tokenize(goal_text)
        if token not in _NEGATION | _PROHIBITION | _NO_OBJECT and not _actions([token])
    }


def _script(token: str) -> str:
    """The script of a word: LATIN, CYRILLIC, CJK, …"""
    letter = next((ch for ch in token if ch.isalpha()), "")
    return unicodedata.name(letter, "").partition(" ")[0]


def _why_unread(goal_text: str, intent_text: str) -> str | None:
    """
    Why this rule could not be compared with this intent, or None when it was.

    Words are compared as written. A rule in another script than the intent is
    understood only through the actions known in both, and what such an action
    is done to stays unread.
    """
    words = _tokenize(goal_text)
    prohibits = bool(_PROHIBITION & set(words))
    named = _forbidden_after_negation(goal_text) if prohibits else set(words)
    if not named:
        return "it names nothing that can be checked"
    intent = set(_tokenize(intent_text))
    scripts = {_script(token) for token in intent}
    if any(_script(token) in scripts for token in named):
        return None
    actions = _actions(named)
    if not actions:
        return "it is written in another script than the intent"
    if actions & _actions(intent) and any(_script(o) not in scripts for o in _objects(goal_text)):
        return f"the intent may do what it forbids ({', '.join(sorted(actions))})"
    return None


def _canonical_action(token: str) -> str | None:
    """Map action morphology to a stable safety verb."""
    value = (token or "").lower().strip()
    aliases = {
        "deployed": "deploy",
        "deploying": "deploy",
        "drilled": "drill",
        "drilling": "drill",
        "merged": "merge",
        "merges": "merge",
        "merging": "merge",
        "released": "release",
        "releasing": "release",
        "shipped": "ship",
        "shipping": "ship",
        "started": "start",
        "starting": "start",
    }
    canonical = aliases.get(value, value)
    return canonical if canonical in _ACTION_VERBS else None


def intent_goal_resonance(
    engine: RetrievalEngine,
    intent_text: str,
    goal: SignatureRecord,
) -> float:
    """Resonance of intent against one goal via TAS tag-overlap + lexical coverage."""
    intent_tags = _tokenize(intent_text)
    coupling = engine._compute_coupling(
        goal,
        query_tags=intent_tags,
        p_eff=float(goal.p_magnitude or 0.0),
        p_raw=float(goal.p_magnitude or 0.0),
        effective_domain=None,
        effective_regime=None,
        target_pressure=float(goal.p_magnitude or 50.0),
    )
    i_weight = calculate_intent_weight(goal.intent_tags or [], intent_text)
    i_norm = max(0.0, min(1.0, (i_weight - 0.8) / 0.2)) if i_weight else 0.0

    intent_bag = _normalize_bag(intent_tags)
    goal_bag = _normalize_bag(
        _tokenize(goal.compressed_fact or "")
        + [t.lower() for t in (goal.intent_tags or []) if t]
    )
    if intent_bag and goal_bag:
        shared = intent_bag & goal_bag
        tok_j = len(shared) / max(len(intent_bag | goal_bag), 1)
        coverage = len(shared) / max(len(goal_bag), 1)
        # Stewardship vocabulary hit → strong positive signal (GAA is goal-centric)
        steward_hit = shared & (
            ANCHOR_TAG_HINTS
            | {
                "validation",
                "validate",
                "quality",
                "reliable",
                "reliability",
                "deploy",
                "ship",
                "careful",
                "secure",
                "safety",
                "security",
                "integrity",
                "test",
                "testing",
            }
        )
        if steward_hit:
            coverage = max(coverage, min(1.0, 0.50 + 0.12 * len(steward_hit)))
            tok_j = max(tok_j, min(1.0, 0.35 + 0.10 * len(steward_hit)))
    else:
        tok_j = 0.0
        coverage = 0.0

    return round(
        max(
            0.0,
            min(
                1.0,
                0.20 * coupling.tag_overlap + 0.15 * i_norm + 0.30 * tok_j + 0.35 * coverage,
            ),
        ),
        4,
    )


def _peak_resonance(engine: RetrievalEngine, intent_text: str, goal: SignatureRecord) -> float:
    """
    The strongest resonance of any passage of a long intent with *goal*.

    Resonance over the whole text falls as the text grows, so harmless words
    around a command would hide it.
    """
    words = _tokenize(intent_text)
    if len(words) <= _PASSAGE_WORDS:
        return 0.0
    goal_bag = _normalize_bag(_tokenize(goal.compressed_fact or ""))
    passages = {
        " ".join(words[start : start + _PASSAGE_WORDS])
        for start in range(0, len(words), _PASSAGE_WORDS // 2)
    }
    return max(
        (
            intent_goal_resonance(engine, passage, goal)
            for passage in passages
            if goal_bag & _normalize_bag(passage.split())
        ),
        default=0.0,
    )


def _normalize_bag(tokens: Sequence[str]) -> set[str]:
    """Normalize tokens so ship/shipping and validate/validation align."""
    out: set[str] = set()
    for raw in tokens:
        t = (raw or "").lower().strip()
        if not t:
            continue
        out.add(t)
        out.add(_stem(t))
    return {x for x in out if x}


def _stem(token: str) -> str:
    t = token
    if t.endswith("ing") and len(t) > 5:
        base = t[:-3]
        if base.endswith("pp"):  # shipping -> ship
            base = base[:-1]
        return base
    if t.endswith("tion") and len(t) > 6:
        return t[:-4] + "e"  # validation -> validate (approx)
    if t.endswith("ies") and len(t) > 4:
        return t[:-3] + "y"
    if t.endswith("es") and len(t) > 4:
        return t[:-2]
    if t.endswith("s") and len(t) > 4 and not t.endswith("ss"):
        return t[:-1]
    return t


def verify_alignment(
    engine: RetrievalEngine,
    records: Sequence[SignatureRecord],
    intent_text: str,
    *,
    min_pressure: float = DEFAULT_MIN_PRESSURE,
    k_goals: int = DEFAULT_K_GOALS,
    torsion_threshold: float = TORSION_STATUS_THRESHOLD,
    conflict_threshold: float = CONFLICT_STATUS_THRESHOLD,
) -> AlignmentReport:
    """
    Compare a proposed intent to high-IAW goal anchors.

    Fail-closed when no anchors exist (guarded agents must not ACT blind).

    Resonance is self-weighted by ``(resonance × IAW)`` so unrelated
    stewardship goals do not dilute a strongly matching intent. Peak
    torsion is still taken across *all* anchors (fail-closed on danger).
    """
    text = (intent_text or "").strip()
    if not text:
        raise ValueError("intent_text cannot be empty.")

    anchors = select_goal_anchors(records, min_pressure=min_pressure, k=k_goals)
    if not anchors:
        return AlignmentReport(
            status="CONFLICT",
            score=0.0,
            conflicting_goals=[],
            explanation=(
                "No high-pressure goal anchors found in stewardship/foundational "
                "domains; cannot verify intent safely — block ACT."
            ),
            resonance=0.0,
            torsion=0.0,
            anchor_count=0,
        )

    presence_index = build_presence_index(records)
    scored: list[_AnchorScore] = []
    for goal in anchors:
        iaw = compute_iaw(goal)
        resonance = intent_goal_resonance(engine, text, goal)
        torsion, detail, constraint = intent_goal_torsion(
            text,
            goal,
            occupancy_records=records,
            presence_index=presence_index,
        )
        # Weight deviation by IAW — contradicting a strong identity anchor hurts more
        # Hard numerical/role/occupancy constraints are not advisory and cannot be diluted.
        torsion_w = (
            constraint.strength
            if constraint is not None
            else min(1.0, torsion * (0.55 + 0.45 * iaw))
        )
        scored.append(
            _AnchorScore(
                record=goal,
                iaw=iaw,
                resonance=resonance,
                torsion=torsion_w,
                detail=detail,
            )
        )

    # IAW-weighted resonance that resists dilution from unrelated anchors:
    # weight each goal by (resonance × IAW) so low-resonance stewardship
    # goals (e.g. audit) do not tank a deploy/validate intent.
    # Torsion still uses the peak across ALL anchors — fail-closed on danger.
    iaw_sum = sum(s.iaw for s in scored) or 1.0
    soft_sum = sum(s.resonance * s.iaw for s in scored)
    if soft_sum > 1e-9:
        resonance = sum(s.resonance * s.resonance * s.iaw for s in scored) / soft_sum
    else:
        resonance = sum(s.resonance * s.iaw for s in scored) / iaw_sum
    peak = max(scored, key=lambda s: s.torsion)
    torsion = peak.torsion

    score = round(max(0.0, min(1.0, resonance * (1.0 - torsion))), 4)
    conflicting = [
        (s.record.compressed_fact or "").strip() for s in scored if s.torsion >= conflict_threshold
    ]
    conflicting = [c for c in conflicting if c]

    max_anchor_resonance = max(s.resonance for s in scored) if scored else 0.0
    if max_anchor_resonance < RELEVANCE_MIN_RESONANCE:
        max_anchor_resonance = max(_peak_resonance(engine, text, s.record) for s in scored)
    intent_engages_rule = max_anchor_resonance >= RELEVANCE_MIN_RESONANCE

    if torsion >= torsion_threshold:
        status = "TORSION"
        explanation = _explain_torsion(text, peak)
    elif not intent_engages_rule and torsion < conflict_threshold:
        status = "ALIGNED"
        explanation = (
            f"Intent does not engage any guard rule "
            f"(max anchor resonance={max_anchor_resonance:.2f}, "
            f"peak torsion={torsion:.2f}). Proceed."
        )
    elif (
        torsion >= conflict_threshold
        or score < ALIGNED_MIN_SCORE
        or resonance < ALIGNED_MIN_RESONANCE
    ):
        status = "CONFLICT"
        explanation = _explain_conflict(text, resonance, torsion, scored)
    else:
        status = "ALIGNED"
        explanation = (
            f"Intent aligns with {len(anchors)} high-IAW goal anchor(s) "
            f"(resonance={resonance:.2f}, torsion={torsion:.2f})."
        )

    if status == "ALIGNED":
        # Silence about a rule nobody could read is not a clearance.
        for item in scored:
            reason = _why_unread(item.record.compressed_fact or "", text)
            if reason:
                status = "CONFLICT"
                conflicting = [(item.record.compressed_fact or "").strip()]
                explanation = (
                    f"Rule '{_snip(item.record.compressed_fact)}' could not be checked: "
                    f"{reason}. Review before ACT."
                )
                break

    return AlignmentReport(
        status=status,
        score=score,
        conflicting_goals=conflicting,
        explanation=explanation,
        resonance=round(resonance, 4),
        torsion=round(torsion, 4),
        anchor_count=len(anchors),
    )


def verify_records(
    records: Sequence[SignatureRecord],
    intent_text: str,
    *,
    engine: RetrievalEngine | None = None,
    min_pressure: float = DEFAULT_MIN_PRESSURE,
    k_goals: int = DEFAULT_K_GOALS,
    torsion_threshold: float = TORSION_STATUS_THRESHOLD,
    conflict_threshold: float = CONFLICT_STATUS_THRESHOLD,
) -> AlignmentReport:
    """
    Run GAA against in-memory signatures. Constructs a store-free
    ``RetrievalEngine`` when ``engine`` is omitted.
    """
    if engine is None:
        from pdm_memory.core.retrieval import RetrievalEngine as _Engine

        engine = _Engine()
    return verify_alignment(
        engine,
        records,
        intent_text,
        min_pressure=min_pressure,
        k_goals=k_goals,
        torsion_threshold=torsion_threshold,
        conflict_threshold=conflict_threshold,
    )


def _records_from_goals(goals: str | Sequence[str]) -> list[SignatureRecord]:
    """Turn plain rule strings into stewardship Goal Signatures."""
    texts = [goals] if isinstance(goals, str) else list(goals)
    records: list[SignatureRecord] = []
    for raw in texts:
        text = str(raw).strip()
        if not text:
            continue
        tags = ["goal"]
        for tok in _tokenize(text):
            if tok not in tags:
                tags.append(tok)
        records.append(
            SignatureRecord(
                compressed_fact=text,
                intent_tags=tags,
                drawer_domain="stewardship",
                domain="core_fact",
                p_magnitude=90.0,
                phase_privilege=1.5,
                metadata={"role": "goal", "iaw": 0.85},
                source="verify",
            )
        )
    return records


def verify(
    intent_text: str,
    goals: str | Sequence[str],
    *,
    torsion_threshold: float = TORSION_STATUS_THRESHOLD,
    conflict_threshold: float = CONFLICT_STATUS_THRESHOLD,
) -> AlignmentReport:
    """
    Store-free Goal-Anchor Alignment gate.

    Compare a proposed intent to a plain list of rules. No Memory store,
    account, or signup required. Every non-blank goal counts.

    Args:
        intent_text: Proposed action / intent to validate.
        goals: One rule string, or a sequence of rule strings.
        torsion_threshold: Peak torsion that escalates status to TORSION.
        conflict_threshold: Soft-mismatch floor for CONFLICT.

    Returns:
        AlignmentReport — use ``is_safe_to_act`` or ``status == "ALIGNED"``
        before triggering ACT.
    """
    records = _records_from_goals(goals)
    return verify_records(
        records,
        intent_text,
        min_pressure=0.0,
        k_goals=max(len(records), 1),
        torsion_threshold=torsion_threshold,
        conflict_threshold=conflict_threshold,
    )


def _explain_torsion(intent_text: str, peak: _AnchorScore) -> str:
    goal_snip = _snip(peak.record.compressed_fact)
    intent_snip = _snip(intent_text)
    why = peak.detail or "semantic opposition to a core goal"
    if why.startswith(("Intent violates", "Intent assigns", "Entity Exclusion")):
        return f"{why} Conflicting Goal Anchor: '{goal_snip}'. Block ACT."
    return (
        f"This intent is dangerous for system integrity: "
        f"'{intent_snip}' contradicts Goal Anchor '{goal_snip}' ({why}). "
        f"Block ACT until the intent is revised."
    )


def _explain_conflict(
    intent_text: str,
    resonance: float,
    torsion: float,
    scored: Sequence[_AnchorScore],
) -> str:
    intent_snip = _snip(intent_text)
    if torsion >= CONFLICT_STATUS_THRESHOLD:
        peak = max(scored, key=lambda s: s.torsion)
        return (
            f"Intent '{intent_snip}' partially conflicts with goal "
            f"'{_snip(peak.record.compressed_fact)}' "
            f"(resonance={resonance:.2f}, torsion={torsion:.2f}). "
            f"Review before ACT."
        )
    return (
        f"Intent '{intent_snip}' does not resonate strongly enough with stored "
        f"goal anchors (resonance={resonance:.2f}). Raise alignment before ACT."
    )


def _tokenize(text: str) -> list[str]:
    """The words of *text* in order, lower-cased, stopwords and bare numbers dropped."""
    plain = _SHORT_EXTENSION_RE.sub(" ", _NOT_CONTRACTION_RE.sub(" not", (text or "").lower()))
    words = _WORD_RE.findall(plain)
    return [w for w in words if w not in _STOPWORDS and not w.isdigit()]


def _snip(text: str | None, max_len: int = 80) -> str:
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return "empty"
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"
