"""Orchestrates indexing: chooses files, dispatches to language parsers,
resolves imports, and assembles the index dict (the JSON contract)."""

from __future__ import annotations

import hashlib
from dataclasses import asdict
from pathlib import Path

from . import python_lang, regex_langs
from ..errors import UserError
from .fs import BUDGET, Budget, BudgetExceeded, SKIP_DIRS, is_test_file, read_text, vcs_revision, walk
from .model import ModuleInfo
from .regex_langs import LANG_BY_EXT


# Bump whenever indexing rules change in a way that finds different code (D-037), so existing
# indexes are flagged as outdated and re-indexed. 1 = before D-036 (field absent), 2 = D-036.
INDEXER_VERSION = 2

def analyze_repo(repo_path: str, include_tests: bool = False,
                 include: list[str] | None = None, languages: list[str] | None = None,
                 budget: Budget | None = None) -> dict:
    """Index a repository within a scan budget (D-030; default: generous). See _analyze."""
    budget = budget or Budget()
    token = BUDGET.set(budget)
    try:
        return _analyze(repo_path, include_tests, include, languages)
    except BudgetExceeded as e:
        root = Path(repo_path).expanduser()
        subs = sorted(d.name for d in root.iterdir()
                      if d.is_dir() and not d.is_symlink() and not d.name.startswith(".") and d.name not in SKIP_DIRS)[:40]
        raise UserError("This folder is too large to index",
                        f"Scanning stopped: {e}. Open a narrower folder instead"
                        + (": " + ", ".join(f"`{root / s}`" for s in subs[:12]) + ("…" if len(subs) > 12 else "") if subs else "."),
                        detail="\n".join(str(root / s) for s in subs), kind="too_large") from None
    finally:
        BUDGET.reset(token)


def _analyze(repo_path: str, include_tests: bool = False,
             include: list[str] | None = None, languages: list[str] | None = None) -> dict:
    """Index a repository.

    include: optional list of Python top-level package names and/or repo-relative
             path prefixes to restrict analysis to. Default: the main Python
             package(s) plus all non-Python source outside test/tooling dirs.
    languages: optional list of language names to include (see LANG_BY_EXT).
    """
    repo = Path(repo_path).expanduser().resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Not a directory: {repo}")
    include = [i.strip().strip("/") for i in (include or []) if i.strip()]

    def path_included(rel: str) -> bool:
        return not include or any(rel == p or rel.startswith(p + "/") for p in include)

    modules: dict[str, ModuleInfo] = {}
    py_raw: dict[str, list[str]] = {}
    other_raw: dict[str, list[tuple[str, str]]] = {}

    # ---- Python packages
    py_candidates: dict[tuple[Path, str], int] = {}
    if not languages or "python" in languages:
        for root in python_lang.package_roots(repo, include_tests):
            for d in sorted(root.iterdir()):
                # When the codebase folder is itself a package, its root is the folder above:
                # take only the codebase, never its siblings outside the folder (D-036).
                if not (d == repo or repo in d.parents):
                    continue
                if d.is_dir() and (d / "__init__.py").exists():
                    py_candidates[(root, d.name)] = python_lang.approx_loc(d, include_tests)
    if include:
        chosen = {k for k in py_candidates
                  if k[1] in include or path_included(str((k[0] / k[1]).relative_to(repo)))}
    else:
        # Every package inside the codebase (D-036). The old "at least 15% of the biggest package"
        # rule silently dropped real sibling packages (small shared layers, helper ops).
        chosen = set(py_candidates)
    for root, pkg in sorted(chosen):
        for f in walk(root / pkg, include_tests):
            if f.suffix != ".py" or (not include_tests and is_test_file(f.name)):
                continue
            text = read_text(f)
            if text is None:
                continue
            rel = f.relative_to(root)
            parts = list(rel.with_suffix("").parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            name = ".".join(parts)
            mi, imps = python_lang.parse(f, repo, name, text)
            modules[name] = mi
            py_raw[name] = imps

    # ---- Python files outside any package (D-036): Buck/Bazel-style trees without __init__.py,
    # namespace packages, loose modules. Named by their path from the codebase root.
    if not languages or "python" in languages:
        covered = [root / pkg for root, pkg in chosen]
        for f in walk(repo, include_tests):
            if f.suffix != ".py" or (not include_tests and is_test_file(f.name)):
                continue
            if any(c == f.parent or c in f.parents for c in covered):
                continue
            rel = str(f.relative_to(repo))
            if not path_included(rel):
                continue
            parts = list(f.relative_to(repo).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            if not parts or not all(p.isidentifier() for p in parts):
                continue
            name = ".".join(parts)
            if name in modules:
                continue
            text = read_text(f)
            if text is None:
                continue
            mi, imps = python_lang.parse(f, repo, name, text)
            modules[name] = mi
            py_raw[name] = imps

    # ---- Other languages
    for f in walk(repo, include_tests):
        lang = LANG_BY_EXT.get(f.suffix.lower())
        if not lang or lang == "python" or (languages and lang not in languages):
            continue
        rel = str(f.relative_to(repo))
        if not path_included(rel) or (not include_tests and is_test_file(f.name)):
            continue
        text = read_text(f)
        if text is None:
            continue
        mi, raw = regex_langs.parse(f, repo, lang, text)
        # Non-Python sources inside a Python package (e.g. CUDA kernels) group with it.
        owner = next((root for root, pkg in chosen if root / pkg in f.parents), None)
        if owner is not None:
            mi.parts = list(f.relative_to(owner).parts)
            mi.ns = "py"
        modules[mi.name] = mi
        other_raw[mi.name] = raw

    python_lang.resolve(modules, py_raw)
    regex_langs.resolve(repo, modules, other_raw)

    for m in modules.values():
        m.entry_reasons = list(dict.fromkeys(m.entry_reasons))[:6]
        m.is_entry = bool(m.entry_reasons)

    fan_in: dict[str, int] = {n: 0 for n in modules}
    for m in modules.values():
        for t in m.imports:
            fan_in[t] = fan_in.get(t, 0) + 1

    langs: dict[str, int] = {}
    for m in modules.values():
        langs[m.lang] = langs.get(m.lang, 0) + m.loc

    # Identity includes the VCS revision (D-030): same paths + line counts at a new commit is new code.
    revision = vcs_revision(repo)
    fingerprint = hashlib.sha1(("\n".join(
        f"{m.path}:{m.loc}" for m in sorted(modules.values(), key=lambda m: m.path))
        + f"\nrev:{(revision or {}).get('id', '')}").encode()).hexdigest()[:12]

    return {
        "repo": str(repo),
        "repo_name": repo.name,
        "indexer_version": INDEXER_VERSION,    # D-037: older/missing = re-index to pick up indexer fixes
        "fingerprint": fingerprint,
        "revision": revision,                 # {"vcs", "id"} or None (D-030)
        "options": {"include_tests": include_tests, "include": include, "languages": languages},
        "python_packages": sorted({p for _, p in chosen}),
        "available_python_packages": sorted({p for _, p in py_candidates}),
        "languages": dict(sorted(langs.items(), key=lambda kv: -kv[1])),
        "stats": {
            "modules": len(modules),
            "loc": sum(m.loc for m in modules.values()),
            "classes": sum(len(m.classes) for m in modules.values()),
            "functions": sum(len(m.functions) for m in modules.values()),
            "entry_points": sum(1 for m in modules.values() if m.is_entry),
            "parse_errors": sum(1 for m in modules.values() if m.parse_error),
        },
        "modules": {n: {**asdict(m), "fan_in": fan_in.get(n, 0)} for n, m in sorted(modules.items())},
    }
