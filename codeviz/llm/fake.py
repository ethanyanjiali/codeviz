"""Deterministic in-process Provider for tests and offline UI development.

`FakeProvider(responses, tool_script, reply)` returns canned objects per schema name from
structured(). chat() first replays `tool_script` calls through the real run_tool callback
(so repo tools are exercised), then returns `reply`.
"""

from __future__ import annotations

from pydantic import BaseModel

from .providers import Provider, ProviderConfig


class FakeProvider(Provider):
    def __init__(self, responses: dict[str, dict] | None = None,
                 tool_script: list[tuple[str, dict]] | None = None, reply: str = "fake reply"):
        super().__init__(ProviderConfig(kind="fake", model="fake-model"))
        self.responses = responses or {}
        self.tool_script = tool_script or []
        self.reply = reply
        self.calls: list[dict] = []          # recorded for assertions
        self.tool_outputs: list[str] = []

    def list_models(self) -> list[str]:
        return ["fake-model"]

    def structured(self, system, user, schema: type[BaseModel], emit):
        self.calls.append({"op": "structured", "schema": schema.__name__, "system": system, "user": user})
        emit("fake: structured")
        self.last_model = "fake-model"
        return schema.model_validate(self.responses[schema.__name__])

    def chat(self, system, history, tools, run_tool, emit, workdir=None, max_turns=30, capabilities=None, extra_dirs=None):
        self.calls.append({"op": "chat", "system": system, "history": list(history),
                           "tools": [t["name"] for t in tools], "workdir": workdir,
                           "tools_params": {t["name"]: list(t["parameters"]["properties"]) for t in tools},
                           "capabilities": capabilities, "extra_dirs": extra_dirs,
                           "specs": {t["name"]: t["parameters"] for t in tools}})
        for name, args in self.tool_script:
            emit(f"fake: {name}")
            self.tool_outputs.append(run_tool(name, args))
        return self.reply
