"""Comparison chat reads dev-box code through the agent gateway (D-043)."""

import io
import json

from fastapi.testclient import TestClient

from codeviz import mcp_server, remote_code
from codeviz.jobs import JobManager
from codeviz.llm import ProviderConfig
from codeviz.llm.agent_cli import CodexProvider
from codeviz.llm.claude_code import ClaudeCodeProvider
from codeviz.llm.fake import FakeProvider
from codeviz.mcp_server import ToolError
from codeviz.server import create_app
from codeviz.store import Store
from tests.test_codeviews import wait
from tests.test_compare import _comparison, _extension


class FakeGateway:
    """Stands in for the desktop app's gateway: forwards /v1/codebases/<machine>/<rid>/... to the
    box backend's /api/kb/v1/codebases/<rid>/... (only the machines it lists as shared)."""
    gateway = True

    def __init__(self, box: TestClient | None, machines: list[dict], has_tool=True):
        self.box, self.machines, self.has_tool, self.calls = box, machines, has_tool, []

    def _fwd(self, method, path, body=None):
        self.calls.append((method, path))
        if path == "/v1/health":
            return {"ok": True, "machines": [{"id": "local", "state": "connected"}, *self.machines]}
        _, _, _, machine, rid, rest = path.split("/", 5)
        if not self.has_tool and rest.startswith("tool"):
            raise ToolError("Not a Codeviz agent API path")
        url = f"/api/kb/v1/codebases/{rid}/{rest}"
        r = self.box.post(url, json=body) if method == "POST" else self.box.get(url)
        if r.status_code != 200:
            raise ToolError(r.json().get("detail") or str(r.status_code))
        return r.json()

    def get(self, path, **kw):
        return self._fwd("GET", path)

    def post(self, path, body, **kw):
        return self._fwd("POST", path, body)

    def close(self):
        pass

    @staticmethod
    def split(cid):
        return tuple(cid.split("/", 1))


def _setup(tmp_path, mini_repo, canned, monkeypatch, fake, gw_factory):
    ext = _extension(tmp_path)
    box = TestClient(create_app(Store(tmp_path / "box"), JobManager(), tmp_path / "bc", provider_factory=lambda c: fake))
    mac = TestClient(create_app(Store(tmp_path / "mac"), JobManager(), tmp_path / "mc", provider_factory=lambda c: fake,
                                gateway_factory=lambda: gw_factory(box)))
    prov = {"kind": "claude_code", "model": "default"}
    monkeypatch.setattr("codeviz.server.shutil.which", lambda exe: f"/bin/{exe}")
    box_rid = wait(box, box.post("/api/repos", json={"source": str(ext)}).json())["repo_id"]
    wait(box, box.post(f"/api/repos/{box_rid}/level", json={"provider": prov, "path": ""}).json())
    snap = box.get(f"/api/repos/{box_rid}/snapshot").json()
    mac_rid = wait(mac, mac.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    body = {"repos": [mac_rid], "members": [{"backend": "devbox", "repo": box_rid, "host": "devbox", "snapshot": snap}],
            "order": [f"local:{mac_rid}", f"devbox:{box_rid}"], "provider": prov}
    rec = wait(mac, mac.post("/api/comparisons", json=body).json())
    return mac, box, rec, prov


def _ask(mac, rec, prov, msg="how does each one handle cache eviction?"):
    cid = rec["meta"]["id"]
    wait(mac, mac.post(f"/api/comparisons/{cid}/chat", json={"provider": prov, "message": msg}).json())
    return mac.get(f"/api/comparisons/{cid}/chat").json()["messages"][-1]


def test_chat_searches_and_reads_both_codebases_when_the_box_is_shared(tmp_path, mini_repo, canned, monkeypatch):
    """Acceptance: with the box connected and shared, the agent searches and reads both sides."""
    keys = None
    script = [("search", {"codebase": "mini", "pattern": "class Engine", "path": ""}),
              ("search", {"codebase": "ext", "pattern": "class AccelBackend", "path": ""}),
              ("read_file", {"codebase": "ext", "path": "ext_accel/backend.py", "start_line": 1, "end_line": 20}),
              ("find_symbol", {"codebase": "ext", "name": "AccelBackend"})]
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, tool_script=script,
                        reply="`mini:src/mini/engine.py:3` vs `ext:ext_accel/backend.py:4`")
    gws = []

    def factory(box):
        gws.append(FakeGateway(box, [{"id": "devbox", "state": "connected"}]))
        return gws[-1]
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake, factory)
    keys = [r["key"] for r in rec["repos"]]
    assert keys == ["mini", "ext"]
    last = _ask(mac, rec, prov)
    call = fake.calls[-1]
    assert call["specs"]["search"]["properties"]["codebase"]["enum"] == ["mini", "ext"]
    assert 'readable through the tools above with codebase="ext"' in call["system"]
    assert "Ground answers in source" in call["system"] and "Not verified in source" in call["system"]
    out = fake.tool_outputs[-4:]
    assert "engine.py" in out[0]
    assert "ext_accel/backend.py:4" in out[1] and "ext_accel/backend.py [1-" in out[2]   # read on the box
    assert "AccelBackend" in out[3] and "backend.py" in out[3]
    assert any(p.endswith("/tool") for _, p in gws[-1].calls)
    assert last["access"] == {"mini": "local", "ext": "remote"}


def test_offline_or_unshared_box_is_named_as_a_gap(tmp_path, mini_repo, canned, monkeypatch):
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok")
    state = {"machines": [{"id": "devbox", "state": "offline"}]}
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake,
                                 lambda b: FakeGateway(b, state["machines"]))
    last = _ask(mac, rec, prov)
    call = fake.calls[-1]
    assert call["specs"]["search"]["properties"]["codebase"]["enum"] == ["mini"]        # no tools for the box
    assert "ext = " in call["system"] and "CAN'T be read now (devbox is offline" in call["system"]
    assert last["access"]["ext"].startswith("unavailable: devbox is offline")
    state["machines"] = []                                                               # sharing turned off
    last = _ask(mac, rec, prov)
    assert "isn't shared with tools" in last["access"]["ext"]


def test_no_desktop_app_means_no_remote_access(tmp_path, mini_repo, canned, monkeypatch):
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok")
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake, lambda b: None)
    assert "desktop app isn't running" in _ask(mac, rec, prov)["access"]["ext"]


def test_older_box_without_tool_endpoint_falls_back(tmp_path, mini_repo):
    from codeviz.indexer import analyze_repo
    box = TestClient(create_app(Store(tmp_path / "box"), JobManager(), tmp_path / "bc"))
    rid = wait(box, box.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    t = remote_code.RemoteRepoTools(FakeGateway(box, [], has_tool=False), "devbox", rid)
    assert "engine.py" in t.run("read_file", {"path": "src/mini/engine.py", "start_line": 1, "end_line": 5})
    assert "literal search" in t.run("search", {"pattern": "Engine", "path": ""})
    assert "older Codeviz" in t.run("list_dir", {"path": ""})
    assert analyze_repo  # imported for parity with other tests


def test_tool_endpoint_is_read_only(tmp_path, mini_repo):
    app = TestClient(create_app(Store(tmp_path / "d"), JobManager(), tmp_path / "c"))
    rid = wait(app, app.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    ok = app.post(f"/api/kb/v1/codebases/{rid}/tool", json={"name": "list_dir", "args": {"path": ""}}).json()
    assert "src/" in ok["text"]
    assert app.post(f"/api/kb/v1/codebases/{rid}/tool", json={"name": "run_command", "args": {"command": "id"}}).status_code == 400
    esc = app.post(f"/api/kb/v1/codebases/{rid}/tool", json={"name": "read_file", "args": {"path": "../../etc/passwd", "start_line": 1, "end_line": 2}}).json()
    assert esc["text"].startswith("Error:") and "escapes" in esc["text"]


def test_cli_agents_get_a_scoped_mcp_server(tmp_path):
    spec = remote_code.scoped_mcp({"ext": "devbox/ext-1"})
    assert spec["args"] == ["-m", "codeviz", "mcp"] and json.loads(spec["env"]["CODEVIZ_MCP_SCOPE"]) == {"ext": "devbox/ext-1"}
    cc = ClaudeCodeProvider(ProviderConfig(kind="claude_code", model="default", extra={"binary": "/bin/claude"}))
    seen = {}
    cc._exec = lambda cmd, prompt, cwd, emit: seen.setdefault("cmd", cmd) and {"result": "ok"}
    cc.chat("sys", [{"role": "user", "content": "q"}], [], None, print, workdir=str(tmp_path), remote_mcp=spec)
    cmd = seen["cmd"]
    cfg = json.loads(cmd[cmd.index("--mcp-config") + 1])["mcpServers"]["codeviz_remote"]
    assert cfg["args"] == ["-m", "codeviz", "mcp"] and "--strict-mcp-config" in cmd
    allowed = cmd[cmd.index("--allowedTools") + 1:]
    assert "mcp__codeviz_remote" in allowed and "Read" in allowed
    cx = CodexProvider(ProviderConfig(kind="codex_cli", model="default", extra={"binary": "/bin/codex"}))
    cx._remote_mcp = spec
    argv = cx.command("p", "s", None, str(tmp_path), str(tmp_path), {}).argv
    joined = " ".join(argv)
    assert "mcp_servers={}" in joined and 'mcp_servers.codeviz_remote.args=["-m", "codeviz", "mcp"]' in joined
    assert "mcp_servers.codeviz_remote.env={CODEVIZ_MCP_SCOPE = " in joined
    assert 'mcp_servers.codeviz_remote.default_tools_approval_mode="approve"' in joined   # headless: no prompts


def test_scoped_mcp_server_offers_only_read_tools_for_scoped_codebases(tmp_path, mini_repo, monkeypatch):
    box = TestClient(create_app(Store(tmp_path / "box"), JobManager(), tmp_path / "bc"))
    rid = wait(box, box.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    monkeypatch.setenv("CODEVIZ_MCP_SCOPE", json.dumps({"mini": f"devbox/{rid}"}))
    gw = FakeGateway(box, [{"id": "devbox", "state": "connected"}])
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "search", "arguments": {"codebase": "mini", "pattern": "Engine", "path": ""}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "read_file", "arguments": {"codebase": "other", "path": "x", "start_line": 1, "end_line": 2}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "ask_codebase", "arguments": {"codebase": "mini", "question": "q"}}}]
    out = io.StringIO()
    mcp_server.main(lambda: gw, io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out)
    res = [json.loads(x) for x in out.getvalue().splitlines()]
    names = [t["name"] for t in res[0]["result"]["tools"]]
    assert names == ["list_dir", "read_file", "search", "find_symbol"]
    assert res[0]["result"]["tools"][0]["inputSchema"]["properties"]["codebase"]["enum"] == ["mini"]
    assert "engine.py" in res[1]["result"]["content"][0]["text"]
    assert res[2]["result"]["isError"] and "Unknown codebase" in res[2]["result"]["content"][0]["text"]
    assert res[3]["result"]["isError"]
