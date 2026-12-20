# codeviz — understand an unfamiliar codebase

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

A local web app that helps someone new to an open-source project (e.g. SGLang, vLLM)
quickly understand its **system design** — without reading source code unless they want to.

- **One zoomable diagram**: the system's major parts and how they connect, labels only.
- **Click a part** → side panel with **Explain** (what it does, interfaces, key terms) and
  **Chat** — an agent conversation that already knows which part you selected and reads the
  code to answer.
- **Dive** into any part to see its own diagram of sub-parts; breadcrumbs take you back up.
  Each level is generated the first time you open it and cached.

Works on any repository (local path or git URL). Python is parsed precisely; JS/TS, Go,
Rust, Java/Kotlin and C/C++/CUDA are indexed heuristically. The LLM provider is
selectable: your Claude subscription (via Claude Code), your ChatGPT plan (via Codex CLI), Google
account (via Antigravity CLI), Grok (via Grok Build CLI), the Anthropic API, or any OpenAI-compatible endpoint (OpenAI, Gemini,
OpenRouter, Ollama, self-hosted vLLM/SGLang).

## Download (macOS, Apple Silicon)

1. Get `Codeviz-<version>-mac-arm64.zip` from the [latest release](../../releases/latest) and unzip it.
2. Move **Codeviz.app** to Applications. From 0.10.1 it is signed and notarized by Apple, so it opens
   normally. (Older releases were not: right-click → **Open** the first time.)
3. Open it. Nothing else to install: the app carries its own [uv](https://docs.astral.sh/uv/),
   which downloads Python and the backend's packages on first launch (needs internet once; the
   splash screen says so while it works).
4. For the default provider (your Claude subscription), install Claude Code and log in with
   `/login`; or use Codex / Antigravity / Grok CLIs, an API key, or a plugin (Settings → Model).

## Remote dev boxes

For repos that live on a remote machine (say a Chromium- or LLVM-sized checkout on a cloud VM),
Settings → **Connections** runs Codeviz's backend on the box over SSH and shows it in a window on
your Mac — indexing, search and AI run on the box, nothing from it is stored on the Mac. The box
needs Python 3.13+ and SSH access; no package index. See [docs/REMOTE.md](docs/REMOTE.md).

## Desktop app from source (macOS)

```sh
uv sync
cd desktop && npm install && npm run build && npm run install-app
```
Then start **Codeviz** from Applications/Spotlight. Other apps can open a codebase with
`open "codeviz://open?source=/path/to/repo"` — Settings → Codebases has a copyable command for
each one; see `docs/INTEGRATION.md`. Custom LLM providers (e.g. internal agent CLIs) plug in via
`docs/PLUGINS.md`.

## Quick start (web)

```sh
uv sync
uv run codeviz            # → http://127.0.0.1:8765
```

Credentials, depending on the provider you pick in the UI:
- **Claude subscription (Pro/Max)**: the default. Uses the Claude Code CLI (`claude`), so log in
  to Claude Code with your claude.ai account (`/login` inside `claude`). Counts toward your
  plan's usage limits. Make sure `ANTHROPIC_API_KEY` isn't exported, or Claude Code uses it instead.
- **Codex / Antigravity / Grok Build CLIs**: install the CLI and sign in (`codex login`, `agy`,
  `grok login`). Codeviz runs it headless and read-only; usage counts toward that account's plan.
- **Anthropic API** (Console billing): `ant auth login` or `export ANTHROPIC_API_KEY=...`.
- **OpenAI-compatible**: the preset's env var (`OPENAI_API_KEY`, `GEMINI_API_KEY`, …) or a key
  typed into the UI.

1. **Repo menu** (top left) → add a local path or a git URL (shallow-cloned into `./repos/`).
2. **Model** (top right) → choose a provider and model.
   Keys can come from environment variables or be typed in; typed keys stay in page memory only.
3. The top-level diagram generates automatically. Click parts, dive in, and chat.

Generated levels and conversations are cached in `./.codeviz-data/` per repo, so revisiting is free.

## Development

```sh
uv run pytest             # offline: uses a fixture repo and FakeProvider, no API calls
```

Read `AGENTS.md` before changing code — it explains the module boundaries, how to extend
each layer, and the documentation rules. Design rationale lives in `docs/DECISIONS.md`;
the module map in `docs/ARCHITECTURE.md`.

## License

Codeviz is released under the **MIT + NO CLAUDE License** (`MITNC-1.0`, SPDX `LicenseRef-MITNC-1.0`); see
[`LICENSE`](LICENSE). Everyone may use, modify, redistribute and sell it on MIT-style terms, except
Anthropic, PBC, its affiliates, and its crawlers, training and evaluation pipelines, products and models,
which are granted no rights at all.

Bundled third-party code keeps its own license: dagre 0.8.5 (MIT), marked 12.0.2 (MIT),
DOMPurify 3.1.6 (Apache-2.0 / MPL-2.0) and highlight.js 11.11.1 (BSD-3-Clause) in `web/vendor/`
(see `web/vendor/README.txt`), and uv (Apache-2.0 / MIT) bundled with the desktop app.
