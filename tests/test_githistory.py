"""Git history in chat context and pulling in the app (D-053)."""

import subprocess

import pytest
from fastapi.testclient import TestClient

from codeviz.errors import UserError
from codeviz.explain.tasks import chat_turn
from codeviz.githistory import history_text, pull, pull_status, resolve
from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.server import create_app
from codeviz.store import Store
from tests.test_codeviews import wait


def g(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(path, name, text, msg):
    (path / name).parent.mkdir(parents=True, exist_ok=True)
    (path / name).write_text(text)
    g(path, "add", "-A")
    g(path, "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-qm", msg)
    return g(path, "rev-parse", "HEAD")


@pytest.fixture
def upstream_and_clone(tmp_path):
    up = tmp_path / "up"
    up.mkdir()
    g(up, "init", "-q", "-b", "main")
    first = commit(up, "pkg/a.py", "def a():\n    return 1\n", "first")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{up}", str(clone)], check=True)
    return up, clone, first


def test_pull_fast_forwards_and_keeps_the_history_between(upstream_and_clone):
    up, clone, first = upstream_and_clone
    assert pull_status(clone) == {"branch": "main", "upstream": "origin/main"}
    second = commit(up, "pkg/b.py", "def b():\n    return 2\n", "add b")
    third = commit(up, "docs/c.md", "c\n", "add docs")
    res = pull(clone, emit=lambda _: None)
    assert (res["before"], res["after"], res["commits"]) == (first, third, 2)
    assert resolve(clone, "HEAD") == third and resolve(clone, second)
    text = history_text(clone, [("the diagram was drawn", first)], "")
    assert "Since the diagram was drawn" in text and "2 commit(s)" in text and "add b" in text and "add docs" in text
    assert pull(clone, emit=lambda _: None)["commits"] == 0          # already up to date


def test_pull_refuses_to_merge_or_overwrite(upstream_and_clone, tmp_path):
    up, clone, _ = upstream_and_clone
    commit(up, "pkg/a.py", "def a():\n    return 2\n", "upstream edit")
    (clone / "pkg/a.py").write_text("local edit\n")                  # uncommitted, would be overwritten
    with pytest.raises(UserError, match="Couldn't fast-forward"):
        pull(clone, emit=lambda _: None)
    g(clone, "checkout", "--", "pkg/a.py")
    commit(clone, "pkg/local.py", "x = 1\n", "local commit")         # diverged
    with pytest.raises(UserError, match="diverged"):
        pull(clone, emit=lambda _: None)
    solo = tmp_path / "solo"
    solo.mkdir()
    g(solo, "init", "-q", "-b", "main")
    commit(solo, "a.py", "x = 1\n", "only")
    assert pull_status(solo) == {"branch": "main", "upstream": None}
    with pytest.raises(UserError, match="no upstream"):
        pull(solo, emit=lambda _: None)


def test_history_names_mentioned_commits_and_not_git_is_empty(upstream_and_clone, tmp_path):
    up, clone, first = upstream_and_clone
    commit(up, "pkg/b.py", "b = 1\n", "add b")
    pull(clone, emit=lambda _: None)
    text = history_text(clone, [], f"Tell me what changed since {first[:8]}")
    assert f"Since {first[:8]} (mentioned by the user)" in text and "add b" in text
    assert "deadbeef1" in history_text(clone, [], "and since deadbeef1?")   # says it isn't there
    plain = tmp_path / "plain"
    plain.mkdir()
    assert history_text(plain, [], "since abcdef1") == ""


def test_chat_gets_the_history_and_refresh_pulls(upstream_and_clone, tmp_path):
    up, clone, first = upstream_and_clone
    commit(up, "pkg/b.py", "def b():\n    return 2\n", "add b")
    store = Store(tmp_path / "data")
    c = TestClient(create_app(store, JobManager(), tmp_path / "repos"))
    j = c.post("/api/repos", json={"source": str(clone)}).json()
    rid = wait(c, j)["repo_id"]
    f = c.get(f"/api/repos/{rid}/freshness").json()
    assert f["can_pull"] and f["upstream"] == "origin/main"
    res = wait(c, c.post(f"/api/repos/{rid}/refresh", json={}).json())   # local folder: no pull by default
    assert res["pulled"] is None
    res = wait(c, c.post(f"/api/repos/{rid}/refresh", json={"pull": True}).json())
    assert res["pulled"]["commits"] == 1 and res["after"] == resolve(clone, "HEAD")
    fake = FakeProvider()
    chat_turn(fake, store.index(rid), [], [{"role": "user", "content": f"what changed since {first[:8]}?"}],
              emit=lambda _: None)
    system = [x for x in fake.calls if x["op"] == "chat"][-1]["system"]
    assert "## Code history" in system and "add b" in system
