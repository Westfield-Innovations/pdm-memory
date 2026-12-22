# Portable Backup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One encrypted `.pdmbackup` file that a local store or a server can write, check and restore completely.

**Architecture:** Four small layers with no store in them (secret, age file, gzip lines, record checks) are joined in `pdm_memory/io/backup.py`. Two modules sit on top: `store_backup.py` reads a local store in one snapshot and decides what may leave; `restore.py` loads a file into a temporary store and moves it into place. Drivers gain two read methods; all selection logic stays outside them.

**Tech Stack:** Python 3.10+, `cryptography>=42` (new extra `backup`), standard-library `zlib`, `sqlite3`, `json`, `hashlib`; pytest; `pyrage` in tests only.

**Spec:** `docs/superpowers/specs/2026-12-21-portable-backup-design.md`. Read it first. Its tables of record keys, errors and limits, and its section "Contract for consumers", are binding; this plan does not repeat them.

## Global Constraints

- Branch `feat/add-portable-backup`, cut from `origin/main`. No push and no pull request.
- One commit for each step that changes files. Add files by name, never `git add -A` or `git add .`. Subject `type: imperative subject`, under 72 characters. No co-author, tool or assistant lines, and no people's names, in commits or files. This overrides any default commit trailer. Commits that add failing tests before their code are expected.
- Every signature in "Contract for consumers" is exact: two other plans are written against it. If one cannot be met, stop and report; do not adjust it.
- Python 3.10 must work. Parse times with `_parse_iso` from `pdm_memory/storage/event_hash.py`, not `datetime.fromisoformat`, which refuses `Z` on 3.10.
- `cryptography` is imported inside the functions that need it. Without it, `import pdm_memory.io.backup`, `.store_backup` and `.restore` work, and reading or writing raises `ImportError` with `pip install "pdm-memory[backup]"`.
- No log line, exception text or `repr` holds a recovery secret, key or memory text.
- Memory use does not grow with the number of records: no list, set or dict holds one entry per record.
- New source files start with the three-line copyright header used in `pdm_memory/io/json_transfer.py`. Names follow Python rules: `snake_case`, `PascalCase`, no one-letter names.
- Run commands from the repository root with `.venv/bin/`.

## Review Focus

Not named by an acceptance item, and most likely to hurt someone. Each has a test in the task shown.

1. **A leftover `-wal` or `-journal` beside the destination** from a deleted database: SQLite applies it and the restored memories are replaced by old ones (reproduced while planning). Expected: refused, nothing written. → Task 9.
2. **A tag or metadata value holding half of an emoji** (`"\ud800"`), which stored JSON allows and UTF-8 does not. Expected: the backup works and the value returns unchanged. → Task 7.
3. **A memory forgotten after a correction**: its older text must not reappear as "earlier revision" in the next backup. → Task 7.
4. **A source that returns fewer bytes than asked** (a network upload stream). Expected: reads the same as a file, not "damaged". → Task 2.
5. **The same coverage gap reported twice**: the local table allows equal rows, the file does not. Expected: the backup works and writes it once. → Task 7.

## Files

| File | Responsibility |
|---|---|
| `pdm_memory/io/backup_errors.py` | the error classes |
| `pdm_memory/io/recovery_secret.py` | make and read secrets |
| `pdm_memory/io/_age.py` | age v1 file, scrypt recipient, streaming |
| `pdm_memory/io/_backup_lines.py` | gzip, JSON Lines, `BackupLimits` |
| `pdm_memory/io/_backup_check.py` | record keys, order, duplicates, references, history |
| `pdm_memory/io/backup.py` | public format API; re-exports the rest |
| `pdm_memory/io/_new_file.py` | temporary name, flush, exclusive move into place |
| `pdm_memory/io/store_backup.py` | what may leave a local store |
| `pdm_memory/io/restore.py` | temporary store, preview, commit, label |
| `pdm_memory/storage/{base,sqlite_driver,postgres_driver}.py` | `read_snapshot`, `earlier_revision` |

**Shared with `docs/superpowers/plans/2026-12-22-encrypted-portable-store.md`:** `pdm_memory/io/recovery_secret.py`, `pdm_memory/io/backup_errors.py` and `tests/test_recovery_secret.py`. Whichever branch is built first adds them; the other uses them. That plan adds only `BackupError` and `RecoverySecretError`; this one adds the rest. Task 1 says what to do in each case.

---

### Task 0: Branch

- [ ] **Step 1: Create the worktree and branch**

```bash
git fetch origin
git worktree add ../pdm-memory-backup -b feat/add-portable-backup origin/main
cd ../pdm-memory-backup
uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/pytest tests/ -q
ls pdm_memory/io/recovery_secret.py pdm_memory/io/backup_errors.py   # note whether they exist
```

Expected: the suite passes (live Postgres tests are skipped without `PDM_TEST_POSTGRES_URL`).

- [ ] **Step 2: Copy the design and this plan from the main checkout, which holds them uncommitted, and commit**

```bash
cp ../pdm-memory/docs/superpowers/specs/2026-12-21-portable-backup-design.md docs/superpowers/specs/
cp ../pdm-memory/docs/superpowers/plans/2026-12-22-portable-backup.md docs/superpowers/plans/
git add docs/superpowers/specs/2026-12-21-portable-backup-design.md docs/superpowers/plans/2026-12-22-portable-backup.md
git commit -m "docs: add the portable backup design and plan"
```

---

### Task 1: Errors and recovery secret

**Files:**
- Create, or extend if the other branch has added them: `pdm_memory/io/backup_errors.py`, `pdm_memory/io/recovery_secret.py`
- Modify: `pyproject.toml` (extras)
- Test: `tests/test_recovery_secret.py` (create or extend), `tests/test_backup_errors.py` (create)

**Interfaces:**
- Produces, shared: `new_recovery_secret(*, label: str = "PDM") -> str`; `normalize_recovery_secret(text: str, *, label: str = "PDM") -> str`, raising `RecoverySecretError`. A label is 2 to 8 letters A to Z, else `ValueError`. `BackupError(Exception)` has class attribute `code: str`; `RecoverySecretError(BackupError)` has `code = "secret_malformed"`.
- Produces, this branch only: every other class in the spec's error table, each a `BackupError` with its `code`. `WrongSecretError()` takes no argument and carries the fixed message. `AlreadyRestoredError(existing)` stores `.existing` and builds its message from `existing.destination`. The others take a message.

**If the two shared modules are already on `origin/main`:** do not rewrite `recovery_secret.py` and do not remove its tests. Add the tests below that are missing; they must pass unchanged. In Step 4, only `backup_errors.py` and `pyproject.toml` change. If a shared test fails, stop and report: the key format would differ between the two features.

- [ ] **Step 1: Write the failing tests.** In `tests/test_recovery_secret.py`:

```python
KNOWN = "PDM-0123-4567-89AB-CDEF-GHJK-MNPQ-RSSA"
KNOWN_STORE_KEY = "PDMKEY-0123-4567-89AB-CDEF-GHJK-MNPQ-RS4S"

def test_a_backup_secret_has_the_documented_shape_and_reads_back():
    secret = new_recovery_secret()
    assert re.fullmatch(r"PDM(-[0-9A-HJKMNP-TV-Z]{4}){7}", secret)
    assert normalize_recovery_secret(secret) == secret
    assert len({new_recovery_secret() for _ in range(100)}) == 100

@pytest.mark.parametrize("typed", [
    KNOWN, KNOWN.lower(), KNOWN.replace("-", " "), KNOWN.replace("-", ""),
    KNOWN[4:], f"  {KNOWN}\n", KNOWN.replace("0123", "OI23"), KNOWN.replace("0123", "ol23"),
])
def test_tolerant_input_gives_the_canonical_backup_secret(typed):
    assert normalize_recovery_secret(typed) == KNOWN

@pytest.mark.parametrize("typed", [
    "", "correct horse battery staple", KNOWN[:-1], KNOWN + "0",
    KNOWN[:-1] + "B", KNOWN.replace("0123", "1023"), KNOWN_STORE_KEY, KNOWN_STORE_KEY[7:],
])
def test_a_mistyped_or_foreign_backup_secret_is_refused_without_repeating_it(typed):
    with pytest.raises(RecoverySecretError) as caught:
        normalize_recovery_secret(typed)
    assert caught.value.code == "secret_malformed"
    assert not typed or typed not in str(caught.value)

def test_a_label_names_another_kind_of_secret():
    assert normalize_recovery_secret(KNOWN_STORE_KEY.lower(), label="PDMKEY") == KNOWN_STORE_KEY
    with pytest.raises(RecoverySecretError):
        normalize_recovery_secret(KNOWN[4:], label="PDMKEY")   # right shape, wrong kind

@pytest.mark.parametrize("label", ["", "K", "TOOLONGXX", "K1", "key"])
def test_a_bad_label_is_a_programming_error(label):
    with pytest.raises(ValueError):
        new_recovery_secret(label=label)
```

  In `tests/test_backup_errors.py`:

```python
def test_every_error_has_the_documented_code():
    assert {kind.__name__: kind.code for kind in BackupError.__subclasses__()} == {...}   # the spec's ten rows

def test_the_two_fixed_messages():
    assert str(WrongSecretError()) == (
        "This recovery secret does not open this file, or the start of the file is damaged.")
    copy = SimpleNamespace(destination=Path("/drive/pdm-restored-1.db"))
    assert str(AlreadyRestoredError(copy)) == (
        "This backup is already restored at /drive/pdm-restored-1.db. Nothing was written. "
        "To restore it again, first move or delete that copy.")
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_recovery_secret.py tests/test_backup_errors.py -q`. Expected: import errors (only the second file if the shared modules exist).
- [ ] **Step 3: Commit** both test files / `git commit -m "test: pin the recovery secret and backup errors"`
- [ ] **Step 4: Implement.** Alphabet `0123456789ABCDEFGHJKMNPQRSTVWXYZ`. Body: 26 characters from `secrets.choice`. Check characters: the first two bytes of `sha256(f"{label}:{body}")`, big-endian, shifted right by 6, as two base32 characters, high one first. Reading: uppercase, drop spaces and hyphens, drop the label if the text starts with it and exactly 28 characters follow, then map `O` to `0` and `I`, `L` to `1`. In `pyproject.toml` add the extra `backup = ["cryptography>=42"]`, and to `dev` `"cryptography>=42"` (unless the other branch added it) and `"pyrage>=1.4"` with the comment `# reads and writes backup files independently, in tests`.
- [ ] **Step 5: Run the same command.** Expected: PASS. Then `uv pip install --python .venv/bin/python -e ".[dev]"`.
- [ ] **Step 6: Commit** the changed files by name / `git commit -m "feat: add recovery secrets and backup errors"`

---

### Task 2: The age file

**Files:**
- Create: `pdm_memory/io/_age.py`, `tests/fixtures/age/` (77 files), `.gitattributes`
- Test: `tests/test_age.py`

**Interfaces:**
- Consumes: errors from Task 1.
- Produces:

```python
WORK_FACTOR = 15
CHUNK_SIZE = 65536

class AgeWriter:
    def __init__(self, out: BinaryIO, passphrase: str, *, work_factor: int = WORK_FACTOR) -> None
    def write(self, data: bytes) -> None
    def finish(self) -> None            # writes the final chunk; required

class AgeReader:
    def __init__(self, source: BinaryIO, passphrase: str, *, max_work_factor: int = 18) -> None
    def read_chunk(self) -> bytes       # b"" only after the final chunk was authenticated

# used by the reader, and by the vector tests directly
def parse_header(source: BinaryIO) -> AgeHeader      # .stanzas, .signed_bytes, .mac
def check_mac(header: AgeHeader, file_key: bytes) -> None
def read_payload(source: BinaryIO, file_key: bytes) -> Iterator[bytes]
```

- [ ] **Step 1: Add the public test vectors** from [C2SP/CCTV](https://github.com/C2SP/CCTV) at a fixed commit (license 0BSD, CC0 or Unlicense).

```bash
mkdir -p tests/fixtures/age
BASE=C2SP/CCTV/contents/age/testdata; REF=b88c4b206254ac543df240097e0f1fcc6a664821
for name in $(gh api "repos/$BASE?ref=$REF" --jq '.[].name' | grep -E '^(scrypt|stream|hmac|stanza|header|version)'); do
  curl -sf "https://raw.githubusercontent.com/C2SP/CCTV/$REF/age/testdata/$name" -o "tests/fixtures/age/$name"
done
ls tests/fixtures/age | wc -l        # 77
echo 'tests/fixtures/age/* -text' > .gitattributes
git add .gitattributes tests/fixtures/age
git commit -m "test: add the public age test vectors"
```

- [ ] **Step 2: Write the failing tests.** A vector is `key: value` lines, an empty line, then the file, which is zlib-compressed when `compressed: zlib` is set. Three tests are parametrized over the files whose names start as shown:
  - `test_scrypt_vectors` (`scrypt`): open with `AgeReader` and the vector's `passphrase`. `expect: success` gives bytes whose SHA-256 is `payload`. `no match` raises `WrongSecretError` or `NotABackupError`. Any other `expect` raises a `BackupError`.
  - `test_header_vectors` (`hmac`, `stanza`, `header`, `version`): `header failure` raises `BackupError` from `parse_header`; otherwise parsing succeeds, and `check_mac` with the vector's `file key` (hex) raises `DamagedBackupError` exactly when `expect` is `HMAC failure`.
  - `test_stream_vectors` (`stream`): after `parse_header`, consume `read_payload` with the vector's `file key`, collecting chunks until it ends or raises. The SHA-256 of what came out equals `payload` in every case; `payload failure` raises `DamagedBackupError`, `success` does not.

  And, with helpers `_seal(plain, passphrase)` and `_open(sealed, passphrase, **options)`:

```python
SIZES = [0, 1, CHUNK_SIZE - 1, CHUNK_SIZE, CHUNK_SIZE + 1, 3 * CHUNK_SIZE]

@pytest.mark.parametrize("size", SIZES)
def test_what_is_written_reads_back(size):
    plain = os.urandom(size)
    assert _open(_seal(plain, "secret"), "secret") == plain

@pytest.mark.parametrize("size", SIZES)
def test_a_separate_implementation_reads_our_files_and_we_read_its(size):
    pyrage = pytest.importorskip("pyrage")
    plain = os.urandom(size)
    assert pyrage.passphrase.decrypt(_seal(plain, "secret"), "secret") == plain
    assert _open(pyrage.passphrase.encrypt(plain, "secret"), "secret", max_work_factor=22) == plain

def test_a_source_may_return_fewer_bytes_than_asked():
    # Trickle.read(n) returns at most 7 bytes
    plain = os.urandom(CHUNK_SIZE + 100)
    assert _open_from(Trickle(_seal(plain, "secret"), at_most=7), "secret") == plain

@pytest.mark.parametrize("change", [cut_at(n) for n in CUTS] + [flip_byte(n) for n in FLIPS]
                         + [add_bytes(b"x"), swap_first_two_chunks])
def test_any_change_is_refused(change):
    with pytest.raises((DamagedBackupError, WrongSecretError, NotABackupError)):
        _open(change(_seal(os.urandom(3 * CHUNK_SIZE), "secret")), "secret")

def test_the_right_error_for_each_cause():
    sealed = _seal(b"x", "secret")
    with pytest.raises(WrongSecretError): _open(sealed, "other")
    with pytest.raises(NotABackupError): _open(b"PK\x03\x04", "secret")
    with pytest.raises(NotABackupError): _open(b"", "secret")
    with pytest.raises(BackupLimitError): _open(sealed, "secret", max_work_factor=14)
    assert b" 15\n" in sealed[:120]
```

  `CUTS`: inside each header line, after the nonce, at each chunk boundary and in the middle of each chunk. `FLIPS`: one byte in the salt, the wrapped key, the MAC, the nonce, and the first, middle and last chunk.

- [ ] **Step 3: Run** `.venv/bin/pytest tests/test_age.py -q`. Expected: import error.
- [ ] **Step 4: Commit** `git add tests/test_age.py` / `git commit -m "test: pin the age file format"`
- [ ] **Step 5: Implement `_age.py`** from the [age specification](https://c2sp.org/age), sections Header, Payload and scrypt. Decisions it leaves open:
  - Primitives from `cryptography`: `Scrypt`, `HKDF`, `ChaCha20Poly1305`. HMAC and constant-time comparison from the standard library. One helper does the import and raises the `ImportError`.
  - A header longer than 16 KiB is `NotABackupError`. So are a wrong first line and any set of stanzas other than exactly one `scrypt`. A malformed `scrypt` stanza or MAC line is `DamagedBackupError`.
  - Refuse a work factor above the limit before deriving anything.
  - Writer and reader each hold one chunk back, so the last chunk can be marked, and an empty last chunk is refused unless the payload is empty.
  - Read only with `source.read(n)`, repeated until `n` bytes or the end, and `read(1)` in the header, so nothing past it is consumed.
- [ ] **Step 6: Run the same command.** Expected: PASS, with the `pyrage` tests not skipped.
- [ ] **Step 7: Commit** `git add pdm_memory/io/_age.py` / `git commit -m "feat: read and write age files as a stream"`

---

### Task 3: Compressed lines with limits

**Files:**
- Create: `pdm_memory/io/_backup_lines.py`
- Test: `tests/test_backup_lines.py`

**Interfaces:**
- Consumes: errors from Task 1.
- Produces: `BackupLimits` as in the contract, and

```python
EXPANSION_FLOOR = 64 * 1024 * 1024
MAX_LINE_BYTES = 16 * 1024 * 1024

class LineWriter:
    def __init__(self, write: Callable[[bytes], None]) -> None
    def write(self, line: dict[str, Any]) -> None
    def finish(self) -> None

def read_lines(read_chunk: Callable[[], bytes], limits: BackupLimits) -> Iterator[dict[str, Any]]
```

- [ ] **Step 1: Write the failing tests.** `_pack(lines)` runs `LineWriter`. `_chunks(data)` returns a function that hands out 64 KiB pieces and then `b""`.

```python
def test_lines_round_trip_and_unpack_with_gunzip():
    lines = [{"type": "a", "text": "мир 🙂 \u2028"}, {"type": "b", "half": "\ud800"}, {"n": 0.1 + 0.2}]
    packed = _pack(lines)
    assert list(read_lines(_chunks(packed), BackupLimits())) == lines
    assert gzip.decompress(packed).count(b"\n") == 3
    assert packed[4:8] == b"\0\0\0\0" and packed[3] == 0      # no time or name inside

@pytest.mark.parametrize("change", [
    lambda packed: packed[:-5], lambda packed: packed + b"x",
    lambda packed: packed + gzip.compress(b"{}\n"),
    lambda packed: packed[:-8] + bytes([packed[-8] ^ 1]) + packed[-7:],      # the checksum
])
def test_a_broken_gzip_stream_is_damaged(change):
    with pytest.raises(DamagedBackupError):
        list(read_lines(_chunks(change(_pack([{"a": 1}]))), BackupLimits()))

def test_something_that_is_not_gzip_is_not_a_backup():
    with pytest.raises(NotABackupError):
        list(read_lines(_chunks(b"hello"), BackupLimits()))

@pytest.mark.parametrize("raw", [b"[1]\n", b"{\n", b'{"a":NaN}\n', b'{"a":1}', b'\n', b'\xff\n',
                                 b"[" * 100_000 + b"\n"])
def test_an_unreadable_line_is_invalid(raw):
    with pytest.raises(InvalidBackupError):
        list(read_lines(_chunks(gzip.compress(raw)), BackupLimits()))

def test_an_endless_line_is_stopped_in_little_memory():
    bomb = gzip.compress(b'{"a":"' + b"0" * 200_000_000)      # about 200 KB packed
    tracemalloc.start()
    with pytest.raises(BackupLimitError):
        list(read_lines(_chunks(bomb), BackupLimits(max_line_bytes=1_000_000)))
    assert tracemalloc.get_traced_memory()[1] < 8_000_000     # stop tracing in a finally

def test_expansion_is_limited_after_the_floor(monkeypatch):
    monkeypatch.setattr(_backup_lines, "EXPANSION_FLOOR", 1_000_000)
    many = gzip.compress(b'{"a":0}\n' * 1_000_000)
    with pytest.raises(BackupLimitError):
        for _ in read_lines(_chunks(many), BackupLimits()): pass
    assert sum(1 for _ in read_lines(_chunks(many), BackupLimits(max_expansion=2000))) == 1_000_000

def test_total_size_is_limited():
    with pytest.raises(BackupLimitError):
        list(read_lines(_chunks(_pack([{"a": "x" * 5000}])), BackupLimits(max_plain_bytes=4000)))

def test_a_line_too_long_to_read_back_is_not_written(monkeypatch):
    monkeypatch.setattr(_backup_lines, "MAX_LINE_BYTES", 100)
    with pytest.raises(InvalidBackupError): _pack([{"a": "x" * 200}])
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_backup_lines.py -q`. Expected: import error.
- [ ] **Step 3: Commit** the test file / `git commit -m "test: pin compressed lines and their limits"`
- [ ] **Step 4: Implement.** Write with `zlib.compressobj(6, zlib.DEFLATED, 31)` and `json.dumps(..., ensure_ascii=True, separators=(",", ":"), allow_nan=False)`. Read with `zlib.decompressobj(31)`, calling `decompress(data, 65536)` until `unconsumed_tail` is empty, and check every limit after each piece. Keep the unfinished line in one `bytearray` and search only the new part for `\n`. A `zlib.error` before the first byte comes out is `NotABackupError`, later `DamagedBackupError`. Refuse NaN and infinity through `parse_constant`. Turn `RecursionError` and any `ValueError` from `json.loads` into `InvalidBackupError`.
- [ ] **Step 5: Run the same command.** Expected: PASS.
- [ ] **Step 6: Commit** `git add pdm_memory/io/_backup_lines.py` / `git commit -m "feat: add compressed backup lines with read limits"`

---

### Task 4: Record checks

**Files:**
- Create: `pdm_memory/io/_backup_check.py`
- Test: `tests/test_backup_check.py`

**Interfaces:**
- Consumes: errors from Task 1.
- Produces: `RECORD_TYPES`, and

```python
class RecordChecker:
    def __init__(self, collection_ids: Sequence[str]) -> None
    def add(self, record_type: str, collection: str, data: dict[str, Any]) -> dict[str, Any]
        # checks one record; returns it with every default filled in
    def finish(self) -> dict[str, dict[str, int]]   # checks references and history; returns counts
    def close(self) -> None

def id_digest(record_type: str, row_id: str) -> bytes   # blake2b, 16 bytes
```

- [ ] **Step 1: Write the failing tests.** Builders return the smallest valid `(type, collection, data)`: `memory(memory_id, collection="c", **changes)`, `old(memory_id, next_id, **changes)` for a superseded one, `drawer(domain, collection="c")`, and one for each other type. `check(*records)` runs `add` for each and then `finish`.

```python
def test_defaults_are_filled_from_the_table():
    full = RecordChecker(["c"]).add(*memory("m"))
    assert (full["revision"], full["t_persistence"], full["decay_rate"], full["metadata"],
            full["validation_status"], full["due"]) == (1, 30.0, 0.9, {}, "UNVALIDATED", None)

def test_counts_split_memories_and_leave_out_zeros():
    assert check(drawer("general"), old("a", "b"), memory("b", revision=2, supersedes="a")) == {
        "c": {"drawer": 1, "memory_superseded": 1, "memory_current": 1}}

def test_the_same_drawer_in_two_collections_is_two_rows():
    assert check(drawer("general", "c"), drawer("general", "d")) == {"c": {"drawer": 1}, "d": {"drawer": 1}}

@pytest.mark.parametrize("records", [
    [drawer("general"), drawer("general")],            # one collection
    [memory("a", "c"), memory("a", "d")],              # ids are unique in the whole file
    [link("a", "a"), memory("a")],                     # out of order
])
def test_duplicates_and_wrong_order_are_invalid(records):
    with pytest.raises(InvalidBackupError): check(*records)

def test_a_memory_may_name_a_drawer_that_has_no_row():
    assert check(memory("a", drawer_domain="unlisted")) == {"c": {"memory_current": 1}}

@pytest.mark.parametrize("record", [("location", "c", {}), memory("a", surprise=1)])
def test_an_unknown_type_or_key_is_unsupported(record):
    with pytest.raises(UnsupportedBackupError): check(record)
```

  `test_a_bad_memory_is_invalid`, parametrized, each `InvalidBackupError` and never quoting the value: a missing bold key; `id=""`; `status="gone"`; `p_magnitude="50"`; `p_magnitude=True`; `revision=0`; `created_at="yesterday"`; `created_at` without an offset; `compressed_fact=None` without `text_sha256`; both set; `status="superseded"` without `superseded_by`; `status="current"` with it; each of the five reserved metadata keys.

  `test_broken_references_and_history_are_invalid`, parametrized over record lists, each `InvalidBackupError` from `finish`: a link to a missing memory; a link into another collection; a memory with a missing event; `superseded_by` a missing memory; `supersedes` a memory that does not point back; two earlier revisions pointing to one; a two-memory loop; a later revision with an equal number; a mention with a missing entity; an entity merged into a missing one. A mention with `signature_id=""` and a null `entity_id` is valid.

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_backup_check.py -q`. Expected: import error.
- [ ] **Step 3: Commit** the test file / `git commit -m "test: pin which backup records are valid"`
- [ ] **Step 4: Implement.** One dict per type maps each key to a kind (`text`, `number`, `integer`, `time`, `list`, `object`, or a set of allowed values), whether null is allowed, and its default or "required", transcribed from the spec's two tables. Bool is not a number. Error messages name the type and key only.

  Digests go into `sqlite3.connect("")` with two tables: `rows(type, digest PRIMARY KEY, collection, revision)` and `refs(from_digest, type, to_digest, collection, kind)`, inserted in batches of 1,000. `finish` runs joins that each return at most one offending row: references without a row in the same collection; a `superseded_by` whose target revision is not higher; two sources for one target; a `supersedes` whose target has no matching `superseded_by`. Rising revisions rule out loops, so no recursion is needed. Drawers, links and gaps have no `id`; digest the parts the spec names as their identity.
- [ ] **Step 5: Run the same command.** Expected: PASS.
- [ ] **Step 6: Commit** `git add pdm_memory/io/_backup_check.py` / `git commit -m "feat: check backup records, references and history"`

---

### Task 5: The format API

**Files:**
- Create: `pdm_memory/io/backup.py`
- Test: `tests/test_backup.py`

**Interfaces:**
- Consumes: Tasks 1 to 4.
- Produces: everything the contract lists under `pdm_memory.io.backup`.

- [ ] **Step 1: Write the failing tests.** `RECORDS` is a drawer and memories `a` (superseded) and `b`. `COMMON` holds the other required arguments. `sealed(records)` returns bytes from `write_backup`. `raw_file(lines)` joins `LineWriter` and `AgeWriter` directly, to make authentic files that `write_backup` would refuse.

```python
def test_a_file_reads_back_with_its_manifest():
    out = io.BytesIO()
    written = write_backup(out, SECRET, collections=[BackupCollection("c", "Personal")],
                           records=iter(RECORDS), scope="selection", producer="test/1",
                           exported_at=NOW, backup_id=BACKUP_ID, omitted={"location": 2})
    with open_backup(io.BytesIO(out.getvalue()), SECRET) as reader:
        assert reader.header == written.header
        with pytest.raises(RuntimeError): reader.manifest
        records = list(reader)
        assert reader.manifest == written
    assert [(r.data["id"], r.original_id) for r in records if r.type == "memory"] == [("a", "a"), ("b", "b")]
    assert verify_backup(io.BytesIO(out.getvalue()), SECRET) == written
    assert written.omitted == {"location": 2}

def test_omitted_is_read_after_the_records():
    omitted = {}
    def records():
        yield from RECORDS
        omitted["outside_references"] = 3
    assert write_backup(io.BytesIO(), SECRET, records=records(), omitted=omitted, **COMMON
                        ).omitted == {"outside_references": 3}

def test_the_reader_needs_only_read_and_the_writer_only_write():
    ...  # the round trip above through objects that have only that one method

def test_a_bad_secret_or_version_is_known_before_reading_records():
    data = sealed(RECORDS)
    with pytest.raises(WrongSecretError): open_backup(io.BytesIO(data), new_recovery_secret())
    with pytest.raises(RecoverySecretError): open_backup(io.BytesIO(data), "my own words")
    with pytest.raises(RecoverySecretError): write_backup(io.BytesIO(), "my own words", records=[], **COMMON)
    with pytest.raises(UnsupportedBackupError):
        open_backup(io.BytesIO(raw_file([HEADER | {"schema_version": 2}])), SECRET)

@pytest.mark.parametrize("lines", [
    [HEADER], [HEADER, MEMORY], [HEADER, END | {"counts": {"c": {"memory_current": 1}}}],
    [HEADER, MEMORY, END_ONE, MEMORY], [HEADER, HEADER, END], [MEMORY, END],
    [HEADER, MEMORY | {"collection": "other"}, END_ONE],
])
def test_an_authentic_but_incomplete_file_is_refused(lines):
    with pytest.raises((InvalidBackupError, NotABackupError)):
        verify_backup(io.BytesIO(raw_file(lines)), SECRET)

def test_max_records():
    with pytest.raises(BackupLimitError):
        verify_backup(io.BytesIO(sealed(RECORDS)), SECRET, limits=BackupLimits(max_records=1))
```

  Remapping, with `NAMESPACE = uuid.UUID(int=1)` and `new(old)` = `str(uuid.uuid5(NAMESPACE, old))`; `record(...)` wraps a Task 4 builder:

```python
def test_remap_changes_ids_and_references_and_keeps_the_original():
    before = record("b", supersedes="a", source_event_id="e", extra={"x": {"id": "a"}},
                    metadata={"contrary_to": "a", "rests_on": ["a", "z"], "note": "a"})
    after = remap_record(before, NAMESPACE)
    assert after.original_id == "b" and after.data["id"] == new("b")
    assert (after.data["supersedes"], after.data["source_event_id"]) == (new("a"), new("e"))
    assert after.data["metadata"] == {"contrary_to": new("a"), "rests_on": [new("a"), new("z")], "note": "a"}
    assert after.data["extra"] == {"x": {"id": "a"}}
    assert before.data["id"] == "b"                                    # the input is not changed
    assert remap_record(after, uuid.UUID(int=2)).original_id == "b"

def test_remapping_only_events_leaves_memory_ids():
    after = remap_record(record("b", supersedes="a", source_event_id="e"), NAMESPACE, only={"source_event"})
    assert (after.data["id"], after.data["supersedes"], after.data["source_event_id"]) == ("b", "a", new("e"))

def test_an_event_shared_by_two_collections_can_be_written_once_in_each():
    ...  # the same event id in both: InvalidBackupError; remapped with `only`, a namespace each: verifies

def test_a_remapped_file_still_verifies():
    ...  # one record of every type with every reference set, all remapped, written and verified
```

  And `test_importing_works_without_cryptography`, in a subprocess with `sys.modules["cryptography"] = None`: importing `pdm_memory.io.backup` and calling `new_recovery_secret()` work; `write_backup` raises `ImportError` containing `pdm-memory[backup]`.

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_backup.py -q`. Expected: import error.
- [ ] **Step 3: Commit** the test file / `git commit -m "test: pin the backup format API"`
- [ ] **Step 4: Implement `backup.py`.** `write_backup` normalizes the secret first, passes each record through a `RecordChecker`, and writes it only after its checks pass. `open_backup` reads the header line before it returns. A first line that is not a `pdm-backup` header is `NotABackupError`. The reader closes its checker when iteration ends or fails, or the context exits. One table names, per record type, which key refers to which type; remapping uses it. `original_id` stays if already set. An empty or null reference stays as it is. Re-export the errors, secrets, `BackupLimits` and `RECORD_TYPES`, and list them in `__all__`.
- [ ] **Step 5: Run** `.venv/bin/pytest tests/test_backup.py tests/test_backup_check.py tests/test_backup_lines.py tests/test_age.py -q`. Expected: PASS.
- [ ] **Step 6: Commit** `git add pdm_memory/io/backup.py` / `git commit -m "feat: add the portable backup format"`

---

### Task 6: Snapshot and history in the drivers

**Files:**
- Modify: `pdm_memory/storage/base.py`, `pdm_memory/storage/sqlite_driver.py`, `pdm_memory/storage/postgres_driver.py`, `pdm_memory/memory.py`
- Test: `tests/test_store_snapshot.py`, `tests/test_postgres_live.py`

**Interfaces:**
- Produces, in `base.py`:

```python
BACKUP_TABLES: dict[str, str]     # table -> ORDER BY columns, e.g. "pdm_links": "pressure_id, neighbor_id, kind"

class StoreSnapshot:              # returned by read_snapshot
    def rows(self, table: str, user: str) -> Iterator[Mapping[str, Any]]

class BaseStorage:
    def read_snapshot(self) -> ContextManager[StoreSnapshot]                       # NotImplementedError
    def earlier_revision(self, memory_id: str, user: str = "default") -> SignatureRecord | None  # NotImplementedError
```

  `BACKUP_TABLES` holds the ten tables behind the record types. `rows` raises `ValueError` for any other name and yields nothing for a table this store does not have.
- Produces: `Memory.history(memory_id: str) -> list[SignatureRecord]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_snapshot_does_not_see_a_later_save(tmp_path):
    path = str(tmp_path / "s.db")
    reader, writer = SQLiteDriver(path), SQLiteDriver(path)
    reader.save(record("one"))
    with reader.read_snapshot() as snapshot:
        writer.save(record("two"))        # before the first row is read
        assert [row["compressed_fact"] for row in snapshot.rows("pdm_signatures", "u")] == ["one"]
    assert reader.count("u") == 2

def test_it_works_on_the_only_connection_without_wal(tmp_path, monkeypatch):
    driver = SQLiteDriver(str(tmp_path / "s.db"))
    driver.save(record("one"))
    conn = driver._conn()
    conn.execute("PRAGMA journal_mode=PERSIST"); conn.execute("PRAGMA locking_mode=EXCLUSIVE")
    monkeypatch.setattr(sqlite3, "connect", forbidden)      # raises if called
    with driver.read_snapshot() as snapshot:
        assert len(list(snapshot.rows("pdm_signatures", "u"))) == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "persist"

@pytest.mark.parametrize("error", [KeyboardInterrupt, OddError])   # OddError(Exception), not sqlite3
def test_the_read_ends_whatever_is_raised(tmp_path, error):
    ...  # afterwards conn.in_transaction is False and a save works

def test_a_snapshot_inside_a_transaction_is_refused():
    with driver.transaction(), pytest.raises(RuntimeError):
        with driver.read_snapshot(): pass

def test_tables_that_are_absent_and_names_that_are_unknown():
    with driver.read_snapshot() as snapshot:                # a plain SQLiteDriver
        assert list(snapshot.rows("pdm_source_events", "u")) == []
        with pytest.raises(ValueError): list(snapshot.rows("sqlite_master", "u"))

def test_history_follows_only_links_that_agree():
    # a -> b -> c linked in metadata on both sides; a and b deleted
    assert [row.id for row in mem.history("c")] == ["a", "b"]
    with pytest.raises(KeyError): mem.history("b")          # not live
    # d names deleted e in `supersedes`, but e does not name d: not shown
    assert mem.history("d") == []

def test_history_of_a_loop_ends(): ...                      # two rows naming each other, one live
```

  In `tests/test_postgres_live.py`: the first test above with `EventfulPostgresDriver` for both, and one that reads 5,000 rows through `rows`.

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_store_snapshot.py -q`. Expected: FAIL, no `read_snapshot`.
- [ ] **Step 3: Commit** both test files / `git commit -m "test: pin store snapshots and memory history"`
- [ ] **Step 4: Implement.** SQLite: `BEGIN` on `self._conn()`, one read of `sqlite_master` to fix the snapshot, `txn_depth` raised to 1 so nothing commits, and `rollback()` in `finally`. Postgres: `commit()` first to leave any idle read, then `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY` and one read, named cursors for `rows`, `rollback()` in `finally`. `earlier_revision` returns the deleted row named by the memory's `metadata["supersedes"]`, only if that row's `superseded_by` names it back. `history` repeats it with a seen-set and reverses the result.
- [ ] **Step 5: Run** `.venv/bin/pytest tests/test_store_snapshot.py tests/test_sqlite_driver.py tests/test_postgres_driver.py tests/test_postgres_live.py -q`. Expected: PASS. Run the live file once against a real Postgres; it skips silently without `PDM_TEST_POSTGRES_URL`.
- [ ] **Step 6: Commit** the four modules by name / `git commit -m "feat: read a store in one snapshot and list earlier revisions"`

---

### Task 7: Back up a local store

**Files:**
- Create: `pdm_memory/io/store_backup.py`, `pdm_memory/io/_new_file.py`
- Modify: `pdm_memory/memory.py`
- Test: `tests/test_store_backup.py`

**Interfaces:**
- Consumes: `write_backup`, `verify_backup`, `id_digest`, `read_snapshot`, `BACKUP_TABLES`.
- Produces: `backup_store` and `Memory.backup` as in the contract, and

```python
# _new_file.py
def temporary_name(destination: Path, purpose: str) -> Path   # ".<name>.<purpose>-<8 hex>", same folder
def move_into_place(temporary: Path, destination: Path) -> None
    # flushes to disk; DestinationError if the destination exists; never overwrites
```

- [ ] **Step 1: Write the failing tests.** `records_of(path)` decrypts to a list of `BackupRecord`; `text_of(path)` to one string, for "is not in the file" checks.

```python
def test_a_store_backs_up_with_reconciled_counts(mem, tmp_path):
    first = mem.save("first", tags=["a"]); mem.save("second", rests_on=[first])
    manifest = mem.backup(tmp_path / "b.pdmbackup", SECRET)
    assert manifest.counts == {"u": {"drawer": 1, "memory_current": 2, "link": 1}}
    assert manifest.header.collections == (BackupCollection("u", "u"),)
    with open(tmp_path / "b.pdmbackup", "rb") as source:
        assert verify_backup(source, SECRET) == manifest
    assert not [item for item in tmp_path.iterdir() if item.name.startswith(".")]

def test_forgetting_a_corrected_memory_takes_its_history_with_it(mem, tmp_path):
    link_revisions(mem, "a", "b", "c")          # texts "old one", "old two", "newest"
    assert statuses(mem) == {"a": ("superseded", 1), "b": ("superseded", 2), "c": ("current", 3)}
    mem.delete("c")
    text = text_of(backup(mem))
    assert not [word for word in ("old one", "old two", "newest", '"a"', '"b"', '"c"') if word in text]

def test_nothing_known_only_from_a_forgotten_memory_leaves(event_store):
    ...  # a forgotten memory with its own event, mention "Zelda", entity, drawer, field and relationship:
         # none of their ids or names is in text_of(); a carried memory's event and entity, and the
         # entity that one was merged into, are

def test_references_to_what_stays_behind_are_removed_and_counted(mem):
    ...  # a link to a forgotten memory, metadata contrary_to, rests_on ["kept", "gone"], connection_id
         # -> rests_on == ["kept"]; no link, contrary_to or connection_id; outside_references == 3

def test_a_link_into_another_collection_is_left_out_and_reopens(tmp_path):
    ...  # a VALIDATED claim of "id1" supported by a live memory of "id2": no link, status "REOPENED"

def test_odd_metadata_survives(mem, tmp_path):
    mem.save("x", tags=["\ud800"], metadata={"half": "\ud83d", "number": float("nan")})
    manifest = mem.backup(tmp_path / "b.pdmbackup", SECRET)
    (memory,) = [row for row in records_of(tmp_path / "b.pdmbackup") if row.type == "memory"]
    assert memory.data["intent_tags"] == ["\ud800"]
    assert memory.data["metadata"]["half"] == "\ud83d" and memory.data["metadata"]["number"] is None
    assert manifest.omitted["non_finite_values"] == 1

def test_an_equal_coverage_gap_is_written_once(mem, tmp_path):
    for _ in range(2): mem._storage.save_coverage_gap("u", "sensor", START, END)
    assert mem.backup(tmp_path / "b.pdmbackup", SECRET).counts["u"]["coverage_gap"] == 1

def test_a_hash_only_store_carries_hashes(tmp_path):
    ...  # store_raw=False: compressed_fact is None, text_sha256 == sha256(b"secret text")

def test_two_named_collections_in_one_snapshot(tmp_path):
    # users "id1" and "id2" both have drawer "general"; a third user "id3" is not chosen
    manifest = backup_store(storage, path, SECRET, scope="selection",
        collections=[BackupCollection("id1", "Personal"), BackupCollection("id2", "Work")])
    assert manifest.counts == {name: {"drawer": 1, "memory_current": 1} for name in ("id1", "id2")}
    assert "third text" not in text_of(path)

def test_a_save_during_the_backup_is_not_in_it(tmp_path, monkeypatch):
    ...  # write_backup wrapped so that a second driver saves and updates after the first memory

def test_an_existing_file_is_not_overwritten(mem, tmp_path): ...    # DestinationError, bytes unchanged

@pytest.mark.parametrize("error", [OSError(28, "full"), KeyboardInterrupt(), OddError()])
def test_a_failure_leaves_no_file(mem, tmp_path, monkeypatch, error):
    ...  # raised from write_backup, and from verify_backup: comes out as it is, the folder is empty

def test_a_cloud_or_custom_store_is_refused(): ...                  # BackupSourceError, no file
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_store_backup.py -q`. Expected: import error.
- [ ] **Step 3: Commit** the test file / `git commit -m "test: pin what a local backup carries"`
- [ ] **Step 4: Implement.** Selection uses a scratch `sqlite3.connect("")` holding `id_digest` values only. Inside one `read_snapshot()`, for all collections:

  1. Scan `pdm_signatures`: store digest, live flag, digests of metadata `supersedes` and `superseded_by`, stored revision, drawer, event and entity.
  2. Carried memories: the live ones, then repeatedly the deleted row that a carried row names in `supersedes` and that names it back in `superseded_by` (`WITH RECURSIVE`). A chain whose stored revisions are missing or do not rise is numbered from 1, oldest first.
  3. Scan mentions twice: first those of a carried memory (mark their event and entity), then those with an empty `signature_id` whose event is carried (mark their entity).
  4. Carried entities: those marked by memories and mentions, plus what they are merged into, repeatedly.
  5. Yield records in `RECORD_TYPES` order, asking the scratch database about each row. Memberships and relationships need every endpoint carried. Skip a coverage gap equal to one already written. All gaps when `scope="all"`; otherwise those whose source a carried claim names.

  Build `memory` data from `mapping_to_record` and `record_to_dict`; move `_pdm_backup`, `revision`, `supersedes` and `superseded_by` out of `metadata`. A row is hash-only when `compressed_fact == f"[HASH:{compressed_fact_hash}]"`. Write all times with an offset; one without is UTC.

  `backup_store` refuses an existing `path`, writes to `temporary_name(path, "writing")`, ends the snapshot, reopens and verifies, compares manifests, then calls `move_into_place`. Cleanup is `except BaseException`. A `NotImplementedError` from `read_snapshot` becomes `BackupSourceError`. `producer` is `f"pdm-memory/{__version__}"`; `exported_at` is taken just before the snapshot starts. `move_into_place` creates the destination with `os.O_CREAT | os.O_EXCL`, closes it, and `os.replace`s over it; if that fails it removes its own empty file. `Memory.backup` calls `backup_store` with one `BackupCollection(user, user)`.
- [ ] **Step 5: Run** `.venv/bin/pytest tests/test_store_backup.py -q`. Expected: PASS.
- [ ] **Step 6: Commit** the three modules by name / `git commit -m "feat: back up a local store to one encrypted file"`

---

### Task 8: Restore into a new store

**Files:**
- Create: `pdm_memory/io/restore.py`
- Test: `tests/test_restore.py`

**Interfaces:**
- Consumes: Tasks 5 and 7, `EventfulSQLiteDriver`.
- Produces: everything the contract lists under `pdm_memory.io.restore`.

- [ ] **Step 1: Write the failing tests.** `restore(file, destination, **options)` prepares and commits.

```python
def test_a_corrected_memory_returns_with_its_history(tmp_path):
    result = restore(corrected_twice_file(tmp_path), tmp_path / "new.db", user="me")
    with Memory(str(result.destination), user="me") as mem:
        assert [hit.text for hit in mem.recall("jar colour")] == ["the jar is green"]
        assert [row.compressed_fact for row in mem.history("c")] == ["the jar is red", "the jar is blue"]
        assert mem.count() == 1

def test_recall_is_the_same_before_and_after(rich_store, tmp_path):
    # tags, shapes, support and coaccess links, reinforced, penalized and touched memories,
    # a claim with a coverage gap, a drawer description
    before = [comparable(rich_store.retrieve(cue, as_of=LATER, k=20)) for cue in CUES]
    copy = reopened_copy_of(rich_store)
    assert [comparable(copy.retrieve(cue, as_of=LATER, k=20)) for cue in CUES] == before

def test_every_row_returns_and_a_second_round_is_identical(event_store, tmp_path):
    ...  # rows of all ten tables equal, ignoring `user`; backing up the copy gives the same records

def test_the_preview_writes_no_destination(tmp_path):
    with prepare_restore(FILE, SECRET, tmp_path / "new.db") as prepared:
        assert prepared.preview.manifest.counts["c"]["memory_current"] == 1
        assert not prepared.preview.partial and not (tmp_path / "new.db").exists()
    assert list(tmp_path.iterdir()) == []

def test_a_partial_restore_is_labelled_everywhere(two_collection_file, header, tmp_path):
    name = default_restore_name(header, ["id1"])
    assert name == f"pdm-restored-{header.backup_id[:8]}-partial.db"
    with prepare_restore(two_collection_file, SECRET, tmp_path / name, collections=["id1"]) as prepared:
        assert prepared.preview.partial and [item.name for item in prepared.preview.not_restored] == ["Work"]
        result = prepared.commit()
        assert prepared.commit() is result
    assert result.partial and result.skipped == {"id2": {"drawer": 1, "memory_current": 1}}
    assert read_restore_info(tmp_path / name) == result

def test_collections_stay_apart(two_collection_file, tmp_path):
    ...  # result.users == {"id1": "id1", "id2": "id2"}; each Memory recalls only its own text

def test_user_needs_exactly_one_collection(): ...      # ValueError; also for an unknown collection id

def test_a_hash_only_copy_still_finds_duplicates(tmp_path):
    ...  # find_by_hash(sha256(text)) returns the row; compressed_fact is "[HASH:...]"

def test_the_result_is_one_file(tmp_path): ...         # no -wal, -shm or -journal after commit

def test_a_factory_opens_every_store(tmp_path):
    ...  # a recording factory gets the temporary path; read_restore_info(path, store_factory=it) uses it,
         # closes the store, and lets an error of the factory's own type through

def test_reading_info_changes_nothing(tmp_path):
    ...  # None for a missing path (not created, factory not called), a text file and an ordinary store;
         # bytes and file names unchanged
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_restore.py -q`. Expected: import error.
- [ ] **Step 3: Commit** the test file / `git commit -m "test: pin a complete restore"`
- [ ] **Step 4: Implement.** Load in batches of 500 inside one `transaction()`: memories through `save_batch` (raise on any `error` in its results), links through `write_links`, gaps through `save_coverage_gap`, events, entities, mentions and field rows with the `*_insert_row` helpers and `_run`, drawer descriptions with an upsert after the memories. Build `SignatureRecord` directly from the checked data; `dict_to_record` strips text and replaces empty values. Set event and entity columns with `link_signature` after each batch. For a hash-only row, follow with `update(..., compressed_fact=..., compressed_fact_hash=...)`. Put `revision`, `supersedes` and `superseded_by` back into metadata when they carry information, and `valid_from`, `valid_to` and `extra` under `_pdm_backup`. Superseded rows get `is_deleted=True`.

  Then compare `COUNT(*)` per table and user with the counts read; a difference is `InvalidBackupError`. The label is one row in `pdm_restores(backup_id TEXT PRIMARY KEY, info TEXT NOT NULL)`, `info` being the `RestoreResult` as JSON without `destination`, which is filled from the path when read. `commit` follows the order in the spec, using `move_into_place`. `read_restore_info` without a factory opens `file:<quoted path>?mode=ro&immutable=1`; any `sqlite3.DatabaseError` there means `None`.
- [ ] **Step 5: Run the same command.** Expected: PASS.
- [ ] **Step 6: Commit** `git add pdm_memory/io/restore.py` / `git commit -m "feat: restore a backup into a new store"`

---

### Task 9: Refusals and cleanup

**Files:**
- Modify: `pdm_memory/io/restore.py`
- Test: `tests/test_restore_refusals.py`

**Interfaces:**
- Consumes: Task 8. No new public names.

- [ ] **Step 1: Write the failing tests.** `untouched(folder)` is a context manager that compares every file name and content in a folder before and after.

```python
def test_a_second_restore_is_refused_and_names_the_first(tmp_path):
    first = restore(FILE, tmp_path / "new.db", user="me")
    with Memory(str(first.destination), user="me") as mem: added = mem.save("written since")
    with untouched(tmp_path), pytest.raises(AlreadyRestoredError) as caught:
        prepare_restore(FILE, SECRET, tmp_path / "new.db", user="me")
    assert caught.value.existing.backup_id == first.backup_id
    assert str(first.destination) in str(caught.value)
    with Memory(str(first.destination), user="me") as mem: assert mem.get(added) is not None
    remove_store(first.destination)             # the file and any side files
    restore(FILE, tmp_path / "new.db", user="me")

def test_another_selection_of_the_same_backup_is_refused_too(): ...

@pytest.mark.parametrize("make", [ordinary_store, other_backup_restored, text_file, empty_file, folder])
def test_a_destination_holding_something_else_is_refused(tmp_path, make): ...   # DestinationError, untouched

@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_leftover_sqlite_files_are_refused(tmp_path, suffix):
    (tmp_path / f"new.db{suffix}").write_bytes(b"old")
    with untouched(tmp_path), pytest.raises(DestinationError):
        prepare_restore(FILE, SECRET, tmp_path / "new.db")

def test_a_missing_folder_is_refused_and_not_created(): ...
def test_a_destination_that_appears_before_commit_is_kept(): ...   # DestinationError from commit, temporary file gone

@pytest.mark.parametrize("damage", [wrong_secret, cut_in_half, flipped_last_byte, missing_record, broken_link])
def test_a_bad_file_leaves_everything_as_it_was(source_store, tmp_path, damage):
    ...  # the right error class; untouched() on the folder that holds the source store and the destination

@pytest.mark.parametrize("error", [OSError(28, "No space left on device"), KeyboardInterrupt(), OddError()])
@pytest.mark.parametrize("moment", ["open", "load", "count", "label", "checkpoint", "close", "move"])
def test_any_exception_removes_the_temporary_store(tmp_path, monkeypatch, error, moment):
    ...  # the same exception object comes out; the folder is empty; the connection was closed first

def test_a_failing_cleanup_does_not_hide_the_first_error(): ...

def test_old_temporary_stores_of_this_destination_are_removed(tmp_path):
    ...  # ".new.db.restoring-aaaaaaaa" dated 25 hours ago goes, with its side files; one from an hour
         # ago, and ".other.db.restoring-bbbbbbbb" from last week, stay

def test_nothing_secret_is_logged_or_raised(caplog, tmp_path):
    ...  # caplog at DEBUG through backup, restore, wrong secret and damage: neither secret, in canonical
         # or bare form, nor any memory text, in records, str(error), repr(error), repr(prepared), repr(reader)
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_restore_refusals.py -q`. Expected: FAIL.
- [ ] **Step 3: Commit** the test file / `git commit -m "test: pin restore refusals and cleanup"`
- [ ] **Step 4: Implement.** Order in `prepare_restore`: open the file and read its header; folder exists; destination (a label with this `backup_id` gives `AlreadyRestoredError`, anything else there gives `DestinationError`; the label is read through `store_factory` when one is given, and an error from it is then `DestinationError`); leftover side files; remove old temporary stores; load. Repeat the destination check at the start of `commit`. One private method closes the driver and deletes the temporary file with its three side files; it is called from `except BaseException` and from `__exit__`, and logs its own failures by exception class only.
- [ ] **Step 5: Run** `.venv/bin/pytest tests/test_restore_refusals.py tests/test_restore.py -q`. Expected: PASS.
- [ ] **Step 6: Commit** `git add pdm_memory/io/restore.py` / `git commit -m "feat: refuse unsafe restores and always clean up"`

---

### Task 10: Command line, import message, documentation

**Files:**
- Modify: `pdm_memory/tools/cli.py`, `pdm_memory/io/json_transfer.py`, `pdm_memory/io/__init__.py`, `README.md`
- Test: `tests/test_cli.py`, `tests/test_json_transfer.py`

**Interfaces:**
- Produces: `pdm-cli backup --out FILE` and `pdm-cli restore FILE [--to PATH] [--collection ID ...] [--as-user U] [--yes]`. `pdm_memory.io` exports `backup_store`, `prepare_restore` and `read_restore_info`.

- [ ] **Step 1: Write the failing tests.** `getpass.getpass` and `input` are patched.

```python
class TestCLIBackup:
    def test_backup_prints_the_new_secret_once(self, tmp_path): ...
        # exit 0; exactly one PDM-... in the output, and it opens the file; the line after it says
        # "Write this down. Without it nobody can open this backup."
    def test_a_failed_backup_prints_no_secret(self, tmp_path): ...      # --out exists: exit 1
    def test_restore_shows_a_preview_and_asks(self, tmp_path): ...
        # prints the backup's date, collections with names and counts, omitted counts, destination, and
        # "Memories you forgot after <date> may be in this backup."; answer "n": exit 1, folder unchanged
    def test_restore_with_yes_writes_the_default_name(self, tmp_path): ...
        # pdm-restored-<8>.db beside the backup file; prints which --user opens each collection
    def test_a_second_restore_finds_a_copy_under_the_default_name(self, tmp_path): ...
        # first with --collection id1 (name ends -partial.db), then all: exit 1, names the copy, nothing written
    def test_a_partial_restore_says_so(self, tmp_path): ...             # "PARTIAL" and the names left out
    def test_no_option_takes_the_secret(self): ...                      # no help text offers one
    def test_a_wrong_secret_exits_1_with_the_fixed_message(self, tmp_path): ...

# tests/test_json_transfer.py
def test_a_backup_file_points_to_restore(mem, tmp_path): ...
    # import_json on a .pdmbackup raises ValueError containing "pdm-cli restore"
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_cli.py tests/test_json_transfer.py -q`. Expected: the new tests fail, the old ones pass.
- [ ] **Step 3: Commit** both test files / `git commit -m "test: pin the backup and restore commands"`
- [ ] **Step 4: Implement the commands and the import message.** The secret is printed after `backup_store` returns. `restore` reads it with `getpass`. Before preparing, it calls `read_restore_info` on every `pdm-restored-*.db` in the destination folder and stops with the `AlreadyRestoredError` message if one has this backup id. `--as-user` is passed as `user`. Catch `BackupError`, `OSError` and `ImportError`: message to stderr, exit 1. In `import_signatures_json`, read the first bytes and raise before `json.loads` when they are `age-encryption.org/`.
- [ ] **Step 5: Run the same command.** Expected: PASS.
- [ ] **Step 6: Commit** the three Python files by name / `git commit -m "feat: add backup and restore commands"`
- [ ] **Step 7: Document in `README.md`**, after "Soft delete vs hard delete": a section "Back up and restore" with the install line, both commands, `Memory.backup` and `prepare_restore` in Python, what is and is not in the file (the spec's "What is left out" and its limits), that a lost secret cannot be recovered, that a second restore is refused, and `age -d my.pdmbackup | gunzip`. Add the two commands to "CLI Tool" and the section to the table of contents.
- [ ] **Step 8: Commit** `git add README.md` / `git commit -m "docs: explain backup and restore"`

---

### Task 11: Acceptance at full size

**Files:**
- Test: `tests/test_backup_acceptance.py`

**Interfaces:**
- Consumes: the public API only.

- [ ] **Step 1: Write the tests**

```python
def test_100_001_records_restore_completely(tmp_path):
    # save_batch 100,001 memories with uuid ids and texts "fact 0" to "fact 100000"
    manifest = source.backup(tmp_path / "b.pdmbackup", SECRET)
    result = restore(tmp_path / "b.pdmbackup", tmp_path / "copy.db")
    assert manifest.counts["u"]["memory_current"] == 100_001
    assert result.restored == manifest.counts
    assert fingerprint(copy) == fingerprint(source)      # sha256 over (id, text) ordered by id

def test_memory_use_does_not_grow_with_the_store(tmp_path):
    small, large = peak_of(2_000), peak_of(20_000)       # tracemalloc peak of backup, then of restore
    assert large - small < 6_000_000

def test_a_server_file_restores_with_only_the_sdk(tmp_path):
    # built with write_backup alone: two collections, a memory corrected twice, `extra` state;
    # restored and recalled in a new process
    assert recalled == ["the jar is green"]
```

- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_backup_acceptance.py -q --durations=3`. Expected: PASS. Put the times in the commit body. If memory grows with the store, fix the code, not the bound.
- [ ] **Step 3: Commit** the test file / `git commit -m "test: prove a complete restore at full size"`
- [ ] **Step 4: Run everything CI runs**

```bash
.venv/bin/pytest tests/ -q
.venv/bin/mypy
.venv/bin/ruff check $(git diff --name-only --diff-filter=A origin/main -- '*.py')
.venv/bin/python -m pdm_memory.bench --quick
git status --short        # empty
```

  Also run the two ruff commands in `.github/workflows/ci.yml`. Expected: all pass. Run the suite once more with `PDM_TEST_POSTGRES_URL` set. Commit any fix by itself with a `fix:` subject.

- [ ] **Step 5: Stop.** Report the branch and the measured times. Do not push or open a pull request.
