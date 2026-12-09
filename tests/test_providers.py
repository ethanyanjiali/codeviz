"""Provider loop logic, driven by scripted stand-ins for the vendor SDK clients."""

import json
from types import SimpleNamespace as NS

from codeviz.explain import Explain
from codeviz.llm import ProviderConfig, make_provider
from codeviz.sources import clone_name, is_git_url

EXPLAIN = {"what": ["a"], "interfaces": [], "key_terms": []}
TOOLS = [{"name": "find_symbol", "description": "d",
          "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}}]


class Script:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    def __call__(self, **kw):
        self.requests.append(json.loads(json.dumps(kw, default=lambda o: o.__dict__)))
        return self.responses.pop(0)


def test_openai_compat_chat_runs_tools_then_answers():
    p = make_provider(ProviderConfig(kind="openai_compat", model="m", base_url="http://x/v1", api_key="k"))
    tc = lambda i, name, args: NS(id=i, type="function", function=NS(name=name, arguments=json.dumps(args)))
    msg = lambda calls=None, content="": NS(choices=[NS(message=NS(content=content, tool_calls=calls))], usage=None)
    script = Script([msg([tc("1", "find_symbol", {"name": "Engine"})]), msg(content="It caches.")])
    p.client = NS(chat=NS(completions=NS(create=script)))
    seen = []
    history = [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"},
               {"role": "user", "content": "q2"}]
    out = p.chat("sys", history, TOOLS, lambda n, a: seen.append((n, a)) or "found", emit=lambda _: None)
    assert out == "It caches." and seen == [("find_symbol", {"name": "Engine"})]
    last = script.requests[-1]["messages"]
    assert [m["role"] for m in last] == ["system", "user", "assistant", "user", "assistant", "tool"]
    assert last[5] == {"role": "tool", "tool_call_id": "1", "content": "found"}


def test_openai_compat_structured_falls_back_to_text_json():
    p = make_provider(ProviderConfig(kind="openai_compat", model="m", base_url="http://x/v1"))
    text = "Here you go:\n```json\n" + json.dumps(EXPLAIN) + "\n```"
    script = Script([NS(choices=[NS(message=NS(content=text, tool_calls=None))], usage=None)])
    p.client = NS(chat=NS(completions=NS(create=script)))
    assert p.structured("s", "u", Explain, emit=lambda _: None).what == ["a"]
    assert script.requests[0]["response_format"]["type"] == "json_schema"


def test_anthropic_chat_keeps_content_and_batches_results():
    p = make_provider(ProviderConfig(kind="anthropic", model="claude-opus-5-5", api_key="k", effort="high"))
    resp = lambda blocks, stop="tool_use": NS(content=blocks, stop_reason=stop, stop_details=None, model="claude-opus-5-5")
    tu = lambda i, name, args: NS(type="tool_use", id=i, name=name, input=args)
    thinking = NS(type="thinking", thinking="", signature="sig")
    script = Script([resp([thinking, tu("a", "find_symbol", {"name": "X"}), tu("b", "find_symbol", {"name": "Y"})]),
                     resp([NS(type="text", text="Answer.")], stop="end_turn")])
    p.client = NS(beta=NS(messages=NS(create=script)))
    out = p.chat("sys", [{"role": "user", "content": "q"}], TOOLS, lambda n, a: f"hit {a['name']}",
                 emit=lambda _: None)
    assert out == "Answer." and p.last_model == "claude-opus-5-5"
    req = script.requests[1]
    assert req["fallbacks"] == "default" and req["output_config"] == {"effort": "high"}
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    msgs = req["messages"]
    assert msgs[1]["content"][0]["type"] == "thinking"               # assistant content passed back intact
    results = msgs[2]["content"]                                       # both results in ONE user message
    assert [r["tool_use_id"] for r in results] == ["a", "b"] and results[1]["content"] == "hit Y"


def test_git_url_detection():
    assert is_git_url("https://github.com/sgl-project/sglang.git")
    assert is_git_url("git@github.com:vllm-project/vllm.git")
    assert not is_git_url("~/code/project") and not is_git_url("--upload-pack=evil")
    assert clone_name("git@github.com:vllm-project/vllm.git") == "vllm"
