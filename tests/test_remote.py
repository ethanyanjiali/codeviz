"""Remote mode (D-030): token gate, source roots, provider approvals, path confinement, scan
budget, revision identity, job cancel. Local mode must be unaffected."""

import os
import secrets
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from codeviz.codebrowse import BrowseError, read_file, safe_path
from codeviz.errors import UserError
from codeviz.indexer import analyze_repo
from codeviz.indexer.fs import Budget, vcs_revision
from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.remote import RemoteConfig, RemoteError, TokenGate, read_token_file
from codeviz.server import create_app
from codeviz.store import Store


def token_file(tmp_path, mode=0o600):
    p = tmp_path / "token"
    p.write_text(secrets.token_hex(32))
    os.chmod(p, mode)
    return p


def make(tmp_path, mini_repo, canned=None, **kw):
    cfg = RemoteConfig(token_file=token_file(tmp_path), roots=[mini_repo], **kw)
    app = create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones",
                     provider_factory=lambda c: FakeProvider(canned or {}), remote=cfg)
    c = TestClient(app)
    c.headers["X-Codeviz-Token"] = cfg.token_file.read_text()
    return c, cfg


def wait(c, job):
    for _ in range(300):
        if job.get("status") in ("done", "error", "cancelled") or job.get("cached"):
            return job
        time.sleep(0.02)
        job = c.get(f"/api/jobs/{job['id']}").json()
    raise AssertionError("timeout")


def test_token_file_must_be_private(tmp_path):
    with pytest.raises(RemoteError):
        read_token_file(token_file(tmp_path, 0o644))
    short = tmp_path / "short"
    short.write_text("abc")
    os.chmod(short, 0o600)
    with pytest.raises(RemoteError):
        read_token_file(short)


def test_gate_and_rotation(tmp_path):
    p = token_file(tmp_path)
    gate = TokenGate(p)
    old = p.read_text()
    assert gate.allows(old) and not gate.allows("x" * 64) and not gate.allows(None)
    time.sleep(0.01)
    p.write_text(secrets.token_hex(32))
    os.chmod(p, 0o600)
    assert not gate.allows(old) and gate.allows(p.read_text())


def test_every_route_but_health_needs_the_token(tmp_path, mini_repo):
    c, _ = make(tmp_path, mini_repo)
    h = c.get("/api/health", headers={"X-Codeviz-Token": ""}).json()
    assert h["mode"] == "remote" and h["protocol"] == {"name": "codeviz-remote", "version": 1} and h["boot_id"]
    for path in ("/api/repos", "/api/presets", "/api/connection", "/", "/static/app.js"):
        assert c.get(path, headers={"X-Codeviz-Token": "wrong"}).status_code == 401, path
    assert c.get("/api/repos").status_code == 200


def test_sources_confined_to_roots(tmp_path, mini_repo):
    c, cfg = make(tmp_path, mini_repo)
    outside = tmp_path / "outside"
    outside.mkdir()
    (mini_repo / "link").symlink_to(outside)
    for src in (str(outside), "https://github.com/a/b", "git@github.com:a/b.git", "relative/dir",
                f"{mini_repo}/../outside", str(mini_repo / "link")):
        r = c.post("/api/repos", json={"source": src})
        assert r.status_code == 400 and r.json()["error_info"]["kind"] == "source", src
    job = wait(c, c.post("/api/open", json={"source": str(mini_repo)}).json())
    assert job.get("result", {}).get("repo_id")


def test_providers_need_approval_and_no_mac_keys(tmp_path, mini_repo, canned):
    c, _ = make(tmp_path, mini_repo, canned, allow_providers=["claude_code", "plugin:gw"])
    assert {p["id"] for p in c.get("/api/presets").json()} == {"claude_code"}
    rid = wait(c, c.post("/api/open", json={"source": str(mini_repo)}).json())["result"]["repo_id"]
    bad = c.post(f"/api/repos/{rid}/level", json={"provider": {"kind": "anthropic", "model": "m"}})
    assert bad.status_code == 400 and bad.json()["error_info"]["kind"] == "provider"
    key = c.post(f"/api/repos/{rid}/level", json={"provider": {"kind": "claude_code", "model": "m", "api_key": "sk-x"}})
    assert key.status_code == 400 and "API keys" in key.json()["detail"]
    ok = wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": {"kind": "claude_code", "model": "m"}}).json())
    assert ok["status"] == "done"


def test_browse_only_and_no_shell(tmp_path, mini_repo):
    c, _ = make(tmp_path, mini_repo, caps=["web", "shell", "mcp"])
    conn = c.get("/api/connection").json()
    assert conn["browse_only"] and conn["caps"] == ["web", "mcp"]
    assert c.get("/api/presets").json() == []


def test_safe_path_rejects_escapes_and_symlinks(tmp_path, mini_repo):
    (tmp_path / "secret.txt").write_text("s")
    (mini_repo / "evil").symlink_to(tmp_path / "secret.txt")
    ix = analyze_repo(mini_repo)
    for rel in ("/etc/hosts", "../secret.txt", "src/../../secret.txt", "evil"):
        with pytest.raises(BrowseError):
            safe_path(ix, rel)
    assert read_file(ix, "src/mini/engine.py")["path"] == "src/mini/engine.py"


def test_scan_budget_names_subfolders(tmp_path, mini_repo):
    with pytest.raises(UserError) as e:
        analyze_repo(mini_repo, budget=Budget(max_entries=3))
    assert e.value.kind == "too_large" and "src" in e.value.detail


def test_budget_progress_can_cancel(mini_repo):
    class Stop(Exception):
        pass

    def progress(_line):
        raise Stop()
    with pytest.raises(Stop):
        analyze_repo(mini_repo, budget=Budget(progress=progress, every=1))


def test_revision_is_part_of_identity(tmp_path, mini_repo):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    run = lambda *a: subprocess.run(["git", *a], cwd=mini_repo, env=env, check=True, capture_output=True)  # noqa: E731
    assert vcs_revision(mini_repo) is None or vcs_revision(mini_repo)["vcs"] != "git"
    run("init", "-q")
    run("add", "-A")
    run("commit", "-qm", "one")
    a = analyze_repo(mini_repo)
    run("commit", "-q", "--allow-empty", "-m", "two")       # same files, same line counts, new commit
    b = analyze_repo(mini_repo)
    assert a["revision"]["vcs"] == "git" and a["revision"]["id"] != b["revision"]["id"]
    assert a["fingerprint"] != b["fingerprint"]


def test_job_cancel(tmp_path):
    jobs = JobManager()

    def work(emit):
        for _ in range(500):
            emit("tick")
            time.sleep(0.01)
        return "finished"
    j = jobs.submit("t", "t", work)
    time.sleep(0.05)
    assert jobs.cancel(j.id)
    for _ in range(100):
        if j.status != "running":
            break
        time.sleep(0.02)
    assert j.status == "cancelled" and not jobs.cancel(j.id)


def test_local_mode_unchanged(tmp_path, mini_repo):
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones"))
    assert c.get("/api/repos").status_code == 200
    assert c.get("/api/connection").json() == {"mode": "local"}
