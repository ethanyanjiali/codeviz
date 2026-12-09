# Provider plugins

Plugins add custom LLM providers to Codeviz without changing its code — for example an internal
build of Codex or Claude Code, or a company LLM gateway. Installed plugins appear in
**Settings → Plugins** and in the provider list (**Settings → Model**). Design: D-016.

## Where plugins live

- Desktop app: `~/Library/Application Support/Codeviz/plugins/`
- Web server: `<CODEVIZ_HOME>/plugins/` (the folder you run `uv run codeviz` from, by default)
- Extra folders: `CODEVIZ_PLUGINS=/path/a:/path/b`

Add or edit a plugin, then press **Reload** in Settings → Plugins (no restart needed). A plugin
that fails to load is listed with its error and can't be selected.

Plugins run as you, with your permissions. Install only plugins you trust.

## What a provider must do

Codeviz asks providers for two things:

| Operation | Input | Output |
|---|---|---|
| `structured` | system prompt, user prompt, JSON Schema | a JSON object matching the schema (used for diagram levels) |
| `chat` | system prompt, conversation, `workdir` (repo root) | a markdown reply (used for the Chat tab) |

For `chat`, the agent must read the code in `workdir` itself — **read-only**. Codeviz never wants
an agent to edit files or run commands in the analysed repository.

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
  "protocol": "codeviz-provider/1",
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

Requests (protocol `codeviz-provider/1`):

```json
{"protocol": "codeviz-provider/1", "op": "structured", "model": "default", "effort": "high",
 "system": "...", "user": "...", "schema": { "type": "object", ... }}

{"protocol": "codeviz-provider/1", "op": "chat", "model": "default", "effort": null,
 "system": "...", "workdir": "/abs/path/to/repo",
 "messages": [{"role": "user", "content": "..."}, {"role": "assistant", "content": "..."}, ...]}
```

Responses:

```json
{"ok": true, "output": { ...object matching schema... }, "model": "codex-large-2026-11"}
{"ok": true, "text": "markdown reply", "model": "codex-large-2026-11"}
{"ok": false, "error": "what went wrong"}
```

`model` (optional) is the model that actually answered; the UI shows it ("Mapped by …").
`effort` may be null; map it to your CLI's reasoning setting if it has one.

**Template:** `examples/plugins/claude-cli-command/` wraps the public `claude` CLI and is verified
end to end. To wrap an internal agent, copy the folder, change `CLI` and the flags in `adapter.py`
(keep the agent read-only: no shell/edit tools), and give it a new `id`.

## Option 2: Python plugin (in-process)

A `.py` file (or `<folder>/plugin.py`) that runs inside Codeviz:

```python
from codeviz.llm import Provider, ProviderConfig

PLUGIN = {"id": "my-gateway", "label": "My gateway", "models": ["big", "small"], "note": "..."}

def create(config: ProviderConfig) -> Provider:
    return MyProvider(config)       # any codeviz.llm.Provider subclass
```

A `Provider` implements `structured(system, user, schema, emit)` (return `schema.model_validate(...)`)
and `chat(system, history, tools, run_tool, emit, workdir=None, max_turns=30)` (return the reply
text). `emit(str)` streams progress. For `chat` you may use Codeviz's own read-only repo tools:
call `run_tool(name, args)` for the tools in `tools` (list_dir, read_file, search, find_symbol).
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
