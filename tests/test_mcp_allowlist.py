"""MCP server allowlist (D-032): list what the MCP switch turns on, limit it to named servers,
fail closed for providers that can't limit, and narrow it by a remote connection's server list."""

import json
import stat

from fastapi.testclient import TestClient

from codeviz.jobs import JobManager
from codeviz.llm import ProviderConfig
from codeviz.llm.agent_cli import CodexProvider
from codeviz.llm.claude_code import ClaudeCodeProvider, parse_claude_mcp_list
from codeviz.llm.fake import FakeProvider
from codeviz.llm.plugins import discover, make_plugin_provider
from codeviz.llm.providers import claude_mcp_rule, mcp_allowlist
from codeviz.remote import RemoteConfig
from codeviz.server import create_app
from codeviz.store import Store
from tests.test_codeviews import wait
from tests.test_remote import token_file

ON = {"web": False, "mcp": True, "shell": False}


def test_parse_claude_mcp_list_and_rules():
    out = ("Checking MCP server health…\n\n"
           "docs-search: npx -y docs-mcp - ✔ Connected\n"
           "claude.ai Claude Docs: https://api.example.com/mcp - ✔ Connected\n"
           "config-writer: /opt/bin/cfg-mcp --rw - ✗ Failed to connect\n")
    assert parse_claude_mcp_list(out) == [
        {"name": "docs-search", "status": "Connected"},
        {"name": "claude.ai Claude Docs", "status": "claude.ai connector — not available to Codeviz", "usable": False},   # D-050
        {"name": "config-writer", "status": "Failed to connect"}]
    assert claude_mcp_rule("claude.ai Claude Docs") == "mcp__claude_ai_Claude_Docs"
    assert mcp_allowlist({}) is None and mcp_allowlist({"mcp_servers": [" a ", ""]}) == ["a"]


def test_claude_code_limits_tools_to_named_servers(monkeypatch):
    p = ClaudeCodeProvider(ProviderConfig(kind="claude_code", model="default", extra={"binary": "/bin/claude"}))
    seen = []
    monkeypatch.setattr(p, "_exec", lambda cmd, stdin, wd, emit: seen.append(cmd) or {"result": "ok"})
    chat = lambda c: p.chat("s", [{"role": "user", "content": "q"}], [], None, lambda m: None, workdir="/r", capabilities=c)
    chat(ON)                                                     # no list: all servers (pre-D-032 behaviour)
    assert seen[-1][seen[-1].index("--permission-mode") + 1] == "bypassPermissions"
    chat({**ON, "shell": True, "mcp_servers": ["docs-search"]})
    cmd = seen[-1]
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk" and "--strict-mcp-config" not in cmd
    allowed = cmd[cmd.index("--allowedTools") + 1:]
    allowed = allowed[:next((i for i, a in enumerate(allowed) if a.startswith("--")), len(allowed))]
    assert "mcp__docs-search" in allowed and "Bash" in allowed and not any("config" in a for a in allowed)


def test_codex_disables_other_servers_and_fails_closed(tmp_path, monkeypatch):
    codex = CodexProvider(ProviderConfig(kind="codex_cli", model="default", extra={"binary": "/bin/x"}))
    monkeypatch.setattr(codex, "_mcp_names", lambda: ["docs", "config writer"])
    argv = codex.command("p", "s", None, "/r", str(tmp_path), {**ON, "mcp_servers": ["docs"]}).argv
    assert 'mcp_servers."config writer".enabled=false' in argv and not any(a.startswith("mcp_servers.docs") for a in argv)
    monkeypatch.setattr(codex, "_mcp_names", lambda: None)       # can't list -> no MCP at all
    assert "mcp_servers={}" in codex.command("p", "s", None, "/r", str(tmp_path), {**ON, "mcp_servers": ["docs"]}).argv


def _plugin(d, proto, allowlist):
    d = d / f"p-{proto[-3:].replace('/', '')}-{int(allowlist)}"
    d.mkdir()
    (d / "plugin.json").write_text(json.dumps({"id": d.name, "protocol": proto, "capabilities": ["mcp"],
                                               "mcp_allowlist": allowlist, "command": ["./run.sh"]}))
    (d / "run.sh").write_text("#!/usr/bin/env python3\nimport json,sys\nr=json.load(sys.stdin)\n"
                              "if r['op']=='mcp_servers': print(json.dumps({'ok':True,'servers':[{'name':'docs','status':'ok'}]}))\n"
                              "else: print(json.dumps({'ok':True,'text':json.dumps(r.get('capabilities'))}))\n")
    (d / "run.sh").chmod((d / "run.sh").stat().st_mode | stat.S_IEXEC)
    return d.name


def test_plugin_allowlist_only_with_protocol_1_2(tmp_path):
    new, old = _plugin(tmp_path, "codeviz-provider/1.2", True), _plugin(tmp_path, "codeviz-provider/1.1", True)
    infos = discover([tmp_path])
    by = {p.id: p for p in infos}
    assert by[new].mcp_allowlist and not by[old].mcp_allowlist      # the flag needs protocol 1.2
    prov = lambda pid: make_plugin_provider(ProviderConfig(kind="plugin", model="default", plugin=pid), infos)
    got = json.loads(prov(new).chat("s", [{"role": "user", "content": "q"}], [], None, lambda m: None,
                                    workdir=str(tmp_path), capabilities={**ON, "mcp_servers": ["docs"]}))
    assert got["mcp_servers"] == ["docs"]
    assert prov(new).list_mcp_servers() == [{"name": "docs", "status": "ok"}] and prov(old).list_mcp_servers() is None


def test_server_fails_closed_and_remote_narrows(tmp_path, mini_repo, canned):
    fake = FakeProvider(canned, reply="ok")
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones", provider_factory=lambda cfg: fake))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    ask = lambda kind, capabilities: wait(c, c.post(f"/api/repos/{rid}/chat", json={
        "provider": {"kind": kind, "model": "m"}, "message": "q", "capabilities": capabilities}).json())
    msg = ask("claude_code", {**ON, "mcp_servers": ["docs"]})["messages"][-1]
    assert fake.calls[-1]["capabilities"]["mcp_servers"] == ["docs"] and msg["capabilities"] == ["mcp: docs"]
    ask("grok_cli", {**ON, "mcp_servers": ["docs"]})                 # can't limit servers -> MCP off
    assert fake.calls[-1]["capabilities"]["mcp"] is False
    ask("grok_cli", ON)                                              # no list -> unchanged behaviour
    assert fake.calls[-1]["capabilities"]["mcp"] is True

    # remote: the connection's server list narrows (or supplies) the user's pick
    cfg = RemoteConfig(token_file=token_file(tmp_path), roots=[mini_repo], allow_providers=["claude_code"],
                       caps=["mcp"], mcp_servers=["docs"])
    rfake = FakeProvider(canned, reply="ok")
    r = TestClient(create_app(Store(tmp_path / "rdata"), JobManager(), tmp_path / "rclones",
                              provider_factory=lambda cfg: rfake, remote=cfg))
    r.headers["X-Codeviz-Token"] = cfg.token_file.read_text()
    rrid = wait(r, r.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    for pick, want in ((None, ["docs"]), (["docs", "config-writer"], ["docs"])):
        capabilities = {**ON, **({"mcp_servers": pick} if pick else {})}
        wait(r, r.post(f"/api/repos/{rrid}/chat", json={"provider": {"kind": "claude_code", "model": "m"},
                                                         "message": "q", "capabilities": capabilities}).json())
        assert rfake.calls[-1]["capabilities"]["mcp_servers"] == want
    assert r.get("/api/connection").json()["mcp_servers"] == ["docs"]


def test_mcp_servers_endpoint(tmp_path, canned):
    class Lister(FakeProvider):
        def list_mcp_servers(self):
            return [{"name": "docs", "status": "Connected"}]
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones",
                              provider_factory=lambda cfg: Lister(canned)))
    got = c.post("/api/mcp-servers", json={"provider": {"kind": "claude_code", "model": "m"}}).json()
    assert got == {"supported": True, "can_limit": True, "listed": True, "servers": [{"name": "docs", "status": "Connected"}], "ceiling": None, "usable": 1}
    api = c.post("/api/mcp-servers", json={"provider": {"kind": "anthropic", "model": "m"}}).json()
    assert api["supported"] is False and api["servers"] == []
