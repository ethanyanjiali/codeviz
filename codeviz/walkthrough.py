"""Walkthroughs (D-040): how something flows through a codebase, played on its diagram.

Three kinds, one format:
- **journey** — what happens to an input/task from start to output ("a chat request"), optionally
  under conditions ("ultra-low-latency setup"), with forks where the path branches;
- **feature** — how a feature is integrated ("P/D disaggregation"): what switches it on, the
  path with the feature on (steps marked added/changed vs the default path) and its hook points;
- **change** — where a planned change would touch the code ("add a MoE optimization for an ASIC"):
  ordered touch points, existing examples to follow, risks.

Each step belongs to a component of the diagram level it is drawn on, and carries a short call
trail (function-level hops with code locators) for "more detail". Diving into a step makes a
sub-walkthrough on that component's own diagram, linked to its parent step.

Generation is two passes: the chat agent traces the real code (tools, read-only), then a
structured call turns its notes into a `Walkthrough`; `postprocess` keeps only real component ids
and verified code locators.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .codebrowse import resolve_locator
from .explain.repo_tools import TOOL_SPECS, RepoTools
from .explain.schemas import Level, Part
from .explain.tasks import _chain_text, _header, project_docs
from .indexer import outline_for_llm

Kind = Literal["journey", "feature", "change"]
StepKind = Literal["step", "hook", "change", "example"]
Diff = Literal["same", "added", "changed"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Hop(_Strict):
    text: str                      # <= 12 words: one function-level hop ("Scheduler.handle_generate_request queues it")
    code: str                      # locator "<module>:<Symbol>" / file path, or ""


class WStep(_Strict):
    id: str                        # short slug, unique in the walkthrough
    part: str                      # id of a component on this diagram level ("" when `outside` is set)
    kind: StepKind                 # step (journey/feature), hook (feature hook point), change (touch point), example (code to follow)
    action: str                    # <= 12 words: what happens here
    detail: str                    # 1-2 sentences
    handoff: str                   # <= 6 words: what is passed to the next step ("" if nothing / change plans)
    code: list[str]                # 0-2 locators for this step
    trail: list[Hop]               # 0-6 function-level hops ("more detail")
    note: str                      # "" or one sentence (why it's latency-critical, a pitfall, ...)
    diff: Diff                     # vs the default path: same / added / changed (always "same" for plain journeys)
    outside: str = ""              # D-040b: a system outside this codebase where the step happens ("SGLang", "the client")


class Branch(_Strict):
    at: str                        # step id where the path forks
    condition: str                 # <= 10 words: when this branch is taken
    steps: list[WStep]             # the alternative steps
    rejoin: str                    # step id where it joins the main path again ("" = it ends separately)


class Walkthrough(_Strict):
    kind: Kind
    title: str                     # <= 10 words
    trigger: str                   # one line: the input / starting point (or the change's goal)
    outcome: str                   # one line: what comes out / what the change achieves
    conditions: list[str]          # 0-5 switches, flags or settings this walkthrough assumes
    steps: list[WStep]             # 3-12, in order (the main path)
    branches: list[Branch]         # 0-4
    risks: list[str]               # 0-4 (mostly change plans; open questions)


class Suggestion(_Strict):
    kind: Kind
    title: str                     # <= 10 words
    question: str                  # the request, as the user would ask it


class Suggestions(_Strict):
    items: list[Suggestion]        # 3-5


# ---------------------------------------------------------------- prompts

TRACE_SYSTEM = """You trace how something works in a codebase so it can be drawn as a walkthrough on an
architecture diagram. Read the real code with your tools before writing anything; never guess.

Write plain notes, not prose for a reader:
- For a JOURNEY (what happens to an input/request/task): the ordered steps from entry to output.
  For each: the component (one of the listed components), what happens, the functions involved
  with repo-relative file:line, what is handed to the next step, and the conditions where the
  path forks (what happens on each side). If conditions/settings are given, follow the path they
  imply and note how it differs from the default path.
- For a FEATURE (how something is integrated): what switches it on (flags/config/launch), the path
  with it on, which steps are added or changed compared with the default path, and its hook points
  into existing components (file:line).
- For a CHANGE (adding/modifying something): the touch points in order (component, file, class or
  function, what to add/change), the closest existing implementations to follow (file:line), how
  it fits on the request path, and risks or open questions.
Keep it concrete and compact: names, files, lines."""

WALK_SYSTEM = """Turn tracing notes into a walkthrough drawn on an architecture diagram.

- kind: journey | feature | change (as the request implies; feature = how something is integrated,
  change = where a planned change would touch the code).
- kind: decide from the request; there is no other hint. "How is X integrated / how does it work with
  Y" = feature; "what happens when / how does a request flow" = journey; "what would I change / how
  would I add" = change.
- steps: 3-12 in order along the main path. part = the id of the component (from the listed
  components) where the step happens — copy ids exactly; consecutive steps may share a component.
  When a step happens OUTSIDE this codebase (another program it integrates with, a model, a client,
  hardware, a service), set part "" and outside = that system's short name (e.g. "SGLang", "Kimi
  model", "client"); keep such steps to what matters for the integration.
  kind: "step" for journeys and feature paths, "hook" for a feature's hook points, "change" for a
  change plan's touch points, "example" for existing code a change should follow.
- action <= 12 words; detail 1-2 sentences; handoff <= 6 words (what passes to the next step, ""
  for change plans); note: "" or one sentence (why it matters, e.g. on the latency-critical path).
- diff: "added"/"changed" when a feature or the given conditions add or change a step versus the
  default path, otherwise "same".
- code: 0-2 locators per step; trail: 0-6 function-level hops, each <= 12 words with a locator.
  Locators: "<module>:<Symbol>" or "<module>:<Class.method>" with module names from the outline,
  or a repo-relative file path. Copy names from the notes/outline; use "" if unsure. Never invent.
- branches: 0-4 forks: at = the step id where it forks, condition <= 10 words, the alternative
  steps, rejoin = the step id where it rejoins ("" if it ends separately).
- conditions: switches/settings assumed, each a SHORT tag of at most 6 words ("stream=true", "Ascend
  UDMA link", "speculative decoding off"); [] if none. Put any longer explanation in detail/note.
- trigger/outcome: one line each. risks: 0-4 short items (change plans, open questions).
Plain text, no markdown."""

SUGGEST_SYSTEM = """Suggest 3-5 walkthroughs a newcomer would most want for this codebase, as requests they
might type: the main journey of its core input (e.g. "What happens to a chat request from the HTTP
call to the streamed tokens?"), one or two other important flows (startup/loading, a background
process), one feature integration ("How is X integrated?") and, if natural, one change plan ("What
would I touch to add Y?"). kind: journey | feature | change; title <= 10 words. Use only things that
appear in the input."""


def _components_text(level: Level) -> str:
    return "\n".join(f"- [{p.id}] {p.name} — {p.tagline} (code: {', '.join(p.packages[:6])})" for p in level.parts)


def walkthrough_id(level_path: str, question: str, parent: dict | None) -> str:
    key = f"{level_path}|{question.strip().lower()}|{(parent or {}).get('wid', '')}:{(parent or {}).get('step', '')}"
    slug = re.sub(r"[^a-z0-9]+", "-", question.lower()).strip("-")[:32].strip("-") or "walkthrough"
    return f"{slug}-{hashlib.sha1(key.encode()).hexdigest()[:8]}"


def suggest(provider, index: dict, level: Level, chain: list[Part], emit=print, exclude: list[str] | None = None) -> Suggestions:
    user = (f"{_header(index)}\nScope: {_chain_text(index, chain) if chain else 'the whole system'}\n\n"
            f"Components:\n{_components_text(level)}\n\n"
            f"<outline>\n{outline_for_llm(index, 20_000, chain[-1].packages if chain else None)}\n</outline>")
    if not chain:
        user += f"\n\n{project_docs(Path(index['repo']), 3000)}"
    if exclude:
        user += "\n\nAlready suggested (propose DIFFERENT ones):\n" + "\n".join(f"- {t}" for t in exclude[:20])
    emit("Suggesting walkthroughs…")
    out = provider.structured(SUGGEST_SYSTEM, user, Suggestions, emit)
    out.items = out.items[:5]
    return out


def generate(provider, index: dict, level: Level, chain: list[Part], question: str, kind: str | None,
             emit=print, parent_context: str = "", layout_provider=None) -> tuple[Walkthrough, dict]:
    """Trace (agent with read-only repo tools) then structure. Returns (walkthrough, code refs).
    `layout_provider` (optional) does the mechanical second pass, e.g. the same model at low effort."""
    where = _chain_text(index, chain) if chain else "the whole system"
    components = _components_text(level)
    ask = question.strip() + (f"\n(Treat it as a {kind}.)" if kind else "")
    context = (f"{_header(index)}\nDiagram level: {where}\nComponents on it (use these ids):\n{components}\n"
               + (f"\n{parent_context}\n" if parent_context else ""))
    emit(f"Tracing “{question.strip()[:80]}” through the code…")
    tools = RepoTools(index)
    notes = provider.chat(f"{TRACE_SYSTEM}\n\n{context}", [{"role": "user", "content": ask}], TOOL_SPECS, tools.run,
                          emit, workdir=index["repo"], capabilities={})
    emit("Laying it out on the diagram…")
    # The code reading happened in the trace; a short outline only helps name locators exactly.
    outline = outline_for_llm(index, 10_000, chain[-1].packages if chain else None)
    user = f"{context}\nRequest: {ask}\n\n<notes>\n{notes}\n</notes>\n\n<outline>\n{outline}\n</outline>"
    wt = (layout_provider or provider).structured(WALK_SYSTEM, user, Walkthrough, emit)
    return postprocess(wt, index, level, kind)


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:30] or "s"


def postprocess(wt: Walkthrough, index: dict, level: Level, kind: str | None = None) -> tuple[Walkthrough, dict]:
    """Real component ids only, unique step ids, verified locators (unverified ones dropped)."""
    parts = {p.id for p in level.parts}
    refs: dict[str, dict] = {}
    seen: set[str] = set()

    def loc_ok(loc: str) -> bool:
        if not loc:
            return False
        if loc in refs:
            return True
        hit = resolve_locator(index, loc)
        if hit:
            refs[loc] = hit
        return bool(hit)

    def fix(steps: list[WStep]) -> list[WStep]:
        out = []
        for s in steps:
            outside = (s.outside or "").strip()[:40] if s.part not in parts else ""
            if s.part not in parts and not outside:
                continue
            sid = _slug(s.id or s.action)
            while sid in seen:
                sid += "-2"
            seen.add(sid)
            out.append(WStep(id=sid, part=s.part if not outside else "", outside=outside, kind=s.kind, action=s.action, detail=s.detail, handoff=s.handoff,
                             code=[c for c in s.code[:2] if loc_ok(c)],
                             trail=[Hop(text=h.text, code=h.code if loc_ok(h.code) else "") for h in s.trail[:6]],
                             note=s.note, diff=s.diff if (kind or wt.kind) != "journey" or s.diff != "same" else "same"))
        return out

    old_ids = [s.id for s in wt.steps]
    main = fix(wt.steps)
    id_map = dict(zip(old_ids, [s.id for s in main], strict=False)) if len(old_ids) == len(main) else {}
    main_ids = {s.id for s in main}
    branches = []
    for b in wt.branches[:4]:
        at = id_map.get(b.at, b.at)
        if at not in main_ids:
            continue
        rejoin = id_map.get(b.rejoin, b.rejoin)
        steps = fix(b.steps)
        if steps:
            branches.append(Branch(at=at, condition=b.condition, steps=steps, rejoin=rejoin if rejoin in main_ids else ""))
    out = Walkthrough(kind=kind or wt.kind, title=wt.title, trigger=wt.trigger, outcome=wt.outcome,
                      conditions=[c for c in wt.conditions if c.strip()][:5], steps=main, branches=branches, risks=wt.risks[:4])
    return out, refs


def markdown(wt: dict, names: dict[str, str]) -> str:
    """A walkthrough as text (for other assistants / MCP)."""
    label = {"journey": "Journey", "feature": "Feature tour", "change": "Change plan"}.get(wt["kind"], "Walkthrough")
    lines = [f"# {wt['title']} ({label})", f"**Starts:** {wt['trigger']}", f"**Ends:** {wt['outcome']}"]
    if wt.get("conditions"):
        lines.append("**Assumes:** " + "; ".join(wt["conditions"]))
    forks = {}
    for b in wt.get("branches", []):
        forks.setdefault(b["at"], []).append(b)

    def step_lines(s, n):
        tag = {"added": " _(added)_", "changed": " _(changed)_"}.get(s.get("diff"), "")
        kind = {"hook": "hook point · ", "change": "change · ", "example": "example · "}.get(s["kind"], "")
        who = f"{s['outside']} (outside)" if s.get("outside") else names.get(s["part"], s["part"])
        out = [f"{n}. **{who}** — {kind}{s['action']}{tag}", f"   {s['detail']}"]
        if s.get("handoff"):
            out.append(f"   → hands off: {s['handoff']}")
        if s.get("code"):
            out.append("   code: " + ", ".join(f"`{c}`" for c in s["code"]))
        out += [f"   - {h['text']}" + (f" (`{h['code']}`)" if h.get("code") else "") for h in s.get("trail", [])]
        if s.get("note"):
            out.append(f"   _{s['note']}_")
        return out

    for i, s in enumerate(wt["steps"], 1):
        lines += step_lines(s, i)
        for b in forks.get(s["id"], []):
            lines.append(f"   ⑂ **If {b['condition']}:**" + (f" (rejoins at {b['rejoin']})" if b.get("rejoin") else ""))
            for j, bs in enumerate(b["steps"], 1):
                lines += ["   " + ln for ln in step_lines(bs, f"{i}.{j}")]
    if wt.get("risks"):
        lines += ["", "**Risks / open questions:**"] + [f"- {r}" for r in wt["risks"]]
    return "\n".join(lines)
