"""Walkthroughs (D-040): generation, verification, versions, suggestions, diving into a step."""

from fastapi.testclient import TestClient

from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.server import create_app
from codeviz.store import Store
from codeviz.walkthrough import walkthrough_id
from tests.test_codeviews import wait

PROV = {"kind": "claude_code", "model": "m"}


def _step(sid, part, action, **kw):
    return {"id": sid, "part": part, "kind": kw.get("kind", "step"), "action": action, "detail": f"{action}.",
            "handoff": kw.get("handoff", "prompt"), "code": kw.get("code", []), "trail": kw.get("trail", []),
            "note": kw.get("note", ""), "diff": kw.get("diff", "same")}


WALK = {
    "kind": "journey", "title": "A generate request", "trigger": "POST /generate", "outcome": "the text",
    "conditions": [], "risks": [],
    "steps": [
        _step("recv", "api", "Receives the HTTP call", code=["mini.server:generate", "mini.server:Invented"],
              trail=[{"text": "FastAPI route calls generate", "code": "mini.server:generate"},
                     {"text": "made-up hop", "code": "nope:Nothing"}]),
        _step("ghost-step", "nowhere", "Not a real component"),
        _step("run", "engine", "Runs the prompt", code=["mini.engine:Engine.run"]),
        _step("done", "api", "Returns the result", handoff=""),
    ],
    "branches": [{"at": "run", "condition": "cache hit", "rejoin": "done",
                  "steps": [_step("hit", "engine", "Returns the cached value", code=["mini.cache:Cache.get"])]},
                 {"at": "ghost-step", "condition": "never", "rejoin": "", "steps": [_step("x", "api", "x")]}],
}
SUGG = {"items": [{"kind": "journey", "title": "A generate request", "question": "What happens to a generate request?"},
                  {"kind": "change", "title": "Add a new backend", "question": "What would I touch to add a backend?"}]}


def _client(tmp_path, mini_repo, canned):
    fake = FakeProvider({**canned, "Walkthrough": WALK, "Suggestions": SUGG}, reply="NOTES: generate -> Engine.run")
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones", provider_factory=lambda cfg: fake))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": ""}).json())
    return c, fake, rid


def test_generate_verifies_parts_and_code_and_keeps_versions(tmp_path, mini_repo, canned):
    c, fake, rid = _client(tmp_path, mini_repo, canned)
    rec = wait(c, c.post(f"/api/repos/{rid}/walkthroughs", json={"provider": PROV, "question": "What happens to a generate request?"}).json())
    wt = rec["result"]
    assert [s["id"] for s in wt["steps"]] == ["recv", "run", "done"]                 # unknown component dropped
    assert wt["steps"][0]["code"] == ["mini.server:generate"]                        # invented locator dropped
    assert [h["code"] for h in wt["steps"][0]["trail"]] == ["mini.server:generate", ""]
    assert rec["refs"]["mini.engine:Engine.run"]["path"] == "src/mini/engine.py"
    assert len(wt["branches"]) == 1 and wt["branches"][0]["at"] == "run" and wt["branches"][0]["rejoin"] == "done"
    trace = next(x for x in fake.calls if x["op"] == "chat")
    assert "Components on it" in trace["system"] and "read_file" in trace["tools"] and trace["capabilities"] == {}
    wid = rec["meta"]["id"]
    assert wid == walkthrough_id("", "What happens to a generate request?", None)
    again = c.post(f"/api/repos/{rid}/walkthroughs", json={"provider": PROV, "question": "What happens to a generate request?"}).json()
    assert again["cached"] is True
    wait(c, c.post(f"/api/repos/{rid}/walkthroughs", json={"provider": PROV, "question": "What happens to a generate request?", "force": True}).json())
    assert len(c.get(f"/api/repos/{rid}/walkthroughs/{wid}/versions").json()) == 1
    listing = c.get(f"/api/repos/{rid}/walkthroughs").json()
    assert listing["saved"][0]["id"] == wid and listing["suggestions"] is None
    assert c.get(f"/api/repos/{rid}/walkthroughs/../x").status_code == 404
    assert c.post(f"/api/repos/{rid}/walkthroughs", json={"provider": PROV, "question": "x", "kind": "poem"}).status_code == 400


def test_suggestions_are_cached_per_level_version(tmp_path, mini_repo, canned):
    c, _, rid = _client(tmp_path, mini_repo, canned)
    res = wait(c, c.post(f"/api/repos/{rid}/walkthroughs/suggest", json={"provider": PROV}).json())
    assert [x["kind"] for x in res["items"]] == ["journey", "change"]
    assert c.get(f"/api/repos/{rid}/walkthroughs").json()["suggestions"][0]["title"] == "A generate request"
    assert c.post(f"/api/repos/{rid}/walkthroughs/suggest", json={"provider": PROV}).json()["cached"] is True
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": "", "force": True}).json())
    assert c.get(f"/api/repos/{rid}/walkthroughs").json()["suggestions"] is None   # the diagram changed


def test_dive_into_a_step_draws_on_the_components_level(tmp_path, mini_repo, canned):
    c, fake, rid = _client(tmp_path, mini_repo, canned)
    top = wait(c, c.post(f"/api/repos/{rid}/walkthroughs", json={"provider": PROV, "question": "generate?"}).json())
    sub = wait(c, c.post(f"/api/repos/{rid}/walkthroughs", json={
        "provider": PROV, "path": "engine", "question": "Inside Engine: Runs the prompt",
        "parent": {"wid": top["meta"]["id"], "step": "run"}}).json())
    assert sub["meta"]["level_path"] == "engine" and sub["meta"]["parent"] == {"wid": top["meta"]["id"], "step": "run"}
    assert c.get(f"/api/repos/{rid}/level?path=engine").status_code == 200        # the sub-level was mapped on the way
    trace = [x for x in fake.calls if x["op"] == "chat"][-1]["system"]
    assert "zooms into step 2" in trace and "enters Engine from API server" in trace and "handing" in trace


def test_kb_walkthrough_text(tmp_path, mini_repo, canned):
    c, _, rid = _client(tmp_path, mini_repo, canned)
    res = wait(c, c.post(f"/api/kb/v1/codebases/{rid}/walkthrough", json={"question": "generate?", "provider": PROV}).json())
    md = res["markdown"]
    assert md.startswith("# A generate request (Journey)") and "1. **API server**" in md and "⑂ **If cache hit:**" in md
    assert c.get(f"/api/kb/v1/codebases/{rid}/walkthroughs").json()["walkthroughs"] == []   # not saved


def test_outside_steps_other_ideas_and_low_effort_layout(tmp_path, mini_repo, canned):
    """D-040b: steps in other systems are kept as `outside`; "Other ideas" excludes earlier
    suggestions; the mechanical layout pass runs at low effort."""
    walk = {**WALK, "kind": "feature", "steps": [
        _step("host", "", "SGLang calls the library", handoff="KV pages"),
        *WALK["steps"]], "branches": []}
    walk["steps"][0]["outside"] = "SGLang"
    seen_cfgs = []
    fake = FakeProvider({**canned, "Walkthrough": walk, "Suggestions": SUGG}, reply="notes")

    def factory(cfg):
        seen_cfgs.append(cfg.effort)
        return fake
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones", provider_factory=factory))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": ""}).json())
    rec = wait(c, c.post(f"/api/repos/{rid}/walkthroughs", json={"provider": PROV, "question": "How does it integrate with SGLang?"}).json())
    first = rec["result"]["steps"][0]
    assert first["outside"] == "SGLang" and first["part"] == "" and rec["result"]["kind"] == "feature"
    assert "low" in seen_cfgs                                                        # layout pass at low effort
    md = c.get(f"/api/kb/v1/codebases/{rid}/walkthroughs?id={rec['meta']['id']}").json()["markdown"]
    assert "**SGLang (outside)**" in md
    wait(c, c.post(f"/api/repos/{rid}/walkthroughs/suggest", json={"provider": PROV, "force": True,
                                                                   "exclude": ["A generate request"]}).json())
    sug_prompt = [x for x in fake.calls if x["op"] == "structured"][-1]
    assert "Already suggested" in sug_prompt["user"] and "A generate request" in sug_prompt["user"]


def test_asking_about_a_step_sends_the_step_to_the_agent(tmp_path, mini_repo, canned):
    """D-040c: "Ask about this step" — the agent gets the step's detail, call trail with code
    locations and neighbours; the message is tagged; follow-ups keep the context in history."""
    c, fake, rid = _client(tmp_path, mini_repo, canned)
    rec = wait(c, c.post(f"/api/repos/{rid}/walkthroughs", json={"provider": PROV, "question": "generate?"}).json())
    chat = wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROV, "path": "engine", "message": "why here?",
                                                          "about": {"wid": rec["meta"]["id"], "step": "run"}}).json())
    user = chat["messages"][0]
    assert user["content"] == "why here?" and user["about"] == "step 2 of “A generate request”"
    sent = fake.calls[-1]["history"][-1]["content"]
    assert "<context>" in sent and "Step 2 — Engine: Runs the prompt" in sent
    assert "mini.engine:Engine.run (src/mini/engine.py:" in sent and "Previous step: API server" in sent
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROV, "path": "engine", "message": "and then?"}).json())
    assert "<context>" in fake.calls[-1]["history"][0]["content"]                   # kept for follow-ups
    bad = c.post(f"/api/repos/{rid}/chat", json={"provider": PROV, "path": "engine", "message": "x", "about": {"wid": rec["meta"]["id"], "step": "nope"}})
    assert bad.status_code == 400
