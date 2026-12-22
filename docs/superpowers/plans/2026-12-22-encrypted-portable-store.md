# Encrypted Portable Store Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The SDK can create, open, use and cleanly close an encrypted memory folder that survives being moved to another computer or pulled out during a save.

**Architecture:** `PortableSQLiteDriver` is the SDK's event-aware SQLite driver running on one SQLCipher connection. `PortableStore` owns the folder around it: the store ID, the key check, the single-writer lock, collections, and a `use()` block that is one transaction and tells the caller whether it was saved. Drive rules are a pure function; collecting the facts from Windows is part 3.

**Tech Stack:** Python 3.10+, `sqlcipher3` 0.7 (SQLCipher 4.22), `cryptography` for HKDF, pytest.

**Spec:** `docs/superpowers/specs/2026-12-21-windows-local-app-design.md`, section "Part 1 in detail". Issue: Westfield-Innovations/pdm-memory#69.

## Global Constraints

- Branch `feat/add-encrypted-store` from `origin/main` (`git fetch origin && git switch -c feat/add-encrypted-store origin/main`). The design and this plan may still be untracked in the checkout; do not commit them with code.
- New extra `portable = ["sqlcipher3>=0.7", "cryptography>=42"]`; the same two lines in `dev`. `dependencies` does not change.
- `import pdm_memory`, `pdm_memory.storage` and `pdm_memory.storage.drive_policy` work without the extra.
- Python 3.10 syntax. One name per variable, no one-letter names.
- Inside the store: `locking_mode=EXCLUSIVE`, `synchronous=EXTRA`, `temp_store=MEMORY`, `foreign_keys=ON`, `journal_mode=PERSIST`; `journal_mode=DELETE` only as the last step of a clean close.
- File names: `store.json`, `memory.pdmstore`. `store.json` is exactly `{"format": "pdm-store", "version": 1, "store_id": "<uuid4>"}`.
- No key, database key or memory text in an exception, `repr` or log line.
- Nothing here depends on #68, Windows hardware or the network.
- Every step that changes files ends in its own commit: `type: subject`, imperative, under 72 characters, files added by name, no co-author or tool attribution. A failing-test commit is expected; the branch is green at the end of each task. No push and no pull request without the user's explicit permission.
- Before calling the branch done: `.venv/bin/pytest tests/`, `.venv/bin/mypy`, and the ruff commands in `ci.yml`.

Set-up once: `uv pip install --python .venv/bin/python -e ".[dev]"` after Task 1 (`.venv` has no pip).

## Impact on existing users

- **New dependency:** optional. `pip install pdm-memory` installs what it does today. Contributors who install `[dev]` get `sqlcipher3`, which has wheels for Windows, macOS and Linux (glibc 2.28 or newer, and musl); other systems build it from source.
- **Ordinary stores:** no change in files, speed or durability. They stay WAL with `synchronous=NORMAL`. Task 4 pins that with a test.
- **Known gap left alone:** in that mode the last confirmed saves of an ordinary store can be lost in a power cut (not in a program crash). Changing it would add a disk flush to every save for every user, so it needs its own issue and decision.
- **Existing `.db` files are not converted.** A person starts a new portable store; moving memories in is backup and restore (#68).

## Review Focus

1. **The disk fills up inside `save_many`**, which catches the error and carries on: the caller must be told nothing was saved. → Task 5.
2. **The app was killed during a save, then a wrong key is typed**: the wrong key changes nothing, and the right key opens every confirmed memory. → Task 7.
3. **A folder path with spaces, accents or `#`** (`E:\Mémoire #1`): opens normally. → Task 6.
4. **The same folder opened twice in one program:** the second gets `store_in_use`; the first keeps working and keeps its lock. → Task 7.
5. **The key typed in lower case, with spaces, without its label, or with O for 0 and I or L for 1:** accepted. → Task 2.

## Files

| File | Purpose |
|---|---|
| `pdm_memory/io/recovery_secret.py` (new) | Generated secrets with check characters and a label, as #68's design defines them |
| `pdm_memory/io/backup_errors.py` (new) | Only `BackupError` and `RecoverySecretError`; #68 adds the rest |
| `pdm_memory/storage/portable_errors.py` (new) | Errors with stable codes |
| `pdm_memory/storage/drive_policy.py` (new) | Drive facts in, a reason out |
| `pdm_memory/storage/portable_driver.py` (new) | SQLCipher connection, transactions |
| `pdm_memory/storage/portable.py` (new) | The folder: create, open, use, close |
| `pdm_memory/storage/sqlite_driver.py` | One setting (Task 4 only) |
| `pyproject.toml`, `.github/workflows/ci.yml`, `README.md` | Extra, checks, docs |

Task 2's two files are named and shaped exactly as in `docs/superpowers/specs/2026-12-21-portable-backup-design.md`. Whichever branch is built first adds them; the other uses them. If they are already on `origin/main`, Task 2 is only its tests.

---

### Task 1: The extra and the errors

**Files:**
- Modify: `pyproject.toml` (optional dependencies)
- Create: `pdm_memory/storage/portable_errors.py`
- Test: `tests/test_portable_errors.py`

**Interfaces:**
- Produces: `StoreError(RuntimeError)` with class attributes `code: str` and `message: str`; `StoreError(detail: str | None = None)` uses `detail` or `message` as its text. Subclasses:

| class | code | message |
|---|---|---|
| `KeyMistypedError` | `key_mistyped` | That memory key has a typing mistake. Check it and try again. |
| `WrongKeyError` | `wrong_key` | That key does not open this memory. Nothing was changed. |
| `StoreMissingError` | `store_missing` | The memory is not there. Connect its drive and try again. |
| `StoreExistsError` | `store_exists` | This folder is not empty. Choose another place for a new memory. |
| `WrongStoreError` | `wrong_store` | This is a different memory from the one you asked for. |
| `StoreInUseError` | `store_in_use` | This memory is already open in another program. Close it there first. |
| `StoreNewerError` | `store_newer_than_app` | A newer version of PDM Memory made this memory. Update PDM Memory to open it. |
| `StoreOlderCopyError` | `store_older_copy` | This is an older copy of a memory you have used here since. |
| `StoreDamagedError` | `store_damaged` | This memory is damaged. |
| `DriveUnsafeError` | `drive_unsafe` | This drive cannot hold a memory safely. |
| `DiskFullError` | `disk_full` | The drive is full. Nothing was saved. Earlier memories are safe. |
| `NotSavedError` | `not_saved` | Nothing was saved. Earlier memories are safe. |
| `SaveUncertainError` | `save_uncertain` | The drive stopped answering during a save. It may or may not have been saved. |
| `UnknownCollectionError` | `unknown_collection` | There is no such collection in this memory. |

- [ ] **Step 1: Add the extra** and the two `dev` lines to `pyproject.toml`, reinstall, and check `.venv/bin/python -c "import sqlcipher3, cryptography"` exits 0. Commit: `git add pyproject.toml` / `chore: add the portable extra`.
- [ ] **Step 2: Write the failing test.** Commit it (`test: describe the portable store errors`).

```python
def test_every_error_has_its_own_code_and_message():
    kinds = StoreError.__subclasses__()
    assert len(kinds) == 14
    assert len({kind.code for kind in kinds}) == 14
    for kind in kinds:
        assert str(kind()) == kind.message

def test_a_detail_replaces_the_message():
    assert str(DriveUnsafeError("This is a network drive.")) == "This is a network drive."
```

- [ ] **Step 3: Run** `.venv/bin/pytest tests/test_portable_errors.py -q`. Expected: import error.
- [ ] **Step 4: Implement** `portable_errors.py` from the table, re-run, expect 2 passed. Commit: `feat: add portable store errors`.

### Task 2: The key text

**Files:**
- Create: `pdm_memory/io/recovery_secret.py`, `pdm_memory/io/backup_errors.py`
- Test: `tests/test_recovery_secret.py`

**Interfaces:**
- Produces: `new_recovery_secret(*, label: str = "PDM") -> str`; `normalize_recovery_secret(text: str, *, label: str = "PDM") -> str`, which raises `RecoverySecretError` (its message never contains the text). `BackupError(Exception)` has a class attribute `code: str`; `RecoverySecretError(BackupError)` has `code = "secret_malformed"`. A label is 2 to 8 letters A to Z, else `ValueError`.
- Format: `<LABEL>-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX`. 26 random characters from `secrets` in the Crockford alphabet `0123456789ABCDEFGHJKMNPQRSTVWXYZ`, then 2 check characters: the first 10 bits of SHA-256 over the ASCII text `<LABEL>:<the 26 characters>`, 5 bits each, high bits first. So a backup's secret typed as a memory key is caught as a mistake.
- Reading: upper-case, drop spaces and hyphens, drop the label if the text starts with it and 28 characters follow, then `O` to `0`, `I` and `L` to `1`.

- [ ] **Step 1: Write the failing tests.** Commit: `test: describe generated secrets`.

```python
KEY = "PDMKEY-0123-4567-89AB-CDEF-GHJK-MNPQ-RS4S"

def test_a_new_secret_has_the_format_and_reads_back():
    secret = new_recovery_secret(label="PDMKEY")
    assert re.fullmatch(r"PDMKEY(-[0-9A-HJKMNP-TV-Z]{4}){7}", secret)
    assert normalize_recovery_secret(secret, label="PDMKEY") == secret
    assert new_recovery_secret(label="PDMKEY") != secret

@pytest.mark.parametrize("typed", [
    KEY, KEY.lower(), KEY.replace("-", " "), KEY.replace("-", ""),
    KEY.removeprefix("PDMKEY-"), f"  {KEY}\n",
    KEY.replace("0123", "OI23"), KEY.replace("0123", "ol23"),
])
def test_a_secret_is_read_as_people_type_it(typed):
    assert normalize_recovery_secret(typed, label="PDMKEY") == KEY

@pytest.mark.parametrize("typed", [
    "", "PDMKEY", KEY[:-1], KEY + "0", KEY.replace("4567", "4576"),
    KEY.replace("4567", "456U"), KEY.replace("PDMKEY", "PDM"),
])
def test_a_mistyped_secret_is_refused_without_repeating_it(typed):
    with pytest.raises(RecoverySecretError) as caught:
        normalize_recovery_secret(typed, label="PDMKEY")
    assert "4567" not in str(caught.value) and "89AB" not in str(caught.value)
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_recovery_secret.py -q`. Expected: import error.
- [ ] **Step 3: Implement**, re-run, expect all passed. Commit: `feat: add generated secrets with check characters`.

### Task 3: The drive rules

**Files:**
- Create: `pdm_memory/storage/drive_policy.py`
- Test: `tests/test_drive_policy.py`

**Interfaces:**
- Produces: `MIN_FREE_BYTES = 32 * 1024 * 1024`; `check_drive(facts: DriveFacts) -> str | None` (a plain reason, or `None` when allowed); and

```python
@dataclass(frozen=True)
class DriveFacts:
    """What the operating system said. None means it did not answer."""
    kind: str | None = None          # "fixed", "removable", "network", "optical", "ramdisk"
    file_system: str | None = None   # as Windows names it: "NTFS", "exFAT", "FAT32", "ReFS"
    bus: str | None = None           # "usb", "sata", "ata", "nvme", "sd", "mmc", "sas", "scsi", "raid", "virtual"
    cloud_folder: bool | None = None
    lock_works: bool | None = None
    write_works: bool | None = None
    free_bytes: int | None = None
```

- Allowed: kind fixed or removable; the four file systems, compared without case; every listed bus except `virtual`; `cloud_folder is False`; both tests `True`; enough free space. Anything else, and any `None`, is a refusal. Checks run in the order of the fields and the first failure is the reason.
- Reasons, exactly:

| failed field | reason |
|---|---|
| `kind` network | This is a network drive. Use a drive that is plugged into this computer. |
| `kind` other | This kind of drive cannot hold a memory. |
| `file_system` | This drive's format is not supported. Use exFAT or NTFS. |
| `bus` | This is not a real drive. It may belong to a sync program. |
| `cloud_folder` | This folder is copied to the cloud. Choose one that is not. |
| `lock_works` | This drive cannot stop two programs from writing at once. |
| `write_works` | This drive cannot be written to. |
| `free_bytes` | This drive is almost full. Free at least 32 MB. |

- [ ] **Step 1: Write the failing tests.** `GOOD = DriveFacts("removable", "exFAT", "usb", False, True, True, MIN_FREE_BYTES)`. Commit: `test: describe which drives are allowed`.

```python
def test_a_usb_stick_and_an_inside_disk_are_allowed():
    assert check_drive(GOOD) is None
    assert check_drive(replace(GOOD, kind="fixed", file_system="ntfs", bus="nvme")) is None

@pytest.mark.parametrize(("change", "word"), [
    ({"kind": "network"}, "network"), ({"kind": "optical"}, "kind of drive"),
    ({"file_system": "NFS"}, "format"), ({"bus": "virtual"}, "sync program"),
    ({"cloud_folder": True}, "cloud"), ({"lock_works": False}, "two programs"),
    ({"write_works": False}, "written"), ({"free_bytes": MIN_FREE_BYTES - 1}, "32 MB"),
])
def test_an_unsafe_drive_is_refused_with_the_reason(change, word):
    assert word in check_drive(replace(GOOD, **change))

@pytest.mark.parametrize("field", [field.name for field in fields(DriveFacts)])
def test_an_unanswered_question_is_a_refusal(field):
    assert check_drive(replace(GOOD, **{field: None}))
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_drive_policy.py -q`. Expected: import error.
- [ ] **Step 3: Implement**, re-run, expect all passed. Commit: `feat: add the portable drive rules`.

### Task 4: Let a subclass choose the journal mode

This is the only change to a file marked "MODIFICATION PROHIBITED". That notice is a licence term for people outside the company. **If the owner objects, skip this task**; Task 5 then does not call the base `__init__` and instead repeats its set-up calls (schema, migrations, event and field migrations), which must be kept in step by hand.

**Why it is needed:** `SQLiteDriver.__init__` always runs `PRAGMA journal_mode=WAL`. A portable store must never use WAL, because recent saves then sit in a second file that can be left behind. Tried without the change: every open rewrote the file to WAL, and it had to be switched back afterwards; a pull at that moment leaves a store in the wrong mode.

**Files:**
- Modify: `pdm_memory/storage/sqlite_driver.py:128-138`
- Test: `tests/test_sqlite_driver.py`

**Interfaces:**
- Produces: class attribute `SQLiteDriver._JOURNAL_MODE: str = "WAL"`, used by `__init__`.

- [ ] **Step 1: Write the tests.** The first passes today and guards existing users; the second fails. Commit: `test: pin the journal mode of ordinary stores`.

```python
def test_an_ordinary_store_keeps_its_settings(tmp_path):
    driver = SQLiteDriver(str(tmp_path / "plain.db"))
    assert driver._conn().execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert driver._conn().execute("PRAGMA synchronous").fetchone()[0] == 1
    driver.close()

def test_a_subclass_can_choose_its_journal_mode(tmp_path):
    class _PersistDriver(SQLiteDriver):
        _JOURNAL_MODE = "PERSIST"
    driver = _PersistDriver(str(tmp_path / "persist.db"))
    assert driver._conn().execute("PRAGMA journal_mode").fetchone()[0] == "persist"
    assert not (tmp_path / "persist.db-wal").exists()
    driver.close()
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_sqlite_driver.py -q`. Expected: only the second fails, with `'wal' == 'persist'`.
- [ ] **Step 3: Add the attribute** beside `_CHUNK_SIZE` and use it in the one `PRAGMA` line. Change nothing else in the file.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/ -q`. Expected: no new failure against `origin/main`. Commit: `refactor: let a subclass choose the journal mode`.

### Task 5: The encrypted driver

**Files:**
- Create: `pdm_memory/storage/portable_driver.py`
- Test: `tests/test_portable_driver.py` (`pytest.importorskip("sqlcipher3")` at the top)

**Interfaces:**
- Consumes: `_JOURNAL_MODE` (Task 4); the errors (Task 1).
- Produces:

```python
def derive_database_key(memory_key: str, store_id: uuid.UUID) -> bytes: ...
def open_connection(path: str | Path, database_key: bytes, *, mode: str) -> Connection: ...
    # mode: "ro&immutable=1", "rw" or "rwc"; the last part of the file: URI
def translate_error(error: Exception) -> StoreError: ...

class PortableSQLiteDriver(EventfulSQLiteDriver):
    _JOURNAL_MODE = "PERSIST"
    lost: bool   # the drive stopped answering; every later call raises StoreMissingError
    def __init__(self, db_path: str, connection: Connection) -> None: ...
```

- `derive_database_key`: `cryptography`'s HKDF, SHA-256, length 32, salt `store_id.bytes`, info `b"pdm-store/v1/database-key"`, input the normalised key text in ASCII.
- `open_connection`: URI from `Path(path).absolute().as_uri()` (not `resolve()`, which turns a mapped Windows drive into a network path); `timeout=2`, `check_same_thread=False`, SQLCipher's `Row`; the raw key as `PRAGMA key = "x'<hex>'"` first; then the constraint settings, except in `ro` mode. A missing `sqlcipher3` raises `ImportError` with `pip install "pdm-memory[portable]"`.
- The driver keeps its one connection in `_connection` and returns it from `_conn()` for every thread. Callers take turns (Task 7). `close()` closes it; `_conn()` then raises `StoreMissingError`.
- `translate_error` maps `sqlite_errorcode & 0xFF`: 13 to `DiskFullError`; 5 and 6 to `StoreInUseError`; 8 to `DriveUnsafeError`, but the full code 1032 (file moved) to `StoreMissingError`; 10 and 14 to `StoreMissingError`; 11 and 26 to `StoreDamagedError`; anything else to `NotSavedError`. Messages carry no SQL.
- `transaction()` is overridden for the outermost level. Inner levels keep the inherited behaviour:

```python
connection.execute("BEGIN IMMEDIATE")      # an error here also goes through translate_error
yield
# the body raised: roll back; a SQLCipher error becomes translate_error(error), others pass as they are
# connection.in_transaction is False: SQLite cancelled it and the body hid the error -> NotSavedError
connection.commit()
# commit raised, primary code 13, 5, 6 or 19: roll back -> translate_error(error)
# commit raised anything else: lost = True -> SaveUncertainError
# any StoreMissingError sets lost = True
```

- [ ] **Step 1: Write the failing tests for keys and encryption.** Fixtures: `PATH = tmp_path / "memory.pdmstore"`, `DATABASE_KEY = b"\x11" * 32`, and `make_driver()` = `PortableSQLiteDriver(str(PATH), open_connection(PATH, DATABASE_KEY, mode="rwc"))`. Commit: `test: describe the encrypted driver`.

```python
def test_the_database_key_never_changes():
    store_id = uuid.UUID("00000000-0000-4000-8000-000000000001")
    assert derive_database_key("PDMKEY-0123-4567-89AB-CDEF-GHJK-MNPQ-RS4S", store_id).hex() == (
        "707192ef45d27a8fe12ae8cfc059dd5d4a59bcf50b312887a7a66a758449b416")

def test_settings(driver):
    read = lambda name: driver._conn().execute(f"PRAGMA {name}").fetchone()[0]
    assert (read("journal_mode"), read("locking_mode")) == ("persist", "exclusive")
    assert (read("synchronous"), read("foreign_keys"), read("temp_store")) == (3, 1, 2)

def test_nothing_readable_is_on_disk(driver, tmp_path):
    memory = Memory(storage=driver, user="home")
    memory.save("Pump 4 seal is Viton", tags=["pump", "seal", "viton"])
    for path in tmp_path.iterdir():
        assert b"Viton" not in path.read_bytes() and b"SQLite format" not in path.read_bytes()

def test_memory_works_as_on_an_ordinary_store(driver):
    # save, recall, update(text=...), delete, list_drawers, explain, save_many, link support via
    # rests_on: the same calls on Memory(tmp_path / "plain.db") give the same texts, order and counts.

def test_a_second_thread_uses_the_same_connection(driver): ...
    # count() from a thread equals count() here, and close() leaves no open connection.
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_portable_driver.py -q`; expect an import error. **Implement** the key, the connection and the driver without `transaction()`, re-run, expect these to pass. Commit: `feat: add the encrypted sqlite driver`.
- [ ] **Step 3: Write the failing tests for saved, not saved and uncertain.** Fill the disk with `PRAGMA max_page_count` set to the current `page_count`. For a failing drive, replace the driver's connection with a small proxy that raises `sqlcipher3.dbapi2.OperationalError` with `sqlite_errorcode = 778` from `commit()` or `execute()`. Commit: `test: describe what a failed save reports`.

```python
def test_a_full_disk_saves_nothing_and_recovers(driver):
    with pytest.raises(DiskFullError):
        with driver.transaction():
            for number in range(400):
                memory.save(f"fact {number} " * 40, tags=["one", "two", "three"])
    assert memory.count() == before
    # raise max_page_count again: the next save works

def test_a_hidden_disk_full_is_still_reported(driver):
    with pytest.raises(NotSavedError):
        with driver.transaction():
            result = memory.save_many(FOUR_HUNDRED_LONG_ITEMS)   # returns errors, does not raise
    assert result["saved"] == 0 and memory.count() == before

def test_a_failure_during_commit_is_uncertain(driver): ...
    # SaveUncertainError, driver.lost is True, the next call raises StoreMissingError

def test_a_failure_before_commit_is_not_saved(driver): ...
    # StoreMissingError, driver.lost is True

def test_an_error_in_the_block_undoes_the_block(driver): ...
    # save, then raise KeyError: KeyError comes out, count unchanged, the next transaction works
```

- [ ] **Step 4: Run** and see them fail, **implement** `transaction()` and `translate_error`, re-run, expect all passed. Commit: `feat: report whether a save reached the drive`.

### Task 6: Create a store

**Files:**
- Create: `pdm_memory/storage/portable.py`
- Test: `tests/test_portable_store.py` (`importorskip` as above)

**Interfaces:**
- Consumes: Tasks 1, 2, 3 and 5.
- Produces:

```python
KEY_LABEL = "PDMKEY"
STORE_SCHEMA_VERSION = 1

def new_memory_key() -> str: ...
def read_store_id(folder: str | Path) -> uuid.UUID: ...
    # StoreMissingError when store.json is absent; StoreDamagedError when it is not the exact format
def create_store(folder: str | Path, memory_key: str, *, collection: str = "Personal",
                 drive_facts: DriveFacts | None = None) -> uuid.UUID: ...
```

- Tables, made once by `create_store`: `pdm_store_meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)` with rows `store_id`, `schema_version`, `open_count` (`"0"`); `pdm_store_collections (id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL)`.
- `new_memory_key()` is `new_recovery_secret(label=KEY_LABEL)`. A `RecoverySecretError` leaves `create_store` and `open_store` as `KeyMistypedError`.
- The key comes from the caller, so an app can make sure the person wrote it down before anything is created.
- The folder must be absent or empty. Build everything in `.<folder name>.creating-<random>` beside it, close cleanly, write and flush `store.json` last, then remove the empty target folder if there is one (Windows cannot rename over it) and rename. Any failure removes the temporary folder. The result is a whole store or none.
- When `drive_facts` is given, `check_drive` runs first and its reason becomes a `DriveUnsafeError`.

- [ ] **Step 1: Write the failing tests.** Commit: `test: describe creating a portable store`.

```python
@pytest.mark.parametrize("name", ["PDM Memory", "Mémoire #1 100%"])
def test_a_new_store_has_two_files_and_no_names(tmp_path, name):
    store_id = create_store(tmp_path / name, KEY, collection="Family")
    assert sorted(path.name for path in (tmp_path / name).iterdir()) == ["memory.pdmstore", "store.json"]
    assert json.loads((tmp_path / name / "store.json").read_text("utf-8")) == {
        "format": "pdm-store", "version": 1, "store_id": str(store_id)}
    assert read_store_id(tmp_path / name) == store_id
    assert b"Family" not in (tmp_path / name / "memory.pdmstore").read_bytes()

def test_create_never_touches_a_folder_with_something_in_it(tmp_path): ...
    # one foreign file, then an existing store: StoreExistsError, bytes unchanged
def test_a_mistyped_key_creates_nothing(tmp_path): ...      # KeyMistypedError, tmp_path is empty
def test_a_refused_drive_creates_nothing(tmp_path): ...     # DriveFacts(kind="network") -> DriveUnsafeError
def test_a_failure_halfway_leaves_nothing(tmp_path, monkeypatch): ...
    # make os.replace/rename raise OSError: it comes out and tmp_path is empty

def test_the_schema_has_not_changed_without_a_new_version(tmp_path):
    # SHA-256 of the sorted, newline-joined `sql` of sqlite_master in a new store equals
    # SCHEMA_FINGERPRINTS[STORE_SCHEMA_VERSION], a dict in this test file. The failure message says:
    # "The schema changed. Raise STORE_SCHEMA_VERSION and add its fingerprint."
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_portable_store.py -q`; expect an import error. **Implement**, run once to read the fingerprint, put it in the test, re-run, expect all passed. Commit: `feat: create an encrypted portable store`.

### Task 7: Open, lock and use a store

**Files:**
- Modify: `pdm_memory/storage/portable.py`
- Test: `tests/test_portable_store.py`, `tests/test_portable_crash.py` (new)

**Interfaces:**
- Produces:

```python
def open_store(folder: str | Path, memory_key: str, *, expected_store_id: uuid.UUID | None = None,
               last_open_count: int | None = None, accept_older_copy: bool = False,
               drive_facts: DriveFacts | None = None) -> PortableStore: ...

@dataclass(frozen=True)
class StoreCollection:
    id: str
    name: str
    created_at: datetime

class PortableStore:   # context manager; leaving it calls close()
    store_id: uuid.UUID
    open_count: int
    driver: PortableSQLiteDriver          # for backup and restore later
    def collections(self) -> list[StoreCollection]: ...
    def create_collection(self, name: str) -> StoreCollection: ...
    def use(self, collection_id: str) -> AbstractContextManager[Memory]: ...
    def find_save(self, collection_id: str, *, idempotency_key: str, text: str) -> str | None: ...
    def close(self) -> None: ...
```

- **Order in `open_store`:** `store.json` and `expected_store_id` (`WrongStoreError`); `drive_facts`; the database file exists (`StoreMissingError`, nothing created); the key check; connect with `rw`; `BEGIN IMMEDIATE`; inside equals outside `store_id` (`StoreDamagedError`); schema version (`StoreNewerError`); `open_count` lower than `last_open_count` (`StoreOlderCopyError` unless accepted); add 1 to `open_count` and commit, which takes the exclusive lock; then build the driver. Any refusal closes the connection. A SQLCipher error anywhere in `open_store`, `create_store`, `use()` or `close()` leaves as `translate_error` says.
- **Key check:** one read through `ro&immutable=1`. If it fails and `memory.pdmstore-journal` is not empty, the first page may be half-written: copy both files to a `tempfile.TemporaryDirectory()` and try the key on the copy with `rw`. Failure there is `WrongKeyError`. The files on the drive are never opened for writing before the key is known to be right.
- **One program, two opens:** a module-level set of open folder paths, under a lock, gives `StoreInUseError` before any file is touched. On macOS and Linux, opening and closing the file a second time could drop the first one's lock.
- **`use()`** takes a lock, gives `Memory(storage=driver, user=collection_id)` and wraps the block in `driver.transaction()`. Leaving the block without an error is what "saved" means. Not re-entrant: a nested `use()` on the same thread raises `RuntimeError` instead of hanging. `Memory` gets no token, so it has no way to reach the cloud.
- **`find_save`** looks up the idempotency key, then `hash_fact_text(text.strip()[:500])`.
- A blank collection name raises `ValueError`. Two collections may share a name.

- [ ] **Step 1: Write the failing tests for opening.** Commit: `test: describe opening a portable store`.

```python
def test_a_store_opens_from_another_place(tmp_path): ...
    # create, save, close, shutil.move the folder, open with the key: recall finds the text
def test_a_wrong_key_changes_nothing(store_folder): ...
    # another store's key: WrongKeyError; bytes of every file identical
def test_a_missing_store_creates_nothing(tmp_path, monkeypatch): ...
    # set PDM_STORE=cloud, PDM_TOKEN, PDM_CLOUD_URL; make socket.socket raise; open an absent folder
    # and a folder with only store.json: StoreMissingError, no new file, no socket
def test_another_store_in_the_same_place_is_refused(tmp_path): ...    # WrongStoreError
def test_swapped_store_ids_do_not_open(tmp_path): ...  # copy B's store.json over A's: WrongKeyError with A's key
def test_a_newer_store_is_refused(store_folder, monkeypatch): ...     # STORE_SCHEMA_VERSION = 0 -> StoreNewerError
def test_an_older_copy_is_noticed(store_folder): ...
    # last_open_count=5 on a count of 1: StoreOlderCopyError and the count is still 1; accepted: opens
def test_a_second_program_is_refused(store_folder): ...
    # subprocess opens while we hold it: exits with "store_in_use"; our next save works
def test_a_second_open_here_is_refused_and_the_lock_stays(store_folder): ...
    # open twice: StoreInUseError; then the subprocess is still refused
def test_the_key_is_never_shown(store_folder, caplog): ...
    # DEBUG logs, repr(store), vars(store) and every error text above hold neither the key nor its hex
```

- [ ] **Step 2: Run**, see them fail, **implement** `open_store` and `close()` (connection only for now), re-run, expect all passed. Commit: `feat: open a portable store with one writer`.
- [ ] **Step 3: Write the failing tests for collections and `use()`.** Commit: `test: describe using a portable store`.

```python
def test_collections_do_not_see_each_other(store): ...
    # save the same text in both: two memories; recall, count and list_drawers in one never show the other
def test_a_block_is_saved_together_or_not_at_all(store): ...
def test_blocks_from_many_threads_take_turns(store): ...   # 8 threads, 25 saves each: 200 memories, no error
def test_a_nested_block_is_refused(store): ...             # RuntimeError
def test_find_save_by_key_and_by_text(store): ...
    # a saved key; a repeated text saved under a second key; a save that was undone -> None
def test_an_unknown_collection_is_refused(store): ...
```

- [ ] **Step 4: Run**, see them fail, **implement**, re-run, expect all passed. Commit: `feat: add collections and all-or-nothing saves`.
- [ ] **Step 5: Write the crash tests** in `tests/test_portable_crash.py`. They should pass at once; a failure is a bug to fix before going on. Commit: `test: prove confirmed saves survive a kill`.

```python
@pytest.mark.parametrize("attempt", range(10))
def test_a_kill_keeps_every_confirmed_save(store_folder, attempt): ...
    # A child saves "fact N" one block at a time and prints N after each block. Kill it (Popen.kill)
    # after a random 20-400 ms once the first line arrived. Reopen: every printed N is there,
    # and at most one more; PRAGMA cipher_integrity_check returns no rows.

def test_a_wrong_key_after_a_kill_changes_nothing(store_folder): ...
    # The child opens the raw connection, sets cache_size=5, starts a transaction that creates a table
    # and rewrites 2,000 rows, prints, and is killed. The journal is not empty.
    # Wrong key: WrongKeyError and both files' bytes identical. Right key: old rows, no new table.
    # Run a second time with 400 bytes of memory.pdmstore overwritten from offset 200 (a half-written
    # first page): the same two results.
```

### Task 8: Close cleanly and update safely

**Files:**
- Modify: `pdm_memory/storage/portable.py`
- Test: `tests/test_portable_store.py`

**Interfaces:**
- `close()`: waits for the current `use()`; runs `cipher_integrity_check` and `quick_check`; switches to `journal_mode=DELETE`; closes; forgets the folder path. A failed check, whether it returns rows or raises, skips the journal switch (SQLite refuses to write after it has seen damage), closes, and then raises `StoreDamagedError`. On a lost drive it skips the checks and only closes. A second `close()` does nothing. Later calls raise `StoreMissingError`.
- Schema update in `open_store`, when the stored version is lower than `STORE_SCHEMA_VERSION`: before building the driver, switch the journal to `DELETE`, close, copy the file to `memory.before-<old version>.pdmstore` through a temporary name, reopen, and check `open_count` is unchanged (`StoreInUseError` if not). Then build the driver, which updates the tables, and store the new version. An existing copy for that version is kept. No room for the copy: `DiskFullError`, and the store is as it was.

- [ ] **Step 1: Write the failing tests.** Commit: `test: describe closing and updating a store`.

```python
def test_a_closed_store_is_one_file_and_free(store_folder): ...
    # after saves from two threads and close(): only store.json and memory.pdmstore;
    # another process can open it; close() again is fine; use() raises StoreMissingError
def test_damage_is_reported_and_the_store_still_closes(store_folder): ...
    # save 200 long memories, close, overwrite 1,000 bytes starting 4,000 from the end, open:
    # StoreDamagedError from close(), and the file can be renamed afterwards
def test_a_lost_drive_still_closes(store): ...              # driver.lost = True: no error
def test_an_update_keeps_a_copy_first(store_folder, monkeypatch): ...
    # STORE_SCHEMA_VERSION = 2: memory.before-1.pdmstore opens with the same key at version 1; the store is at 2
def test_no_room_for_the_copy_means_no_update(store_folder, monkeypatch): ...
    # shutil.copyfile raises OSError(ENOSPC): DiskFullError, bytes unchanged, no leftover file
```

- [ ] **Step 2: Run**, see them fail, **implement**, re-run `.venv/bin/pytest tests/test_portable_store.py tests/test_portable_crash.py -q`, expect all passed. Commit: `feat: close a portable store in one piece`.

### Task 9: CI on Windows, and the README

**Files:**
- Modify: `.github/workflows/ci.yml`, `README.md` (a section after "Use it as a connector")

- [ ] **Step 1: Add a job** `portable-windows` on `windows-latest`, Python 3.12, with the same `if` as `test`: `pip install -e ".[dev]"`, then `pytest tests/test_recovery_secret.py tests/test_drive_policy.py tests/test_portable_errors.py tests/test_portable_driver.py tests/test_portable_store.py tests/test_portable_crash.py tests/test_sqlite_driver.py -q` (`shell: bash`). If `test_sqlite_driver.py` has tests that already fail on Windows without this branch, leave that file out of the job and say so. Add it to `publish.needs`. Add the six new modules and their tests to both ruff commands in the `test` job. Run those ruff commands locally and expect no output. Commit: `chore: test the portable store on windows`.
- [ ] **Step 2: Check the base install.** In a fresh environment with only `pip install -e .`: `python -c "import pdm_memory, pdm_memory.storage, pdm_memory.storage.drive_policy"` exits 0, and `open_connection` raises `ImportError` naming `pdm-memory[portable]`. Add this as the last step of the `openclaw-plugin` job, which already installs without extras. Commit: `chore: check the install without extras`.
- [ ] **Step 3: Write the README section** "Encrypted portable store": the install line; an example with `new_memory_key`, `create_store`, `open_store`, `use`; that losing the key loses the memory; that leaving the `use` block means saved; to copy the folder only when closed; and that SQLCipher is used under its BSD-style licence, whose notice must be shown by any app that ships it. Run the example as written. Commit: `docs: describe the encrypted portable store`.
- [ ] **Step 4: Run the full checks** from Global Constraints. Then stop. Pushing, and opening a pull request (which is what starts CI), need the user's permission.

---

## What still needs a real Windows computer

The Windows CI job covers file locking, paths, killing the program, and moving the folder. It cannot show the following, and part 1 must not claim them:

- Pulling out a real USB stick during saves, on exFAT, FAT32 and NTFS and several brands. This is what confirms `PERSIST` with `EXTRA`; WAL with `synchronous=FULL` is the fallback if it fails.
- A real full stick, and a real read-only one.
- Two clean computers in turn, with a changed drive letter.
- What Windows reports for sync programs' drive letters and unusual USB adapters. Part 1 only decides what to do with the answers.

None of these blocks part 1. All of them block a release.

## Later parts

Each gets its own short design and plan.

| Part | Needs first |
|---|---|
| Packaging test (one day, thrown away): an unsigned PyInstaller bundle with a stub connector, added to LM Studio on a clean Windows PC. Also shows whether LM Studio wants a login. | A Windows PC. Can run beside part 1. |
| 2. Background service, connector relay, approvals | Part 1; the packaging test's result |
| 3. Windows drives, missing drive, eject, the window | Part 2; a Windows PC and USB sticks |
| 4. Installer and signing | Part 3; the Artifact Signing identity check, which can take weeks, so start it early; the check on encryption export rules |
| 5. Backup and restore screens, including a new `PortableStore.backup(...)`: it takes the `use()` lock without starting a transaction, because #68 refuses a backup inside one. It only adds a method, so part 1's API stays as it is. | Part 3; #68 built |
| First public release | All five parts, #68, and the checks above |
