"""Filesystem helpers shared by all language parsers: which dirs/files to visit."""

from __future__ import annotations

import re
from pathlib import Path
import os

SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", "build", "dist", "target",
    ".tox", ".mypy_cache", ".pytest_cache", "site-packages", "vendor", ".next", "out",
}
# Directories that hold tests/tooling rather than the library itself.
NON_LIB_DIRS = {
    "test", "tests", "testing", "__tests__", "benchmark", "benchmarks", "bench", "benches", "scripts",
    "examples", "example", "docs", "doc", "tools", "ci", "e2e", "playground", "3rdparty",
    "third_party", "fixtures", "testdata", "mocks",
}
MAX_FILE_BYTES = 1_500_000

def walk(root: Path, include_tests: bool):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                             and (include_tests or d.lower() not in NON_LIB_DIRS))
        for fn in sorted(filenames):
            yield Path(dirpath) / fn


def read_text(f: Path) -> str | None:
    try:
        if f.stat().st_size > MAX_FILE_BYTES:
            return None
        return f.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None


def is_test_file(name: str) -> bool:
    return bool(re.match(r"(test_.*|.*_test|.*\.test|.*\.spec|.*Test|.*Tests)$", Path(name).stem))
