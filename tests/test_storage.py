"""Custom data location (D-018): settings, relocation modes, guards, iCloud placeholders."""

import json
import time

from fastapi.testclient import TestClient

from codeviz.jobs import JobManager
from codeviz.server import create_app
from codeviz.settings import AppSettings, describe_folder
from codeviz.store import Store, materialize


def make(tmp_path):
    home = tmp_path / "home"
    settings = AppSettings(home)
    store = Store(settings.data_dir)
    jobs = JobManager()
    c = TestClient(create_app(store, jobs, home / "repos", settings=settings))
    return c, store, settings, jobs


def index_repo(c, repo):
    j = c.post("/api/repos", json={"source": str(repo)}).json()
    for _ in range(200):
        j = c.get(f"/api/jobs/{j['id']}").json()
        if j["status"] == "done":
            return j["result"]["repo_id"]
        time.sleep(0.02)
    raise AssertionError(j)


def test_move_then_reset(tmp_path, mini_repo):
    c, store, settings, _ = make(tmp_path)
    rid = index_repo(c, mini_repo)
    default = settings.default_data_dir
    cloud = tmp_path / "iCloud" / "Codeviz"
    assert describe_folder(cloud) == {"path": str(cloud), "exists": False, "has_data": False,
                                      "codebases": 0, "in_icloud": False}
    r = c.post("/api/settings/data-location", json={"path": str(cloud), "mode": "move"}).json()
    assert r["data_dir"] == str(cloud) and (cloud / "repos" / rid / "index.json").exists()
    assert not default.exists()                                           # moved, not copied
    assert json.loads((settings.home / "settings.json").read_text()) == {"data_dir": str(cloud)}
    assert AppSettings(settings.home).data_dir == cloud                   # survives a restart
    assert c.get("/api/repos").json()[0]["id"] == rid
    c.post("/api/settings/data-location", json={"path": None, "mode": "move"})   # back to default
    assert (default / "repos" / rid).exists() and not (settings.home / "settings.json").read_text().count("data_dir")


def test_use_existing_and_conflicts(tmp_path, mini_repo):
    c, store, settings, jobs = make(tmp_path)
    index_repo(c, mini_repo)
    shared = tmp_path / "shared"
    c.post("/api/settings/data-location", json={"path": str(shared), "mode": "copy"})
    assert (settings.default_data_dir / "repos").exists()                 # copy keeps the original
    assert c.get("/api/settings/inspect", params={"path": str(shared)}).json()["codebases"] == 1
    # another location with data: move/copy refuse, "use" adopts it
    other = tmp_path / "other"
    assert c.post("/api/settings/data-location", json={"path": str(settings.default_data_dir), "mode": "move"}).status_code == 409
    r = c.post("/api/settings/data-location", json={"path": str(settings.default_data_dir), "mode": "use"})
    assert r.status_code == 200 and r.json()["data_dir"] == str(settings.default_data_dir)
    # guards
    assert c.post("/api/settings/data-location", json={"path": "relative/dir"}).status_code == 400
    inside = settings.default_data_dir / "nested"
    assert c.post("/api/settings/data-location", json={"path": str(inside)}).status_code == 400
    jobs.submit("x", "slow", lambda emit: time.sleep(0.5))
    assert c.post("/api/settings/data-location", json={"path": str(other)}).status_code == 409


def test_icloud_placeholder_is_downloaded(tmp_path):
    f = tmp_path / "meta.json"
    ph = tmp_path / ".meta.json.icloud"
    ph.write_text("")
    calls = []

    def fake_download(path):            # what `brctl download` eventually does
        calls.append(path)
        path.write_text('{"ok": 1}')
    assert materialize(f, download=fake_download) and calls == [f]
    assert not materialize(tmp_path / "missing.json")


def test_index_is_parsed_once_and_reread_when_the_file_changes(tmp_path, monkeypatch):
    """D-052b: opening a codebase reads its index several times; a big one must be parsed once,
    and a re-index (new file) must be seen at once."""
    store = Store(tmp_path / "data")
    ix = {"repo": str(tmp_path / "r"), "repo_name": "r", "stats": {}, "languages": [], "modules": {"a": {"loc": 1}}}
    rid = store.save_repo({}, ix)
    parses = []
    real = json.loads
    monkeypatch.setattr("codeviz.store.json.loads", lambda s, *a, **k: parses.append(1) or real(s, *a, **k))
    first = store.index(rid)
    assert store.index(rid) is first and len(parses) == 1
    store.save_repo({}, {**ix, "modules": {"a": {"loc": 1}, "b": {"loc": 2}}})
    assert set(store.index(rid)["modules"]) == {"a", "b"}


def test_listing_comparisons_never_parses_an_index(tmp_path, monkeypatch):
    """D-052b: the names come from meta.json; parsing two 20 MB indexes kept a menu loading."""
    c, store, _, _ = make(tmp_path)
    ids = [store.save_repo({}, {"repo": str(tmp_path / n), "repo_name": n, "stats": {}, "languages": [],
                                "modules": {}}) for n in ("one", "two")]
    (store.root / "comparisons").mkdir(parents=True, exist_ok=True)
    (store.root / "comparisons" / "cmp-0123456789ab.json").write_text(json.dumps(
        {"meta": {"id": "cmp-0123456789ab", "repos": ids}, "relation": {"mode": "independent"}, "result": {"headline": "h"}}))
    monkeypatch.setattr(store, "index", lambda rid: (_ for _ in ()).throw(AssertionError("index parsed")))
    listed = c.get("/api/comparisons").json()
    assert [x["names"] for x in listed if x["id"] == "cmp-0123456789ab"] == [["one", "two"]]
