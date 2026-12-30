# Changelog

## Unreleased

- New: the connector has `pdm_ask`, `pdm_confirm_wording`, `pdm_wordings` and
  `pdm_forget_wording`, and a cloud store keeps confirmed wordings on the server
  (an older server keeps none: `ask` still works and says `wordings_checked` is
  false). `pdm_recall` is unchanged.
- New: `Memory.ask(question)` answers a question about one record only when one
  fact explains all of it, and returns the candidates and the unexplained words
  otherwise. `confirm_wording`, `wordings` and `forget_wording` keep a wording a
  person confirmed in SQLite and Postgres stores. `recall`, `retrieve` and
  `search` are unchanged. Wordings are not in backups, sync or exports.
- Changed: an encrypted portable store opened by this version gets the wordings
  table, and older versions then refuse it. A copy of the store as it was is kept
  beside it first, as with every store upgrade.
- Fix: the guard cleared an action that names a forbidden thing in another form:
  "надішли листа клієнту" passed "Ніколи не надсилай листи клієнтам". Ukrainian
  and Russian words are now compared without their endings, and a verb without
  its prefix.
- Fix: a year or an amount after a record noun ("invoices 2025", "invoice 1500
  usd", "рахунки 2025 року") was read as a record id and hid every other record.
  "invoice #2025" and "JOB-2025" are still ids.
- Fix: a date, a time or a span after a record noun ("orders 12 January",
  "visit 10:30", "orders 30 days late") was read the same way, and so were
  "15 000 usd", "1500 тис грн", euros, pounds and zloty. "order #12" is still an id.
- Changed: `audit_and_heal` and `pdm-cli heal` no longer drop one of two facts
  that contradict each other, such as "paid 500" and "paid 900". Both stay and
  are listed in `conflicts`. `merge_conflicts=True` (`--merge-conflicts`) merges
  them as before.
- Fix: a sync between two stores of your own did not carry a changed drawer or
  the verdict of a claim. The cloud API accepts neither, so a sync with the cloud
  still leaves them, and an edit pulled from it no longer touches the drawer.
- Fix: `pdm-cli explain` takes the short id that `list-memories` prints.
- Fix: Ctrl+click on a node in the Explorer froze the camera on macOS.
- Fix: in a cloud store, callers saving the same fact at the same moment left
  several rows. `save` now sends `dedupe`, so a server that knows it checks and
  saves in one step. An older server ignores it. `save_many` is not guarded.
- Fix: several programs opening one Postgres store at the same moment could fail
  with a deadlock or a duplicate table. They now set it up one at a time.
- Fix: `import_json` into a store whose ids another user already holds counted
  every row in `errors` with no reason. The result now adds `id_taken` (the row
  positions) and `reason`, and `pdm-cli import` prints it. Such rows are still
  refused, never moved or overwritten, and nothing of the other user is shown.
- Fix: `Memory.ingest` slept 0.2 s between batches of 50 rows even without a
  model client, which was 94% of its time. `BatchProcessor` now pauses by
  default only when the ingester calls a model; a `delay_seconds` you set is
  always kept.
- Fix: in Postgres, `recall` right after a bulk import took seconds (2.4 s at
  10,000 rows, 20 s at 50,000) until the server had refreshed its statistics.
  The tag filter is now written so its plan does not depend on them.
- Fix: callers saving with one `idempotency_key` at the same moment got a raw
  `UniqueViolation` or `IntegrityError`. `save` now gives every caller the
  existing id, as a later repeat did; `save_many` counts the row as skipped
  and keeps the rest of the batch. Only that index's violation is handled; in
  Postgres the caller's own transaction stays usable. A key of a deleted memory
  can be used again.
- Fix: callers saving the same fact at the same moment left several rows. With
  `dedupe` on, `save` and `save_many` now check and insert in one step (a write
  lock in SQLite, an advisory lock per user and fact in Postgres), so one row
  remains and every caller gets its id. Different facts do not wait on each other.
- Fix: in a cloud store, every `recall` downloaded the whole store. The driver
  now sends `tag_any`, `fact_any` and `min_carried` with each list request and,
  once a response lists `filters_applied`, reads only what the server returns;
  `search_text` uses `fact_any`. Against an older server nothing changes.
- Fix: a code that mixes letters and digits ("zq91", "AB-1204X", "ab_12") was
  no word of the question, so `recall("zq91")` ranked everything by pressure.
  It is now a cue word in tags, text and ranking, and the note naming it comes
  first. "Q3", "v2", "H1", dates and measures such as "50km" are not codes.
- Fix: `recall` dropped a note that says the asked word when its tags inferred
  another domain, such as "violin" in a note tagged `stock`. A word in the text
  or tags now keeps it in; a note that shares no word is still dropped.
- Fix: `heal` merged different facts, such as two people's appointments, and
  dropped a deadline. It now leaves a pair with different dates or entities
  alone (counted in `skipped`), and a merge keeps the deadline, event date,
  metadata, claim, verdict counters and links.
- Fix: `sync` now carries edits and deletions both ways and reads the whole
  store. On a conflict the later change wins, not the higher pressure.
  `SyncReport` gains `deleted`. An unknown `direction` raises `ValueError`.
  The store gains an `updated_at` column and a `pdm_sync_state` table on open.
- Fix: `recall` missed an exact match when 50 or more memories carried a
  queried tag. The 50 best matches by text are now read before any other, so
  neither the tag nor the budget can keep them out.
- Fix: `save_batch` in SQLite reported success for a row whose id another user
  of the database already has. It now returns an error for that row.
- Fix: a changed deadline left the event date `save` had filled in from the old
  one. The two now move together; an event date of its own stays.
- Fix: in a cloud store, `update(metadata=...)` erased the claim and the other
  fields the SDK keeps in metadata. They are now sent back, at the cost of one
  more read per such update.
- Fix: paging started over when the row its cursor named had been erased.
  `next_cursor_id` and the `retrieve` continuation now hold the place in the
  order, so **in a local store `next_cursor_id` is no longer a plain id**. The id
  of a stored row still works as a cursor; the id of an erased one raises
  `ValueError`. A storage driver of your own may override `cursor_after`.
- Fix: one word, such as "status" or "from", made a memory fade in hours or
  never. **A memory shape now comes only from `shape=`, metadata or a tag that
  states it (`ephemeral`, `temporary`, `behavioral`, `habit`, `structural`);
  otherwise the domain half-life applies.** A shape already stored stays: it is
  not marked as guessed. Change it with `update(id, shape=...)`.
- Fix: `Memory.ingest` stored a file again on every run and dropped `deadline`,
  `event_at`, `metadata`, `shape` and `idempotency_key`. It now skips texts
  already stored (`dedupe=False` turns that off), keeps those columns and names
  the columns it does not import in a warning. A row whose date, metadata or
  shape cannot be read is counted in `errors`.
- Fix: `Memory.ingest` took a wrong CSV path for CSV text and reported zeros. It
  now raises `FileNotFoundError`; CSV text is a string with a line break. It
  also reads the UTF-8 mark Excel writes and refuses a row with `NaN` or
  infinity, which became pressure 0 or 100.
- Fix: the guard ignored words under three letters and every script but Latin,
  and the OpenClaw plugin sent it clipped text. It now reads all words of the
  whole call. **A rule it cannot compare with an action, such as a Cyrillic
  rule with an English command and no known action, now returns `CONFLICT`
  instead of `ALIGNED`, so it blocks.**
- Fix: a question about "Bo", "AI" or any other two-letter word found nothing,
  because words under three letters were dropped. Now only listed function words
  (English, Ukrainian, Russian) and single letters are dropped. A short word
  matches a whole word only: "Bo" does not match "about".
- Fix: the Explorer's "Delete permanently" only hid the memory. It now erases it,
  and `hard_delete` in SQLite overwrites the text in the file.
- Fix: the Explorer's right-click menu closed as soon as it opened, and its
  Delete and Reinforce forgot the chosen memory. Both work now.
- Fix: in the Explorer an older search answer could replace a newer one, no match
  looked like no filter, and deleting the last memory left it on screen.
- `surface()` and `detect_torsion()` are about twice as fast on large stores,
  with the same results.
- Fix: a memory that says a word of the question but has no matching tag could be
  missed when the budget ran out. Such memories are now read before the rest.
- Saving to a large SQLite store is faster: the duplicate check uses its index
  instead of reading every active memory.
- Fix: `apply_contrary_evidence` without `evidence_tags` failed on a cloud
  store, which needs three tags. The evidence now takes its target's tags.
- Fix: on Postgres a read left its transaction open, so opening a second
  `Memory` on the same database could hang until the first one saved or closed.
- An event whose text an older version cut keeps that cut note: extracting it
  again returns the note, and `force=True` adds the full parts beside it.
  Delete the cut note first to replace it.
- Fix: extracting one event several times at once on Postgres saved its facts
  more than once. The event is now locked while its facts are saved.
- Fix: a model answer that is not JSON is no longer written to the log; only its
  length is.
- Fix: with an LLM client, only the first 2,000 characters of a text reached
  the model, and the result was saved as if it covered the whole text. A longer
  text is now refused with `TextTooLong` before the model is called; in row or
  CSV ingest that row counts in `errors`.
- Fix: parts of a split event are matched by their place in the event, not by
  their text, so an event that repeats a part or shares one with another event
  keeps all of its parts.
- Fix: the Explorer's conflict merge cut its generated note to 480 characters
  and then deleted both originals. It now keeps both notes and says the merged
  note is too long.
- Fix: the chat adapters (OpenAI, Anthropic, Gemini, Groq, Ollama) cut each
  message to 500 characters and, with three tags missing, failed on cloud
  stores. They now save the whole text in parts, with three tags and pressure
  50, and list failures in `save_errors` (reset on every `chat()`).
- Cloud store: recall keeps the server's `support_in_doubt` answer for each
  memory (null when an older server omits it). It is never stored or sent back.
- Connector: `pdm_recall` returns `validation_status`, `support_in_doubt`,
  `action_status` and `context` for each memory, and says what a null value
  means. `pdm_save` refuses a note over 500 characters with the reason instead
  of cutting it.
- Fix: `EventLog.extract_signatures` without a model cut an event's text to 500
  characters. It now splits the text into linked signatures (metadata `part`
  and `parts`), saved together or not at all, and raises `TextTooLong` over 20
  parts. `EventLog.ingest` refuses a fact text over 500 characters before it
  writes anything.
- Fix: `save_many`, `import_json` and row or CSV ingest no longer cut a text
  over 500 characters. They count it in `errors`, and `save_many` and
  `import_json` add `too_long`, the positions of those items, when there are
  any. A model-written fact over 500 characters counts as a failed generation.
- Fix: `save`, `update`, `apply_contrary_evidence` and `reconcile_torsion` cut a
  text over 500 characters without saying so, which could drop the end of a
  note. They now refuse it with `TextTooLong` (a `ValueError`) and save nothing.
  `update_many` counts such an item in `errors` and updates the rest. Outer
  spaces do not count toward the limit.
- Fix: a question about a numbered record ("job 7718") now finds that record's
  facts first, however many other facts compete, and leaves out facts about
  other records. An id counts as a whole number: 7718 does not match 77180.
  "JOB-7718" and "WO-7718" are read the same way.
- Fix: with 50 or more facts under a tag, recall looked at tagged facts only. A
  fact that says the word without carrying the tag is now found as well.
- Storage: `list` and `list_for_field` take `fact_any`, which keeps rows whose
  text contains any of the given words. A custom store without it still works
  and is searched by tags. A cloud store is read once per question.
- A fact can name several things, each with a type (`person`, `organization`,
  `project`, `place`, `artifact`, `other`). `EventLog.ingest` takes `about` as
  a name, a mapping or a list, and returns `fact_entity_ids` when a fact gives
  a mapping or a list. `EventLog.mention` takes `entity_type`.
- The type is part of an entity's identity in local stores, and the store
  upgrades its index on open. An older SDK can open an upgraded plain store but may
  return either identity when a name has two types, and it refuses a backup
  holding such a pair.
- The encrypted store's schema version is now 3. A version 1 store is copied
  to `memory.before-1.pdmstore` and upgraded when it is opened. An older SDK
  refuses the upgraded store with `store_newer_than_app`.
- Cloud ingest sends each name's type.
- Fix: `EventLog.recall(..., field=...)` loaded the strongest facts of the
  whole store and only then dropped other fields' facts, so a small field could
  come back empty. It now applies the field while loading, and
  `candidate_limit` counts facts the field may see. Local stores only; a cloud
  store raises `RuntimeError`.
- Fix: the guard read "$2M" as 2 and compared 2 GB with 500 MB as 2 with 500.
  It now applies k/M/B to money, compares units of one kind by size, and does
  not compare different kinds, or a year with money.
- Fix: PDM Explorer ran HTML found in memory text, drawers and conflict
  explanations. Values are escaped, and a Content-Security-Policy lets only the
  page's own script and d3 run.
- Fix: a failed write left its transaction open, so later Postgres calls failed
  and other SQLite connections got "database is locked". It is now rolled back.
- Fix: saving with the `idempotency_key` of a deleted memory raised an integrity
  error. A deleted memory no longer holds its key; the index is upgraded on open.
- Fix: the Postgres driver reconnects after the server closes its connection.
- Fix: the default Anthropic model was retired. It is now `claude-haiku-5-5`, and
  thinking blocks before the text are skipped. The default `max_tokens` is 4096
  for `chat` and 2048 for signatures, because thinking counts toward it.
- `Memory.ingest` and `EventLog.extract_signatures` take `llm_model`, and raise
  `SignatureModelError` when the provider refuses the model or key (401, 403,
  404). Before, the rows were skipped without an error.
- Fix: `ContextWindowManager.fit` counted only the memory text, so the block
  `format_for_prompt` builds could take several times `max_tokens`. It now
  counts the finished block, so a small budget holds fewer memories.
- Fix: in the Explorer, "Resolve with AI" without a working Ollama merged the
  pair by a rule that takes the first fact as right, and erased both notes.
  `POST /api/v1/torsion/resolve` now changes nothing then: it answers
  `ok: false`, `needs_confirmation: true` and a draft to send back as
  `reconciled_text`. `use_ai: false` still merges by the rule.
- Fix: the Explorer's projected decay showed values 20% too low, and decayed
  memories that do not fade.

## 0.3.1

Fixes to the boundary card, release budgets and release recheck of
`GuardedEffects` (added in 0.3.0). Public calls and signatures are
unchanged; `Opening` gains a last optional field, `records`.

### Stricter for card users

These apply only to a controller built with `card=`. Without a card, behavior is
as in 0.3.0.

- A release is refused (`field_not_on_card`, or `content_not_declared` when the
  path is on the card but not in `fields`) when its parameters carry content
  beyond the card, even if `parameters["fields"]` does not declare it. Control
  parameters are `fields` and `records`; every other parameter is content, and
  the dotted path of each leaf must be on the card. Nested objects and lists are
  walked. A request that passed extra parameters (for example an identifier the
  handler needs) must now list them on its card.
- An empty or malformed `parameters["records"]` is refused (`records_not_declared`).
  `records` counted for a release are kept in its `RELEASE_AUTHORIZED` event.
- `Opening(records=...)`, a resolver the owner supplies, names the records the
  budget counts. A request that names other records is refused
  (`records_mismatch`); a resolver that fails holds the release. Without a
  resolver the caller still names its records, and a repeated reference counts
  once per window by design; only the request and byte ceilings limit that.
- `charge()` raises `ConfigurationError` for an operation that is not on the
  card, and for a rule whose windows differ from the card's or whose ceilings are
  higher. A rule with lower ceilings is accepted.
- `charge()` records a refused read as a `READ_DENIED` event.
- A recheck that answers UNKNOWN is recorded as `RELEASE_DENIED` (stage
  `recheck`) and the action stays HELD, as the documentation said.
- `replace_config=True` with a card whose budget window lengths differ is
  refused while spent budget is still inside an open window; the budget would
  otherwise restart from zero.

### Upgrading from 0.2.x

Opening a ledger with a card, or calling `charge()`, adds the budget tables
(schema step 3). The step cannot be undone: pdm-memory 0.2.x refuses such a
ledger with "this ge database is at schema 3, newer than the 2 this release
knows". 0.3.0 added the step on every open, so
a ledger opened with 0.3.0 is already at schema 3 even without a card. From 0.3.1
a ledger that uses neither a card nor `charge()` stays at schema 2 and can still
be opened by 0.2.x. Back up a ledger before its first use with a card. A recheck
or a card also changes the openings fingerprint, which 0.2.x refuses without
`replace_config=True`.
