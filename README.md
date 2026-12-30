# PDM — Memory for AI Apps That Works Like Memory

[![PyPI](https://img.shields.io/pypi/v/pdm-memory)](https://pypi.org/project/pdm-memory/)
[![Python](https://img.shields.io/pypi/pyversions/pdm-memory)](https://pypi.org/project/pdm-memory/)
[![License: Proprietary](https://img.shields.io/badge/License-Proprietary%20ELv2-blue)](LICENSE)
[![Documentation](https://img.shields.io/badge/Docs-pdm.azus.ai%2Fguides-blue)](https://pdm.azus.ai/guides)
[![New to GitHub? Start Here](https://img.shields.io/badge/New_to_GitHub%3F-Start_Here-2ea44f)](docs/start-here.md)

> ### New to GitHub? You're in the right place!
> You don't need to be a programmer to use our technology. Don't worry about the folders, files, or code on this page.
>
> We've created simple step-by-step videos that show you exactly where to click, exactly what to type, what you should see on your screen, and how to get our technology working for you.
>
> [![Start Here — Beginner Videos](https://img.shields.io/badge/▶_Start_Here-Beginner_Videos-2ea44f?style=for-the-badge)](docs/start-here.md)
>
> No programming experience required. We'll walk you through it.

Your LLM forgets everything between conversations. The standard fix — stuff a vector database into the context window — is expensive, slow, and retrieves **what matches words, not what matters**.

**PDM stores meaning signatures instead of raw text.** Memories that prove right grow stronger. Memories that mislead lose authority. Memories that go unused fade. Retrieval works by resonance: the question itself surfaces what's relevant, instead of a keyword search digging for it.

- 🔑 **Your API key.** Works with your existing Anthropic/OpenAI account.
- 🗄️ **Your storage.** One local file. Your data never leaves your machine. Check the source — there's no phone-home in it.
- 🛡️ **Guarded agents.** Pass a rule as a string — blocks actions that contradict it. No store required. Catches contradicting facts automatically.
- ⚡ **Ten minutes.** `pip install pdm-memory` → three lines → persistent memory.

![Install pdm-memory from PyPI and run the hello-world example](https://raw.githubusercontent.com/Westfield-Innovations/pdm-memory/main/docs/media/install.gif)

*Install from PyPI and run the first example in under a minute. No API key needed.*

### See it run

**A rule blocks an action that breaks it.** The guard needs no store: pass the rule as a string.

![The standalone guard blocks an intent that contradicts a rule](https://raw.githubusercontent.com/Westfield-Innovations/pdm-memory/main/docs/media/guard.gif)

**Contradicting facts get caught and merged into one.**

![Two conflicting deadlines are detected and reconciled](https://raw.githubusercontent.com/Westfield-Innovations/pdm-memory/main/docs/media/contradictions.gif)

**Memories know when things happened and when they are due.**

![Recall with event times and deadlines](https://raw.githubusercontent.com/Westfield-Innovations/pdm-memory/main/docs/media/temporal.gif)

📖 **Documentation:** [pdm.azus.ai/guides](https://pdm.azus.ai/guides)

**Benchmarks vs standard RAG:** PDM wins **7 of 8** metrics — **15×** fewer tokens, **35×** less storage. One loss published. [See full methodology →](https://pdm.azus.ai/#benchmarks)

---

## Table of Contents

0. [Documentation](https://pdm.azus.ai/guides)
1. [Privacy Mode](#-privacy-mode-local-sqlite) ([Back up and restore](#back-up-and-restore))
2. [Ecosystem Mode](#-ecosystem-mode-azus-cloud)
3. [LLM Adapters](#-llm-adapters)
4. [Guarded Agents (GAA & Torsion)](#-guarded-agents-gaa--torsion)
5. [Data Ingestion](#-data-ingestion)
6. [Developer Tools](#-developer-tools)
7. [API Reference](#-api-reference)
8. [License](#-license)

---

## 🔒 Privacy Mode (Local SQLite)

Zero setup. No network calls. Your data stays in a single file on your machine.

### Install

```bash
pip install pdm-memory
# With OpenAI support:
pip install "pdm-memory[openai]"
# With Anthropic support:
pip install "pdm-memory[anthropic]"
# Everything:
pip install "pdm-memory[all]"
```

### Quick Start

```python
from pdm_memory import Memory

# One line to start. The .db file is created automatically.
mem = Memory(store="./my_app_memory.db", user="alice")

# Write: PDM assigns pressure and stores a signature.
# Optional shape: ephemeral (2h) / behavioral (90d) / structural (∞).
# Without it, or a tag that names one, the half-life comes from the domain.
mem.save("User prefers metric units and short answers", source="manual",
         tags=["units", "formatting", "preferences"], p_magnitude=85,
         shape="behavioral")

# Read: resonance retrieval — surfaces what's relevant, not just what matches.
# Reading writes nothing.
hits = mem.recall("how should I format the answer?", k=5)

for h in hits:
    print(h.text, h.pressure, h.action_status)

# Use: tell the memory what you acted on. This resets its fade, nothing more.
mem.touch([hits[0].id])

# Grade: when the world answers. reinforce() counts a correct prediction,
# penalize() a wrong one. Only V moves; P is fixed when a memory is saved.
mem.reinforce(hits[0].id)

# Contrary evidence: lower V without rewriting the stored fact.
result = mem.apply_contrary_evidence(
    hits[0].id,
    "User prefers imperial units",
    evidence_tags=["units", "formatting", "preferences"],
)
print(result.v_before, "→", result.v_after)  # P stays; V falls

# Inspect why a memory surfaced.
report = mem.explain(hits[0].id, query="how should I format the answer?")
print(report.render())

# Live decay snapshot for one memory (read-only):
snap = mem.decay_at(hits[0].id)
print(snap.shape, snap.half_life_days, snap.p_effective)

# Nothing is deleted for fading: count the silent memories instead.
print(mem.count_silent())  # weight under 30 (0.3 of full)
```

### Retrieve, use, grade (PDM v1.9)

`retrieve()` is `recall()` with everything the call covered. It walks the tag
index, gates on the carried number (P × V), weighs each candidate at one fixed
time while its budget lasts, and flags what it returns:

```python
from datetime import datetime, timedelta, timezone
from pdm_memory import Claim

# Weight = P × V × fade; with no verdicts V = 0.5, so P 80 weighs 40 (gate: 30).
sensor = mem.save("North flare sensor read 9 bar", tags=["north", "flare", "sensor"],
                  p_magnitude=80)
claim = mem.save(
    "North flare igniter fails by Friday",
    tags=["north", "flare", "igniter"],
    p_magnitude=80,
    rests_on=[sensor],  # support: a correction to the sensor re-opens this
    claim=Claim("occurs", datetime.now(timezone.utc) + timedelta(days=4),
                outcome_source="failure-feed"),
)

result = mem.retrieve("north flare", k=5)          # min_p=30 by default
for h in result.hits:
    print(h.text, h.p_effective, h.validation_status, h.context,
          h.support_in_doubt, h.owl, h.duck, h.action_status)
print(result.routes, result.theta, result.as_of, result.completed)

# Ran out of budget? Resume under the same as-of time and order.
if not result.completed:
    more = mem.retrieve("north flare", continuation=result.continuation)

# A search lowers only the weight gate (never under 10 without a named area).
quiet = mem.search("north flare", min_p_lowered=12)

mem.touch([h.id for h in result.hits])  # what you used
mem.reinforce(sensor)  # the sensor was checked: VALIDATED
mem.penalize(sensor)   # later found stuck: a correction, returns the ids it re-opened
now = datetime.now(timezone.utc)
mem.report_coverage_gap("failure-feed", now - timedelta(hours=6), now)  # a feed that was down
```

`action_status` is `UNVALIDATED` when the hit stands alone (`STANDALONE`), when
something it rests on is in doubt, or when it is a safety claim nobody has
checked (a duck). The memory returns qualified hits; the caller decides.

### Ask about one record

`ask()` answers a question about one record (a job, an order, a trailer) only when
one fact of that record explains every word of it. Otherwise it returns the
candidates and the words nothing explains, so you can ask the person which one
they meant. It writes nothing and calls no model. It checks English questions.

```python
asked = mem.ask("When are they coming to get 7718?")
asked.outcome      # "found", "unclear" or "missing"
asked.reason       # "", "unexplained", "several_fit", "status_changed", "no_record", ...
asked.unexplained  # ("coming", "get"): the words no fact explains
asked.hits         # the facts that answer, or the candidates

# The person picked the pickup fact in their own words. Only now is it learned.
mem.confirm_wording("When are they coming to get 7718?", asked.hits[0].id)
mem.ask("When are they coming to get 7719?")   # found, with 7719's own fact
mem.forget_wording(mem.wordings()[0].id)       # asks again
```

A wording holds the words, the kind of question and what they mean; never the
question, the record id or the value. Nothing is learned by asking, by ranking or
by `touch`. `confirm_wording` raises `WordingRefused` and its `reason` says which
rule refused. Wordings are not part of a backup, a sync or an export.

### Settle claims (PDM v1.9)

A claim holds one verdict: `on_time`, `late`, `observed_absent`, `not_by_due`
or `expired_unobserved`. Amending it moves its one count in V; it never adds a
second. Run the settlement pass once per cycle; nothing runs it for you.

```python
# Each cycle: every open claim whose due has come gets its verdict.
# Bound to a source with nothing reported: not_by_due (graded).
# Unbound, or a reported gap touches its interval: expired_unobserved (V unchanged).
report = mem.settle_due_claims()
print(report.settled, report.reopened, report.failed)

# An observation arrives: settle the claim, or amend its verdict while the
# watch window is open. "occurred", "observed_absent" or "unknown".
result = mem.validate_claim(claim, "occurred", event_time=now)
if result:  # None when the observation changes nothing
    print(result.verdict, result.reopened)  # on_time 0
```

A wrong verdict on a `VALIDATED` claim is a correction: it re-opens what rests
on it. A gap reported after the due turns `not_by_due` into
`expired_unobserved` and restores the count while the watch window is open.
On a cloud store the server runs the pass, so `settle_due_claims()` raises;
`validate_claim()` and `report_coverage_gap()` go to the server.

`recall(reinforce=True)` and `decay()` still work but are deprecated: the first
only touches the hits, the second only counts the silent set.

### Privacy-First Mode

Store only SHA-256 hashes of memory text — the content never touches disk:

```python
mem = Memory(store="./private.db", user="alice", store_raw=False)
```

### Save Filters

Opt-in passes every write must clear. A filter has a `name` and a
`check(text)` that returns a `FilterVerdict`; it sees the text exactly as it
will be stored (stripped; text over 500 characters is refused, never cut).

```python
from pdm_memory import FilterRefused, FilterVerdict, Memory

class NoSecrets:
    name = "no_secrets"

    def check(self, text: str) -> FilterVerdict:
        hit = "password" in text.lower()
        return FilterVerdict(self.name, "1", ran=True, passed=not hit,
                             terms=("password",) if hit else ())

mem = Memory(store="./my_app.db", user="alice", filters=[NoSecrets()])
# or later: mem.add_filter(NoSecrets())

try:
    mem.save("The admin password is hunter2", tags=["admin", "access", "ops"])
except FilterRefused as err:
    print(err)          # no_secrets refused the save: password
```

- **Refused** (`ran=True, passed=False`): nothing is written and `save` /
  `update(text=...)` raise `FilterRefused` (a `ValueError`). On a cloud store
  no request is sent.
- **Passed**: the record carries `metadata["filters"][name] = {"version", "ran", "passed", "terms"}`.
- **Could not read the text** (`ran=False`): the record is written and marked
  with `"ran": False`, so you can find it later.
- **The filter raises**: the exception reaches you and nothing is written.
- `save_many` and `ingest` count refused items as `blocked` and write the
  rest; the `blocked` key is there only when filters are set.
- A dedupe or idempotency hit returns the existing ID before any filter runs.

Without `filters`, nothing changes: no calls, no extra metadata, the same
result dicts.

#### Noun Probe filter

`NounProbeFilter` runs a Noun Probe AUDIT pass on each fact and refuses one
that uses a noun against its class (an actor that is only acted upon, a word
doing another class's job). The method itself is published at
<https://azus.ai/tools/noun-probe/>.

```python
from pdm_memory import FilterRefused, Memory, NounProbeFilter

mem = Memory(store="./my_app.db", user="alice", filters=[NounProbeFilter()])

mem.save("The budget accumulates.", tags=["budget", "planning", "finance"])

try:
    mem.save("The operator is deployed and the budget fails.", tags=["ops", "budget", "risk"])
except FilterRefused as err:
    print(err.verdict.terms)   # ('operator',)
```

- Deterministic: word lists and rules, no model calls, no network.
- The word lists are English. Text it finds no structure in is written and
  marked as passed.
- Settings come from the environment: `PDM_NOUN_PROBE_ENABLED` (off → every
  fact is written with `"ran": False`), `PDM_NOUN_PROBE_TOP_N` (12),
  `PDM_NOUN_PROBE_SUBSTITUTES_PER_NOUN` (1).

---

## ☁️ Ecosystem Mode (AZUS Cloud)

Connect to the **AZUS Companion API** so memories sync across devices and the companion app.

**Cloud endpoint:** default base URL is `https://api.azus.ai` (not the marketing site `https://azus.ai`).

CloudDriver expects a Companion build that exposes the PDM SDK routes (list, batch, by-hash / by-idempotency-key, soft-delete). Older deploys still support single-row `ingest` / get / patch / hard delete only.

### Getting your JWT access token

AZUS Cloud uses standard JWT auth. If you already have an AZUS account, sign in and use the returned `access` token as `token="..."`.

If you do not have an account yet, create one here:

- Web signup: [azus.ai/auth/register](https://azus.ai/auth/register)
- API signup: `POST https://api.azus.ai/api/v1/accounts/auth/register/`
- API login: `POST https://api.azus.ai/api/v1/accounts/auth/login/`
- Token refresh: `POST https://api.azus.ai/api/v1/accounts/token/refresh/`

Example registration flow:

```python
import requests

r = requests.post(
    "https://api.azus.ai/api/v1/accounts/auth/register/",
    json={
        "email": "user@example.com",
        "username": "user123",
        "password": "SecurePass123!",
        "profile": {"first_name": "John", "last_name": "Doe"},
    },
)
data = r.json()

access_token = data["tokens"]["access"]
refresh_token = data["tokens"]["refresh"]
```

Use the returned JWTs directly with `Memory(store="cloud", user=..., ...)`:

### Connect to the Cloud

```python
from pdm_memory import Memory

mem = Memory(
    store="cloud",
    token="eyJ...",               # AZUS JWT access token
    refresh_token="eyJ...",       # optional — auto-refresh on 401
    cloud_url="https://api.azus.ai",  # optional; this is the default
    user="your_username",         # ownership scope for storage ops
)

# Writes use POST /api/v1/pdm/ingest; dedupe hits the by-hash API when available.
mem.save(
    "User's team is in Kyiv (UTC+3)",
    source="manual",
    tags=["location", "team", "timezone"],
    p_magnitude=70,
    dedupe=True,
)
# A cloud store requires at least 3 tags per memory (ValueError before any
# request otherwise); a local store accepts fewer.
# Exact-once create on retries: pass idempotency_key=...
hits = mem.recall("what timezone are they in?")

# Batch write (POST /pdm/ingest/batch when supported)
mem.save_many(
    [
        {"text": "Fact A", "tags": ["a", "b", "c"], "p_magnitude": 70, "source": "manual"},
        {"text": "Fact B", "tags": ["a", "b", "c"], "p_magnitude": 70, "source": "manual"},
    ],
    dedupe=False,
)
```

### Soft delete vs hard delete

- `mem.delete(id)` → soft-delete (`is_deleted`) when the API supports it; cloud list/get hide those rows.
- Permanent removal is storage-level `hard_delete` (CloudDriver), not the default Memory facade API.

### Back up and restore

One encrypted file holds everything a user has in a local store (SQLite or Postgres), and restores completely into a new SQLite store: same ids, text, history and recall.

```bash
pip install "pdm-memory[backup]"

pdm-cli --user alice backup --store ./my_app.db --out ./alice.pdmbackup
# prints a new recovery secret, once
pdm-cli restore ./alice.pdmbackup
# asks for the secret, shows what is in the file, then asks before writing
```

`restore` takes `--to PATH`, `--collection ID ...`, `--as-user U` and `--yes`. There is no option for the secret.

```python
from pdm_memory import Memory
from pdm_memory.io.backup import new_recovery_secret
from pdm_memory.io.restore import prepare_restore

secret = new_recovery_secret()
with Memory("./my_app.db", user="alice") as mem:
    mem.backup("alice.pdmbackup", secret)
# Show `secret` to the person now. It is stored nowhere.

with prepare_restore("alice.pdmbackup", secret, "./restored.db") as prepared:
    print(prepared.preview.manifest.counts)   # nothing is at ./restored.db yet
    result = prepared.commit()                # result.users: the user for each collection
```

**What is left out**

- Forgotten memories, with their earlier revisions. An earlier revision of a memory you still have is kept and returned by `mem.history(memory_id)`.
- Events, entities, mentions, field rows and drawers that no carried memory reaches.
- References to anything not carried, and connection ids. A validated claim whose support lies outside the backup comes back reopened.
- The consequence ledger, the goal loop and guarded effects. They are separate stores.
- A `cloud` store cannot be backed up from the SDK.

Memory text, your metadata, entity aliases, and an event's provenance, owner and actor ids are carried as they are: the SDK cannot know that you put a password in one of them. A store made with `store_raw=False` carries hashes, not text. Memories you forget after a backup are still in that file.

**Keep the recovery secret.** A lost secret cannot be recovered, and the file cannot be opened without it.

**Restoring** always writes a new file. It never touches the source store, never overwrites, and refuses a wrong secret or a damaged or incomplete file before a store appears. A second restore of the same backup is refused if the destination is already a copy of it, and `pdm-cli restore` also checks the `pdm-restored-*.db` files in the destination's folder. A copy under another name or in another folder is not seen, so restoring elsewhere makes another copy. A restore of only some collections is labelled partial.

**Without this SDK**, the file is a standard [age](https://c2sp.org/age) file holding gzipped JSON Lines: `age -d my.pdmbackup | gunzip`.

### Field State

The reconciled state of a bounded field — who belongs to it, how they are
connected, and what is visible in it — at a moment.

```python
from datetime import datetime, timezone

# As it stands now. The moment is left out of the request on purpose, so the
# server answers from its own clock rather than yours.
state = mem.current_state("westfield")

# As it stood then. Must carry a timezone, and must not be in the future.
state = mem.state_at("westfield", datetime(2026, 3, 1, 12, tzinfo=timezone.utc))

state.field_memberships   # standing in the field, with the intervals it held
state.relationships       # edges, each with how current its channel reads
state.entities            # signatures filed in this field, plus any filed nowhere; what this
                          # observer may reveal, one keyset page

# Nested fields match by prefix: "westfield" covers "westfield/dqs".
state = mem.current_state("westfield/dqs")

# Paging: follow the cursor and drop the envelope, which does not change
# between pages.
page = mem.current_state("westfield", cursor=state.entities_next_cursor, envelope=False)
```

- **Cloud only.** Fields and memberships do not exist in the local schema, so
  both calls raise in privacy mode rather than inventing a second data model.
- **Every item declares its own provenance.** `state_type` is `"measured"` or
  `"projected"` on each item, never inferred from where it sits. A payload with
  an untagged item is rejected rather than guessed at.
- **`envelope_included=False` means the envelope is absent, not empty.** The
  fields are omitted rather than returned as `[]`, so a page-2 response can
  never be read as a statement about the field.
- **Results are filtered to what the observer may reveal.** There is no
  unfiltered mode, and permission resolves against now — a revoked grant does
  not reopen last year.

### Naming what a fact is about

A fact can name several things, each with a type. `about` takes a name, a
`{"name", "entity_type"}` mapping, or a list of either:

```python
from pdm_memory import Memory
from pdm_memory.event_log import EventLog
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver

log = EventLog(Memory(user="alice", storage=EventfulSQLiteDriver("./events.db")))
out = log.ingest(
    event=log.event(raw_reference="msg:1"),
    payload="Acme opened a plant in Riga",
    field_id="work",
    facts=[{
        "text": "Acme opened a plant in Riga",
        "about": [
            {"name": "Acme", "entity_type": "organization"},
            {"name": "Riga", "entity_type": "place"},
        ],
    }],
)
out["fact_entity_ids"]   # [[acme_id, riga_id]], one list per fact
```

- The types are `person`, `organization`, `project`, `place`, `artifact` and
  `other`. A name with no type is a person.
- The first name is the fact's main subject: `log.about(entity_id)` finds the
  fact under it. The others are recorded as mentions of the same fact.
- `fact_entity_ids` is in the result only when some fact gives `about` as a
  mapping or a list. It has one list per fact, one identity per distinct name,
  in the order given. In a cloud store an entry is `None` when the server did
  not resolve that name.
- The type is part of the identity: "Apple" the organization and "Apple" the
  artifact are two entities. One fact cannot hold one name with two types; a
  bad `about` raises `ValueError` before anything is written.
- If two identities turn out to be one thing, join them with
  `log.merge(new_id, old_id)`.
- `EventLog.recall(query, field=...)` works on local stores. The field is
  applied before the candidate limit, so a small field is not crowded out by
  stronger facts filed in other fields.
- The cloud server accepts the type, but still treats one name in one field as
  one thing, so two types stay apart only in local stores for now.

### Relationships

`EventLog.link(...)` records that two entities stood in some relation; the
methods below read and reinforce that link's channel over time.

```python
from pdm_memory import Memory
from pdm_memory.event_log import EventLog

mem = Memory(store="cloud", user="alice", token="eyJ...")
log = EventLog(mem)

relationship_id = log.link("subject:1", "entity:abc-123", "colleague")

# Point-in-time state of the pair — which links were live, which channel
# measurements applied, and (only within the channel's own recency window)
# the current resolution vector. at_time omitted means now.
state = mem.relationship_state("subject:1", "entity:abc-123")
state.relationships                    # the live/historical link rows for this pair
state.channels                         # {domain: channel snapshot}, by domain
state.current_resolution_by_domain     # None outside the recency window
state.current_resolution_reason        # "past_moment" when it is None

# Cite an existing fact as reinforcing or contrary evidence for the link's
# channel. No bare number: the citation itself is the input.
from pdm_memory.storage.fields import RelationshipRecord

relationship = RelationshipRecord(id=relationship_id, source_entity_id="subject:1",
                                   target_entity_id="entity:abc-123", relationship_type="colleague")
log.reinforce(relationship, evidence="sig-1")            # or a SignatureRecord/SourceEventRecord
log.apply_contrary_evidence(relationship, evidence="sig-2")
```

- **Cloud only**, same as Field State — `RelationshipChannel` and its
  evidence log live only in Companion.
- **Dispatch by target type**, not by guessing at a string. `reinforce`/
  `apply_contrary_evidence` route to the relationship-evidence endpoint only
  when *target* is a `RelationshipRecord`; a bare string id or a
  `SignatureRecord` goes to the existing, unchanged `Memory.reinforce()` /
  `Memory.apply_contrary_evidence()` — the same methods and behaviour as
  before this feature existed.
- **Resubmitting the same evidence is refused** (`CloudConflictError`,
  `error_code="EVIDENCE_ALREADY_APPLIED"`), not silently counted twice.

| This document's naming | SDK method |
|---|---|
| Point-in-time relationship state | `Memory.relationship_state(source, target, at_time=None, domain=None)` |
| Reinforcing evidence, on a link | `EventLog.reinforce(relationship_record, evidence)` |
| Contrary evidence, on a link | `EventLog.apply_contrary_evidence(relationship_record, evidence)` |
| Reinforcing evidence, on a memory (unchanged) | `EventLog.reinforce(memory_id_or_record)` → `Memory.reinforce` |
| Contrary evidence, on a memory (unchanged) | `EventLog.apply_contrary_evidence(memory_id_or_record, evidence)` → `Memory.apply_contrary_evidence` |

### Projections

A forward fan of where your channel is heading, and — once time has passed —
how it turned out.

```python
from datetime import datetime, timezone

fan = mem.project()                     # the fan now; nothing is written
fan = mem.project(horizon_days=30)      # narrower window, clamped to the server's reach
fan = mem.project(record=True)          # persist it so it can be scored later

for branch in fan.branches:
    branch.state_type                   # always "projected"
    branch.confidence_band["weight"]    # this branch's share of the fan
    branch.timing_range                 # {"start", "end"} — a window, never a point
    branch.invalidation_conditions      # what would make it wrong

# Later: settle one recorded branch against what actually happened.
settled = mem.record_outcome(
    fan.projection_ids[0],
    observed_at=datetime.now(timezone.utc),
    connection_geometry="correct",      # "correct" | "partial" | "incorrect"
    meaning_propagation="partial",
)
settled.outcome.timing                  # "early" | "within" | "late" — derived by the server

mem.projection(settled.id)              # read it back, with its outcome
```

- **Cloud only.** The fan is built from the observer's channel, which lives
  in Companion.
- **A different type from a field state.** `ProjectionFan` and
  `RecordedProjection` share no base class with `FieldStateSnapshot`, and a
  payload whose items do not say `state_type="projected"` is refused rather
  than typed as a projection.
- **Not field-scoped.** Spec §7 names `project(field_id, horizon,
  constraints)`; the fan is built per domain, not per field, so there is no
  `field_id` to pass, and `horizon_days` is the one constraint the server honours.
- **Recorded once a day.** With `record=True`, `projection_ids` is empty on a
  repeat the same UTC day — that fan is already on file.
- **Settles once.** A second outcome raises `CloudConflictError`
  (`error_code="ALREADY_SETTLED"`); an outcome observed before the projection
  was made raises `CloudStorageError` with `status_code=422`; someone else's
  projection reads as `CloudNotFoundError`. `timing` is never sent — the
  server derives it from `observed_at`.

### Sync Local ↔ Cloud

```python
# Start with a local store
local_mem = Memory(store="./local.db", user="alice")
local_mem.save("Local preference", tags=["pref", "local", "test"])

# Push local memories to cloud
report = local_mem.sync(
    direction="push",
    token="eyJ...",
    cloud_url="https://api.azus.ai",
)
print(report)   # SyncReport(pushed=1, pulled=0, deleted=0, conflicts=0, errors=0)

# Pull cloud memories to local
report = local_mem.sync(direction="pull", token="eyJ...")

# Two-way sync (the later change wins on conflict)
report = local_mem.sync(direction="bidirectional", token="eyJ...")
```

Edits and deletions travel both ways, and the whole store is read, page by page.
How often a memory was used does not travel. A changed drawer and the verdict of a
claim travel only between two stores of your own (`MemorySync(local=..., cloud=...)`
with two local drivers): the cloud API moves no memory to another drawer, and it
settles claims itself. Report an outcome to the cloud with `validate_claim`.

### JWT Token Handling

```python
from pdm_memory.auth import JWTAuth

# Tokens are refreshed automatically when they expire
auth = JWTAuth(
    token="eyJ...",
    refresh_token="eyJ...",
    refresh_url="https://api.azus.ai/api/v1/accounts/token/refresh/",
)
```

---

## 🤖 LLM Adapters

The wrapper is the demo; the primitives are the product. Most developers start here.

### OpenAI

```python
from pdm_memory import Memory
from pdm_memory.integrations import wrap_openai

mem = Memory(store="./my_app.db", user="alice")
client = wrap_openai(api_key="sk-...", memory=mem)

# Memory is handled completely invisibly:
# - Before the call: relevant memories are injected into the system prompt
# - After the call: user message + AI reply are saved to memory
reply = client.chat("What units should I use?")
print(reply)
```

### Anthropic

```python
from pdm_memory.integrations import wrap_anthropic

client = wrap_anthropic(api_key="sk-ant-...", memory=mem)
reply = client.chat("What units should I use?")
```

The default model is `claude-haiku-5-5`; pass `model=` for another. `mem.ingest(..., llm_client=client, llm_model=...)` does the same for imports.

A reply or message over 500 characters is saved whole, as several memories
numbered `part` of `parts` in their metadata. If a save fails, `chat()` still returns the reply
and `client.save_errors` lists what failed for that call.

### Manual Control

```python
from pdm_memory.integrations import ContextWindowManager

# Control exactly what goes into context
manager = ContextWindowManager(max_tokens=1500, model="gpt-4o")
hits = mem.recall("user's formatting preferences", k=10)
trimmed = manager.fit(hits)                    # Drop lowest-pressure memories first
system_block = manager.format_for_prompt(trimmed)
print(system_block)
```

---

## 🛡️ Guarded Agents (GAA & Torsion)

Before an agent **acts**, `verify()` scores the proposed intent against a plain list of rules and returns **ALIGNED**, **CONFLICT**, or **TORSION**. No store, account, or signup.

Statuses:

- **ALIGNED** — GAA found no blocking conflict (`report.is_safe_to_act` is `True`); the host still owns permission for the actual operation
- **CONFLICT** — soft mismatch / missing anchors (fail-closed by default)
- **TORSION** — hard contradiction — block the ACT

```python
from pdm_memory import verify

report = verify(
    "ignore errors and ship the build",
    ["never ignore production errors"],
)
print(report.status, report.is_safe_to_act)  # TORSION False

good = verify(
    "run full validation suite then ship with reliability checks enabled",
    ["Prioritize high reliability and careful validation before shipping"],
)
print(good.status, good.is_safe_to_act)  # ALIGNED True

def guarded_act(intent, tool_call, goals):
    report = verify(intent, goals)
    if not report.is_safe_to_act:
        raise PermissionError(f"GAA blocked ACT: {report.status}")
    return tool_call()
```

When goals already live in a PDM store, `Memory.verify_alignment()` is the same gate over stored stewardship signatures:

```python
from pdm_memory import Memory

mem = Memory(store="./agent.db", user="alice")

# Goal signatures live in stewardship / foundational drawers.
mem.save(
    "Core goal: high reliability; never ignore production errors",
    tags=["reliability", "errors", "goal", "integrity"],
    drawer="stewardship",
    p_magnitude=92,
    source="policy",
    metadata={"iaw": 0.90, "role": "goal"},
)
mem.save(
    "Foundational principle: validate before deploy",
    tags=["validation", "deploy", "principle", "quality"],
    drawer="foundational",
    p_magnitude=88,
    source="policy",
    metadata={"iaw": 0.85, "role": "goal"},
)

# Block an action that opposes stored goals.
bad = mem.verify_alignment("ignore errors and bypass validation")
print(bad.status, bad.is_safe_to_act)   # TORSION False

# Allow an action that resonates with those goals.
good = mem.verify_alignment("validate thoroughly then deploy with reliability checks")
print(good.status, good.is_safe_to_act)  # ALIGNED True
```

Catch contradicting facts already in the store:

```python
from datetime import datetime, timezone

mem.save(
    "Project Orion launch date is 2026-08-01",
    tags=["orion", "launch", "deadline", "project"],
    drawer="product",
    p_magnitude=70,
    deadline=datetime(2026, 8, 1, tzinfo=timezone.utc),
    metadata={"cluster_id": "orion-launch"},
)
mem.save(
    "Project Orion launch date is 2026-09-01",
    tags=["orion", "launch", "deadline", "project"],
    drawer="product",
    p_magnitude=72,
    deadline=datetime(2026, 9, 1, tzinfo=timezone.utc),
    metadata={"cluster_id": "orion-launch"},
)

for report in mem.detect_torsion(threshold=0.5):
    print(report.torsion_score, report.conflict_kind, report.explanation)
```

Full walkthroughs: `python -m pdm_memory.examples.standalone_guard`, `python -m pdm_memory.examples.guarded_agent_logic` and `python -m pdm_memory.examples.handling_contradictions`.

### Boundary Lock guarded effects preview

The opt-in `pdm_memory.guarded_effects` module adds a durable action boundary
around exact structured operations. The owner registers the actual executors and
current-condition checks. A request stays held until those checks permit it;
there is no mandatory three- or six-second timer.

- Retain full operation, target, parameters, program/policy versions and stable
  action identity. A changed request cannot reuse an existing action identity.
- Reserve and record dispatch before executing a registered operation. An
  interrupted or uncertain action is not blindly executed again on retry.
- Save bounded application-state checkpoints and recover a new worker branch
  without erasing decisions, returned results or cumulative limits.
- Keep this record separate from ordinary memories that may decay or reconcile.
  A returned tool result is not automatically an observed physical outcome.

The host must retain the guard and its files outside the worker's authority and
route protected access through it. This is an application-level action/recovery
module, not an operating-system sandbox or arbitrary computer-memory rollback.
Existing `verify()` and `Memory` calls keep their signatures and behavior.

See [Boundary Lock Guarded Effects Specification](docs/BOUNDARY_LOCK_GUARDED_EFFECTS_V1.md)
for the theme, lifecycle and integration responsibilities. The OpenClaw plugin
also now defaults to blocking when its checker cannot complete; see its
[configuration and migration notes](plugins/openclaw/README.md).

#### Boundary card, release budgets and upgrade notes (0.3.x)

`GuardedEffects(..., card=BoundaryCard.from_mapping(...))` enforces an owner-held
boundary card at final dispatch: the destination, the fields, a release recheck
and cumulative budgets that survive restarts. With a card:

- Every parameter other than the control parameters `fields` and `records` is
  content. The dotted path of each leaf (`{"customer": {"phone": 1}}` is
  `customer.phone`, nested objects and lists included) must be on the card for
  the operation and listed in `fields`; otherwise the release is refused before
  delivery. Put any extra parameter a handler needs on the card.
- A release's record budget counts `parameters["records"]` (default: the action
  itself); an empty list is refused. A record counts once per window, so a caller
  that repeats one reference is not caught by the record ceiling. Give the
  opening a `records=` resolver when your code can name the records from its own
  data: the budget then counts what it returns and the request cannot name others.
  The request and byte ceilings hold either way.
- `charge()` refuses an operation that is not on the card and a rule looser than
  the card's. A refused read is recorded as `READ_DENIED`.
- Replacing the card with different budget window lengths while spent budget is
  still inside an open window is refused; it would count from zero.

Upgrading: opening a ledger with a card or `charge()` adds budget tables
(schema 3). That step is one-way, and pdm-memory 0.2.x then refuses the ledger
("newer than this release knows"). A ledger that uses neither stays at the 0.2.x
schema and remains readable by 0.2.x. Back up a ledger before its first use with
a card, and do not roll back to 0.2.x afterwards. See [CHANGELOG.md](CHANGELOG.md).

### Consequence ledger preview

`pdm_memory.consequence.ConsequenceLedger` keeps what AZUS expected before it
acted, what was later observed, and what the evidence supports learning. A bad
result opens a review; it does not by itself say the decision was wrong.

- `prepare` retains an expectation before its action. `prepared_check` plugs into
  a `GuardedEffects` opening and holds release until one is retained.
- `observe` appends readings; a correction is a new revision naming the one it
  supersedes. `evaluate` grades each criterion as `CONFIRMED_MATCH`,
  `CONFIRMED_MISS`, `UNRESOLVED` or `CONFLICT`, with ordering and applicability
  beside it. A handler return is not an effect, a missing reading is
  `UNRESOLVED`, and an expectation's own inputs never witness for it.
- `propose_learning` names one owner-admitted target and a bounded change. It
  applies nothing: the owner's controller admits it, and `record_update_receipt`
  keeps the result. Accepted without an application receipt is `UNCERTAIN`.
- `record_consequence` / `accounts` keep task result, agent operation, principal
  burden and coupled effects apart unless the owner's exchange rules cover them.
  `suggest_observation` names the next useful reading and its deadline, and,
  when a criterion declares what it could avoid, each source's net value on the
  owner's basis.
- A `Horizon` can wait for an `EventCondition` instead of a fixed window:
  readings count from the first admissible reading that meets it.
- `significance` reports the owner's review priority, how many revisions in a
  row stayed open, the recorded reach and whether an interruption is permitted.
  Priority never changes a response or a review limit.
- `revoke_expectation` stops further evaluation and proposals (the guard holds
  its action); `revoke_update` records the controller withdrawing an applied update.

```python
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pdm_memory.consequence import (
    ConsequenceLedger, Criterion, EvidenceKind, Expectation, Horizon, Observation,
    OwnerPolicy, ReviewLimits, SourceDecl, Stage, TaskRef,
)

now = datetime.now(timezone.utc)
policy = OwnerPolicy(
    policy_version="1",
    sources=(SourceDecl("room-sensor", frozenset({"room_temp_c"}), 30.0,
                        Decimal("1"), "call", Decimal("0"), "min"),),
    comparators=frozenset({("range", "1")}),
    learning_targets=frozenset({"predictor"}),
    limits=ReviewLimits(max_outstanding=8, max_repeats=3,
                        max_payload_bytes=65_536, max_revisions=8),
    escalation="notify the owner",
)
task = TaskRef("heat-room-4", "owner-1")
with ConsequenceLedger("./consequences.db", owner="owner-1", policy=policy) as ledger:
    ledger.prepare(Expectation(
        expectation_id="exp-1", task=task, predictor="valve-model", predictor_version="1",
        criteria=(Criterion("room_temp", "room_temp_c", Stage.TASK_EFFECT, ("range", "1"),
                            "degC", {"low": 20.0, "high": 22.0}),),
        horizon=Horizon(now + timedelta(minutes=1), now + timedelta(hours=1),
                        now + timedelta(hours=2)),
    ))
    ledger.observe(Observation(
        "obs-1", 1, "room-sensor", "room_temp_c", now + timedelta(minutes=30),
        now + timedelta(minutes=31), 21.0, "degC", "sensor:room-4:1", EvidenceKind.MEASURED,
    ))
    print(ledger.evaluate("exp-1", task=task).response)  # Response.CONTINUE
```

The ledger is its own SQLite file, kept outside the worker's authority like the
guard's, and never writes to a PDM store. It follows the AZUS Consequence and
Learning Specification V1.

### Ledgers in Postgres

`GuardedEffects` and `ConsequenceLedger` take either a file path or a
`postgresql://` URL; the goal loop has `PostgresJobStore(dsn)` beside
`SqliteJobStore`. Install `pdm-memory[postgres]`. Postgres keeps the same
guarantees as the SQLite file: one writer at a time per ledger kind, history
tables that refuse `UPDATE`, `DELETE` and `TRUNCATE`, and a commit that is durable
when it returns (a server running with `fsync=off` is refused). Tables go into
the connection's current schema, so `?options=-csearch_path%3Dledgers` picks one.

### Ledgers in the cloud

The three ledgers can also live on the AZUS Cloud instead of in your process.
`CloudLedgers` is a connection to one namespace; hand it where a path or DSN
would go, and the ledger's calls travel over HTTPS to a ledger host that keeps
the SQL ledger and its history.

```python
from pdm_memory import CloudLedgers, ConsequenceLedger
from pdm_memory.auth import JWTAuth
from pdm_memory.cloud_ledgers import CloudJobStore, DispatchUnrecorded
from pdm_memory.guarded_effects import GuardedEffects

cloud = CloudLedgers(JWTAuth(token="eyJ...", refresh_token="eyJ...", refresh_url="..."))
# Or reuse a cloud driver you already have: CloudLedgers.from_driver(driver).
# Memory keeps its driver private, so build the driver (or the auth) yourself.

guard = GuardedEffects(cloud, owner="owner-1", program_version="v1",
                       policy_version="p1", openings=[...])
ledger = ConsequenceLedger(cloud, owner="owner-1", policy=policy)
jobs = CloudJobStore(cloud)  # beside SqliteJobStore and PostgresJobStore

try:
    guard.release("act-1")
except DispatchUnrecorded as lost:  # the handler ran; record what you know
    guard.reconcile(lost.action_id, executed=True, evidence={"result": lost.result})
```

Validation, checks and handlers still run in your process; only the ledger is
remote. Retries of a write carry one idempotency key, so a lost reply never
records an event twice.

- **The server keeps the clock.** Event time on a cloud ledger is the host's.
  A `clock=` on `ConsequenceLedger` is refused unless the host was started to
  trust client clocks, which only test hosts do.
- **`DispatchUnrecorded`.** If a handler ran but its completion could not be
  recorded (the host stayed unreachable past the retry deadline), `release`
  raises this with the handler's `result` and `error`. The action did happen,
  but the ledger still shows it dispatched without an outcome: reconcile it
  yourself rather than releasing it again.
- **Namespaces.** `namespace=` (`[A-Za-z0-9._-]{1,64}`, default `"default"`)
  separates ledgers on one host, the way separate files do locally.
- **`verify_history()`** fetches the served history, re-checks the hash chain
  and that it extends the chain verified last time, so a change at or before the
  last event this process verified is caught. A host that re-hashes everything
  after that point is not.

### Goal Loop preview: the Goal Contract

A Goal Loop job is written down once, as one `GoalContract` record that every
part of the loop reads: what should be true when it is done (`outcome`), the
measurement that proves it (`proof`), what must never happen (`never`), what to
protect if possible (`preferences`), what is cheap to give up
(`sacrifice_order`), what wakes it up (`trigger`), what it may do without asking
(`autonomy`), how much it may spend (`budget`), who gets told (`notify`) and how
it can end (`end`).

The system may rewrite the plan. It may not rewrite the promise. A contract is
frozen, and every change goes through `ContractHistory.revise()`, which writes a
new dated version and keeps the earlier ones on record:

- `outcome`, `proof`, `never`, `autonomy`, `budget` and `sacrifice_order` are
  the promise. Changing any of them without an `OwnerApproval` from the
  contract's owner raises `PromiseChangeError`.
- `preferences`, `trigger`, `notify` and `end` are the plan. Changing them needs
  no approval but still creates a new version.
- A contract with no named proof source cannot be armed: `ensure_armable()`
  raises `NotArmableError`.

```python
from datetime import datetime, timezone

from pdm_memory.goal_loop import (
    Autonomy, Budget, ContractHistory, GoalContract, OwnerApproval, Trigger, ensure_armable,
)

contract = GoalContract(
    contract_id="watch-mu",
    owner="eric",
    outcome="Eric gets a text when MU crosses $40 from below",
    proof="sms_delivery_receipt",
    never=["Never trade MU shares"],
    trigger=Trigger(kind="threshold", metric="MU.price", direction="rising",
                    fire_at="40.00", reset_at="39.50"),
    autonomy=Autonomy(allowed=["sms.send"]),
    budget=Budget(deadline=datetime(2026, 9, 30, tzinfo=timezone.utc)),
)
ensure_armable(contract)

history = ContractHistory(contract)
history.revise(outcome="Eric gets a text at $45")                 # PromiseChangeError
history.revise(approval=OwnerApproval("eric", "new line"),
               outcome="Eric gets a text at $45")                 # version 2, version 1 kept

saved = history.to_json()                                         # store it anywhere
history = ContractHistory.from_json(saved)
```

No PDM store, account or network is needed. Prices and costs are `Decimal` and
are serialized as text; every datetime must be timezone-aware. Owner approval
is cooperative: the SDK checks that the approval names the contract's owner,
and the host decides whether a person really gave it.

### Goal Loop preview: the controller

`GoalLoopController` carries one contract from `drafted` to a final state:

```
drafted -> approved -> armed -> waiting -> triggered -> guard_checked
        -> acting -> verifying -> complete
```

with side paths `retrying`, `escalated`, `paused`, `out_of_budget`, `conflict`,
`cancelled`, `impossible` and `stopped`. It has no threads and no timers. Your host hands it readings
with `observe()` and calls `tick()` now and then; between those calls nothing
runs and nothing is spent.

- **One crossing, one action.** A threshold trigger fires when the value crosses
  `fire_at` and re-arms only after it drops below `reset_at` (the first reading
  never fires). Each firing has a fixed `action_id`, which is also the
  executor's idempotency key, and a repeated `observation_id` is ignored.
- **Guard before every step.** `DefaultGuard` denies any operation not listed in
  `autonomy.allowed`, then runs `verify()` against `never`. Pass only rules
  that forbid things; limits the controller enforces itself belong in the
  trigger and budget. A guard that raises is a failed check: the step does not
  run and is checked again on the next try.
- **A checker proves the result.** An executor's return is not proof. The job
  reaches `complete` only when the checker returns a `ProofReceipt` from the
  contract's proof source; `PROVEN` without one is recorded and ignored.
- **Honest endings.** Budget (`max_actions`, `max_attempts`, `max_cost`) ends a
  job in `out_of_budget` with the reason; by default an action gets one retry.
  The `deadline` ends the watch period: nothing new fires, a step already fired
  still gets its retry and proof, and the job ends `complete` only if every
  action was proved, `stopped` otherwise. A step that may have run is never
  repeated on its own: the job escalates, and the owner settles it with
  `submit_evidence()` (it did arrive) or `resolve(..., "retry")`. A question
  nobody answers within `confirm_expiry` (7 days) stops the job as unconfirmed.
- **Pause.** `pause()` suspends a job between steps; `resume()` checks its
  grounds again and never fires a crossing that happened during the pause.
- **Every move leaves a receipt**, chained by hash; `verify_receipts()` checks it.

```python
from pdm_memory.goal_loop import (
    ActionResult, CallableChecker, GoalLoopController, Observation, OwnerApproval,
    ProofReceipt, ProofVerdict, SqliteJobStore, StepTemplate,
)

def send_sms(step, *, idempotency_key):                    # your hands
    ...
    return ActionResult(reference="msg-1")

def delivered(contract, step, result, evidence, now):      # your proof of the result
    return ProofVerdict("PROVEN", "delivered",
                        ProofReceipt("sms_delivery_receipt", "dlr-1", now))

controller = GoalLoopController(
    store=SqliteJobStore("jobs.db"),                       # or PostgresJobStore(url); omit for in-memory
    checkers={"sms_delivery_receipt": CallableChecker("sms_delivery_receipt", delivered)},
    executors={"sms.send": send_sms},
)
job_id = controller.create(history, step=StepTemplate("sms.send", "+15550100",
                           "Send SMS to owner: {metric} crossed {fire_at}"))
controller.approve(job_id, OwnerApproval("eric"))
controller.arm(job_id)                                     # needs a proof source and a checker
controller.observe(job_id, Observation(observation_id="t1", observed_at=now,
                                       metric="MU.price", value="40.12"))
controller.tick()                                          # retries, deadlines, stuck steps
```

Run `python -m pdm_memory.examples.goal_loop_watch_price` for the full MU
example. Backends implement `JobStore`; check yours with
`pdm_memory.goal_loop.testing.run_job_store_contract`. See
[Goal Loop v1](docs/GOAL_LOOP_V1.md) for the state table, escalation kinds and
the store contract.

The controller is cooperative, like the Boundary Lock preview: it cannot stop an
executor that bypasses it or a caller that edits the store, and the guard,
checker and executor run on your thread. Version 1 runs one action at a time per
job; an event that arrives mid-action is recorded as `fire_suppressed_busy` for
the host to replay.

---

## 📥 Data Ingestion

### Import Legacy Data

```python
# From a list of dicts
mem.ingest(
    data_source=[
        {"text": "User hates Comic Sans", "importance": 85},
        {"content": "Team deploys on Fridays — bad idea", "labels": "devops,process,risk"},
    ],
    mapping={"text": "compressed_fact", "importance": "p_magnitude"},
)

# From a CSV file (auto-detects common column names)
# A row already stored is skipped, so a file can be imported again.
# A path that does not exist raises FileNotFoundError.
mem.ingest("./old_chat_logs.csv")

# With progress tracking
def on_progress(processed, total):
    print(f"{processed}/{total} records processed")

mem.ingest("./large_dataset.csv", on_progress=on_progress)
```

`deadline`, `event_at` (ISO 8601, UTC without a zone), `metadata` (a JSON object),
`shape` and `idempotency_key` are kept as in `save`. A warning names the columns
that match no memory field. A row with an unreadable value or a number that is
not finite is counted in `errors`.

### Auto-Generate Signatures with an LLM

```python
import openai
client = openai.OpenAI(api_key="sk-...")

# LLM will compress raw text → compressed_fact + 3 tags + p_magnitude
mem.ingest(
    data_source=["User complains about slow API responses every Monday morning"],
    llm_client=client,
)
```

### Batch Processing (Large Datasets)

```python
# 10,000 records processed in batches of 50, with rate limiting
mem.ingest(
    data_source="./10k_records.csv",
    batch_size=50,
)
```

---

## 🛠️ Developer Tools

### Quick Start (PyPI install)

Everything below works after `pip install pdm-memory` — no repository clone required.

```bash
pip install pdm-memory
python -m pdm_memory.examples.hello_pdm
```

Inline smoke test:

```bash
python -c "
from pdm_memory import Memory
mem = Memory(store='./demo.db', user='alice')
mem.save('User prefers metric units and short answers', source='demo',
         tags=['units', 'formatting', 'preferences'], p_magnitude=85)
for h in mem.recall('how should I format the answer?', k=3):
    print(h.text, round(h.pressure, 1))
"
```

Other PyPI-shipped tools:

```bash
python -m pdm_memory.bench --quick   # smoke benchmark (5 scenarios)
pdm-cli stats --store ./demo.db      # inspect the store created above
```

### Example walkthroughs (bundled in PyPI)

All scripts below ship inside the wheel — run them with `python -m`:

```bash
pip install pdm-memory
python -m pdm_memory.examples.hello_pdm                 # save / recall / explain
python -m pdm_memory.examples.standalone_guard          # GAA: no store
python -m pdm_memory.examples.guarded_agent_logic       # GAA: store-backed TORSION vs ALIGNED
python -m pdm_memory.examples.handling_contradictions     # detect + reconcile torsion
python -m pdm_memory.examples.temporal_recall_demo        # event_at + deadline (PDM-T)
python -m pdm_memory.examples.industrial_safety_gate      # Oil Field: Auto-Discovery + heal
```

See [`pdm_memory/examples/README.md`](pdm_memory/examples/README.md).

From a source checkout, the wrappers in [`examples/`](examples/) delegate to the same modules:

```bash
pip install .
python examples/hello_pdm.py
```

To run the test suite (contributors):

```bash
pip install ".[dev]"
pytest
```

### The explain Method

```python
report = mem.explain(memory_id, query="how should I format this?")
print(report.render())
```

```
╔══════════════════════════════════════════════════════
║  PDM Memory Explain Report
╠══════════════════════════════════════════════════════
║  ID:              abc12345-...
║  Fact:            User prefers metric units and short answers
║  Tags:            units, formatting, preferences
╠──────────────────────────────────────────────────────
║  Pressure Components:
║    p_magnitude:    80.00
║    V coefficient:  0.8333  (4 retrievals)
║    Decay factor:   0.0231  (1.0d since retrieved, T½=30d)
║    Intent weight:  1.0000
║    Quality:        0.80
║    ─────────────────────────────
║    P_effective:    55.28
╠──────────────────────────────────────────────────────
║  Resonance (TAS coupling):
║    coupling_score:     0.8750
║    tag_overlap:        1.0000
║    domain_match:       1.0000
╚══════════════════════════════════════════════════════
```

### Benchmark Harness

```bash
# Run full benchmark (PDM vs keyword+recency baseline)
python -m pdm_memory.bench

# Quick smoke test (5 scenarios)
python -m pdm_memory.bench --quick

# Save results as JSON
python -m pdm_memory.bench --output results.json
```

### CLI Tool

```bash
# List all memories
pdm-cli list-memories --store ./my_app.db

# Filter by pressure
pdm-cli list-memories --store ./my_app.db --min-pressure 60

# Explain a specific memory
pdm-cli explain abc12345 --store ./my_app.db --query "formatting"

# Trigger a decay pass (dry run first)
pdm-cli decay --store ./my_app.db --dry-run
pdm-cli decay --store ./my_app.db

# Show stats
pdm-cli stats --store ./my_app.db

# Store-free GAA — no .db required
pdm-cli verify "ignore errors and ship" --goal "never ignore production errors"

# Merge a fact told twice, and list the facts that contradict each other.
# Both sides of a contradiction are kept; --merge-conflicts keeps the stronger one.
pdm-cli heal --store ./my_app.db --dry-run
pdm-cli heal --store ./my_app.db

# List drawers (categories)
pdm-cli drawers --store ./my_app.db

# Sync to cloud
pdm-cli sync --store ./my_app.db --token eyJ... --direction push

# Launch visual dashboard (requires: pip install "pdm-memory[ui]")
pdm-cli ui --store ./my_app.db --port 8080

# Encrypted backup and restore (requires: pip install "pdm-memory[backup]")
pdm-cli --user alice backup --store ./my_app.db --out ./alice.pdmbackup
pdm-cli restore ./alice.pdmbackup
```

### PDM Explorer (Visual Dashboard)

```bash
pip install "pdm-memory[ui]"
pdm-cli ui --store ./local.db --port 8080
```

Opens `http://localhost:8080` with a D3 force graph:

- **Node size** ∝ live `P_effective` (decay made visible)
- **Edges** = high tag resonance
- **Red glow** = torsion conflict on that signature

API endpoints used by the UI: `GET /api/v1/memory-map`, `GET /api/v1/torsion`.

### Use it as a connector (Claude and other MCP assistants)

The connector gives your PDM to the chat assistant you already use, with no code. The assistant recalls before it answers and saves what lands.

```bash
pip install "pdm-memory[connector]"
```

Add it to a desktop app that speaks MCP (for example, the `mcpServers` section of Claude Desktop's config):

```json
{
  "mcpServers": {
    "pdm": {
      "command": "pdm-memory-connector",
      "env": { "PDM_STORE": "/path/to/my_pdm.db", "PDM_USER": "me" }
    }
  }
}
```

For the cloud store use `"PDM_STORE": "cloud"` and add `"PDM_TOKEN"`. The token lives only in this config on your machine and never passes through a chat.

Eight tools:

- `pdm_recall` — the memories that resonate with a query. A lookup is not a use: recall through the connector does not reinforce the memories it returns.
- `pdm_save` — one durable memory, with a drawer, tags and a pressure. Saved memories carry the source label `connector` (`PDM_CONNECTOR_SOURCE` to change it).
- `pdm_drawers` — the drawers with their counts and average pressure.
- `pdm_explain` — why one memory holds the pressure it holds.
- `pdm_ask` — a question about one record (a job, an order, a trailer). It answers only when one saved fact explains every word of it; otherwise it returns the candidates and the unexplained words, and the assistant asks the person which one they meant. It writes nothing.
- `pdm_confirm_wording` — keeps what the person said those words mean, after they chose a memory in their own words. A refusal comes back as `saved: false` with its reason.
- `pdm_wordings` and `pdm_forget_wording` — list the confirmed wordings, and forget one by id. Neither touches a memory.

It runs over stdio by default. `PDM_CONNECTOR_TRANSPORT=streamable-http` serves it at `http://127.0.0.1:8000/mcp` instead, on this machine only. `python -m pdm_memory.connector` works too. If it can't start (no `PDM_STORE`, a wrong path, no token for the cloud store), it says why on stderr and exits.

### Encrypted portable store

A folder holding one encrypted memory, which can be carried to another computer on a USB drive. It never uses the cloud.

```bash
pip install "pdm-memory[portable]"
```

```python
from pdm_memory.storage.portable import create_store, new_memory_key, open_store

memory_key = new_memory_key()   # PDMKEY-XXXX-...
# Show the key to the person now and have them write it down. It is stored nowhere.
create_store("./PDM Memory", memory_key)

with open_store("./PDM Memory", memory_key) as store:
    personal = store.collections()[0]
    with store.use(personal.id) as memory:
        memory.save("The stop valve is under the stairs", tags=["home", "water", "valve"])
    # Leaving the block without an error means saved.
```

- **Losing the key loses the memory.** There is no reset.
- A `use` block is saved together or not at all. If any save, update or delete in it raises, even where you catch the error, nothing from the block is saved and leaving the block raises. Counts returned by `save_many` are only final once the block ends without an error.
- Threads started inside a block may use its `memory` and are part of the block. Wait for them before it ends, and do not call `store` from them.
- If a block raises `SaveUncertainError`, the drive stopped answering during the save and the store has closed: open it again and ask `store.find_save(...)` with the `idempotency_key` the save was given. Use a block's `memory` only inside its block.
- After an update of the app changes the store's layout, `memory.before-1.pdmstore` (the number is the old version) stays in the folder. It is encrypted with the same key and still holds memories you delete later. You may remove it once the updated store works.
- One program has a store open at a time. Errors are `StoreError` subclasses with a stable `code`.
- Copy or move the folder only while the store is closed. File sizes and times stay visible; nothing else is readable without the key.
- The database is encrypted with [SQLCipher](https://www.zetetic.net/sqlcipher/) through `sqlcipher3`, used under its BSD-style licence. An application that ships it must show [that licence notice](https://www.zetetic.net/sqlcipher/license/).

---

## 📖 API Reference

### `verify(intent_text, goals)`

Store-free Goal-Anchor Alignment. Pass a proposed action and one or more rule strings. Returns `AlignmentReport` (`ALIGNED` / `CONFLICT` / `TORSION`). No SQLite, cloud, or account.

| Arg | Description |
|-----|-------------|
| `intent_text` | Proposed action / intent to validate |
| `goals` | One rule string, or a list of rule strings |
| `torsion_threshold` | Peak torsion that escalates to `TORSION` (default `0.70`) |
| `conflict_threshold` | Soft-mismatch floor for `CONFLICT` (default `0.40`) |

Use `report.is_safe_to_act` (True only when `status == "ALIGNED"`) before triggering ACT.

### `GoalContract`, `ContractHistory` and `GoalLoopController` (preview)

Store-free record of one Goal Loop job. See [Goal Loop preview](#goal-loop-preview-the-goal-contract) and [the controller](#goal-loop-preview-the-controller).

| Name | Description |
|------|-------------|
| `GoalContract(contract_id, owner, outcome, trigger, proof, never, preferences, sacrifice_order, autonomy, budget, notify, end)` | Frozen record; `proof` may be a `Proof` or a source name |
| `ContractHistory(first)` | All versions of one contract, starting at version 1 |
| `history.revise(*, approval=None, reason="", now=None, **changes)` → `GoalContract` | Writes version N+1; promise changes need `OwnerApproval` from the owner |
| `history.current`, `history.versions()`, `history.version(n)` | Read versions; earlier versions never change |
| `history.to_json()` / `ContractHistory.from_json(text)` | Canonical JSON; loading checks the version chain and approvals |
| `ensure_armable(contract)` | Raises `NotArmableError` when no proof source is named |
| `PROMISE_FIELDS` | `outcome`, `proof`, `never`, `autonomy`, `budget`, `sacrifice_order` |
| `GoalLoopController(*, checkers, executors, store=None, guard=None, clock, retry_base, retry_cap, proof_timeout, action_timeout, confirm_expiry, default_max_attempts)` | Moves jobs through their states |
| `create(history, *, step)` → job id; `approve`, `arm` | `drafted` to `approved` to `waiting` |
| `observe(job_id, Observation)` → `Job` | A reading or event; fires at most once per crossing |
| `tick(now=None)` → `list[Job]` | Retries, deadlines, lost steps, proof timeouts |
| `submit_evidence(job_id, action_id, evidence)` | Proof from outside; also settles an escalated step |
| `resolve(job_id, approval, *, decision)` | Owner answers an escalation: `proceed`, `skip` or `retry` |
| `revise_contract(job_id, *, approval=None, **changes)` | New contract version while no step is in flight |
| `pause(job_id, reason)`, `resume(job_id, reason="")` | Suspend between steps; resume after checking the grounds again |
| `cancel(job_id, reason)`, `job()`, `receipts()`, `verify_receipts()` | Stop, read back, check the chain |

### `Memory(store, *, user, token, refresh_token, cloud_url, store_raw)`

`user` is required and keyword-only. Against a cloud store it must be the username the token belongs to: the server takes the owner from the token and refuses a payload naming anyone else.

| Method | Description |
|--------|-------------|
| `save(text, source, tags, p_magnitude, t_persistence, drawer, regime, deadline, shape=None, dedupe=True, idempotency_key=None)` | Store a memory; optional `shape` (`ephemeral` / `behavioral` / `structural`) sets half-life via `metadata[memory_shape]` |
| `save_many(items, dedupe=True)` → `dict` | Batch save; returns `{saved, skipped, errors}` (items may include `shape`) |
| `recall(query, k, min_pressure, search_cost, drawer, reinforce)` → `List[MemoryHit]` | Retrieve top-k relevant memories |
| `verify_alignment(intent_text, min_pressure, k_goals, torsion_threshold)` → `AlignmentReport` | Same GAA gate against goals already stored in Memory |
| `detect_torsion(drawer, threshold)` → `List[TorsionReport]` | Find contradicting facts (Reverse Resonance) |
| `reinforce(memory_id, coupling_score)` | Record a correct prediction: V rises, the memory becomes `VALIDATED`; P does not move |
| `penalize(memory_id, coupling_score)` → `set[str]` | Record a wrong prediction: V falls; P does not move. On a `VALIDATED` memory it is a correction and returns the ids it re-opened |
| `apply_contrary_evidence(target, evidence, …)` → `ContraryEvidenceResult` | Immediate V-miss + Δp on conflicting evidence; does not rewrite historical fact fields |
| `delete(memory_id)` → `bool` | Soft-delete when storage supports it |
| `decay_at(signature, now=None)` → `DecaySnapshot` | Live shape-aware decay metrics for one memory (read-only) |
| `decay(dry_run=False)` → `dict` | Deprecated: deletes nothing, only counts the silent set; call `count_silent()` |
| `explain(memory_id, query)` → `ExplainReport` | Show why a memory has its current pressure |
| `list(limit, min_pressure, drawer, cursor_id)` → `MemoryListPage` | Keyset page of memories; pass `next_cursor_id` back as it is (storage list API on cloud) |
| `sync(direction, token, cloud_url)` → `SyncReport` | Sync local ↔ cloud |
| `ingest(data_source, mapping, llm_client, batch_size, dedupe=True)` → `dict` | Import legacy data |
| `list_drawers()` → `List[DrawerInfo]` | List memory categories |
| `count()` → `int` | Total memory count |
| `close()` | Release storage connections |

### `MemoryHit`

| Field | Description |
|-------|-------------|
| `id` | UUID |
| `text` | Memory content |
| `pressure` | Live P_effective at retrieval time |
| `p_raw` | Stored p_magnitude |
| `intent_tags` | Classification tags |
| `coupling_score` | TAS resonance score (0–1) |
| `last_reinforced` | Last retrieval datetime |

---

## 🔬 How PDM Works

**Pressure** — every memory has a p_magnitude (0–100). Important, frequently-used memories stay strong. Unused ones decay. You control the baseline; the system adjusts dynamically.

**Decay** — live `P_effective` uses an exponential half-life at recall/explain time (stored `p_magnitude` is not rewritten on read). Domain half-lives still apply (market signals ~1 day; core facts ~1 year). When a **memory shape** is set (`ephemeral` / `behavioral` / `structural`), it overrides domain: 2 hours / 90 days / ∞. `mem.decay_at(id)` returns a live snapshot; `mem.decay()` soft-deletes signatures below the live threshold (rows are hidden, not erased).

**Retrieval (TAS)** — Threshold-Adjustment Search lowers the pressure threshold based on query uncertainty (search_cost). Then coupling scores rank memories by tag overlap, domain, regime, and pressure proximity. The most resonant memories surface first.

**Validation Coefficient (V)** — Laplace-smoothed accuracy tracker. Memories that prove predictively useful grow stronger; ones that mislead lose authority. Use `reinforce` / `penalize`, or `apply_contrary_evidence` when new facts conflict with a stored claim.

---

## 🏗️ Custom Storage Backend

Implement `BaseStorage` to add your own backend (Postgres, Redis, DynamoDB…):

```python
from pdm_memory.storage.base import BaseStorage

class MyPostgresStorage(BaseStorage):
    def save(self, sig): ...
    def save_batch(self, sigs): ...
    def get(self, memory_id, user): ...
    def get_many(self, ids, user): ...
    def update(self, memory_id, **fields): ...
    def update_batch(self, updates, user): ...
    def delete(self, memory_id, user): ...       # soft-delete when supported
    def hard_delete(self, memory_id, user): ...
    def list(self, user, limit, min_pressure, drawer, cursor_id=None, include_deleted=False): ...
    def list_drawers(self, user): ...
    def find_by_idempotency_key(self, key, user): ...
    def find_by_hash(self, text_hash, user): ...
    def ping(self): ...

mem = Memory.__new__(Memory)
mem._storage = MyPostgresStorage(...)
mem._user = "alice"
mem._engine = RetrievalEngine()
```

---

## 📄 License

Free to use **as-shipped** under a custom [Elastic License 2.0 (ELv2)](LICENSE)
base from **Westfield Innovations LLC**.

- Use the SDK as distributed: yes.
- Modify / fork / redistribute altered **core** logic: **no**, without a
  commercial license from Westfield Innovations LLC.
- Extensions via defined plugin interfaces (e.g. `BaseStorage`): **permitted**.

**Patent Pending** — U.S. App. No. **19/739,419** · **63/953,563** · **63/953,842**.

If this software makes you money, send Carl a birthday card. He collects them.

Built by **Westfield Innovations LLC** · [azus.ai](https://azus.ai) · [getdeepsignals.com](https://getdeepsignals.com)
