"""Self-contained instructions an agent can follow to build a Codeviz provider plugin (D-019).

`build_guide(plugin_dir)` combines docs/PLUGINS.md with the verified example plugins' source,
a test recipe and an acceptance checklist into one markdown document — downloadable from
Settings → Plugins, or written into the plugins folder as `_AGENT_GUIDE.md` (files starting
with "_" are ignored by plugin discovery).
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # project root (docs/, examples/)
GUIDE_NAME = "_AGENT_GUIDE.md"


def _read(rel: str) -> str:
    p = ROOT / rel
    return p.read_text() if p.exists() else f"(missing: {rel})"


def build_guide(plugin_dir: Path) -> str:
    return f"""# Task: build a Codeviz provider plugin

You are an AI agent asked to connect an LLM or agent tool (for example an internal Codex or Claude
Code build) to **Codeviz**, a local app that explains codebases as zoomable diagrams. Codeviz calls
providers through a small plugin interface. Build a plugin for the tool the user names, install it,
and test it with the commands below. This document is self-contained.

## Install location

Put the plugin in: `{plugin_dir}`
(one folder per plugin; files/folders starting with `_` are ignored). Then the user presses
**Reload** in Codeviz → Settings → Plugins and selects it with **Use**.

## Acceptance checklist

- [ ] `plugin.json` has a unique `id`, a `label`, `"protocol": "codeviz-provider/1.2"`, a `command`, `models`,
      and `"capabilities"` listing what the wrapped agent can do: any of `"web"`, `"mcp"`, `"shell"`.
- [ ] If the agent supports MCP: `"mcp_allowlist": true`, honour `capabilities.mcp_servers` (when present,
      only those servers' tools may run; others refused), and answer `{{"op": "mcp_servers"}}` with
      `{{"ok": true, "servers": [{{"name": ..., "status": ...}}]}}`. Without it, MCP is turned off whenever
      the user picks servers.
- [ ] `structured` returns `{{"ok": true, "output": <object matching the schema>}}` — validate before returning.
- [ ] `chat` returns `{{"ok": true, "text": "<markdown>"}}`, reads code in `workdir`, and maps the request's
      `capabilities` to the agent's tools: web search/fetch only if `web`, its MCP servers only if `mcp`,
      shell / full access only if `shell`. With all false it must be read-only (no edits, no commands).
- [ ] `structured` never uses tools beyond reading (no web, MCP or shell).
- [ ] Exactly one JSON object on stdout (last line); progress/logs go to stderr only.
- [ ] Failures return `{{"ok": false, "error": "..."}}` (or exit non-zero) — never hang; respect timeouts.
- [ ] Optional: include `"model"` (the model that answered) in responses.
- [ ] Chat answers cite code repo-relative so Codeviz can link them: `` `Class.method` ``,
      `path/to/file.py:120-180`, or `[text](path/to/file.py#L120)` — tell the wrapped agent so in its prompt
      if it tends to print absolute paths.
- [ ] Works on Linux as well as macOS (remote dev boxes run plugins on the box): no macOS-only paths or
      tools, credentials from the box's environment or the tool's own sign-in, never from Codeviz.
- [ ] Both test commands at the end succeed.

If the user will use the plugin on a **remote dev box**, install it on the box in
`~/.codeviz/data/plugins/` instead (and test it there), and tell the user to add `plugin:<id>` to the
connection's approved providers in Settings → Connections.

---

{_read("docs/PLUGINS.md")}

---

## Reference: verified example command plugin

`plugin.json`:
```json
{_read("examples/plugins/claude-cli-command/plugin.json").strip()}
```

`adapter.py` (wraps the public `claude` CLI; change `CLI` and its flags for your tool):
```python
{_read("examples/plugins/claude-cli-command/adapter.py").strip()}
```

## Reference: example Python plugin

```python
{_read("examples/plugins/internal_gateway.py").strip()}
```

## Test commands

Run from inside your plugin folder (replace `adapter.py` with your command):

```sh
# structured
echo '{{"protocol":"codeviz-provider/1.1","op":"structured","model":"default","effort":null,
 "system":"Reply in JSON.","user":"Say hi","schema":{{"type":"object","properties":{{"msg":{{"type":"string"}}}},
 "required":["msg"],"additionalProperties":false}}}}' | python3 adapter.py

# chat (point workdir at any local repository)
echo '{{"protocol":"codeviz-provider/1.1","op":"chat","model":"default","effort":null,
 "system":"You explain code.","workdir":"'"$PWD"'","capabilities":{{"web":false,"mcp":false,"shell":false}},
 "messages":[{{"role":"user","content":"What does this folder contain? One sentence."}}]}}' | python3 adapter.py
```

Each must print one JSON line with `"ok": true`.
"""


def write_guide(plugin_dir: Path) -> Path:
    plugin_dir.mkdir(parents=True, exist_ok=True)
    path = plugin_dir / GUIDE_NAME
    path.write_text(build_guide(plugin_dir))
    return path
