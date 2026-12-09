"""Explain tasks: index + Provider -> diagram levels and component conversations.

    generate_level(provider, index, chain, emit, parent=None) -> Level
        chain = [] for the top level, else the list of parent Parts from the top down
        to the part being dived into; parent = the Level that contains chain[-1] (its
        links tell the model which neighbours to connect via external_links).
    chat_turn(provider, index, chain, history, emit) -> str
        chain = parts from the top down to the selected part; history = [{role, content}]
        ending with the user's new message.

Tasks know nothing about any specific LLM vendor; they depend only on the `Provider`
interface (codeviz.llm), so they can be tested with FakeProvider.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from ..indexer import modules_in_scope, outline_for_llm
from ..llm import Provider
from .repo_tools import TOOL_SPECS, RepoTools
from .schemas import Level, Part

Emit = Callable[[str], None]
README_CHARS = 20_000
OUTLINE_CHARS = 180_000
CHAT_OUTLINE_CHARS = 40_000
MIN_DIVE_MODULES = 3
DOC_FILES = 150


def project_docs(repo: Path, readme_chars: int = README_CHARS) -> str:
    """README text plus the list of documentation files (titles hint at concepts)."""
    readme = "(no README found)"
    for name in ("README.md", "README.rst", "README.txt", "README"):
        if (repo / name).exists():
            readme = (repo / name).read_text(errors="replace")[:readme_chars]
            break
    docs: list[str] = []
    for d in ("docs", "doc", "documentation"):
        if (repo / d).is_dir():
            docs += sorted(str(p.relative_to(repo)) for p in (repo / d).rglob("*")
                           if p.suffix in (".md", ".rst", ".mdx"))
    listing = "\n".join(docs[:DOC_FILES]) or "(none)"
    return f"<readme>\n{readme}\n</readme>\n\n<doc_files>\n{listing}\n</doc_files>"


def _header(index: dict) -> str:
    return (f"Project: {index['repo_name']}\n"
            f"Languages (lines): {json.dumps(index['languages'])}\n"
            f"Stats: {json.dumps(index['stats'])}")


def _chain_text(index: dict, chain: list[Part]) -> str:
    return " › ".join([index["repo_name"], *[p.name for p in chain]])


# ---------------------------------------------------------------- diagram levels

LEVEL_SYSTEM = """You map an unfamiliar software system for a newcomer as a zoomable diagram.
You produce ONE zoom level: the main parts of a given scope and how they connect. The diagram
shows only part names, so names must be self-explanatory.

Rules:
- 3-8 parts, each a meaningful unit at this zoom level (a process, service, subsystem, layer or
  group of modules), never a single helper file. Order them roughly along the main data flow.
- id: short lowercase slug. name: 1-4 plain words. tagline: at most 12 words.
- kind: service (runs as its own process/server), subsystem, library, data (state, caches,
  storage), interface (API/protocol surface), external (outside this scope, only if essential).
- packages: group keys copied exactly from the outline's module names or their prefixes
  (e.g. "sglang.srt.managers" or "rust/sglang-server"). Together they should cover the scope's
  important code without overlapping. They are used to zoom into the part, so they must match.
- links: directed edges between part ids for the significant interactions only. label: at most
  5 words saying WHAT flows ("tokenized requests"). mechanism: how.
- can_dive: true if the part has enough internal structure to deserve its own diagram.
- explain.what: 2-4 short bullets on what the part does and why it exists.
  explain.interfaces: up to 4 seams a newcomer should know (APIs, messages, base classes, CLIs),
  each with a one-line description. explain.key_terms: up to 6 domain terms.
- external_links: only when zooming into a part. For each neighbour listed under "Neighbours",
  say which of your parts it talks to: direction "in" if the neighbour sends to that part (that is
  where requests enter), "out" if your part sends to the neighbour. Use the neighbour ids exactly.
  At the top level, external_links is empty.
- Use only module and class names that appear in the input. Never invent names.
Write plainly and concisely."""


def generate_level(provider: Provider, index: dict, chain: list[Part], emit: Emit = print,
                   parent: Level | None = None) -> Level:
    repo = Path(index["repo"])
    if not chain:
        outline = outline_for_llm(index, OUTLINE_CHARS)
        emit(f"Mapping the top level of {index['repo_name']}…")
        user = (f"{_header(index)}\n\nScope: the whole system.\n\n{project_docs(repo)}\n\n"
                f"<outline>\n{outline}\n</outline>")
    else:
        part = chain[-1]
        scope = modules_in_scope(index, part.packages)
        if not scope:
            raise ValueError(f"No source files match the packages of '{part.name}'.")
        outline = outline_for_llm(index, OUTLINE_CHARS, part.packages)
        emit(f"Mapping inside {part.name} ({len(scope):,} files)…")
        user = (f"{_header(index)}\n\n"
                f"Scope: {_chain_text(index, chain)} — zoom into this one part.\n"
                f"Part: {part.name} — {part.tagline}\n"
                f"What it does:\n" + "\n".join(f"- {w}" for w in part.explain.what) + "\n"
                f"Its packages: {', '.join(part.packages)}\n\n"
                f"{_neighbours_text(part, parent)}"
                f"Produce the sub-parts of {part.name} only. Their packages must lie within the scope "
                f"outline below (use deeper prefixes or individual modules).\n\n"
                f"{project_docs(repo, 4_000)}\n\n<outline>\n{outline}\n</outline>")
    level = provider.structured(LEVEL_SYSTEM, user, Level, emit)
    return _postprocess(level, index, chain[-1] if chain else None, parent)


def neighbours(part: Part, parent: Level | None) -> dict[str, Part]:
    """Parts of the parent level linked to `part`, by id."""
    if not parent:
        return {}
    ids = {lk.target if lk.source == part.id else lk.source
           for lk in parent.links if part.id in (lk.source, lk.target)}
    return {p.id: p for p in parent.parts if p.id in ids and p.id != part.id}


def _neighbours_text(part: Part, parent: Level | None) -> str:
    if not parent:
        return ""
    lines = []
    for lk in parent.links:
        if lk.target == part.id:
            src = next((p for p in parent.parts if p.id == lk.source), None)
            if src:
                lines.append(f"- {src.name} (id {src.id}) sends to {part.name}: {lk.label} [{lk.mechanism}]")
        elif lk.source == part.id:
            dst = next((p for p in parent.parts if p.id == lk.target), None)
            if dst:
                lines.append(f"- {part.name} sends to {dst.name} (id {dst.id}): {lk.label} [{lk.mechanism}]")
    return ("Neighbours of " + part.name + " in the level above (connect them via external_links):\n"
            + "\n".join(lines) + "\n\n") if lines else ""


def _postprocess(level: Level, index: dict, part: Part | None = None, parent: Level | None = None) -> Level:
    """Drop dangling links; only allow diving into parts with real internal structure."""
    ids = {p.id for p in level.parts}
    level.links = [lk for lk in level.links
                   if lk.source in ids and lk.target in ids and lk.source != lk.target]
    ext = neighbours(part, parent) if part else {}
    level.external_links = [x for x in level.external_links if x.part in ids and x.external in ext]
    for p in level.parts:
        if p.can_dive and len(modules_in_scope(index, p.packages)) < MIN_DIVE_MODULES:
            p.can_dive = False
    return level


# ---------------------------------------------------------------- component conversation

CHAT_SYSTEM = """You are a senior engineer helping a newcomer understand one part of an unfamiliar
codebase, in a conversation. The user selected a part in an architecture diagram; questions are
about that part unless they say otherwise. You have read-only tools over the repository: read the
relevant code before answering anything about how it works, and never guess.

Answer in concise markdown: lead with the idea and the design reasoning, then specifics. Name the
real classes/functions and files you relied on (repo-relative paths). Quote code only when a few
lines make the point better than prose. Say so when you're unsure."""


def chat_turn(provider: Provider, index: dict, chain: list[Part], history: list[dict],
              emit: Emit = print) -> str:
    part = chain[-1]
    ex = part.explain
    context = (
        f"{_header(index)}\n\n## Selected part\n"
        f"Location in the diagram: {_chain_text(index, chain)}\n"
        f"{part.name} — {part.tagline}\n"
        + "\n".join(f"- {w}" for w in ex.what)
        + "\nInterfaces: " + "; ".join(f"{i.name} ({i.kind}): {i.description}" for i in ex.interfaces)
        + f"\nPackages: {', '.join(part.packages)}\n\n"
        f"<outline_of_selected_part>\n{outline_for_llm(index, CHAT_OUTLINE_CHARS, part.packages)}\n"
        f"</outline_of_selected_part>"
    )
    tools = RepoTools(index)
    emit(f"Looking into {part.name}…")
    return provider.chat(f"{CHAT_SYSTEM}\n\n{context}", history, TOOL_SPECS, tools.run, emit,
                         workdir=index["repo"])
