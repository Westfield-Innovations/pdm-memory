# Changelog

## Unreleased

- Fix: `heal` merged different facts, such as two people's appointments, and
  dropped a deadline. It now leaves a pair with different dates or entities
  alone (counted in `skipped`), and a merge keeps the deadline, event date,
  metadata, claim, verdict counters and links.
- Fix: `sync` now carries edits and deletions both ways and reads the whole
  store. On a conflict the later change wins, not the higher pressure.
  `SyncReport` gains `deleted`. An unknown `direction` raises `ValueError`.
  The store gains an `updated_at` column and a `pdm_sync_state` table on open.
- Fix: `recall` missed an exact match when 50 or more memories carried a
  queried tag. Matches by text are now always candidates.
- Fix: `save_many` stored texts over 500 characters whole, saved them again on
  every run and showed filters only their start. It now cuts the text first, as
  `save` does.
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
