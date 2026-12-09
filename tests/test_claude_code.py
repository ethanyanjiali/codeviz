"""ClaudeCodeProvider against a fake `claude` executable (no model calls)."""

import json
import stat
import sys
import textwrap

import pytest

from codeviz.indexer import analyze_repo
from codeviz.llm import ProviderConfig, ProviderError, make_provider

FAKE = textwrap.dedent('''\
    #!{python}
    import json, os, sys
    args = sys.argv[1:]
    stdin = sys.stdin.read()
    json.dump({{"args": args, "cwd": os.getcwd(), "stdin": stdin}}, open({log!r}, "w"))
    repo = args[args.index("--add-dir") + 1] if "--add-dir" in args else ""
    out = json.loads(os.environ.get("FAKE_CC_OUTPUT", "null"))
    err = os.environ.get("FAKE_CC_ERROR") == "1"
    if out is not None and repo:
        out = json.loads(json.dumps(out).replace("REPO", repo))
    ev = [
        {{"type": "system", "subtype": "init", "model": "fake", "apiKeySource": "none"}},
        {{"type": "assistant", "message": {{"content": [
            {{"type": "tool_use", "name": "Read", "input": {{"file_path": repo + "/src/mini/engine.py"}}}}]}}}},
        {{"type": "result", "subtype": "error_max_turns" if err else "success",
         "is_error": err, "num_turns": 3, "total_cost_usd": 0.01,
         "structured_output": out, "result": "boom" if err else os.environ.get("FAKE_CC_TEXT", "")}},
    ]
    for e in ev:
        print(json.dumps(e))
    ''')


@pytest.fixture
def fake_cc(tmp_path, monkeypatch):
    log = tmp_path / "cc-call.json"
    exe = tmp_path / "claude"
    exe.write_text(FAKE.format(python=sys.executable, log=str(log)))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)

    def make(output, result_text="", error=False):
        monkeypatch.setenv("FAKE_CC_OUTPUT", json.dumps(output))
        monkeypatch.setenv("FAKE_CC_TEXT", result_text)
        monkeypatch.setenv("FAKE_CC_ERROR", "1" if error else "0")
        cfg = ProviderConfig(kind="claude_code", model="sonnet", effort="high", extra={"binary": str(exe)})
        return make_provider(cfg), log
    return make


def test_chat_isolated_with_transcript(fake_cc, mini_repo, canned):
    from codeviz.explain import Part, chat_turn
    provider, log = fake_cc(None, result_text="It caches.")
    engine = Part.model_validate(canned["Level"]["parts"][1])
    history = [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"},
               {"role": "user", "content": "How does caching work?"}]
    lines = []
    out = chat_turn(provider, analyze_repo(str(mini_repo)), [engine], history, lines.append)
    assert out == "It caches."
    call = json.loads(log.read_text())
    a = call["args"]
    assert "<user>\nq1\n</user>" in call["stdin"] and call["stdin"].endswith("How does caching work?")
    assert call["cwd"] != str(mini_repo) and "codeviz-cc-" in call["cwd"]     # repo CLAUDE.md not loaded
    assert a[a.index("--tools") + 1] == "Read,Grep,Glob" and "--json-schema" not in a
    assert a[a.index("--permission-mode") + 1] == "dontAsk"
    assert a[a.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in a and "--no-session-persistence" in a
    assert a[a.index("--add-dir") + 1] == str(mini_repo.resolve())
    assert a[a.index("--model") + 1] == "sonnet" and a[a.index("--effort") + 1] == "high"
    assert "Read, Grep and Glob" in a[a.index("--system-prompt") + 1]
    assert any(line.startswith("[1] Read(") and "src/mini/engine.py" in line for line in lines)


def test_structured_uses_no_tools(fake_cc, canned):
    from codeviz.explain import Level
    provider, log = fake_cc(canned["Level"])
    lvl = provider.structured("sys", "user", Level, emit=lambda _: None)
    assert lvl.parts[0].id == "api"
    a = json.loads(log.read_text())["args"]
    assert a[a.index("--tools") + 1] == "" and "--add-dir" not in a and "--json-schema" in a


def test_error_result_raises(fake_cc):
    from codeviz.explain import Explain
    provider, _ = fake_cc(None, error=True)
    with pytest.raises(ProviderError, match="boom"):
        provider.structured("s", "u", Explain, emit=lambda _: None)
