"""No tracked file holds an em dash (U+2014): AGENTS.md asks for ' - ', commas or parentheses instead."""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EM_DASH = "\u2014"


def _tracked_files() -> list[Path]:
    if shutil.which("git") is None or not (REPO_ROOT / ".git").exists():
        pytest.skip("needs a git checkout to list the tracked files")
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, check=True
    ).stdout.decode("utf-8")
    return [REPO_ROOT / name for name in out.split("\0") if name]


def test_no_tracked_file_holds_an_em_dash():
    found = []
    for path in _tracked_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue  # images and other binary files, or a file deleted but not yet staged
        for number, line in enumerate(text.splitlines(), 1):
            if EM_DASH in line:
                found.append(f"{path.relative_to(REPO_ROOT)}:{number}")
    assert not found, f"em dashes (use ' - ', commas or parentheses): {found}"
