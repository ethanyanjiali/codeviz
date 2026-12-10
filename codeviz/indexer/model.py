"""Data model of the static index (one ModuleInfo per source file).

The index is serialised with dataclasses.asdict, so these fields are also the
JSON contract consumed by views.py, the explain tasks and the web UI.
"""

from __future__ import annotations

from dataclasses import dataclass, field

@dataclass
class FuncInfo:
    name: str
    line: int
    end_line: int
    signature: str
    doc: str = ""
    is_async: bool = False
    decorators: list[str] = field(default_factory=list)


@dataclass
class ClassInfo:
    name: str
    line: int
    end_line: int
    bases: list[str]
    doc: str = ""
    kind: str = "class"   # class | interface | struct | trait | enum | type
    methods: list[FuncInfo] = field(default_factory=list)


@dataclass
class ModuleInfo:
    name: str            # python: dotted module name; others: repo path without extension
    path: str            # repo-relative path
    lang: str
    parts: list[str]     # hierarchy used for grouping in the package graph
    loc: int
    ns: str = "path"     # "py": grouped by dotted package names; "path": by directories
    doc: str = ""
    imports: list[str] = field(default_factory=list)      # resolved intra-repo module names
    ext_imports: list[str] = field(default_factory=list)  # external packages
    ext_import_paths: list[str] = field(default_factory=list)  # full dotted external imports (D-034; compare)
    classes: list[ClassInfo] = field(default_factory=list)
    functions: list[FuncInfo] = field(default_factory=list)
    is_entry: bool = False
    entry_reasons: list[str] = field(default_factory=list)
    parse_error: str = ""


def group_key(m: dict | ModuleInfo, depth: int) -> str:
    parts = m["parts"] if isinstance(m, dict) else m.parts
    ns = m["ns"] if isinstance(m, dict) else m.ns
    return ("." if ns == "py" else "/").join(parts[:depth])
