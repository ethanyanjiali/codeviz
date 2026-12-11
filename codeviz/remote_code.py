"""Reading code on another machine during a chat (D-043).

A comparison can include codebases on a connected dev box. Matrix generation stays snapshot-based
(D-035), but the comparison *chat* should read the real code on every side. This module reaches a
box's code through the desktop app's agent gateway (D-038), which forwards only read-only knowledge
API calls, and only for connections the user shared with tools.

- `gateway()`: a gateway client from the discovery file, or None (desktop app not running).
- `RemoteRepoTools`: the same four read-only tools as `RepoTools` (list_dir, read_file, search,
  find_symbol), executed on the box through `POST .../tool`. Older box backends without that endpoint
  fall back to the /file, /search and /symbols endpoints.
- `source_access(...)`: for each codebase in a comparison, whether its source is available to the
  selected provider and, if not, which action fixes it (D-044): allow (a per-comparison grant),
  connect, relink (the connection id is gone), switch_provider, open_app.
- `resolve(...)`: live tools for the available ones, the reason for the rest.
- `scoped_mcp(...)`: a stdio MCP server spec (`codeviz mcp` in scoped mode) that gives CLI agents
  (Claude Code, Codex) the same tools, limited to the codebases in this chat.
- `turn_access(...)`: after a turn, what actually ran per codebase (read / failed / unused / blocked).

Grants (D-044): the user can allow one comparison to read one dev-box codebase without sharing the
whole connection with every tool. The desktop app stores the grant and the gateway enforces it:
only `/tool` calls with a read-only tool, for that machine + repo, carrying the comparison id in
`X-Codeviz-Grant`. The comparison id is the grant's scope.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse

from .explain.repo_tools import TOOL_SPECS
from .mcp_server import Client, ToolError, discovery_file

TOOL_NAMES = [s["name"] for s in TOOL_SPECS]
MCP_SERVER = "codeviz_remote"


def gateway() -> Client | None:
    """The desktop app's agent gateway, or None when it isn't running (web-only/headless backend)."""
    try:
        info = json.loads(discovery_file().read_text())
        if not (info.get("agent_url") and info.get("agent_token_file")):
            return None
        with open(info["agent_token_file"]) as f:
            c = Client(info["agent_url"], f.read().strip(), gateway=True)
        c.get("/v1/health", timeout=5)
        return c
    except (OSError, ValueError, ToolError):
        return None


class RemoteRepoTools:
    """RepoTools semantics for a codebase on another machine, via the gateway."""

    def __init__(self, client: Client, machine: str, rid: str, grant: str | None = None):
        self.client, self.machine, self.rid, self.grant = client, machine, rid, grant
        self._legacy = False
        self.usage: list[dict] = []          # [{tool, ok, hit}] — what actually ran (D-044)

    @property
    def _headers(self) -> dict:
        return {"X-Codeviz-Grant": self.grant} if self.grant else {}

    def _path(self, rest: str) -> str:
        q = urllib.parse.quote
        return f"/v1/codebases/{q(self.machine)}/{q(self.rid)}{rest}"

    def run(self, name: str, args: dict) -> str:
        if name not in TOOL_NAMES:
            raise ValueError(f"Unknown tool: {name}")
        try:
            out = self._run(name, args)
        except ValueError as e:
            self.usage.append({"tool": name, "ok": False, "error": str(e)[:200]})
            raise
        self.usage.append({"tool": name, "ok": not out.startswith("Error"), "hit": is_source(name, out)})
        return out

    def _run(self, name: str, args: dict) -> str:
        if not self._legacy:
            try:
                return self.client.post(self._path("/tool"), {"name": name, "args": args}, timeout=90,
                                       headers=self._headers)["text"]
            except ToolError as e:
                if "Not a Codeviz agent API path" not in str(e) and "Not Found" not in str(e):
                    raise ValueError(str(e)) from e
                self._legacy = True              # an older app or box backend: no /tool endpoint
        return self._legacy_run(name, args)

    def _legacy_run(self, name: str, args: dict) -> str:
        q = urllib.parse.quote
        try:
            if name == "read_file":
                rest = f"/file?path={q(args['path'])}&start={int(args.get('start_line') or 1)}"
                if args.get("end_line"):
                    rest += f"&end={int(args['end_line'])}"
                return self.client.get(self._path(rest), headers=self._headers)["markdown"]
            if name == "search":
                return self.client.get(self._path(f"/search?q={q(args['pattern'])}"), headers=self._headers)["markdown"] + \
                    "\n_(literal search over the whole codebase: this machine's Codeviz is older)_"
            if name == "find_symbol":
                return self.client.get(self._path(f"/symbols?name={q(args['name'])}"), headers=self._headers)["markdown"]
        except ToolError as e:
            raise ValueError(str(e)) from e
        return "list_dir isn't available for this codebase (its machine runs an older Codeviz); use search instead."


def is_source(name: str, out: str) -> bool:
    """Did a tool call return source excerpts (not an error, an empty search or a folder listing)?"""
    if out.startswith("Error") or name == "list_dir":
        return False
    low = out[:200].lower()
    misses = ("no match", "no symbol named", "not a file", "not a directory", "invalid regex", "not found",
              "list_dir isn't available")
    return bool(out.strip()) and not any(low.startswith(m) for m in misses)


PROVIDER_REASON = ("the selected model provider can't use Codeviz's remote code tools "
                   "(switch to Claude Code, Codex or an API provider)")
ACTIONS = {"needs_grant": "allow", "offline": "connect", "stale": "relink", "provider": "switch_provider",
           "no_desktop": "open_app", "gateway_error": "open_app"}


def source_access(members: list[dict], keys: list[str], mode: str | None, scope: str | None = None,
                  client_factory=gateway) -> tuple[dict[str, dict], Client | None]:
    """Per key: {"status", "reason", "action", "via", "backend", "repo", "host"}.

    status: local | available | needs_grant | offline | stale | provider | no_desktop | gateway_error.
    `via` (when available): "grant" (this comparison's grant) or "shared" (the connection is shared
    with every tool). `mode` is how the provider can use extra tools: "tools", "mcp" or None."""
    out: dict[str, dict] = {}
    remote = []
    for k, m in zip(keys, members, strict=False):
        if m.get("backend", "local") == "local":
            out[k] = {"status": "local"}
        else:
            remote.append((k, m))
    if not remote:
        return out, None

    def put(k, m, status, reason="", via=None):
        out[k] = {"status": status, "reason": reason, "action": ACTIONS.get(status), "via": via,
                  "backend": m["backend"], "repo": m["repo"], "host": m.get("host") or m.get("name") or m["backend"]}

    if mode is None:
        for k, m in remote:
            put(k, m, "provider", PROVIDER_REASON)
        return out, None
    client = client_factory()
    if client is None:
        for k, m in remote:
            put(k, m, "no_desktop", "the Codeviz desktop app isn't running, so dev boxes can't be reached")
        return out, None
    try:
        q = urllib.parse.quote(scope or "")
        info = client.get(f"/v1/access?scope={q}", timeout=5)
    except ToolError as e:
        if "Not a Codeviz agent API path" in str(e) or "Not Found" in str(e):
            info = None                                  # older desktop app: no grants, health only
        else:
            for k, m in remote:
                put(k, m, "gateway_error", f"the agent gateway failed ({e})")
            return out, None
    if info is None:
        try:
            health = client.get("/v1/health", timeout=5)
        except ToolError as e:
            for k, m in remote:
                put(k, m, "gateway_error", f"the agent gateway failed ({e})")
            return out, None
        conns = {m["id"]: {**m, "shared": True} for m in health.get("machines", []) if m["id"] != "local"}
        grants, known = set(), None                     # can't tell "unshared" from "gone"
    else:
        conns = {c["id"]: c for c in info.get("connections", [])}
        grants = {(g["machine"], g["repo"]) for g in info.get("grants", [])}
        known = True
    for k, m in remote:
        host = m.get("host") or m.get("name") or m["backend"]
        c = conns.get(m["backend"])
        if c is None and known:
            put(k, m, "stale", f"the saved connection for {host} no longer exists (it was removed or re-added); "
                               "re-link this codebase to a current connection")
            continue
        granted = (m["backend"], m["repo"]) in grants
        if c is None or not (c.get("shared") or granted):
            put(k, m, "needs_grant", f"{host} isn't allowed for this comparison yet: allow it to read this "
                                     "codebase's source (read-only)")
        elif c.get("state") != "connected":
            put(k, m, "offline", f"{host} is {c.get('state') or 'offline'} (connect it in Codeviz)")
        else:
            put(k, m, "available", via="shared" if c.get("shared") else "grant")
    return out, client


def resolve(members: list[dict], keys: list[str], mode: str | None, client_factory=gateway,
            scope: str | None = None) -> tuple[dict[str, RemoteRepoTools], dict[str, str]]:
    """For each remote member ({"backend": <connection id>, "repo", "host"}): live tools or why not."""
    acc, client = source_access(members, keys, mode, scope, client_factory)
    tools, missing = {}, {}
    for k, a in acc.items():
        if a["status"] == "available":
            tools[k] = RemoteRepoTools(client, a["backend"], a["repo"], grant=scope)
        elif a["status"] != "local":
            missing[k] = a["reason"]
    return tools, missing


def turn_access(keys: list[str], external: set[str], remote: dict[str, RemoteRepoTools],
                missing: dict[str, str], usage: list[dict] | None = None, mcp_started: bool | None = None
                ) -> dict[str, str]:
    """What actually happened per codebase this turn:
    "local" | "read" (source excerpts came back) | "unused" (allowed, never called) |
    "failed: why" (called, nothing usable came back, or the MCP server never started) | "blocked: why"."""
    by_key: dict[str, list[dict]] = {}
    for k, t in remote.items():
        by_key.setdefault(k, []).extend(t.usage)
    for u in usage or []:
        if u.get("key"):
            by_key.setdefault(u["key"], []).append(u)
    out = {}
    for k in keys:
        if k not in external:
            out[k] = "local"
        elif k in missing:
            out[k] = f"blocked: {missing[k]}"
        elif k not in remote:
            out[k] = "blocked: its code is on another machine"
        else:
            calls = by_key.get(k, [])
            if any(c.get("hit") for c in calls):
                out[k] = "read"
            elif calls:
                errs = [c.get("error") for c in calls if c.get("error")]
                out[k] = f"failed: {errs[-1] if errs else 'the reads returned no source'}"
            elif mcp_started is False:
                out[k] = "failed: the agent couldn't start Codeviz's remote code tools (MCP server didn't load)"
            else:
                out[k] = "unused"
    return out


def scoped_mcp(scope: dict[str, str], grant: str | None = None, usage_file: str | None = None) -> dict:
    """A stdio MCP server exposing list_dir/read_file/search/find_symbol for `scope`
    ({key: "<machine>/<repo id>"}) only. Runs this same Python (`-m codeviz mcp`). `grant` is the
    comparison id sent as X-Codeviz-Grant; `usage_file` collects what ran (D-044)."""
    env = {"CODEVIZ_MCP_SCOPE": json.dumps(scope), "CODEVIZ_DISCOVERY": str(discovery_file())}
    if grant:
        env["CODEVIZ_MCP_GRANT"] = grant
    if usage_file:
        env["CODEVIZ_MCP_USAGE"] = usage_file
    if os.environ.get("PYTHONPYCACHEPREFIX"):
        env["PYTHONPYCACHEPREFIX"] = os.environ["PYTHONPYCACHEPREFIX"]
    return {"name": MCP_SERVER, "command": sys.executable, "args": ["-m", "codeviz", "mcp"], "env": env,
            "tools": list(TOOL_NAMES)}
