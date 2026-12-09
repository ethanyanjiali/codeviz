"""Provider plugins: discovery, the codeviz-provider/1 command protocol, Python plugins, server wiring."""

import json
import sys
import textwrap
import time

import pytest
from fastapi.testclient import TestClient

from codeviz.explain import Explain, Part, chat_turn
from codeviz.indexer import analyze_repo
from codeviz.jobs import JobManager
from codeviz.llm import ProviderConfig, ProviderError
from codeviz.llm.plugins import discover, make_plugin_provider
from codeviz.server import create_app
from codeviz.store import Store

ADAPTER = textwrap.dedent('''\
    import json, sys
    req = json.loads(sys.stdin.read())
    json.dump(req, open(sys.argv[1], "w"))
    print("progress: working", file=sys.stderr, flush=True)
    if req.get("model") == "boom":
        print(json.dumps({"ok": False, "error": "internal agent unavailable"})); sys.exit(0)
    if req.get("model") == "crash":
        print("traceback: kaput", file=sys.stderr); sys.exit(3)
    if req["op"] == "structured":
        out = {"ok": True, "output": {"what": ["from plugin"], "interfaces": [], "key_terms": []}, "model": "internal-x"}
    else:
        out = {"ok": True, "text": "plugin says hi " + str(len(req["messages"])), "model": "internal-x"}
    print(json.dumps(out))
''')

PY_PLUGIN = textwrap.dedent('''\
    from codeviz.llm.fake import FakeProvider
    PLUGIN = {"id": "pyfake", "label": "Py Fake", "models": ["m1"]}
    def create(config):
        return FakeProvider({"Explain": {"what": ["py"], "interfaces": [], "key_terms": []}}, reply="py reply")
''')


@pytest.fixture
def plugin_dir(tmp_path):
    d = tmp_path / "plugins"
    (d / "internal").mkdir(parents=True)
    log = tmp_path / "req.json"
    (d / "internal" / "adapter.py").write_text(ADAPTER)
    (d / "internal" / "plugin.json").write_text(json.dumps({
        "id": "internal-codex", "label": "Internal Codex", "protocol": "codeviz-provider/1",
        "command": [sys.executable, "adapter.py", str(log)], "models": ["fast", "boom"]}))
    (d / "pyfake.py").write_text(PY_PLUGIN)
    (d / "broken.json").write_text("{not json")
    (d / "nocreate.py").write_text("PLUGIN = {'id': 'nocreate'}\n")
    (d / "badproto.json").write_text(json.dumps({"id": "old", "protocol": "v0", "command": ["x"]}))
    return d, log


def test_discovery_lists_good_and_broken(plugin_dir):
    d, _ = plugin_dir
    plugins = {p.id: p for p in discover([d, d.parent / "missing"])}
    assert plugins["internal-codex"].type == "command" and not plugins["internal-codex"].error
    assert plugins["internal-codex"].command[1].endswith("internal/adapter.py")   # resolved vs manifest folder
    assert plugins["pyfake"].type == "python" and plugins["pyfake"].models == ["m1"]
    assert "JSONDecodeError" in plugins["broken"].error
    assert "create(config)" in plugins["nocreate"].error
    assert "unsupported protocol" in plugins["old"].error


def test_command_plugin_protocol(plugin_dir, mini_repo):
    d, log = plugin_dir
    plugins = discover([d])
    cfg = ProviderConfig(kind="plugin", plugin="internal-codex", model="fast", effort="high")
    p = make_plugin_provider(cfg, plugins)
    lines = []
    ex = p.structured("sys", "user", Explain, lines.append)
    assert ex.what == ["from plugin"] and p.last_model == "internal-x"
    req = json.loads(log.read_text())
    assert req["protocol"] == "codeviz-provider/1" and req["op"] == "structured"
    assert req["model"] == "fast" and req["effort"] == "high" and req["schema"]["additionalProperties"] is False
    assert "progress: working" in lines                                          # stderr streamed

    ix = analyze_repo(str(mini_repo))
    part = Part.model_validate({"id": "e", "name": "Engine", "tagline": "t", "kind": "subsystem",
                                "packages": ["mini.engine"], "can_dive": False,
                                "explain": {"what": ["w"], "interfaces": [], "key_terms": []}})
    hist = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]
    assert chat_turn(p, ix, [part], hist, lambda _: None) == "plugin says hi 3"
    req = json.loads(log.read_text())
    assert req["op"] == "chat" and req["workdir"] == ix["repo"] and req["messages"][-1]["content"] == "c"


def test_command_plugin_errors(plugin_dir):
    d, _ = plugin_dir
    plugins = discover([d])
    for model, msg in (("boom", "internal agent unavailable"), ("crash", "exit 3")):
        p = make_plugin_provider(ProviderConfig(kind="plugin", plugin="internal-codex", model=model), plugins)
        with pytest.raises(ProviderError, match=msg):
            p.structured("s", "u", Explain, lambda _: None)
    with pytest.raises(ProviderError, match="not found"):
        make_plugin_provider(ProviderConfig(kind="plugin", plugin="nope", model="x"), plugins)
    with pytest.raises(ProviderError, match="failed to load"):
        make_plugin_provider(ProviderConfig(kind="plugin", plugin="broken", model="x"), plugins)


def test_server_plugin_wiring(tmp_path, plugin_dir, mini_repo, canned):
    d, _ = plugin_dir
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones", plugin_dirs=[d]))
    presets = {p["id"]: p for p in c.get("/api/presets").json()}
    assert presets["plugin:internal-codex"]["kind"] == "plugin" and presets["plugin:internal-codex"]["model"] == "fast"
    assert "plugin:broken" not in presets                                       # broken plugins aren't offered
    info = c.get("/api/plugins").json()
    assert info["dirs"] == [str(d)] and {p["id"] for p in info["plugins"]} >= {"internal-codex", "pyfake", "broken"}
    assert c.post("/api/models", json={"kind": "plugin", "plugin": "pyfake", "model": "m1"}).json() == {"models": ["fake-model"]}

    rid = c.post("/api/repos", json={"source": str(mini_repo)}).json()["id"]
    for _ in range(200):
        j = c.get(f"/api/jobs/{rid}").json()
        if j["status"] == "done":
            break
        time.sleep(0.02)
    repo_id = j["result"]["repo_id"]
    assert c.delete(f"/api/repos/{repo_id}").json() == {"ok": True}
    assert c.get(f"/api/repos/{repo_id}").status_code == 404 and mini_repo.exists()   # source untouched


def test_agent_guide(tmp_path, plugin_dir):
    d, _ = plugin_dir
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones", plugin_dirs=[d]))
    r = c.get("/api/plugins/guide.md")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    md = r.text
    assert str(d) in md and "codeviz-provider/1" in md and 'CLI = "claude"' in md   # docs + example source inlined
    assert "Acceptance checklist" in md and "(missing:" not in md
    path = c.post("/api/plugins/guide").json()["path"]
    assert path.endswith("_AGENT_GUIDE.md") and "_AGENT_GUIDE" not in {p.id for p in discover([d])}
