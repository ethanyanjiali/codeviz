"""Shared fixtures: a tiny multi-language repo and canned LLM outputs."""

import os
import textwrap
from pathlib import Path

import pytest

os.environ.setdefault("CODEVIZ_NO_DEFAULT_APP", "1")  # don't build the default app on import

FILES = {
    "README.md": "# Mini\nA tiny server used to test codeviz.\n",
    "docs/design.md": "# Design\n",
    "src/mini/__init__.py": '"""Mini package."""\n',
    "src/mini/server.py": '''
        """HTTP entry point."""
        from fastapi import FastAPI
        from .engine import Engine
        app = FastAPI()

        @app.post("/generate")
        def generate(prompt: str) -> str:
            return Engine().run(prompt)

        def main():
            pass

        if __name__ == "__main__":
            main()
        ''',
    "src/mini/engine.py": '''
        """Core engine."""
        from abc import ABC
        from mini.cache import Cache

        class Backend(ABC):
            """Plug-in backend."""

        class Engine:
            """Runs requests."""
            def __init__(self):
                self.cache = Cache()

            async def run(self, prompt: str) -> str:
                return prompt
        ''',
    "src/mini/cache.py": "class Cache:\n    def get(self, k):\n        return None\n",
    "src/mini/tests/test_engine.py": "def test_x():\n    pass\n",
    "router/go.mod": "module example.com/router\n\ngo 1.22\n",
    "router/main.go": '''
        package main

        import (
            "fmt"
            "example.com/router/proxy"
        )

        func main() { fmt.Println(proxy.New()) }
        ''',
    "router/proxy/proxy.go": '''
        package proxy

        type Proxy struct{}

        func New() *Proxy { return &Proxy{} }

        func (p *Proxy) Forward(req string) string { return req }
        ''',
    "ui/src/index.ts": "import { api } from './api';\nimport React from 'react';\nexport function start() { api(); }\n",
    "ui/src/api.ts": "export const api = async () => 1;\nexport class Client {}\n",
    "kern/src/lib.rs": "mod ops;\nuse crate::ops::Kernel;\npub struct Runtime;\nimpl Runtime {\n    pub fn launch(&self) {}\n}\n",
    "kern/src/ops.rs": "pub trait Kernel {}\npub fn fused() {}\n",
}


@pytest.fixture
def mini_repo(tmp_path: Path) -> Path:
    root = tmp_path / "mini"
    for rel, text in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip("\n"))
    return root


def _part(pid, name, packages, can_dive=True):
    return {"id": pid, "name": name, "tagline": f"{name} tagline", "kind": "subsystem",
            "packages": packages, "can_dive": can_dive,
            "explain": {"what": [f"{name} does things"],
                        "interfaces": [{"name": "POST /generate", "kind": "HTTP API", "description": "d"}],
                        "key_terms": ["term"]}}


@pytest.fixture
def canned() -> dict:
    """Canned LLM outputs: the top level of the mini repo."""
    return {
        "Level": {
            "title": "Mini",
            "parts": [_part("api", "API server", ["mini.server"], can_dive=True),
                      _part("engine", "Engine", ["mini.engine", "mini.cache"]),
                      _part("router", "Router", ["router"]),
                      _part("ghost", "Ghost", ["nope.missing"])],
            "links": [{"source": "api", "target": "engine", "label": "prompts", "mechanism": "function call"},
                      {"source": "api", "target": "nowhere", "label": "x", "mechanism": "other"},
                      {"source": "engine", "target": "router", "label": "results", "mechanism": "HTTP"}],
            "external_links": [],
        }
    }


@pytest.fixture(autouse=True)
def _no_real_gateway(tmp_path, monkeypatch):
    """Never reach the desktop app's real agent gateway from tests (D-043)."""
    monkeypatch.setenv("CODEVIZ_DISCOVERY", str(tmp_path / "no-discovery.json"))
