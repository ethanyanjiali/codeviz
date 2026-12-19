"""Timeline of weekly milestones since Codeviz first saw a codebase (D-054)."""

import os
import subprocess
import time

from fastapi.testclient import TestClient

from codeviz.indexer import analyze_repo
from codeviz.jobs import JobManager
from codeviz.server import create_app
from codeviz.store import Store
from codeviz.timeline import build, _new_path
from tests.test_codeviews import wait

DAY = 86400
T0 = 1796000000 - (1796000000 % (7 * DAY)) + 4 * DAY + 12 * 3600       # a Monday noon (UTC-ish)


def g(path, *args, at=None):
    env = {**os.environ}
    if at:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"@{at} +0000"
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


def commit(path, files: dict, msg, at):
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    g(path, "add", "-A")
    g(path, "-c", "user.name=Ann", "-c", "user.email=a@e", "commit", "-qm", msg, at=at)
    return g(path, "rev-parse", "HEAD")


def fn_lines(n, tag):
    return "\n".join(f"def {tag}{i}():\n    return {i}" for i in range(n)) + "\n"


def make_repo(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    g(r, "init", "-q", "-b", "main")
    base = commit(r, {"app/core/engine.py": fn_lines(200, "e"), "app/api/server.py": fn_lines(50, "s")}, "start", T0)
    # week 1: a new feature area lands over two PRs
    commit(r, {"app/disagg/prefill.py": fn_lines(120, "p")}, "Add disaggregated prefill (#10)", T0 + DAY)
    commit(r, {"app/disagg/decode.py": fn_lines(120, "d")}, "Add decode side (#11)", T0 + 2 * DAY)
    # week 2: only small fixes
    commit(r, {"app/api/server.py": fn_lines(52, "s")}, "Fix typo (#12)", T0 + 8 * DAY)
    # week 3: a big rework of the engine
    commit(r, {"app/core/engine.py": fn_lines(420, "x")}, "Rewrite the engine scheduler (#13)", T0 + 15 * DAY)
    return r, base


PARTS = [{"id": "engine", "name": "Engine", "packages": ["app.core"]},
         {"id": "api", "name": "API", "packages": ["app.api"]},
         {"id": "disagg", "name": "Disaggregation", "packages": ["app.disagg"]}]


def test_weekly_milestones_from_the_commits(tmp_path):
    r, base = make_repo(tmp_path)
    tl = build(r, analyze_repo(str(r)), PARTS, {"first_revision": base}, [])
    assert tl["available"] and tl["baseline"]["rev"] == base and len(tl["commits"]) == 4
    ms = tl["milestones"]
    assert len(ms) == 2                                      # the quiet week has none
    first, last = ms
    assert first["lead"] == "New area app/disagg/" and first["title"] == "Add disaggregated prefill (#10)"
    assert first["parts"]["added"] == ["disagg"]
    assert {c["pr"] for c in first["commits"]} == {"10", "11"}
    assert last["lead"] == "Engine" and last["title"].startswith("Rewrite the engine")
    assert last["parts"]["changed"] == ["engine"]
    assert tl["parts_appear"]["engine"] is None and tl["parts_appear"]["disagg"] is not None
    assert len({m["id"] for m in ms}) == len(ms)              # at most one per week


def test_shallow_clone_starts_at_the_clone(tmp_path):
    r, base = make_repo(tmp_path)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{r}", str(clone)], check=True)
    head = g(clone, "rev-parse", "HEAD")
    tl = build(clone, analyze_repo(str(clone)), PARTS, {}, [])
    assert tl["baseline"]["rev"] == head and tl["baseline"]["how"] == "first clone" and tl["milestones"] == []


def test_endpoint_keeps_first_revision_and_caches(tmp_path):
    r, base = make_repo(tmp_path)
    store = Store(tmp_path / "data")
    c = TestClient(create_app(store, JobManager(), tmp_path / "repos"))
    rid = wait(c, c.post("/api/repos", json={"source": str(r)}).json())["repo_id"]
    head = g(r, "rev-parse", "HEAD")
    assert store.meta(rid)["first_revision"] == head
    commit(r, {"app/api/routes.py": fn_lines(30, "r")}, "Add routes (#14)", T0 + 16 * DAY)
    wait(c, c.post(f"/api/repos/{rid}/refresh", json={}).json())
    assert store.meta(rid)["first_revision"] == head          # kept across re-index
    tl = c.get(f"/api/repos/{rid}/timeline").json()
    assert tl["baseline"]["rev"] == head and len(tl["commits"]) == 1 and tl["has_diagram"] is False
    assert (store.root / "repos" / rid / "timeline.json").exists()
    t = time.perf_counter()
    assert c.get(f"/api/repos/{rid}/timeline").json() == tl
    assert time.perf_counter() - t < 0.5


def test_rename_paths():
    assert _new_path("a/{old => new}/f.py") == "a/new/f.py"
    assert _new_path("x.py => y.py") == "y.py"
    assert _new_path("a/{ => sub}/f.py") == "a/sub/f.py"


def test_ai_writes_milestones_once_checked_against_the_measurements(tmp_path):
    """D-054b: the model names each milestone from its measurements; cited parts and commits are
    validated; a write-up is reused until the milestone's commits change; force rewrites."""
    from codeviz.llm.fake import FakeProvider
    from tests.conftest import _part
    r, base = make_repo(tmp_path)
    store = Store(tmp_path / "data")
    week1 = None
    fake = FakeProvider({})
    c = TestClient(create_app(store, JobManager(), tmp_path / "repos", provider_factory=lambda cfg: fake))
    rid = wait(c, c.post("/api/repos", json={"source": str(r)}).json())["repo_id"]
    m = store.meta(rid); m["first_revision"] = base; store._write(store._dir(rid) / "meta.json", m)
    store.save_level(rid, "", {"model": "x", "created_at": time.time()},
                     {"title": "proj", "parts": [_part("api", "API server", ["app.api"]), _part("engine", "Engine", ["app.core"]),
                                                 _part("disagg", "Disaggregation", ["app.disagg"])], "links": [], "external_links": []})
    tl = c.get(f"/api/repos/{rid}/timeline").json()
    assert tl["pending"] == 2 and all("ai" not in m for m in tl["milestones"])
    week1, week3 = tl["milestones"]
    prefill = next(x["short"] for x in week1["commits"] if "prefill" in x["subject"])
    fake.responses["MilestoneNotes"] = {"milestones": [
        {"id": week1["id"], "title": "Disaggregated prefill and decode",
         "summary": "Adds app/disagg with separate prefill and decode stages.", "why": "Scales the two phases apart.",
         "parts": ["disagg", "made-up"], "key_commits": [prefill + "ffff", "0000000"],
         "features": [{"title": "Prefill stage", "summary": "Adds prefill.py.", "key_commits": [prefill]},
                      {"title": "Decode stage", "summary": "Adds decode.py.", "key_commits": ["nothere1"]}]},
        {"id": week3["id"], "title": "Engine scheduler rewrite", "summary": "Rewrites the engine.",
         "why": "Faster scheduling.", "parts": ["engine"], "key_commits": []},
        {"id": "1999-W01", "title": "invented", "summary": "", "why": "", "parts": [], "key_commits": []}]}
    provider = {"kind": "anthropic", "model": "fake"}
    out = wait(c, c.post(f"/api/repos/{rid}/timeline/write", json={"provider": provider}).json())
    assert out["pending"] == 0
    a1 = out["milestones"][0]["ai"]
    assert a1["title"] == "Disaggregated prefill and decode" and a1["parts"] == ["disagg"]
    assert a1["key_commits"] == [prefill] and a1["model"] == "fake-model"
    call = [x for x in fake.calls if x["op"] == "structured"][-1]
    assert "Add disaggregated prefill (#10)" in call["user"] and "app/disagg/prefill.py" in call["user"]
    assert "functions: p0" in call["user"]                     # symbols of the created files
    assert [f["title"] for f in a1["features"]] == ["Prefill stage", "Decode stage"]
    assert a1["features"][0]["key_commits"] == [prefill] and a1["features"][1]["key_commits"] == []
    assert "Messages of the largest commits" in call["user"]
    # Ask about one big update: the agent gets the write-up, the key commit's message and its diff (D-054c)
    fake.reply = "designed like so"
    j = c.post(f"/api/repos/{rid}/chat", json={"provider": provider, "path": "", "message": "How was it designed?",
                                                "about": {"kind": "milestone", "id": week1["id"], "feature": 0}}).json()
    wait(c, j)
    sent = [x for x in fake.calls if x["op"] == "chat"][-1]["history"][-1]["content"]
    assert "Feature: Prefill stage" in sent and f"Key commit {prefill}" in sent
    assert "+def p0():" in sent and "app/disagg/prefill.py" in sent
    chat = c.get(f"/api/repos/{rid}/chat?path=").json()
    assert chat["messages"][0]["about"] == "the milestone “Prefill stage”"
    n = len(fake.calls)
    assert c.get(f"/api/repos/{rid}/timeline").json()["milestones"][0]["ai"]["title"] == a1["title"]
    wait(c, c.post(f"/api/repos/{rid}/timeline/write", json={"provider": provider}).json())
    assert len(fake.calls) == n                                  # nothing pending: no model call
    wait(c, c.post(f"/api/repos/{rid}/timeline/write", json={"provider": provider, "force": True}).json())
    assert len(fake.calls) == n + 1


def test_pr_links_only_for_github(tmp_path):
    from codeviz.timeline import pr_url_template
    r, _ = make_repo(tmp_path)
    assert pr_url_template(r) is None
    g(r, "remote", "add", "origin", "git@github.com:vllm-project/vllm.git")
    assert pr_url_template(r) == "https://github.com/vllm-project/vllm/pull/{n}"
    g(r, "remote", "set-url", "origin", "https://github.com/a/b")
    assert pr_url_template(r) == "https://github.com/a/b/pull/{n}"
    g(r, "remote", "set-url", "origin", "https://gitlab.com/a/b.git")
    assert pr_url_template(r) is None
