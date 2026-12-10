"""Knowledge API + MCP server for other assistants (D-038)."""

import io
import json
import threading

import uvicorn
from fastapi.testclient import TestClient

from codeviz import mcp_server
from codeviz.jobs import JobManager
from codeviz.llm.fake import FakeProvider
from codeviz.server import create_app
from codeviz.store import Store
from tests.test_codeviews import wait

PROV = {"kind": "claude_code", "model": "m"}


def _setup(tmp_path, mini_repo, canned, reply="The engine caches prompts in `src/mini/cache.py:1`."):
    fake = FakeProvider(canned, reply=reply)
    store = Store(tmp_path / "data")
    app = create_app(store, JobManager(), tmp_path / "clones", provider_factory=lambda cfg: fake)
    c = TestClient(app)
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    return c, app, fake, store, rid


def test_catalog_overview_component_and_lookups(tmp_path, mini_repo, canned):
    c, _, _, _, rid = _setup(tmp_path, mini_repo, canned)
    cat = c.get("/api/kb/v1/codebases").json()
    assert cat["machine"] == "local" and cat["codebases"][0]["id"] == rid and not cat["codebases"][0]["has_overview"]
    o = c.get(f"/api/kb/v1/codebases/{rid}/overview").json()
    assert "No architecture diagram yet" in o["markdown"] and "A tiny server" in o["readme"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": ""}).json())
    o = c.get(f"/api/kb/v1/codebases/{rid}/overview").json()
    assert [p["id"] for p in o["parts"]][:2] == ["api", "engine"] and "## Architecture" in o["markdown"]
    assert "API server → Engine: prompts" in o["markdown"] and o["coverage"]["covered"] > 0
    comp = c.get(f"/api/kb/v1/codebases/{rid}/component?path=engine").json()
    assert comp["name"] == "Engine" and comp["files"] >= 2 and "# Engine" in comp["markdown"]
    assert c.get(f"/api/kb/v1/codebases/{rid}/component?path=nope").status_code == 400
    hits = c.get(f"/api/kb/v1/codebases/{rid}/search?q=Engine").json()
    assert hits["hits"] and "`src/mini/" in hits["markdown"]
    f = c.get(f"/api/kb/v1/codebases/{rid}/file?path=src/mini/engine.py&start=1&end=3").json()
    assert f["start"] == 1 and f["end"] == 3 and "    1  " in f["markdown"]
    assert c.get(f"/api/kb/v1/codebases/{rid}/file?path=../etc/passwd").status_code in (400, 404)
    s = c.get(f"/api/kb/v1/codebases/{rid}/symbols?name=Engine").json()
    assert s["definitions"][0]["path"] == "src/mini/engine.py"


def test_ask_reads_code_and_is_not_saved(tmp_path, mini_repo, canned):
    c, _, fake, store, rid = _setup(tmp_path, mini_repo, canned)
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": ""}).json())
    res = wait(c, c.post(f"/api/kb/v1/codebases/{rid}/ask", json={"question": "How is caching done?", "component": "engine",
                                                                 "provider": PROV}).json())
    assert res["answer"].startswith("The engine caches") and res["component"] == "engine"
    call = fake.calls[-1]
    assert "another assistant" in call["history"][-1]["content"] and call["capabilities"] == {}
    assert not store.list_chats(rid)                                        # not saved in Codeviz
    assert c.post(f"/api/kb/v1/codebases/{rid}/ask", json={"question": "x", "component": "nope", "provider": PROV}).status_code == 400


def _serve(app):
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    while not srv.started:
        pass
    port = srv.servers[0].sockets[0].getsockname()[1]
    return srv, f"http://127.0.0.1:{port}"


def test_mcp_server_over_stdio_against_a_live_backend(tmp_path, mini_repo, canned):
    c, app, _, _, rid = _setup(tmp_path, mini_repo, canned)
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": ""}).json())
    srv, url = _serve(app)
    try:
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_codebases", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "codebase_overview", "arguments": {"codebase": f"local/{rid}"}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "find_symbol", "arguments": {"codebase": rid, "name": "Cache"}}},
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "codebase_overview", "arguments": {"codebase": "devbox/x"}}},
                {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "read_code", "arguments": {"codebase": rid}}},
                {"jsonrpc": "2.0", "id": 8, "method": "nope"}]
        out = io.StringIO()
        mcp_server.main(lambda: mcp_server.Client(url), io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out)
        res = {r["id"]: r for r in map(json.loads, out.getvalue().splitlines())}
        assert set(res) == {1, 2, 3, 4, 5, 6, 7, 8}                           # no reply to the notification
        assert res[1]["result"]["serverInfo"]["name"] == "codeviz"
        assert {t["name"] for t in res[2]["result"]["tools"]} >= {"list_codebases", "ask_codebase", "get_answer", "read_code"}
        text = lambda i: res[i]["result"]["content"][0]["text"]  # noqa: E731
        assert f"`local/{rid}`" in text(3) and "This Mac" in text(3)
        assert "## Architecture" in text(4)
        assert "src/mini/cache.py" in text(5)
        assert res[6]["result"]["isError"] and "dev box" in text(6)            # boxes need the desktop gateway
        assert res[7]["result"]["isError"] and "path" in text(7)
        assert res[8]["error"]["code"] == -32601
        # ask_codebase through MCP: waits for the job and returns the cited answer
        out2 = io.StringIO()
        ask = {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "ask_codebase", "arguments": {"codebase": rid, "question": "caching?"}}}
        mcp_server.main(lambda: mcp_server.Client(url), io.StringIO(json.dumps(ask) + "\n"), out2)
        answer = json.loads(out2.getvalue())["result"]["content"][0]["text"]
        assert "The engine caches" in answer and "Answered by" in answer
    finally:
        srv.should_exit = True


def test_mcp_client_reports_gateway_errors(monkeypatch):
    c = mcp_server.Client("http://127.0.0.1:9", token="t", gateway=True)
    try:
        c.get("/v1/health", timeout=1)
        raise AssertionError("should fail")
    except mcp_server.ToolError as e:
        assert "Open the Codeviz app" in str(e)
    assert c._kb("devbox/abc", "/overview") == "/v1/codebases/devbox/abc/overview"
    assert c._kb("abc", "/overview") == "/v1/codebases/local/abc/overview"
