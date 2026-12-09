import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

EXAMPLE_NAMES = [
    "hello_pdm",
    "standalone_guard",
    "handling_contradictions",
    "temporal_recall_demo",
]


def test_typing_extensions_is_declared():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    deps = data["project"]["dependencies"]
    assert any(
        dep.startswith(("typing_extensions", "typing-extensions")) for dep in deps
    )


@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_examples_run_without_warnings(name, tmp_path):
    result = subprocess.run(
        [sys.executable, "-W", "error::DeprecationWarning",
         "-m", f"pdm_memory.examples.{name}"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Warning" not in result.stderr
