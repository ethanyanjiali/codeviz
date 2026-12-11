"""Comparing 2-3 codebases (D-034): a matrix of matching parts + a chat that reads all of them.

Three layers, each usable on its own:

1. `relation(indexes, levels)` — deterministic evidence (no LLM) of how the codebases relate:
   - **fork**: most modules exist in both (an out-of-tree copy or a fork of the same project);
     per base part: how many shared files are identical / changed, and what exists in one only.
   - **extension**: one codebase imports the other (an out-of-tree plugin or backend built on
     top of it); per base part: which modules/symbols it imports and which classes it subclasses.
   - **independent**: neither — compared by role only.
   The first codebase picked is the base ("A").
2. `generate_comparison(provider, ...)` — one structured LLM call over each codebase's top-level
   diagram (+ the evidence) → `Comparison` rows; `postprocess()` keeps only real part ids, verifies
   every code locator against the right index (`resolve_locator`) and orders rows by what matters
   for the relation (fork: changed first; extension: extended first; unchanged last).
3. `compare_chat_turn(...)` — a chat agent that can read every compared codebase: CLI agents get
   each folder (`extra_dirs`), API providers get repo-tagged tools (`MultiRepoTools`).

Everything runs where the code is (local backend or a remote dev box); nothing here copies code.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import inspect
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .codebrowse import resolve_locator
from .explain.repo_tools import SHELL_SPEC, TOOL_SPECS, RepoTools
from .explain.schemas import Level
from .explain.tasks import _caps_note, project_docs
from .indexer.views import assign_groups, outline_for_llm
from .llm import Provider

LABELS = "ABC"
MAX_REPOS = 3
FORK_RATIO = 0.3              # shared modules / smaller codebase -> fork
EXTENSION_EDGES = 5           # import statements into the other codebase (minimum) ...
EXTENSION_SHARE = 0.05        # ... from at least this share of its Python modules -> extension
EXTENSION_SUBCLASSES = 3      # ... or subclassing at least this many of its classes
HASH_LIMIT = 20_000           # shared files compared byte-for-byte (fork evidence)
OUTLINE_CHARS = 14_000        # per codebase, in the comparison prompt

Status = Literal["similar", "different", "unique", "extended", "unchanged"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompareCell(_Strict):
    codebase: str                  # "A" / "B" / "C"
    parts: list[str]               # ids of that codebase's top-level parts filling this role ([] = none)
    note: str                      # <= 8 words: how this codebase does it ("" when it has none)


class ChoicePick(_Strict):
    codebase: str
    choice: str                    # one sentence: what this codebase chose
    code: list[str]                # 0-2 locators "<module>:<Symbol>" / file path, from that codebase


class DesignChoice(_Strict):
    topic: str                     # <= 5 words, e.g. "Prefix cache structure"
    picks: list[ChoicePick]
    tradeoff: str                  # 1-2 sentences: what each choice buys and costs


class CompareRow(_Strict):
    id: str                        # short slug, unique
    role: str                      # 1-4 words: the shared role, e.g. "KV cache"
    status: Status
    difference: str                # <= 12 words: the key difference (or what's the same)
    cells: list[CompareCell]       # one per codebase
    choices: list[DesignChoice]    # 0-3 design choices behind the difference


class Comparison(_Strict):
    headline: str                  # <= 20 words
    takeaways: list[str]           # 2-4 short bullets
    rows: list[CompareRow]


# ---------------------------------------------------------------- relation evidence

def python_roots(index: dict) -> set[str]:
    return {n.split(".")[0] for n, m in index["modules"].items() if m.get("lang") == "python"}


def part_map(index: dict, level: Level | None) -> dict[str, str]:
    """module name -> top-level part id."""
    if level is None:
        return {}
    return assign_groups(index, {p.id: p.packages for p in level.parts})


def _longest_module(name: str, known: set[str]) -> str | None:
    parts = name.split(".")
    for i in range(len(parts), 0, -1):
        cand = ".".join(parts[:i])
        if cand in known:
            return cand
    return None


def extension_evidence(ext: dict, base: dict, base_level: Level | None) -> dict:
    """How `ext` builds on `base`: imports into base modules (per base part) and subclasses of
    base classes. Needs `ext_import_paths` in ext's index (indexes from before D-034 lack it)."""
    roots, known = python_roots(base), set(base["modules"])
    pmap = part_map(base, base_level)
    per_part: dict[str, dict] = defaultdict(lambda: {"modules": set(), "symbols": Counter(), "importers": Counter()})
    edges, importers, imported_names = 0, set(), {}
    for mname, m in ext["modules"].items():
        for imp in m.get("ext_import_paths") or []:
            if imp.split(".")[0] not in roots:
                continue
            edges += 1
            importers.add(mname)
            mod = _longest_module(imp, known)
            pid = pmap.get(mod, "(not in the diagram)") if mod else "(unresolved)"
            slot = per_part[pid]
            if mod:
                slot["modules"].add(mod)
                sym = imp[len(mod) + 1:]
                if sym:
                    slot["symbols"][f"{mod}:{sym}"] += 1
                    imported_names[sym.split(".")[-1]] = f"{mod}:{sym}"
            slot["importers"][m["path"]] += 1
    subclasses = []
    for m in ext["modules"].values():
        for c in m.get("classes", []):
            for b in c.get("bases", []):
                hit = imported_names.get(b.split(".")[-1])
                if hit:
                    subclasses.append({"cls": f"{m['name']}:{c['name']}", "base": hit})
    return {
        "edges": edges, "importers": len(importers),
        "per_part": {pid: {"modules": len(v["modules"]),
                           "symbols": [s for s, _ in v["symbols"].most_common(8)],
                           "importers": [p for p, _ in v["importers"].most_common(5)]}
                     for pid, v in sorted(per_part.items(), key=lambda kv: -sum(kv[1]["importers"].values()))},
        "subclasses": subclasses[:25],
    }


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _digest_of(index: dict, name: str) -> str | None:
    """A module's content hash: from a snapshot's `digests` (a codebase on another machine) or by
    reading the file (a codebase on this backend)."""
    if "digests" in index:
        return index["digests"].get(name)
    return _digest(Path(index["repo"]) / index["modules"][name]["path"])


def fork_evidence(base: dict, other: dict, base_level: Level | None) -> dict:
    """Shared modules (same module name) and how many are byte-identical, per base part."""
    a, b = base["modules"], other["modules"]
    shared = sorted(set(a) & set(b))
    ratio = len(shared) / max(1, min(len(a), len(b)))
    out = {"ratio": round(ratio, 3), "shared": len(shared), "only_base": len(set(a) - set(b)),
           "only_other": len(set(b) - set(a)), "identical": 0, "per_part": {}, "only_other_top": []}
    if ratio < FORK_RATIO:
        return out
    pmap = part_map(base, base_level)
    per: dict[str, Counter] = defaultdict(Counter)
    for i, n in enumerate(shared):
        pid = pmap.get(n, "(not in the diagram)")
        if i >= HASH_LIMIT:
            per[pid]["unknown"] += 1
            continue
        da, db = _digest_of(base, n), _digest_of(other, n)
        same = da is not None and da == db
        per[pid]["identical" if same else "changed"] += 1
        out["identical"] += same
    for n in set(a) - set(b):
        per[pmap.get(n, "(not in the diagram)")]["only_base"] += 1
    out["per_part"] = {pid: dict(c) for pid, c in sorted(per.items())}
    tops = Counter("/".join(b[n]["path"].split("/")[:-1]) or "." for n in set(b) - set(a))
    out["only_other_top"] = [f"{d} ({k})" for d, k in tops.most_common(8)]
    return out


def relation(indexes: list[dict], levels: list[Level | None]) -> dict:
    """How each other codebase relates to the base (A). `mode` summarises the comparison."""
    pairs = []
    for j in range(1, len(indexes)):
        pair = {"a": "A", "b": LABELS[j]}
        fork = fork_evidence(indexes[0], indexes[j], levels[0])
        if fork["ratio"] >= FORK_RATIO:
            pair.update(kind="fork", base="A", other=LABELS[j], evidence=fork)
        else:
            b_on_a = extension_evidence(indexes[j], indexes[0], levels[0])
            a_on_b = extension_evidence(indexes[0], indexes[j], levels[j])
            b_ext, a_ext = _is_extension(b_on_a, indexes[j]), _is_extension(a_on_b, indexes[0])
            if b_ext and (not a_ext or b_on_a["edges"] >= a_on_b["edges"]):
                pair.update(kind="extension", base="A", other=LABELS[j], evidence=b_on_a)
            elif a_ext:
                pair.update(kind="extension", base=LABELS[j], other="A", evidence=a_on_b)
            else:
                # A few imports (optional kernels, helpers) don't make an extension; still worth saying.
                uses = max((b_on_a, "A", LABELS[j]), (a_on_b, LABELS[j], "A"), key=lambda x: x[0]["edges"])
                pair.update(kind="independent")
                if uses[0]["edges"]:
                    pair.update(borrows={"from": uses[1], "by": uses[2], "edges": uses[0]["edges"],
                                         "importers": uses[0]["importers"],
                                         "symbols": [s for v in uses[0]["per_part"].values() for s in v["symbols"]][:8]})
        pairs.append(pair)
    kinds = [p["kind"] for p in pairs if p["kind"] != "independent"]
    return {"mode": kinds[0] if kinds else "independent", "pairs": pairs}


def _is_extension(ev: dict, extender: dict) -> bool:
    """Out-of-tree code imports its base from a large share of its modules (or subclasses its
    classes); a big project borrowing a few kernels from another is not an extension."""
    if ev["edges"] < EXTENSION_EDGES:
        return False
    py = sum(1 for m in extender["modules"].values() if m.get("lang") == "python")
    return ev["importers"] / max(1, py) >= EXTENSION_SHARE or len(ev["subclasses"]) >= EXTENSION_SUBCLASSES


SNAPSHOT_FIELDS = ("name", "path", "lang", "ns", "parts", "imports", "ext_imports", "ext_import_paths",
                   "fan_in", "loc", "is_entry", "entry_reasons")


def snapshot(index: dict, level_rec: dict | None) -> dict:
    """What another machine may receive to compare against this codebase (D-035): its top-level
    diagram (a summary) and its code structure — module paths, imports, class/function names with
    line numbers, content hashes — but no file contents, docstrings or READMEs."""
    mods = {}
    for n, m in index["modules"].items():
        mods[n] = {**{k: m.get(k) for k in SNAPSHOT_FIELDS},
                   "classes": [{"name": c["name"], "bases": c.get("bases", []), "kind": c.get("kind", "class"),
                                "line": c.get("line"), "end_line": c.get("end_line"), "doc": "",
                                "methods": [{"name": f["name"], "line": f.get("line"), "end_line": f.get("end_line"), "doc": ""}
                                            for f in c.get("methods", [])]} for c in m.get("classes", [])],
                   "functions": [{"name": f["name"], "line": f.get("line"), "end_line": f.get("end_line"), "doc": ""}
                                 for f in m.get("functions", [])],
                   "doc": ""}
    digests = {}
    for i, (n, m) in enumerate(index["modules"].items()):
        if i >= HASH_LIMIT:
            break
        d = _digest(Path(index["repo"]) / m["path"])
        if d:
            digests[n] = d
    return {"repo_name": index["repo_name"], "stats": index["stats"], "languages": index["languages"],
            "revision": index.get("revision"), "options": index.get("options", {}), "modules": mods,
            "digests": digests, "level": level_rec}


def external_index(snap: dict, host: str) -> dict:
    """A snapshot from another machine, shaped like an index (no readable files: repo = "")."""
    return {**{k: v for k, v in snap.items() if k != "level"}, "repo": "", "external": True, "host": host}


def needs_import_paths(index: dict) -> bool:
    """Index written before D-034 (no full external import paths)?"""
    return any("ext_import_paths" not in m for m in index["modules"].values()) and bool(index["modules"])


def _evidence_text(rel: dict, names: dict[str, str]) -> str:
    lines = ["## How the codebases relate (measured from the code, not guessed)"]
    for p in rel["pairs"]:
        a, b = names[p["a"]], names[p["b"]]
        if p["kind"] == "independent":
            bw = p.get("borrows")
            if bw:
                lines.append(f"- {a} and {b}: independent projects; {names[bw['by']]} borrows a little from "
                             f"{names[bw['from']]} ({bw['edges']} imports in {bw['importers']} modules, e.g. "
                             f"{', '.join(bw['symbols'][:5]) or '—'}). Don't call it an extension.")
            else:
                lines.append(f"- {a} and {b}: independent (few shared files, no imports between them).")
            continue
        ev, base, other = p["evidence"], names[p["base"]], names[p["other"]]
        if p["kind"] == "fork":
            lines.append(f"- {other} is a FORK / copy of {base}: {ev['shared']} modules in both "
                         f"({ev['identical']} byte-identical), {ev['only_base']} only in {base}, "
                         f"{ev['only_other']} only in {other}.")
            for pid, c in ev["per_part"].items():
                lines.append(f"  - {base} part [{pid}]: " + ", ".join(f"{k} {v}" for k, v in c.items()))
            if ev["only_other_top"]:
                lines.append(f"  - folders only in {other}: " + ", ".join(ev["only_other_top"]))
        else:
            lines.append(f"- {other} EXTENDS {base} (out-of-tree code built on it): {ev['edges']} imports "
                         f"from {ev['importers']} of its modules into {base}.")
            for pid, v in list(ev["per_part"].items())[:12]:
                lines.append(f"  - into {base} part [{pid}]: {v['modules']} modules; e.g. "
                             f"{', '.join(v['symbols'][:5]) or '—'}; from {', '.join(v['importers'][:3])}")
            if ev["subclasses"]:
                lines.append("  - subclasses of " + base + " classes: "
                             + "; ".join(f"{s['cls']} ← {s['base']}" for s in ev["subclasses"][:12]))
    return "\n".join(lines)


# ---------------------------------------------------------------- the matrix (LLM)

COMPARE_SYSTEM = """You compare the architecture of 2-3 codebases for an engineer who wants to see, at a
glance, how they line up: which parts play the same role, how they differ, and the design choices
and tradeoffs behind the differences. You get each codebase's top-level architecture diagram, a
code outline, and measured evidence of how they relate. Output a comparison matrix:

- 5-9 rows. Each row is a ROLE the codebases have (or one of them uniquely has), e.g. "Request
  intake", "Scheduling", "KV cache", "Hardware backend". Name roles by function, not by one
  codebase's class names.
- Each row has one cell per codebase (codebase = "A", "B", "C" as labelled). A cell lists the ids
  of that codebase's top-level parts that fill the role ([] if none) and a note of at most 8 words.
- status: "similar" (same approach), "different" (same role, different approach), "unique" (only
  one codebase has it), "extended" (out-of-tree code plugs into / overrides the base here),
  "unchanged" (a fork or extension leaves the base as is here).
- difference: at most 12 words — the key difference, or what is the same.
- choices: 0-3 design choices per row that explain the difference: topic (<= 5 words), each
  codebase's pick in one sentence, and the tradeoff in 1-2 sentences. Skip choices for
  "unchanged" and trivially "similar" rows.
- code: cite 0-2 places per pick ONLY as locators copied from that codebase's own interfaces or
  outline ("<module>:<Symbol>", "<module>:<Class.method>" or a file path). Never invent names.
- headline (<= 20 words) and 2-4 takeaways (<= 20 words each): the big picture.

Use the measured evidence: for a fork, say what the fork changed; for an extension, say where and
how it hooks into the base (subclasses, registrations, replaced backends). Be specific and terse;
no filler. Write plain text without markdown."""


def _codebase_text(label: str, index: dict, level: Level | None) -> str:
    where = f", on {index['host']} — summary and code structure only" if index.get("external") else ""
    head = (f"## Codebase {label}: {index['repo_name']} ({index['stats']['modules']:,} files, "
            f"{', '.join(index['languages'])}{where})")
    if level is None:
        parts = "(no diagram yet)"
    else:
        parts = "\n".join(
            f"- [{p.id}] {p.name} — {p.tagline}\n  what: " + " / ".join(p.explain.what[:3])
            + ("\n  interfaces: " + "; ".join(f"{i.name}" + (f" <{i.code}>" if i.code else "") for i in p.explain.interfaces[:6])
               if p.explain.interfaces else "")
            + f"\n  packages: {', '.join(p.packages[:8])}"
            for p in level.parts)
    docs = "" if index.get("external") else project_docs(Path(index["repo"]), 1500)
    return (f"{head}\n{docs}\nTop-level parts:\n{parts}\n"
            f"<outline_{label}>\n{outline_for_llm(index, OUTLINE_CHARS)}\n</outline_{label}>")


ORDER = {
    "fork": ["different", "unique", "extended", "similar", "unchanged"],
    "extension": ["extended", "unique", "different", "similar", "unchanged"],
    "independent": ["different", "unique", "similar", "extended", "unchanged"],
}


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "row"


def postprocess(comp: Comparison, indexes: list[dict], levels: list[Level | None], mode: str) -> tuple[Comparison, dict]:
    """Keep real part ids, one cell per codebase, verified code locators; order rows by `mode`.
    Returns (comparison, {label: {locator: location}})."""
    labels = LABELS[:len(indexes)]
    valid = {lab: ({p.id for p in lv.parts} if lv else set()) for lab, lv in zip(labels, levels, strict=False)}
    refs: dict[str, dict] = {lab: {} for lab in labels}
    seen: set[str] = set()
    rows = []
    for row in comp.rows:
        rid = _slug(row.id or row.role)
        while rid in seen:
            rid += "-2"
        seen.add(rid)
        by = {c.codebase: c for c in row.cells if c.codebase in labels}
        cells = [CompareCell(codebase=lab, parts=[p for p in (by[lab].parts if lab in by else []) if p in valid[lab]],
                             note=by[lab].note if lab in by else "") for lab in labels]
        choices = []
        for ch in row.choices[:3]:
            picks = []
            for pk in ch.picks:
                if pk.codebase not in labels:
                    continue
                idx = indexes[labels.index(pk.codebase)]
                code = []
                for loc in pk.code[:2]:
                    hit = refs[pk.codebase].get(loc) or resolve_locator(idx, loc)
                    if hit:
                        refs[pk.codebase][loc] = hit
                        code.append(loc)
                picks.append(ChoicePick(codebase=pk.codebase, choice=pk.choice, code=code))
            if picks:
                choices.append(DesignChoice(topic=ch.topic, picks=picks, tradeoff=ch.tradeoff))
        rows.append(CompareRow(id=rid, role=row.role, status=row.status, difference=row.difference,
                               cells=cells, choices=choices))
    order = ORDER.get(mode, ORDER["independent"])
    rows.sort(key=lambda r: order.index(r.status) if r.status in order else len(order))
    return Comparison(headline=comp.headline, takeaways=comp.takeaways[:4], rows=rows), refs


def generate_comparison(provider: Provider, indexes: list[dict], levels: list[Level | None], rel: dict,
                        emit=print) -> tuple[Comparison, dict]:
    labels = LABELS[:len(indexes)]
    names = {lab: ix["repo_name"] for lab, ix in zip(labels, indexes, strict=False)}
    user = "\n\n".join([*(_codebase_text(lab, ix, lv) for lab, ix, lv in zip(labels, indexes, levels, strict=False)),
                        _evidence_text(rel, names),
                        f"Codebase A ({names['A']}) is the base the user picked first. Relation: {rel['mode']}."])
    emit(f"Comparing {' · '.join(names.values())} ({rel['mode']})…")
    comp = provider.structured(COMPARE_SYSTEM, user, Comparison, emit)
    out, refs = postprocess(comp, indexes, levels, rel["mode"])
    cited = sum(len(p.code) for r in comp.rows for c in r.choices for p in c.picks)
    emit(f"Verified {sum(len(v) for v in refs.values())} of {cited} code references against the code.")
    return out, refs


# ---------------------------------------------------------------- chat over all codebases

def codebase_keys(indexes: list[dict]) -> list[str]:
    """Unique short names used to tag files in answers and tools (e.g. "sglang", "sglang-b")."""
    keys = []
    for lab, ix in zip(LABELS, indexes, strict=False):
        k = _slug(ix["repo_name"]) or lab.lower()
        keys.append(f"{k}-{lab.lower()}" if k in keys else k)
    return keys


class MultiRepoTools:
    """RepoTools over several codebases; every tool takes a `codebase` argument (a key)."""

    def __init__(self, indexes: list[dict], keys: list[str], shell: bool = False, remote: dict | None = None):
        # Codebases on another machine have no files here (D-035); `remote` gives tools for those
        # reachable through the agent gateway (D-043: RemoteRepoTools, read-only, no shell).
        pairs = [(k, ix) for k, ix in zip(keys, indexes, strict=False) if not ix.get("external")]
        self.tools = {k: RepoTools(ix, shell=shell) for k, ix in pairs}
        self.tools.update(remote or {})
        self.keys = [k for k in keys if k in self.tools]

    def specs(self, shell: bool = False) -> list[dict]:
        out = []
        for spec in TOOL_SPECS + ([SHELL_SPEC] if shell else []):
            s = copy.deepcopy(spec)
            s["description"] += " `codebase` picks which compared codebase."
            s["parameters"]["properties"]["codebase"] = {"type": "string", "enum": list(self.keys)}
            s["parameters"]["required"] = ["codebase", *s["parameters"]["required"]]
            out.append(s)
        return out

    def run(self, name: str, args: dict) -> str:
        key = args.get("codebase")
        if key not in self.tools:
            raise ValueError(f"Unknown codebase {key!r}; use one of {', '.join(self.keys)}")
        if name == "run_command" and not isinstance(self.tools[key], RepoTools):
            raise ValueError(f"Shell commands only run on this machine's codebases, not {key}")
        return self.tools[key].run(name, {k: v for k, v in args.items() if k != "codebase"})


COMPARE_CHAT_SYSTEM = """You are a senior engineer comparing 2-3 codebases with the user, in a conversation:
how their architectures line up, why they differ, the design choices and tradeoffs, and (for a fork
or out-of-tree extension) what it changes or hooks into.

Ground answers in source (D-043). The matrix below is a map, not the evidence: use it to decide
where to look, then search and read the relevant code in EACH codebase you can read before
answering how something works or differs, especially for behaviour the matrix doesn't cover. Never
guess an implementation.

Answer in concise markdown: lead with the comparison and the reasoning, then specifics. Cite every
claim about an implementation with the codebase key and a path relative to that codebase, e.g.
`{example}:path/to/file.py:120` or `{example}:ClassName.method`, so the user can open it.
If a codebase can't be read (see "Codebases"), name it, say why, and mark which of your claims about
it rest only on the matrix or its summary, under a short "Not verified in source" note. Say so when
you're unsure."""


def _matrix_text(comp: Comparison, keys: dict[str, str]) -> str:
    lines = [f"## The comparison matrix\n{comp.headline}"]
    for r in comp.rows:
        cells = "; ".join(f"{keys[c.codebase]}: {', '.join(c.parts) or '—'} ({c.note})" for c in r.cells)
        lines.append(f"- [{r.id}] {r.role} — {r.status}: {r.difference} | {cells}")
    return "\n".join(lines)


def _row_text(row: CompareRow | None, keys: dict[str, str]) -> str:
    if row is None:
        return "## Where the user is\nLooking at the whole matrix (no row selected)."
    lines = [f"## Where the user is\nThey selected the row \"{row.role}\" ({row.status}: {row.difference})."]
    for ch in row.choices:
        lines.append(f"- {ch.topic}: " + " | ".join(f"{keys[p.codebase]}: {p.choice}" for p in ch.picks)
                     + f" — tradeoff: {ch.tradeoff}")
    return "\n".join(lines)


REMOTE_MCP_LABEL = "codeviz_remote"


def _accepts(fn, name: str) -> bool:
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def remote_mode(provider: Provider) -> str | None:
    """How a provider can read dev-box code: "tools", "mcp" or None (D-043)."""
    mode = getattr(provider, "remote_code", "tools")
    if mode == "mcp" and not _accepts(provider.chat, "remote_mcp"):
        return None
    return mode


def access_of(indexes: list[dict], keys: list[str], remote: dict, missing: dict) -> dict[str, str]:
    """How the chat reads each codebase: "local", "remote" (through the gateway) or "unavailable: why"."""
    out = {}
    for k, ix in zip(keys, indexes, strict=False):
        out[k] = ("remote" if k in remote else f"unavailable: {missing.get(k) or 'its code is on another machine'}") \
            if ix.get("external") else "local"
    return out


def compare_chat_turn(provider: Provider, indexes: list[dict], comp: Comparison, rel: dict, row_id: str | None,
                      history: list[dict], emit=print, capabilities: dict | None = None,
                      remote: dict | None = None, missing: dict | None = None,
                      remote_ids: dict[str, str] | None = None, scope: str | None = None
                      ) -> tuple[str, dict[str, str]]:
    """One chat turn. `remote` = {key: RemoteRepoTools} for dev-box codebases reachable now,
    `missing` = {key: why not}, `remote_ids` = {key: "<machine>/<repo id>"} (for a CLI agent's
    scoped MCP server), `scope` = the comparison id (the grant sent to the gateway, D-044).
    Returns (reply, what actually ran per key: see remote_code.turn_access)."""
    from .remote_code import scoped_mcp, turn_access
    c = capabilities or {}
    remote, missing = remote or {}, missing or {}
    keys = codebase_keys(indexes)
    by_label = dict(zip(LABELS, keys, strict=False))
    mode = remote_mode(provider)
    if remote and mode is None:
        missing = {**missing, **{k: "the selected model provider can't use Codeviz's remote code tools" for k in remote}}
        remote = {}
    access = access_of(indexes, keys, remote, missing)
    tools = MultiRepoTools(indexes, keys, shell=bool(c.get("shell")), remote=remote if mode == "tools" else None)
    row = next((r for r in comp.rows if r.id == row_id), None)
    tool_word = "the tools above" if mode == "tools" else f"the {REMOTE_MCP_LABEL} MCP tools"

    def line(lab, k, ix):
        head = f"- {k} = {ix['repo_name']} (codebase {lab}) "
        if not ix.get("external"):
            return head + f"at {ix['repo']} (readable here)"
        if access[k] == "remote":
            return head + (f"on {ix['host']}: readable through {tool_word} with codebase=\"{k}\" (read-only). "
                           "It is NOT on this Mac: don't look for it in the local filesystem")
        return head + (f"on {ix['host']}: CAN'T be read now ({access[k].removeprefix('unavailable: ')}); only its "
                       "summary and the matrix. It is NOT on this Mac: don't look for it in the local filesystem")
    where = "\n".join(line(lab, k, ix) for lab, k, ix in zip(LABELS, keys, indexes, strict=False))
    context = (f"## Codebases\n{where}\nRelation: {rel.get('mode', 'independent')}; "
               f"{keys[0]} is the base.\n\n{_matrix_text(comp, by_label)}\n\n{_row_text(row, by_label)}")
    system = COMPARE_CHAT_SYSTEM.replace("{example}", keys[-1]) + _caps_note(c) + "\n\n" + context
    local = [ix["repo"] for ix in indexes if not ix.get("external")]
    extra = {"extra_dirs": local[1:]} if _accepts(provider.chat, "extra_dirs") and len(local) > 1 else {}
    usage_file = None
    if mode == "mcp" and remote:
        import tempfile
        fd, usage_file = tempfile.mkstemp(prefix="codeviz-mcp-usage-", suffix=".jsonl")
        os.close(fd)
        extra["remote_mcp"] = scoped_mcp({k: (remote_ids or {})[k] for k in remote}, grant=scope, usage_file=usage_file)
    emit(f"Comparing {' · '.join(keys)}…")
    for k, a in access.items():
        if a == "remote":
            emit(f"{k}: source available on its dev box (read-only)")
        elif a.startswith("unavailable"):
            emit(f"{k}: {a}")
    try:
        reply = provider.chat(system, history, tools.specs(bool(c.get("shell"))) if tools.keys else [], tools.run,
                              emit, workdir=local[0] if local else None, capabilities=c, **extra)
        usage, started = [], None
        if usage_file:
            usage = _read_usage(usage_file)
            started = any(u.get("event") == "started" for u in usage)
    finally:
        if usage_file:
            with contextlib.suppress(OSError):
                os.unlink(usage_file)
    external = {k for k, ix in zip(keys, indexes, strict=False) if ix.get("external")}
    return reply, turn_access(keys, external, remote if mode == "tools" else {k: _NoUsage() for k in remote},
                              missing, usage, started)


class _NoUsage:
    """Stand-in for remote tools that ran in another process (a CLI agent's MCP server)."""
    usage: list = []


def _read_usage(path: str) -> list[dict]:
    out = []
    try:
        with open(path) as f:
            for line in f:
                with contextlib.suppress(ValueError):
                    out.append(json.loads(line))
    except OSError:
        pass
    return out
