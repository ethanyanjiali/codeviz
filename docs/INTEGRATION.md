# Integrating with Codeviz

How a third-party app (an IDE plugin, a launcher, another agent) can open the visualizer for a
given codebase. Applies to the desktop app (`/Applications/Codeviz.app`, D-015); the HTTP API also
works against a plain `uv run codeviz` server.

## Install / start

```sh
# one-time, from the project folder
uv sync
cd desktop && npm install && npm run build && npm run install-app   # → /Applications/Codeviz.app
```

Requirements on the machine: `uv` on the login-shell PATH, and this project folder (the app runs
the Python backend from it; its location is recorded at build time in `desktop/project.json`).
For the default "Claude subscription" provider, the `claude` CLI logged in with `/login`.

Start it like any Mac app (Finder, Spotlight, Dock) or with `open -a Codeviz`. Only one instance
runs; further open requests are handed to it.

**Quickest way to get a command:** Settings (gear icon) → Codebases shows, for each codebase, a
copyable `open "codeviz://…"` command, a CLI variant and ready-to-paste instructions for an agent
(including the top-level part ids it can jump to).

## 1. URL scheme (recommended)

```
codeviz://open?source=<path or git URL>[&path=<level path>][&sel=<part id>]
```

```sh
open "codeviz://open?source=/Users/me/code/vllm"
open "codeviz://open?source=https%3A%2F%2Fgithub.com%2Fsgl-project%2Fsglang.git&path=scheduler&sel=intake"
```

- `source` (required, URL-encoded): absolute local path or git URL (`https://…`, `git@…`).
  Git URLs are shallow-cloned into the app's data folder. Unindexed codebases are indexed first
  (seconds to a minute for large repos); the window shows progress.
- `path` (optional): diagram level to show — `""` top level, `scheduler`, `scheduler/policy`, …
  (part ids joined by `/`). Levels not generated yet are generated with the current model.
- `sel` (optional): part id to select on that level (opens its side panel).

Launches the app if it isn't running. From code: `NSWorkspace.shared.open(url)` (Swift),
`shell.openExternal(url)` (Electron), `subprocess.run(["open", url])` (Python).

## 2. Command line

```sh
open -a Codeviz --args --open /path/to/repo [--path scheduler] [--select intake]
uv run codeviz open /path/to/repo [--path scheduler] [--select intake]   # from the project folder
```

`codeviz open` builds the URL above; if the app isn't installed it falls back to the web UI in the
browser (`http://127.0.0.1:8765/#open=…`).

## 3. HTTP API (programmatic control / headless)

While the app runs, it writes a discovery file:

```
~/Library/Application Support/Codeviz/server.json
{"url": "http://127.0.0.1:49952", "port": 49952, "pid": 28754, "api": 1}
```

(port is chosen at startup; the file is removed on quit). Bound to 127.0.0.1 only; no auth.
The discovery file stays in Application Support even when the data folder is moved (e.g. to iCloud).

| Call | Purpose |
|---|---|
| `GET /api/health` | `{"ok": true, "app": "codeviz", "api": 1}` |
| `POST /api/open` `{"source": "<path or git URL>"}` | Already indexed → `{"status":"done","cached":true,"result":{"repo_id":…}}`; else a job `{"id":…,"status":"queued",…}` |
| `GET /api/jobs/{id}` | `{"status": "queued"\|"running"\|"done"\|"error", "log": [...], "result": {"repo_id": …}}` |
| `GET /api/repos` / `GET /api/repos/{id}` | Indexed codebases / one codebase's metadata |
| `GET /api/repos/{id}/level?path=` | A generated diagram level (404 if not generated yet) |
| `POST /api/repos/{id}/level` `{"provider": {...}, "path": ""}` | Generate a level (job) |

Full API: `docs/ARCHITECTURE.md` → HTTP API. To show a codebase in the window after preparing it
over HTTP, use the URL scheme (it reuses the running instance).

## 4. Web deep links

The UI itself understands `#open=<source>[&path=][&sel=]`, `#repo=<id>[&path=][&sel=][&view=chat]`,
`#compare=[<conn id>/]<comparison id>[&row=<row id>][&view=chat]`; with dev boxes (D-035)
`#repo=<conn id>/<repo id>` and `#open=<source>&backend=<conn id>`. The URL scheme and CLI take a
`backend` (`codeviz://open?source=…&backend=<host, name or connection id>`, `--backend`) to open a
folder on a connected dev box; the app connects first if needed.
and `#settings=<codebases|model|plugins|appearance>`
— useful when embedding or linking to the browser version.

## 5. Assistants: MCP server and agent gateway (D-038)

Other assistants can ask Codeviz about codebases: a knowledge app's chat planning a project, Codex,
Claude Code, any MCP client. Summaries come from saved diagrams (instant); specific questions are
answered by Codeviz's chat agent reading the code on the machine that has it (30–120 s). Their
questions are not saved in Codeviz.

- **MCP (no code):** `uv run --project <this folder> codeviz mcp` (stdio). Tools: `list_codebases`,
  `codebase_overview`, `component_detail`, `ask_codebase` and `trace_walkthrough` (journey / feature tour / change plan; + `get_answer` for long ones),
  `search_code`, `read_code`, `find_symbol`. The desktop app's **Settings → Integrations** shows the
  exact Codex (`~/.codex/config.toml`, with `tool_timeout_sec = 300`), Claude Code and generic JSON
  snippets for this installation. Apps whose chat runs on the Codex CLI pick it up from Codex's
  config without changes.
- **Agent gateway (native integrations):** while the desktop app runs, the discovery file also has
  `agent_url` + `agent_token_file`; a loopback HTTP API under `/v1/...` that requires
  `Authorization: Bearer <token>` and only exposes the knowledge API (no writes). See
  [integrations/NATIVE-TOOL.md](integrations/NATIVE-TOOL.md).
- **Machines:** this Mac's codebases always; a dev box's only while it is connected and its
  connection has **Let tools on this Mac query this box** on (off by default). Answers about box
  code come from the box's own AI; the returned text goes to the asking app.
- Without the desktop app, `codeviz mcp` starts a headless local backend (this Mac's codebases).

## Versioning

`api` in `/api/health` and `server.json` is the integration contract version (currently 1).
Breaking changes to the URL scheme, CLI flags or the calls above bump it; record them in
`docs/DECISIONS.md`.

## Custom LLM providers

To let Codeviz use an internal model or agent CLI, install a provider plugin — see `docs/PLUGINS.md`.
