# Architecture

_Last updated: 2026-12-09 (v0.8 in progress: remote dev boxes D-030). Update this file whenever a
module boundary, interface or data contract changes, and add an entry to `DECISIONS.md` explaining why._

## Product shape (D-011)

```
 [repo ▾]  Overview › Scheduler                                   [Claude · subscription ▾]
┌───────────────────────────────────────────────┬──────────────────────────────┐
│  zoomable diagram of one level (labels only)  │ Part name · tagline       ✕  │
│  click card  → select, open panel             │ [Explain] [Chat]   [Dive in] │
│  ⧉ on card   → dive: that part's own diagram  │ Explain: bullets, interfaces,│
│  breadcrumbs → back up                        │ key terms · Chat: agent with │
│                                               │ the selected part as context │
└───────────────────────────────────────────────┴──────────────────────────────┘
```

A **path** names a place in the diagram: `""` = top level, `scheduler` = the level inside part
`scheduler`, `scheduler/policy` one deeper. Levels are generated on first visit and cached; a chat is
keyed by the selected part's path.

## Pipeline

```
 source (path | git URL) ─ sources.resolve_source ─► repo on disk ─ indexer.analyze_repo ─► index ─► store
                                                                                          │
   UI asks for level at path P ─► server.resolve_chain(P) (parent Parts from cached levels)
                               ─► explain.generate_level(provider, index, chain, parent=parent level) ─► Level ─► store
   UI chat on part path P      ─► explain.chat_turn(provider, index, chain, history) ─► reply ─► store
                                      │ outline scoped to the part (indexer.outline_for_llm(scope=))
                                      └ read-only repo tools (explain.repo_tools) / Claude Code Read·Grep·Glob
```

Slow work (clone+index, LLM calls) runs as background jobs (`jobs.JobManager`); the UI polls
`/api/jobs/{id}` and streams the job log (tool steps) into the busy overlay / chat.

## Modules and interfaces

| Module | Responsibility | Interface (what callers rely on) | Replace / extend by |
|---|---|---|---|
| `codeviz/sources.py` | Turn user input into a local dir | `resolve_source(source, clone_dir, emit, update) -> Path` | Add other VCS/archives here |
| `codeviz/indexer/` | Static index of a repo (records the VCS `revision`; scans run inside a `Budget` of entries + seconds with progress/cancel, D-030) | `analyze_repo(path, include_tests, include, languages, budget) -> dict`; `fs.vcs_revision(path)` | New language: a module with `parse()`/`resolve()` like `regex_langs.py`, dispatched from `core.py` |
| `indexer/model.py` | Index data model | `ModuleInfo/ClassInfo/FuncInfo` → JSON contract | Add fields with defaults only |
| `indexer/python_lang.py` | Precise Python parsing (`ast`) | `parse`, `resolve`, `package_roots`, `approx_loc` | — |
| `indexer/regex_langs.py` | Heuristic JS/TS, Go, Rust, Java/Kotlin, C/C++/CUDA | `parse(file, repo, lang, text)`, `resolve(repo, modules, raw)` | Swap a language for tree-sitter behind the same signature |
| `indexer/views.py` | Scoping + LLM outline | `assign_groups(index, {id: [prefixes]})`, `modules_in_scope(index, prefixes)`, `outline_for_llm(index, max_chars, scope)` | — |
| `codeviz/llm/` | LLM vendors | `Provider.structured(system, user, schema, emit)`, `Provider.chat(system, history, tools, run_tool, emit, workdir, capabilities, extra_dirs)`, `Provider.list_models()`; `make_provider(ProviderConfig)`; `PRESETS`; `inline_schema` | New vendor: subclass `Provider`, register in `make_provider` + `PRESETS` |
| `llm/claude_code.py` | Claude subscription via `claude -p` (read-only Read/Grep/Glob, isolated temp cwd) | same `Provider` interface; uses `workdir` | — |
| `llm/agent_cli.py` | Codex, Antigravity and Grok Build CLIs run headless (read-only, isolated temp cwd); shared `AgentCLIProvider` does the subprocess, timeout, transcript, native-schema-or-prompt+repair structured output | subclass hooks: `command(prompt, system, schema, workdir, cwd) -> Invocation`, `parse(lines, workdir, emit) -> CLIResult`; `CLI_PROVIDERS` | New agent CLI: one subclass + a `CLI_PROVIDERS` entry + a `PRESETS` entry (`"cli": True`) |
| `llm/plugins.py` | Provider plugins: discovery, `CommandProvider` (codeviz-provider/1 over stdin/stdout), Python plugins | `discover(dirs) -> [PluginInfo]`, `make_plugin_provider(cfg, plugins)`, `default_plugin_dirs(home)`; protocol in docs/PLUGINS.md | New plugin kinds here |
| `llm/fake.py` | Test double | `FakeProvider(responses, tool_script, reply)` | — |
| `codeviz/kb.py` + `codeviz/mcp_server.py` | Knowledge API for other assistants and the `codeviz mcp` stdio server (D-038) | `card/overview/component/read_lines`; routes `/api/kb/v1/...`; MCP tools list/overview/component/ask/get_answer/search/read/symbol | New tool: a kb function + route + MCP tool + gateway path |
| `codeviz/walkthrough.py` | Walkthroughs (D-040): schema, trace + structure passes, verification, suggestions, markdown | `generate(provider, index, level, chain, question, kind, emit, parent_context)`, `suggest(...)`, `postprocess`, `markdown`, `walkthrough_id` | New kind: Kind literal + prompts + UI label/tone |
| `codeviz/export.py` | Conversations and walkthroughs as Markdown documents with provenance; citations → source-host line links (D-048) | `conversation(...)`, `walkthrough_doc(...)`, `link_citations(md, bases)`, `source_link_base(source, revision)` | New destination: take `{title, filename, mime, text, meta}` |
| `codeviz/atlas.py` | Sending exports to Atlas's local app intake (D-048) | `AtlasClient().status()/send(item)`, `AtlasError(kind, title, hint)`, `idempotency_key(...)` | Another knowledge app: a client with the same two methods (`create_app(atlas_factory=...)`) |
| `web/diagram-export.js` | Standalone SVG of a diagram level + PNG (D-048) | `CodevizExport.diagramSvg(model)`, `.svgToPng(svg, scale)`; tests in `web/test/` | — |
| `codeviz/remote_code.py` | Reading dev-box code during a chat via the agent gateway (D-043); access states, grants and what-actually-ran (D-044) | `gateway()`, `RemoteRepoTools(client, machine, rid, grant).run(name, args)` (+ `.usage`), `source_access(...)`, `resolve(...)`, `turn_access(...)`, `scoped_mcp(scope, grant, usage_file)` | New provider kind: set `Provider.remote_code` ("tools" / "mcp" / None) |
| `codeviz/compare.py` | Comparing 2-3 codebases (D-034): measured relation (fork / extension / independent), matrix generation + verification, chat over all of them (dev-box code read via D-043) | `relation(indexes, levels)`, `generate_comparison(provider, indexes, levels, rel, emit)`, `postprocess`, `compare_chat_turn(...)`, `MultiRepoTools`, `codebase_keys` | New relation kind: evidence function + `ORDER` entry + UI status labels |
| `codeviz/explain/` | Diagram levels + conversations | `generate_level(provider, index, chain, emit) -> Level`, `chat_turn(provider, index, chain, history, emit) -> str` | New panel feature: a task here + route + a button in the panel bar |
| `explain/schemas.py` | Output contract (LLM ↔ UI) | `Level`, `Part`, `Explain`, `Link` | Changing fields = change prompts, UI and tests together |
| `explain/repo_tools.py` | Read-only, path-confined repo access for API providers | `TOOL_SPECS`, `RepoTools(index).run(name, args)` | Add tools here; keep them read-only |
| `codeviz/settings.py` | Local app settings: data folder location | `AppSettings(home).data_dir / set_data_dir()`, `icloud_suggestion()`, `describe_folder(path)` | — |
| `codeviz/store.py` | Persistence (data folder may be in iCloud; evicted files are downloaded on read) | `save_repo/index/meta/list_repos`, `get_level/save_level`, `get_chat/save_chat/delete_chat` (all keyed by path), `relocate(new_root, mode)`, `delete_repo` | Swap for SQLite etc. behind the same methods |
| `codeviz/jobs.py` | Background execution (in memory: jobs die with the process; results are saved by the work itself) | `JobManager.submit(kind, title, fn(emit)) -> Job`, `cancel(id)` (cooperative: the next `emit` raises) | — |
| `codeviz/remote.py` | Remote mode policy (D-030): token gate, source roots, approved providers, chat-capability ceiling | `RemoteConfig(token_file, roots, allow_providers, caps)`, `TokenGate`, `check_source`, `check_provider`, `PROTOCOL`, `FEATURES` | New remote feature: add a `FEATURES` flag the app can check |
| `codeviz/server.py` | HTTP wiring only | `create_app(store, jobs, clone_dir, provider_factory, plugin_dirs, settings, remote=None)` (wraps the factory to resolve `kind="plugin"`; `remote` turns on D-030 checks) | Keep logic out of routes |
| `web/` | UI (plain JS; CDN: dagre for layout, marked + DOMPurify for chat markdown) | JSON API below; deep links `#repo=…`/`#open=…`/`#settings=…` | — |
| `codeviz/codebrowse.py` | Read-only code browsing for the UI: file tree with part ownership, file read, text search, definitions | `file_owners`, `file_tree`, `read_file`, `search`, `definitions` (repo-confined) | — |
| `codeviz/errors.py` | `UserError(title, hint, detail, kind)` → job `error_info` → UI error card | raise it for expected failures | — |
| `desktop/main.js` (router) | One window, several machines (D-035): `codeviz-app://app` origin; `/b/<conn id>/...` → that box's tunnel with its token, else → local backend; backend registry with per-machine state; connection management IPC | `routeRequest`, `connectBackend/disconnectBackend`, `backendList`, `broadcast` | — |
| `desktop/remote.js` | Remote connections over system `ssh` (D-030): probe, package bundle (built on the Mac from uv.lock), checksum-verified install, token via stdin, backend reuse/restart, loopback tunnel, protocol check, reconnect. Shared sign-in over one control connection, Terminal sign-in for passcode/second-factor boxes, tunnel = `-O forward` (`MuxTunnel`) (D-032) | `Connection(conn, io).connect()/reconnect()/close()`, `buildBundle`, `validateConnection`, `sshOpts`, `signInScript`, `explainSsh(...).kind`; tests in `desktop/test/remote.test.js` | — |
| `desktop/updater.js` | In-app updates: GitHub latest release, asset pick, sha256-verified download, staged + verified bundle swap that never removes the live app, outcome file (D-045) | `checkLatest`, `download`, `installScript`, `selfUpdateBlocker` (App Management probe), `takeStatus`; tests in `desktop/test/` (run the real script) | — |
| `desktop/grants.js` | Per-comparison read-only source grants the gateway enforces for unshared connections (D-044) | `add`, `revoke`, `list`, `load`, `allows(grants, {scope, machine, repo, op, tool})`; tests in `desktop/test/grants.test.js` | — |
| `desktop/` | Electron shell: spawns the backend via `uv` (bundled in release builds, D-022), native window, `codeviz://` scheme, single instance, discovery file | `docs/INTEGRATION.md` | Bump `UV_VERSION` in scripts/release.js to update the bundled uv. Releases are Developer ID signed + notarized (D-042); never write inside the app bundle |

## HTTP API

| Method & path | Purpose |
|---|---|
| `GET /api/health` | Identity/liveness for integrations: `{ok, app, api}` |
| `POST /api/open` `{source}` | Open by path/git URL: repo id if already indexed, else an index job |
| `GET /api/presets` | Provider presets (+ whether their key env var is set) + one `plugin:<id>` preset per working plugin |
| `GET /api/settings` | `{data_dir, default_data_dir, icloud_suggestion, clone_dir, plugin_dirs, configurable}` |
| `GET /api/settings/inspect?path=` | Does a folder already hold Codeviz data? `{exists, has_data, codebases, in_icloud}` |
| `POST /api/settings/data-location` `{path, mode: move\|copy\|use}` | Switch the data folder (409 while jobs run or if move/copy target has data) |
| `GET /api/plugins` | `{dirs, plugins: [{id, label, type, path, models, note, error}]}` |
| `DELETE /api/repos/{id}` | Forget a codebase (index, levels, chats); never touches the source |
| `GET /api/repos/{id}/code?path=` | Code tab data for a part, or the whole repo with `path=""`: `start` (AI-picked places with reasons; `start_source` diagram/guide), `groups` (parts one level down with taglines + key items), plus entry points, central files, symbols (D-029) |
| `GET /api/health` | Open (no token): `{ok, app, api, mode, protocol {name, version}, features, boot_id}` |
| `GET /api/connection` | `{mode: "local"}` or `{mode: "remote", host, roots, providers, caps, mcp_servers, browse_only}` (D-030, D-033) |
| `GET /api/repos/{rid}/level?path=&version=` | a level (or an earlier version of it); `meta.coverage = {covered, missing}` (D-036) |
| `GET /api/repos/{rid}/level/versions?path=` | earlier versions, newest first: `{version, created_at, revision, model, coverage}` |
| `GET /api/repos/{rid}/freshness` | `{indexed, current, changed, indexer_outdated, indexer_version, current_indexer_version, files, can_pull}` (D-036, D-037) |
| `DELETE /api/repos/{rid}/chat?path=` | new conversation: archives the current one → `{archived}` (D-037) |
| `GET /api/repos/{rid}/chat/archive?path=[&id=]` · `POST /api/repos/{rid}/chat/restore` | past conversations of a part: list / one / make current again |
| `POST /api/repos/{rid}/refresh` | job: pull (git-URL codebases on this Mac) + re-index → `{before, after, changed, files_before, files_after}` |
| `GET /api/repos/{rid}/walkthroughs?path=` · `POST …/walkthroughs` `{provider, path, question, kind?, parent?, force?}` · `POST …/walkthroughs/suggest` · `GET/DELETE …/walkthroughs/{wid}[?version=]` · `GET …/{wid}/versions` | walkthroughs (D-040): list + suggestions, generate (job), one / versions |
| `GET /api/kb/v1/codebases` · `/codebases/{rid}/overview` · `/component?path=` · `POST /ask` · `/search?q=` · `/file?path=&start=&end=` · `/symbols?name=` | knowledge API for other assistants (D-038); each with `markdown`; `ask` is a job, not saved |
| `GET /api/repos/{rid}/snapshot` | top-level diagram + code structure (paths, imports, class/function names and lines, hashes; no file contents) for a comparison built on another machine (D-035) |
| `GET /api/comparisons` | saved comparisons, newest first: `{id, repos, names, mode, headline, chat_count, chat_updated_at, last_user}` (D-034) |
| `POST /api/comparisons` | `{repos: [2-3 ids, base first], provider, refresh?}` → job → comparison (cached unless `refresh`). Cross-machine (D-035): also `members: [{backend, repo, host, snapshot}]` + `order: ["local:<id>", "<backend>:<id>"]`; needs an AI agent available here |
| `GET/DELETE /api/comparisons/{cid}` | `{meta, relation, result: Comparison, refs, repos: [{id, name, key, parts, stale, missing}], stale}` |
| `GET/DELETE/POST /api/comparisons/{cid}/chat` | the comparison's conversation; POST `{provider, message, row?, capabilities}` → job |
| `POST /api/mcp-servers` | `{provider, refresh?}` → `{supported, can_limit, listed, servers: [{name, status}], ceiling}`: the MCP servers the chat agent would load (D-033; cached 5 min) |
| `GET /api/repos/{id}/chats` | Recent conversations, newest first: `{path, names, missing, view, view_names, count, last_user, last_reply, updated_at}` (D-031) |
| `POST /api/jobs/{id}/cancel` | Cooperative cancel; the job ends with status `cancelled` |
| `POST /api/repos/{id}/guide` | `{provider, path}` → job: AI picks where to start reading (`CodeGuide`), verified and stored in `guides/<path>.json` (D-029) |
| `GET /api/repos/{id}/tree?level=` | Every file, tagged with the part (of diagram level `level`) that owns it; `parts` legend; `repo` path |
| `GET /api/repos/{id}/file?path=` | File text (+ symbols from the index); refuses paths outside the repo |
| `GET /api/repos/{id}/search?q=` / `definitions?name=` | Text search / where a symbol is defined |
| `POST /api/models` | List models for a provider config |
| `GET/POST /api/repos` | List repos / add (job: clone + index) |
| `GET /api/repos/{id}` | Repo meta + stats |
| `GET /api/repos/{id}/level?path=` | Cached level (404 if not generated yet) |
| `POST /api/repos/{id}/level` `{provider, path, force}` | Job → Level (cached; concurrent requests for the same path share a job; 400 if the part can't be dived into) |
| `GET /api/repos/{id}/chat?path=` | Conversation for a part (empty if none) |
| `POST /api/repos/{id}/chat` `{provider, path, message}` | Job → updated conversation |
| `DELETE /api/repos/{id}/chat?path=` | Reset a conversation |
| `GET /api/jobs/{id}` | Job status, progress log, result |

## Data contracts

Level (per path):
```
{title, parts: [{id, name, tagline, kind: service|subsystem|library|data|interface|external,
                 packages: [group keys], can_dive,
                 explain: {what: [..], interfaces: [{name, kind, description}], key_terms: [..]}}],
 links: [{source, target, label, mechanism}],
 external_links: [{external, part, direction: in|out, label}]}      # empty at the top level
```
Stored as `{"meta": {provider, model, path, created_at, externals?: [{id, name, tagline, kind, index}]},
"result": Level}` — `model` is the model that actually answered; `externals` are the parent-level
neighbours referenced by `external_links`.
Chat: `{"meta": {...}, "messages": [{role, content, model?}]}`.

Index (abridged): `{repo, repo_name, fingerprint, options, python_packages, languages, stats,
modules: {name: {name, path, lang, parts, ns, loc, doc, imports, ext_imports, classes, functions,
is_entry, entry_reasons, parse_error, fan_in}}}`. `parts` + `ns` define group keys (`ns="py"`:
dotted package names like `sglang.srt.managers`; `ns="path"`: directories like `rust/sglang-server`).
A Part's `packages` are group-key prefixes; `modules_in_scope` maps them to modules, which scopes
dives and chat context.

## Testing

`uv run pytest` — fully offline. `tests/conftest.py` builds a tiny multi-language repo and canned
Level output. Provider logic is tested with scripted stand-ins for the vendor SDK clients
(`test_providers.py`), a fake `claude` executable (`test_claude_code.py`), and recorded event
streams + a fake executable for the other agent CLIs (`test_agent_cli.py`); tasks and the HTTP
API with `FakeProvider`. Not automated: live LLM calls and browser rendering (see AGENTS.md →
"Manual checks").
