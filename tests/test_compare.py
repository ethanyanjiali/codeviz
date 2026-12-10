"""Comparing codebases (D-034): relation evidence, matrix post-processing, endpoints, chat."""

import shutil
import textwrap

from fastapi.testclient import TestClient

from codeviz.compare import (Comparison, MultiRepoTools, codebase_keys, extension_evidence, fork_evidence,
                             needs_import_paths, postprocess, relation)
from codeviz.explain.schemas import Level
from codeviz.indexer import analyze_repo
from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.server import create_app
from codeviz.store import Store
from tests.test_codeviews import wait


def _fork(mini_repo, tmp_path):
    """A copy of the mini repo with one file changed and one added (an out-of-tree fork)."""
    fork = tmp_path / "fork"
    shutil.copytree(mini_repo, fork)
    (fork / "src/mini/cache.py").write_text("class Cache:\n    def get(self, k):\n        return k  # changed\n")
    (fork / "src/mini/accel.py").write_text("class AccelBackend:\n    pass\n")
    return fork


def _extension(tmp_path):
    """An out-of-tree package built on `mini`: imports it and subclasses its Backend."""
    ext = tmp_path / "ext"
    files = {
        "README.md": "# Ext\nOut-of-tree accelerator support for mini.\n",
        "ext_accel/__init__.py": "",
        "ext_accel/backend.py": """
            from mini.engine import Backend, Engine
            from mini.cache import Cache

            class AccelBackend(Backend):
                def __init__(self):
                    self.cache = Cache()
            """,
        "ext_accel/register.py": "import mini.server\nfrom mini.engine import Engine\nfrom mini.cache import Cache\n",
    }
    for rel, text in files.items():
        p = ext / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip("\n"))
    return ext


def _level(canned):
    return Level.model_validate(canned["Level"])


def test_fork_evidence(mini_repo, tmp_path, canned):
    a, b = analyze_repo(str(mini_repo)), analyze_repo(str(_fork(mini_repo, tmp_path)))
    ev = fork_evidence(a, b, _level(canned))
    assert ev["ratio"] > 0.9 and ev["only_other"] >= 1 and ev["identical"] == ev["shared"] - 1
    assert ev["per_part"]["engine"]["changed"] == 1            # cache.py belongs to the Engine part
    assert relation([a, b], [_level(canned), None])["mode"] == "fork"


def test_extension_evidence(mini_repo, tmp_path, canned):
    base, ext = analyze_repo(str(mini_repo)), analyze_repo(str(_extension(tmp_path)))
    ev = extension_evidence(ext, base, _level(canned))
    assert ev["edges"] >= 5 and ev["importers"] == 2
    assert {"cls": "ext_accel.backend:AccelBackend", "base": "mini.engine:Backend"} in ev["subclasses"]
    assert "mini.engine:Engine" in ev["per_part"]["engine"]["symbols"]
    rel = relation([base, ext], [_level(canned), None])
    assert rel["mode"] == "extension" and rel["pairs"][0]["base"] == "A"
    # picked the other way round, the base is still the imported codebase
    assert relation([ext, base], [None, _level(canned)])["pairs"][0]["base"] == "B"


def test_old_index_needs_reindex(mini_repo):
    ix = analyze_repo(str(mini_repo))
    assert not needs_import_paths(ix)
    for m in ix["modules"].values():
        m.pop("ext_import_paths")
    assert needs_import_paths(ix)


def _comparison(**over):
    data = {"headline": "Same core, accelerator backend added", "takeaways": ["t1", "t2"], "rows": [
        {"id": "cache", "role": "Cache", "status": "unchanged", "difference": "Same", "choices": [],
         "cells": [{"codebase": "A", "parts": ["engine"], "note": "LRU"}, {"codebase": "B", "parts": ["ghost-x"], "note": ""}]},
        {"id": "backend", "role": "Backend", "status": "extended", "difference": "Accelerator backend",
         "cells": [{"codebase": "A", "parts": ["engine", "nope"], "note": "abstract"}, {"codebase": "Z", "parts": [], "note": ""}],
         "choices": [{"topic": "Plug-in point", "tradeoff": "t", "picks": [
             {"codebase": "A", "choice": "ABC", "code": ["mini.engine:Backend", "mini.engine:Invented"]},
             {"codebase": "B", "choice": "subclass", "code": ["ext_accel.backend:AccelBackend"]}]}]},
    ]}
    data.update(over)
    return Comparison.model_validate(data)


def test_postprocess_keeps_real_parts_and_code_and_orders(mini_repo, tmp_path, canned):
    a, b = analyze_repo(str(mini_repo)), analyze_repo(str(_extension(tmp_path)))
    comp, refs = postprocess(_comparison(), [a, b], [_level(canned), None], "extension")
    assert [r.id for r in comp.rows] == ["backend", "cache"]           # extended first, unchanged last
    backend = comp.rows[0]
    assert [c.codebase for c in backend.cells] == ["A", "B"] and backend.cells[0].parts == ["engine"]
    picks = backend.choices[0].picks
    assert picks[0].code == ["mini.engine:Backend"] and picks[1].code == ["ext_accel.backend:AccelBackend"]
    assert refs["A"]["mini.engine:Backend"]["path"] == "src/mini/engine.py"
    assert comp.rows[1].cells[1].parts == []                            # B has no diagram -> no part ids


def test_multi_repo_tools_and_keys(mini_repo, tmp_path):
    a, b = analyze_repo(str(mini_repo)), analyze_repo(str(_fork(mini_repo, tmp_path)))
    keys = codebase_keys([a, b])
    assert keys[0] != keys[1]                                           # same repo name -> still unique
    t = MultiRepoTools([a, b], keys)
    assert "changed" in t.run("read_file", {"codebase": keys[1], "path": "src/mini/cache.py", "start_line": 1, "end_line": 5})
    assert all("codebase" in s["parameters"]["required"] for s in t.specs())


def test_comparison_endpoints_and_chat(tmp_path, mini_repo, canned):
    ext = _extension(tmp_path)
    responses = {**canned, "Comparison": _comparison().model_dump()}
    fake = FakeProvider(responses, reply="They differ in `ext:ext_accel/backend.py:4`.")
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones", provider_factory=lambda cfg: fake))
    a = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    b = wait(c, c.post("/api/repos", json={"source": str(ext)}).json())["repo_id"]
    prov = {"kind": "claude_code", "model": "default"}
    assert c.post("/api/comparisons", json={"repos": [a], "provider": prov}).status_code == 400
    rec = wait(c, c.post("/api/comparisons", json={"repos": [a, b], "provider": prov}).json())
    assert rec["relation"]["mode"] == "extension" and [r["name"] for r in rec["repos"]] == ["mini", "ext"]
    assert rec["result"]["rows"][0]["id"] == "backend" and not rec["stale"]
    # both top levels were generated on the way (neither had a diagram)
    assert c.get(f"/api/repos/{a}/level").status_code == 200 and c.get(f"/api/repos/{b}/level").status_code == 200
    cid = rec["meta"]["id"]
    assert c.post("/api/comparisons", json={"repos": [a, b], "provider": prov}).json()["cached"] is True
    listed = c.get("/api/comparisons").json()
    assert listed[0]["id"] == cid and listed[0]["names"] == ["mini", "ext"]

    chat = wait(c, c.post(f"/api/comparisons/{cid}/chat", json={"provider": prov, "message": "how?", "row": "backend"}).json())
    assert chat["messages"][0]["row"] == "backend" and chat["messages"][-1]["content"].startswith("They differ")
    call = fake.calls[-1]
    assert "selected the row \"Backend\"" in call["system"] and str(ext) in call["system"]
    assert "codebase" in call["tools_params"]["read_file"]
    assert call["extra_dirs"] == [str(ext.resolve())] or call["extra_dirs"] == [str(ext)]
    assert c.get("/api/comparisons").json()[0]["chat_count"] == 1

    # regenerating a codebase's top level marks the comparison stale
    c.post(f"/api/repos/{a}/level", json={"provider": prov, "path": "", "force": True})
    wait(c, c.post(f"/api/repos/{a}/level", json={"provider": prov, "path": "", "force": True}).json())
    assert c.get(f"/api/comparisons/{cid}").json()["stale"] is True
    assert c.delete(f"/api/comparisons/{cid}").json()["ok"] and c.get(f"/api/comparisons/{cid}").status_code == 404


def test_a_few_borrowed_imports_are_not_an_extension(mini_repo, tmp_path, canned):
    """A big project importing a couple of things from another stays 'independent' (D-034)."""
    big = tmp_path / "big"
    (big / "bigpkg").mkdir(parents=True)
    (big / "bigpkg" / "__init__.py").write_text("")
    for i in range(120):
        (big / "bigpkg" / f"m{i}.py").write_text(f"def f{i}():\n    return {i}\n")
    (big / "bigpkg" / "kernels.py").write_text(
        "from mini.engine import Engine\nfrom mini.cache import Cache\nimport mini.server\nfrom mini.engine import Backend\nimport mini.cache\n")
    base, other = analyze_repo(str(mini_repo)), analyze_repo(str(big))
    rel = relation([base, other], [_level(canned), None])
    assert rel["mode"] == "independent"
    assert rel["pairs"][0]["borrows"]["by"] == "B" and rel["pairs"][0]["borrows"]["edges"] >= 5
