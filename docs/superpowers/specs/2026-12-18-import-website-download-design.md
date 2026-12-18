# Import the website download — design

Issue: Westfield-Innovations/pdm-memory#67. Spec: "PDM for Everyday Users Build Spec v2", §7 "Fix the file mismatch first".

## Why

A person who downloads their memories from the website ("my-memories.json") and imports that file with the SDK gets 0 saved, 0 skipped, 0 errors: the importer reads only `signatures` or `records`, and the website writes `memories`. The "change your AI, even leave Westfield, keep your memory" promise rests on that file coming back. An import must account for every record or fail loudly.

## Goals

- Recognise three formats: SDK export (`signatures`), older files (`records`), website download (`memories`).
- Every record in the file ends as saved, skipped or failed; the three add up to the number of records.
- A dry run shows what would come back and what the format cannot carry, before anything is written.
- SDK exports import exactly as before.

## Non-goals

- No change to the website export or to companion_api.
- No CSV or markdown import.
- No backup/restore, encryption or streaming beyond 100,000 (later §7 items).

## Anti-goals

- A file that imports nothing without an error.
- Corrected-away revisions coming back as current memories.

## Approaches

- **A. Convert at the door (picked).** Detect the format, validate it, turn website records into the dicts `dict_to_record` already reads, then run the existing save loop. One path for duplicate checks, transaction and counts.
- B. A separate `import_website_json`. Duplicates the save logic, and the caller must know which file it holds. Rejected.
- C. Make the website export `signatures`. Files already downloaded would stay broken. Rejected.

## Design

**Format detection** (`json_transfer.py`). The top level must be an object. The first of `signatures`, `records`, `memories` present names the format. None present, or the value is not a list: raise `ValueError` naming the keys found and the keys expected.

**Totals.** If `count` is present and differs from the array length: raise. `records` files without `count` are accepted. An empty array with `count` 0 or absent is a clean empty import.

**Website mapping.** For each record with `status == "current"`:

| website | SDK record |
|---|---|
| `id` | `id` |
| `text` | `compressed_fact` |
| `drawer` | `drawer_domain` |
| `source` | `source` |
| `event_time` | `event_time` |
| `recorded_at` | `created_at` |
| `collection_id`, `collection`, `source_reference`, `connection_id`, `rests_on`, `supersedes`, `revision` | `metadata` under the same names |

Pressure, persistence, tags and verdict fields take the SDK defaults; the website does not carry them.

**Earlier revisions.** A record with `status == "superseded"` is not saved. Follow `superseded_by` to the current record in the same file and append `{id, text, revision, recorded_at}` to that record's `metadata["history"]`, oldest first; count it as skipped. If the chain does not reach a current record in the file, count it as failed. A record with any other status, or that is not an object, or has no text, counts as failed.

**Accounting.** After the loop, if `saved + skipped + errors` differs from the array length, raise. This is the guard against the silent zero.

**Dry run.** `import_signatures_json(..., dry_run=True)` and `PDMMemory.import_json(..., dry_run=True)` run detection, validation, mapping and the duplicate checks, write nothing, and return the counts it would produce.

**Result.** The dict keeps `saved`, `skipped`, `errors` and adds `format` (`"signatures"`, `"records"` or `"memories"`). For the website format it also adds `not_carried`: the field names the format lacks (pressure, persistence, tags, verdicts), so a caller can tell the person what will not come back.

## Tests (`tests/test_json_transfer.py`, new)

- `{"count":1,"memories":[{"id":"x","text":"blue jar","status":"current"}]}` gives one saved.
- A memory corrected twice imports as one current memory with two history entries; skipped is 2.
- Unknown structure, non-list array, and a wrong `count` each raise.
- `{"count":0,"memories":[]}` imports as empty without an error.
- An SDK export round-trips as before (export, import into a fresh store, same records).
- Dry run returns the same counts and leaves the store empty.
- An unedited website download, committed as a fixture, imports with saved + skipped + errors equal to its record count.

## The website fixture

Built with companion_api's real `export_records` for a synthetic test account (one plain memory, one corrected twice, one with a source reference, one in a second collection), the JSON body saved unchanged as `tests/fixtures/website_download.json`. No real memories go in the repo.

## Left to the builder

Error message wording; helper names; the in-memory store used by the tests.
