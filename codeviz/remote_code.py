"""Reading code on another machine during a chat (D-043).

A comparison can include codebases on a connected dev box. Matrix generation stays snapshot-based
(D-035), but the comparison *chat* should read the real code on every side. This module reaches a
box's code through the desktop app's agent gateway (D-038), which forwards only read-only knowledge
API calls, and only for connections the user shared with tools.

- `gateway()`: a gateway client from the discovery file, or None (desktop app not running).
- `RemoteRepoTools`: the same four read-only tools as `RepoTools` (list_dir, read_file, search,
  find_symbol), executed on the box through `POST .../tool`. Older box backends without that endpoint
  fall back to the /file, /search and /symbols endpoints.
- `resolve(...)`: for each remote codebase in a chat, either live tools or the reason it can't be read.
- `scoped_mcp(...)`: a stdio MCP server spec (`codeviz mcp` in scoped mode) that gives CLI agents
  (Claude Code, Codex) the same tools, limited to the codebases in this chat.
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

    def __init__(self, client: Client, machine: str, rid: str):
        self.client, self.machine, self.rid = client, machine, rid
        self._legacy = False

    def _path(self, rest: str) -> str:
        q = urllib.parse.quote
        return f"/v1/codebases/{q(self.machine)}/{q(self.rid)}{rest}"

    def run(self, name: str, args: dict) -> str:
        if name not in TOOL_NAMES:
            raise ValueError(f"Unknown tool: {name}")
        if not self._legacy:
            try:
                return self.client.post(self._path("/tool"), {"name": name, "args": args}, timeout=90)["text"]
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
                return self.client.get(self._path(rest))["markdown"]
            if name == "search":
                return self.client.get(self._path(f"/search?q={q(args['pattern'])}"))["markdown"] + \
                    "\n_(literal search over the whole codebase: this machine's Codeviz is older)_"
            if name == "find_symbol":
                return self.client.get(self._path(f"/symbols?name={q(args['name'])}"))["markdown"]
        except ToolError as e:
            raise ValueError(str(e)) from e
        return "list_dir isn't available for this codebase (its machine runs an older Codeviz); use search instead."


def resolve(members: list[dict], keys: list[str], mode: str | None, client_factory=gateway
            ) -> tuple[dict[str, RemoteRepoTools], dict[str, str]]:
    """For each remote member ({"backend": <connection id>, "repo", "host"}): live tools or why not.

    `mode` is how the provider can use extra tools: "tools" (it runs Codeviz's tool specs), "mcp"
    (a CLI agent that can load an MCP server) or None (neither)."""
    remote = [(k, m) for k, m in zip(keys, members, strict=False) if m.get("backend", "local") != "local"]
    if not remote:
        return {}, {}
    where = {k: m.get("host") or m.get("name") or m["backend"] for k, m in remote}
    if mode is None:
        return {}, {k: "the selected model provider can't use Codeviz's remote code tools "
                       "(use Claude Code, Codex or an API provider)" for k, _ in remote}
    client = client_factory()
    if client is None:
        return {}, {k: "the Codeviz desktop app isn't running, so dev boxes can't be reached" for k, _ in remote}
    try:
        machines = {m["id"]: m for m in client.get("/v1/health", timeout=5).get("machines", [])}
    except ToolError as e:
        return {}, {k: f"the agent gateway failed ({e})" for k, _ in remote}
    tools, missing = {}, {}
    for k, m in remote:
        st = machines.get(m["backend"])
        if st is None:
            missing[k] = (f"{where[k]} isn't shared with tools (Settings → Connections → "
                          "\"Let tools on this Mac query this box\")")
        elif st.get("state") != "connected":
            missing[k] = f"{where[k]} is {st.get('state') or 'offline'} (connect it in Codeviz)"
        else:
            tools[k] = RemoteRepoTools(client, m["backend"], m["repo"])
    return tools, missing


def scoped_mcp(scope: dict[str, str]) -> dict:
    """A stdio MCP server exposing list_dir/read_file/search/find_symbol for `scope`
    ({key: "<machine>/<repo id>"}) only. Runs this same Python (`-m codeviz mcp`)."""
    env = {"CODEVIZ_MCP_SCOPE": json.dumps(scope), "CODEVIZ_DISCOVERY": str(discovery_file())}
    if os.environ.get("PYTHONPYCACHEPREFIX"):
        env["PYTHONPYCACHEPREFIX"] = os.environ["PYTHONPYCACHEPREFIX"]
    return {"name": MCP_SERVER, "command": sys.executable, "args": ["-m", "codeviz", "mcp"], "env": env,
            "tools": list(TOOL_NAMES)}
