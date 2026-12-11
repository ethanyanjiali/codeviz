"""`codeviz mcp` — an MCP server (stdio) that lets other assistants ask Codeviz about codebases
(D-038): a knowledge-management app's chat, Codex, Claude Code, any MCP client.

Tools: list_codebases, codebase_overview, component_detail, ask_codebase (+ get_answer),
search_code, read_code, find_symbol. Results are Markdown for the model to read.

Where it gets answers, in order:
1. The desktop app's **agent gateway** (`agent_url` + token file in the discovery file
   `~/Library/Application Support/Codeviz/server.json`): this Mac's codebases and those on
   connected dev boxes that the user shared with tools (Settings → Connections).
2. The desktop app's local backend (`url` in the discovery file): this Mac's codebases.
3. Neither running: start a headless local backend for this session (this Mac's codebases).

Scoped mode (D-043): with `CODEVIZ_MCP_SCOPE={"<key>": "<machine>/<repo id>", ...}` it offers only
list_dir / read_file / search / find_symbol (same semantics as the in-app RepoTools), for those
codebases only, addressed by key, through the gateway. Codeviz starts it this way for a CLI agent
(Claude Code, Codex) chatting about a comparison that includes a dev-box codebase.

Protocol: JSON-RPC 2.0 over newline-delimited stdio (MCP `initialize`, `tools/list`,
`tools/call`, `ping`). Standard library only.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PROTOCOL = "2025-06-18"
ASK_WAIT_S = 240            # ask_codebase waits this long, then hands back a job id for get_answer

TOOLS = [
    {"name": "list_codebases",
     "description": "List the codebases Codeviz knows (on this Mac and on connected dev boxes), with size, languages "
                    "and a one-line architecture summary. Use the returned `id` with the other tools.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "codebase_overview",
     "description": "What a codebase does and how it is organized: README gist, main components (what each does, its "
                    "interfaces and code location) and how they connect. Instant; from Codeviz's saved diagrams.",
     "inputSchema": {"type": "object", "properties": {"codebase": {"type": "string", "description": "id from list_codebases"}},
                     "required": ["codebase"], "additionalProperties": False}},
    {"name": "component_detail",
     "description": "One component of a codebase: what it does, interfaces, where to start reading, which folders hold "
                    "it, and its sub-components. `component` is a path of component ids from codebase_overview, e.g. "
                    "'scheduler' or 'scheduler/batch'.",
     "inputSchema": {"type": "object", "properties": {"codebase": {"type": "string"}, "component": {"type": "string"}},
                     "required": ["codebase", "component"], "additionalProperties": False}},
    {"name": "ask_codebase",
     "description": "Ask a specific question about how something is implemented. An agent reads the actual code and "
                    "answers with file:line citations. Takes about 30-120 seconds and uses the user's AI on the machine "
                    "that has the code. Optionally focus it on a component path. If it isn't done in time you get a "
                    "job id: call get_answer with it.",
     "inputSchema": {"type": "object", "properties": {"codebase": {"type": "string"}, "question": {"type": "string"},
                                                      "component": {"type": "string"}},
                     "required": ["codebase", "question"], "additionalProperties": False}},
    {"name": "trace_walkthrough",
     "description": "A walkthrough of how something flows through a codebase, or where a change would go: a journey "
                    "('what happens to a chat request?', optionally under conditions like 'in a low-latency setup'), a "
                    "feature tour ('how is P/D disaggregation integrated?') or a change plan ('what would I touch to add a "
                    "MoE kernel for a new accelerator?'). Returns ordered steps per component with code locations, forks "
                    "and risks. Reads the code; takes 1-3 minutes (returns a job id for get_answer if longer).",
     "inputSchema": {"type": "object", "properties": {"codebase": {"type": "string"}, "question": {"type": "string"},
                                                      "kind": {"type": "string", "enum": ["journey", "feature", "change"]}},
                     "required": ["codebase", "question"], "additionalProperties": False}},
    {"name": "get_answer",
     "description": "Fetch the answer of an ask_codebase call that was still running (pass the job id it returned).",
     "inputSchema": {"type": "object", "properties": {"job": {"type": "string"}}, "required": ["job"], "additionalProperties": False}},
    {"name": "search_code",
     "description": "Literal, case-insensitive text search in a codebase. Returns file:line hits.",
     "inputSchema": {"type": "object", "properties": {"codebase": {"type": "string"}, "query": {"type": "string"}},
                     "required": ["codebase", "query"], "additionalProperties": False}},
    {"name": "read_code",
     "description": "Read lines of a file in a codebase (path relative to the codebase root), up to 400 lines.",
     "inputSchema": {"type": "object", "properties": {"codebase": {"type": "string"}, "path": {"type": "string"},
                                                      "start_line": {"type": "integer"}, "end_line": {"type": "integer"}},
                     "required": ["codebase", "path"], "additionalProperties": False}},
    {"name": "find_symbol",
     "description": "Where a class, function or method is defined in a codebase (by exact name, e.g. 'Scheduler' or "
                    "'Scheduler.run_batch').",
     "inputSchema": {"type": "object", "properties": {"codebase": {"type": "string"}, "name": {"type": "string"}},
                     "required": ["codebase", "name"], "additionalProperties": False}},
]


class ToolError(Exception):
    pass


def discovery_file() -> Path:
    if os.environ.get("CODEVIZ_DISCOVERY"):
        return Path(os.environ["CODEVIZ_DISCOVERY"]).expanduser()
    return Path.home() / "Library" / "Application Support" / "Codeviz" / "server.json"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    """HTTP access to Codeviz. Gateway mode: ids are "<machine>/<repo id>" (machine "local" = this
    Mac). Local mode: same ids, machine is always "local"."""

    def __init__(self, base: str, token: str | None = None, gateway: bool = False, child=None):
        self.base, self.token, self.gateway, self.child = base.rstrip("/"), token, gateway, child

    @classmethod
    def connect(cls) -> "Client":
        info = {}
        try:
            info = json.loads(discovery_file().read_text())
        except (OSError, ValueError):
            pass
        if info.get("agent_url") and info.get("agent_token_file"):
            try:
                token = Path(info["agent_token_file"]).read_text().strip()
                c = cls(info["agent_url"], token, gateway=True)
                c.get("/v1/health")
                return c
            except (OSError, ToolError):
                pass
        if info.get("url"):
            c = cls(info["url"])
            try:
                c.get("/api/health")
                return c
            except ToolError:
                pass
        return cls.start_headless()

    @classmethod
    def start_headless(cls) -> "Client":
        port = _free_port()
        home = os.environ.get("CODEVIZ_HOME") or str(discovery_file().parent)
        env = {**os.environ, "CODEVIZ_HOME": home, "CODEVIZ_NO_BROWSER": "1"}
        child = subprocess.Popen([sys.executable, "-m", "codeviz", "--port", str(port)], env=env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        c = cls(f"http://127.0.0.1:{port}", child=child)
        for _ in range(240):
            try:
                c.get("/api/health")
                return c
            except ToolError:
                if child.poll() is not None:
                    break
                time.sleep(0.25)
        raise ToolError("Couldn't start Codeviz. Open the Codeviz app and try again.")

    def close(self):
        if self.child and self.child.poll() is None:
            self.child.terminate()

    # -------------------------------------------------------------- transport
    def _req(self, method: str, path: str, body: dict | None = None, timeout: float = 60,
             headers: dict | None = None):
        headers = {"Content-Type": "application/json", **(headers or {})}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            try:
                j = json.loads(e.read())
                info = j.get("error_info") or {}
                msg = info.get("title") or j.get("detail") or str(e)
                hint = info.get("hint")
            except ValueError:
                msg, hint = str(e), None
            raise ToolError(msg + (f" — {hint}" if hint else "")) from e
        except (urllib.error.URLError, OSError) as e:
            raise ToolError(f"Codeviz isn't reachable ({e}). Open the Codeviz app and try again.") from e

    def get(self, path: str, **kw):
        return self._req("GET", path, **kw)

    def post(self, path: str, body: dict, **kw):
        return self._req("POST", path, body, **kw)

    # -------------------------------------------------------------- knowledge API
    @staticmethod
    def split(cid: str) -> tuple[str, str]:
        cid = (cid or "").strip()
        if not cid:
            raise ToolError("Give a codebase id (from list_codebases).")
        return tuple(cid.split("/", 1)) if "/" in cid else ("local", cid)

    def _kb(self, cid: str, rest: str) -> str:
        machine, rid = self.split(cid)
        q = urllib.parse.quote
        if self.gateway:
            return f"/v1/codebases/{q(machine)}/{q(rid)}{rest}"
        if machine != "local":
            raise ToolError(f"'{machine}' is a dev box; open the Codeviz app (with the box connected and shared with "
                            "tools) to reach its codebases.")
        return f"/api/kb/v1/codebases/{q(rid)}{rest}"

    def codebases(self) -> dict:
        if self.gateway:
            return self.get("/v1/codebases")
        res = self.get("/api/kb/v1/codebases")
        return {"machines": [{"id": "local", "label": "This Mac", "state": "connected"}],
                "codebases": [{**c, "id": f"local/{c['id']}", "machine": "local", "machine_label": "This Mac"}
                              for c in res["codebases"]],
                "note": "Only this Mac's codebases: the Codeviz app isn't running, so dev boxes can't be reached."}

    def job(self, ref: str) -> dict:
        if self.gateway:
            machine, jid = ref.split("/", 1) if "/" in ref else ("local", ref)
            return self.get(f"/v1/jobs/{urllib.parse.quote(machine)}/{urllib.parse.quote(jid)}")
        return self.get(f"/api/jobs/{urllib.parse.quote(ref.split('/')[-1])}")


# ------------------------------------------------------------------ tools

def _q(v) -> str:
    return urllib.parse.quote(str(v))


def run_tool(c: Client, name: str, args: dict) -> str:
    if name == "list_codebases":
        res = c.codebases()
        rows = []
        for cb in res.get("codebases", []):
            rows.append(f"- **{cb['name']}** — id `{cb['id']}` · {cb.get('machine_label') or cb.get('machine')} · "
                        f"{cb['files']:,} files · {', '.join(cb.get('languages', []))}"
                        + ("" if cb.get("has_overview") else " · no diagram yet")
                        + (f"\n  {cb['summary']}" if cb.get("summary") else ""))
        off = [m for m in res.get("machines", []) if m.get("state") != "connected"]
        notes = [f"_{m['label']} isn't connected in Codeviz ({m.get('state')}); its codebases are not listed._" for m in off]
        if res.get("note"):
            notes.append(f"_{res['note']}_")
        return "\n".join(["# Codebases in Codeviz", *(rows or ["_None yet: add one in Codeviz._"]), *notes])
    if name == "codebase_overview":
        return c.get(c._kb(args["codebase"], "/overview"))["markdown"]
    if name == "component_detail":
        return c.get(c._kb(args["codebase"], f"/component?path={_q(args['component'])}"))["markdown"]
    if name == "ask_codebase":
        machine, _ = c.split(args["codebase"])
        job = c.post(c._kb(args["codebase"], "/ask"), {"question": args["question"], "component": args.get("component") or ""})
        ref = f"{machine}/{job['id']}"
        return _wait_answer(c, ref, ASK_WAIT_S)
    if name == "trace_walkthrough":
        machine, _ = c.split(args["codebase"])
        body = {"question": args["question"], **({"kind": args["kind"]} if args.get("kind") else {})}
        job = c.post(c._kb(args["codebase"], "/walkthrough"), body)
        return _wait_answer(c, f"{machine}/{job['id']}", ASK_WAIT_S)
    if name == "get_answer":
        return _wait_answer(c, args["job"], 30)
    if name == "search_code":
        return c.get(c._kb(args["codebase"], f"/search?q={_q(args['query'])}"))["markdown"]
    if name == "read_code":
        rest = f"/file?path={_q(args['path'])}&start={int(args.get('start_line') or 1)}"
        if args.get("end_line"):
            rest += f"&end={int(args['end_line'])}"
        return c.get(c._kb(args["codebase"], rest))["markdown"]
    if name == "find_symbol":
        return c.get(c._kb(args["codebase"], f"/symbols?name={_q(args['name'])}"))["markdown"]
    raise ToolError(f"Unknown tool: {name}")


def _wait_answer(c: Client, ref: str, wait_s: float) -> str:
    deadline = time.time() + wait_s
    while True:
        j = c.job(ref)
        if j.get("status") == "done":
            r = j["result"]
            if "walkthrough" in r:
                return r["markdown"] + (f"\n\n_From {r['name']}" + (f" at commit {r['revision'][:10]}" if r.get("revision") else "") + "._")
            where = f" (component `{r['component']}`)" if r.get("component") else ""
            return f"{r['answer']}\n\n_Answered by {r.get('model') or r.get('provider')} from {r['name']}{where}" \
                   + (f" at commit {r['revision'][:10]}" if r.get("revision") else "") + "._"
        if j.get("status") in ("error", "cancelled"):
            info = j.get("error_info") or {}
            raise ToolError(info.get("title") or j.get("error") or "The question failed")
        if time.time() > deadline:
            return (f"Still working on it (job `{ref}`). Call get_answer with job `{ref}` in a minute; "
                    "reading code across a large codebase can take a couple of minutes.")
        time.sleep(1.5)


# ------------------------------------------------------------------ scoped mode (D-043)

def scope() -> dict[str, str] | None:
    raw = os.environ.get("CODEVIZ_MCP_SCOPE")
    if not raw:
        return None
    try:
        sc = json.loads(raw)
        return {str(k): str(v) for k, v in sc.items()} if isinstance(sc, dict) else None
    except ValueError:
        return None


def scoped_tools(sc: dict[str, str]) -> list[dict]:
    import copy
    from .explain.repo_tools import TOOL_SPECS
    out = []
    for spec in TOOL_SPECS:
        s = copy.deepcopy(spec)
        props = s["parameters"]["properties"]
        props["codebase"] = {"type": "string", "enum": list(sc), "description": "which codebase (key)"}
        out.append({"name": s["name"], "description": s["description"] + " `codebase` picks the codebase.",
                    "inputSchema": {**s["parameters"], "required": ["codebase", *s["parameters"]["required"]]}})
    return out


def run_scoped(c: Client, sc: dict[str, str], name: str, args: dict) -> str:
    from .remote_code import TOOL_NAMES, RemoteRepoTools
    key = args.get("codebase")
    if key not in sc:
        raise ToolError(f"Unknown codebase {key!r}; use one of {', '.join(sc)}")
    if name not in TOOL_NAMES:
        raise ToolError(f"Unknown tool: {name}")
    if not c.gateway:
        raise ToolError("The Codeviz desktop app isn't running, so this codebase can't be reached.")
    machine, rid = c.split(sc[key])
    t = RemoteRepoTools(c, machine, rid, grant=os.environ.get("CODEVIZ_MCP_GRANT") or None)
    try:
        return t.run(name, {k: v for k, v in args.items() if k != "codebase"})
    except ValueError as e:
        raise ToolError(str(e)) from e
    finally:
        for u in t.usage:                              # what actually ran, for the chat's access tags (D-044)
            usage_log({"key": key, **u})


def usage_log(rec: dict) -> None:
    """Scoped mode: append one JSON line to CODEVIZ_MCP_USAGE (the backend reads it after the turn)."""
    p = os.environ.get("CODEVIZ_MCP_USAGE")
    if not p:
        return
    try:
        with open(p, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ JSON-RPC loop

def handle(c_factory, msg: dict, state: dict) -> dict | None:
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        return None                                   # notification
    if method == "initialize":
        if scope():
            usage_log({"event": "started"})           # proves the CLI agent loaded this server (D-044)
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": (msg.get("params") or {}).get("protocolVersion") or PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "codeviz", "version": "1"},
            "instructions": "Codeviz maps codebases into architecture diagrams. Start with list_codebases, then "
                            "codebase_overview for what a codebase does; use ask_codebase for specific implementation "
                            "questions (slow, reads the code) and search_code / read_code / find_symbol for exact lookups."}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    sc = scope()
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": scoped_tools(sc) if sc else TOOLS}}
    if method == "tools/call":
        p = msg.get("params") or {}
        try:
            if "client" not in state:
                if sc and c_factory is Client.connect:      # scoped: the gateway or nothing (no headless start)
                    from .remote_code import gateway
                    state["client"] = gateway() or Client("http://127.0.0.1:9")
                else:
                    state["client"] = c_factory()
            args = p.get("arguments") or {}
            text = run_scoped(state["client"], sc, p.get("name", ""), args) if sc else \
                run_tool(state["client"], p.get("name", ""), args)
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}]}}
        except (ToolError, KeyError) as e:
            what = f"Missing argument {e}" if isinstance(e, KeyError) else str(e)
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": what}], "isError": True}}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}}


def main(c_factory=Client.connect, stdin=None, stdout=None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    state: dict = {}
    try:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            out = handle(c_factory, msg, state)
            if out is not None:
                stdout.write(json.dumps(out) + "\n")
                stdout.flush()
    finally:
        if state.get("client"):
            state["client"].close()
    return 0
