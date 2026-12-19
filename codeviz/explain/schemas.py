"""Structured outputs of the explain tasks (also the JSON contract for the UI).

The UI is a zoomable diagram (D-011): every zoom level is a `Level` — the parts of one
scope, the links between them, and (below the top) how they connect to the parent's
neighbours (`external_links`, D-014). A part's `explain` feeds the side panel's Explain tab;
diving into a part produces the `Level` for its scope.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

PartKind = Literal["service", "subsystem", "library", "data", "interface", "external"]
Mechanism = Literal["function call", "async task", "IPC / RPC", "HTTP", "queue", "thread / process",
                    "shared memory / GPU", "callback / event", "other"]


class _Strict(BaseModel):
    # extra="forbid" -> additionalProperties: false, required by strict structured outputs
    model_config = ConfigDict(extra="forbid")


# Fields with defaults are newer than the oldest saved levels (D-027): old records load with the
# default, while the LLM schema still requires them (inline_schema marks every property required).

class InterfaceItem(_Strict):
    name: str
    kind: Literal["HTTP API", "CLI", "Python API", "Library API", "IPC / RPC",
                  "Plugin / extension point", "Abstract base class", "Config", "Other"]
    description: str               # one line
    code: str = ""                 # D-029 locator: "<module>:<Symbol>" / "<module>:<Class.method>" / "<file path>"


class KeyCode(_Strict):
    """A place in the code a newcomer should open first (D-029)."""
    name: str                      # short label, e.g. "Scheduler.event_loop_normal"
    code: str                      # locator, same format as InterfaceItem.code
    why: str                       # one short sentence: what it is and why to read it first


class CodeGuide(_Strict):
    """On-demand "start reading here" list for a part or the whole repo (D-029) — used for levels
    generated before key_code existed, and for the repo-wide panel."""
    items: list[KeyCode]


class Explain(_Strict):
    what: list[str]                # 2-4 short bullets: what it does and why it exists
    interfaces: list[InterfaceItem]
    key_terms: list[str]
    key_code: list[KeyCode] = []   # D-029: up to 4 places to start reading


class Part(_Strict):
    id: str                        # short slug, unique within the level
    name: str                      # 1-4 words: the diagram label
    tagline: str                   # <= 12 words, shown on hover / panel header
    kind: PartKind
    packages: list[str]            # group keys from the outline that belong to this part
    can_dive: bool
    explain: Explain


class Link(_Strict):
    source: str                    # part id
    target: str                    # part id
    label: str                     # <= 5 words: what flows
    mechanism: Mechanism


class ExternalLink(_Strict):
    """How a sub-part connects to a neighbour of its parent in the level above (D-014)."""
    external: str                  # id of a part in the parent level (a neighbour of the dived part)
    part: str                      # id of a part in this level
    direction: Literal["in", "out"]  # in: the neighbour sends to `part`; out: `part` sends to it
    label: str                     # <= 5 words: what flows


class Level(_Strict):
    title: str                     # e.g. "SGLang" or "Scheduler"
    parts: list[Part]
    links: list[Link]
    external_links: list[ExternalLink]   # always empty at the top level


# ---- timeline (D-054b): the model's write-up of measured milestones

class MilestoneFeature(_Strict):
    title: str                  # one big update of the week, like a release-note headline
    summary: str                # 1-2 sentences: what it added or changed
    key_commits: list[str]      # 1-4 short hashes of the commits that carried it


class MilestoneNote(_Strict):
    id: str                     # the milestone id it describes (e.g. "2026-W50")
    title: str                  # the feature or change, like a release-note headline (<= 8 words)
    summary: str                # 2-3 sentences: what it added or changed, in architectural terms
    why: str                    # 1 sentence: why it matters for someone working on the codebase
    parts: list[str]            # diagram part ids it affects most
    key_commits: list[str]      # 1-5 short hashes of the commits that carried it
    features: list[MilestoneFeature] = []   # each distinct big update of the week, biggest first


class MilestoneNotes(_Strict):
    milestones: list[MilestoneNote]
