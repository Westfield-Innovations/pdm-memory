# Re-recording the README clips

The clips are scripted terminal recordings made with [VHS](https://github.com/charmbracelet/vhs).

Install the tools once (macOS):

```
brew install vhs python@3.12
```

Re-record from the repository root:

```
vhs docs/media/tapes/install.tape         # install from PyPI, run hello_pdm
vhs docs/media/tapes/guard.tape           # standalone_guard
vhs docs/media/tapes/contradictions.tape  # handling_contradictions
vhs docs/media/tapes/temporal.tape        # temporal_recall_demo
```

Each tape installs `pdm-memory` from PyPI into a throwaway virtual environment, so a clip always shows the published release. Record only after the release you want to show is on PyPI. The examples run offline and need no API key.

Before committing a GIF, look at every frame: no warning, traceback or error output, and the installed version is the one you meant to show. Keep each GIF under 3 MB.
