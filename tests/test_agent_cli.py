"""Local coding-agent CLI providers (D-021): Codex, Antigravity, Grok Build.

Event streams below are trimmed copies of real headless output (Dec 2026 CLI versions), so the
parsers are tested against the actual formats. The shared structured/repair path is tested
with a stub subclass; one test runs a fake executable end to end."""

import json
import os
import stat

import pytest
from pydantic import BaseModel

from codeviz.llm.agent_cli import (AgentCLIProvider, AntigravityProvider, CLIResult, CodexProvider,
                                   GrokProvider, transcript)
from codeviz.llm.providers import PRESETS, ProviderConfig, ProviderError, make_provider


class Answer(BaseModel):
    answer: str


def cfg(kind, **kw):
    return ProviderConfig(kind=kind, model=kw.pop("model", "default"), extra={"binary": "/bin/echo"}, **kw)


def lines(*events):
    return [json.dumps(e) + "\n" for e in events] + ["not json\n"]


def test_factory_and_presets():
    for kind, cls in [("codex_cli", CodexProvider), ("antigravity_cli", AntigravityProvider),
                      ("grok_cli", GrokProvider)]:
        assert isinstance(make_provider(cfg(kind)), cls)
        assert any(p["kind"] == kind and p.get("cli") for p in PRESETS)


def test_missing_binary_is_a_clear_error():
    p = CodexProvider(ProviderConfig(kind="codex_cli", model="default", extra={"binary": None}))
    p.binary = None
    with pytest.raises(ProviderError, match="codex"):
        p.list_models()


def test_codex_parse_and_command(tmp_path):
    p, log = CodexProvider(cfg("codex_cli", effort="high")), []
    res = p.parse(lines(
        {"type": "thread.started", "thread_id": "x"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "I'll read m.py."}},
        {"type": "item.started", "item": {"type": "command_execution", "command": "/bin/zsh -lc 'cat /r/m.py'"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": '{"answer":"adds"}'}},
        {"type": "turn.completed", "usage": {}}), "/r", log.append)
    assert res.text == '{"answer":"adds"}' and "[1] shell(/bin/zsh -lc 'cat m.py')" in log

    inv = p.command("task", "sys", {"type": "object", "properties": {"a": {"type": "string"}}}, None, str(tmp_path))
    assert inv.argv[-1] == "-" and "read-only" in inv.argv and "model_reasoning_effort=high" in inv.argv
    assert "-m" not in inv.argv                      # "default" model → let Codex choose
    schema = json.loads(inv.files["schema.json"])
    assert schema["required"] == ["a"] and schema["additionalProperties"] is False
    assert inv.stdin.startswith("<instructions>\nsys") and inv.stdin.endswith("task")


def test_codex_turn_failed_is_an_error():
    res = CodexProvider(cfg("codex_cli")).parse(lines(
        {"type": "turn.failed", "error": {"message": "usage limit reached"}}), None, lambda m: None)
    assert res.error == "usage limit reached"


def test_antigravity_parse_and_command(tmp_path):
    p, log = AntigravityProvider(cfg("antigravity_cli", model="gemini-4-neon-high")), []
    res = p.parse(lines(
        {"event": "init", "init": {"cwd": "/tmp"}},
        {"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "read_file",
                                                 "tool_info": {"parameters": {"Path": "/r/m.py"}}}},
        {"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE", "tool_name": "read_file"}},
        {"event": "result", "result": {"status": "SUCCESS", "response": '{"answer":"adds"}\n',
                                       "structured_output": {"answer": "adds"}}}), "/r", log.append)
    assert res.structured == {"answer": "adds"} and log.count("[1] read_file({\"Path\": \"m.py\"})") == 1

    inv = p.command("task", "sys", None, "/r", str(tmp_path))
    assert inv.argv[1].startswith("-p=<instructions>")   # prompt must be attached to -p
    assert ["--mode", "plan"] == inv.argv[inv.argv.index("--mode"):inv.argv.index("--mode") + 2]
    assert "--add-dir" in inv.argv and "gemini-4-neon-high" in inv.argv


def test_antigravity_failure_status():
    res = AntigravityProvider(cfg("antigravity_cli")).parse(lines(
        {"event": "result", "result": {"status": "ERROR", "error": "quota"}}), None, lambda m: None)
    assert "quota" in res.error


def test_grok_parse_uses_last_assistant_message(tmp_path):
    p, log = GrokProvider(cfg("grok_cli")), []
    res = p.parse(lines(
        {"type": "system", "subtype": "init", "model": "grok-4.7", "apiKeySource": "login"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "I'll read the file."}]}},
        {"type": "tool_call", "subtype": "started", "tool_call": {"readToolCall": {"args": {"path": "/r/m.py"}}}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": '{"answer": "adds"}'}]}},
        {"type": "result", "is_error": False, "result": "I'll read the file.{\"answer\": \"adds\"}"}),
        "/r", log.append)
    assert res.text == '{"answer": "adds"}' and res.model == "grok-4.7"
    assert '[1] read({"path": "m.py"})' in log

    inv = p.command("task", "sys", None, "/r", str(tmp_path))
    assert inv.files == {"prompt.md": "task"} and "read_file,grep,glob" in inv.argv
    assert inv.argv[inv.argv.index("--rules") + 1] == "sys"


class Scripted(AgentCLIProvider):
    """Stub CLI: returns canned replies, records prompts."""
    NAME, BINARY = "Stub", "stub"

    def __init__(self, replies, native=False):
        super().__init__(ProviderConfig(kind="stub", model="default", extra={"binary": "/bin/stub"}))
        self.replies, self.prompts, self.native_schema = list(replies), [], native

    def _exec(self, prompt, system, schema, workdir, emit, c=None):
        self.prompts.append((prompt, schema, workdir))
        return self.replies.pop(0)


def test_prompt_schema_path_repairs_once():
    p = Scripted([CLIResult(text="Sure! {\"wrong\": 1}"), CLIResult(text='```json\n{"answer": "ok"}\n```')])
    assert p.structured("sys", "task", Answer, lambda m: None).answer == "ok"
    assert '"answer"' in p.prompts[0][0] and p.prompts[0][1] is None   # schema embedded in prompt
    assert "Your previous reply" in p.prompts[1][0]


def test_prompt_schema_path_gives_up_after_repair():
    p = Scripted([CLIResult(text="no json"), CLIResult(text="still none")])
    with pytest.raises(ProviderError, match="valid JSON"):
        p.structured("sys", "task", Answer, lambda m: None)


def test_native_schema_path_and_text_fallback():
    p = Scripted([CLIResult(structured={"answer": "a"}), CLIResult(text='{"answer": "b"}')], native=True)
    assert p.structured("s", "u", Answer, lambda m: None).answer == "a"
    assert p.prompts[0][1]["properties"]["answer"]["type"] == "string"
    assert p.structured("s", "u", Answer, lambda m: None).answer == "b"


def test_chat_requires_workdir_and_sends_transcript():
    p = Scripted([CLIResult(text=" reply ")])
    with pytest.raises(ProviderError):
        p.chat("sys", [{"role": "user", "content": "q"}], [], None, lambda m: None)
    hist = [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "q2"}]
    assert p.chat("sys", hist, [], None, lambda m: None, workdir="/r") == "reply"
    assert p.prompts[0][0] == transcript(hist) and "<conversation_so_far>" in p.prompts[0][0]


def test_end_to_end_with_fake_executable(tmp_path):
    """Real subprocess path: temp cwd, files written, stdin delivered, stdout parsed."""
    fake = tmp_path / "fake-codex"
    fake.write_text("#!/bin/sh\ncat > stdin.txt\nls > /dev/null\n"
                    "printf '%s\\n' '{\"type\":\"item.completed\",\"item\":{\"type\":\"agent_message\","
                    "\"text\":\"{\\\"answer\\\":\\\"hi\\\"}\"}}'\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    p = CodexProvider(ProviderConfig(kind="codex_cli", model="gpt-x", extra={"binary": str(fake)}))
    log = []
    assert p.structured("sys", "task", Answer, log.append).answer == "hi"
    assert p.last_model == "gpt-x"


def test_end_to_end_reports_stderr_when_no_reply(tmp_path):
    fake = tmp_path / "fake-grok"
    fake.write_text("#!/bin/sh\necho 'Error: not logged in' >&2\nexit 1\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    p = GrokProvider(ProviderConfig(kind="grok_cli", model="default", extra={"binary": str(fake)}))
    with pytest.raises(ProviderError, match="not logged in"):
        p.chat("s", [{"role": "user", "content": "q"}], [], None, lambda m: None, workdir=os.getcwd())
