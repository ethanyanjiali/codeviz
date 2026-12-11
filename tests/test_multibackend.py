"""One window, several machines (D-035): snapshots, cross-machine comparisons, command groups,
symlinked sources, strict MCP list parsing."""

import json
import stat

from fastapi.testclient import TestClient

from codeviz.compare import snapshot
from codeviz.indexer import analyze_repo
from codeviz.jobs import JobManager
from codeviz.llm import ProviderConfig
from codeviz.llm.claude_code import parse_claude_mcp_list
from codeviz.llm.fake import FakeProvider
from codeviz.llm.plugins import discover, make_plugin_provider
from codeviz.remote import RemoteConfig
from codeviz.server import create_app
from codeviz.store import Store
from tests.test_codeviews import wait
from tests.test_compare import _comparison, _extension
from tests.test_remote import token_file


def test_snapshot_has_structure_but_no_file_contents(mini_repo):
    ix = analyze_repo(str(mini_repo))
    snap = snapshot(ix, None)
    text = json.dumps(snap)
    assert "src/mini/engine.py" in text and "Engine" in text and snap["digests"]
    assert "return prompt" not in text and "Core engine." not in text and "A tiny server" not in text
    assert "repo" not in snap                                   # no path on the other machine


def _app(tmp_path, canned, fake, name="data"):
    return TestClient(create_app(Store(tmp_path / name), JobManager(), tmp_path / f"{name}-clones",
                                 provider_factory=lambda cfg: fake))


def test_cross_machine_comparison_runs_here_from_a_snapshot(tmp_path, mini_repo, canned, monkeypatch):
    ext = _extension(tmp_path)
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok")
    box = _app(tmp_path, canned, fake, "box")                   # stands in for the dev box backend
    mac = _app(tmp_path, canned, fake, "mac")
    prov = {"kind": "claude_code", "model": "default"}
    box_rid = wait(box, box.post("/api/repos", json={"source": str(ext)}).json())["repo_id"]
    assert box.get(f"/api/repos/{box_rid}/snapshot").json()["level"] is None
    wait(box, box.post(f"/api/repos/{box_rid}/level", json={"provider": prov, "path": ""}).json())
    snap = box.get(f"/api/repos/{box_rid}/snapshot").json()
    mac_rid = wait(mac, mac.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]

    body = {"repos": [mac_rid], "members": [{"backend": "devbox", "repo": box_rid, "host": "devbox", "snapshot": snap}],
            "order": [f"local:{mac_rid}", f"devbox:{box_rid}"], "provider": prov}
    # needs an AI agent on this machine
    monkeypatch.setattr("codeviz.server.shutil.which", lambda exe: None)
    r = mac.post("/api/comparisons", json=body)
    assert r.status_code == 400 and r.json()["error_info"]["kind"] == "provider"
    monkeypatch.setattr("codeviz.server.shutil.which", lambda exe: f"/bin/{exe}")
    rec = wait(mac, mac.post("/api/comparisons", json=body).json())
    assert rec["cross_machine"] and rec["relation"]["mode"] == "extension"
    other = rec["repos"][1]
    assert other["external"] and other["backend"] == "devbox" and other["host"] == "devbox" and other["parts"]
    # chat runs here; the box codebase is summary-only (no tools for it, no extra folder)
    cid = rec["meta"]["id"]
    wait(mac, mac.post(f"/api/comparisons/{cid}/chat", json={"provider": prov, "message": "q"}).json())
    call = fake.calls[-1]
    assert "CAN'T be read now" in call["system"] and "desktop app isn't running" in call["system"]   # D-043
    assert call["extra_dirs"] is None and call["workdir"] == str(mini_repo.resolve()) or call["workdir"] == str(mini_repo)
    # a box member without a diagram is refused up front
    bad = {**body, "members": [{**body["members"][0], "snapshot": {**snap, "level": None}}], "refresh": True}
    assert mac.post("/api/comparisons", json=bad).status_code == 400


def _groups_plugin(d):
    p = d / "docs"
    p.mkdir()
    (p / "plugin.json").write_text(json.dumps({
        "id": "docs", "protocol": "codeviz-provider/1.2", "capabilities": ["mcp"], "command": ["./run.sh"],
        "command_groups": [{"id": "docs-search", "label": "Internal docs search", "commands": ["kb search", "kb load"]},
                           {"id": "bad", "commands": ["rm -rf / ; echo"]}, {"id": "Bad Id", "commands": ["x"]}]}))
    (p / "run.sh").write_text("#!/usr/bin/env python3\nimport json,sys\nr=json.load(sys.stdin)\n"
                              "print(json.dumps({'ok':True,'text':json.dumps(r.get('capabilities'))}))\n")
    (p / "run.sh").chmod((p / "run.sh").stat().st_mode | stat.S_IEXEC)


def test_command_groups_declared_validated_and_sent(tmp_path):
    _groups_plugin(tmp_path)
    infos = discover([tmp_path])
    assert infos[0].command_groups == [{"id": "docs-search", "label": "Internal docs search", "commands": ["kb search", "kb load"]}]
    prov = make_plugin_provider(ProviderConfig(kind="plugin", model="default", plugin="docs"), infos)
    got = json.loads(prov.chat("s", [{"role": "user", "content": "q"}], [], None, lambda m: None, workdir=str(tmp_path),
                               capabilities={"mcp": False, "command_groups": ["docs-search", "nope"]}))
    assert got["command_groups"] == ["docs-search"] and got["commands"] == ["kb search", "kb load"]


def test_server_command_groups_need_plugin_user_and_connection(tmp_path, mini_repo, canned):
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    _groups_plugin(plugins)
    fake = FakeProvider(canned, reply="ok")
    prov = {"kind": "plugin", "model": "default", "plugin": "docs"}

    def chat_caps(c, rid, picked):
        # the test plugin replies with the capabilities it received
        rec = wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": prov, "message": "q",
                                                             "capabilities": {"command_groups": picked}}).json())
        return json.loads(rec["messages"][-1]["content"]) or {}

    c = TestClient(create_app(Store(tmp_path / "d"), JobManager(), tmp_path / "c", provider_factory=lambda cfg: fake,
                              plugin_dirs=[plugins]))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    assert chat_caps(c, rid, ["docs-search", "undeclared"])["command_groups"] == ["docs-search"]
    assert "command_groups" not in chat_caps(c, rid, [])
    # on a dev box only groups the connection allows
    for allowed, want in (([], None), (["docs-search"], ["docs-search"])):
        cfg = RemoteConfig(token_file=token_file(tmp_path), roots=[mini_repo], allow_providers=["plugin:docs"],
                           command_groups=allowed)
        r = TestClient(create_app(Store(tmp_path / f"r{len(allowed)}"), JobManager(), tmp_path / "rc",
                                  provider_factory=lambda cfg: fake, plugin_dirs=[plugins], remote=cfg))
        r.headers["X-Codeviz-Token"] = cfg.token_file.read_text()
        rrid = wait(r, r.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
        assert chat_caps(r, rrid, ["docs-search"]).get("command_groups") == want
        assert r.get("/api/connection").json()["command_groups"] == allowed


def test_symlinked_source_resolves_to_the_real_folder(tmp_path, mini_repo):
    link = tmp_path / "link-to-mini"
    link.symlink_to(mini_repo)
    cfg = RemoteConfig(token_file=token_file(tmp_path), roots=[mini_repo])
    assert cfg.check_source(str(link)) == mini_repo.resolve()
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "link-out").symlink_to(outside)
    try:
        cfg.check_source(str(tmp_path / "link-out"))
        raise AssertionError("should refuse")
    except Exception as e:
        assert str(outside.resolve()) in e.hint                   # names the real path


def test_mcp_list_ignores_banners_and_warnings():
    out = ("Warning: core MCP is disabled for this account\nChecking MCP server health…\n"
           "docs: npx docs-mcp - ✔ Connected\nNote: something: else\nbroken: x - ✗ Failed to connect\n")
    assert parse_claude_mcp_list(out) == [{"name": "docs", "status": "Connected"},
                                          {"name": "broken", "status": "Failed to connect"}]
