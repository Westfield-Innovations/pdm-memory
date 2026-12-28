# Changelog

## Unreleased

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
- The encrypted store's schema version is now 2. A version 1 store is copied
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
