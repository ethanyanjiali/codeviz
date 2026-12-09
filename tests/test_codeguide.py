"""D-029: verified code locations from the diagram generator, on-demand code guides, and the
described Code tab — including levels saved before these fields existed."""

import copy
import json

from fastapi.testclient import TestClient

from codeviz.codebrowse import code_refs, resolve_locator
from codeviz.explain import Level
from codeviz.indexer import analyze_repo
from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.llm.providers import inline_schema
from codeviz.server import create_app, load_level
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


def test_llm_schema_requires_new_fields_without_defaults():
    s = json.dumps(inline_schema(Level))
    assert '"default"' not in s
    iface = inline_schema(Level)["properties"]["parts"]["items"]["properties"]["explain"]
    assert "key_code" in iface["required"]
    assert "code" in iface["properties"]["interfaces"]["items"]["required"]


def test_resolve_locator_forms(mini_repo):
    ix = analyze_repo(mini_repo)
    assert resolve_locator(ix, "mini.engine:Engine")["path"] == "src/mini/engine.py"
    run = resolve_locator(ix, "mini.engine:Engine.run")
    assert run["kind"] == "method" and run["name"] == "Engine.run" and run["end_line"] >= run["line"]
    assert resolve_locator(ix, "src/mini/server.py:generate")["kind"] == "function"
    assert resolve_locator(ix, "src/mini/cache.py") == {"path": "src/mini/cache.py", "line": 1, "end_line": 1,
                                                        "kind": "file", "name": "src/mini/cache.py"}
    assert resolve_locator(ix, "mini.server:Engine")["path"] == "src/mini/engine.py"   # wrong module: lookup
    assert resolve_locator(ix, "mini.engine:NoSuchThing") is None
    assert resolve_locator(ix, "") is None


def test_code_refs_drops_unverifiable_key_code(mini_repo):
    ix = analyze_repo(mini_repo)
    level = {"parts": [{"packages": ["mini.engine"], "explain": {
        "interfaces": [{"name": "Engine", "code": "mini.engine:Engine"}, {"name": "X", "code": "mini.engine:Nope"}],
        "key_code": [{"name": "run", "code": "mini.engine:Engine.run", "why": "w"},
                     {"name": "made up", "code": "mini.fake:Thing", "why": "w"}]}}]}
    out, refs = code_refs(ix, copy.deepcopy(level), lambda p: set())
    assert [k["name"] for k in out["parts"][0]["explain"]["key_code"]] == ["run"]
    assert set(refs) == {"mini.engine:Engine", "mini.engine:Engine.run"}
    assert [i["name"] for i in out["parts"][0]["explain"]["interfaces"]] == ["Engine", "X"]   # kept; UI falls back


def test_old_level_without_code_fields_loads():
    old = {"title": "T", "links": [], "parts": [{"id": "a", "name": "A", "tagline": "t", "kind": "service",
           "packages": [], "can_dive": False, "explain": {"what": ["w"], "key_terms": [],
           "interfaces": [{"name": "I", "kind": "Other", "description": "d"}]}}]}
    lv = load_level(old)
    assert lv.parts[0].explain.key_code == [] and lv.parts[0].explain.interfaces[0].code == ""


def _canned_with_code(canned):
    c = copy.deepcopy(canned)
    eng = next(p for p in c["Level"]["parts"] if p["id"] == "engine")
    eng["explain"]["interfaces"] = [{"name": "Engine", "kind": "Python API", "description": "d", "code": "mini.engine:Engine"}]
    eng["explain"]["key_code"] = [{"name": "Engine.run", "code": "mini.engine:Engine.run", "why": "Runs one request."},
                                  {"name": "Bogus", "code": "mini.engine:Bogus", "why": "x"}]
    c["CodeGuide"] = {"items": [{"name": "generate", "code": "mini.server:generate", "why": "HTTP entry."},
                                {"name": "ghost", "code": "nope:Ghost", "why": "x"}]}
    return c


def test_level_job_stores_verified_refs_and_code_tab_uses_them(tmp_path, mini_repo, canned):
    resp = _canned_with_code(canned)
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones",
                              provider_factory=lambda cfg: FakeProvider(resp)))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    rec = wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER}).json())
    assert set(rec["meta"]["code_refs"]) == {"mini.engine:Engine", "mini.engine:Engine.run"}
    eng = next(p for p in rec["result"]["parts"] if p["id"] == "engine")
    assert [k["name"] for k in eng["explain"]["key_code"]] == ["Engine.run"]

    r = c.get(f"/api/repos/{rid}/code", params={"path": "engine"}).json()
    assert r["start_source"] == "diagram" and r["start"][0]["why"] == "Runs one request."
    assert r["start"][0]["path"] == "src/mini/engine.py"

    top = c.get(f"/api/repos/{rid}/code").json()              # repo panel: parts of the top level
    names = [g["name"] for g in top["groups"]]
    assert "Engine" in names and next(g for g in top["groups"] if g["name"] == "Engine")["items"][0]["name"] == "Engine.run"
    assert top["start"] == [] and top["start_source"] == ""

    rec = wait(c, c.post(f"/api/repos/{rid}/guide", json={"provider": PROVIDER, "path": ""}).json())
    assert [k["name"] for k in rec["result"]["items"]] == ["generate"]
    top = c.get(f"/api/repos/{rid}/code").json()
    assert top["start_source"] == "guide" and top["start"][0]["path"] == "src/mini/server.py"


def test_code_tab_on_pre_d029_level_falls_back(tmp_path, mini_repo, canned):
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones",
                              provider_factory=lambda cfg: FakeProvider(canned)))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER}).json())
    p = next((tmp_path / "data" / "repos" / rid / "levels").glob("*.json"))
    rec = json.loads(p.read_text())
    rec["meta"].pop("code_refs", None)
    for part in rec["result"]["parts"]:
        part["explain"].pop("key_code", None)
        for i in part["explain"]["interfaces"]:
            i.pop("code", None)
    p.write_text(json.dumps(rec))
    r = c.get(f"/api/repos/{rid}/code", params={"path": "engine"}).json()
    assert r["start"] == [] and r["groups"] == []
    top = c.get(f"/api/repos/{rid}/code").json()
    eng = next(g for g in top["groups"] if g["name"] == "Engine")
    assert eng["items"] and all("path" in i for i in eng["items"])      # static symbols as fallback
