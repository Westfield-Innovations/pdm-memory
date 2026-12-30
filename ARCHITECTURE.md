# PDM (Personal Data Memory) SDK Architecture

This document describes in detail the architecture, the math, the internal structure of the components and the data flows of the **PDM (Personal Data Memory) SDK**.

---

## 1. Conceptual overview

Standard approaches to building RAG (Retrieval-Augmented Generation) systems usually rely on vector databases, which look for information by the semantic closeness of words (cosine similarity of embeddings). This approach has significant drawbacks: it is expensive, computationally heavy, and finds information that matches **the words, not the meaning or the importance**.

**PDM solves this problem by dynamically modelling human memory (Pressure-Driven Memory).** Instead of raw text, PDM stores compressed facts as signatures with associated metadata, tags and a dynamic "pressure" value.

### Key principles of PDM:
1. **Memory Pressure:** Every memory has an initial pressure ($p\_magnitude$). Memories that are used more often are reinforced, which raises their pressure. Memories that are not used decay over time.
2. **Threshold-Adjustment Search (TAS):** Instead of a simple nearest-vector search, PDM dynamically lowers the pressure threshold when the query is uncertain, and then ranks memories with a "resonance" score (coupling score) that takes into account tag overlap, domain, context regime and current pressure.
3. **On-Read Decay:** Pressure decay is computed at the moment of the query. This removes the need for always-on background task schedulers (such as Celery or Redis Queue), so the system runs without extra infrastructure.
4. **Validation Coefficient ($V$):** Feedback on how useful a memory was is smoothed with Laplace's method, so memories that have proved useful in LLM predictions decay more slowly.

---

## 2. Overall system architecture

Below is a high-level diagram of how the PDM SDK components interact:

```
                  ┌────────────────────────────────────────┐
                  │           Client Application           │
                  └───────────────────┬────────────────────┘
                                      │
                                      ▼
                  ┌────────────────────────────────────────┐
                  │            Memory (Facade)             │
                  └──────┬────────────┬─────────────┬──────┘
                         │            │             │
      ┌──────────────────┘            │             └───────────────────┐
      ▼                               ▼                                 ▼
┌──────────────┐             ┌────────────────┐               ┌───────────────────┐
│ Ingestion &  │             │   Retrieval    │               │  Storage Backend  │
│ LLM Auto-Sig │             │  Engine (TAS)  │               │   (BaseStorage)   │
└──────┬───────┘             └────────┬───────┘               └─────────┬─────────┘
       │                              │                                 │
       │ (OpenAI/Anthropic)           │ (PDM math)               ┌──────┴──────┐
       ▼                              ▼                          ▼             ▼
┌──────────────┐             ┌────────────────┐           ┌─────────────┐┌─────────────┐
│ LLM Adapters │             │  Core Math &   │           │SQLite Driver││Cloud Driver │
│  (Wrappers)  │             │   Formulas     │           │   (Local)   ││(AZUS Cloud) │
└──────────────┘             └────────────────┘           └─────────────┘└─────────────┘
                                                                 ▲             ▲
                                                                 └──────┬──────┘
                                                                        │
                                                              ┌─────────┴───────┐
                                                              │   MemorySync    │
                                                              │ (Synchronization│
                                                              └─────────────────┘
```

### Key modules:

1. **`pdm_memory.Memory` (entry point):** The facade class the developer works with directly. It encapsulates the storage, the retrieval engine, synchronization and data import.
2. **`pdm_memory.storage.base.BaseStorage`:** An abstract interface that describes the contract for any store of PDM signatures. Because of it, Memory does not know the implementation details of the drivers.
3. **`pdm_memory.storage.sqlite_driver.SQLiteDriver`:** A local thread-safe driver that works with SQLite. It stores data in a `.db` file and supports a maximum-privacy mode (only SHA-256 hashes are stored instead of the raw text).
4. **`pdm_memory.storage.cloud_driver.CloudDriver`:** An HTTP driver for the **AZUS Companion API** (`https://api.azus.ai` by default). It covers the same `BaseStorage` contract as SQLite/Postgres: single-row `ingest` / get / patch, soft delete (`is_deleted`) and hard `DELETE`, keyset list (`GET /pdm/signatures`), batch create/get/update (chunks of 100), lookup by `idempotency_key` and by content hash (`by-hash`), and `ping`. JWT with automatic refresh on 401. Batch routes fail fast (there is no silent sequential fallback), and unsupported PATCH fields (e.g. a client-side `effective_spike`) are dropped before the request.
5. **`pdm_memory.core.retrieval.RetrievalEngine`:** The implementation of the **TAS (Threshold-Adjustment Search)** algorithm. It works purely in memory on arrays of `SignatureRecord` objects, which makes it independent of any particular database.
6. **`pdm_memory.core.math`:** A set of pure math functions (with no dependency on Django, SQLAlchemy or Celery) that compute decay, the validation coefficient, pressure and temporal geometry.
7. **`pdm_memory.sync.MemorySync`:** A utility for two-way synchronization between the local SQLite database and AZUS Cloud, with automatic conflict resolution by the time of the change.
8. **`pdm_memory.ingest`:** A module for batch loading of data from CSV or lists of dictionaries, with optional automatic fact compression and tag generation by language models.
9. **`pdm_memory.consequence.ConsequenceLedger`:** A ledger of consequences that follows the AZUS Consequence and Learning Specification V1. An expectation is recorded before the action, observations arrive separately, `evaluate` gives MATCH / MISS / UNRESOLVED / CONFLICT for each criterion, and learning comes out only as a proposal with receipts from the owner's controller. It is a separate SQLite file with an append-only, hash-chained history, as in `GuardedEffects`; it writes nothing to the PDM store and does not call `reinforce` / `penalize`. A horizon can wait for an event (`EventCondition`); observation proposals weigh the avoided consequence against cost, delay and disturbance on the owner's basis; `significance` shows priority, persistence, reach and permission to interrupt; the owner can revoke an expectation or an applied update. `GuardedEffects`, `ConsequenceLedger` and the goal-loop store also work in Postgres through the shared `pdm_memory/_ledger/db.py`: the same SQL, one writer per ledger type (advisory lock), append-only triggers, durable commit. The third backend is the cloud: `CloudLedgers` sends the same ledger calls to a host (`pdm_memory/cloud_ledgers`), which holds the SQL ledger and the server clock, while `GuardedEffects`, `ConsequenceLedger` and `CloudJobStore` remain thin clients.

---

## 3. The math of PDM

The math formulas are the core of the PDM SDK and are implemented in the `pdm_memory/core/math.py` module.

### 3.1. Effective Spike

When a memory is added, its initial effective pressure spike ($effective\_spike$) is computed. It reflects the initial significance of the memory, taking into account its lifetime and phase privilege:

$$\text{effective\_spike} = \min\left(100, \max\left(0, P_{\text{magnitude}} \times \frac{t_{\text{persistence}}}{30} \times \text{phase\_privilege}\right)\right)$$

Where:
*   $P_{\text{magnitude}}$ — the base pressure of the memory (0–100).
*   $t_{\text{persistence}}$ — the guaranteed retention period of the memory in days (during which it does not decay).
*   $\text{phase\_privilege}$ — the nesting or priority coefficient of the context (usually 1.0).

---

### 3.2. Exponential Decay Factor

If a memory is not requested, its dynamic pressure decreases. The decay factor ($decay\_factor$) is computed from the time that has passed since the last read:

$$\text{decay\_factor} = 1 - e^{-\lambda \times t}$$

Where $\lambda$ is the decay rate constant, which depends on the half-life of the particular knowledge domain:

$$\lambda = \frac{\ln(2)}{T_{1/2}}$$

$t$ is the number of days (including the fractional part) since the memory was last reinforced or created.

#### Half-lives by domain ($T_{1/2}$):
PDM classifies knowledge into domains, each with its own life cycle:

| Knowledge domain (`domain`) | Half-life ($T_{1/2}$) | Description / Example |
| :--- | :--- | :--- |
| `market_signal` | 1.0 day | Market data, fast-moving news |
| `warning` | 3.0 days | Warnings about risks or errors |
| `reminder` | 7.0 days | Reminders about tasks, deadlines |
| `pattern` | 14.0 days | Analogies, historical patterns |
| `insight` | 30.0 days | General insights, conclusions |
| `structural` | 90.0 days | Structural models, architectural patterns |
| `core_fact` | 365.0 days | General fundamental rules, facts |

#### Half-lives by memory shape (`memory_shape`):

An axis orthogonal to `domain`. If `metadata["memory_shape"]` sets a shape, it **overrides** the domain's $T_{1/2}$:

| Shape | $T_{1/2}$ | Example |
| :--- | :--- | :--- |
| `ephemeral` | 2 hours | "user is busy" |
| `behavioral` | 90 days | "user writes code in Python" |
| `structural` | $\infty$ (no decay) | "user was born in Kyiv" |

Only `shape`, `metadata` or a tag that names it (`ephemeral`, `temporary`, `behavioral`, `habit`, `structural`) sets the shape. Words in the text do not.

API: `mem.save(..., shape="ephemeral")`, live snapshot `mem.decay_at(memory_id)`, contrary evidence `mem.apply_contrary_evidence(target, evidence)`.

---

### 3.3. Validation Coefficient

The reliability of a memory, $V$, is based on the history of its successful use (how useful its past predictions were). To avoid division by zero and to soften the estimate on small samples, **Laplace smoothing** is used:

$$V = \frac{\text{correct} + 1}{\text{total} + 2}$$

Where:
*   $\text{correct}$ — the number of times the memory helped give a correct answer.
*   $\text{total}$ — the total number of uses of the memory for validation.
*   Range of $V$: $0.5$ if there is no history; it approaches $1.0$ as correct uses add up and $0$ as wrong ones do.

---

### 3.4. Intent Weight

Computes the semantic match between the tags of a signature and the words of the user's query. The base weight is $0.8$, and the remaining $0.2$ is added in proportion to the overlap of the tags with the query tokens:

$$\text{intent\_weight} = 0.8 + 0.2 \times \frac{\text{matches}}{\text{len}(\text{intent\_tags})}$$

Where $\text{matches}$ is the number of the memory's tags found in the normalized query text. If there is no query, the default value is $1.0$.

---

### 3.5. Computing the effective pressure ($P_{effective}$)

The weight of a memory (PDM v1.9, change 2), which every threshold reads:

$$P_{\text{effective}} = P_{\text{magnitude}} \times V \times 0.5^{t / T_{1/2}}$$

Where:
*   $P_{\text{magnitude}}$ — the pressure, written once, at save time. Nothing changes it afterwards.
*   $V$ — the validation coefficient. It is multiplied in once, not raised to the power of the days.
*   $t$ — the days since the later of `created_at` and `last_retrieved`. Within the `t_persistence` grace period there is no decay.

The scale inside the SDK is 0–100. The spec writes thresholds as a fraction of full pressure: 30 = 0.3, 10 = 0.1.

$\text{intent\_weight}$, $\text{quality}$ and $\text{comparator}$ are not part of the weight. They act only after the threshold, in the match score (`calculate_p_effective`).

**Three numbers, three writers.**
*   P is written only by `save`.
*   The V counters are written only by validate: `reinforce` (correct), `penalize` and contrary evidence (wrong), `validate_claim` and `settle_due_claims` (the verdict of a claim).
*   The clock (`last_retrieved`, `retrieval_count`) is written only by `touch`.

`recall`, `retrieve`, `search` and `detect_torsion` write nothing: a conflict is not a verdict. `update`, `update_batch` and `update_many` refuse (`ValueError`) if they are given P, `effective_spike`, the V counters or the clock. A new pressure estimate is a new `save`.

**Carried number** = $P \times V$, an index on an expression. It is never less than the weight, so a threshold on the index does not reject a single row that would pass the exact threshold.

---

### 3.6. Decay on read and silent memories

Decay is never written to the database. It is computed on every read from the clock and the half-life (section 3.5), so the stored $P_{\text{magnitude}}$ stays as it was saved. The older per-day rule, which multiplied the stored pressure by `decay_rate`, has been removed: it penalized a memory twice.

A memory whose weight ($P \times V \times 0.5^{t/T_{1/2}}$) is below the **`DEFAULT_MIN_P` threshold (30 = 0.3 of full pressure)** is not deleted: it becomes silent, so an ordinary retrieve does not reach it, but search does. `count_silent()` counts such memories (PDM v1.9). `decay()` is deprecated and only returns the same count.

---

### 3.7. PDM-T temporal geometry (Temporal Deformation)

For memories with a definite deadline (for example, tasks or reminders), the **PDM-T** temporal deformation model is applied. It simulates how anxiety (pressure) grows as the deadline approaches.

#### Before the deadline ($T_{\text{remaining\_days}} > 0$):

1.  **Curvature deformation ($C_T$):**
    $$C_T = \min\left(5.0, c_{\text{base}} \times \left(1 + \frac{\text{persist}}{T_{\text{remaining}}}\right)\right)$$
2.  **Membrane thickness ($S_T$):**
    $$S_T = \max\left(0.01, \frac{s_{\text{base}}}{1 + \text{urgency\_rate} \times \left(1 - \frac{T_{\text{remaining}}}{\text{persist}}\right)}\right)$$
3.  **Deformed pressure ($P_T$):**
    $$P_T = \min\left(10.0, p_{\text{base}} \times \text{urgency\_rate}^{\frac{1}{T_{\text{remaining}}}}\right)$$
4.  **Deadline energy emission ($E_T$):**
    $$\text{raw\_e\_t} = C_T \times \frac{1}{S_T} \times P_T$$
    $$E_T = \min\left(1.0, \max\left(0.0, \frac{\text{raw\_e\_t}}{\text{raw\_e\_t} + 10.0}\right)\right)$$
    
If $E_T > 0.75$, the memory gets the **`URGENT`** status.

#### After the deadline ($T_{\text{remaining\_days}} \le 0$):
The deadline energy drops to zero ($E_T = 0$), and the weight of the memory starts to decay quickly with every day overdue:

$$\text{temporal\_weight}_{\text{new}} = \text{temporal\_weight} \times (1 - \text{decay\_rate})^{\text{days\_past}}$$

---

## 4. Data flows and the life cycle of a memory

### 4.1. Saving a memory (`Memory.save`)

When an application saves information through the SDK:

```
[Raw fact text] + [Tags / Source / Deadline]
                     │
                     ▼
             Memory.save()
                     │
                     ▼
 1. Validate the text (cut to 500 characters)
 2. Determine the knowledge domain (from the tags)
 3. Compute the initial effective spike (effective_spike)
 4. Create the SignatureRecord object
                     │
                     ▼
         BaseStorage.save(sig)
                     │
         ┌───────────┴───────────┐
         ▼                       ▼
   [SQLiteDriver]          [CloudDriver]
   - Write to the local    - POST /api/v1/pdm/ingest
     database file         - or ingest/batch (save_many)
                           - dedupe: GET …/by-hash
                           - idempotency: key lookup / ingest
```

On recall, the storage first pulls candidates through `list` (on the cloud, `GET /pdm/signatures` without the `retrieve` side effect), and then TAS runs locally in-process, as it does on SQLite.

---

### 4.2. Searching and retrieving memories (`Memory.recall`)

`recall()` returns the hits of `retrieve()`; `search_cost` only lowers θ (never below 10). The PDM v1.9 order (change 12):

```
   Memory.retrieve(cue, area, min_p=θ, budget, continuation)
                               │
                               ▼
   1. Routes. The query's words (in any script) → pdm_tags; area limits everything.
      If fewer than 50 tagged rows are above the threshold, a listing is added:
      the whole area, tagged rows first.
                               │
                               ▼
   2. Threshold on the index: carried number (P × V) ≥ θ
                               │
                               ▼
   3. Exact weight of every candidate under one as_of; the budget counts candidates
                               │
                               ▼
   4. Match score: coupling × weight × intent_weight × (1 + urgency), the same θ
                               │
                               ▼
   5. Flags: STANDALONE / RECOVERY, support in doubt, owl, duck → action_status
                               │
                               ▼
   RetrieveResult: hits, routes, area, θ, as_of, completed, continuation
```

Nothing is written. The caller itself reports the use (`touch`) and the result (`reinforce` / `penalize`).

**Links (changes 7, 8).**
*   `save(rests_on=[...])` writes support links.
*   `touch` writes coaccess between rows that were used together (up to the 5 best).
*   `penalize` on a `VALIDATED` row is a correction: everything that rests on the row through support becomes `REOPENED`, however far away. Cycles are walked once.
*   Coaccess does not carry a correction.

**Claim (changes 4–6).**
*   `save(claim=Claim(direction, due, outcome_source, watch_window_days))`.
*   Owl — an `occurs` claim past its due, with no recorded event.
*   Duck — an `absent` claim that no observation has checked.

**Settlement (change 5).** One claim has one verdict, which changes in place:

| Verdict | `occurs` | `absent` |
|---|---|---|
| `on_time` | correct | wrong |
| `late` | wrong | correct |
| `observed_absent` | wrong | correct |
| `not_by_due` | wrong | correct |
| `expired_unobserved` | — | — |

*   `settle_due_claims()` — a pass once per cycle. It takes only open claims whose due has come (index `idx_pdm_open_claims`). A claim bound to a source, with no report → `not_by_due`. An unbound claim, or one whose interval is touched by a gap (`report_coverage_gap`) → `expired_unobserved`, and V does not change. The pass does not start itself: the caller calls it. On a cloud store the server does the pass, and the method raises `RuntimeError`.
*   `validate_claim(id, outcome, event_time=, report_time=)` — an observation: `occurred` / `observed_absent` / `unknown`. `occurred` before due is `on_time`, within the watch window it is `late`, and later than that it is outside the claim. A bound claim that is already settled can be changed only while the watch window is open; an unbound one, at any time.
*   A claim adds at most one count to V. A change of verdict moves that count and does not add a second one. The write goes through only while the row still has the verdict it was computed from; otherwise the verdict is read again.
*   A wrong verdict on a `VALIDATED` claim is a correction: everything that rests on it through support becomes `REOPENED`.
*   A gap reported after due changes `not_by_due` to `expired_unobserved` and gives the count back while the watch window is open. Dependents that were reopened stay open.

**Silence instead of deletion.** `decay()` deletes nothing, and `count_silent()` counts the silent memories. The upgrade brings back rows that the old `decay()` may have deleted (weight < 37.5); other deletions stay.

**Not done yet.** The curve sweep (change 13) is waiting for a decision. Sill S, I2, cross-drawer resonance and `require_tri` are absent from the SDK. On a cloud store `context` and `support_in_doubt` are not computed (None), so a hit there is always `UNVALIDATED` for action.

---

### 4.3. Automatic import (`Memory.ingest`)

The `pdm_memory.ingest` module is meant for migrating legacy data to the PDM format. It can work in two modes:

#### Mode 1: Direct import
Uses heuristic rules to map CSV columns or dictionary keys automatically (for example, renaming `importance` -> `p_magnitude`, `labels` -> `intent_tags`). If no tags are given, they are generated automatically by extracting nouns and meaningful words from the text.

A row whose text is already stored is skipped (`dedupe=False` turns this off). `deadline`, `event_at`, `metadata`, `shape` and `idempotency_key` are kept, and unknown columns are named in a warning. A string without a line break is a file path; a missing file raises `FileNotFoundError`.

#### Mode 2: Signature synthesis with an LLM
If an LLM client instance (`openai_client` or `anthropic_client`) is passed to the method, the `gpt-4o-mini` or `claude-haiku-5-5` model is called for every row and does the following with a special prompt:
1.  Compresses the raw text into a fact of up to 500 characters without extra noise.
2.  Determines 3 to 5 relevant search tags.
3.  Recommends an initial importance level $p\_magnitude$ (from 0 to 100).

---

### 4.4. Two-way synchronization (`MemorySync.sync`)

Keeps the data consistent between the user's local SQLite database and AZUS Cloud.

#### Conflict resolution:
Both sides are read in full, page by page, deleted rows included. The content hash of each record is compared with its hash at the last sync (`pdm_sync_state`): when only one side changed, its change (an edit or a deletion) goes to the other. When both changed:
*   The **later change** wins (`updated_at` or the deletion time); a known time beats an unknown one.
*   If time does not decide, a deletion wins, then the higher pressure ($p\_magnitude$).

Uses do not count as edits. Between two stores of the user's own, a change of the drawer is an edit, and the verdict of a claim is copied apart from the text (an observed outcome wins over one settled unseen, then the later report). The cloud API accepts neither, so a sync with the cloud leaves both as they are on each side.

---

## 5. Data structure and database schema (SQLite)

The local SQLite driver creates the tables and indexes automatically on first access. The schema is optimized for fast lookup of a particular user's signatures and for filtering by category (drawers).

### 5.1. The `pdm_signatures` table

Holds the full information about each memory:

| Column name | Data type | Description |
| :--- | :--- | :--- |
| `id` | TEXT (PK) | Unique identifier of the memory (UUIDv4) |
| `user` | TEXT | User identifier (for multi-user environments) |
| `compressed_fact` | TEXT | Compressed content of the memory (up to 500 characters) |
| `compressed_fact_hash`| TEXT | SHA-256 hash of the text (used for comparison and in privacy mode) |
| `source` | TEXT | Where it came from (`chat`, `manual`, `csv`, `api`) |
| `p_magnitude` | REAL | Pressure of the memory, written once at save time (0.0–100.0) |
| `t_persistence` | REAL | Guaranteed retention period in days |
| `phase_privilege` | REAL | Phase priority multiplier |
| `effective_spike` | REAL | Computed value of the initial spike |
| `intent_tags` | TEXT | JSON array of tags (for example, `["units", "formatting"]`) |
| `question_regime` | TEXT | Context regime of the query (`neutral`, `trading`, `engineering`...) |
| `domain` | TEXT | Memory domain (`insight`, `core_fact`, `market_signal`...) |
| `drawer_domain` | TEXT | Drawer category (`general` by default) |
| `retrieval_count` | INTEGER | Total number of successful retrievals of the memory |
| `last_retrieved` | TEXT | Date and time of the last use (ISO 8601) |
| `created_at` | TEXT | Date and time the memory was created (ISO 8601) |
| `updated_at` | TEXT | Date and time of the last content edit (ISO 8601); `NULL` when there was none |
| `validation_prediction_total` | INTEGER | Number of attempts to validate the memory |
| `validation_prediction_correct` | INTEGER | Number of successful validations |
| `decay_rate` | REAL | Legacy field (0.9 by default); decay does not use it |
| `t_deadline` | TEXT | Deadline date and time for PDM-T (optional) |
| `urgency_rate` | REAL | Urgency growth coefficient (for temporal geometry) |
| `metadata` | TEXT | JSON string with any additional metadata |
| `validation_status` | TEXT | `UNVALIDATED`, `VALIDATED` or `REOPENED` (written only by validate) |
| `direction` | TEXT | Claim: `occurs`, `absent` or `''` (no claim) |
| `outcome_source` | TEXT | The source the claim is bound to (`''` — observations only) |
| `due` | TEXT | When the claim is read (ISO 8601) |
| `watch_window` | REAL | Days after due during which a late report can still change the verdict |
| `outcome`, `verdict` | TEXT | The observation and the single verdict of the claim (`''` while it is open) |
| `event_time`, `report_time` | TEXT | When the event happened and when the memory learned of it |

#### Indexes:
1.  `idx_pdm_user_pressure` on `(user, p_magnitude DESC)`: optimizes selecting the user's most important memories during the initial scan in `recall()`.
2.  `idx_pdm_user_drawer` on `(user, drawer_domain)`: speeds up searching for memories within one category.
3.  `idx_pdm_user_carried` on `(user, P × V)`: the θ threshold without computing the weight of every row.
4.  `idx_pdm_open_claims` on `(user, due)` for open claims.

### 5.2. The `pdm_drawers` table

Stores information about the sections/categories of memory:

*   `domain` (TEXT): Name of the category (drawer).
*   `user` (TEXT): Owner of the category.
*   `description` (TEXT): Short description of what the category is for.
*   **Primary key (PK):** `(domain, user)`

### 5.3. v1.9 tables

*   `pdm_tags(user, word, pressure_id)`, PK `(user, word, pressure_id)`. Tags are in lower case and are written together with the row; a query goes through the index and does not scan `intent_tags`.
*   `pdm_links(user, pressure_id, neighbor_id, kind, status_at_write, v_at_write, written_at)`, PK `(pressure_id, neighbor_id, kind)`, indexed from both sides. `kind`: `support` or `coaccess`.
*   `pdm_sync_state` — for each record: its pair on the other side and the content hash at the last sync.
*   `pdm_coverage_gaps(user, source, gap_from, gap_to)` — the intervals when a source did not report.

---

## 6. LLM integrations and client adapters

To integrate PDM smoothly into text generation loops, the SDK provides wrappers (adapters) for the official OpenAI and Anthropic clients (`wrap_openai` and `wrap_anthropic`).

### How the automatic memory loop works:

```
                  The client calls: client.chat("Which format should I choose?")
                                             │
                                             ▼
                 1. Automatic recall() with the text of the user's query
                                             │
                                             ▼
           2. ContextWindowManager is called to filter the memories by tokens
                                             │
                                             ▼
         3. The memories are formatted as a system block and injected into the system prompt
                                             │
                                             ▼
                        4. The request is sent to the cloud LLM API
                                             │
                                             ▼
                         5. The language model's reply is received
                                             │
                                             ▼
          6. The user's query and the LLM's reply are saved to the PDM database automatically
             (with a low initial pressure: 40 for the user, 35 for the assistant)
                                             │
                                             ▼
                    The reply is returned to the user in the application
```

#### Context window control (`ContextWindowManager`):
*   The adapter gets a limit on memory tokens (1500 tokens by default).
*   If the total size of the memories found exceeds the limit, `ContextWindowManager` starts dropping the memories with the lowest effective pressure ($P_{\text{effective}}$) until the size fits the budget.
*   The `tiktoken` library is used to count tokens exactly (with the model's encoding, for example `cl100k_base`). If the library is not installed, an approximation is used: $\text{tokens} = \frac{\text{len}(\text{text})}{4}$.

---

## 7. Developer tools and CLI

The SDK includes the `pdm-cli` console utility for diagnosing, checking and maintaining memory databases.

### 7.1. Transparency report (`Memory.explain`)
This method lets developers understand why a particular memory came up in the results, or how far it has decayed. It returns an `ExplainReport` object that renders a structured table:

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
║    regime_match:       1.0000
║    pressure_proximity: 0.8000
╚══════════════════════════════════════════════════════
```

### 7.2. CLI commands:
*   `pdm-cli --user <name> list-memories --store <path>`: lists all memories with their pressure, tags and text.
*   `pdm-cli --user <name> explain <id> --store <path> --query "<text>"`: shows the math report and the coupling for a particular query.
*   `pdm-cli --user <name> decay --store <path> [--dry-run]`: counts the silent memories (weight below 30.0). It deletes nothing, with or without `--dry-run`.
*   `pdm-cli --user <name> stats --store <path>`: prints aggregate statistics by drawer, with the average, minimum and maximum pressure in the system.
*   `pdm-cli --user <name> sync --store <path> --token <jwt> --direction <push/pull/bidirectional>`: runs synchronization with AZUS Cloud from the terminal.
