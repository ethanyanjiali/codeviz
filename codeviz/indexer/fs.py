"""Filesystem helpers shared by all language parsers: which dirs/files to visit."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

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

class BudgetExceeded(Exception):
    pass


@dataclass
class Budget:
    """Caps a scan (D-030): directory entries visited and wall time. `progress` gets a line every
    `every` entries — the job's emit, which also raises if the user cancelled."""
    max_entries: int = 1_000_000
    seconds: float = 1200
    progress: Callable[[str], None] | None = None
    every: int = 5000
    seen: int = field(default=0, init=False)

    def __post_init__(self):
        self.deadline = time.monotonic() + self.seconds

    def tick(self, n: int = 1) -> None:
        before, self.seen = self.seen, self.seen + n
        if self.seen > self.max_entries:
            raise BudgetExceeded(f"more than {self.max_entries:,} files")
        if time.monotonic() > self.deadline:
            raise BudgetExceeded(f"scanning took longer than {int(self.seconds)} s")
        if self.progress and before // self.every != self.seen // self.every:
            self.progress(f"Scanned {self.seen:,} files…")


BUDGET: ContextVar[Budget | None] = ContextVar("codeviz_scan_budget", default=None)


def tick(n: int = 1) -> None:
    b = BUDGET.get()
    if b:
        b.tick(n)


def walk(root: Path, include_tests: bool):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                             and (include_tests or d.lower() not in NON_LIB_DIRS))
        tick(len(filenames) + 1)
        for fn in sorted(filenames):
            f = Path(dirpath) / fn
            if not f.is_symlink():          # never read through symlinks (D-030)
                yield f


def vcs_revision(path: Path, timeout: float = 10) -> dict | None:
    """The checked-out revision of the repo containing `path`: git, Sapling or Mercurial
    (whichever answers first). None if it isn't under version control or the tool is missing."""
    probes = [("git", ["git", "rev-parse", "HEAD"]), ("sapling", ["sl", "whereami"]),
              ("hg", ["hg", "id", "-i", "--debug"])]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "HGPLAIN": "1", "SL_AUTOMATION": "1"}
    for vcs, cmd in probes:
        try:
            r = subprocess.run(cmd, cwd=path, capture_output=True, text=True, timeout=timeout, env=env)
        except (OSError, subprocess.TimeoutExpired):
            continue
        rev = r.stdout.strip().split()[0] if r.returncode == 0 and r.stdout.strip() else ""
        if re.fullmatch(r"[0-9a-f]{12,64}\+?", rev):
            return {"vcs": vcs, "id": rev}
    # A codebase copied to a dev box by the desktop app (D-034) has no VCS metadata, only a note
    # of what it was copied from.
    try:
        note = json.loads((Path(path) / ".codeviz-source.json").read_text())
        if re.fullmatch(r"[0-9a-f]{12,64}\+?", str(note.get("revision", ""))):
            return {"vcs": "copy", "id": note["revision"], "origin": str(note.get("origin", ""))[:300]}
    except (OSError, ValueError, AttributeError):
        pass
    return None


def read_text(f: Path) -> str | None:
    try:
        if f.stat().st_size > MAX_FILE_BYTES:
            return None
        return f.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None


def is_test_file(name: str) -> bool:
    return bool(re.match(r"(test_.*|.*_test|.*\.test|.*\.spec|.*Test|.*Tests)$", Path(name).stem))
