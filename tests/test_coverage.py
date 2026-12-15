"""Reading the whole codebase and saying when a diagram doesn't (D-036): indexer layouts, the
coverage guard with one revision round, diagram versions, code freshness and refresh."""

import subprocess

from fastapi.testclient import TestClient

from codeviz.explain.tasks import generate_level
from codeviz.indexer import analyze_repo, areas_text, code_areas, level_coverage
from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.server import create_app
from codeviz.store import Store
from tests.conftest import _part
from tests.test_codeviews import wait

AREAS = {"comm": 3000, "moe": 9000, "placement": 2500, "reshard": 600, "attention": 1500, "common": 120}


def _tree(root, with_init):
    """A folder of sibling areas; `with_init`: "all" | "some" | "none" (Buck-style) | "root"."""
    if with_init in ("root",):
        (root).mkdir(parents=True, exist_ok=True)
        (root / "__init__.py").write_text("")
    for i, (d, n) in enumerate(AREAS.items()):
        p = root / d
        p.mkdir(parents=True, exist_ok=True)
        (p / "core.py").write_text("\n".join(f"def f{k}():\n    return {k}" for k in range(n)))
        if with_init in ("all", "root") or (with_init == "some" and i % 2 == 0):
            (p / "__init__.py").write_text("")
    (root.parent / "sibling_outside").mkdir(exist_ok=True)
    (root.parent / "sibling_outside" / "__init__.py").write_text("")
    (root.parent / "sibling_outside" / "big.py").write_text("x = 1\n" * 5000)
    return root


def test_every_layout_indexes_every_area_and_nothing_outside(tmp_path):
    for mode in ("all", "some", "none", "root"):
        root = _tree(tmp_path / mode / "proj", mode)
        ix = analyze_repo(str(root))
        tops = {m["path"].split("/")[0] for m in ix["modules"].values()}
        assert set(AREAS) <= tops, (mode, tops)
        assert not any("sibling_outside" in m["path"] or m["path"].startswith("..") for m in ix["modules"].values()), mode


def test_monorepo_absolute_imports_resolve_by_suffix(tmp_path):
    r = tmp_path / "proj"
    (r / "moe").mkdir(parents=True)
    (r / "comm").mkdir()
    (r / "comm" / "resources.py").write_text("def make():\n    pass\n")
    (r / "moe" / "core.py").write_text("from big.mono.team.proj.comm.resources import make\n")
    ix = analyze_repo(str(r))
    assert ix["modules"]["moe.core"]["imports"] == ["comm.resources"] and ix["modules"]["comm.resources"]["fan_in"] == 1


def test_areas_and_coverage(tmp_path):
    ix = analyze_repo(str(_tree(tmp_path / "p", "none")))
    keys = [a["key"] for a in code_areas(ix)]
    assert keys[0] == "moe" and "common" in keys
    assert "moe: " in areas_text(ix)
    cov = level_coverage(ix, [["comm"], ["placement"]])
    assert cov["covered"] < 0.5 and {"moe", "attention", "reshard"} <= {a["key"] for a in cov["missing"]}
    assert level_coverage(ix, [[k] for k in AREAS])["covered"] == 1.0


class TwoDrafts(FakeProvider):
    """First draft leaves out the biggest area; the revision covers it."""
    def __init__(self, first, second):
        super().__init__({})
        self.drafts, self.prompts = [first, second], []

    def structured(self, system, user, schema, emit):
        self.prompts.append(user)
        return schema.model_validate(self.drafts.pop(0))


def _lvl(parts):
    return {"title": "P", "parts": parts, "links": [], "external_links": []}


def test_coverage_guard_asks_once_for_a_revision(tmp_path):
    ix = analyze_repo(str(_tree(tmp_path / "p", "none")))
    first = _lvl([_part("comm", "Comm", ["comm"]), _part("place", "Placement", ["placement"])])
    second = _lvl([_part("comm", "Comm", ["comm"]), _part("moe", "MoE", ["moe"]),
                   _part("rest", "Ops", ["placement", "reshard", "attention", "common"])])
    prov, log = TwoDrafts(first, second), []
    level = generate_level(prov, ix, [], log.append)
    assert [p.id for p in level.parts] == ["comm", "moe", "rest"]
    assert "Code by area" in prov.prompts[0] and "leaves out these areas: moe" in prov.prompts[1]
    assert any("left out moe" in line for line in log)


def test_coverage_guard_keeps_a_good_first_draft(tmp_path):
    ix = analyze_repo(str(_tree(tmp_path / "p", "none")))
    good = _lvl([_part("moe", "MoE", ["moe"]), _part("rest", "Rest", ["comm", "placement", "reshard", "attention", "common"])])
    prov = TwoDrafts(good, good)
    generate_level(prov, ix, [], lambda m: None)
    assert len(prov.prompts) == 1


def _git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def test_versions_freshness_and_refresh(tmp_path, mini_repo, canned):
    _git(mini_repo, "init", "-q")
    _git(mini_repo, "add", "-A")
    _git(mini_repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
    fake = FakeProvider(canned)
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones", provider_factory=lambda cfg: fake))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    prov = {"kind": "claude_code", "model": "m"}
    first = wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": prov, "path": ""}).json())
    assert "coverage" in first["meta"] and 0 < first["meta"]["coverage"]["covered"] <= 1
    assert c.get(f"/api/repos/{rid}/level/versions?path=").json() == []
    assert c.get(f"/api/repos/{rid}/freshness").json()["changed"] is False

    # code moves on: freshness notices; refresh re-indexes; regenerating keeps the old version
    (mini_repo / "src/mini/new_feature.py").write_text("class Feature:\n    pass\n")
    _git(mini_repo, "add", "-A")
    _git(mini_repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "two")
    fr = c.get(f"/api/repos/{rid}/freshness").json()
    assert fr["changed"] is True and fr["indexed"]["id"] != fr["current"]["id"]
    res = wait(c, c.post(f"/api/repos/{rid}/refresh").json())
    assert res["changed"] and res["files_after"] == res["files_before"] + 1
    assert c.get(f"/api/repos/{rid}/freshness").json()["changed"] is False
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": prov, "path": "", "force": True}).json())
    versions = c.get(f"/api/repos/{rid}/level/versions?path=").json()
    assert len(versions) == 1 and versions[0]["revision"]["id"] == first["meta"]["revision"]["id"]
    old = c.get(f"/api/repos/{rid}/level?path=&version={versions[0]['version']}").json()
    assert old["version"] == versions[0]["version"] and old["meta"]["created_at"] == first["meta"]["created_at"]
    assert c.get(f"/api/repos/{rid}/level?path=&version=../x").status_code == 404


def test_repo_with_no_indexed_code_says_so_instead_of_crashing(tmp_path):
    """A deployment repo whose only code is in scripts/ and tests (llm-d) indexes to nothing:
    the level must fail with a clear UserError, not `list index out of range`."""
    import pytest
    from codeviz.errors import UserError
    root = tmp_path / "deploy"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "guide.py").write_text("def main():\n    return 1\n")
    (root / "charts").mkdir()
    (root / "charts" / "values.yaml").write_text("replicas: 2\n")
    ix = analyze_repo(str(root))
    assert ix["modules"] == {}
    assert code_areas(ix) == [] and level_coverage(ix, [])["missing"] == []
    assert areas_text(ix).startswith("## Code by area")
    with pytest.raises(UserError, match="No source code to map in deploy"):
        generate_level(FakeProvider(), ix, [], emit=lambda _: None)
