"""Knowledge API for other assistants (D-038): what Codeviz knows about a codebase, in a form an
LLM can use directly — e.g. a knowledge-management app's chat planning a new project, or any MCP
client.

Pure functions over the store (no HTTP, no LLM): each returns structured JSON plus a `markdown`
rendering of the same facts. Summaries come from the saved diagrams (instant, no AI cost);
`server.py` adds the one expensive operation, `ask` (the chat agent reads the code), and the
cheap exact lookups (search / read / symbols) from `codebrowse`.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

from .indexer import INDEXER_VERSION, level_coverage, modules_in_scope
from .indexer.views import folders_of

README_CHARS = 1600
READ_MAX_LINES = 400


def _readme_gist(repo: Path) -> str:
    for name in ("README.md", "README.rst", "README.txt", "README"):
        f = repo / name
        if f.is_file():
            text = f.read_text(errors="replace")
            text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
            text = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", "", text)   # linked badges
            text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)                 # images
            text = re.sub(r"<[^>]+>", "", text)                               # HTML tags (logos, centred blocks)
            text = html.unescape(text)
            kept = []
            for line in text.splitlines():
                bare = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line).strip(" |·-*")
                if line.strip() and not bare:                                 # a line of only links/badges
                    continue
                kept.append(line.rstrip())
            # drop navigation rows left by stripped links ("Docs | Cookbook | Blog"): runs of 3+ tiny lines
            short = [bool(ln.strip()) and len(ln.split()) <= 3 and not re.search(r"[.:!?]$", ln.strip(" |"))
                     and not ln.lstrip().startswith("#") for ln in kept]
            drop, i = set(), 0
            while i < len(kept):
                j = i
                while j < len(kept) and short[j]:
                    j += 1
                if j - i >= 3:
                    drop.update(range(i, j))
                i = max(j, i + 1)
            text = "\n".join(ln for k, ln in enumerate(kept) if k not in drop)
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            return text[:README_CHARS] + ("…" if len(text) > README_CHARS else "")
    return ""


def _part_json(p: dict, has_detail: bool) -> dict:
    ex = p.get("explain") or {}
    return {"id": p["id"], "name": p["name"], "tagline": p.get("tagline", ""), "kind": p.get("kind", ""),
            "what": ex.get("what", []), "key_terms": ex.get("key_terms", []),
            "interfaces": [{k: i.get(k, "") for k in ("name", "kind", "description", "code")} for i in ex.get("interfaces", [])],
            "key_code": [{k: c.get(k, "") for k in ("name", "code", "why")} for c in ex.get("key_code", [])],
            "packages": p.get("packages", []), "can_dive": bool(p.get("can_dive")), "has_detail": has_detail}


def card(store, rid: str) -> dict:
    """One line per codebase for a catalog."""
    meta, index = store.meta(rid), store.index(rid)
    top = store.get_level(rid, "")
    parts = top["result"]["parts"] if top else []
    return {"id": rid, "name": index["repo_name"], "path": index["repo"],
            "files": index["stats"]["modules"], "lines": index["stats"]["loc"],
            "languages": list(index.get("languages", {}))[:5],
            "revision": (index.get("revision") or {}).get("id"), "indexed_at": meta.get("indexed_at"),
            "indexer_outdated": (index.get("indexer_version") or 1) < INDEXER_VERSION,
            "has_overview": bool(top),
            "summary": "; ".join(f"{p['name']} — {p.get('tagline', '')}" for p in parts[:8])}


def overview(store, rid: str) -> dict:
    """"What does this codebase do": README gist + the top-level architecture."""
    index = store.index(rid)
    c = card(store, rid)
    top = store.get_level(rid, "")
    out = {**c, "readme": _readme_gist(Path(index["repo"])), "parts": [], "links": [], "coverage": None,
           "diagram": None}
    if top:
        res = top["result"]
        out["parts"] = [_part_json(p, bool(store.get_level(rid, p["id"]))) for p in res["parts"]]
        names = {p["id"]: p["name"] for p in res["parts"]}
        out["links"] = [{"from": names.get(lk["source"], lk["source"]), "to": names.get(lk["target"], lk["target"]),
                         "label": lk.get("label", ""), "mechanism": lk.get("mechanism", "")} for lk in res.get("links", [])]
        out["coverage"] = level_coverage(index, [p.get("packages") or [] for p in res["parts"]])
        out["diagram"] = {"title": res.get("title"), "model": top["meta"].get("model"),
                          "made_at": top["meta"].get("created_at"),
                          "revision": (top["meta"].get("revision") or {}).get("id")}
    out["markdown"] = overview_markdown(out)
    return out


def overview_markdown(o: dict) -> str:
    lines = [f"# {o['name']}", f"{o['files']:,} files, {o['lines']:,} lines · {', '.join(o['languages'])}"
             + (f" · commit {o['revision'][:10]}" if o.get("revision") else "")]
    if o.get("readme"):
        lines += ["", "## From the README", o["readme"]]
    if not o["parts"]:
        lines += ["", "_No architecture diagram yet: open the codebase in Codeviz to map it, or use "
                      "ask_codebase / search_code for specifics._"]
        return "\n".join(lines)
    cov = o.get("coverage") or {}
    lines += ["", "## Architecture (main components)"]
    if cov:
        lines.append(f"_Covers {cov['covered']:.0%} of the code"
                     + (f"; not covered: {', '.join(a['key'] for a in cov['missing'][:5])}" if cov.get("missing") else "")
                     + "._")
    for p in o["parts"]:
        lines.append(f"\n### {p['name']} (`{p['id']}`)\n{p['tagline']}")
        lines += [f"- {w}" for w in p["what"]]
        if p["interfaces"]:
            lines.append("Interfaces: " + "; ".join(
                f"{i['name']} ({i['kind']})" + (f" at `{i['code']}`" if i.get("code") else "") for i in p["interfaces"][:5]))
        if p["packages"]:
            lines.append("Code: " + ", ".join(f"`{x}`" for x in p["packages"][:6]))
    if o["links"]:
        lines += ["", "## How they connect"]
        lines += [f"- {lk['from']} → {lk['to']}: {lk['label']} ({lk['mechanism']})" for lk in o["links"]]
    d = o.get("diagram") or {}
    if d:
        lines += ["", f"_Diagram by {d.get('model') or 'unknown model'}"
                      + (f" at commit {d['revision'][:10]}" if d.get("revision") else "") + "._"]
    return "\n".join(lines)


def component(store, rid: str, path: str, chain_parts: list[dict]) -> dict:
    """One component (a part path such as "scheduler" or "scheduler/batch"): what it does, its
    interfaces, where its code lives, and its sub-components if that level has been mapped."""
    index = store.index(rid)
    part = chain_parts[-1]
    scope = modules_in_scope(index, part.get("packages") or [])
    files = sorted(index["modules"][n]["path"] for n in scope)
    sub = store.get_level(rid, path)
    out = {"codebase": rid, "path": path, "location": " › ".join([index["repo_name"], *(p["name"] for p in chain_parts)]),
           **_part_json(part, bool(sub)), "files": len(files), "where": folders_of(files),
           "subcomponents": [], "sub_links": []}
    if sub:
        res = sub["result"]
        out["subcomponents"] = [_part_json(p, bool(store.get_level(rid, f"{path}/{p['id']}"))) for p in res["parts"]]
        names = {p["id"]: p["name"] for p in res["parts"]}
        out["sub_links"] = [{"from": names.get(lk["source"], lk["source"]), "to": names.get(lk["target"], lk["target"]),
                             "label": lk.get("label", "")} for lk in res.get("links", [])]
    out["markdown"] = component_markdown(out)
    return out


def component_markdown(c: dict) -> str:
    lines = [f"# {c['name']}", f"_{c['location']}_ · {c['files']:,} files", "", c["tagline"]]
    lines += [f"- {w}" for w in c["what"]]
    if c["interfaces"]:
        lines += ["", "## Interfaces"]
        lines += [f"- **{i['name']}** ({i['kind']}): {i['description']}" + (f" — `{i['code']}`" if i.get("code") else "")
                  for i in c["interfaces"]]
    if c["key_code"]:
        lines += ["", "## Start reading here"]
        lines += [f"- `{k['code'] or k['name']}`: {k['why']}" for k in c["key_code"]]
    if c["where"]:
        lines += ["", "## Where the code lives", ", ".join(f"`{w['folder']}` ({w['files']})" for w in c["where"])]
    if c["subcomponents"]:
        lines += ["", "## Sub-components"]
        lines += [f"- **{s['name']}** (`{c['path']}/{s['id']}`): {s['tagline']}" for s in c["subcomponents"]]
        lines += [f"  - {lk['from']} → {lk['to']}: {lk['label']}" for lk in c["sub_links"]]
    elif c["can_dive"]:
        lines += ["", "_Its sub-components haven't been mapped yet (dive into it in Codeviz)._"]
    return "\n".join(lines)


def read_lines(file_rec: dict, start: int = 1, end: int | None = None) -> dict:
    """A bounded, line-numbered slice of a file record from codebrowse.read_file."""
    text = file_rec.get("text")
    if text is None:
        why = "binary" if file_rec.get("binary") else "too large to show" if file_rec.get("too_large") else "unreadable"
        return {"path": file_rec["path"], "error": f"file is {why}", "markdown": f"`{file_rec['path']}`: file is {why}."}
    lines = text.splitlines()
    start = max(1, start)
    end = min(len(lines), end or start + READ_MAX_LINES - 1, start + READ_MAX_LINES - 1)
    body = "\n".join(f"{n:>5}  {lines[n - 1]}" for n in range(start, end + 1))
    return {"path": file_rec["path"], "start": start, "end": end, "total_lines": len(lines),
            "symbols": file_rec.get("symbols", []), "text": "\n".join(lines[start - 1:end]),
            "markdown": f"`{file_rec['path']}` lines {start}-{end} of {len(lines)}:\n```\n{body}\n```"}


ASK_NOTE = ("\n\n(This question comes from another assistant helping the user plan or discuss work. Answer "
            "self-contained, lead with the direct answer, and cite code as path:line.)")
