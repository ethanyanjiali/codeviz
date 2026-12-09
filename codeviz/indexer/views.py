"""Derived views over an index: scoping (which modules belong to a part) and the LLM outline."""

from __future__ import annotations

from .model import group_key

def assign_groups(index: dict, groups: dict[str, list[str]]) -> dict[str, str]:
    """Map module name -> group id by longest matching prefix.

    `groups` is {group_id: [prefix, ...]}; prefixes are group keys such as
    "sglang.srt.managers" or "rust/sglang-server" ("." and "/" are equivalent).
    Modules matching no prefix are left out of the result."""
    norm = lambda s: s.replace(".", "/").strip("/")
    prefixes = sorted(((norm(p), gid) for gid, ps in groups.items() for p in ps if p.strip()),
                      key=lambda x: -len(x[0]))
    out: dict[str, str] = {}
    for name, m in index["modules"].items():
        keys = {norm(group_key(m, len(m["parts"]))), norm(m["path"].rsplit(".", 1)[0])}
        for p, gid in prefixes:
            if any(k == p or k.startswith(p + "/") for k in keys):
                out[name] = gid
                break
    return out


def modules_in_scope(index: dict, prefixes: list[str]) -> set[str]:
    """Names of modules under any of `prefixes` (group keys; "." and "/" equivalent)."""
    return set(assign_groups(index, {"scope": prefixes}))


def outline_for_llm(index: dict, max_chars: int = 180_000, scope: list[str] | None = None) -> str:
    """Compact text outline of the repo, ordered by importance, for prompts.
    With `scope` (group-key prefixes) only modules under them are included."""
    allowed = modules_in_scope(index, scope) if scope else None
    mods = sorted((m for n, m in index["modules"].items() if allowed is None or n in allowed),
                  key=lambda m: (-(m["fan_in"] * 3 + len(m["classes"]) * 2 + m["loc"] / 400
                                   + (15 if m["is_entry"] else 0)), m["name"]))
    lines: list[str] = []
    total = 0
    for i, m in enumerate(mods):
        head = f"## {m['name']}  ({m['path']}, {m['lang']}, {m['loc']} loc, fan-in {m['fan_in']})"
        if m["is_entry"]:
            head += f"  [entry: {', '.join(m['entry_reasons'][:3])}]"
        block = [head]
        if m["doc"]:
            block.append(f"  doc: {m['doc']}")
        for c in m["classes"][:12]:
            meths = ", ".join(x["name"] for x in c["methods"] if not x["name"].startswith("__"))[:300]
            bases = f"({', '.join(c['bases'])})" if c["bases"] else ""
            doc = f": {c['doc'][:120]}" if c["doc"] else ""
            block.append(f"  {c['kind']} {c['name']}{bases} L{c['line']}{doc}"
                         + (f" | methods: {meths}" if meths else ""))
        fns = [f["name"] for f in m["functions"] if not f["name"].startswith("_")][:20]
        if fns:
            block.append(f"  functions: {', '.join(fns)}")
        if m["imports"]:
            block.append(f"  imports: {', '.join(m['imports'][:15])}")
        chunk = "\n".join(block)
        if total + len(chunk) > max_chars:
            lines.append(f"... ({len(mods) - i} lower-ranked modules omitted)")
            break
        lines.append(chunk)
        total += len(chunk)
    return "\n".join(lines)


def folders_of(paths: list[str], limit: int = 8) -> list[dict]:
    """Where the code lives: a few folders covering `paths`, each as deep as its files allow.
    Starts from one group and keeps splitting the biggest group by its next folder level while
    the result stays within `limit`. [{folder, files}], biggest first."""
    dirs = [p.split("/")[:-1] for p in paths]

    def common(group: list[list[str]]) -> list[str]:
        out: list[str] = []
        for segs in zip(*group, strict=False):
            if len(set(segs)) != 1:
                break
            out.append(segs[0])
        return out

    def split(group: list[list[str]]) -> list[list[list[str]]]:
        base = len(common(group))
        parts: dict[str, list[list[str]]] = {}
        for d in group:
            parts.setdefault(d[base] if len(d) > base else "", []).append(d)
        return list(parts.values())

    groups = [dirs] if dirs else []
    while groups:
        groups.sort(key=len, reverse=True)
        for i, g in enumerate(groups):
            sub = split(g)
            # Only split groups that matter (≥10% of the files): small ones stay one folder.
            if len(sub) > 1 and len(g) >= max(10, len(dirs) // 10) and len(groups) - 1 + len(sub) <= limit:
                groups[i:i + 1] = sub
                break
        else:
            break
    groups.sort(key=len, reverse=True)
    return [{"folder": "/".join(common(g)) or ".", "files": len(g)} for g in groups]


def code_highlights(index: dict, scope: list[str] | None = None, limit: int = 8) -> dict:
    """Key code for a part (group-key prefixes in `scope`) or the whole repo, from the static index:
    entry points, most depended-on files, and key types/functions — each with path + line.
    Tolerates indexes saved by older versions (missing fields default to empty)."""
    allowed = modules_in_scope(index, scope) if scope else None
    mods = [m for n, m in index.get("modules", {}).items() if allowed is None or n in allowed]
    g = lambda m, k, d=None: m.get(k, d if d is not None else [])  # noqa: E731

    def entry_rank(m: dict) -> float:
        # Real entry points (servers, CLIs, launchers, __main__.py) before scripts that merely
        # have a __main__ guard; more routes and more importers rank higher.
        rs = g(m, "entry_reasons")
        score = sum(8 if r.startswith(("HTTP route", "defines launch", "__main__.py", "console script")) else
                    5 if r.startswith(("defines main", "fn main", "defines run")) else 1 for r in rs)
        if any(seg in m["path"] for seg in ("test", "bench", "example", "script", "3rdparty", "tools/")):
            score -= 20
        return score + m.get("fan_in", 0) / 5

    entries = sorted((m for m in mods if m.get("is_entry")), key=lambda m: (-entry_rank(m), m["path"]))
    central = sorted((m for m in mods if m.get("fan_in", 0) > 0),
                     key=lambda m: (-m.get("fan_in", 0), -m.get("loc", 0), m["path"]))
    symbols = []
    for m in mods:
        weight = m.get("fan_in", 0) * 3 + (10 if m.get("is_entry") else 0)
        for c in g(m, "classes"):
            if c["name"].startswith("_"):
                continue
            size = c.get("end_line", c["line"]) - c["line"]
            symbols.append({"name": c["name"], "kind": c.get("kind", "class"), "path": m["path"], "line": c["line"],
                            "end_line": c.get("end_line", c["line"]),
                            "doc": c.get("doc", ""), "score": weight + size / 40 + len(c.get("methods", [])) / 2})
        for f in g(m, "functions"):
            if f["name"].startswith("_"):
                continue
            size = f.get("end_line", f["line"]) - f["line"]
            symbols.append({"name": f["name"], "kind": "function", "path": m["path"], "line": f["line"],
                            "end_line": f.get("end_line", f["line"]),
                            "doc": f.get("doc", ""), "score": weight + size / 30})
    symbols.sort(key=lambda s: (-s["score"], s["path"], s["line"]))

    def file_item(m: dict) -> dict:
        return {"path": m["path"], "lang": m.get("lang", ""), "loc": m.get("loc", 0), "fan_in": m.get("fan_in", 0),
                "doc": (m.get("doc") or "")[:160], "reasons": g(m, "entry_reasons")[:3]}

    return {
        "files": len(mods), "loc": sum(m.get("loc", 0) for m in mods),
        "folders": folders_of([m["path"] for m in mods]),
        "entry_points": [file_item(m) for m in entries[:limit]],
        "central_files": [file_item(m) for m in central[:limit]],
        "symbols": [{k: v for k, v in s.items() if k != "score"} | {"doc": s["doc"][:160]} for s in symbols[:limit * 2]],
    }
