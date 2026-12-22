"""LLM provider abstraction.

Every provider implements two operations used by the explain tasks:

- structured(system, user, schema, emit)                  -> validated pydantic object
- chat(system, history, tools, run_tool, emit, workdir)   -> assistant reply (markdown);
      the model may call the read-only repo tools as often as it needs first.

Providers:
- "anthropic"      Claude via the official Anthropic SDK.
- "openai_compat"  Any OpenAI-compatible Chat Completions endpoint via the OpenAI SDK
                   (OpenAI, Gemini's OpenAI endpoint, OpenRouter, Ollama, vLLM, SGLang ...).
- "claude_code"    Claude Code CLI headless (claude_code.py): uses a Claude subscription.
- "codex_cli" | "antigravity_cli" | "grok_cli"
                   Other local coding-agent CLIs run headless (agent_cli.py, D-021): bill the
                   account each CLI is signed in with.
- "plugin"         A user-installed provider plugin (plugins.py, docs/PLUGINS.md); created by the
                   server's provider factory, which knows the plugin folders.
"""

from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field
from typing import Callable

from pydantic import BaseModel, ValidationError

Emit = Callable[[str], None]
RunTool = Callable[[str, dict], str]


# ---------------------------------------------------------------- configuration

@dataclass
class ProviderConfig:
    kind: str                       # "anthropic" | "openai_compat" | "claude_code" | "codex_cli" |
                                    # "antigravity_cli" | "grok_cli" | "plugin"
    model: str
    base_url: str | None = None
    api_key: str | None = None      # held in memory only; never written to disk
    api_key_env: str | None = None
    effort: str | None = None       # anthropic: low..max; openai_compat: passed as reasoning_effort
    plugin: str | None = None       # kind == "plugin": id of the provider plugin (D-016)
    extra: dict = field(default_factory=dict)

    def key(self) -> str | None:
        if self.api_key:
            return self.api_key
        if self.api_key_env:
            return os.environ.get(self.api_key_env)
        return None

    def cache_tag(self) -> str:
        return re.sub(r"[^A-Za-z0-9._-]+", "_", f"{self.kind}-{self.model}")


PRESETS = [                 # order matters: the first one that runs is the default (D-055)
    {"id": "codex_cli", "capabilities": ["web", "mcp", "shell"], "mcp_allowlist": True, "label": "ChatGPT plan (via Codex CLI)", "kind": "codex_cli", "cli": True, "short": "Codex",
     "base_url": None, "api_key_env": None, "model": "default", "effort": "", "key_optional": True,
     "note": "Runs `codex exec` (read-only sandbox, unless Shell is on for chat). Billed to whatever Codex is "
             "logged in with (`codex login`); counts toward your ChatGPT plan's limits."},
    {"id": "claude_code", "capabilities": ["web", "mcp", "shell"], "mcp_allowlist": True, "label": "Claude subscription (via Claude Code CLI)", "kind": "claude_code", "cli": True, "short": "Claude · subscription",
     "base_url": None, "api_key_env": None, "model": "default", "effort": "", "key_optional": True,
     "note": "Runs `claude -p` (diagrams read-only; chat uses the Chat agent tools below). Billed to whatever "
             "Claude Code is logged in with (/login with your Claude Pro/Max account); counts toward your plan's limits."},
    {"id": "antigravity_cli", "capabilities": ["web", "mcp", "shell"], "label": "Google account (via Antigravity CLI)", "kind": "antigravity_cli", "cli": True,
     "short": "Antigravity", "base_url": None, "api_key_env": None, "model": "default", "effort": "",
     "key_optional": True,
     "note": "Runs `agy -p` in plan mode (tools needing permission are denied unless Shell is on for chat). "
             "Web and MCP follow Antigravity's own settings. Billed to the account it is signed in with."},
    {"id": "grok_cli", "capabilities": ["web", "mcp", "shell"], "label": "Grok (via Grok Build CLI)", "kind": "grok_cli", "cli": True, "short": "Grok",
     "base_url": None, "api_key_env": None, "model": "default", "effort": "", "key_optional": True,
     "note": "Runs Grok headless (read_file, grep, glob; plus web/bash when enabled for chat). Billed to the "
             "account `grok whoami` shows."},
    {"id": "anthropic", "capabilities": ["web", "shell"], "label": "Anthropic (Claude)", "kind": "anthropic",
     "base_url": None, "api_key_env": "ANTHROPIC_API_KEY", "model": "claude-opus-5-5",
     "effort": "high", "key_optional": True,
     "note": "Claude API (Console billing). Uses ANTHROPIC_API_KEY or an `ant auth login` profile."},
    {"id": "openai", "capabilities": ["shell"], "label": "OpenAI", "kind": "openai_compat",
     "base_url": None, "api_key_env": "OPENAI_API_KEY", "model": ""},
    {"id": "gemini", "capabilities": ["shell"], "label": "Google Gemini (OpenAI-compatible endpoint)", "kind": "openai_compat",
     "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
     "api_key_env": "GEMINI_API_KEY", "model": ""},
    {"id": "openrouter", "capabilities": ["shell"], "label": "OpenRouter", "kind": "openai_compat",
     "base_url": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY", "model": ""},
    {"id": "ollama", "capabilities": ["shell"], "label": "Ollama (local)", "kind": "openai_compat",
     "base_url": "http://localhost:11434/v1", "api_key_env": None, "model": "", "key_optional": True},
    {"id": "local", "capabilities": ["shell"], "label": "Self-hosted OpenAI-compatible (vLLM / SGLang / LM Studio)",
     "kind": "openai_compat", "base_url": "http://localhost:8000/v1", "api_key_env": None,
     "model": "", "key_optional": True},
]


def make_provider(cfg: ProviderConfig) -> "Provider":
    if cfg.kind == "anthropic":
        return AnthropicProvider(cfg)
    if cfg.kind == "openai_compat":
        return OpenAICompatProvider(cfg)
    if cfg.kind == "claude_code":
        from .claude_code import ClaudeCodeProvider
        return ClaudeCodeProvider(cfg)
    from .agent_cli import CLI_PROVIDERS
    if cfg.kind in CLI_PROVIDERS:
        return CLI_PROVIDERS[cfg.kind](cfg)
    raise ValueError(f"Unknown provider kind: {cfg.kind}")


# ---------------------------------------------------------------- chat agent capabilities (D-026)

CAPABILITIES = ("web", "mcp", "shell")


def caps(c: dict | None) -> dict:
    """Normalise a capabilities request: {"web", "mcp", "shell"} -> bools (missing = off)."""
    return {k: bool((c or {}).get(k)) for k in CAPABILITIES}


def mcp_allowlist(c: dict | None) -> list[str] | None:
    """Which MCP servers the chat agent may use (D-032): None = all of the CLI's servers (the
    behaviour before D-032), a list = only these. Server names as the CLI lists them."""
    v = (c or {}).get("mcp_servers")
    if v is None:
        return None
    return [str(x).strip() for x in v if str(x).strip()][:50]


def claude_mcp_rule(server: str) -> str:
    """Claude Code permission rule matching every tool of one MCP server (`mcp__<server>`); the CLI
    replaces characters outside [A-Za-z0-9_-] in server names with "_"."""
    return "mcp__" + re.sub(r"[^A-Za-z0-9_-]", "_", server)


# ---------------------------------------------------------------- schema helpers

def inline_schema(model: type[BaseModel]) -> dict:
    """JSON schema with $defs inlined (many OpenAI-compatible servers reject $ref)."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def walk(node, is_props=False):
        # Drop pydantic's "title" *annotations*, but never a property that is named "title".
        if isinstance(node, dict):
            if "$ref" in node and not is_props:
                return walk(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            return {k: walk(v, k == "properties" and not is_props) for k, v in node.items()
                    if is_props or not (k == "title" and isinstance(v, str))}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    def require_all(node):
        # Strict structured outputs want every property required; fields that only have defaults
        # for loading old records (D-027) are still always produced by the model.
        if isinstance(node, dict):
            if isinstance(node.get("properties"), dict):
                node["required"] = list(node["properties"])
                for v in node["properties"].values():
                    require_all(v)
            for k, v in node.items():
                if k != "properties":
                    require_all(v)
        elif isinstance(node, list):
            for x in node:
                require_all(x)
        return node

    out = walk(schema)
    for prop in _walk_props(out):
        prop.pop("default", None)
    return require_all(out)


def _walk_props(node):
    """Every property schema in `node` (to strip pydantic's defaults, which strict modes reject)."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "properties" and isinstance(v, dict):
                yield from v.values()
            yield from _walk_props(v)
    elif isinstance(node, list):
        for x in node:
            yield from _walk_props(x)


def _extract_json(text: str) -> dict:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("No JSON object in model output")
    return json.loads(text[start:end + 1])


def _brief(args: dict) -> str:
    s = ", ".join(f"{k}={v!r}" for k, v in args.items())
    return s if len(s) < 120 else s[:117] + "..."


class ProviderError(RuntimeError):
    pass


# ---------------------------------------------------------------- base

class Provider:
    # How chat can use extra tools for code on another machine (D-043): "tools" = it runs the tool
    # specs passed to chat() (API providers); "mcp" = a CLI agent; chat() takes `remote_mcp`
    # (a stdio MCP server spec) and loads it; None = neither.
    remote_code: str | None = "tools"

    def __init__(self, cfg: ProviderConfig):
        self.cfg = cfg
        self.last_model: str | None = None   # model id the last response came from (shown in the UI)

    def list_mcp_servers(self) -> list[dict] | None:
        """MCP servers the chat agent would load ([{"name", "status"}]), or None when this provider
        can't list them (D-032)."""
        return None

    def list_models(self) -> list[str]:
        raise NotImplementedError

    def structured(self, system: str, user: str, schema: type[BaseModel], emit: Emit) -> BaseModel:
        raise NotImplementedError

    def chat(self, system: str, history: list[dict], tools: list[dict], run_tool: RunTool,
             emit: Emit, workdir: str | None = None, max_turns: int = 30,
             capabilities: dict | None = None, extra_dirs: list[str] | None = None) -> str:
        """history: [{"role": "user"|"assistant", "content": str}], ending with a user message.
        tools: [{"name","description","parameters"}] tools executed via run_tool (the repo tools,
            plus run_command when shell is enabled).
        workdir: repository root, for providers that bring their own file tools (agent CLIs).
        capabilities: {"web", "mcp", "shell"} the user enabled for this chat (D-026); providers
            use what they support and ignore the rest. Diagram generation never passes any.
        extra_dirs: other codebases' roots in a comparison chat (D-034), for providers with their
            own file tools; API providers read them through `tools` (repo-tagged) instead."""
        raise NotImplementedError


# ---------------------------------------------------------------- Anthropic

class AnthropicProvider(Provider):
    FALLBACK_BETA = "server-side-fallback-2026-07-01"

    def __init__(self, cfg: ProviderConfig):
        super().__init__(cfg)
        import anthropic
        self._anthropic = anthropic
        kwargs = {}
        if cfg.key():
            kwargs["api_key"] = cfg.key()
        if cfg.base_url:
            kwargs["base_url"] = cfg.base_url
        self.client = anthropic.Anthropic(**kwargs)
        # Server-side refusal fallbacks exist on the first-party API only.
        self.use_fallbacks = not cfg.base_url

    def _common(self) -> dict:
        kw: dict = {"model": self.cfg.model, "max_tokens": 16000}
        if self.cfg.effort:
            kw["output_config"] = {"effort": self.cfg.effort}
        if self.use_fallbacks:
            kw["betas"] = [self.FALLBACK_BETA]
            kw["fallbacks"] = "default"
        return kw

    def _check(self, resp) -> None:
        if resp.stop_reason == "refusal":
            cat = getattr(resp.stop_details, "category", None) if resp.stop_details else None
            raise ProviderError(f"Model declined the request (category: {cat}).")
        if resp.stop_reason == "max_tokens":
            raise ProviderError("Response hit max_tokens before finishing.")

    def _call(self, fn, **kw):
        a = self._anthropic
        try:
            return fn(**kw)
        except a.AuthenticationError as e:
            raise ProviderError("Anthropic authentication failed: run `ant auth login` "
                                "or set ANTHROPIC_API_KEY.") from e
        except a.NotFoundError as e:
            raise ProviderError(f"Model or endpoint not found: {e.message}") from e
        except a.RateLimitError as e:
            raise ProviderError("Rate limited by Anthropic after retries; try again later.") from e
        except a.APIStatusError as e:
            raise ProviderError(f"Anthropic API error {e.status_code}: {e.message}") from e
        except a.APIConnectionError as e:
            raise ProviderError(f"Could not reach the Anthropic API: {e}") from e

    def list_models(self) -> list[str]:
        return [m.id for m in self._call(self.client.models.list)]

    def structured(self, system, user, schema, emit):
        resp = self._call(self.client.beta.messages.parse, **self._common(), system=system,
                          messages=[{"role": "user", "content": user}], output_format=schema)
        self._check(resp)
        self.last_model = resp.model
        emit(f"{self.cfg.model}: in {resp.usage.input_tokens:,} / out {resp.usage.output_tokens:,} tokens")
        return resp.parsed_output

    WEB_TOOLS = [{"type": "web_search_20260318", "name": "web_search"},
                 {"type": "web_fetch_20260318", "name": "web_fetch"}]
    MAX_PAUSES = 8

    def chat(self, system, history, tools, run_tool, emit, workdir=None, max_turns=30, capabilities=None, extra_dirs=None):
        api_tools = [{"name": t["name"], "description": t["description"],
                      "input_schema": t["parameters"]} for t in tools]
        if caps(capabilities)["web"]:
            api_tools += self.WEB_TOOLS              # server tools: run on Anthropic's side
        sys_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        messages: list[dict] = [{"role": m["role"], "content": m["content"]} for m in history]
        container, pauses = None, 0
        for turn in range(1, max_turns + 1):
            extra = {"container": container} if container else {}
            resp = self._call(self.client.beta.messages.create, **self._common(),
                              system=sys_blocks, tools=api_tools, messages=messages, **extra)
            self.last_model = resp.model
            container = getattr(getattr(resp, "container", None), "id", None) or container
            messages.append({"role": "assistant", "content": resp.content})  # keep thinking blocks
            for b in resp.content:
                if b.type == "server_tool_use":
                    emit(f"[{turn}] {b.name}({_brief(b.input if isinstance(b.input, dict) else {})})")
            if resp.stop_reason == "pause_turn":     # server tool loop paused: resume, no new user turn
                pauses += 1
                if pauses > self.MAX_PAUSES:
                    raise ProviderError("Web research did not finish (too many pauses).")
                continue
            self._check(resp)
            calls = [b for b in resp.content if b.type == "tool_use"]
            if not calls:
                return "".join(b.text for b in resp.content if b.type == "text").strip()
            results = []
            for c in calls:
                args = c.input if isinstance(c.input, dict) else {}
                emit(f"[{turn}] {c.name}({_brief(args)})")
                try:
                    results.append({"type": "tool_result", "tool_use_id": c.id,
                                    "content": run_tool(c.name, args)})
                except Exception as e:
                    results.append({"type": "tool_result", "tool_use_id": c.id, "is_error": True,
                                    "content": f"{type(e).__name__}: {e}"})
            messages.append({"role": "user", "content": results})  # all results in one message
        raise ProviderError(f"No answer after {max_turns} tool turns.")


# ---------------------------------------------------------------- OpenAI-compatible

class OpenAICompatProvider(Provider):
    def __init__(self, cfg: ProviderConfig):
        super().__init__(cfg)
        import openai
        self._openai = openai
        self.client = openai.OpenAI(api_key=cfg.key() or "not-needed", base_url=cfg.base_url or None)

    def _common(self) -> dict:
        kw: dict = {"model": self.cfg.model}
        if self.cfg.effort:
            kw["reasoning_effort"] = self.cfg.effort
        return kw

    def _call(self, **kw):
        o = self._openai
        try:
            return self.client.chat.completions.create(**kw)
        except o.AuthenticationError as e:
            raise ProviderError(f"Authentication failed for {self.cfg.base_url or 'OpenAI'}: "
                                f"check the API key.") from e
        except o.NotFoundError as e:
            raise ProviderError(f"Model or endpoint not found: {e}") from e
        except o.RateLimitError as e:
            raise ProviderError("Rate limited; try again later.") from e
        except o.APIConnectionError as e:
            raise ProviderError(f"Could not reach {self.cfg.base_url or 'OpenAI'}: {e}") from e

    def list_models(self) -> list[str]:
        try:
            return sorted(m.id for m in self.client.models.list())
        except self._openai.APIError as e:
            raise ProviderError(f"Could not list models: {e}") from e

    def structured(self, system, user, schema, emit):
        js = inline_schema(schema)
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        attempts = [
            {"response_format": {"type": "json_schema",
                                 "json_schema": {"name": schema.__name__, "schema": js, "strict": True}}},
            {"response_format": {"type": "json_object"}},
            {},
        ]
        schema_hint = ("\n\nRespond with a single JSON object matching this JSON schema, and nothing else:\n"
                       + json.dumps(js))
        last_err = None
        for i, extra in enumerate(attempts):
            m = msgs if i == 0 else [msgs[0], {"role": "user", "content": user + schema_hint}]
            try:
                resp = self._call(**self._common(), messages=m, **extra)
            except self._openai.BadRequestError as e:
                last_err = e  # server does not support this response_format; degrade
                continue
            text = resp.choices[0].message.content or ""
            for repair in range(2):
                try:
                    obj = schema.model_validate(_extract_json(text))
                    if resp.usage:
                        emit(f"{self.cfg.model}: in {resp.usage.prompt_tokens:,} / "
                             f"out {resp.usage.completion_tokens:,} tokens")
                    return obj
                except (ValueError, ValidationError) as e:
                    if repair:
                        last_err = e
                        break
                    emit("Output did not match the schema; asking the model to repair it…")
                    resp = self._call(**self._common(), messages=m + [
                        {"role": "assistant", "content": text},
                        {"role": "user", "content": f"That JSON was invalid: {e}\nReturn the corrected "
                                                    f"JSON object only." + schema_hint}])
                    text = resp.choices[0].message.content or ""
        raise ProviderError(f"Could not get valid structured output: {last_err}")

    def chat(self, system, history, tools, run_tool, emit, workdir=None, max_turns=30, capabilities=None, extra_dirs=None):
        api_tools = [{"type": "function", "function": {
            "name": t["name"], "description": t["description"], "parameters": t["parameters"]}}
            for t in tools]
        messages: list[dict] = [{"role": "system", "content": system},
                                *({"role": m["role"], "content": m["content"]} for m in history)]
        for turn in range(1, max_turns + 1):
            resp = self._call(**self._common(), messages=messages, tools=api_tools)
            self.last_model = getattr(resp, "model", None) or self.cfg.model
            msg = resp.choices[0].message
            calls = msg.tool_calls or []
            if not calls:
                return (msg.content or "").strip()
            messages.append({"role": "assistant", "content": msg.content or "",
                             "tool_calls": [{"id": c.id, "type": "function",
                                             "function": {"name": c.function.name,
                                                          "arguments": c.function.arguments}}
                                            for c in calls]})
            for c in calls:
                try:
                    args = json.loads(c.function.arguments or "{}")
                    emit(f"[{turn}] {c.function.name}({_brief(args)})")
                    out = run_tool(c.function.name, args)
                except Exception as e:
                    out = f"Error: {type(e).__name__}: {e}"
                messages.append({"role": "tool", "tool_call_id": c.id, "content": out})
        raise ProviderError(f"No answer after {max_turns} tool turns.")
