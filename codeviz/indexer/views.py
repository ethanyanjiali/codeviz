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
