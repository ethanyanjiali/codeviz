"""Resolve a user-supplied source (local path or git URL) to a local directory.

Git URLs are shallow-cloned into the clone dir (default ./repos). Cloned code is
only ever read by the indexer — never imported, built or executed.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Callable

GIT_URL = re.compile(r"^(https://|ssh://|git@)[\w.@:/~+-]+?(\.git)?/?$")


def is_git_url(source: str) -> bool:
    return bool(GIT_URL.match(source.strip()))


def clone_name(url: str) -> str:
    name = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    name = re.sub(r"\.git$", "", name)
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name) or "repo"


def resolve_source(source: str, clone_dir: str | Path, emit: Callable[[str], None] = print,
                   update: bool = False) -> Path:
    source = source.strip()
    if is_git_url(source):
        dest = Path(clone_dir) / clone_name(source)
        if dest.exists():
            if update:
                emit(f"Updating existing clone {dest} …")
                subprocess.run(["git", "-C", str(dest), "pull", "--ff-only", "--depth", "1"],
                               check=False, capture_output=True, text=True, timeout=600)
            else:
                emit(f"Using existing clone {dest}")
            return dest.resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        emit(f"Cloning {source} (shallow) …")
        r = subprocess.run(["git", "clone", "--depth", "1", "--", source, str(dest)],
                           capture_output=True, text=True, timeout=1800)
        if r.returncode != 0:
            raise RuntimeError(f"git clone failed: {r.stderr.strip()[-500:]}")
        return dest.resolve()
    p = Path(source).expanduser()
    if not p.is_dir():
        raise FileNotFoundError(f"Not a directory or git URL: {source}")
    return p.resolve()
