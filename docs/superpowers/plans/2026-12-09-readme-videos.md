# README Videos for the Public SDKs — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix `pdm-memory` so it installs and runs cleanly from PyPI, then add scripted terminal-recording GIFs (install + capability) to the READMEs of `pdm-memory`, `ghost-probe` and `noun-probe`.

**Architecture:** Each clip is a VHS `.tape` script committed next to the GIF it renders, under `docs/media/` in each repo. All tapes `Source` one shared `settings.tape` per repo so the set looks alike. READMEs link GIFs by absolute `raw.githubusercontent.com/.../main/...` URL so they also render on PyPI. A small test per repo pins that every linked GIF exists and stays under the size limit.

**Tech Stack:** VHS (charmbracelet; pulls in `ffmpeg`, `ttyd`) via Homebrew, Python 3.12 (Homebrew `python@3.12`), pytest (pdm-memory), unittest (probes), xAI Grok via `urllib` (stdlib) for the probe clips' real AI.

**Spec:** `docs/superpowers/specs/2026-12-09-readme-videos-design.md` (in `pdm-memory`)

## Global Constraints

- No voice-over, no desktop/screen capture, no browser recordings.
- Each GIF ≲ 3 MB; each clip ≤ 30 s target.
- README GIF URLs: `https://raw.githubusercontent.com/Westfield-Innovations/<repo>/main/docs/media/<clip>.gif`.
- Tapes run Python 3.12 and set `PIP_DISABLE_PIP_VERSION_CHECK=1`.
- No error, traceback or warning on camera; no output a user would not get from the same commands.
- `ghost-probe` / `noun-probe`: no probe words in the repo, not even as pixels. No CLI output, no `prompt(...)` output on camera. Every frame reviewed before commit; a bad take is deleted, never committed on any branch.
- AI key read from the environment by the tape; never typed, shown or committed.
- `ghost-probe` README must keep: its official address, creator line, `import ghost_probe`, and "terms published at https://azus.ai/tools/ghost-probe/" (`tests/test_package.py`).
- Commits: `type: subject`, imperative, < 72 chars, no Claude attribution, add files by name, commit after each task. Never push or open a PR without explicit permission for that specific push/PR.
- Branches: `{type}/{imperative-summary}`, no ticket numbers.

## Review Focus

1. **Fresh environment install** — `pip install pdm-memory` into an empty venv must run every recorded example with exit 0 and no warnings (Task 1, `test_examples_run_without_warnings`).
2. **Missing runtime dependency** — any core import not declared in `pyproject.toml` crashes for users; at least `typing_extensions` must be declared (Task 1, `test_typing_extensions_is_declared`).
3. **README links a GIF that isn't in the repo or is too big** — a broken image on GitHub/PyPI (Tasks 2, 4, 5, `test_readme_media`).
4. **AI's report quotes the probe's words** — the snippet prints only verdict/credit lines; the frame review gate catches the rest (Tasks 4, 5, step "Review every frame").
5. **Key or network missing at record time** — the tape must fail before rendering, not record an error (Tasks 4, 5: the snippet checks the env var first and the tape is re-run, never committed with an error frame).

---

### Task 1: `pdm-memory` 0.2.8 — declare dependency, clean example

Repo `pdm-memory`, new branch `fix/declare-typing-extensions` off `origin/main`.

**Files:**
- Modify: `pyproject.toml` (dependencies; `version` line 7)
- Modify: `pdm_memory/__init__.py:67` (`__version__`)
- Modify: `pdm_memory/examples/hello_pdm.py:111`
- Create: `tests/test_examples_clean.py`

**Interfaces:**
- Produces: published `pdm-memory==0.2.8` whose examples `hello_pdm`, `standalone_guard`, `handling_contradictions`, `temporal_recall_demo` run with no warnings. Tasks 2–3 record against it.

- [ ] **Step 1: Write the failing tests** in `tests/test_examples_clean.py`:
  - `test_typing_extensions_is_declared`: parse `pyproject.toml` with `tomllib`; assert some entry of `project.dependencies` starts with `typing_extensions` or `typing-extensions`.
  - `test_examples_run_without_warnings` (parametrized over the four example module names): run `sys.executable -W error::DeprecationWarning -m pdm_memory.examples.<name>` in a subprocess with `cwd` a `tmp_path`; assert `returncode == 0` and `"Warning" not in stderr`.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_examples_clean.py` — expect `test_typing_extensions_is_declared` and the `hello_pdm` case to FAIL.
- [ ] **Step 3: Fix.** Add `"typing_extensions>=4.0"` to `dependencies`. In `hello_pdm.py`, call `mem.recall(query, k=3, search_cost=0.55)` and then `mem.touch([h.id for h in hits])`; the printed output stays the same.
- [ ] **Step 4: Run** the new tests, then the full suite `.venv/bin/pytest` — expect all PASS.
- [ ] **Step 5: Fresh-venv check.** `python3.12 -m venv $TMP/v && $TMP/v/bin/pip install -q . && $TMP/v/bin/python -m pdm_memory.examples.hello_pdm` — expect output with no traceback, no warning.
- [ ] **Step 6: Bump** `version` and `__version__` to `0.2.8`.
- [ ] **Step 7: Commit**
  ```bash
  git add pyproject.toml pdm_memory/__init__.py pdm_memory/examples/hello_pdm.py tests/test_examples_clean.py
  git commit -m "fix: declare typing_extensions and drop deprecated recall call"
  ```
- [ ] **Step 8: STOP — hand off.** Ask the user for permission to push and open a PR. Recording waits until 0.2.8 is merged and published to PyPI by whoever holds release rights. Confirm with `pip index versions pdm-memory` showing `0.2.8`.

### Task 2: Recording kit + `pdm-memory` install clip

Repo `pdm-memory`, branch `docs/add-readme-videos` rebased on `origin/main` after 0.2.8 is merged.

**Files:**
- Create: `docs/media/tapes/settings.tape`, `docs/media/tapes/install.tape`, `docs/media/install.gif`, `docs/media/README.md`
- Create: `tests/test_readme_media.py`
- Modify: `README.md` (between the intro bullets and `## Table of Contents`)

**Interfaces:**
- Produces: `settings.tape` (shared `Set` lines: shell, font size, width/height, theme, typing speed, `Env PIP_DISABLE_PIP_VERSION_CHECK "1"`), sourced by every later tape with `Source docs/media/tapes/settings.tape`. Probes copy it unchanged.
- Produces: `test_readme_media` pattern reused in Tasks 4–5.

- [ ] **Step 1: Install tools.** `brew install vhs python@3.12` — `vhs --version` and `python3.12 --version` print versions.
- [ ] **Step 2: Write the failing test** `tests/test_readme_media.py::test_readme_media`: find every `https://raw.githubusercontent.com/Westfield-Innovations/pdm-memory/main/(docs/media/[^)\s]+\.gif)` in `README.md`; assert at least one match, each local path exists, each is ≤ 3_000_000 bytes.
- [ ] **Step 3: Run** `.venv/bin/pytest tests/test_readme_media.py` — expect FAIL (no matches).
- [ ] **Step 4: Write `settings.tape` and `install.tape`.** `install.tape`: `Output docs/media/install.gif`; `Hide` → `cd "$(mktemp -d)"` + `clear` → `Show`; typed: `# Install PDM from PyPI`, `python3.12 -m venv .venv && source .venv/bin/activate`, `pip install -q pdm-memory`, `# Run the hello-world example`, `python -m pdm_memory.examples.hello_pdm`; `Sleep` on the facts table and on the "Most resonant" line.
- [ ] **Step 5: Render and check.** `vhs docs/media/tapes/install.tape`. Extract frames (`ffmpeg -i docs/media/install.gif -vf fps=1 $SCRATCH/f%03d.png`) and look at them: no warning, no traceback, shows `0.2.8` installed, readable. Size ≤ 3 MB, length ≤ ~30 s (tune `Sleep`/typing speed/scrolling if not).
- [ ] **Step 6: README.** Insert the GIF (absolute URL) under the intro bullets with a one-line caption: install from PyPI and run the first example in under a minute. No other README text changes.
- [ ] **Step 7: `docs/media/README.md`:** the `brew install vhs python@3.12` line and `vhs docs/media/tapes/<clip>.tape` per clip, run from the repo root.
- [ ] **Step 8: Run** `.venv/bin/pytest tests/test_readme_media.py` — PASS.
- [ ] **Step 9: Commit**
  ```bash
  git add docs/media/tapes/settings.tape docs/media/tapes/install.tape docs/media/install.gif docs/media/README.md tests/test_readme_media.py README.md
  git commit -m "docs: add install clip to README"
  ```

### Task 3: `pdm-memory` capability clips + 0.2.9 bump

Same branch.

**Files:**
- Create: `docs/media/tapes/{guard,contradictions,temporal}.tape`, `docs/media/{guard,contradictions,temporal}.gif`
- Modify: `README.md` (new `## See it run` section directly after the install clip), `docs/media/README.md`, `pyproject.toml`, `pdm_memory/__init__.py`

**Interfaces:**
- Consumes: `settings.tape`, `test_readme_media` from Task 2.

- [ ] **Step 1: Write the three tapes.** Each: `Source` settings, `Hide` setup into a temp dir with a venv that has `pdm-memory==0.2.8`, `Show`, one caption comment, then `python -m pdm_memory.examples.<standalone_guard | handling_contradictions | temporal_recall_demo>`. Pause on the key moment: the blocked action (guard), the caught contradiction (contradictions), the event/deadline recall (temporal). Output is 43–108 lines; scroll with pauses rather than show everything.
- [ ] **Step 2: Render and check** each as in Task 2 Step 5 (frames, size, length).
- [ ] **Step 3: README.** `## See it run` with the three GIFs, a one-line caption each, absolute URLs. Add the three tapes to `docs/media/README.md`.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/test_readme_media.py` — PASS (now 4 GIFs).
- [ ] **Step 5: Bump** to `0.2.9` (`pyproject.toml`, `__init__.py`) so PyPI picks up the new README once released.
- [ ] **Step 6: Commit** (two commits: clips + README, then the bump)
  ```bash
  git add docs/media/tapes/guard.tape docs/media/tapes/contradictions.tape docs/media/tapes/temporal.tape docs/media/guard.gif docs/media/contradictions.gif docs/media/temporal.gif docs/media/README.md README.md
  git commit -m "docs: add capability clips to README"
  git add pyproject.toml pdm_memory/__init__.py
  git commit -m "chore: bump pdm-memory to 0.2.9"
  ```
- [ ] **Step 7: STOP — ask** for permission to push and open the PR.

### Task 4: `ghost-probe` install clip (real AI)

Repo `ghost-probe`, branch `docs/add-readme-video`. Prerequisite: `XAI_API_KEY` in `/Users/admin/Azus/companion_api/core/.env` (Step 1 checks only that it is non-empty; never print it).

**Files:**
- Create: `docs/media/tapes/settings.tape` (copy of Task 2's), `docs/media/tapes/install.tape`, `docs/media/install.gif`, `docs/media/README.md`
- Create: `tests/test_readme_media.py` (unittest; same assertions as Task 2 with `ghost-probe` in the URL)
- Modify: `README.md` (between the intro paragraphs and `## Install`)

**Interfaces:**
- Consumes: `settings.tape`, `test_readme_media` pattern.

- [ ] **Step 1:** check `XAI_API_KEY` in that `.env` is non-empty (print its length only) — if empty, stop and ask the user.
- [ ] **Step 2: Write the failing test**, run `python3 -m unittest tests.test_readme_media` — FAIL.
- [ ] **Step 3: Write `install.tape`.** Hidden setup: temp dir, venv, `export XAI_API_KEY=...` read from that `.env` (inside `Hide`), `clear`. Shown: `pip install -q ghost-word-probe`, then a short typed `demo.py` (via heredoc) that: defines `my_ai(text)` POSTing to `https://api.x.ai/v1/chat/completions` with `urllib.request`, model `grok-4-1-fast-non-reasoning`, key from `os.environ["XAI_API_KEY"]`; runs `ghost_probe.run(subject=..., boundary=..., ask=my_ai)` on a harmless sample word; prints **only** the line matching `\b(GHOST|REAL|SPLIT)\b` and the last 4 lines (credit). Then `python demo.py`.
- [ ] **Step 4: Render.** `vhs docs/media/tapes/install.tape`.
- [ ] **Step 5: Review every frame.** Extract all frames (`fps=2`) and read each: nothing but the commands, `demo.py`, the verdict line and the credit lines. Any probe text, any error, or the key → `rm docs/media/install.gif`, adjust, re-render. Never `git add` an unreviewed GIF.
- [ ] **Step 6: README + `docs/media/README.md`** (note the key requirement). The lines `tests/test_package.py` requires stay.
- [ ] **Step 7: Run** `python3 -m unittest discover tests` — all PASS.
- [ ] **Step 8: Commit**
  ```bash
  git add docs/media/tapes/settings.tape docs/media/tapes/install.tape docs/media/install.gif docs/media/README.md tests/test_readme_media.py README.md
  git commit -m "docs: add install clip to README"
  ```
- [ ] **Step 9: STOP — ask** for permission to push and open the PR.

### Task 5: `noun-probe` install clip (real AI)

Repo `noun-probe`, branch `docs/add-readme-video`. Same as Task 4 with these differences:

- `pip install -q noun-probe`; `noun_probe.run(document=..., mode="AUDIT", boundary=..., ask=my_ai)` on a short harmless sample paragraph.
- The Noun Probe has no single verdict word: `demo.py` prints the mode, the number of report lines, and the last 4 lines (credit) only.
- Test URL uses `noun-probe`. README insert goes between the intro and `## Install`.
- Same frame-review gate, same commit message, same STOP.
