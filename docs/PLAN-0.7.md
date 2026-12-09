# Plan: v0.7 — repo chat, full-agent chat, code views

Status: **implemented** (2026-12-09) — see D-025 (§1, §4–6), D-026 (§2–3), D-027 (compatibility).
Remaining: live runs of Codex / Grok / Antigravity with capabilities; LLM-picked `key_code` (§4,
optional) not done. Originally proposed 2026-12-09. Decisions taken with the user are marked ✔. Update this file
as phases land; record each landed phase in DECISIONS.md.

Ships as **0.7.0** (minor bump: several new features). 0.6.1 work (updates, clone error cards) is
in the tree, unreleased, and ships with it.

## 1. Repo-wide chat ✔ "one repo-wide chat only"
- Top bar: **Ask about this repo** button → right panel in *repo mode* (title = repo name; tabs:
  Chat, Code). Always about the whole codebase, whichever level you're on. Component chats stay.
- Backend: allow chat at path `""` (stored as the root chat). `chat_turn` with an empty chain
  builds repo context: header, the top-level diagram (parts, taglines, links, external links)
  and a repo outline, instead of a selected part.

## 2. Chat agent capabilities ✔ web search & fetch, ✔ user's MCP servers, ✔ full shell
Chat only — diagram generation stays read-only and tool-limited.
- Settings → Model → **Chat agent**: toggles *Web*, *MCP servers* (from each CLI's own setup ✔),
  *Shell*. Web + MCP on by default; Shell needs a one-time confirmation (see risk below).
  Sent with every chat request as `capabilities: {web, mcp, shell}`.
- Per provider (each preset declares what it supports; unsupported toggles are greyed out):

  | Provider | Web | MCP (its own config) | Shell |
  |---|---|---|---|
  | Claude Code | WebSearch, WebFetch tools | stop passing `--strict-mcp-config`; allow `mcp__*` | Bash tool |
  | Codex | `--search` | config.toml servers (loaded by default) | `-s danger-full-access` (else read-only) |
  | Grok Build | drop `--disable-web-search` | its MCP config | shell tool |
  | Antigravity | browser tools | `agy mcp` servers | `--dangerously-skip-permissions` |
  | Anthropic API | server tools web_search / web_fetch | — | Codeviz-run `run_command` tool |
  | OpenAI-compatible | — | — | Codeviz-run `run_command` tool |
  | Plugins | declared in plugin.json | declared | declared |

- Agents still start in an empty temp folder with the repo added by path, so the repo's own
  agent instruction files are not loaded; with Shell on, commands may `cd` into the repo.
- **Risk:** web pages, internal docs and the repo's own files can contain instructions. With
  shell + web + internal docs together, a malicious page or repo could steer the agent into
  running commands or sending internal content out. Mitigation: Shell off until confirmed once;
  the chat shows every command the agent ran (already streamed as progress).

## 3. Plugin protocol `codeviz-provider/1.1` (backward compatible)
- Chat requests gain `capabilities: {web, mcp, shell}` (what the user enabled) and keep `workdir`.
- `plugin.json` may declare `"capabilities": ["web", "mcp", "shell"]`; the UI only offers those.
  1.0 plugins keep working (treated as read-only, no web).
- Update docs/PLUGINS.md, the example command plugin (maps capabilities to `claude` flags) and the
  generated agent guide (built from those files).

## 4. Code tab (component panel and repo panel)
Static, instant, free — computed from the index for the part's packages (or the whole repo):
- **Entry points** (with the reason: `__main__`, CLI, server, …).
- **Most depended-on files** (fan-in) and **key types / functions** (by size and references), each
  with file:line.
- Every item opens the code browser at that line.
- Later (optional): an LLM-picked `key_code` list with a one-line "why" per item in newly
  generated levels.

## 5. Code browser ("Open code" button)
Full-window, read-only, inside the app:
- File tree (left), coloured by the diagram component that owns each file, with line counts and
  entry-point badges; viewer with syntax highlighting (vendored highlight.js), line numbers,
  jump-to-line; symbol outline from the index; text search (backend, `rg`/grep fallback);
  click a symbol name → its definition when the index knows it.
- **Open in VS Code / Cursor** button (`vscode://file/<path>:<line>`).
- Backend: `GET /api/repos/{id}/tree`, `GET /api/repos/{id}/file?path=` (confined to the repo,
  size-capped, binary-safe), `GET /api/repos/{id}/search?q=`.

## 6. Top-level code structure view
- Top bar toggle **Diagram | Code**. *Code* opens the code browser at the repo root: tree coloured
  by component with a legend, entry points marked, sizes shown. From a component, "Open code"
  opens the browser filtered to that component's packages.

## Order
1 → 4 → 5/6 (shared browser) → 2 → 3. Each phase: tests, screenshot check, DECISIONS entry.
