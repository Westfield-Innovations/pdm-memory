# Windows local app — design

Issue: Westfield-Innovations/pdm-memory#69. Depends on #68 for backup and restore only.

Status: approved 2026-12-22. Nothing is built. The six decisions are at the end. Part 1 has a plan: `docs/superpowers/plans/2026-12-22-encrypted-portable-store.md`. The original spec document was not available; this follows the issue text.

## Why

A person should be able to keep their memory on their own computer or a USB drive, with no Westfield account, and use it from a chat app. Today that takes Python, a terminal and a hand-edited settings file, and the file is readable by anyone who finds the drive.

Success: someone installs one program, saves a detail, unplugs the drive, plugs it into another computer and is told that detail.

## Goals

- One Windows installer with everything inside. No Python, no terminal, no administrator password.
- A lost drive tells a stranger nothing.
- "Saved" means saved. A memory that was confirmed survives the drive being pulled out, on a drive that writes what it says it wrote.
- When something is uncertain, the person is told exactly what.

## Non-goals (first release)

- macOS or Linux apps, and Windows on ARM builds (the x64 build is expected to run there, untested).
- Sync, merge, or two computers using one store at once.
- Automatic updates. The app makes no network calls at all.
- Changing the memory key in place. The way to do it is back up, then restore into a new store.
- Protection from malware already running as the same Windows user.

## Anti-goals

- Creating an empty memory because the real one was not found.
- Writing to the cloud, or to another disk, because the drive went away.
- Saying "safe to remove" on a guess.
- A key, a recovery secret or memory text in a log.

## What the code does today

Read at `c291dce`. "Probe" means run locally on macOS with throwaway scripts, SQLCipher 4.22.0 and an exFAT disk image.

- The connector opens its own store inside the chat app's process, so two chat apps mean two writers (`connector/server.py:71-76`, `main` at 127).
- **A confirmed save can be lost today.** The store runs in WAL mode with `synchronous=NORMAL` (`sqlite_driver.py:138, 203`). SQLite says WAL ["does lose durability"](https://sqlite.org/pragma.html#pragma_synchronous) in that setting. Encryption alone would not meet the second acceptance item.
- **`close()` does not close everything.** It closes the calling thread's connection only (`sqlite_driver.py:207`). MCP 2.4 runs each tool on a worker thread, so connections stay open and would block an eject. Probe: another thread's connection still worked after `close()`, and the `-wal` file was still there.
- `Memory(store="path")` creates the file when it is missing. On a changed drive letter that means a new, empty memory.
- A failed insert can leave the transaction open; a later batch save then fails. Probe: "cannot start a transaction within a transaction".
- There are no collections in a local store. The nearest thing is `user`, which every query filters on.
- The connector catches `sqlite3.Error` at startup. SQLCipher's errors are not subclasses of it (probe).
- CI has no Windows job. The `publish` job runs on every published GitHub release, so a desktop release would trigger it.

## Approaches

### Who opens the store

- **A. One background app owns the store; each chat app talks to it (picked).** One writer by construction. One place to unlock, approve, notice a missing drive and eject. Cost: a program that has to be running, and a private channel between processes.
- B. Each chat app starts a connector that opens the store itself, as today. Least code. But a second chat app is a second writer, every connector needs the key, and nothing can stop them all for an eject. Rejected.
- C. A local web server. LM Studio can connect to a URL. But any program or web page on the computer can try the port, so it needs its own login. Rejected.

### Encryption

- **A. SQLCipher through `sqlcipher3` (picked).** Encrypts and authenticates every page and the journal. Same API as the standard `sqlite3`, so the existing driver runs on it with one method changed (probe: save, recall, event tables all worked). [0.7.0](https://pypi.org/project/sqlcipher3/) has Windows x64 and ARM wheels with nothing else to install. SQLCipher is [BSD-style and allowed in closed commercial products](https://www.zetetic.net/sqlcipher/community/) if its notice is shown in the app and docs; the Python wrapper is zlib-licensed.
- B. SQLite3 Multiple Ciphers through [`apsw-sqlite3mc`](https://pypi.org/project/apsw-sqlite3mc/). [MIT](https://utelle.github.io/SQLite3MultipleCiphers/), actively released, more modern ciphers. But APSW has its own API, so the driver would need rewriting. It can read SQLCipher's cipher scheme, which makes it the fallback if A is abandoned.
- C. Encrypt only the text column with `cryptography`. No new library. But tags, drawers, times and links stay readable, and recall needs them. Rejected.
- D. BitLocker To Go. Not every Windows edition can create one, and it cannot be required of an everyday user. Rejected.
- E. SQLCipher Commercial or SQLite SEE. Paid licences for no gain the person would notice. Rejected.

### Journal on removable drives

- **A. Rollback journal, `PERSIST`, `synchronous=EXTRA` (picked).** Confirmed saves are in the main file, not in a second one that can be left behind. One commit is finished by writing over the journal's header and flushing it, with no file created or deleted, which suits FAT and exFAT.
- B. `DELETE`, SQLite's default. A commit is finished by deleting the journal. SQLite's Windows code [ignores the request to flush the folder after that](https://github.com/sqlite/sqlite/blob/master/src/os_win.c) (`syncDir`, "Not used on win32"). After a power cut the journal can come back and undo a confirmed save. Rejected while running; used only as the last step of a clean close.
- C. WAL with `synchronous=FULL`. Durable, but recent saves live in the `-wal` file, and people copy single files off USB drives. It is the fallback if physical tests go against A.

### Packaging

- **A. PyInstaller one-folder build plus Inno Setup (picked).** One bundled Python, no temporary unpacking. PyInstaller's [licence exception](https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt) lets the result ship under any licence. Inno Setup installs [without administrator rights](https://jrsoftware.org/ishelp/topic_setup_privilegesrequired.htm). Its author [asks commercial users to buy a licence](https://jrsoftware.org/isorder.php) for production use, though it is "not strictly required". Plan to buy it.
- B. MSIX. Clean, and good for the Store. But Windows [redirects its AppData and deletes it on removal](https://learn.microsoft.com/en-us/windows/msix/desktop/desktop-to-uwp-behind-the-scenes), which is the opposite of keeping the person's files, and other apps cannot simply start a program inside it. Rejected for now.
- C. WiX/MSI, or Briefcase on top of it. Fine for IT departments, more work for a one-person install, and WiX binaries carry a [maintenance fee](https://docs.firegiant.com/wix/osmf/). Rejected.
- D. PyInstaller one-file. Unpacks itself on every start, and the connector starts often. Rejected.
- E. Nuitka. Compiles the code, but takes longer to build for no benefit here. Rejected.

### First chat app

- **A. LM Studio (picked).** The model runs on the person's computer, it [works offline](https://lmstudio.ai/docs/app/offline), and it is [free at work](https://lmstudio.ai/blog/free-for-work). It is the only candidate here where nothing has to leave the computer. Whether first use needs an LM Studio login is to be confirmed in the packaging test below. It has a [documented link](https://lmstudio.ai/docs/app/mcp/deeplink) for adding a connector and asks before running a tool. Cost: it recommends [16 GB of memory](https://lmstudio.ai/docs/app/system-requirements) and the person must download a model good at using tools.
- B. Claude Desktop. Far more people have it, and most of the work is the same. But it needs a Claude account, sends recalled memories to a cloud model, and on Windows its settings file has an [open bug](https://github.com/anthropics/claude-code/issues/26073) where added connectors silently do not load. Second, through a [`.mcpb` bundle](https://claude.com/docs/connectors/building/mcpb), which avoids that file.
- C. ChatGPT desktop. Local connectors are [limited to approved partners](https://developers.openai.com/plugins/deploy/desktop-only). Not possible today.

## Split

Too large for one plan. Five parts, in order. Each gets its own plan; 2 to 5 get a short design of their own first, from the outline here.

| # | Part | Can be proven |
|---|---|---|
| 1 | **Encrypted portable store** in the SDK | macOS, Linux and Windows CI |
| 2 | **Background service**: one owner of the store, the connector relay, approvals | Windows CI, plus LM Studio on one real PC |
| 3 | **Windows drives and the window**: drive checks, missing drive, eject, screens | mostly real hardware |
| 4 | **Installer and signing** | CI build, then two clean PCs |
| 5 | **Backup and restore screens**, after #68 | Windows CI |

Before part 2, spend a day on a throwaway test: an unsigned bundle with a stub connector, added to LM Studio on a clean Windows PC. It answers the riskiest packaging question first.

The two-computer acceptance item can be met without part 5. Only "Restore backup" waits for #68, but **nothing is released to the public before #68 and part 5 are done**: until then a lost key or a dead stick has no way back.

---

## Part 1 in detail: the encrypted portable store

New extra: `pip install "pdm-memory[portable]"` adds `sqlcipher3>=0.7` and `cryptography>=42` (the same bound as #68's `backup` extra). The base install stays free of dependencies beyond today's.

### On disk

```
PDM Memory\                 a folder the person can see and copy when closed
  store.json                not secret
  memory.pdmstore           SQLCipher database
  memory.pdmstore-journal   only while open, or after a crash
```

`store.json` is `{"format": "pdm-store", "version": 1, "store_id": "<uuid4>"}`. It lets the app recognise the right drive before unlocking. Nothing else is readable: no names, counts or dates. File sizes and file times remain visible.

Inside the database, two added tables:

- `pdm_store_meta`: `store_id`, `schema_version`, `open_count`. An app that finds a higher `schema_version` than its own refuses the store, so no separate minimum app version is needed.
- `pdm_store_collections`: `id` (random), `name`, `created_at`. The first is "Personal".

A collection is a `Memory` with `user=<collection id>`. Every existing query already filters on it, so one collection cannot see another's text, counts or drawers.

### Creating

- The store is built in a hidden folder `.<name>.creating-<random>` beside its place and renamed when it is whole, then the parent folder is flushed where the system allows (not Windows).
- That folder is made with the default permissions, not `tempfile.mkdtemp`: from Python 3.12.4 mkdtemp limits a Windows folder to the current user, the rename would keep that, and another computer's user could not open the drive.
- A killed create can leave the hidden folder. A later create of the same name removes it only if it has that exact name, holds nothing but store files and has not changed for an hour.
- A link is refused. A network path (`\\server\share`) is refused even when no drive facts are given. Operating-system refusals are reported as store errors, and an empty folder the person chose stays if creating fails.

### The memory key

- Generated, never chosen: 130 random bits, shown as 26 characters plus 2 check characters in the format #68 defines, with a different label. Whichever of the two is built first adds that helper; the other reuses it. The person writes it down when creating the memory and types it once on each new computer.
- The database key is HKDF-SHA256 of the canonical key text, salted with the store ID, used as a [raw SQLCipher key](https://www.zetetic.net/sqlcipher/sqlcipher-api/). A slow password function adds nothing to a random secret. Because the store ID is part of it, an edited `store.json` cannot pair one store with another's identity.
- **Nothing derived from the key is stored on the drive**, not even in encrypted form.
- Losing the key means losing the store, unless a computer remembers it or there is a backup. The app says so and asks for the last four characters before it finishes creating.
- A computer remembers the key only if the person says so (part 2).
- This key and a backup's recovery secret are separate secrets and are labelled so.

### Opening, in this order

1. Read `store.json`. Check it matches the expected store ID.
2. Check the drive facts against the policy (part 3 collects them; the policy itself is plain code, tested everywhere).
3. The database file must exist. No open call may create one. **Only Create makes a file, and Create refuses a folder that already has one.**
4. Check the key without writing. Open with `mode=ro&immutable=1`, set the key and `cipher_compatibility = 4` (so the format does not follow a build's defaults), and read one row. A wrong key stops here. Damage to the first page looks the same as a wrong key, so the message says it may be either. A file that is not a whole number of 4096-byte pages, with no journal to explain it, is reported as damaged.
   - A plain open is not safe for this. After a crash, SQLite rolls back the leftover journal before it notices the key is wrong. Probe: the wrong key was refused, but the file had changed (the right key still opened it, intact). With `immutable=1`, database and journal stayed identical.
   - If this read fails and a leftover journal exists, the first page itself may be half-written. Copy both files, still encrypted, to a temporary folder on the computer, try the key there, and touch the original only if it works.
   - Then connect normally with `mode=rw`.
5. Check the store ID inside equals the one outside, and `schema_version` is not higher than this app's.
6. Take the lock: `locking_mode=EXCLUSIVE` and one small write (`open_count + 1`). This proves the drive accepts writes, and holds the only writer's place until close. A second opener gets "database is locked" (probe).
7. Run SDK schema updates only if needed, after copying the closed file to `memory.before-<version>.pdmstore`. That first copy is never overwritten: if it exists, because an earlier update failed, the current file is copied to `memory.before-<version>.open-<open count>.pdmstore`. The copies stay in the folder and still hold memories deleted later; the person may remove them once the update works. If there is no room for the copy, do not update.

`open_count` is also remembered on each computer. A lower number than last time means this is an older copy of the drive, and the person is told before anything is saved.

### Writing

- One connection. Each driver call has it to itself, and `use()` blocks take turns. This removes the per-thread connections that `close()` misses.
- `journal_mode=PERSIST`, `synchronous=EXTRA`, `temp_store=MEMORY`.
- A transaction belongs to the connection. A worker thread started inside a block and using the block's `memory` joins the block; the driver's lock is held for one call, never for a whole block, so such workers cannot deadlock it. They must finish before the block ends, and must not call the store itself. A block's `memory` refuses to work after the block.
- A block is saved together or not at all. **Once any write in it raises, even where the app or the SDK caught the error, nothing from the block is saved and leaving it raises.** A write outside a block is its own transaction, so no memory is ever stored in part. "Saved" is returned only after the commit returns.
- A snapshot (backup) and a block exclude each other: a block waits for a snapshot to end; a snapshot is refused while a block is open. Code inside a snapshot must not wait for another thread that uses the store.
- SQLite can cancel a whole transaction itself when the disk is full. The store checks that its transaction is still open before it commits; otherwise it reports the save as failed. Probe: without this check, a commit after a full disk succeeds and saves nothing.
- Every save carries an `idempotency_key`, which the SDK already supports, so an uncertain one can be looked up later. A save that matches an existing text returns that memory's id instead, so the lookup also checks the text's hash.
- Results are `saved`, `not saved` (rolled back, for example a full disk) or `uncertain` (the drive failed during the commit). `uncertain` closes the store.

### Closing

Stop new work, finish the current piece, run `cipher_integrity_check` and `quick_check`, switch to `journal_mode=DELETE` so a single file is left (probe), close, and drop the key. A failed check reports damage and still closes. Python cannot guarantee the key is wiped from memory; the process ends the exposure when it exits.

### Changes in the SDK

- `pdm_memory/storage/sqlite_driver.py`: the journal mode becomes a class attribute with today's value, `WAL`. Without this, every open of a portable store would switch it to WAL and back (probe). The synchronous level needs no change there, because the new driver sets it on its own connection. The file's "modification prohibited" notice is a licence term for others; the owners change it here. An ordinary store behaves exactly as before.
- `pdm_memory/storage/portable.py` (new): the store folder: create, open, close, collections. `portable_driver.py` (new) holds `PortableSQLiteDriver`, a subclass of `EventfulSQLiteDriver` (which #68's restore requires); `portable_errors.py` (new) the errors; `pdm_memory/io/recovery_secret.py` holds the key text helpers, under the names #68's design gives them.
- `pdm_memory/storage/drive_policy.py` (new): facts in, allowed or a reason out.

### Errors

Each has a stable code and a plain message: `wrong_key`, `key_mistyped`, `store_missing`, `store_exists`, `wrong_store`, `store_in_use`, `store_newer_than_app`, `store_older_copy`, `store_damaged`, `drive_unsafe`, `disk_full`, `not_saved`, `save_uncertain`, `unknown_collection`. SQLCipher's own errors never escape the driver: reads, writes and snapshots translate them, and record that the drive was lost.

---

## Part 2 outline: background service, connector, approvals

```
LM Studio ──stdio──> pdm-connector.exe ──named pipe──> PDM Memory.exe ──> store
```

- **`pdm-connector.exe`** only identifies itself and copies bytes. It holds no key and no memory code. If PDM Memory is not running it starts it.
- **`PDM Memory.exe`** runs the existing `build_server()` once per connection, around a small object that forwards the four calls to the store thread and sets the source label to the app's name. The tools are not written twice. Tools always answer: when locked, they say to unlock in PDM Memory.
- **The pipe** has an access list for the current sign-in session only, refuses remote clients, and is created so that another program cannot take its name first. Windows' [default pipe permissions](https://learn.microsoft.com/en-us/windows/win32/ipc/named-pipe-security-and-access-rights) let everyone read, so they are not used.
- **Never the cloud**: `Memory` is given the open driver and no token. `PDM_STORE`, `PDM_TOKEN` and `PDM_CLOUD_URL` are ignored.

**Unlocking.** The store is locked whenever PDM Memory starts. Unlock asks for the memory key, or, if the person ticked "Remember on this computer", only for a click. A remembered key is protected with Windows [DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) for that user and kept in `%LOCALAPPDATA%`, never on the drive. The box is off by default, for borrowed computers.

**Approval.** One approval joins one app to one collection, as read, or read and save. The person starts it in PDM Memory:

```
Connect LM Studio
  Collection   [Personal v]
  It may       (•) read and save   ( ) only read
  [Connect]    opens LM Studio, which asks you to confirm
```

The link carries a random token that LM Studio stores in its settings. PDM Memory keeps only its hash, on this computer, so approvals do not travel with the drive and a second computer asks again. An unknown or revoked token gets "not approved", with no names and no counts. To use two collections, connect twice.

What this does and does not give: it stops an app from reading a collection it was not given, by accident or by design of the app. It does not stop malicious software running as the same user, which could copy the token.

**Dependencies.** `mcp` is pinned in the desktop lock file. Version 2.4 needs Python 3.11 or later, so the bundle uses 3.13.

## Part 3 outline: Windows drives and the window

**Which drives are allowed.** Refuse unless every check passes; an unanswered question is a refusal.

| Check | Allowed | Refused |
|---|---|---|
| Drive type | fixed, removable | network, optical, RAM disk, unknown, `\\server\share` |
| File system | NTFS, exFAT, FAT32, ReFS | anything else |
| Physical bus | USB, SATA, NVMe, SD, SAS, RAID and similar | virtual, or the query fails |
| Cloud folder | none | OneDrive and other registered sync folders, online-only files |
| Lock test | a second process is refused a locked test file | it is not |
| Write test | write, flush, read back | fails, or read-only |
| Free space | 32 MB or more | less |

Physical bus is there because sync tools can show a cloud folder as an ordinary drive letter. [Google Drive uses a virtual drive](https://support.google.com/drive/answer/13401938); how it reports itself to Windows must be checked on a real PC.

Limits: a USB drive plugged into one PC and shared over the network is refused on the other PC, which sees a network drive. A drive that claims to have written data when it has not cannot be detected. SQLite warns that USB sticks are ["especially pernicious liars"](https://sqlite.org/howtocorrupt.html) about this. The help text recommends keeping a backup.

The default place on the computer is `%USERPROFILE%\PDM Memory`, not Documents, which OneDrive often takes over.

**Finding the store.** The computer remembers store IDs, and the last path only as a hint. On start and when a drive arrives, it looks for `PDM Memory\store.json` on each allowed drive and compares the ID. A new letter is fine. Another drive at the old letter is ignored. Two drives with the same ID: open neither, and ask.

**A missing drive.** On an I/O error or Windows' removal message:

1. Stop. Every tool, including recall, answers "The drive with your memory is not connected."
2. List saves that were not confirmed. Keep the list in memory and, only now, in a DPAPI-protected file on this computer, so that closing the app does not lose it. Say so.
3. When the same store ID returns, open it, let SQLite undo any half-finished save, then look up each item: "saved after all" or "not saved [Save again] [Discard]". Nothing is saved again without a click.

There is no code path that creates a store or opens another one here.

**Close and eject.** Close the store as in part 1, then ask Windows to eject with [`CM_Request_Device_Eject`](https://learn.microsoft.com/en-us/windows/win32/api/cfgmgr32/nf-cfgmgr32-cm_request_device_ejectw).

- Windows agrees: "Safe to remove."
- Windows refuses: "Your memory is closed and locked, but another program is still using this drive. Don't remove it yet. [Try again]". Name the program if Windows does.
- A disk inside the computer: "Closed and locked." No claim about removal.
- The person uses Windows' own eject: close the store when Windows asks, then agree. If closing fails, refuse.

Windows 10 1809 and later [do not cache writes to removable drives by default](https://learn.microsoft.com/en-us/windows/client-management/client-tools/change-default-removal-policy-external-storage-media), but that can be changed per drive, so the design never relies on it.

**The window.** First screen:

```
PDM Memory
  [ Create memory ]        on this computer, or on a USB drive
  [ Open existing memory ]
  [ Restore backup ]       (part 5)
```

Afterwards one page: the store and where it is, locked or unlocked, connected apps, uncertain saves, and "Close and eject". Recommended toolkit: [pywebview](https://pypi.org/project/pywebview/) (BSD) with bundled HTML and no local web port, because Windows' built-in Tk controls work poorly with screen readers. Decide in the part 3 design.

## Part 4 outline: installer, upgrade, removal, signing

- **Installer**: for the current user, no administrator prompt, x64, Start menu entry. Contains Python, the SDK with `connector`, `portable` and `backup`, and the two programs. Includes a notices page for every bundled licence, with SQLCipher's shown prominently as it requires. The lock file pins every package by hash.
- **Upgrade**: run the new installer. It asks PDM Memory to close the store first; if that fails, it stops. It replaces only its own folder. An older app refuses a newer store and says to update.
- **Removal**: deletes only its own folder. It lists where the memories are and leaves them. A box, off by default, also forgets this computer's remembered keys and approvals. LM Studio's entry is left, with a line on how to remove it.
- **Where the code lives**: `desktop/` in this repository. It is outside the Python package, so PyPI users do not get it.

**Signing.** Decided: Microsoft [Artifact Signing](https://learn.microsoft.com/en-us/azure/artifact-signing/quickstart).

- In the company's name. Open to organisations in a list of countries that includes the US, Canada, the EU and the UK. Identity checks take 1 to 30 business days, or longer. [From $9.99 a month](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation).
- There is no key to store: GitHub signs in with a short-lived identity token through the [official action](https://github.com/Azure/artifact-signing-action), which needs an x64 Windows runner. This is stronger than "signing keys in CI secrets".
- A bought certificate now lasts [at most 460 days](https://cabforum.org/2025/11/17/ballot-csc-31-maximum-validity-reduction), usually needs a token or cloud key service, and costs more to run. EV no longer removes the download warning.
- **People will still see a SmartScreen warning at first**, with the company's name on it. Reputation takes ["several weeks and hundreds of clean installs"](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation). The install guide must show that screen. Only the Microsoft Store avoids it.

`.github/workflows/desktop.yml`, on `windows-2025`:

1. Pull requests: tests, unsigned build, silent install, start, removal. No access to signing.
2. Tag `desktop-v*`, in a protected environment that needs a person's approval: build, sign every `.exe`, `.dll` and `.pyd` (Smart App Control checks them all), build the installer, sign it and its uninstaller, verify each signature and timestamp, publish with checksums.

`ci.yml`'s `publish` job must skip `desktop-v*` releases; today it would run and fail on them.

Shipping encryption can carry export-classification duties. The company should confirm this before the first public release.

## Part 5 outline: backup and restore

Restore always makes a **new store** with a new store ID and key, in a new folder. Memory ids are unique across a whole database, so restoring into an existing store would collide with the originals.

Backup needs its own call, `PortableStore.backup(...)`, because #68 refuses to back up inside an open transaction and `use()` is one. The call takes the same lock as `use()`, so saves and recalls wait, but starts no transaction of its own, and then runs `backup_store` on the store's driver. Called inside a `use()` block on the same thread, it raises `RuntimeError`.

It belongs here, not in part 1. It is a new method on `PortableStore` and changes nothing that part 1 publishes, and it cannot be built or tested before #68's `backup_store` exists.

---

## Assumptions about the backup format

Checked against `2026-12-21-portable-backup-design.md` as updated on 2026-12-22.

| Needed | In that draft |
|---|---|
| Restore through this store's driver, so the temporary copy is encrypted too | Yes, `store_factory` |
| Temporary file on the destination drive, original never opened | Yes |
| Each collection kept apart under its own `user` | Yes; names are in the header |
| Preview before anything is created; wrong key and damage refused | Yes |
| Generated secret with check characters, reusable helper | Yes. **Handed to #68**; the helpers now take a label |
| Restoring twice finds the first copy | Yes, for the destination it is given; a second restore is refused and names the first |
| Works with no network | Yes |

**Handed to #68.** Its updated design covers each of these, and the label above. Check the built code again before part 5:

1. `read_restore_info(path)` cannot open an encrypted store. It needs the same `store_factory`. Now a parameter.
2. `Memory.backup` covers one `user` and uses it as the collection's name. This app needs a call for the whole store, with named collections, read in one snapshot. Now `backup_store`.
3. The snapshot must not depend on WAL or a second connection. This store has one connection and no WAL. Saves and recalls wait during a backup, which is acceptable: the app answers "try again in a moment".
4. Cleanup must run for any exception, not only `sqlite3.Error`. SQLCipher raises its own types.

That design also adds compression inside the encryption. It changes nothing here.

**For this app to handle in part 5**, with no format change:

5. The store ID is part of the key, so the app picks the ID first and then calls restore with a factory for it.
6. "Restored already" depends on the destination. The app checks the stores it knows with `read_restore_info` first.

**One crypto dependency?** Partly. `cryptography` covers the backup file, and this design uses the same package for deriving the key. It adds nothing to the installer, since `mcp` already brings it in. But it cannot encrypt a live database, so SQLCipher is needed as well, and only for the store. SQLCipher's wheel contains its own OpenSSL (3.5.10 in 0.7.0), so a security fix in OpenSSL can mean updating two packages. The release checklist covers both.

## Tests by acceptance item

| Acceptance item | CI, any system | CI, Windows runner | Real PC or USB drive |
|---|---|---|---|
| **Two clean computers**: save, close, new letter, recall | Move the closed folder, open with the key in a fresh profile, recall | Virtual disk, reattached at another letter; another disk at the old letter is ignored | **Required.** Two clean PCs, one USB stick, LM Studio, no accounts |
| **Pulled out during a save** keeps earlier confirmed saves | Kill the process at random points; make each write and flush fail in turn; every confirmed id is there and the integrity check passes | Virtual disk detached during saves | **Required.** Pull the stick 50 times each on exFAT, FAT32 and NTFS, on at least three brands |
| **Second writer** refused | Second process gets `store_in_use` | Same, and with two connectors: one owner | No |
| **Full disk** refused | Small disk image: `disk_full`, earlier saves intact, later saves work once there is room | Small virtual disk | One pass on a stick |
| **Unsafe drive** refused | Policy table, every row | `\\localhost` share, mapped letter, read-only disk | **Required** for sync tools that show a drive letter, and unusual USB adapters |
| **Wrong key** does not open or change it | Database and journal bytes identical before and after, for a cleanly closed store and one with a leftover journal; mistyped, wrong and another store's key | Same | No |
| **Nothing to the cloud** when missing | Remove the store with cloud settings present; any socket use fails the test; no file is created | Same, with the built program and a firewall rule that logs | One recorded run |

Also:

- Eject: CI can test the order of steps and the refusal. "Safe to remove" itself **needs a real USB drive**.
- Remembered key: fails for another Windows user (Windows runner) and on another PC (real).
- Approval: read-only app cannot save; one collection's app sees nothing of another; revoked token.
- Upgrade from the previous release, and removal: the memory folder's bytes are unchanged (Windows runner).
- Signature valid on every file (release job). SmartScreen and Smart App Control behaviour: **real PC**.
- No key or memory text in any log.

What the probe showed on macOS, as early evidence only: with an exFAT image forcibly detached during continuous saving, all 425 confirmed saves were present afterwards and the integrity check passed. With the image full, every confirmed save was kept and none was partly written. A disk image is not a USB stick, and macOS is not Windows.

## Risks

- **Cheap USB sticks lie about writes.** No software fixes this. Mitigation: physical tests, honest wording, backup.
- **A lost key loses the memory.** Mitigation: the check at creation, remembered computers, backup.
- **`sqlcipher3` is a small project.** Pin by hash; the file format is SQLCipher's own, so another library can read it.
- **LM Studio's audience is small** and results depend on the model the person picks. Test and name one model.
- **Antivirus tools sometimes flag PyInstaller programs.** Signing helps. Submit false positives.
- **The local connector cannot correct or forget a memory**, and it cuts text at 500 characters without saying so. Neither is in this issue; both will be noticed.

## Decisions (2026-12-22)

1. **Signing certificate (the issue's Q2):** Microsoft Artifact Signing in the company's name. The identity check can take weeks, so it should start well before part 4. Not chosen: an existing certificate, or a bought one with a cloud key service.
2. **Installer code (the issue's Q3):** `desktop/` in this repository. Not chosen: a private repository.
3. **What unlocks a memory:** a generated key. Not chosen: a passphrase, or a copy of the key on the drive.
4. **Remembering the key:** a computer remembers it only if the person ticks a box. Off by default.
5. **First chat app:** LM Studio. Claude Desktop is second.
6. **Release:** none before #68 is done.

## Left to the builder

Message wording, private names, the exact lists of bus types and sync folders, timeouts, how work is queued to the store thread, and the PyInstaller and Inno Setup file details.
