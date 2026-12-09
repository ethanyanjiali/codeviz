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


class InterfaceItem(_Strict):
    name: str
    kind: Literal["HTTP API", "CLI", "Python API", "Library API", "IPC / RPC",
                  "Plugin / extension point", "Abstract base class", "Config", "Other"]
    description: str               # one line


class Explain(_Strict):
    what: list[str]                # 2-4 short bullets: what it does and why it exists
    interfaces: list[InterfaceItem]
    key_terms: list[str]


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
