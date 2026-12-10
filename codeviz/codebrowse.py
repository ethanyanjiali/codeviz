"""Read-only code browsing for the UI's code viewer (PLAN-0.7 §5, D-025).

    file_owners(index, parts)       -> owner map for file_tree (which diagram part owns each file)
    file_tree(index, owners)        -> {"files": [...], "truncated": bool}
    read_file(index, rel)           -> {"path", "text" | "binary", "lines", "symbols", ...}
    search(index, query, limit)     -> {"hits": [{"path", "line", "text"}], "truncated"}
    definitions(index, name)        -> [{"path", "line", "end_line", "kind", "name"}]
    resolve_names(index, names, scope) -> {name: location} for names mentioned in explanations
    owner_chain(index, path, levels) -> the diagram part owning a file, at every cached level

Everything is confined to the indexed repository (`index["repo"]`); paths that escape it are
refused. Works with indexes written by older versions (missing fields default to empty).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .indexer.fs import SKIP_DIRS

MAX_TREE_FILES = 25_000
MAX_VIEW_BYTES = 1_000_000
MAX_HITS = 200
FILE_EXTS = {"py", "pyi", "rs", "go", "ts", "tsx", "js", "jsx", "mjs", "cjs", "c", "cc", "cpp", "cxx", "h", "hh",
             "hpp", "cu", "cuh", "java", "kt", "scala", "swift", "m", "mm", "rb", "php", "cs", "sh", "proto",
             "md", "rst", "txt", "yaml", "yml", "toml", "json", "ini", "cfg", "cmake", "bzl", "bazel", "sql"}
SEARCH_SECONDS = 15
FALLBACK_FILES = 20_000          # re-scan in Python when ripgrep finds nothing in a folder this small                # budget for one text search (D-030)


class BrowseError(ValueError):
    pass


def _repo(index: dict) -> Path:
    return Path(index["repo"]).resolve()


def safe_path(index: dict, rel: str) -> Path:
    """A path inside the codebase folder, for reading only. Rejects absolute paths, `..` and any
    symlink on the way (the backend runs as the user, so an unconfined read is an arbitrary read;
    D-030)."""
    repo = _repo(index)
    rel = rel or ""
    parts = Path(rel).parts
    if rel.startswith(("/", "\\")) or Path(rel).is_absolute() or ".." in parts:
        raise BrowseError("path escapes the repository")
    p = repo
    for part in parts:
        p = p / part
        if p.is_symlink():
            raise BrowseError("symlinks aren't followed")
    p = p.resolve()
    if p != repo and repo not in p.parents:
        raise BrowseError("path escapes the repository")
    return p


def _by_path(index: dict) -> dict[str, dict]:
    return {m["path"]: m for m in index.get("modules", {}).values()}


def file_tree(index: dict, owners: dict | None = None) -> dict:
    """Every file in the repo (minus VCS/build/dependency folders), annotated from the index:
    lines, language, entry point, and the diagram part that owns it (`owners` from file_owners)."""
    repo, mods, owners = _repo(index), _by_path(index), owners or {}
    files, truncated = [], False
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            if fn.startswith(".") and fn not in (".gitignore", ".env.example"):
                continue
            full = Path(dirpath) / fn
            if full.is_symlink():
                continue
            rel = full.relative_to(repo).as_posix()
            m = mods.get(rel, {})
            try:
                size = full.stat().st_size
            except OSError:
                continue
            files.append({"path": rel, "size": size, "loc": m.get("loc"), "lang": m.get("lang"),
                          "entry": bool(m.get("is_entry")), "part": owner_of(rel, owners) if owners else None})
            if len(files) >= MAX_TREE_FILES:
                truncated = True
                break
        if truncated:
            break
    return {"repo_name": index.get("repo_name", repo.name), "files": files, "truncated": truncated}


def read_file(index: dict, rel: str) -> dict:
    p = safe_path(index, rel)
    if not p.is_file():
        raise BrowseError(f"not a file: {rel}")
    size = p.stat().st_size
    out = {"path": rel, "size": size, "lang": None, "symbols": []}
    m = _by_path(index).get(rel)
    if m:
        out["lang"] = m.get("lang")
        end = lambda x: x.get("end_line", x["line"])  # noqa: E731  (old indexes: single line)
        syms = [{"name": c["name"], "kind": c.get("kind", "class"), "line": c["line"], "end_line": end(c)}
                for c in m.get("classes", [])]
        syms += [{"name": f"{c['name']}.{f['name']}", "kind": "method", "line": f["line"], "end_line": end(f)}
                 for c in m.get("classes", []) for f in c.get("methods", [])]
        syms += [{"name": f["name"], "kind": "function", "line": f["line"], "end_line": end(f)}
                 for f in m.get("functions", [])]
        out["symbols"] = sorted(syms, key=lambda s: s["line"])
    if size > MAX_VIEW_BYTES:
        out["too_large"] = True
        return out
    raw = p.read_bytes()
    if b"\0" in raw[:8000]:
        out["binary"] = True
        return out
    text = raw.decode("utf-8", errors="replace")
    out["text"] = text
    out["lines"] = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
    return out


def search(index: dict, query: str, limit: int = MAX_HITS) -> dict:
    """Literal, case-insensitive text search (ripgrep when installed, else a Python scan)."""
    query = query.strip()
    if len(query) < 2:
        return {"hits": [], "truncated": False}
    repo = _repo(index)
    hits: list[dict] = []
    rg = shutil.which("rg")
    timed_out = False
    if rg:
        # Streamed and budgeted (D-030): stop reading at `limit` hits or SEARCH_SECONDS, whichever
        # comes first, so a huge folder can't hang the request or buffer unbounded output.
        # --no-ignore-parent: ignore files *above* the codebase folder (common in big monorepo
        # checkouts) must not hide the codebase's own files (D-032).
        proc = subprocess.Popen([rg, "--fixed-strings", "--ignore-case", "--line-number", "--no-heading",
                                 "--color=never", "--max-columns=300", "--max-filesize=1M", "--max-count=20",
                                 "--no-ignore-parent", "--", query, "."], cwd=repo, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
        timer = threading.Timer(SEARCH_SECONDS, proc.kill)
        timer.start()
        try:
            for line in proc.stdout:
                parts = line.split(":", 2)
                if len(parts) == 3 and parts[1].isdigit():
                    hits.append({"path": parts[0].removeprefix("./"), "line": int(parts[1]), "text": parts[2].strip()[:300]})
                    if len(hits) > limit:
                        break
        finally:
            timed_out = not timer.is_alive() and proc.poll() is not None and proc.returncode < 0
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        # ripgrep failed (exit 2) or its ignore rules hid everything: scan the indexed files
        # instead (bounded), so search agrees with the file tree (D-032).
        if not hits and not timed_out and (proc.returncode == 2 or len(file_tree(index)["files"]) <= FALLBACK_FILES):
            rg = None
    if not rg:
        needle = query.lower()
        deadline = time.monotonic() + SEARCH_SECONDS
        for f in file_tree(index)["files"]:
            if time.monotonic() > deadline:
                timed_out = True
                break
            if f["size"] > MAX_VIEW_BYTES:
                continue
            try:
                text = (repo / f["path"]).read_text(errors="ignore")
            except OSError:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if needle in line.lower():
                    hits.append({"path": f["path"], "line": i, "text": line.strip()[:300]})
                    if len(hits) > limit:
                        break
            if len(hits) > limit:
                break
    return {"hits": hits[:limit], "truncated": len(hits) > limit or timed_out, "timed_out": timed_out}


def definitions(index: dict, name: str) -> list[dict]:
    """Where the index says `name` (a class, function or method) is defined."""
    name = re.sub(r"[^\w.]", "", name)
    short = name.rsplit(".", 1)[-1]
    out = []
    for m in index.get("modules", {}).values():
        for c in m.get("classes", []):
            if c["name"] == short:
                out.append({"name": c["name"], "kind": c.get("kind", "class"), "path": m["path"], "line": c["line"],
                            "end_line": c.get("end_line", c["line"])})
            for f in c.get("methods", []):
                if f["name"] == short and not short.startswith("__"):
                    out.append({"name": f"{c['name']}.{f['name']}", "kind": "method", "path": m["path"],
                                "line": f["line"], "end_line": f.get("end_line", f["line"])})
        for f in m.get("functions", []):
            if f["name"] == short:
                out.append({"name": f["name"], "kind": "function", "path": m["path"], "line": f["line"],
                            "end_line": f.get("end_line", f["line"])})
    # classes and functions first, then methods; cap to keep the popup usable
    return sorted(out, key=lambda d: (d["kind"] == "method", d["path"], d["line"]))[:30]


def file_owners(index: dict, parts: list[dict]) -> dict[str, str]:
    """path -> id of the diagram part that owns it. Indexed modules are matched by their part's
    packages; other files (docs, configs, …) inherit the owner most common in their folder or
    the nearest folder above."""
    from collections import Counter

    from .indexer import assign_groups

    by_name = assign_groups(index, {p["id"]: p.get("packages", []) for p in parts})
    owners: dict[str, str] = {}
    votes: dict[str, Counter] = {}
    for name, pid in by_name.items():
        path = index["modules"][name]["path"]
        owners[path] = pid
        d = path.rsplit("/", 1)[0] if "/" in path else ""
        votes.setdefault(d, Counter())[pid] += 1
    dir_owner = {d: c.most_common(1)[0][0] for d, c in votes.items()}
    return {"__files__": owners, "__dirs__": dir_owner}  # type: ignore[return-value]


def owner_of(path: str, owners: dict) -> str | None:
    if path in owners["__files__"]:
        return owners["__files__"][path]
    d = path.rsplit("/", 1)[0] if "/" in path else ""
    while True:
        if d in owners["__dirs__"]:
            return owners["__dirs__"][d]
        if not d:
            return None
        d = d.rsplit("/", 1)[0] if "/" in d else ""


_ROUTE = re.compile(r"^(?:(GET|POST|PUT|PATCH|DELETE|WS|WEBSOCKET)\s+)?(/[\w/{}:.<>-]*)$", re.I)


_TABLES: dict[tuple, dict] = {}


def _symbol_table(index: dict) -> dict[str, list]:
    """simple name -> [(module name, module, node, kind, owner class)], cached per index."""
    key = (index.get("repo"), index.get("created"), len(index.get("modules", {})), str(index.get("stats")))
    if key not in _TABLES:
        table: dict[str, list] = {}
        for mname, m in index.get("modules", {}).items():
            for c in m.get("classes", []):
                table.setdefault(c["name"], []).append((mname, m, c, c.get("kind", "class"), None))
                for f in c.get("methods", []):
                    table.setdefault(f["name"], []).append((mname, m, f, "method", c["name"]))
            for f in m.get("functions", []):
                table.setdefault(f["name"], []).append((mname, m, f, "function", None))
        if len(_TABLES) > 8:
            _TABLES.clear()
        _TABLES[key] = table
    return _TABLES[key]


def resolve_names(index: dict, names: list[str], scope: set[str] | None = None) -> dict[str, dict]:
    """Map names mentioned in explanations ("Scheduler", "run_batch()", "Scheduler.run_batch",
    "POST /generate", "managers/scheduler.py") to a code location {path, line, end_line, kind}.
    Prefers definitions inside `scope` (module names of the part being explained), then classes
    and functions over methods, then the shortest path. Unknown names are left out."""
    mods = index.get("modules", {})
    in_scope = (lambda n: n in scope) if scope else (lambda n: True)
    want = {}
    for raw in names[:300]:
        key = raw.strip().strip("`").removesuffix("()").strip()
        if key:
            want[raw] = key
    found: dict[str, dict] = {}
    by_simple = _symbol_table(index)
    paths = {m["path"]: (mname, m) for mname, m in mods.items()}

    def best(cands):
        cands = sorted(cands, key=lambda t: (not in_scope(t[0]), t[3] == "method", len(t[1]["path"])))
        mname, m, node, kind, owner = cands[0]
        return {"path": m["path"], "line": node["line"], "end_line": node.get("end_line", node["line"]),
                "kind": kind, "name": f"{owner}.{node['name']}" if owner else node["name"]}

    route_wanted = {}
    root = str(index.get("repo", "")).rstrip("/") + "/"
    for raw, key in want.items():
        if key.startswith(root):                                   # agents sometimes quote absolute paths
            key = key[len(root):]
        if " " not in key and ("/" in key or key.rsplit(".", 1)[-1].lower() in FILE_EXTS) \
                and "." in key.rsplit("/", 1)[-1]:                 # a file path
            hit = paths.get(key) or min(((mn, m) for p, (mn, m) in paths.items() if p.endswith("/" + key)),
                                        key=lambda t: (not in_scope(t[0]), len(t[1]["path"])), default=None)
            if hit:
                found[raw] = {"path": hit[1]["path"], "line": 1, "end_line": 1, "kind": "file", "name": key}
            else:                                                  # not indexed (docs, configs): on disk?
                try:
                    if safe_path(index, key).is_file():
                        found[raw] = {"path": key, "line": 1, "end_line": 1, "kind": "file", "name": key}
                except (BrowseError, OSError):
                    pass
            continue
        r = _ROUTE.match(key)
        if r and len(r.group(2)) > 1:
            route_wanted[raw] = r.group(2)
            continue
        if "." in key:                                                          # Class.method / pkg.Name
            owner, _, simple = key.rpartition(".")
            owner = owner.rsplit(".", 1)[-1]
            cands = [t for t in by_simple.get(simple, []) if t[4] == owner or (t[4] is None and owner in t[0])]
            if cands:
                found[raw] = best(cands)
            continue
        if re.fullmatch(r"[A-Za-z_]\w{2,}", key) and key in by_simple:
            found[raw] = best(by_simple[key])
    if route_wanted:                       # HTTP routes: where the route string is declared
        scope_paths = {mods[n]["path"] for n in scope} if scope else None
        for raw, route in route_wanted.items():
            hits = [h for h in search(index, f'"{route}"', 40)["hits"] if not scope_paths or h["path"] in scope_paths]
            if not hits:
                hits = [h for h in search(index, f"'{route}'", 40)["hits"] if not scope_paths or h["path"] in scope_paths]
            if hits:
                found[raw] = {"path": hits[0]["path"], "line": hits[0]["line"], "end_line": hits[0]["line"],
                              "kind": "route", "name": route}
    return found


def resolve_locator(index: dict, locator: str, scope: set[str] | None = None) -> dict | None:
    """Verify an LLM-written code locator (D-029) against the index and return its location
    {path, line, end_line, kind, name}, or None if it doesn't name real code. Accepts
    "<module>:<Symbol>", "<module>:<Class.method>", "<file path>:<Symbol>", a module name or a
    file path; anything else falls back to name lookup (preferring `scope`)."""
    loc = (locator or "").strip().strip("`").removesuffix("()").strip()
    if not loc:
        return None
    mods = index.get("modules", {})
    head, sep, sym = loc.partition(":")
    head, sym = head.strip(), sym.strip().removesuffix("()")
    mname = head if head in mods else next((n for n, m in mods.items() if m["path"] == head), None)
    if mname is None and head and "/" in head:
        mname = min((n for n, m in mods.items() if m["path"].endswith("/" + head)),
                    key=lambda n: len(mods[n]["path"]), default=None)
    if mname is not None:
        m = mods[mname]
        if not sym:
            return {"path": m["path"], "line": 1, "end_line": 1, "kind": "file", "name": m["path"]}
        owner, _, simple = sym.rpartition(".")
        owner = owner.rsplit(".", 1)[-1] if owner else None
        cands = [t for t in _symbol_table(index).get(simple, [])
                 if t[0] == mname and (owner is None or t[4] == owner)]
        if cands:
            cands.sort(key=lambda t: t[3] == "method")
            _, mm, node, kind, own = cands[0]
            return {"path": mm["path"], "line": node["line"], "end_line": node.get("end_line", node["line"]),
                    "kind": kind, "name": f"{own}.{node['name']}" if own else node["name"]}
        # wrong module but a real symbol: fall through to name lookup
    target = sym if sep else loc
    return resolve_names(index, [target], scope).get(target) if target else None


def code_refs(index: dict, level: dict, scope_of) -> tuple[dict, dict]:
    """Resolve every locator in a generated level (D-029). Returns (level with unverifiable
    key_code entries removed, {locator: location}). `scope_of(part)` gives a part's module names.
    Interfaces whose locator doesn't resolve keep it; the UI falls back to name lookup."""
    refs: dict[str, dict] = {}
    for part in level.get("parts", []):
        ex = part.get("explain") or {}
        scope = scope_of(part) or None
        for item in ex.get("interfaces", []):
            code = item.get("code") or ""
            if code and code not in refs:
                hit = resolve_locator(index, code, scope)
                if hit:
                    refs[code] = hit
        kept = []
        for item in ex.get("key_code", []) or []:
            code = item.get("code") or ""
            hit = refs.get(code) or resolve_locator(index, code, scope)
            if hit:
                refs[code] = hit
                kept.append(item)
        if "key_code" in ex:
            ex["key_code"] = kept[:4]
    return level, refs


def owner_chain(index: dict, path: str, levels: dict[str, dict]) -> list[dict]:
    """Which diagram part owns file `path`, at every cached level: [{level, id, name, kind}] from the
    top level down (stops where no part claims it or the next level isn't generated).
    `levels` maps level path -> stored level result."""
    chain, level_path = [], ""
    while level_path in levels:
        parts = levels[level_path].get("parts", [])
        pid = owner_of(path, file_owners(index, parts)) if parts else None
        part = next((p for p in parts if p["id"] == pid), None)
        if not part:
            break
        chain.append({"level": level_path, "id": part["id"], "name": part["name"], "kind": part.get("kind", "")})
        level_path = f"{level_path}/{part['id']}".strip("/")
    return chain
