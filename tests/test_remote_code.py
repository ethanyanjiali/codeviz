"""Comparison chat reads dev-box code through the agent gateway (D-043)."""

import io
import json

import pytest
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
    """Stands in for the desktop app's gateway, with its rules (desktop/main.js + grants.js):
    /v1/health lists shared connections, /v1/access lists every connection plus this scope's grants,
    and /v1/codebases/<machine>/<rid>/... reaches an unshared box only through a matching grant."""
    gateway = True

    def __init__(self, box: TestClient | None, machines: list[dict], has_tool=True, grants=None, has_access=True):
        self.box, self.machines, self.has_tool, self.calls = box, machines, has_tool, []
        self.grants = grants if grants is not None else []      # [{scope, machine, repo, ops}]
        self.has_access = has_access

    def _fwd(self, method, path, body=None, headers=None):
        self.calls.append((method, path, dict(headers or {})))
        if path == "/v1/health":
            shared = [m for m in self.machines if m.get("shared", True)]
            return {"ok": True, "machines": [{"id": "local", "state": "connected"}, *shared]}
        if path.startswith("/v1/access"):
            if not self.has_access:
                raise ToolError("Not a Codeviz agent API path")
            scope = path.partition("scope=")[2]
            return {"connections": [{"shared": True, **m} for m in self.machines],
                    "grants": [g for g in self.grants if g["scope"] == scope]}
        _, _, _, machine, rid, rest = path.split("/", 5)
        m = next((x for x in self.machines if x["id"] == machine), None)
        if m is None:
            raise ToolError(f"Unknown machine '{machine}'")
        if not m.get("shared", True):
            scope, tool = (headers or {}).get("X-Codeviz-Grant"), (body or {}).get("name")
            ok = rest == "tool" and any(g["scope"] == scope and g["machine"] == machine and g["repo"] == rid
                                        and tool in g["ops"] for g in self.grants)
            if not ok:
                raise ToolError(f"{machine} isn't shared with tools")
        if m.get("state") != "connected":
            raise ToolError(f"{machine} isn't connected")
        if not self.has_tool and rest.startswith("tool"):
            raise ToolError("Not a Codeviz agent API path")
        url = f"/api/kb/v1/codebases/{rid}/{rest}"
        r = self.box.post(url, json=body) if method == "POST" else self.box.get(url)
        if r.status_code != 200:
            raise ToolError(r.json().get("detail") or str(r.status_code))
        return r.json()

    def get(self, path, headers=None, **kw):
        return self._fwd("GET", path, headers=headers)

    def post(self, path, body, headers=None, **kw):
        return self._fwd("POST", path, body, headers=headers)

    def close(self):
        pass

    def code_calls(self):
        return [c for c in self.calls if c[1].startswith("/v1/codebases/")]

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
    assert any(p.endswith("/tool") for _, p, _h in gws[-1].calls)
    assert last["access"] == {"mini": "local", "ext": "read"}          # a source read actually happened


def test_offline_or_unshared_box_is_named_as_a_gap(tmp_path, mini_repo, canned, monkeypatch):
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok")
    state = {"machines": [{"id": "devbox", "state": "offline"}]}
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake,
                                 lambda b: FakeGateway(b, state["machines"]))
    last = _ask(mac, rec, prov)
    call = fake.calls[-1]
    assert call["specs"]["search"]["properties"]["codebase"]["enum"] == ["mini"]        # no tools for the box
    assert "ext = " in call["system"] and "CAN'T be read now (devbox is offline" in call["system"]
    assert last["access"]["ext"].startswith("blocked: devbox is offline")
    state["machines"][0] = {"id": "devbox", "state": "connected", "shared": False}       # sharing turned off
    last = _ask(mac, rec, prov)
    assert last["access"]["ext"].startswith("blocked:") and "isn't allowed for this comparison" in last["access"]["ext"]
    state["machines"].clear()                                                            # connection removed
    last = _ask(mac, rec, prov)
    assert "no longer exists" in last["access"]["ext"]


def test_no_desktop_app_means_no_remote_access(tmp_path, mini_repo, canned, monkeypatch):
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok")
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake, lambda b: None)
    assert "desktop app isn't running" in _ask(mac, rec, prov)["access"]["ext"]


def test_older_box_without_tool_endpoint_falls_back(tmp_path, mini_repo):
    from codeviz.indexer import analyze_repo
    box = TestClient(create_app(Store(tmp_path / "box"), JobManager(), tmp_path / "bc"))
    rid = wait(box, box.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    t = remote_code.RemoteRepoTools(FakeGateway(box, [{"id": "devbox", "state": "connected"}], has_tool=False), "devbox", rid)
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


# ---- D-044: source access before the chat, per-comparison grants, what actually ran

def _access(mac, rec, prov):
    return {m["key"]: m for m in mac.post(f"/api/comparisons/{rec['meta']['id']}/access", json={"provider": prov}).json()["members"]}


def test_unshared_box_needs_a_grant_then_the_same_question_reads_both_sides(tmp_path, mini_repo, canned, monkeypatch):
    """Acceptance: sharing off → the gap is shown before chatting and no remote code calls happen;
    after a per-comparison grant the same question reads the box (scoped by X-Codeviz-Grant)."""
    script = [("search", {"codebase": "ext", "pattern": "class AccelBackend", "path": ""}),
              ("read_file", {"codebase": "ext", "path": "ext_accel/backend.py", "start_line": 1, "end_line": 10})]
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, tool_script=script, reply="ok")
    gw = {}

    def factory(box):
        gw.setdefault("g", FakeGateway(box, [{"id": "devbox", "state": "connected", "shared": False}]))
        return gw["g"]
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake, factory)
    cid = rec["meta"]["id"]
    acc = _access(mac, rec, prov)
    assert acc["mini"]["status"] == "local"
    assert acc["ext"]["status"] == "needs_grant" and acc["ext"]["action"] == "allow"
    fake.tool_script = []                                                # it has no box tools yet
    last = _ask(mac, rec, prov)
    assert last["access"]["ext"].startswith("blocked:")
    assert gw["g"].code_calls() == []                                    # no remote code calls before approval
    box_rid = acc["ext"]["repo"]
    gw["g"].grants.append({"scope": cid, "machine": "devbox", "repo": box_rid, "ops": remote_code.TOOL_NAMES})
    acc = _access(mac, rec, prov)
    assert acc["ext"]["status"] == "available" and acc["ext"]["via"] == "grant"
    fake.tool_script = script
    last = _ask(mac, rec, prov)
    assert last["access"]["ext"] == "read"
    calls = gw["g"].code_calls()
    assert calls and all(h.get("X-Codeviz-Grant") == cid for _, _, h in calls)
    # The grant is bound to this repo and comparison: another repo or scope is refused at the gateway.
    other = remote_code.RemoteRepoTools(gw["g"], "devbox", "some-other-repo", grant=cid)
    with pytest.raises(ValueError, match="isn't shared"):
        other.run("search", {"pattern": "x", "path": ""})
    wrong_scope = remote_code.RemoteRepoTools(gw["g"], "devbox", box_rid, grant="cmp-000000000000")
    with pytest.raises(ValueError, match="isn't shared"):
        wrong_scope.run("search", {"pattern": "x", "path": ""})


def test_each_gap_gets_its_own_remedy(tmp_path, mini_repo, canned, monkeypatch):
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok")
    state = {"machines": [{"id": "devbox", "state": "offline"}], "gw": True}
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake,
                                 lambda b: FakeGateway(b, state["machines"]) if state["gw"] else None)
    assert _access(mac, rec, prov)["ext"]["action"] == "connect"
    state["machines"].clear()
    assert _access(mac, rec, prov)["ext"]["action"] == "relink"
    state["gw"] = False
    assert _access(mac, rec, prov)["ext"]["status"] == "no_desktop"
    state["gw"] = True
    unsupported = {"kind": "plugin", "model": "default", "plugin": "x"}
    monkeypatch.setattr("codeviz.compare.remote_mode", lambda p: None)
    monkeypatch.setattr("codeviz.server.remote_mode", lambda p: None)
    a = _access(mac, rec, prov)["ext"]
    assert a["status"] == "provider" and a["action"] == "switch_provider"
    assert unsupported


def test_relink_points_a_codebase_at_a_new_connection(tmp_path, mini_repo, canned, monkeypatch):
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok")
    machines = [{"id": "devbox-2", "state": "connected"}]               # re-added under a new id
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake, lambda b: FakeGateway(b, machines))
    cid = rec["meta"]["id"]
    assert _access(mac, rec, prov)["ext"]["status"] == "stale"
    assert mac.post(f"/api/comparisons/{cid}/relink", json={"key": "mini", "backend": "devbox-2"}).status_code == 400
    assert mac.post(f"/api/comparisons/{cid}/relink", json={"key": "ext", "backend": "devbox-2", "host": "box2"}).json()["ok"]
    a = _access(mac, rec, prov)["ext"]
    assert a["status"] == "available" and a["backend"] == "devbox-2"
    assert mac.get(f"/api/comparisons/{cid}").json()["result"] == rec["result"]   # the matrix is kept


def test_older_desktop_without_access_endpoint_still_works(tmp_path, mini_repo, canned, monkeypatch):
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok")
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake,
                                 lambda b: FakeGateway(b, [{"id": "devbox", "state": "connected"}], has_access=False))
    assert _access(mac, rec, prov)["ext"]["status"] == "available"
    assert _ask(mac, rec, prov)["access"]["ext"] == "unused"               # allowed, but the agent didn't read it


def test_turn_access_never_claims_a_read_without_one():
    class T:
        def __init__(self, usage):
            self.usage = usage
    keys, ext = ["a", "b"], {"b"}
    ta = remote_code.turn_access
    assert ta(keys, ext, {"b": T([])}, {}) == {"a": "local", "b": "unused"}
    assert ta(keys, ext, {"b": T([{"tool": "list_dir", "ok": True, "hit": False}])}, {})["b"].startswith("failed:")
    assert ta(keys, ext, {"b": T([{"tool": "search", "ok": False, "error": "devbox isn't connected"}])}, {})["b"] == \
        "failed: devbox isn't connected"
    assert ta(keys, ext, {"b": T([{"tool": "read_file", "ok": True, "hit": True}])}, {})["b"] == "read"
    assert ta(keys, ext, {}, {"b": "devbox is offline"})["b"] == "blocked: devbox is offline"
    # CLI agents: the MCP server logs what ran; no "started" record = it never loaded.
    assert "MCP server didn't load" in ta(keys, ext, {"b": T([])}, {}, usage=[], mcp_started=False)["b"]
    assert ta(keys, ext, {"b": T([])}, {}, usage=[{"event": "started"}, {"key": "b", "tool": "search", "ok": True, "hit": True}],
              mcp_started=True)["b"] == "read"
    assert remote_code.is_source("search", "No matches.") is False
    assert remote_code.is_source("read_file", "x.py [1-5 of 9]\n1 a") is True


def test_scoped_mcp_server_logs_start_and_reads(tmp_path, mini_repo, monkeypatch):
    box = TestClient(create_app(Store(tmp_path / "box"), JobManager(), tmp_path / "bc"))
    rid = wait(box, box.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    log = tmp_path / "usage.jsonl"
    spec = remote_code.scoped_mcp({"mini": f"devbox/{rid}"}, grant="cmp-abc", usage_file=str(log))
    assert spec["env"]["CODEVIZ_MCP_GRANT"] == "cmp-abc" and spec["env"]["CODEVIZ_MCP_USAGE"] == str(log)
    for k, v in spec["env"].items():
        monkeypatch.setenv(k, v)
    gw = FakeGateway(box, [{"id": "devbox", "state": "connected", "shared": False}],
                     grants=[{"scope": "cmp-abc", "machine": "devbox", "repo": rid, "ops": remote_code.TOOL_NAMES}])
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "search", "arguments": {"codebase": "mini", "pattern": "Engine", "path": ""}}}]
    out = io.StringIO()
    mcp_server.main(lambda: gw, io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out)
    recs = [json.loads(x) for x in log.read_text().splitlines()]
    assert recs[0] == {"event": "started"} and recs[1]["key"] == "mini" and recs[1]["hit"] is True


def test_comparison_chat_saves_the_turn_id_on_both_messages(tmp_path, mini_repo, canned, monkeypatch):
    """D-046: the client recovers a reply after a lost job by its turn id, so identical questions
    in earlier turns can't be mistaken for the current one."""
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok")
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake, lambda b: None)
    cid = rec["meta"]["id"]
    for t in ("turn-1", "turn-2"):
        wait(mac, mac.post(f"/api/comparisons/{cid}/chat", json={"provider": prov, "message": "same?", "turn": t}).json())
    msgs = mac.get(f"/api/comparisons/{cid}/chat").json()["messages"]
    assert [(m["role"], m.get("turn")) for m in msgs] == [("user", "turn-1"), ("assistant", "turn-1"),
                                                          ("user", "turn-2"), ("assistant", "turn-2")]
    assert all("turn" not in str(h) for c in fake.calls if c.get("op") == "chat" for h in c.get("history", []))
    wait(mac, mac.post(f"/api/comparisons/{cid}/chat", json={"provider": prov, "message": "old client"}).json())
    assert "turn" not in mac.get(f"/api/comparisons/{cid}/chat").json()["messages"][-1]      # optional field


def test_comparison_list_names_dev_box_codebases(tmp_path, mini_repo, canned, monkeypatch):
    """D-047: the history menu lists comparison chats by name, including dev-box members."""
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok")
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake, lambda b: None)
    _ask(mac, rec, prov)
    c = mac.get("/api/comparisons").json()[0]
    assert c["names"] == ["mini", "ext"] and c["chat_count"] == 1 and c["members"][1]["backend"] == "devbox"
