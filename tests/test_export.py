"""Exporting conversations, walkthroughs and diagrams; sending them to Atlas (D-048)."""

import base64
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from codeviz import atlas, export
from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.server import create_app
from codeviz.store import Store
from tests.test_codeviews import wait
from tests.test_remote_code import _ask, _setup
from tests.test_compare import _comparison
from tests.test_walkthrough import PROV, WALK, SUGG


# ---- pure document building

def test_source_links_for_common_hosts():
    assert export.source_link_base("https://github.com/sgl-project/sglang.git", "abc") == \
        "https://github.com/sgl-project/sglang/blob/abc/"
    assert export.source_link_base("git@github.com:o/r.git", "x") == "https://github.com/o/r/blob/x/"
    assert export.source_link_base("https://gitlab.com/g/p", "x") == "https://gitlab.com/g/p/-/blob/x/"
    assert export.source_link_base("/Users/me/code/repo", "x") is None
    assert export.source_link_base("https://github.com/o/r", None) is None
    assert export.source_link_base("https://git.internal.example/o/r", "x") is None


def test_citations_become_line_links_but_symbols_and_code_blocks_stay():
    base = "https://github.com/o/r/blob/abc/"
    md = ("See `src/a/b.py:12-20`, `engine.py:3`, `Scheduler.run`, `torch.nn.Module` and `ext:x/y.rs:7`.\n"
          "```python\nprint(`src/a/b.py:1`)\n```\n")
    out = export.link_citations(md, {None: base, "ext": "https://gitlab.com/e/x/-/blob/r/"})
    assert "[`src/a/b.py:12-20`](https://github.com/o/r/blob/abc/src/a/b.py#L12-L20)" in out
    assert "[`engine.py:3`](https://github.com/o/r/blob/abc/engine.py#L3)" in out
    assert "`Scheduler.run`," in out and "`torch.nn.Module` and" in out
    assert "[`ext:x/y.rs:7`](https://gitlab.com/e/x/-/blob/r/x/y.rs#L7)" in out
    assert "print(`src/a/b.py:1`)" in out                                    # fenced code untouched
    assert export.link_citations(md, {None: None}) == md                     # no host: plain text
    assert "](" not in export.link_citations("`other:a/b.py:3`", {None: base, "ext": base})   # unknown key


def test_conversation_document_has_provenance_and_questions():
    msgs = [{"role": "user", "content": "How does batching work?"},
            {"role": "assistant", "content": "It uses `src/mini/engine.py:5`.", "model": "claude-x"}]
    doc = export.conversation("mini: Engine", ["Conversation about Engine"], msgs,
                              [{"name": "mini", "source": "https://github.com/o/mini", "revision": "0123456789abcdef"}],
                              "conversation", {None: "https://github.com/o/mini/blob/0123456789abcdef/"},
                              "codeviz://open?source=x")
    t = doc["text"]
    assert t.startswith("# mini: Engine\n") and "> Codebases: mini @ 0123456789" in t
    assert "answered by claude-x" in t and "Open in Codeviz: <codeviz://open?source=x>" in t
    assert "## How does batching work?" in t and "(https://github.com/o/mini/blob/0123456789abcdef/src/mini/engine.py#L5)" in t
    assert doc["filename"] == "mini-engine.md" and doc["mime"] == "text/markdown"
    assert doc["meta"]["kind"] == "conversation" and doc["meta"]["questions"] == 1
    assert doc["meta"]["created_at"] is None and doc["meta"]["updated_at"] is None   # no times known
    assert "> Exported from Codeviz: 20" in t


def test_conversation_times_are_iso_with_offset():
    """D-051: when the conversation happened, so Atlas doesn't have to estimate it."""
    msgs = [{"role": "user", "content": "q", "at": 1796900000}, {"role": "assistant", "content": "a", "at": 1796900400},
            {"role": "user", "content": "q2", "at": 1796903600}, {"role": "assistant", "content": "a2", "at": 1796903700}]
    doc = export.conversation("t", [], msgs, [{"name": "m"}], "conversation", {None: None})
    m = doc["meta"]
    assert m["created_at"] == export.iso(1796900000) and m["updated_at"] == export.iso(1796903700)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d", m["created_at"])
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d", m["exported_at"])
    assert f"> Conversation: {m['created_at']} → {m['updated_at']}" in doc["text"]
    old = export.conversation("t", [], [{"role": "user", "content": "q"}], [{"name": "m"}], "conversation",
                              {None: None}, chat_updated=1796900000)                 # saved before 0.10.7
    assert old["meta"]["created_at"] is None and old["meta"]["updated_at"] == export.iso(1796900000)
    assert f"> Conversation: {export.iso(1796900000)}" in old["text"]


# ---- export endpoints

def _client(tmp_path, mini_repo, canned):
    fake = FakeProvider({**canned, "Walkthrough": WALK, "Suggestions": SUGG}, reply="See `src/mini/engine.py:5`.")
    sent = []

    class FakeAtlas:
        def status(self):
            return {"available": True, "graphs": [{"id": "g1", "name": "AI"}], "default_graph": "g1"}

        def send(self, item):
            sent.append(item)
            return {"id": "item-1", "graph": item.get("graph") or "g1", "status": "review"}
    c = TestClient(create_app(Store(tmp_path / "data"), JobManager(), tmp_path / "clones", provider_factory=lambda cfg: fake,
                              atlas_factory=FakeAtlas))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": ""}).json())
    return c, rid, sent


def test_export_codebase_and_component_conversations(tmp_path, mini_repo, canned):
    c, rid, _ = _client(tmp_path, mini_repo, canned)
    assert c.post("/api/export", json={"kind": "chat", "repo": rid, "path": ""}).status_code == 404     # empty
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROV, "message": "What is this?"}).json())
    doc = c.post("/api/export", json={"kind": "chat", "repo": rid, "path": ""}).json()
    assert doc["title"].endswith(": whole codebase") and "## What is this?" in doc["text"]
    saved = c.get(f"/api/repos/{rid}/chat", params={"path": ""}).json()["messages"]
    assert all(isinstance(m.get("at"), float) for m in saved)                       # D-051: per-message time
    assert doc["meta"]["created_at"] and doc["meta"]["created_at"] <= doc["meta"]["updated_at"]
    assert doc["meta"]["codeviz_url"].startswith("codeviz://open?source=")
    wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROV, "path": "engine", "message": "Why?"}).json())
    doc = c.post("/api/export", json={"kind": "chat", "repo": rid, "path": "engine", "link_backend": "devbox"}).json()
    assert doc["title"].endswith(": Engine") and "&sel=engine" in doc["meta"]["codeviz_url"]
    assert doc["meta"]["codeviz_url"].endswith("&backend=devbox")
    aid = c.delete(f"/api/repos/{rid}/chat", params={"path": "engine"}).json()["archived"]   # move to past conversations
    past = c.post("/api/export", json={"kind": "chat", "repo": rid, "path": "engine", "archive": aid}).json()
    assert "## Why?" in past["text"]


def test_export_walkthrough(tmp_path, mini_repo, canned):
    c, rid, _ = _client(tmp_path, mini_repo, canned)
    rec = wait(c, c.post(f"/api/repos/{rid}/walkthroughs", json={"provider": PROV, "question": "generate?"}).json())
    doc = c.post("/api/export", json={"kind": "walkthrough", "repo": rid, "wid": rec["meta"]["id"]}).json()
    assert doc["title"].endswith("A generate request") and "**Starts:** POST /generate" in doc["text"]
    assert "\n\n**Starts:** POST /generate\n\n**Ends:**" in doc["text"]          # not merged into one paragraph
    assert doc["meta"]["created_at"] == export.iso(rec["meta"]["created_at"]) and "> Traced: " in doc["text"]
    assert doc["meta"]["kind"] == "walkthrough"


def test_export_comparison_conversation(tmp_path, mini_repo, canned, monkeypatch):
    fake = FakeProvider({**canned, "Comparison": _comparison().model_dump()}, reply="`mini:src/mini/engine.py:3` vs `ext:a/b.py:1`")
    mac, box, rec, prov = _setup(tmp_path, mini_repo, canned, monkeypatch, fake, lambda b: None)
    _ask(mac, rec, prov, "how do they differ?")
    doc = mac.post("/api/export", json={"kind": "comparison_chat", "cid": rec["meta"]["id"]}).json()
    assert doc["title"] == "Comparison: mini vs ext" and "## how do they differ?" in doc["text"]
    assert [c_["key"] for c_ in doc["meta"]["codebases"]] == ["mini", "ext"] and doc["meta"]["kind"] == "comparison"


def test_send_to_atlas_text_and_png(tmp_path, mini_repo, canned):
    c, rid, sent = _client(tmp_path, mini_repo, canned)
    assert c.get("/api/atlas/status").json()["graphs"][0]["name"] == "AI"
    r = c.post("/api/atlas/send", json={"graph": "g1", "title": "t", "filename": "t.md", "mime": "text/markdown",
                                         "text": "# hi", "kind": "conversation", "meta": {"kind": "conversation"}}).json()
    assert r["ok"] and r["id"] == "item-1" and sent[-1]["text"] == "# hi"
    png = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
    c.post("/api/atlas/send", json={"title": "d", "filename": "d.png", "mime": "image/png", "base64": png, "kind": "diagram"})
    assert sent[-1]["data"].startswith(b"\x89PNG")
    assert c.post("/api/atlas/send", json={"title": "d", "filename": "d.png", "mime": "image/png", "base64": "!!",
                                            "kind": "diagram"}).status_code == 400


def test_atlas_is_mac_only(tmp_path):
    from codeviz.remote import RemoteConfig
    tok = tmp_path / "tok"
    tok.write_text("x" * 40)
    tok.chmod(0o600)
    c = TestClient(create_app(Store(tmp_path / "d"), JobManager(), tmp_path / "c",
                              remote=RemoteConfig(token_file=tok, roots=[tmp_path])), headers={"X-Codeviz-Token": "x" * 40})
    assert c.get("/api/atlas/status").status_code == 404


# ---- the Atlas client against a stand-in intake server

@pytest.fixture
def intake(tmp_path, monkeypatch):
    seen = {"items": [], "auth": [], "mode": "ok"}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            seen["auth"].append(self.headers.get("Authorization"))
            if seen["mode"] == "old":
                return self._send(404, {"error": "Not found"})
            self._send(200, {"ok": True, "api": 1, "graphs": [{"id": "g1", "name": "AI"}, {"id": "g2", "name": "Work"}]})

        def do_POST(self):
            seen["auth"].append(self.headers.get("Authorization"))
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.headers.get("Authorization") != "Bearer secret-token":
                return self._send(401, {"error": "bad token"})
            seen["items"].append(body)
            self._send(201, {"id": "abc", "graph": body.get("graph") or "g1", "status": "review"})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    (tmp_path / "token").write_text("secret-token\n")
    disc = tmp_path / "intake.json"
    disc.write_text(json.dumps({"url": f"http://127.0.0.1:{srv.server_port}", "token_file": str(tmp_path / "token"), "api": 1}))
    monkeypatch.setenv("CODEVIZ_ATLAS_DISCOVERY", str(disc))
    yield seen, tmp_path
    srv.shutdown()


def test_atlas_client_status_and_send(intake):
    seen, tmp = intake
    a = atlas.AtlasClient()
    st = a.status()
    assert st["default_graph"] == "g1" and [g["name"] for g in st["graphs"]] == ["AI", "Work"]
    r = a.send({"graph": "g2", "title": "T", "filename": "t.md", "mime": "text/markdown", "text": "# x",
                "kind": "conversation", "meta": {"kind": "conversation", "codeviz_url": "codeviz://open?source=a"}})
    assert r == {"id": "abc", "graph": "g2", "status": "review"}
    item = seen["items"][-1]
    assert item["kind"] == "codeviz-conversation" and item["source"]["app"] == "codeviz" and item["text"] == "# x"
    assert item["source"]["codeviz_url"] == "codeviz://open?source=a" and len(item["idempotencyKey"]) == 64
    assert "eventDate" not in item                                               # no times given
    a.send({"title": "T", "filename": "t.md", "mime": "text/markdown", "text": "# y", "kind": "conversation",
            "meta": {"kind": "conversation", "created_at": "2026-12-10T14:02:11-08:00",
                     "updated_at": "2026-12-10T15:30:05-08:00", "exported_at": "2026-12-10T22:00:00-08:00"}})
    item = seen["items"][-1]
    assert item["eventDate"] == {"value": "2026-12-10T14:02:11-08:00", "basis": "event",
                                 "evidence": "Codeviz: conversation started at 2026-12-10T14:02:11-08:00"}
    assert item["documentMetadata"] == {"createdAt": "2026-12-10T14:02:11-08:00", "modifiedAt": "2026-12-10T15:30:05-08:00"}
    assert item["exportedAt"] == "2026-12-10T22:00:00-08:00"
    a.send({"title": "D", "filename": "d.png", "mime": "image/png", "data": b"\x89PNG", "kind": "diagram"})
    assert base64.b64decode(seen["items"][-1]["contentBase64"]) == b"\x89PNG" and "graph" not in seen["items"][-1]
    assert all(h == "Bearer secret-token" for h in seen["auth"])
    (tmp / "token").write_text("rotated\n")                         # re-read on every request
    with pytest.raises(atlas.AtlasError) as e:
        a.send({"title": "T", "filename": "t.md", "mime": "text/markdown", "text": "y", "kind": "conversation"})
    assert e.value.kind == "unauthorized"


def test_atlas_client_explains_missing_old_or_closed_atlas(intake, tmp_path, monkeypatch):
    seen, tmp = intake
    seen["mode"] = "old"
    with pytest.raises(atlas.AtlasError) as e:
        atlas.AtlasClient().status()
    assert e.value.kind == "no_intake"
    monkeypatch.setenv("CODEVIZ_ATLAS_DISCOVERY", str(tmp_path / "missing.json"))
    with pytest.raises(atlas.AtlasError) as e:
        atlas.AtlasClient().status()
    assert e.value.kind == "not_installed" and "Save file" in e.value.hint
    dead = tmp_path / "dead.json"
    dead.write_text(json.dumps({"url": "http://127.0.0.1:9", "token_file": str(tmp / "token")}))
    monkeypatch.setenv("CODEVIZ_ATLAS_DISCOVERY", str(dead))
    with pytest.raises(atlas.AtlasError) as e:
        atlas.AtlasClient().status()
    assert e.value.kind == "not_running"
    assert atlas.idempotency_key(b"a", "k", "u") == atlas.idempotency_key(b"a", "k", "u") != atlas.idempotency_key(b"b", "k", "u")
    one = b"# T\n\n> Exported from Codeviz: 2026-12-10T22:00:01-08:00\n\nbody"
    two = b"# T\n\n> Exported from Codeviz: 2026-12-10T22:00:09-08:00\n\nbody"
    assert atlas.idempotency_key(one, "k", "u") == atlas.idempotency_key(two, "k", "u")   # re-send = same item
    old = atlas.dates({"kind": "conversation", "updated_at": "2026-12-10T15:30:05-08:00"})
    assert old["eventDate"]["value"] == "2026-12-10T15:30:05-08:00" and "not recorded" in old["eventDate"]["evidence"]
    assert atlas.dates({"kind": "diagram", "created_at": "2026-12-01T09:00:00+00:00"})["eventDate"]["evidence"] == \
        "Codeviz: diagram drawn at 2026-12-01T09:00:00+00:00"
