"""Repo-wide chat, key code, and the code browser (PLAN-0.7 §1, §4-6), incl. old data."""

import json

from fastapi.testclient import TestClient

from codeviz.codebrowse import BrowseError, definitions, file_owners, file_tree, read_file, search
from codeviz.indexer import analyze_repo, code_highlights
from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.server import create_app
from codeviz.store import Store

PROVIDER = {"kind": "anthropic", "model": "fake"}


def wait(c, job):
    import time
    for _ in range(300):
        if job.get("status") == "done" or job.get("cached"):
            return job["result"]
        assert job.get("status") != "error", job
        time.sleep(0.02)
        job = c.get(f"/api/jobs/{job['id']}").json()
    raise AssertionError("timeout")


def test_code_highlights_ranks_entry_points_and_skips_private(mini_repo):
    ix = analyze_repo(str(mini_repo))
    r = code_highlights(ix)
    assert r["entry_points"][0]["path"] == "src/mini/server.py"
    assert any(e["reasons"] for e in r["entry_points"])
    names = [s["name"] for s in r["symbols"]]
    assert "Engine" in names and not any(n.startswith("_") for n in names)
    scoped = code_highlights(ix, ["mini.cache"])
    assert scoped["files"] == 1 and scoped["symbols"][0]["name"] == "Cache"


def test_code_highlights_tolerates_old_index(mini_repo):
    ix = analyze_repo(str(mini_repo))
    for m in ix["modules"].values():            # an index written before these fields existed
        for k in ("fan_in", "is_entry", "entry_reasons", "functions", "doc"):
            m.pop(k, None)
    r = code_highlights(ix)
    assert r["files"] == len(ix["modules"]) and r["entry_points"] == []


def test_browse_tree_file_search_definitions(mini_repo):
    ix = analyze_repo(str(mini_repo))
    parts = [{"id": "api", "packages": ["mini.server"]}, {"id": "engine", "packages": ["mini.engine", "mini.cache"]}]
    t = file_tree(ix, file_owners(ix, parts))
    by = {f["path"]: f for f in t["files"]}
    assert by["src/mini/server.py"]["part"] == "api" and by["src/mini/server.py"]["entry"]
    assert by["README.md"]["part"] is None and "docs/design.md" in by    # unindexed files are listed too
    f = read_file(ix, "src/mini/engine.py")
    assert "class Engine" in f["text"] and "Engine" in [s["name"] for s in f["symbols"]]
    for bad in ("../outside.txt", "/etc/passwd"):
        try:
            read_file(ix, bad)
            raise AssertionError("escaped")
        except BrowseError:
            pass
    hits = search(ix, "engine().run")["hits"]
    assert hits and hits[0]["path"] == "src/mini/server.py"
    assert definitions(ix, "Engine")[0]["path"] == "src/mini/engine.py"


def test_repo_wide_chat_and_code_routes(tmp_path, mini_repo, canned):
    fake = FakeProvider(canned, reply="It's a tiny server.")
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones",
                              provider_factory=lambda cfg: fake))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]

    # repo-wide chat works before any diagram exists, and uses the overview once it does
    chat = wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROVIDER, "message": "What is this?"}).json())
    assert chat["messages"][-1]["content"] == "It's a tiny server."
    assert "No architecture diagram" in fake.calls[-1]["system"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER}).json())
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROVIDER, "path": "", "message": "Parts?"}).json())
    assert "API server [api]" in fake.calls[-1]["system"] and len(fake.calls[-1]["history"]) == 3
    assert c.get(f"/api/repos/{rid}/chat", params={"path": ""}).json()["messages"][0]["content"] == "What is this?"
    # the repo-wide chat follows the view the user is on; a stale view is ignored, not an error
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROVIDER, "view": "engine", "message": "Here?"}).json())
    assert "They dived into mini › Engine" in fake.calls[-1]["system"]
    msgs = c.get(f"/api/repos/{rid}/chat", params={"path": ""}).json()["messages"]
    assert msgs[-2]["view"] == "engine" and "view" not in msgs[0]
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROVIDER, "view": "gone/away", "message": "?"}).json())
    assert "Viewing the top-level diagram" in fake.calls[-1]["system"]

    assert c.get(f"/api/repos/{rid}/code").json()["entry_points"][0]["path"] == "src/mini/server.py"
    assert c.get(f"/api/repos/{rid}/code", params={"path": "engine"}).json()["files"] == 2
    t = c.get(f"/api/repos/{rid}/tree").json()
    assert {p["id"] for p in t["parts"]} >= {"api", "engine"}
    assert c.get(f"/api/repos/{rid}/file", params={"path": "src/mini/cache.py"}).json()["lines"] == 3
    assert c.get(f"/api/repos/{rid}/file", params={"path": "../x"}).status_code == 400
    assert c.get(f"/api/repos/{rid}/search", params={"q": "Cache"}).json()["hits"]
    assert c.get(f"/api/repos/{rid}/definitions", params={"name": "Cache"}).json()[0]["line"] == 1


def test_level_saved_by_old_version_still_loads(tmp_path, mini_repo, canned):
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones",
                              provider_factory=lambda cfg: FakeProvider(canned)))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER}).json())
    # rewrite the stored level as an early version wrote it: no external_links, no meta.externals
    p = next((tmp_path / "data" / "repos" / rid / "levels").glob("*.json"))
    rec = json.loads(p.read_text())
    rec["result"].pop("external_links", None)
    rec["meta"].pop("externals", None)
    p.write_text(json.dumps(rec))
    assert c.get(f"/api/repos/{rid}/level").status_code == 200
    assert c.get(f"/api/repos/{rid}/tree").json()["parts"]
    assert c.get(f"/api/repos/{rid}/code", params={"path": "api"}).status_code == 200


def test_resolve_names_owner_chain_and_folders(mini_repo):
    from codeviz.codebrowse import owner_chain, resolve_names
    from codeviz.indexer import modules_in_scope
    from codeviz.indexer.views import folders_of
    ix = analyze_repo(str(mini_repo))
    scope = modules_in_scope(ix, ["mini.engine", "mini.cache"])
    r = resolve_names(ix, ["Engine", "Engine.run", "run()", "Cache", "mini/cache.py", "POST /generate",
                           "Nonexistent", "the"], scope)
    assert r["Engine"]["path"] == "src/mini/engine.py" and r["Engine"]["end_line"] > r["Engine"]["line"]
    assert r["Engine.run"]["kind"] == "method" and r["run()"]["path"] == "src/mini/engine.py"
    assert r["mini/cache.py"]["kind"] == "file"
    assert "Nonexistent" not in r and "the" not in r
    r2 = resolve_names(ix, ["POST /generate"], None)                  # route string in the server
    assert r2["POST /generate"]["path"] == "src/mini/server.py" and r2["POST /generate"]["kind"] == "route"

    top = {"parts": [{"id": "api", "name": "API", "packages": ["mini.server"]},
                     {"id": "engine", "name": "Engine", "packages": ["mini.engine", "mini.cache"]}]}
    sub = {"parts": [{"id": "core", "name": "Core", "packages": ["mini.engine"]}]}
    chain = owner_chain(ix, "src/mini/engine.py", {"": top, "engine": sub})
    assert [c["name"] for c in chain] == ["Engine", "Core"] and chain[1]["level"] == "engine"
    assert owner_chain(ix, "README.md", {"": top}) == []

    f = folders_of(["a/b/x.py", "a/b/y.py", "a/c/z.py", "d/w.rs"] + [f"a/b/m{i}.py" for i in range(12)])
    assert f[0] == {"folder": "a/b", "files": 14} and {"folder": "d", "files": 1} in f
    assert folders_of([]) == []


def test_symbols_carry_end_lines_and_old_index_defaults(mini_repo):
    ix = analyze_repo(str(mini_repo))
    syms = read_file(ix, "src/mini/engine.py")["symbols"]
    assert all(s["end_line"] >= s["line"] for s in syms)
    for m in ix["modules"].values():                 # index from before end lines were stored
        for c in m["classes"]:
            c.pop("end_line", None)
    old = read_file(ix, "src/mini/engine.py")["symbols"]
    assert all(s["end_line"] >= s["line"] for s in old)


def test_resolve_and_owner_routes(tmp_path, mini_repo, canned):
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones",
                              provider_factory=lambda cfg: FakeProvider(canned)))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER}).json())
    r = c.post(f"/api/repos/{rid}/resolve", json={"path": "engine", "names": ["Engine", "Cache.get", "nope"]})
    assert r.status_code == 200 and set(r.json()) == {"Engine", "Cache.get"}
    o = c.get(f"/api/repos/{rid}/owner", params={"path": "src/mini/cache.py"}).json()
    assert [x["id"] for x in o["chain"]] == ["engine"]
    assert c.get(f"/api/repos/{rid}/code", params={"path": "engine"}).json()["folders"][0]["folder"] == "src/mini"


def test_recent_chats_list_names_and_order(tmp_path, mini_repo, canned):
    fake = FakeProvider(canned, reply="ok")
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones",
                              provider_factory=lambda cfg: fake))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER}).json())
    assert c.get(f"/api/repos/{rid}/chats").json() == []
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROVIDER, "path": "engine", "message": "how?"}).json())
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROVIDER, "path": "", "view": "api",
                                                  "message": "what is this?"}).json())
    chats = c.get(f"/api/repos/{rid}/chats").json()
    assert [x["path"] for x in chats] == ["", "engine"]                 # newest first
    assert chats[0]["names"] == [] and chats[0]["view_names"] == ["API server"]
    assert chats[1]["names"] == ["Engine"] and chats[1]["count"] == 1 and chats[1]["last_user"] == "how?"


def test_search_ignores_ignore_files_above_the_codebase(tmp_path):
    """A monorepo checkout can have ignore files above the codebase folder; they must not hide
    the codebase's files from text search (D-032)."""
    from codeviz.codebrowse import search
    from codeviz.indexer import analyze_repo
    mono = tmp_path / "mono"
    proj = mono / "team" / "proj"
    (proj / "pkg").mkdir(parents=True)
    (proj / "pkg" / "__init__.py").write_text("")
    (proj / "pkg" / "device.py").write_text("def pick_device():\n    return 'device'\n")
    (mono / ".ignore").write_text("*\n")                     # hides everything under it from ripgrep
    (mono / ".rgignore").write_text("team/\n")
    index = analyze_repo(str(proj))
    hits = search(index, "device")["hits"]
    assert any(h["path"] == "pkg/device.py" for h in hits), hits
