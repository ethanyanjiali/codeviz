"""Chat agent capabilities (D-026): web / MCP / shell per provider, plugins 1.0 vs 1.1, server limits."""

import json
import stat
from types import SimpleNamespace as NS

from fastapi.testclient import TestClient

from codeviz.explain.repo_tools import RepoTools
from codeviz.jobs import JobManager
from codeviz.llm import ProviderConfig, make_provider
from codeviz.llm.agent_cli import AntigravityProvider, CodexProvider, GrokProvider
from codeviz.llm.claude_code import ClaudeCodeProvider
from codeviz.llm.fake import FakeProvider
from codeviz.llm.plugins import discover, make_plugin_provider
from codeviz.llm.providers import caps
from codeviz.server import create_app
from codeviz.store import Store

ALL = {"web": True, "mcp": True, "shell": True}
NONE = caps({})


def test_claude_code_flags():
    p = ClaudeCodeProvider(ProviderConfig(kind="claude_code", model="default", extra={"binary": "/bin/claude"}))
    ro = p.command("s", None, ["Read", "Grep", "Glob"], "/r")
    assert "--strict-mcp-config" in ro and ro[ro.index("--permission-mode") + 1] == "dontAsk" and "--allowedTools" in ro
    full = p.command("s", None, ["Read", "Grep", "Glob", "WebSearch", "WebFetch", "Bash"], "/r", mcp=True, open_perms=True)
    assert "--strict-mcp-config" not in full and full[full.index("--permission-mode") + 1] == "bypassPermissions"
    assert "Bash" in full[full.index("--tools") + 1] and "--allowedTools" not in full


def test_claude_code_chat_maps_capabilities(monkeypatch):
    p = ClaudeCodeProvider(ProviderConfig(kind="claude_code", model="default", extra={"binary": "/bin/claude"}))
    seen = {}
    monkeypatch.setattr(p, "_exec", lambda cmd, stdin, wd, emit: seen.setdefault("cmd", cmd) and {"result": "ok"})
    p.chat("s", [{"role": "user", "content": "q"}], [], None, lambda m: None, workdir="/r", capabilities={"web": True})
    tools = seen["cmd"][seen["cmd"].index("--tools") + 1]
    assert tools == "Read,Grep,Glob,WebSearch,WebFetch" and "--strict-mcp-config" in seen["cmd"]


def test_cli_flags(tmp_path):
    cfg = lambda k: ProviderConfig(kind=k, model="default", extra={"binary": "/bin/x"})
    codex = CodexProvider(cfg("codex_cli"))
    ro, full = codex.command("p", "s", None, "/r", str(tmp_path), NONE), codex.command("p", "s", None, "/r", str(tmp_path), ALL)
    assert "read-only" in ro.argv and "--search" not in ro.argv and "mcp_servers={}" in ro.argv
    assert "danger-full-access" in full.argv and "--search" in full.argv and "mcp_servers={}" not in full.argv
    assert full.argv.index("--search") < full.argv.index("exec")      # top-level option (D-041)
    agy = AntigravityProvider(cfg("antigravity_cli"))
    assert "--sandbox" in agy.command("p", "s", None, "/r", str(tmp_path), NONE).argv
    assert "--dangerously-skip-permissions" in agy.command("p", "s", None, "/r", str(tmp_path), ALL).argv
    grok = GrokProvider(cfg("grok_cli"))
    g0, g1 = grok.command("p", "s", None, "/r", str(tmp_path), NONE).argv, grok.command("p", "s", None, "/r", str(tmp_path), ALL).argv
    assert "--disable-web-search" in g0 and g0[g0.index("--tools") + 1] == "read_file,grep,glob"
    assert "--disable-web-search" not in g1 and g1[g1.index("--tools") + 1] == "read_file,grep,glob,web_search,web_fetch,bash"
    assert g1[g1.index("--permission-mode") + 1] == "bypassPermissions"


class Script:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    def __call__(self, **kw):
        self.requests.append(json.loads(json.dumps(kw, default=lambda o: o.__dict__)))
        return self.responses.pop(0)


def test_anthropic_web_tools_and_pause_turn():
    p = make_provider(ProviderConfig(kind="anthropic", model="claude-opus-5-5", api_key="k"))
    resp = lambda blocks, stop, container=None: NS(content=blocks, stop_reason=stop, stop_details=None,
                                                    model="claude-opus-5-5", container=container)
    srv = NS(type="server_tool_use", id="s1", name="web_search", input={"query": "radix attention"})
    script = Script([resp([srv], "pause_turn", NS(id="c1")), resp([NS(type="text", text="Found it.")], "end_turn")])
    p.client = NS(beta=NS(messages=NS(create=script)))
    log = []
    out = p.chat("sys", [{"role": "user", "content": "q"}], [], lambda n, a: "", log.append, capabilities={"web": True})
    assert out == "Found it." and any("web_search" in m for m in log)
    first, second = script.requests
    assert {t.get("type") for t in first["tools"]} >= {"web_search_20260318", "web_fetch_20260318"}
    assert second["messages"][-1]["role"] == "assistant"          # resumed without a new user turn
    assert second["container"] == "c1"
    script2 = Script([resp([NS(type="text", text="x")], "end_turn")])
    p.client = NS(beta=NS(messages=NS(create=script2)))
    p.chat("sys", [{"role": "user", "content": "q"}], [], lambda n, a: "", log.append)
    assert script2.requests[0]["tools"] == []                       # no web unless enabled


def test_run_command_only_with_shell(mini_repo):
    from codeviz.indexer import analyze_repo
    ix = analyze_repo(str(mini_repo))
    try:
        RepoTools(ix).run("run_command", {"command": "echo hi"})
        raise AssertionError("shell ran without permission")
    except ValueError:
        pass
    out = RepoTools(ix, shell=True).run("run_command", {"command": "ls src/mini | head -3"})
    assert out.startswith("exit code 0") and "__init__.py" in out


def _plugin(dirp, proto, caps_list):
    d = dirp / ("p11" if proto.endswith("1.1") else "p10")
    d.mkdir()
    (d / "plugin.json").write_text(json.dumps({"id": d.name, "protocol": proto, "command": ["./run.sh"],
                                               **({"capabilities": caps_list} if caps_list is not None else {})}))
    (d / "run.sh").write_text('#!/bin/sh\ncat > req.json\npython3 -c \'import json;r=json.load(open("req.json"));'
                              'print(json.dumps({"ok":True,"text":json.dumps(r.get("capabilities")),"model":r["protocol"]}))\'\n')
    (d / "run.sh").chmod((d / "run.sh").stat().st_mode | stat.S_IEXEC)


def test_plugin_protocol_versions(tmp_path):
    _plugin(tmp_path, "codeviz-provider/1", ["web"])            # 1.0 ignores declared capabilities
    _plugin(tmp_path, "codeviz-provider/1.1", ["web", "shell"])
    plugins = {p.id: p for p in discover([tmp_path])}
    old = next(p for p in plugins.values() if p.protocol.endswith("/1"))
    new = next(p for p in plugins.values() if p.protocol.endswith("/1.1"))
    assert old.capabilities == [] and new.capabilities == ["web", "shell"]
    run = lambda info: make_plugin_provider(ProviderConfig(kind="plugin", model="default", plugin=info.id), list(plugins.values())).chat(
        "s", [{"role": "user", "content": "q"}], [], None, lambda m: None, workdir=str(tmp_path), capabilities=ALL)
    assert run(old) == "null"                                       # no capabilities field at all
    assert json.loads(run(new)) == {"web": True, "mcp": False, "shell": True}


def test_old_python_plugin_without_capabilities_param(tmp_path):
    (tmp_path / "oldpy.py").write_text(
        "from codeviz.llm.fake import FakeProvider\n"
        "PLUGIN = {'id': 'oldpy'}\n"
        "class Old(FakeProvider):\n"
        "    def chat(self, system, history, tools, run_tool, emit, workdir=None, max_turns=30):\n"
        "        return 'old ok'\n"
        "def create(cfg):\n    return Old({}, reply='x')\n")
    prov = make_plugin_provider(ProviderConfig(kind="plugin", model="default", plugin="oldpy"), discover([tmp_path]))
    assert prov.chat("s", [], [], None, lambda m: None, capabilities=ALL) == "old ok"


def test_server_limits_capabilities_to_provider(tmp_path, mini_repo, canned):
    from tests.test_codeviews import wait
    fake = FakeProvider(canned, reply="ok")
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones", provider_factory=lambda cfg: fake))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    chat = wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": {"kind": "anthropic", "model": "m"},
                                                          "message": "q", "capabilities": ALL}).json())
    assert fake.calls[-1]["capabilities"] == {"web": True, "mcp": False, "shell": True}   # API: no MCP
    assert "run_command" in fake.calls[-1]["tools"] and chat["messages"][-1]["capabilities"] == ["web", "shell"]
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": {"kind": "anthropic", "model": "m"}, "message": "q2"}).json())
    assert fake.calls[-1]["capabilities"] == NONE and "run_command" not in fake.calls[-1]["tools"]
