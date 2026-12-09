"""LLM provider layer. Tasks depend only on the `Provider` interface.

    make_provider(ProviderConfig) -> Provider
    Provider.structured(system, user, schema, emit) -> pydantic object
    Provider.chat(system, history, tools, run_tool, emit, workdir=) -> str

Kinds: anthropic | openai_compat | claude_code (Claude subscription via the Claude Code CLI)
       | codex_cli | antigravity_cli | grok_cli (local agent CLIs, see agent_cli.py)
       | plugin (user-installed provider plugins, see plugins.py)
    Provider.list_models() -> list[str]
"""

from .providers import (PRESETS, Provider, ProviderConfig, ProviderError, inline_schema,
                        make_provider)

__all__ = ["PRESETS", "Provider", "ProviderConfig", "ProviderError", "inline_schema", "make_provider"]
