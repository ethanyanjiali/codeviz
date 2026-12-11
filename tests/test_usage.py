"""D-050: answers report what actually ran (not which capabilities were on); claude.ai connectors
are flagged as unusable in headless runs."""

from fastapi.testclient import TestClient

from codeviz.jobs import JobManager
from codeviz.llm.claude_code import parse_claude_mcp_list
from codeviz.llm.fake import FakeProvider
from codeviz.llm.usage import track
from codeviz.server import create_app
from codeviz.store import Store
from tests.test_codeviews import wait

PROV = {"kind": "claude_code", "model": "m"}


def test_tool_lines_are_classified_per_provider():
    seen = []
    emit, usage = track(seen.append)
    for line in ["Claude Code 2.1 · model x · auth: Claude subscription",
                 "[1] Read({\"file_path\": \"a.py\"})", "[2] WebSearch({\"query\": \"sglang radix\"})",
                 "[3] WebFetch({\"url\": \"https://x\"})", "[4] mcp__gdrive__search({\"q\": \"design\"})",
                 "[5] mcp__codeviz_remote__read_file({})",                     # dev-box reads: not "MCP"
                 "[6] wiki.lookup({\"q\": 1})",                                # Codex MCP call
                 "[7] web_search(radix attention)", "[8] shell(git log -3)", "[9] Bash({\"command\": \"ls\"})",
                 "[10] search({\"pattern\": \"x\"})", "Codex: 10 tool calls"]:
        emit(line)
    assert len(seen) == 12                                                      # lines pass through
    assert usage.summary() == {"web": 3, "mcp": {"gdrive": 1, "wiki": 1}, "shell": 2}
    _, empty = track(lambda x: None)
    assert empty.summary() == {}


def test_claude_ai_connectors_are_flagged_unusable():
    out = "Checking MCP server health…\n\nclaude.ai Claude Docs: https://x - ✔ Connected\ngdrive: npx gdrive-mcp - ✔ Connected\n"
    s = parse_claude_mcp_list(out)
    assert s[0]["name"] == "claude.ai Claude Docs" and s[0]["usable"] is False and "not available" in s[0]["status"]
    assert s[1] == {"name": "gdrive", "status": "Connected"}


class Emitting(FakeProvider):
    def chat(self, system, history, tools, run_tool, emit, **kw):
        emit("[1] WebFetch({\"url\": \"https://example.com\"})")
        emit("[2] mcp__gdrive__read({})")
        return "answer"

    def list_mcp_servers(self):
        return [{"name": "claude.ai Claude Docs", "status": "x", "usable": False}]


def test_answers_store_tools_used_and_mcp_list_counts_usable(tmp_path, mini_repo, canned):
    fake = Emitting(canned)
    c = TestClient(create_app(Store(tmp_path / "d"), JobManager(), tmp_path / "c", provider_factory=lambda cfg: fake))
    rid = wait(c, c.post("/api/repos", json={"source": str(mini_repo)}).json())["repo_id"]
    wait(c, c.post(f"/api/repos/{rid}/level", json={"provider": PROV, "path": ""}).json())
    chat = wait(c, c.post(f"/api/repos/{rid}/chat", json={"provider": PROV, "message": "q",
                                                          "capabilities": {"web": True, "mcp": True}}).json())
    bot = chat["messages"][-1]
    assert bot["tools_used"] == {"web": 1, "mcp": {"gdrive": 1}}
    assert "capabilities" in bot                                                 # what was on, kept
    info = c.post("/api/mcp-servers", json={"provider": PROV}).json()
    assert info["listed"] and info["usable"] == 0


def test_ui_files_are_revalidated_on_every_load(tmp_path):
    """D-049b: after an update the web view must not reuse a cached stylesheet or script."""
    c = TestClient(create_app(Store(tmp_path / "d"), JobManager(), tmp_path / "c"))
    for path in ("/", "/static/style.css", "/static/app.js"):
        r = c.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path
    assert "cache-control" not in c.get("/api/health").headers
