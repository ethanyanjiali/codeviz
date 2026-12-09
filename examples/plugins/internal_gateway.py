"""Example Codeviz Python plugin (see docs/PLUGINS.md).

An internal, OpenAI-compatible LLM gateway: reuses Codeviz's OpenAI-compatible provider with a
fixed base URL and a token from the environment. Copy into the plugins folder and edit.
For anything else, subclass codeviz.llm.Provider and implement structured() and chat().
"""

import os

from codeviz.llm import ProviderConfig
from codeviz.llm.providers import OpenAICompatProvider

PLUGIN = {
    "id": "internal-gateway",
    "label": "Internal LLM gateway (example)",
    "models": ["internal-large", "internal-small"],
    "note": "Example Python plugin: OpenAI-compatible gateway at $INTERNAL_LLM_URL, token $INTERNAL_LLM_TOKEN.",
    # Chat agent capabilities it supports (D-026): shell works through Codeviz's run_command tool.
    "capabilities": ["shell"],
}


def create(config: ProviderConfig) -> OpenAICompatProvider:
    cfg = ProviderConfig(kind="openai_compat", model=config.model,
                         base_url=os.environ.get("INTERNAL_LLM_URL", "https://llm.internal.example/v1"),
                         api_key=os.environ.get("INTERNAL_LLM_TOKEN"), effort=config.effort)
    return OpenAICompatProvider(cfg)
