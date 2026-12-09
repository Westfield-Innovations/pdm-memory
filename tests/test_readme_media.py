"""Every GIF the README links exists in the repository and stays small."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIMIT_BYTES = 3_000_000
PATTERN = re.compile(
    r"https://raw\.githubusercontent\.com/Westfield-Innovations/pdm-memory/main/(docs/media/[^)\s]+\.gif)"
)


def test_readme_media():
    paths = PATTERN.findall((ROOT / "README.md").read_text(encoding="utf-8"))
    assert paths, "README links no GIF"
    for path in paths:
        gif = ROOT / path
        assert gif.is_file(), f"{path} is missing"
        assert gif.stat().st_size <= LIMIT_BYTES, f"{path} is too big"
