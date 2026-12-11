# Provider plugins

Plugins add custom LLM providers to Codeviz without changing its code — for example an internal
build of Codex or Claude Code, or a company LLM gateway. Installed plugins appear in
**Settings → Plugins** and in the provider list (**Settings → Model**). Design: D-016.

## Where plugins live

- Desktop app: `~/Library/Application Support/Codeviz/plugins/`
- Web server: `<CODEVIZ_HOME>/plugins/` (the folder you run `uv run codeviz` from, by default)
- Extra folders: `CODEVIZ_PLUGINS=/path/a:/path/b`
- Remote dev box (docs/REMOTE.md): `~/.codeviz/data/plugins/` **on the box** — a remote
  connection runs plugins on the box, never on the Mac.

Add or edit a plugin, then press **Reload** in Settings → Plugins (no restart needed). A plugin
that fails to load is listed with its error and can't be selected.

Plugins run as you, with your permissions. Install only plugins you trust.

## What a provider must do

Codeviz asks providers for two things:

| Operation | Input | Output |
|---|---|---|
| `structured` | system prompt, user prompt, JSON Schema | a JSON object matching the schema (used for diagram levels) |
| `chat` | system prompt, conversation, `workdir` (repo root), `capabilities` (1.1; `mcp_servers` in 1.2) | a markdown reply (used for the Chat tab) |
| `mcp_servers` (1.2, optional) | — | the MCP servers the wrapped CLI would load |

For `chat`, the agent reads the code in `workdir` itself. By default it is **read-only**. With
protocol `codeviz-provider/1.1` the request also says which **chat agent capabilities** the user
enabled in Settings → Model → Chat agent, limited to what your manifest declares:

| Capability | Meaning | Typical CLI mapping |
|---|---|---|
| `web` | may search / fetch the public web | enable the CLI's web search & fetch tools |
| `mcp` | may use the MCP servers configured in the CLI itself (internal docs, wikis, tickets) | stop disabling MCP |
| `shell` | may run any command (cd into `workdir` first) | allow the CLI's shell tool / full-access sandbox |

Anything not enabled must stay off. Structured requests (diagram generation) never carry
capabilities and must stay read-only.

**Compatibility:** a manifest with `"protocol": "codeviz-provider/1"` keeps working unchanged: it
gets 1.0 requests (no `capabilities`) and the UI offers it as read-only. Declare
`"protocol": "codeviz-provider/1.1"` and `"capabilities": [...]` to opt in.

### Limiting MCP to named servers (protocol 1.2)

A CLI's MCP setup often mixes read-only servers (docs search, code search) with ones that change
things (config editors, deploy or autoscaling tools). Users can pick which servers the chat agent
may use (Settings → Model → Chat agent, and per connection on remote boxes; D-032). To take part,
declare `"protocol": "codeviz-provider/1.2"` and `"mcp_allowlist": true`, then:

1. **Honour `capabilities.mcp_servers`.** When present (only together with `"mcp": true`), it lists
   the only MCP servers the agent may use; tools of every other server must be refused. When
   absent, all of the CLI's servers are allowed (the 1.1 behaviour). For Claude Code-style CLIs:
   `--permission-mode dontAsk --allowedTools <built-in tools…> mcp__<server>…` (server names with
   characters outside `[A-Za-z0-9_-]` become `_`); for Codex-style CLIs: disable the others with
   `-c mcp_servers.<name>.enabled=false`.
2. **Answer `{"op": "mcp_servers"}`** with the CLI's servers, so the UI can show what the MCP switch
   turns on: `{"ok": true, "servers": [{"name": "docs-search", "status": "Connected"}]}`.

Without `mcp_allowlist`, Codeviz **fails closed**: whenever the user has picked servers, your plugin
gets `"mcp": false` (it can't promise to limit them). 1.0/1.1 manifests are unaffected otherwise.

## Citing code in chat answers

Codeviz turns code references in a chat answer into links that open the code browser at that spot
(D-030). Ask your agent to cite code in one of these forms — repo-relative, no absolute paths:

- inline code with a name from the repo: `` `Scheduler.run_batch` ``, `` `schedule_batch.py` ``
- a file with lines: `python/pkg/scheduler.py:120` or `python/pkg/scheduler.py:120-180` (or `#L120`)
- a markdown link to a repo file: `[the policy](python/pkg/policy.py#L80)`

References are checked against the repo before they become links, so wrong ones simply stay text.
(Absolute paths under the repo root are trimmed, but repo-relative is more reliable.)

## Plugins on a remote dev box

With a remote connection (docs/REMOTE.md) the backend — and therefore your plugin — runs on the
box. Install the plugin in `~/.codeviz/data/plugins/` there; nothing on the Mac is used. Also:

- The connection must approve it: add `plugin:<your id>` to the connection's approved providers in
  Settings → Connections on the Mac. Unapproved plugins are refused by the box.
- No API keys come from the Mac. Read credentials from the box's environment or the wrapped tool's
  own sign-in (e.g. its config file); declare `"api_key_env"`-style needs in your `note`.
- Capabilities are capped by the connection: `shell` is never sent on a remote box, and `web` /
  `mcp` only if the connection allows them; a connection can also name the only MCP servers allowed
  (sent as `capabilities.mcp_servers`, protocol 1.2). Your manifest stays the same; just honour the request.
- Plugins load from `<CODEVIZ_HOME>/plugins`. The app starts the box backend with
  `CODEVIZ_HOME=~/.codeviz/data` (also the default of `codeviz serve --remote`); a plain local-mode
  backend started by hand (`codeviz --port …`) uses the folder it was started from unless you set
  `CODEVIZ_HOME` (see docs/REMOTE.md → Run it by hand).
- `workdir` is a path on the box. Don't assume macOS paths or tools (`open`, `pbcopy`, Homebrew).
- The box may have no route to public APIs; that's what a plugin wrapping an approved local agent
  or gateway is for.

## Option 1: command plugin (any language)

Best for wrapping an agent CLI. A folder with a `plugin.json` and whatever script/binary it runs:

```
plugins/
  codex-internal/
    plugin.json
    adapter.py
```

```json
{
  "id": "codex-internal",
  "label": "Codex (internal)",
  "protocol": "codeviz-provider/1.1",
  "capabilities": ["web", "mcp", "shell"],
  "command": ["python3", "adapter.py"],
  "models": ["default", "codex-large"],
  "note": "Internal Codex build via adapter.py",
  "env": {"CODEX_PROFILE": "internal"}
}
```

`command` relative paths (like `adapter.py`) resolve against the plugin folder. The command
runs in an empty temporary folder, once per request:

- **stdin**: one JSON request.
- **stdout**: one JSON response (the last line of stdout is parsed).
- **stderr**: free-form progress; every line is shown live in the UI.
- Exit non-zero or return `{"ok": false, "error": "..."}` to report a failure.

Requests (the `protocol` field echoes the version your manifest declares):

```json
{"protocol": "codeviz-provider/1.1", "op": "structured", "model": "default", "effort": "high",
 "system": "...", "user": "...", "schema": { "type": "object", ... }}

{"protocol": "codeviz-provider/1.1", "op": "chat", "model": "default", "effort": null,
 "system": "...", "workdir": "/abs/path/to/repo",
 "capabilities": {"web": true, "mcp": false, "shell": false},
 "messages": [{"role": "user", "content": "..."}, {"role": "assistant", "content": "..."}, ...]}

{"protocol": "codeviz-provider/1.2", "op": "chat", ...,
 "capabilities": {"web": false, "mcp": true, "shell": false, "mcp_servers": ["docs-search"]}, ...}

{"protocol": "codeviz-provider/1.2", "op": "mcp_servers"}
```

### Read-only command groups (protocol 1.2, D-035)

Some tools an agent should use (an internal docs search, a code search) are command-line programs,
not MCP servers. Declare them as named groups of command prefixes:

```json
"command_groups": [{"id": "docs-search", "label": "Internal docs search",
                    "commands": ["mytool search docs", "mytool load doc"]}]
```

The user approves groups in Settings → Model (and, on a dev box, the connection must allow the id).
Approved groups arrive as `capabilities.command_groups` (ids) and `capabilities.commands` (the
prefixes). Let the agent run **only** those prefixes — for Claude Code-style CLIs,
`--permission-mode dontAsk --allowedTools … "Bash(mytool search docs:*)"` — and keep general shell
off unless `capabilities.shell` is true. Prefixes are matched literally, so `git -C x log` does not
match `git log`; run the CLI in `workdir` if the commands need the repo (the example does). Ids:
lowercase letters, digits, `-`, `_`; prefixes may not contain `; & | $ < > \``.

In a **comparison chat** (D-034) the request also carries `"workdirs": ["/abs/base", "/abs/other", …]`
(`workdir` is still the first). Give your agent read access to all of them if it can (e.g. one
`--add-dir` per folder); the system prompt names each codebase, its folder and the tag to cite
code with (`<key>:path:line`). Plugins that ignore `workdirs` still work, reading only the first.
Codebases on a dev box aren't readable by plugin agents yet (D-043): the prompt marks them as
unavailable and the answer flags those claims as not verified in source.

Responses:

```json
{"ok": true, "output": { ...object matching schema... }, "model": "codex-large-2026-11"}
{"ok": true, "text": "markdown reply", "model": "codex-large-2026-11"}
{"ok": true, "servers": [{"name": "docs-search", "status": "Connected"}]}
{"ok": false, "error": "what went wrong"}
```

`model` (optional) is the model that actually answered; the UI shows it ("Mapped by …").
`effort` may be null; map it to your CLI's reasoning setting if it has one.

**Template:** `examples/plugins/claude-cli-command/` wraps the public `claude` CLI and is verified
end to end. To wrap an internal agent, copy the folder, change `CLI` and the flags in `adapter.py`
(it maps each capability to `claude` flags in `chat()`; keep `structured()` tool-free), and give
it a new `id`.

## Option 2: Python plugin (in-process)

A `.py` file (or `<folder>/plugin.py`) that runs inside Codeviz:

```python
from codeviz.llm import Provider, ProviderConfig

PLUGIN = {"id": "my-gateway", "label": "My gateway", "models": ["big", "small"], "note": "...",
          "capabilities": ["shell"]}      # optional: chat agent capabilities you support (D-026)

def create(config: ProviderConfig) -> Provider:
    return MyProvider(config)       # any codeviz.llm.Provider subclass
```

A `Provider` implements `structured(system, user, schema, emit)` (return `schema.model_validate(...)`)
and `chat(system, history, tools, run_tool, emit, workdir=None, max_turns=30, capabilities=None)`
(return the reply text). `emit(str)` streams progress. For `chat` you may use Codeviz's own repo
tools: call `run_tool(name, args)` for the tools in `tools` (list_dir, read_file, search,
find_symbol, plus `run_command` when the user enabled Shell and you declared it).
`capabilities` only contains what you declared; plugins written before it existed (no
`capabilities` parameter) are still called without it.
Set `self.last_model` to the model that answered. See `codeviz/llm/providers.py` for the
built-in providers as references.

**Template:** `examples/plugins/internal_gateway.py` — an OpenAI-compatible internal gateway in a
dozen lines (reuses the built-in OpenAI-compatible provider with a fixed URL and token).

## Testing a plugin

```sh
echo '{"protocol":"codeviz-provider/1","op":"structured","model":"default","effort":null,
  "system":"Reply in JSON.","user":"Say hi","schema":{"type":"object","properties":{"msg":{"type":"string"}},
  "required":["msg"],"additionalProperties":false}}' | python3 plugins/codex-internal/adapter.py
```

Then select it in Settings → Model, and open a part's Chat tab or dive into a level.
