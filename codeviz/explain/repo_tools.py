"""Path-confined tools the LLM uses to read a repository (+ an opt-in shell tool).

`RepoTools.run(name, args)` is the single dispatch point handed to `Provider.chat`;
`TOOL_SPECS` are the provider-neutral read-only tool schemas. `SHELL_SPEC` (run_command) is only
offered when the user enabled the chat agent's Shell capability (D-026); RepoTools refuses it
otherwise.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

MAX_READ_LINES = 400
MAX_HITS = 60
SHELL_TIMEOUT_S = 120
SHELL_MAX_OUTPUT = 20_000

TOOL_SPECS = [
    {"name": "list_dir",
     "description": "List a directory in the repository (path relative to the repo root; '' for root).",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                    "required": ["path"], "additionalProperties": False}},
    {"name": "read_file",
     "description": f"Read lines of a file, with line numbers. At most {MAX_READ_LINES} lines per call; "
                    "read the relevant region rather than whole large files.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}},
         "required": ["path", "start_line", "end_line"], "additionalProperties": False}},
    {"name": "search",
     "description": f"Regex search over indexed source files. `path` ('' for all) limits it to a "
                    f"subdirectory or file. Returns up to {MAX_HITS} 'file:line: text' hits.",
     "parameters": {"type": "object", "properties": {
         "pattern": {"type": "string"}, "path": {"type": "string"}},
         "required": ["pattern", "path"], "additionalProperties": False}},
    {"name": "find_symbol",
     "description": "Locate a class/type, method or function by exact name using the static index.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}},
                    "required": ["name"], "additionalProperties": False}},
]


SHELL_SPEC = {
    "name": "run_command",
    "description": f"Run a shell command (zsh/bash) with the repository root as the working directory, e.g. "
                   f"`git log -5 -- path`, `rg pattern`, or running a script. Times out after "
                   f"{SHELL_TIMEOUT_S}s; output is truncated to {SHELL_MAX_OUTPUT} characters.",
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                   "required": ["command"], "additionalProperties": False}}


class RepoTools:
    def __init__(self, index: dict, shell: bool = False):
        self.index = index
        self.repo = Path(index["repo"]).resolve()
        self.shell = shell

    def run(self, name: str, args: dict) -> str:
        if name == "list_dir":
            return self.list_dir(args.get("path", ""))
        if name == "read_file":
            return self.read_file(args["path"], int(args.get("start_line") or 1),
                                  int(args["end_line"]) if args.get("end_line") else None)
        if name == "search":
            return self.search(args["pattern"], args.get("path", ""))
        if name == "find_symbol":
            return self.find_symbol(args["name"])
        if name == "run_command":
            if not self.shell:
                raise ValueError("Shell is not enabled for this chat")
            return self.run_command(args["command"])
        raise ValueError(f"Unknown tool: {name}")

    def run_command(self, command: str) -> str:
        try:
            r = subprocess.run(command, shell=True, cwd=self.repo, capture_output=True, text=True,
                               timeout=SHELL_TIMEOUT_S, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return f"(timed out after {SHELL_TIMEOUT_S}s)"
        out = (r.stdout + (("\n[stderr]\n" + r.stderr) if r.stderr else "")).strip()
        if len(out) > SHELL_MAX_OUTPUT:
            out = out[:SHELL_MAX_OUTPUT] + f"\n… (truncated, {len(out)} chars total)"
        return f"exit code {r.returncode}\n{out}"

    def _safe(self, rel: str) -> Path:
        p = (self.repo / (rel or "").lstrip("/")).resolve()
        if p != self.repo and self.repo not in p.parents:
            raise ValueError("path escapes the repository")
        return p

    def list_dir(self, path: str = "") -> str:
        p = self._safe(path)
        if not p.is_dir():
            return f"Not a directory: {path}"
        items = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name))
        out = [f"{x.name}/" if x.is_dir() else x.name for x in items if not x.name.startswith(".")]
        return "\n".join(out[:300]) or "(empty)"

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        p = self._safe(path)
        if not p.is_file():
            return f"Not a file: {path}"
        lines = p.read_text(errors="replace").splitlines()
        start = max(1, start_line)
        end = min(len(lines), end_line or start + 249, start + MAX_READ_LINES - 1)
        body = "\n".join(f"{i:>6}  {lines[i - 1]}" for i in range(start, end + 1))
        more = f"\n... ({len(lines) - end} more lines)" if end < len(lines) else ""
        return f"{path} [{start}-{end} of {len(lines)}]\n{body}{more}"

    def search(self, pattern: str, path: str = "") -> str:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            return f"Invalid regex: {e}"
        base = self._safe(path)
        if base.is_file():
            files = [base]
        else:
            prefix = "" if base == self.repo else str(base.relative_to(self.repo)) + "/"
            files = [self.repo / m["path"] for m in self.index["modules"].values()
                     if m["path"].startswith(prefix)]
        hits: list[str] = []
        for f in files:
            try:
                for i, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{f.relative_to(self.repo)}:{i}: {line.strip()[:200]}")
                        if len(hits) >= MAX_HITS:
                            return "\n".join(hits) + f"\n... (truncated at {MAX_HITS} hits; narrow the search)"
            except OSError:
                continue
        return "\n".join(hits) or "No matches."

    def find_symbol(self, name: str) -> str:
        out: list[str] = []
        for m in self.index["modules"].values():
            for c in m["classes"]:
                if c["name"] == name:
                    out.append(f"{c['kind']} {name} in {m['name']} ({m['path']}:{c['line']})")
                for meth in c["methods"]:
                    if meth["name"] == name:
                        out.append(f"method {c['name']}.{name}{meth['signature']} at {m['path']}:{meth['line']}")
            for f in m["functions"]:
                if f["name"] == name:
                    out.append(f"function {name}{f['signature']} at {m['path']}:{f['line']}")
        return "\n".join(out[:40]) or f"No symbol named {name!r} in the index."
