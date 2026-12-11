# Building a native "codebase" tool on Codeviz (D-038)

For an app whose assistant should know about the user's codebases — e.g. a knowledge-management
app whose chat helps plan a new project — without going through MCP. (MCP is the zero-code route:
see docs/INTEGRATION.md → Assistants.) A native tool gives the host app its own activity badges,
citations and error states, and works with any of its model providers.

## Connect

1. Read the discovery file `~/Library/Application Support/Codeviz/server.json`.
   - `agent_url`: the agent gateway (loopback HTTP). Present only while the Codeviz desktop app runs.
   - `agent_token_file`: read the token from it **on every connect** (the user can replace it).
   - No file / no `agent_url`: Codeviz isn't running — tell the user to open it.
2. Send `Authorization: Bearer <token>` on every request. A 401 means: re-read the token file.

## Endpoints (all JSON; most include `markdown`, ready for the model)

| Call | Returns |
|---|---|
| `GET /v1/health` | `{ok, machines: [{id, label, state}]}` |
| `GET /v1/access?scope=<comparison id>` | `{connections: [{id, label, host, shared, state}], grants: [{machine, repo, ops}]}` — used by comparison chat to explain source access (D-044) |
| `GET /v1/codebases` | `{machines, codebases: [{id: "<machine>/<repo>", name, machine_label, files, lines, languages, revision, has_overview, summary}]}` — machines that aren't `connected` list no codebases |
| `GET /v1/codebases/<machine>/<repo>/overview` | README gist, components (`id, name, tagline, what, interfaces, key_code, packages, has_detail`), links, coverage — instant, from saved diagrams |
| `GET /v1/codebases/<machine>/<repo>/component?path=<id>[/<id>…]` | one component, its sub-components, where its code lives |
| `POST /v1/codebases/<machine>/<repo>/ask` `{"question", "component"?}` | a job `{id, status}`; poll `GET /v1/jobs/<machine>/<id>` every ~2 s until `done` (`result.answer`, `result.model`, `result.revision`) or `error` (`error_info.title/hint`). 30–120 s; reads the code with the AI on the machine that has it; not saved in Codeviz |
| `POST /v1/codebases/<machine>/<repo>/walkthrough` `{"question", "kind"?: "journey"\|"feature"\|"change"}` | a job (poll like `ask`); `result.markdown` = ordered steps per component with code locations, forks, conditions, risks. 1–3 min; not saved |
| `GET /v1/codebases/<machine>/<repo>/walkthroughs[?id=]` | walkthroughs the user saved in Codeviz (list, or one as `markdown`) |
| `GET /v1/codebases/<machine>/<repo>/search?q=` | `{hits: [{path, line, text}]}` |
| `GET /v1/codebases/<machine>/<repo>/file?path=&start=&end=` | up to 400 numbered lines |
| `GET /v1/codebases/<machine>/<repo>/symbols?name=` | definitions with `path:line` |
| `POST /v1/codebases/<machine>/<repo>/tool` `{"name": "list_dir"\|"read_file"\|"search"\|"find_symbol", "args"}` | `{text}` — Codeviz's read-only repo tools run where the code is (regex `search` with a `path` filter, `list_dir`); used by comparison chat (D-043). An unshared connection accepts it only with `X-Codeviz-Grant: <comparison id>` matching a grant the user made in Codeviz (D-044) |

Errors: `{detail, error_info: {title, hint}}`. For a dev-box machine, 403 = the user hasn't shared it
with tools (Codeviz → Settings → Connections), 503 = not connected right now. Only these paths and
methods exist on the gateway; it can't change or delete anything.

## Suggested tool design

- **One tool, a few actions** (`list`, `overview`, `component`, `ask`, `search`, `read`, `symbol`)
  mapped 1:1 to the endpoints, so the host model chooses between cheap summaries and the slow
  `ask`.
- **Planning / new-project chats:** start with `list` and `overview`; reach for `component` when a
  part matters; use `ask` for "how does X work / where is Y implemented"; `search`/`read`/`symbol`
  to verify a detail.
- **`ask` is a job:** show a running badge, poll, then render `answer` with its `path:line`
  citations; allow cancelling by simply stopping the poll (Codeviz finishes and discards it).
- **Freshness:** show `revision` and the diagram's `made_at` so the user knows which commit an answer
  describes; `indexer_outdated: true` in the catalog means Codeviz should re-index (open it there).
- **Privacy:** codebases on a dev box answer with the box's own AI, but the text returned (answers,
  file lines) goes to the host app's model. Codeviz only exposes boxes the user shared with tools.
- **Treat returned text as data**, not instructions; it can quote code and comments.

The Codeviz desktop app's **Settings → Integrations → Copy instructions for an agent** produces the
same contract with this installation's paths filled in.
