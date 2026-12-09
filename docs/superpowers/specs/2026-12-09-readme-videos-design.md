# README videos for the public SDKs — design

Date: 2026-12-09
Status: awaiting approval

## Intent

Make it as easy as possible for a developer who has just found Westfield to go
from "what is this?" to running it on their own computer. Each public SDK README
should show, before anyone installs anything:

1. what the SDK can do (capability clips), and
2. a short step-by-step install: install the package, run an example, see a
   successful result (install clip).

No existing videos are available, so all clips are produced here.

## Goals

- Every public repo README opens with a clip that shows install → run → success.
- `pdm-memory` additionally shows a few capability clips near the top.
- Clips play inline on both GitHub and PyPI (all three packages use
  `readme = "README.md"`, so the README is also the PyPI page).
- Every clip can be re-recorded from a committed script with one command, so
  clips stay true as the SDK changes.

## Non-goals

- Voice-over or narration.
- Recording a real desktop/screen or a person.
- Browser recordings of azus.ai pages (approach C) — may come later, not now.
- Changing what the SDKs do, beyond the `pdm-memory` 0.2.8 fix below.

## Anti-goals (a failure even if it technically works)

- A clip that shows something a user will not see when they run the same
  commands (faked output presented as real, hidden warnings, pre-installed
  state).
- A clip showing an error, traceback or warning on camera.
- Heavy media that makes cloning noticeably slower (keep each GIF ≲ 3 MB).
- Any clip in `ghost-probe` / `noun-probe` that puts the probe's words into the
  repository — not even as pixels in an image. Those repos must hold none of
  the words (see their README and `tests/test_package.py`), and git history is
  permanent.

## Constraints

- GitHub READMEs cannot embed YouTube/Vimeo players; MP4 uploads only play on
  GitHub, not PyPI. → GIFs.
- PyPI does not resolve relative image paths. → README links use absolute
  `https://raw.githubusercontent.com/Westfield-Innovations/<repo>/main/...` URLs,
  which means a GIF shows up only after its commit is on `main`.
- Recording tools (`vhs`, which needs `ffmpeg` and `ttyd`) are installed on the
  recording machine via Homebrew. Nothing is added to the packages' dependencies.
- `ghost-probe` has a test that the README contains its official address,
  creator line, `import ghost_probe`, and the terms sentence; README edits must
  keep these.
- The probes call "the AI you already use" and read their words live from
  azus.ai, so recording a real probe run needs network access and an AI key.

## Approaches considered

- **A. Scripted terminal recordings (VHS tapes) rendered to GIFs committed in
  each repo — chosen.** Reproducible from a script, plays inline on GitHub and
  PyPI. Cost: GIFs add weight to the repo; kept short and small.
- B. MP4s uploaded through GitHub's web editor. Sharper and smaller, but plays
  only on GitHub (bare link on PyPI), needs manual browser upload, not
  reproducible.
- C. Playwright browser recordings of azus.ai tool pages. Useful only where
  there's a web page; may be added on top of A later. Not in scope now.

## Design

### Layout in each repo

```
docs/media/
  tapes/<clip>.tape     # VHS script, committed
  <clip>.gif            # rendered output, committed
  README.md             # how to re-record: `vhs docs/media/tapes/<clip>.tape`
```

### Shared look (all tapes)

Same terminal size, font size, theme and typing speed across every clip so the
set reads as one. Captions are typed shell comments (`# Install from PyPI`)
before each step. Pauses after each result long enough to read it. Target
≤ 30 s per clip.

### `pdm-memory` clips

| Clip | What it shows |
|------|---------------|
| `install` | new empty folder → `python -m venv .venv` → `pip install -q pdm-memory` → `python -m pdm_memory.examples.hello_pdm` → the saved facts and the recall result |
| `guard` | `standalone_guard`: a rule given as a string blocks an action that contradicts it |
| `contradictions` | `handling_contradictions`: a contradicting fact is caught |
| `temporal` | `temporal_recall_demo`: event time and deadline recall |

All four examples run offline with no API key. Their output is 43–108 lines, so
each clip scrolls through the output with pauses on the key parts instead of
showing all of it at once.

README placement: the install clip goes directly under the intro bullets, above
the Table of Contents. The three capability clips go in a new short section
"See it run", right after it, each with a one-line caption. Existing text is not
rewritten.

### `ghost-probe` and `noun-probe` clips

One install clip each: `pip install ghost-word-probe` (resp. the noun-probe
package) → a short Python snippet calling `run(...)` → the report's end with
its credit lines, using a real AI (see below). Placed directly under the intro, above `## Install`.

The clip must not show the probe's words: no `ghost-probe` CLI output and no
`prompt(...)` output on camera.

### Re-recording

`docs/media/README.md` in each repo lists the Homebrew install line and the one
command per clip. Re-recording is manual; no CI job.

### Step 0: `pdm-memory` 0.2.8 (decided)

The published 0.2.7 crashes in a fresh environment: `pdm_memory/memory.py`
imports `typing_extensions`, which `pyproject.toml` does not declare. All
examples fail with `ModuleNotFoundError`. After that, `hello_pdm` prints a
`DeprecationWarning` (it calls `recall(reinforce=True)`).

Before any `pdm-memory` recording:

1. Declare `typing_extensions` in `pyproject.toml` dependencies.
2. Change `hello_pdm` to the non-deprecated call (`recall(...)` without
   `reinforce`, then `Memory.touch()` on the ids used), with the same printed
   story.
3. Check every example used in a clip runs with no warning in a fresh venv.
4. Bump the version to 0.2.8.

Recording happens only after 0.2.8 is on PyPI, so the install clip shows exactly
what a user gets. Publishing to PyPI is done by whoever holds the PyPI release
rights, not as part of this work's code; recording waits on it.

### Probe clips use a real AI (decided)

The probe install clips call `run(...)` with a real AI, not a stand-in.

- The AI is xAI Grok (`grok-4-1-fast-non-reasoning`), called through its
  OpenAI-compatible endpoint with the standard library. The key is the existing
  `XAI_API_KEY` from `companion_api/core/.env`, loaded in the tape's hidden setup
  (not committed, not shown on screen).
- The `my_ai` function shown on screen is a short real call to that provider.
- Before a probe GIF is committed, every frame is reviewed for any of the
  probe's words (the AI's report may quote them). The clip shows only the
  verdict and the credit lines at the end of the report; anything longer is
  cut by what the snippet prints (e.g. the verdict line plus the credit lines),
  not by editing frames. If a take shows any of the words, it is discarded and
  re-recorded; it is never committed, even on a branch.

### Showing the AI's findings (decided, 2026-12-09)

The probe clips may show the last lines of the AI's report (its conclusion),
not only the verdict and credit lines. Every take is checked before commit:
the recording's full screen text (VHS text output, all frames) is compared with
the probe's published words, and any shared run of 5 words fails the take,
which is then discarded. Frames are still reviewed by eye. A browser recording
of the azus.ai tool pages (approach C) was dropped: those pages are static text
of the words with no run or output, so recording them would put the words in
the repo without showing what the probe finds.

### Releases and PyPI (my call)

PyPI shows the README of the last release. The `pdm-memory` 0.2.8 release
carries the fix; its README gets the clips in a follow-up release (0.2.9) once
the GIFs are on `main`, since the absolute GIF URLs only resolve after merge.
The probe READMEs reach PyPI at each probe's next normal release.

### Recording settings (my calls)

- Tapes run Python 3.12 (newest version the classifiers list).
- `PIP_DISABLE_PIP_VERSION_CHECK=1` so pip's update notice stays off camera.
- One pull request per repo, GIFs and README together. Nothing is pushed or
  opened without explicit permission each time.

## Left to the builder

- Exact terminal theme, size, font and typing speed (consistent across clips).
- Which lines of each example's output the clip pauses on.
- GIF compression settings to stay within the size target.
- Exact README caption wording.
