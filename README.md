<p align="center"><img src="site/images/icon.png" width="96" alt="Codeviz icon"></p>

<h1 align="center">Codeviz</h1>

<p align="center"><b>Understand an unfamiliar codebase, without reading it first.</b><br>
AI turns any repository into a zoomable diagram of its system design that you can click, dive into and ask questions about.</p>

<p align="center">
  <a href="../../releases/latest">Download for macOS</a> ·
  <a href="https://ethanyanjiali.github.io/codeviz/">Tutorial</a> ·
  <a href="#getting-started">Getting started</a> ·
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MITNC--1.0-red.svg" alt="License: MITNC-1.0" align="top"></a>
</p>

![Codeviz showing the sglang codebase: a diagram of its major parts, with the Request Scheduler selected and explained in the side panel](site/images/explain.webp)

Codeviz is for someone who's new to a big project, such as SGLang, vLLM or your team's monorepo, and
wants its **architecture** before its source code. It reads the repository, asks an AI model to map
it, and shows the result as a diagram: the system's major parts and how they connect, labels only.
From there, every part can be explained, opened as its own diagram, traced through, or asked about.

## What you can do

| | |
|---|---|
| **See the big picture.** One diagram of the major parts and the data that flows between them. Click a part for **Explain**: what it does, its interfaces, key terms. | ![Top-level diagram](site/images/overview.webp) |
| **Dive in.** Any part opens as its own diagram of sub-parts, generated the first time you open it and cached after that. Breadcrumbs take you back up. | ![A part's own diagram, in dark mode](site/images/dive-dark.webp) |
| **Ask.** Chat with an agent that knows which part you selected and reads the code to answer, with clickable links into the source. **Ask** in the toolbar asks about the whole codebase. | ![Chat about the scheduler event loop](site/images/chat.webp) |
| **Read the code.** Each part lists where to start reading, and the code browser colors every file by the part it belongs to. ⌘-click a name to jump to its definition, or open the file in VS Code or Cursor. | ![Code browser](site/images/code-view.webp) |
| **Follow a walkthrough.** Ask "what happens to a request?" and Codeviz traces it step by step across the diagram: a journey, a feature tour or a change plan. | ![A walkthrough of a read request](site/images/walkthrough.webp) |
| **Watch it evolve.** The timeline shows how the codebase changed since Codeviz first saw it, with AI-written milestones (at most one a week) that you can ask about. **Pull** updates the code from inside the app. | ![Timeline of sglang](site/images/timeline.webp) |
| **Compare codebases.** Put 2–3 codebases side by side, matched role by role, with what's similar, different or only in one. | ![sglang compared with vllm](site/images/compare.webp) |

The full tour, with every feature step by step, is on the **[tutorial site](https://ethanyanjiali.github.io/codeviz/)**.

Works on any repository, from a local folder or a git URL. Python is parsed precisely; JS/TS, Go,
Rust, Java/Kotlin and C/C++/CUDA are indexed heuristically. Bring your own AI: your Claude
subscription (via Claude Code), your ChatGPT plan (via Codex CLI), Google account (via Antigravity
CLI), Grok (via Grok Build CLI), the Anthropic API, or any OpenAI-compatible endpoint (OpenAI,
Gemini, OpenRouter, Ollama, self-hosted vLLM/SGLang).

## Getting started

### Download (macOS, Apple Silicon)

1. Get `Codeviz-<version>-mac-arm64.zip` from the [latest release](../../releases/latest) and unzip it.
2. Move **Codeviz.app** to Applications and open it. It's signed and notarized by Apple. Nothing else
   to install: the app carries its own [uv](https://docs.astral.sh/uv/), which downloads Python and
   the backend's packages on first launch (needs internet once; the splash screen says so while it works).
3. Pick an AI provider. The default is your Claude subscription: install Claude Code and log in with
   `/login`. Or use the Codex, Antigravity or Grok CLIs, an API key, or a plugin (Settings → Model).
4. Click the codebase menu (top left), paste a local path or a git URL, and click **Add**. Codeviz
   indexes it and draws the top-level diagram, which takes a minute or two for a large repository.
5. Click a part to read about it, **Dive in** to go deeper, and ask questions in **Chat**.

The app updates itself: Settings → Updates.

### Run from source (any OS with a browser)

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
  typed into the UI. Typed keys stay in page memory only.

Generated diagrams and conversations are cached per codebase, so revisiting is free.

### Build the desktop app from source (macOS)

```sh
uv sync
cd desktop && npm install && npm run build && npm run install-app
```

## More

- **Remote dev boxes.** For repos that live on a remote machine (say a Chromium- or LLVM-sized
  checkout on a cloud VM), Settings → **Connections** runs Codeviz's backend on the box over SSH and
  shows it in a window on your Mac. Indexing, search and AI run on the box; nothing from it is stored
  on the Mac. The box needs Python 3.13+ and SSH access. See [docs/REMOTE.md](docs/REMOTE.md).
- **Open from other apps and agents.** `open "codeviz://open?source=/path/to/repo"` opens a codebase;
  Settings → Codebases has a copyable command for each one. Codex, Claude Code and other MCP clients
  can ask Codeviz about your codebases through `codeviz mcp`. See [docs/INTEGRATION.md](docs/INTEGRATION.md).
- **Custom providers.** Internal agent CLIs plug in as providers: [docs/PLUGINS.md](docs/PLUGINS.md).
- **Send to Atlas, or export.** The Export button on a conversation, a walkthrough or the diagram sends it
  to an Atlas graph's Inbox, where you keep or discard it, or saves it as a file (Markdown, PNG or SVG).
  Exported conversations link each code citation to its exact lines on GitHub and carry an "Open in
  Codeviz" link back. See [docs/integrations/EXPORT.md](docs/integrations/EXPORT.md).

## Development

```sh
uv run pytest             # offline: uses a fixture repo and FakeProvider, no API calls
```

Read `AGENTS.md` before changing code: it explains the module boundaries, how to extend
each layer, and the documentation rules. Design rationale lives in `docs/DECISIONS.md`;
the module map in `docs/ARCHITECTURE.md`. The tutorial site is `site/` (plain HTML, published
by `.github/workflows/pages.yml`).

## License

Codeviz is released under the **MIT + NO CLAUDE License** (`MITNC-1.0`, SPDX `LicenseRef-MITNC-1.0`); see
[`LICENSE`](LICENSE). Everyone may use, modify, redistribute and sell it on MIT-style terms, except
Anthropic, PBC, its affiliates, and its crawlers, training and evaluation pipelines, products and models,
which are granted no rights at all.

Bundled third-party code keeps its own license: dagre 0.8.5 (MIT), marked 12.0.2 (MIT),
DOMPurify 3.1.6 (Apache-2.0 / MPL-2.0) and highlight.js 11.11.1 (BSD-3-Clause) in `web/vendor/`
(see `web/vendor/README.txt`), and uv (Apache-2.0 / MIT) bundled with the desktop app.
