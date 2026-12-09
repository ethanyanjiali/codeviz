import time

from fastapi.testclient import TestClient

from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.server import create_app
from codeviz.store import Store

PROVIDER = {"kind": "anthropic", "model": "fake-model"}


def wait(client, job):
    if job.get("cached"):
        return job["result"]
    for _ in range(200):
        j = client.get(f"/api/jobs/{job['id']}").json()
        if j["status"] in ("done", "error"):
            assert j["status"] == "done", j["log"]
            return j["result"]
        time.sleep(0.02)
    raise AssertionError("job timeout")


def test_end_to_end_with_fake_provider(tmp_path, mini_repo, canned):
    canned["Level"]["parts"][1]["packages"] = ["mini"]                   # engine: enough modules to dive
    fake = FakeProvider(canned, reply="It caches.")
    app = create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones",
                     provider_factory=lambda cfg: fake)
    c = TestClient(app)
    assert c.get("/api/presets").json()[0]["id"] == "claude_code"

    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    assert c.get("/api/repos").json()[0]["id"] == rid
    assert c.get(f"/api/repos/{rid}/level").status_code == 404           # not generated yet

    top = wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER}).json())
    assert top["meta"]["model"] == "fake-model" and top["meta"]["path"] == ""
    assert c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER}).json()["cached"] is True
    assert c.get(f"/api/repos/{rid}/level").json()["result"]["title"] == "Mini"

    # dive into "engine" (can_dive survives post-processing because it now covers all of mini)
    sub = wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER, "path": "engine"}).json())
    assert sub["meta"]["path"] == "engine"
    assert {e["id"] for e in sub["meta"]["externals"]} == {"api", "router"}   # parent's neighbours of engine
    assert sub["meta"]["model"] == "fake-model"
    assert "API server (id api) sends to Engine" in fake.calls[-1]["user"]
    assert "Scope: mini › Engine" in fake.calls[-1]["user"]
    # parts without depth can't be dived into; unknown parts 404
    assert c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER, "path": "router"}).status_code == 400
    assert c.post(f"/api/repos/{rid}/level", json={"provider": PROVIDER, "path": "nope"}).status_code == 404

    # conversation about a selected part keeps history
    chat = wait(c, c.post(f"/api/repos/{rid}/chat",
                          json={"provider": PROVIDER, "path": "engine", "message": "How?"}).json())
    assert [m["role"] for m in chat["messages"]] == ["user", "assistant"]
    chat = wait(c, c.post(f"/api/repos/{rid}/chat",
                          json={"provider": PROVIDER, "path": "engine", "message": "And then?"}).json())
    assert len(chat["messages"]) == 4 and len(fake.calls[-1]["history"]) == 3
    assert c.get(f"/api/repos/{rid}/chat", params={"path": "engine"}).json()["messages"][-1]["content"] == "It caches."
    c.delete(f"/api/repos/{rid}/chat", params={"path": "engine"})
    assert c.get(f"/api/repos/{rid}/chat", params={"path": "engine"}).json()["messages"] == []
    assert c.get("/api/repos/nope-00000000/level").status_code == 404


def test_open_endpoint(tmp_path, mini_repo, canned):
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones",
                              provider_factory=lambda cfg: FakeProvider(canned)))
    h = c.get("/api/health").json()
    assert h["ok"] and h["app"] == "codeviz" and h["api"] == 1 and h["mode"] == "local"
    first = c.post("/api/open", json={"source": str(mini_repo)}).json()
    assert "id" in first and not first.get("cached")                      # not indexed yet -> job
    rid = wait(c, first)["repo_id"]
    again = c.post("/api/open", json={"source": str(mini_repo)}).json()
    assert again["cached"] is True and again["result"]["repo_id"] == rid  # already indexed -> instant
    assert c.post("/api/open", json={"source": str(tmp_path / "nope")}).status_code == 404
