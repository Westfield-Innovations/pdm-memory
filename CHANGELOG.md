# Changelog

## Unreleased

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
