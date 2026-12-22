# Portable backup — design

Issue: Westfield-Innovations/pdm-memory#68. Spec: "PDM for Everyday Users Build Spec v2", §7 "Define one portable backup format".

Status: approved 2026-12-22. Built on `feat/add-portable-backup`. The decisions are listed at the end.

## Why

A person must be able to leave with their memory and get all of it back somewhere else. The JSON export cannot promise that:

- It stops at 100,000 records and still reports a matching `count`, so a cut-off file looks complete.
- It carries no links, coverage gaps, drawer descriptions, idempotency keys, source events or entities.
- It is plain text with no integrity check, and is built whole in memory.

## Goals

- One encrypted file format, written and read by the SDK and by a server that has no local store.
- A complete restore: same ids, same text, same history, same recall at the same moment.
- Any wrong key, damage or missing data is refused before a store appears.
- No record limit. Memory use does not grow with the number of records.

## Non-goals

- Merging a backup into an existing store. A restore always makes a new collection.
- Salvaging records from a damaged file.
- Replacing the readable exports. JSON, CSV and markdown stay as they are.
- Restoring into Postgres. A Postgres store can be backed up; the restored copy is a SQLite file.
- Backing up a `cloud` store from the SDK. The server makes that backup.
- The consequence ledger, the goal loop and guarded effects. They are separate stores, not memory. The preview says they are not in the file.
- Incremental backups and schedules.

## Anti-goals

- A restore that quietly drops something.
- A forgotten memory's text, id or name inside a new backup.
- A recovery secret in a log, an exception, a command's arguments or a connector tool.
- Home-made cryptography.

## Approaches

**Encryption**

- **A. An age v1 file, written with `cryptography` (picked).** [age](https://c2sp.org/age) is a public, versioned file format with streaming authenticated encryption, and published test vectors. A person can open the file with the ordinary `age` and `gunzip` programs, without this SDK. `cryptography` is widely used and has Windows wheels. Cost: about 150 lines here that follow the age specification, checked against the vectors.
- B. `pyrage`, bindings to an existing age implementation. No format code here. But its passphrase calls take whole byte strings; only its key-pair calls stream (checked in 1.4.0). Streaming would force a 74-character recovery secret, and it is a small extra native dependency. Used only in tests, as a second implementation to check ours against.
- C. PyNaCl `secretstream`. Reviewed and streaming, but the file around it would be our own invention, readable only by this SDK. Rejected.
- D. `Fernet`, or AES-GCM over the whole file. Needs the file in memory. Rejected.
- E. An encrypted zip or SQLCipher file. Zip encryption has no whole-file integrity in the standard library; SQLCipher ties the format to one database schema. Rejected.

**What is inside**

- **JSON Lines (picked).** Streams both ways, readable after decryption, independent of any database.
- A copy of the SQLite file. A server would have to build one, forgotten text would remain in it, and it fixes the format to today's tables. Rejected.
- The existing JSON document. Cannot be checked or read as a stream with the standard library. Rejected.

**Compression, inside the encryption**

- **gzip (picked).** In the standard library of every Python we support, streams both ways, and every computer can unpack it. Its decompressor can be told how much to give back per call, so a hostile file cannot flood memory. About 1.4 KB of JSON per memory becomes about 0.2 KB.
- Zstandard. Smaller and faster, but in the standard library only from Python 3.14, so it means another dependency. Rejected.
- xz. Smaller still, but slow to write, and the file chooses how much memory its reader needs. Rejected.

Compressing before encrypting shows an outsider only the total size, as an uncompressed file would.

**Where a restore goes**

- **A new SQLite file, moved into place when complete (picked).** Ids stay as they were and the original cannot be touched.
- A second `user` in the same database. `pdm_signatures.id` is the primary key across all users, so every id would collide with the original. Rejected.

## File layout

Extension: `.pdmbackup`. Three layers: JSON Lines, compressed with gzip, inside a binary age v1 file.

```
age-encryption.org/v1
-> scrypt <salt> 15
<wrapped file key>
--- <header MAC>
<16-byte nonce><64 KiB chunks, each ChaCha20-Poly1305, the last one marked final>
        └─ decrypts to one gzip member ─ unpacks to JSON Lines
```

By hand: `age -d my.pdmbackup | gunzip > my.jsonl`.

- **age:** exactly one `scrypt` stanza. Armor, other stanza types and mixed stanzas are refused. Work factor written: 15 (about 32 MB). The secret is random, so a higher factor adds nothing. Factors above the reader's limit (default 18) are refused before any work is done.
- **gzip:** one member, level 6, no file name and no time in its header. A second member, bytes after the end, or a missing end are damage.
- **JSON Lines:** one object per line, `\n` after each, no blank lines, no NaN or infinity. Non-ASCII characters are written as `\u` escapes, because stored metadata can hold half characters that plain UTF-8 cannot. A line is at most 16 MiB. Datetimes are ISO 8601 with an offset. A stored time without one is read as UTC.

### Limits while reading

Checked as bytes come out, before they are kept. The file's own numbers are never trusted.

| limit | default | stops |
|---|---|---|
| `max_line_bytes` | 16 MiB | one endless line filling memory |
| `max_expansion` | 200 times the bytes read so far, once 64 MiB have come out | a small file unpacking to a full disk |
| `max_plain_bytes` | none | total size; a server sets it |
| `max_records` | none | total count; a server sets it |
| `max_work_factor` | 18 | a costly key check |

gzip can reach about 1,000 times. 100,001 synthetic memories reached 22 times, and 92 times in the most repetitive case tried (tiny ids, equal times), so 200 leaves honest files alone. Bytes are unpacked in pieces of at most 64 KiB.

### First line: header

```json
{"type":"header","format":"pdm-backup","schema_version":1,
 "backup_id":"<uuid4>","exported_at":"2026-12-21T10:00:00+00:00",
 "producer":"pdm-memory/0.3.0","scope":"all",
 "collections":[{"id":"default","name":"default"}]}
```

- `exported_at` is when the snapshot was taken.
- `scope` is `all` or `selection`, stating whether the producer included everything the owner has.
- Collection ids are non-empty strings, unique in the file. In a local store the id is the store's `user`; the name is whatever the caller gives.

### Record lines

```json
{"type":"memory","collection":"default","data":{...}}
```

Types appear in this order, so a reader can insert as it goes. Out of order is invalid. Collections may be mixed within a type.

A key in **bold** is required. Another key may be left out and then has the value shown, or null when none is shown.

| type | keys of `data` | from |
|---|---|---|
| `drawer` | **`domain`**, `description` ("") | `pdm_drawers` |
| `source_event` | **`id`**, **`event_type`**, **`occurred_at`**, **`observed_at`**, **`ingested_at`**, **`content_hash`**, `source_system` ("chat"), `provenance` ({}), `raw_reference` (""), `capture_authority_state` ("unknown"), `compliance_state` ("unknown"), `source_actor_ids` ([]), `owner_entity_id` ("") | event layer, if present |
| `entity` | **`id`**, **`canonical_name`**, **`created_at`**, `entity_type` ("person"), `disambiguator` (""), `origin_field_id` (""), `aliases` ([]), `current_state_version` (1), `dissolved_at`, `merged_into` | event layer, if present |
| `memory` | next table | `pdm_signatures` |
| `mention` | **`id`**, **`surface_form`**, **`observed_at`**, `source_event_id` (""), `signature_id` (""), `field_id` (""), `entity_id`, `resolution` ("unresolved"), `resolved_at`, `confidence` | event layer, if present |
| `link` | **`pressure_id`**, **`neighbor_id`**, **`kind`** (`support` or `coaccess`), **`status_at_write`**, **`v_at_write`**, **`written_at`** | `pdm_links` |
| `field_membership` | **`id`**, **`entity_id`**, **`field_id`**, **`valid_from`**, **`created_at`**, `role` (""), `valid_to`, `state` ("active"), `derived_by` ("sdk"), `settled_at`, `end_settled_at` | field layer, if present |
| `memory_field` | **`id`**, **`signature_id`**, **`field_id`**, **`valid_from`**, **`created_at`**, `weight` (1.0), `confidence` (1.0), `valid_to`, `derived_by` ("sdk"), `settled_at`, `end_settled_at` | field layer, if present |
| `relationship` | **`id`**, **`source_entity_id`**, **`target_entity_id`**, **`relationship_type`**, **`valid_from`**, **`created_at`**, `directionality` ("directed"), `valid_to`, `state` ("active"), `derived_by` ("sdk"), `settled_at`, `end_settled_at` | field layer, if present |
| `coverage_gap` | **`source`**, **`gap_from`**, **`gap_to`** | `pdm_coverage_gaps` |

`user` is never written: the restore sets it. Derived rows (tag table, carried index, embeddings) are not carried; they are rebuilt.

`memory`:

| key | value |
|---|---|
| **`id`** | the memory's own id in the store it came from |
| **`status`** | `current` or `superseded` |
| **`compressed_fact`** | the text; null only when `text_sha256` is set |
| `text_sha256` | set only for a hash-only memory |
| **`created_at`**, **`p_magnitude`**, **`drawer_domain`** | as stored |
| `revision` (1) | integer from 1 |
| `superseded_by` | the next revision's id; set exactly when `status` is `superseded` |
| `supersedes` | the previous revision's id, if that revision is in the file |
| `valid_from`, `valid_to` | when the fact held |
| `source_event_id`, `primary_entity_id` | ids in the same collection |
| `idempotency_key` | a non-empty string on the latest revision only; else null |
| `extra` ({}) | object, keyed by producer name, for state only that producer understands |
| `source` ("manual"), `t_persistence` (30.0), `phase_privilege` (1.0), `effective_spike`, `intent_tags` ([]), `question_regime` ("neutral"), `domain` ("insight"), `retrieval_count` (0), `last_retrieved`, `validation_prediction_total` (0), `validation_prediction_correct` (0), `decay_rate` (0.9), `t_deadline`, `t_event_at`, `urgency_rate` (2.0), `metadata` ({}), `validation_status` ("UNVALIDATED"), `direction` (""), `outcome_source` (""), `due`, `watch_window` (days), `outcome` (""), `verdict` (""), `event_time`, `report_time` | as in `record_to_dict` |

A writer sends null, never `""`, for a missing idempotency key, and only the latest revision of a chain may carry one. A local store's earlier revision that has a key is written with null, and the key travels in `extra["pdm-memory"]["idempotency_key"]`.

`metadata` may not hold `connection_id`, `revision`, `supersedes`, `superseded_by` or `_pdm_backup`: the first must not leave, the others have their own keys. `write_backup` refuses them.

### What counts as the same row

- **A drawer may appear in several collections.** Its identity is the collection plus `domain`, so "general" in two collections is two rows and counts once in each. Two in one collection are a duplicate and invalid.
- A memory whose drawer has no `drawer` row is valid; the drawer is made without a description.
- Every `id` is unique in the whole file for its type, even across collections, because a restore may put them all in one database.
- A link is identified by collection, both ids and kind; a coverage gap by all its values and the collection.

### What a store holds only once

A file that breaks one of these cannot be restored, so it is `invalid` when written and when verified. Each rule is within one collection:

| rows | only once |
|---|---|
| `memory` | `idempotency_key`, when not null |
| `source_event` | `content_hash` |
| `entity` | normalised name with `disambiguator`, and normalised name with `origin_field_id`, dissolved entities included |
| `mention` | `source_event_id`, `signature_id` and `surface_form`, an empty id counting as a value |
| `field_membership` with no `valid_to` | `entity_id`, `field_id`, `role` |
| `memory_field` with no `valid_to` | `signature_id`, `field_id` |
| `relationship` with no `valid_to` | `source_entity_id`, `target_entity_id`, `relationship_type` |

A name is normalised by `pdm_memory.storage.events.normalize_surface` (runs of white space become one space, then case folding). A `field_id` is compared without surrounding white space.

### Values a store accepts

| key | values |
|---|---|
| `state` of a `field_membership` or `relationship` | `pdm_memory.storage.fields.MEMBERSHIP_STATES` |
| `derived_by` of a membership, memory field or relationship | `pdm_memory.storage.fields.DERIVATIONS` |
| `field_id` of a membership or memory field | matches `pdm_memory.storage.fields.FIELD_ID_PATTERN` |
| `resolution` of a mention | `pdm_memory.storage.events.RESOLUTION_METHODS` |
| `directionality` | `directed` or `symmetric` |
| `relationship_type` | not blank |
| a relationship's two entities | different |
| any whole number | from -2^63 to 2^63 - 1 |
| any time | has an offset under 24 hours, and is still within years 1 to 9999 in UTC |

### Last line: end

```json
{"type":"end",
 "counts":{"default":{"memory_current":2,"memory_superseded":1,"link":1,"drawer":1}},
 "omitted":{"outside_references":0}}
```

Counts come last because they are known only after streaming. The names are the record types, with `memory` split in two. A name that is absent means zero. Nothing may follow this line. `omitted` holds counts only, never ids. The number of forgotten memories is not recorded.

### Schema version

`schema_version` is one integer. Anything an older reader would lose raises it. A reader refuses a version it does not know, and refuses an unknown record type or key inside a version it does know. Producer-only additions go in `extra` and need no new version. Readers keep reading every older version.

## Recovery secret

`PDM-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX`: 26 random characters (130 bits, from `secrets`) and 2 check characters, in the Crockford base32 alphabet. The check characters are the first 10 bits of SHA-256 over the label, a colon and the 26, so a secret of one kind typed where another is asked for is caught as a mistake.

- The canonical text, with prefix and hyphens, is the age passphrase.
- Input is tolerant: case, spaces and hyphens are ignored, `O` reads as `0`, `I` and `L` as `1`, the prefix is optional.
- The check characters separate "you mistyped it" from "this is another file's secret".
- `PDM` is the label of a backup secret. The helpers take another label (2 to 8 letters A to Z) for other secrets of the same shape, such as the key of an encrypted store. Backup files accept only the `PDM` label.
- Always generated. A person's own passphrase is refused, on writing and on reading.
- One new secret per backup. It is not stored in the file, beside it, or in the store. Losing it means losing that backup, and the text shown with it says so.
- The CLI prints the new secret once to the terminal and reads one with a hidden prompt. There is no option that takes it as an argument. The connector gets no backup or restore tool.
- No exception, log line or `repr` contains it.

## Writing a backup

1. **Snapshot.** The driver opens one read transaction on the connection it already has and streams every table from it. No second connection, no change of journal mode, nothing that needs WAL. SQLite: a plain `BEGIN`. Postgres: `REPEATABLE READ, READ ONLY` with server-side cursors. `BaseStorage` gains `read_snapshot()`, which raises `NotImplementedError` by default like `links()`. Backing up inside an open `transaction()` is refused. The calling thread does nothing else with the store meanwhile. Saves from other connections go on in WAL mode and on Postgres; with a rollback journal they wait until the read ends.
2. **Select** what may leave (next section). Ids are kept, as hashes, in a private temporary SQLite database (`sqlite3.connect("")`), so memory use stays flat and no driver needs its own selection code.
3. **Encrypt and write** to a temporary file beside the target.
4. **Verify.** Close it, reopen it, run `verify_backup`, and compare the returned manifest with the one written.
5. **Offer.** Only then does it take its final name. An existing file is never overwritten. The name is given with a hard link, in one step; where the drive has none, the free name is claimed and the file moved over it, and a kill between those two can leave an empty file.

Any failure removes the temporary file: any exception at all, including a driver's own types and Ctrl-C.

`backup_store` writes several collections of one store from one snapshot, each with the name it is given. `Memory.backup` is the same call for the one `user` that `Memory` covers.

### What is left out

- **Forgotten memories**: deleted rows, unless they are an earlier revision of a live memory. Earlier revisions of a forgotten memory go with it.
- **Everything a carried memory does not reach.** An event is carried only if a carried memory or its mention points to it. An entity is carried only if a carried memory or mention names it, or a carried entity was merged into it. Memberships and relationships need every endpoint carried. A drawer needs a carried memory. This keeps names known only from a forgotten memory out of the file.
- **References to something not carried.** Links are dropped; `supersedes`, `source_event_id` and `primary_entity_id` become null. The metadata keys `contrary_to` and `rests_on` lose the missing ids. Each is counted in `outside_references`.
- **Mentions that become identical.** Clearing a reference to an event that is not carried can leave two mentions with the same event, memory and name. One is written, a resolved one first, and the others are counted in `duplicate_mentions`.
- **Repeated coverage gaps.** The local table can hold equal rows; one is written.
- **A caller's own `metadata["revision"]`** that is not the number written in `revision`, or is 1 on a memory with no history, does not come back. It is counted in `metadata_revision`.
- **Connections and access**: metadata `connection_id` is removed. Tokens, sessions and grants are not in any table the SDK reads.
- **Links between collections.** Every reference stays inside its own collection, so any selection of collections restores cleanly. If a support link to a live memory is left out, a `VALIDATED` dependent is written as `REOPENED`: the restored copy can no longer tell whether that support is in doubt, so it must not look cleared.

Coverage gaps: all of them for a whole store; for a selection, only those of sources a carried claim names.

Limits, stated in the docs: memory text, caller metadata, entity aliases, and an event's provenance, owner and actor ids are carried as they are. The SDK cannot know that a caller put a password in one of them. A non-finite number in metadata, or in a column that may be null, becomes null and is counted as `non_finite_values`. In any other column (such as `p_magnitude` or `decay_rate`) it stops the backup, which names the row and changes nothing.

## History

The SDK has no revision model today: `Memory.update(text=...)` overwrites the row. Revisions reach the SDK only through a backup made by a producer that keeps them, or folded into `metadata["history"]` by the website import.

- A superseded revision is restored as its own row with its original id and `is_deleted = 1`. Its metadata holds `superseded_by`; its successor's holds `supersedes` and `revision`. Those are the names the website import already uses.
- Every live read already skips deleted rows, so recall, search and `get` return only the latest fact.
- A later backup tells it from a forgotten memory by following `superseded_by` to a live row, step by step, where each next row names it back in `supersedes`. A deleted row without both is forgotten.
- Revision numbers are kept. If they are missing or do not rise along a chain, that chain is numbered from 1.
- Forgetting the latest revision forgets the whole chain in the next backup.
- `valid_from`, `valid_to` and `extra` have no columns. They are kept in one reserved metadata key, `_pdm_backup`, and lifted out again by the next backup.
- `Memory.history(memory_id)` (new) returns the earlier revisions, oldest first. Without it the history would be restored but unreachable.
- History folded by the website import stays in `metadata["history"]`.

## Recall state carried

Recall in the SDK depends on stored rows, not on embeddings. Carried exactly: text, tags, domain, drawer, regime, pressure, persistence, phase, spike, both verdict counts, `last_retrieved`, `retrieval_count`, `created_at`, decay and urgency, deadline and event time, claim fields, validation status, metadata (memory shape, anchors, clusters), links with `status_at_write` and `v_at_write`, coverage gaps. JSON keeps Python floats and microseconds exactly, so the same query at the same `as_of` gives the same hits, order and flags.

The exception is a store made with `store_raw=False`. Its rows hold `[HASH:...]`, and the ordinary save would hash that marker again. The restore writes the original hash from `text_sha256`, so duplicate checks still work. The text was never stored and cannot come back.

## Checking a file

`verify_backup` reads the file once, to the end:

| check | catches |
|---|---|
| secret's check characters | a typing mistake |
| file key unwraps, header MAC | a wrong key, a damaged header |
| tag on every chunk, final-chunk mark, nothing after it; one complete gzip member | damage, reordering, a cut-off file, added bytes |
| header first, end line last, known version and types | a file that is not a PDM backup, or a newer one |
| counts read equal counts stated | records lost by the producer |
| ids unique per type; every reference points to a carried row of the same collection | broken links |
| what a store holds only once, and the values it accepts | a file that would verify but not restore |
| each earlier revision points to a later one with a higher number, and no two to the same one | broken history: loops, forks, no latest |

No separate file checksum: the authenticated chunks already cover every byte, and a second hash would find nothing more.

Ids are checked, as hashes, in the same kind of temporary database.

## Restoring locally

```
backup file ──> check + load ──> temporary store ──> preview ──> commit ──> new store
                    └── any error: temporary store deleted, nothing else touched
```

1. **Prepare.** Read the header, then look at the destination (below). Load the file into `.<name>.restoring-<random>` in the destination folder, which must exist, readable by its owner only (mode 0600, which the new store keeps), inside one transaction, with all the checks above. Then compare row counts in the temporary store with the counts in the file.
2. **Preview.** Show when the backup was made, its collections, current and earlier memories, what was omitted, the destination, and whether the restore is partial. It always warns that memories forgotten after `exported_at` may be in the file.
3. **Commit.** Write the restore label, checkpoint any WAL, switch the journal to `DELETE`, close, flush to disk, then give it the destination name if that is free, in the same way as a backup. The new store appears complete or not at all.
4. **Discard**, or leaving the `with` block without a commit, deletes the temporary store. So does any exception, whatever its type: a store's own driver may raise errors that are not `sqlite3.Error`. The connection is closed first, because Windows does not delete an open file. Temporary stores for the same destination older than 24 hours are removed at the next prepare, even one the destination then refuses, because they may hold readable text.

The source store is never opened.

**Collections.** They go into one file and stay separate: each restores under a `user` equal to its collection id, so nothing from one appears in another's recall. The result lists the ids and names. When exactly one is restored, the caller may name the `user` instead. The restored store is an ordinary `Memory(path, user=...)`.

**The destination** must not exist. A leftover `-wal`, `-shm` or `-journal` beside it is refused too: SQLite would apply it to the new file and could replace the restored memories with old ones.

**Restoring the same file twice is refused while the first copy exists.** The label (`pdm_restores`: backup id, collections, counts, partial, times) is stored in the new store. If the destination holds a copy of this backup, `prepare_restore` raises `AlreadyRestoredError`, which names that copy, and writes nothing. It does not matter which collections were chosen. Once that copy is moved or deleted, the file restores again.

- The library can see only the destination it is given. A caller that knows of other copies checks them first with `read_restore_info`.
- The CLI does this for every `pdm-restored-*.db` in the destination folder. Its default name also comes from the backup id.
- Restoring into another folder on purpose makes another copy.

**Partial.** A restore is partial when it brings back fewer collections than the file holds. The preview and result say `partial=True` and list what was left; the label keeps that; the default file name ends in `-partial`. A damaged file is never restored partially. A complete restore of a `scope: selection` file is not partial, but the preview says the backup itself covered chosen collections.

## Errors

All inherit `BackupError`, which has a stable `code`. Messages are for people and never contain the secret or memory text.

| class | code | when |
|---|---|---|
| `RecoverySecretError` | `secret_malformed` | mistyped or not a PDM secret |
| `WrongSecretError` | `wrong_secret` | well-formed, but does not open this file, or the key line is damaged. The format cannot tell these apart |
| `NotABackupError` | `not_a_backup` | not an age file, or not PDM content |
| `UnsupportedBackupError` | `unsupported_version` | newer schema, unknown type or key |
| `DamagedBackupError` | `damaged` | failed MAC or tag, cut off, trailing bytes |
| `InvalidBackupError` | `invalid` | authentic, but counts, links, order or history do not add up |
| `BackupLimitError` | `limit_exceeded` | above a `BackupLimits` value |
| `BackupSourceError` | `source_unsupported` | this store cannot be backed up |
| `AlreadyRestoredError` | `already_restored` | a copy of this backup is at the destination; `.existing` describes it |
| `DestinationError` | `destination_refused` | destination holds something else, has leftover SQLite files beside it, or its folder does not exist |

Two messages are fixed, so every place that shows them says the same:

- `wrong_secret`: "This recovery secret does not open this file, or the start of the file is damaged."
- `already_restored`: "This backup is already restored. Nothing was written. To restore it again, first move or delete that copy." The SDK adds the copy's path before "Nothing was written"; a server names its collection there.

`OSError` (disk full, drive removed) and errors from a caller's `store_factory` pass through after cleanup. A missing `cryptography` raises `ImportError` with the install command. `import_json` given a backup says to use restore instead of failing on the bytes.

## Contract for consumers

Three modules. `pdm_memory.io.backup` is the format and needs no store. `pdm_memory.io.store_backup` writes a local store. `pdm_memory.io.restore` makes one. Install `pdm-memory[backup]`, which adds `cryptography>=42`. All three import without it; the secret helpers work without it; reading or writing a file then raises `ImportError`.

```python
# pdm_memory.io.backup
SCHEMA_VERSION: int = 1
RECORD_TYPES: tuple[str, ...]        # the types above, in file order

@dataclass(frozen=True)
class BackupCollection:
    id: str
    name: str

@dataclass(frozen=True)
class BackupRecord:
    type: str                        # one of RECORD_TYPES
    collection: str                  # BackupCollection.id
    data: dict[str, Any]             # JSON values only
    original_id: str | None = None   # see below

@dataclass(frozen=True)
class BackupHeader:
    schema_version: int
    backup_id: str
    exported_at: datetime
    producer: str
    scope: Literal["all", "selection"]
    collections: tuple[BackupCollection, ...]

@dataclass(frozen=True)
class BackupManifest:
    header: BackupHeader
    counts: dict[str, dict[str, int]]    # collection id -> name -> count
    omitted: dict[str, int]

@dataclass(frozen=True)
class BackupLimits:
    max_records: int | None = None
    max_plain_bytes: int | None = None   # after unpacking
    max_expansion: int = 200
    max_line_bytes: int = 16 * 1024 * 1024
    max_work_factor: int = 18

def new_recovery_secret(*, label: str = "PDM") -> str: ...
def normalize_recovery_secret(text: str, *, label: str = "PDM") -> str: ...

def write_backup(
    out: BinaryIO, secret: str, *,
    collections: Sequence[BackupCollection],
    records: Iterable[BackupRecord],
    scope: Literal["all", "selection"],
    producer: str,
    exported_at: datetime,
    backup_id: str | None = None,              # default: a new uuid4
    omitted: Mapping[str, int] | None = None,  # read after `records` is exhausted
) -> BackupManifest: ...

def open_backup(
    source: BinaryIO, secret: str, *, limits: BackupLimits | None = None,
) -> BackupReader: ...
# Reads up to the header, so a bad secret, format or version is raised here.
# BackupReader: context manager; .header; iterates BackupRecord once;
# .manifest raises RuntimeError until iteration has finished without an error.

def verify_backup(
    source: BinaryIO, secret: str, *, limits: BackupLimits | None = None,
) -> BackupManifest: ...

def remap_record(
    record: BackupRecord, namespace: uuid.UUID, *,
    only: Collection[str] | None = None,       # record types; None: all
) -> BackupRecord: ...
# Rows of the chosen types get str(uuid5(namespace, old_id)), and so does every
# reference to them, `contrary_to` and `rests_on` in metadata included.
# Nothing else changes.

# Errors, all here:
class BackupError(Exception):
    code: str
# RecoverySecretError, WrongSecretError, NotABackupError, UnsupportedBackupError,
# DamagedBackupError, InvalidBackupError, BackupLimitError, BackupSourceError,
# DestinationError, AlreadyRestoredError (.existing: RestoreResult)
```

`original_id` is the id the row has in the file. `open_backup` sets it on every row that has an `id`, and `remap_record` never changes it, so a consumer can remap and still compare with the memories it came from. `write_backup` ignores it.

```python
# pdm_memory.io.store_backup
def backup_store(
    storage: BaseStorage, path: str | Path, secret: str, *,
    collections: Sequence[BackupCollection],   # id: a `user` in this store
    scope: Literal["all", "selection"] = "all",
) -> BackupManifest: ...
```

```python
# pdm_memory.io.restore
StoreFactory = Callable[[str], EventfulSQLiteDriver]

def prepare_restore(
    path: str | Path, secret: str, destination: str | Path, *,
    user: str | None = None,                   # only with exactly one collection
    collections: Sequence[str] | None = None,  # collection ids; None: all
    limits: BackupLimits | None = None,
    store_factory: StoreFactory | None = None, # None: EventfulSQLiteDriver
) -> PreparedRestore: ...
# PreparedRestore: context manager; .preview; .commit() -> RestoreResult
# (a second call returns the same result); .discard()

@dataclass(frozen=True)
class RestorePreview:
    manifest: BackupManifest
    destination: Path
    collections: tuple[BackupCollection, ...]
    not_restored: tuple[BackupCollection, ...]
    partial: bool

@dataclass(frozen=True)
class RestoreResult:
    backup_id: str
    exported_at: datetime
    restored_at: datetime
    destination: Path
    collections: tuple[BackupCollection, ...]
    not_restored: tuple[BackupCollection, ...]
    users: dict[str, str]                      # collection id -> Memory user
    restored: dict[str, dict[str, int]]
    skipped: dict[str, dict[str, int]]         # collections not chosen
    partial: bool

def default_restore_name(
    header: BackupHeader, collections: Sequence[str] | None = None,
) -> str: ...
# "pdm-restored-<first 8 of backup_id>.db", or "...-partial.db"

def read_restore_info(
    path: str | Path, *, store_factory: StoreFactory | None = None,
) -> RestoreResult | None: ...
# None when the file is missing, is not a store, or was not made by a restore.
# Without a factory it reads the file without changing it and creates nothing.
# With one, the factory opens the store and its errors pass through.
```

```python
# Memory (local stores)
Memory.backup(path: str | Path, secret: str) -> BackupManifest
Memory.history(memory_id: str) -> list[SignatureRecord]

# BaseStorage (default: NotImplementedError)
read_snapshot() -> ContextManager[StoreSnapshot]
# StoreSnapshot.rows(table: str, user: str) -> Iterator[Mapping[str, Any]]

# CLI
# pdm-cli --user U backup --store S --out F.pdmbackup
# pdm-cli restore F.pdmbackup [--to PATH] [--collection ID ...] [--as-user U] [--yes]
```

`write_backup` needs only `out.write`. The readers need only `source.read(n)`; neither seeks. Streams are the caller's to open and close.

**A server without the local store**

To make a backup:

1. Read all rows from one consistent snapshot, and pass `records` as a generator in the order of `RECORD_TYPES`.
2. Apply "What is left out", and take the reserved keys out of `metadata`. `write_backup` refuses a broken reference, a wrong order, a duplicate, a reserved or an unknown key, but it cannot know that a memory was forgotten.
3. `memory` and `drawer` are the minimum. `link` is needed for the same validation flags, and `source_event` for the origin. Other types are optional, but anything the owner has that is not written must be counted in `omitted`, under a name of the producer's choice.
4. Write each memory under its own id. If an event or entity is used by two collections, write it once in each and give each copy its own id: apply `remap_record(record, namespace, only={"source_event"})` (or `{"source_event", "entity"}`) to every record of that collection, with a namespace per collection. Memory ids stay as they are.
5. State the SDK has no field for goes in `extra[<producer>]`. Ids inside it are not remapped or checked.
6. Follow "What a store holds only once" and "Values a store accepts". `write_backup` refuses a file that breaks them, so the server maps its own values first: a missing idempotency key is null, never `""`; an earlier revision's key is null; two rows that would be one row in a store are merged, and the merge is counted in `omitted`.
7. Run `verify_backup` on the stored file and compare manifests before offering it.

To restore:

1. Set `BackupLimits`: an uploaded file and its secret both come from outside. Set `max_records` and `max_plain_bytes`, a `max_line_bytes` of 1 MiB, and a `max_work_factor` of 15, which opens everything the SDK writes.
2. Run `verify_backup` for the preview. Show the manifest.
3. On confirmation, iterate `open_backup` inside one database transaction and commit only after the loop ends without an error. Records are authenticated as they arrive; completeness is known only at the end. Check that `backup_id` still matches the preview.
4. Remap all ids with the new collection's id as `namespace`. The original rows may still exist, and ids in a file are not always UUIDs. Use `original_id` to find memories forgotten since the backup.
5. Refuse a second restore of a `backup_id` while the owner still has a collection made from it: write nothing, name that collection, and use the code and message above.
6. Set the owner from the signed-in person. The file does not name one.
7. Report restored + skipped + failed equal to the counts in the file. Any failed record makes the result partial.
8. Never log, store or queue the secret in readable form. The SDK does not.

**A local app with its own encrypted store**

- `store_factory` gets a path and returns an `EventfulSQLiteDriver` or subclass whose connection is already unlocked. The path may not exist yet. The temporary store is then encrypted too, and stays on the destination drive.
- `backup_store` and `prepare_restore` use one connection, on the calling thread, and leave the journal mode alone until the last step of a restore, which leaves a single file.
- The app checks the stores it knows with `read_restore_info(path, store_factory=...)` before it restores.
- Copying a live store is `backup_store`, never a file copy. Call it outside any open `transaction()`; inside one it is refused.

## Code

- `pdm_memory/io/backup_errors.py` (new): the error classes, re-exported by `backup.py`.
- `pdm_memory/io/recovery_secret.py` (new): the secret helpers, re-exported by `backup.py`. This file and `BackupError` and `RecoverySecretError` are shared with the encrypted portable store; whichever is built first adds them.
- `pdm_memory/io/_age.py` (new): the age file, streaming, no PDM knowledge.
- `pdm_memory/io/_backup_lines.py` (new): gzip and JSON Lines, with the limits.
- `pdm_memory/io/_backup_check.py` (new): record fields, order, duplicates, references, history.
- `pdm_memory/io/backup.py` (new): write, read, verify, remap.
- `pdm_memory/io/store_backup.py` (new): what may leave a local store.
- `pdm_memory/io/restore.py` (new): temporary store, preview, commit, label.
- `pdm_memory/storage/base.py`, `sqlite_driver.py`, `postgres_driver.py`: `read_snapshot()` and the lookup behind `history`.
- `pdm_memory/memory.py`, `tools/cli.py`: `backup`, `history`, and the two commands.
- `pdm_memory/io/json_transfer.py`: only the message for a backup file. The JSON export's silent stop at its limit is a separate fix.
- `pyproject.toml`: the `backup` extra; `cryptography` and `pyrage` in `dev`.

`cryptography` stays optional, like the connector and Postgres drivers. The lower bound stays at 42 because the newest releases have no wheels for Intel Macs; pip then picks an older one.

## Tests

`tests/test_recovery_secret.py`, `test_age.py`, `test_backup.py`, `test_store_backup.py`, `test_restore.py`.

**Acceptance: 100,001 records restore completely, counts reconciled**
- Back up and restore 100,001 memories; counts written, read and stored are equal, and so is a hash over all ids and texts.
- Peak traced memory for 20,000 records stays within a fixed bound of that for 2,000.

**Acceptance: a corrected record returns with its history, recall gives the latest**
- A file with a memory corrected twice: recall returns only the third text; `history` returns the first two in order.
- Back up the restored store, restore again: same records.
- Same query and `as_of` before and after: same ids, order, pressures and flags, on a store with links, claims, gaps, shapes and touched memories.
- Forget the latest revision, back up: none of the three texts or ids is in the decrypted file.

**Acceptance: wrong key, missing data or damage refused, active memory unchanged**
- Wrong secret, mistyped secret, own passphrase: the right error each time.
- One byte flipped in the header, first, middle and last chunk; the file cut at every chunk boundary and inside one; bytes added; two chunks swapped.
- Authentic files with a missing record, wrong count, missing end line, broken link, looped or forked chain, newer version, unknown key.
- A file that unpacks past each limit, including one endless line, is refused with little memory used.
- In each case the source store's bytes are unchanged, no destination exists and no temporary file remains.
- A disk-full error, an exception type of the test's own, and Ctrl-C, while loading and while committing, give the same outcome.

**Acceptance: restoring twice makes no second copy**
- The second restore raises `already_restored` and names the first copy, the folder's files are unchanged, and a memory saved in between is still there. After that copy is deleted, the file restores.
- A destination holding another store is refused, unchanged.
- `remap_record` gives the same ids twice, different ids for another namespace, and keeps `original_id`.

**Acceptance: a partial restore is labelled**
- Two collections, one selected: preview, result, stored label and default name all say partial; `skipped` holds the other's counts.
- Several collections restored together do not appear in each other's recall.

**Also**
- age: the public [CCTV age vectors](https://github.com/C2SP/CCTV/tree/main/age) for scrypt, header and stream cases; `pyrage`, a separate implementation, opens our files and we open its files.
- Exclusions: connection id, outside references, an entity and event known only from a forgotten memory, a cross-collection support link.
- Saving from another connection during a backup: the file holds exactly the earlier state (SQLite in WAL; Postgres in CI). With a rollback journal and exclusive locking, a backup on the store's only connection works.
- Two collections of one store in one backup, both with a drawer named "general".
- The secret appears in no log record, exception text or `repr`.
- Hash-only store round trip; `cloud` store refused; import without `cryptography` gives the install hint.

## Decisions

1. **Several collections in one local restore:** one file, each collection separate.
2. **Encrypted file:** the age format on top of `cryptography`.
3. **Keeping the old text when `update(text=...)` corrects a memory:** a separate issue. Until then a local backup carries only the history the store already has.
4. **Recovery secret:** a new one for each backup.
5. **Compression:** yes, inside the encryption, with gzip and the limits above.
6. **A second restore of the same file:** refused while the first copy exists, here and on a server.

## Left to the builder

Message wording, private helper names, batch sizes, the SQL for the selection rules, and how the age code splits into functions.
