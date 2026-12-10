"""Re-index when the indexer changes, past conversations, chats that follow renamed parts,
answers stamped with the code they were about (D-037)."""

import json

from fastapi.testclient import TestClient

from codeviz.indexer import INDEXER_VERSION
from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.server import create_app
from codeviz.store import Store
from tests.conftest import _part
from tests.test_codeviews import wait
from tests.test_coverage import _tree

PROV = {"kind": "claude_code", "model": "m"}


def _app(tmp_path, fake):
    store = Store(tmp_path / "data")
    return TestClient(create_app(store, JobManager(), tmp_path / "clones", provider_factory=lambda cfg: fake)), store


def test_old_indexer_is_flagged_and_reindex_finds_the_rest(tmp_path, canned):
    """The acceptance check from the proposal: a Buck-style folder indexed by a pre-D-036 indexer
    is flagged without any code change; one re-index finds the missing code; coverage then says
    what the old diagram leaves out; the old diagram stays."""
    root = _tree(tmp_path / "box" / "turbo", "none")
    fake = FakeProvider({"Level": {"title": "T", "parts": [_part("comm", "Comm", ["comm"])], "links": [], "external_links": []}})
    c, store = _app(tmp_path, fake)
    rid = wait(c, c.post("/api/repos", json={"source": str(root)}).json())["repo_id"]
    # simulate an index written by the old indexer: fewer files, no indexer_version
    ix = store.index(rid)
    ix.pop("indexer_version")
    ix["modules"] = {n: m for n, m in ix["modules"].items() if n.startswith("comm.")}
    ix["stats"]["modules"] = len(ix["modules"])
    store.save_repo(store.meta(rid), ix)
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": ""}).json())
    fr = c.get(f"/api/repos/{rid}/freshness").json()
    assert fr["indexer_outdated"] and fr["indexer_version"] == 1 and fr["current_indexer_version"] == INDEXER_VERSION
    assert not fr["changed"]                                         # the code didn't change
    assert c.get(f"/api/repos/{rid}/level?path=").json()["meta"]["coverage"]["covered"] == 1.0   # by the old index

    res = wait(c, c.post(f"/api/repos/{rid}/refresh").json())
    assert res["files_before"] == 1 and res["files_after"] == 6
    assert not c.get(f"/api/repos/{rid}/freshness").json()["indexer_outdated"]
    meta = c.get(f"/api/repos/{rid}/level?path=").json()["meta"]
    assert meta["coverage"]["covered"] < 0.3 and "moe" in {a["key"] for a in meta["coverage"]["missing"]}
    assert meta["coverage_at_generation"]["covered"] == 1.0          # what it looked like back then


def test_new_conversation_archives_and_can_be_restored(tmp_path, mini_repo, canned):
    c, _ = _app(tmp_path, FakeProvider(canned, reply="answer one"))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": ""}).json())
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROV, "path": "engine", "message": "first q"}).json())
    r = c.delete(f"/api/repos/{rid}/chat?path=engine").json()
    assert r["archived"] and c.get(f"/api/repos/{rid}/chat?path=engine").json()["messages"] == []
    past = c.get(f"/api/repos/{rid}/chat/archive?path=engine").json()
    assert len(past) == 1 and past[0]["first_user"] == "first q" and past[0]["count"] == 1
    old = c.get(f"/api/repos/{rid}/chat/archive?path=engine&id={past[0]['id']}").json()
    assert old["messages"][0]["content"] == "first q"
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROV, "path": "engine", "message": "second q"}).json())
    restored = c.post(f"/api/repos/{rid}/chat/restore", json={"path": "engine", "id": past[0]["id"]}).json()
    assert restored["messages"][0]["content"] == "first q"
    assert [p["first_user"] for p in c.get(f"/api/repos/{rid}/chat/archive?path=engine").json()] == ["second q"]
    assert c.get(f"/api/repos/{rid}/chat/archive?path=engine&id=../x").status_code == 404


class Renamer(FakeProvider):
    """Second top level renames 'engine' to 'core' (same packages)."""
    def __init__(self, canned):
        super().__init__(canned, reply="ok")
        self.n = 0

    def structured(self, system, user, schema, emit):
        self.n += 1
        data = json.loads(json.dumps(self.responses[schema.__name__]))
        if self.n > 1 and schema.__name__ == "Level":
            for p in data["parts"]:
                if p["id"] == "engine":
                    p["id"], p["name"] = "core", "Core"
        self.last_model = "fake"
        return schema.model_validate(data)


def test_chats_follow_a_renamed_part_and_answers_are_stamped(tmp_path, mini_repo, canned):
    c, _ = _app(tmp_path, Renamer(canned))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    first = wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": ""}).json())
    chat = wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROV, "path": "engine", "message": "how?"}).json())
    bot = chat["messages"][-1]
    assert bot["level_at"] == first["meta"]["created_at"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": "", "force": True}).json())
    assert c.get(f"/api/repos/{rid}/chat?path=engine").json()["messages"] == []
    moved = c.get(f"/api/repos/{rid}/chat?path=core").json()
    assert moved["messages"][0]["content"] == "how?" and moved["meta"]["moved_from"] == "engine"


def test_comparison_chat_reset_archives(tmp_path, mini_repo, canned):
    from tests.test_compare import _comparison, _extension
    ext = _extension(tmp_path)
    c, _ = _app(tmp_path, FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="ok"))
    a = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    b = wait(c, c.post("/api/repos", json={"source": str(ext)}).json())["repo_id"]
    cid = wait(c, c.post("/api/comparisons", json={"repos": [a, b], "provider": PROV}).json())["meta"]["id"]
    wait(c, c.post(f"/api/comparisons/{cid}/chat", json={"provider": PROV, "message": "diff?"}).json())
    c.delete(f"/api/comparisons/{cid}/chat")
    past = c.get(f"/api/comparisons/{cid}/chat/archive").json()
    assert len(past) == 1 and past[0]["first_user"] == "diff?"
    assert c.get(f"/api/comparisons/{cid}/chat/archive?id={past[0]['id']}").json()["messages"][0]["content"] == "diff?"
