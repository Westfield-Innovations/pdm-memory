# Import the Website Download Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `import_signatures_json` recognises the website download (`memories`), accounts for every record as saved, skipped or failed, raises on files it cannot read, and offers a dry run.

**Architecture:** Detect the format and validate the total up front, convert website records into the dicts `dict_to_record` already reads (folding earlier revisions into the current memory's `metadata["history"]`), then run the existing save loop. A final check raises if saved + skipped + errors differs from the file's record count.

**Tech Stack:** Python 3, pytest, the SDK's SQLite store (`Memory(store=<path>)`) in tests.

**Spec:** `docs/superpowers/specs/2026-12-18-import-website-download-design.md`

## Global Constraints

- All work in `pdm-memory` on branch `fix/import-website-download`. No commits to companion_api.
- The result dict keeps `saved`, `skipped`, `errors` (ints); adds `format` (`"signatures"`, `"records"` or `"memories"`); website imports also get `not_carried`.
- `not_carried` for the website format is exactly `["p_magnitude", "t_persistence", "intent_tags", "validation_prediction_total", "validation_prediction_correct", "verdict"]`.
- Format errors raise `ValueError` with a message naming what was found and what was expected.
- Commit messages: `type: subject`, imperative, under 72 chars, no co-author or tool attribution lines. Add files by name.
- Before calling the branch done: `.venv/bin/pytest tests/`, `.venv/bin/mypy` (CI runs both).

## Review Focus

1. **The same text twice in one file** (two current website memories, or an SDK file with duplicates): a real import saves the first and skips the second; the dry run must report the same counts. → Task 3.
2. **A superseded chain that loops or ends on a record not in the file**: each such record counts as failed; the import finishes. → Task 2.
3. **A file that is a bare JSON list, a string, or a number**: `ValueError`, not `AttributeError`. → Task 1.
4. **`count` that is not an integer** (`"1"`, `true`, `null`): `ValueError` as a wrong total; only an absent `count` skips the check. → Task 1.
5. **Importing the same website download twice**: the second run saves 0 and its counts still add up to the record count. → Task 2.

---

### Task 1: Detect the format, check totals, guard the accounting

**Files:**
- Modify: `pdm_memory/io/json_transfer.py` (`import_signatures_json`, new helper)
- Modify: `pdm_memory/memory.py:628-645` (`import_json` return annotation only)
- Test: `tests/test_json_transfer.py` (new)

**Interfaces:**
- Produces: `_detect_items(raw: Any) -> tuple[str, list[Any]]` in `json_transfer.py`, returning `(format_name, items)`; raises `ValueError`.
- Produces: `import_signatures_json(...) -> dict[str, Any]` with keys `saved`, `skipped`, `errors`, `format`. `Memory.import_json` annotated `-> dict[str, Any]`.

- [ ] **Step 1: Write the failing tests** in `tests/test_json_transfer.py`. Use a `tmp_path` SQLite store, `Memory(store=str(tmp_path / "t.db"), user="u")`, and a helper `_write(tmp_path, payload) -> Path` that dumps JSON.

```python
@pytest.mark.parametrize("payload", [{"items": []}, {"signatures": {"a": 1}}, [], "x", 3])
def test_an_unreadable_structure_raises(mem, tmp_path, payload):
    with pytest.raises(ValueError):
        mem.import_json(_write(tmp_path, payload))

@pytest.mark.parametrize("count", [2, 0, "1", True, None])
def test_a_wrong_total_raises(mem, tmp_path, count):
    payload = {"count": count, "signatures": [{"id": "a", "compressed_fact": "one"}]}
    with pytest.raises(ValueError):
        mem.import_json(_write(tmp_path, payload))

@pytest.mark.parametrize("payload", [{"count": 0, "memories": []}, {"memories": []}, {"count": 0, "signatures": []}])
def test_an_empty_collection_imports_as_empty(mem, tmp_path, payload):
    counts = mem.import_json(_write(tmp_path, payload))
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (0, 0, 0)
    assert mem.count() == 0

def test_an_sdk_export_imports_as_before(tmp_path):
    # save two memories with tags and p_magnitude=77 in src.db, export_json,
    # import into dst.db; assert counts == saved 2 / skipped 0 / errors 0,
    # counts["format"] == "signatures", and each record's compressed_fact,
    # intent_tags and p_magnitude match the source.

def test_a_records_file_without_count_imports(mem, tmp_path):
    counts = mem.import_json(_write(tmp_path, {"records": [{"text": "old file"}]}))
    assert (counts["saved"], counts["format"]) == (1, "records")
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/pytest tests/test_json_transfer.py -v`
Expected: the raise cases and `format` assertions FAIL; the empty and round-trip counts may already pass.

- [ ] **Step 3: Implement `_detect_items` and wire it in.** Top level must be a `dict`. The first of `"signatures"`, `"records"`, `"memories"` present names the format; its value must be a `list`. If `"count"` is present it must be an `int` (not `bool`) equal to `len(items)`. After the save loop, if `saved + skipped + errors != len(items)` raise `ValueError`. Add `"format"` to the result.

- [ ] **Step 4: Run the new tests and the existing import tests**

Run: `.venv/bin/pytest tests/test_json_transfer.py tests/test_tier2.py tests/test_claims.py tests/test_links.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add pdm_memory/io/json_transfer.py pdm_memory/memory.py tests/test_json_transfer.py
git commit -m "fix: refuse unreadable import files and wrong totals"
```

### Task 2: Map the website download and fold earlier revisions

**Files:**
- Modify: `pdm_memory/io/json_transfer.py`
- Test: `tests/test_json_transfer.py`

**Interfaces:**
- Consumes: `_detect_items` from Task 1.
- Produces: `_website_items(items: list[Any]) -> tuple[list[dict[str, Any]], int, int]` returning `(sdk_shaped_items, skipped, errors)`; the importer adds those two counts to its own. Constant `WEBSITE_NOT_CARRIED` (the list in Global Constraints).

Mapping (from the spec): `id`→`id`, `text`→`compressed_fact`, `drawer`→`drawer_domain`, `source`→`source`, `event_time`→`event_time`, `recorded_at`→`created_at`; `collection_id`, `collection`, `source_reference`, `connection_id`, `rests_on`, `supersedes`, `revision` → `metadata` under the same names. Each superseded record appends `{"id", "text", "revision", "recorded_at"}` to its current record's `metadata["history"]`, sorted by `revision` ascending.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_issue_fixture_gives_one_recovered_item(mem, tmp_path):
    payload = {"count": 1, "memories": [{"id": "x", "text": "blue jar", "status": "current"}]}
    counts = mem.import_json(_write(tmp_path, payload))
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (1, 0, 0)
    assert counts["format"] == "memories"
    assert counts["not_carried"] == list(WEBSITE_NOT_CARRIED)
    assert mem.get("x").text == "blue jar"

def test_a_memory_corrected_twice_comes_back_once_with_its_history(mem, tmp_path):
    # r1 (superseded_by r2), r2 (superseded, supersedes r1, superseded_by r3),
    # r3 (current, revision 3, supersedes r2). File order: r3, r1, r2.
    counts = mem.import_json(_write(tmp_path, payload))
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (1, 2, 0)
    assert mem.count() == 1
    rec = mem._storage.get("r3", user="u")
    assert [h["id"] for h in rec.metadata["history"]] == ["r1", "r2"]
    assert rec.metadata["supersedes"] == "r2" and rec.metadata["revision"] == 3

def test_website_fields_land_where_the_spec_says(mem, tmp_path):
    # one current record with every website field set; assert drawer_domain,
    # source, event_time, created_at and each metadata key listed above.

@pytest.mark.parametrize("bad", [
    {"id": "o", "text": "orphan", "status": "superseded", "superseded_by": "missing"},
    {"id": "l1", "text": "loop", "status": "superseded", "superseded_by": "l1"},
    {"id": "f", "text": "gone", "status": "forgotten"},
    {"id": "b", "text": "   ", "status": "current"},
    "not an object",
])
def test_an_unusable_website_record_counts_as_failed(mem, tmp_path, bad):
    payload = {"count": 2, "memories": [{"id": "ok", "text": "fine", "status": "current"}, bad]}
    counts = mem.import_json(_write(tmp_path, payload))
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (1, 0, 1)

def test_importing_the_same_download_twice_saves_nothing_new(mem, tmp_path):
    # import the corrected-twice payload twice; second counts == (0, 3, 0)
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/pytest tests/test_json_transfer.py -v -k "website or issue or corrected or twice"`
Expected: FAIL (website files currently save nothing).

- [ ] **Step 3: Implement `_website_items` and call it when the format is `"memories"`.** Follow `superseded_by` with a visited set; a chain that revisits a record or reaches an id not in the file counts that record as failed. Status other than `current`/`superseded`, a non-dict, or blank `text` counts as failed. Set `not_carried` in the result only for this format.

- [ ] **Step 4: Run the whole file**

Run: `.venv/bin/pytest tests/test_json_transfer.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add pdm_memory/io/json_transfer.py tests/test_json_transfer.py
git commit -m "fix: import the website download with its revision history"
```

### Task 3: Dry run

**Files:**
- Modify: `pdm_memory/io/json_transfer.py` (`import_signatures_json`)
- Modify: `pdm_memory/memory.py` (`import_json`)
- Test: `tests/test_json_transfer.py`

**Interfaces:**
- Produces: `import_signatures_json(storage, path, *, user="default", skip_duplicates=True, dry_run=False) -> dict[str, Any]` and `Memory.import_json(path, *, skip_duplicates=True, dry_run=False) -> dict[str, Any]`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("payload_name", ["corrected_twice", "sdk_with_duplicate_text"])
def test_a_dry_run_predicts_the_real_counts_and_writes_nothing(tmp_path, payload_name):
    # build the payload; dry-run into a.db, real run into b.db
    with Memory(store=str(tmp_path / "a.db"), user="u") as dry, Memory(store=str(tmp_path / "b.db"), user="u") as real:
        predicted = dry.import_json(path, dry_run=True)
        actual = real.import_json(path)
        assert predicted == actual
        assert dry.count() == 0
```

`sdk_with_duplicate_text` is a `signatures` file with two records of different ids and the same `compressed_fact`: the real run gives saved 1, skipped 1.

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/pytest tests/test_json_transfer.py -v -k dry_run`
Expected: FAIL with an unexpected keyword `dry_run`.

- [ ] **Step 3: Implement.** With `dry_run=True` skip `storage.save` and the transaction; keep the storage duplicate lookups, and also track ids and fact hashes "saved" earlier in the same run so a duplicate within the file is skipped as the real run would. Pass `dry_run` through `Memory.import_json`; log `[PDM] import_json dry run` instead of the normal line.

- [ ] **Step 4: Run the file**

Run: `.venv/bin/pytest tests/test_json_transfer.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add pdm_memory/io/json_transfer.py pdm_memory/memory.py tests/test_json_transfer.py
git commit -m "feat: preview an import with a dry run"
```

### Task 4: An unedited website download as a fixture

**Files:**
- Create: `tests/fixtures/website_download.json`
- Test: `tests/test_json_transfer.py`
- Temporary, never committed: `/Users/admin/Azus/companion_api/pdm/tests/test_dump_website_download.py`

**Interfaces:**
- Consumes: the importer from Tasks 1–3.

- [ ] **Step 1: Confirm the local companion_api export code matches stage**

Run: `cd /Users/admin/Azus/companion_api && git fetch -q origin stage && git diff origin/stage -- pdm/memory_controls.py pdm/apis/memory_views.py`
Expected: no output. If there is output, build the fixture from a `git worktree add` of `origin/stage` instead.

- [ ] **Step 2: Write the throwaway dump test in companion_api.** Reuse `make_signature`, `make_user` and the JWT/`_call`/`_correct` pattern from `pdm/tests/test_memory_controls.py`, and `SourceEvent` creation from `pdm/tests/test_source_event.py`. Synthetic account with: one plain memory; one corrected twice through `POST /api/v1/pdm/memory/<id>/correct/`; one with a source event whose `raw_reference` is set and that rests on the plain memory (`write_support(it, [plain])`, so no extra record); one in a second `Workspace`. Call `GET /api/v1/pdm/memory/export/?file=json` and write `response.content` byte-for-byte to the path in env var `WEBSITE_DOWNLOAD_OUT`.

- [ ] **Step 3: Run it with companion_api's CI env** (per its CLAUDE.md: `.venv`, env from `.github/actions/setup-env`, `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib`)

Run: `WEBSITE_DOWNLOAD_OUT=/Users/admin/Azus/pdm-memory/tests/fixtures/website_download.json .venv/bin/python manage.py test pdm.tests.test_dump_website_download`
Expected: OK, and the file has `"count": 6` (plain, three revisions, source-referenced, second collection) and six `memories`.

- [ ] **Step 4: Delete the throwaway test and confirm companion_api is clean**

Run: `rm /Users/admin/Azus/companion_api/pdm/tests/test_dump_website_download.py && git -C /Users/admin/Azus/companion_api status --porcelain`
Expected: no output.

- [ ] **Step 5: Write the test**

```python
def test_an_unedited_website_download_accounts_for_every_record(mem):
    path = Path(__file__).parent / "fixtures" / "website_download.json"
    total = len(json.loads(path.read_text())["memories"])
    counts = mem.import_json(path)
    assert counts["saved"] + counts["skipped"] + counts["errors"] == total
    assert (counts["saved"], counts["skipped"], counts["errors"]) == (4, 2, 0)
    assert mem.count() == 4
```

- [ ] **Step 6: Run the full suite and type check**

Run: `.venv/bin/pytest tests/ -q && .venv/bin/mypy`
Expected: all pass; mypy reports no issues.

- [ ] **Step 7: Commit**

```bash
git add tests/fixtures/website_download.json tests/test_json_transfer.py
git commit -m "test: import an unedited website download"
```
