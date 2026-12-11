"""Provider plugins (D-016): custom LLM backends without changing Codeviz.

Plugins live in a plugins folder (default `<CODEVIZ_HOME>/plugins`, plus any paths in
`CODEVIZ_PLUGINS`, colon-separated). Two kinds, both documented in docs/PLUGINS.md:

1. Command plugin — `<name>/plugin.json` (or `<name>.json`):
       {"id": "codex-internal", "label": "Codex (internal)", "protocol": "codeviz-provider/1",
        "command": ["python3", "adapter.py"], "models": ["default"], "note": "..."}
   Codeviz runs `command` (relative paths resolve against the manifest's folder) once per
   request, writes ONE JSON request to stdin and reads ONE JSON response from stdout:
       structured: {"protocol", "op": "structured", "model", "effort", "system", "user", "schema"}
                -> {"ok": true, "output": {...matches schema...}, "model": "<model used>"}
       chat:       {"protocol", "op": "chat", "model", "effort", "system", "messages": [...],
                    "workdir": "<repo root>", "capabilities": {"web", "mcp", "shell"}}   # 1.1
                -> {"ok": true, "text": "<markdown reply>", "model": "<model used>"}
   Protocol 1.1 (D-026) adds `capabilities` to chat requests: what the user enabled for the chat
   agent, limited to what the manifest declares in `"capabilities": ["web", "mcp", "shell"]`.
   1.0 plugins get 1.0 requests (no capabilities) and are offered as read-only.
   Protocol 1.2 (D-032): a manifest with `"mcp_allowlist": true` promises to load only the MCP
   servers named in `capabilities.mcp_servers` (absent = all its servers), and answers
       mcp_servers: {"protocol", "op": "mcp_servers"} -> {"ok": true, "servers": [{"name", "status"}]}
   so the user can see and pick them. Without it, MCP is off whenever the user picked servers.
   Also 1.2 (D-035): `"command_groups": [{"id", "label", "commands": ["tool search", ...]}]` declares
   named read-only command groups (e.g. a CLI that searches internal docs). Approved groups reach
   chat requests as `capabilities.command_groups` (ids) + `capabilities.commands` (prefixes); the
   plugin must let its agent run only those (e.g. `Bash(<prefix>:*)` rules). Separate from shell.
       errors:     {"ok": false, "error": "..."} or a non-zero exit (stderr tail is shown)
   Each stderr line is streamed to the UI as progress. Chat agents must read the code in
   `workdir` themselves, read-only (as Claude Code / Codex-style CLIs do).

2. Python plugin — `<name>.py` (or `<name>/plugin.py`) defining
       PLUGIN = {"id": ..., "label": ..., "models": [...], "note": ...}
       def create(config: ProviderConfig) -> Provider      # any codeviz.llm.Provider subclass

Plugins run with the user's privileges; only install plugins you trust.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .providers import CAPABILITIES, Provider, ProviderConfig, ProviderError, caps, inline_schema, mcp_allowlist

PROTOCOL = "codeviz-provider/1"          # oldest supported
PROTOCOLS = ("codeviz-provider/1", "codeviz-provider/1.1", "codeviz-provider/1.2")
LATEST = PROTOCOLS[-1]
TIMEOUT_S = 45 * 60


@dataclass
class PluginInfo:
    id: str
    label: str
    type: str                       # "command" | "python"
    path: str                       # manifest / module file
    models: list[str] = field(default_factory=lambda: ["default"])
    note: str = ""
    error: str = ""                 # set when the plugin failed to load; it is listed but unusable
    command: list[str] = field(default_factory=list)
    env: dict = field(default_factory=dict)
    protocol: str = PROTOCOL
    capabilities: list[str] = field(default_factory=list)   # chat agent capabilities it supports
    mcp_allowlist: bool = False     # 1.2: honours capabilities.mcp_servers and answers op "mcp_servers"
    command_groups: list[dict] = field(default_factory=list)   # 1.2: [{id, label, commands}] (D-035)

    def preset(self) -> dict:
        return {"id": f"plugin:{self.id}", "label": f"{self.label} (plugin)", "kind": "plugin",
                "plugin": self.id, "base_url": None, "api_key_env": None, "capabilities": list(self.capabilities),
                "mcp_allowlist": self.mcp_allowlist, "command_groups": list(self.command_groups),
                "model": self.models[0] if self.models else "default", "effort": "",
                "key_optional": True, "note": self.note or f"{self.type} plugin · {self.path}"}


def default_plugin_dirs(home: Path) -> list[Path]:
    dirs = [home / "plugins"]
    dirs += [Path(p).expanduser() for p in os.environ.get("CODEVIZ_PLUGINS", "").split(":") if p]
    return dirs


def discover(dirs: list[Path]) -> list[PluginInfo]:
    """Find plugins; broken ones are returned with `error` set rather than raising."""
    found: dict[str, PluginInfo] = {}
    for d in dirs:
        if not d.is_dir():
            continue
        candidates: list[Path] = []
        for entry in sorted(d.iterdir()):
            if entry.name.startswith((".", "_")):
                continue
            if entry.is_dir():
                for name in ("plugin.json", "plugin.py"):
                    if (entry / name).exists():
                        candidates.append(entry / name)
                        break
            elif entry.suffix in (".json", ".py"):
                candidates.append(entry)
        for path in candidates:
            info = _load_command(path) if path.suffix == ".json" else _load_python_meta(path)
            if info.id in found and not found[info.id].error:
                info.error = info.error or f"duplicate plugin id '{info.id}' (also {found[info.id].path})"
                info.id = f"{info.id}@{path.parent.name}"
            found[info.id] = info
    return list(found.values())


def _load_command(path: Path) -> PluginInfo:
    pid = path.parent.name if path.name == "plugin.json" else path.stem
    try:
        m = json.loads(path.read_text())
        pid = m.get("id") or pid
        cmd = m.get("command")
        proto = m.get("protocol", PROTOCOL)
        if proto not in PROTOCOLS:
            raise ValueError(f"unsupported protocol {proto!r} (expected one of {', '.join(PROTOCOLS)})")
        if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd)):
            raise ValueError('"command" must be a non-empty list of strings')
        base = path.parent
        # Resolve relative script paths (e.g. "adapter.py") against the manifest folder.
        cmd = [str(base / c) if (base / c).exists() and not os.path.isabs(c) else c for c in cmd]
        return PluginInfo(id=pid, label=m.get("label", pid), type="command", path=str(path),
                          models=list(m.get("models") or ["default"]), note=m.get("note", ""),
                          command=cmd, env=dict(m.get("env") or {}), protocol=proto,
                          capabilities=_declared_caps(m) if proto != PROTOCOL else [],
                          mcp_allowlist=bool(m.get("mcp_allowlist")) and proto == "codeviz-provider/1.2",
                          command_groups=_command_groups(m) if proto == "codeviz-provider/1.2" else [])
    except Exception as e:
        return PluginInfo(id=pid, label=pid, type="command", path=str(path), error=f"{type(e).__name__}: {e}")


def _command_groups(m: dict) -> list[dict]:
    """Validated `command_groups` from a manifest (bad entries are dropped)."""
    out = []
    for g in m.get("command_groups") or []:
        if not isinstance(g, dict) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,40}", str(g.get("id", ""))):
            continue
        cmds = [c.strip() for c in g.get("commands") or [] if isinstance(c, str) and c.strip()
                and not re.search(r"[;&|`$<>\n]", c)]
        if cmds:
            out.append({"id": g["id"], "label": str(g.get("label") or g["id"])[:60], "commands": cmds[:20]})
    return out[:10]


def _declared_caps(m: dict) -> list[str]:
    return [c for c in (m.get("capabilities") or []) if c in CAPABILITIES]


def _import(path: Path):
    spec = importlib.util.spec_from_file_location(f"codeviz_plugin_{abs(hash(str(path)))}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_python_meta(path: Path) -> PluginInfo:
    pid = path.parent.name if path.name == "plugin.py" else path.stem
    try:
        mod = _import(path)
        meta = getattr(mod, "PLUGIN", {}) or {}
        if not callable(getattr(mod, "create", None)):
            raise ValueError("module must define create(config) -> Provider")
        pid = meta.get("id") or pid
        return PluginInfo(id=pid, label=meta.get("label", pid), type="python", path=str(path),
                          models=list(meta.get("models") or ["default"]), note=meta.get("note", ""),
                          capabilities=_declared_caps(meta), mcp_allowlist=bool(meta.get("mcp_allowlist")))
    except Exception as e:
        return PluginInfo(id=pid, label=pid, type="python", path=str(path), error=f"{type(e).__name__}: {e}")


def make_plugin_provider(cfg: ProviderConfig, plugins: list[PluginInfo]) -> Provider:
    info = next((p for p in plugins if p.id == cfg.plugin), None)
    if info is None:
        raise ProviderError(f"Plugin '{cfg.plugin}' not found (check Settings → Plugins).")
    if info.error:
        raise ProviderError(f"Plugin '{info.id}' failed to load: {info.error}")
    if info.type == "command":
        return CommandProvider(cfg, info)
    provider = _import(Path(info.path)).create(cfg)
    if not isinstance(provider, Provider):
        raise ProviderError(f"Plugin '{info.id}': create() must return a codeviz.llm.Provider")
    _adapt_chat(provider, info)
    return provider


def _adapt_chat(provider: Provider, info: PluginInfo) -> None:
    """Python plugins written before D-026 have chat() without `capabilities`: call them without
    it. Plugins that support it only receive the capabilities they declared."""
    import inspect
    orig = provider.chat
    takes_caps = "capabilities" in inspect.signature(orig).parameters

    def chat(system, history, tools, run_tool, emit, workdir=None, max_turns=30, capabilities=None, extra_dirs=None):
        extra = {"extra_dirs": extra_dirs} if extra_dirs and "extra_dirs" in inspect.signature(orig).parameters else {}
        if not takes_caps:
            return orig(system, history, tools, run_tool, emit, workdir=workdir, max_turns=max_turns, **extra)
        allowed = caps({k: v for k, v in caps(capabilities).items() if k in info.capabilities})
        if allowed["mcp"] and mcp_allowlist(capabilities) is not None:
            allowed["mcp_servers"] = mcp_allowlist(capabilities)
        return orig(system, history, tools, run_tool, emit, workdir=workdir, max_turns=max_turns,
                    capabilities=allowed, **extra)
    provider.chat = chat


class CommandProvider(Provider):
    """Runs a command plugin per request using the codeviz-provider/1 stdin/stdout protocol."""
    remote_code = None      # plugins run their own agent; no remote tools yet (D-043)

    def __init__(self, cfg: ProviderConfig, info: PluginInfo):
        super().__init__(cfg)
        self.info = info

    def list_models(self) -> list[str]:
        return self.info.models

    def structured(self, system, user, schema, emit):
        out = self._run({"op": "structured", "system": system, "user": user,
                         "schema": inline_schema(schema)}, emit)
        try:
            return schema.model_validate(out.get("output"))
        except Exception as e:
            raise ProviderError(f"Plugin '{self.info.id}' output did not match {schema.__name__}: {e}") from e

    def chat(self, system, history, tools, run_tool, emit, workdir=None, max_turns=30, capabilities=None, extra_dirs=None):
        req = {"op": "chat", "system": system, "workdir": workdir,
               "messages": [{"role": m["role"], "content": m["content"]} for m in history]}
        if extra_dirs:                                   # compared codebases (D-034); optional to honour
            req["workdirs"] = [workdir, *extra_dirs]
        if self.info.protocol != PROTOCOL:               # 1.1+: only what the plugin declared
            req["capabilities"] = caps({k: v for k, v in caps(capabilities).items() if k in self.info.capabilities})
            if req["capabilities"]["mcp"] and self.info.mcp_allowlist and mcp_allowlist(capabilities) is not None:
                req["capabilities"]["mcp_servers"] = mcp_allowlist(capabilities)      # 1.2
            groups = [g for g in (capabilities or {}).get("command_groups") or []
                      if any(d["id"] == g for d in self.info.command_groups)]
            if groups:                                                                  # 1.2 (D-035)
                req["capabilities"]["command_groups"] = groups
                req["capabilities"]["commands"] = [c for d in self.info.command_groups if d["id"] in groups
                                                   for c in d["commands"]]
        out = self._run(req, emit)
        if not isinstance(out.get("text"), str):
            raise ProviderError(f"Plugin '{self.info.id}' returned no 'text' for chat")
        return out["text"]

    def list_mcp_servers(self) -> list[dict] | None:
        if not self.info.mcp_allowlist:
            return None
        try:
            out = self._run({"op": "mcp_servers"}, lambda _line: None)
        except ProviderError:
            return None
        return [{"name": str(x.get("name")), "status": str(x.get("status", ""))}
                for x in out.get("servers") or [] if isinstance(x, dict) and x.get("name")]

    def _run(self, req: dict, emit) -> dict:
        req = {"protocol": self.info.protocol, "model": self.cfg.model or "default", "effort": self.cfg.effort, **req}
        emit(f"Plugin {self.info.label}: {req['op']}")
        env = {**os.environ, **{k: str(v) for k, v in self.info.env.items()}}
        with tempfile.TemporaryDirectory(prefix="codeviz-plugin-") as cwd:
            try:
                proc = subprocess.Popen(self.info.command, cwd=cwd, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
            except OSError as e:
                raise ProviderError(f"Plugin '{self.info.id}' could not start {self.info.command[0]}: {e}") from e
            timer = threading.Timer(TIMEOUT_S, proc.kill)
            timer.start()
            err_tail: list[str] = []

            def pump():
                for line in proc.stderr:
                    line = line.rstrip()
                    if line:
                        err_tail.append(line)
                        del err_tail[:-20]
                        emit(line)
            t = threading.Thread(target=pump, daemon=True)
            t.start()
            try:
                proc.stdin.write(json.dumps(req))
                proc.stdin.close()
                stdout = proc.stdout.read()
                proc.wait()
                t.join(timeout=5)
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
        try:
            out = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else None
        except json.JSONDecodeError:
            out = None
        if proc.returncode != 0 or not isinstance(out, dict):
            detail = (out or {}).get("error") if isinstance(out, dict) else None
            raise ProviderError(f"Plugin '{self.info.id}' failed (exit {proc.returncode}): "
                                f"{detail or ' / '.join(err_tail[-3:]) or 'no JSON on stdout'}")
        if not out.get("ok", False):
            raise ProviderError(f"Plugin '{self.info.id}': {out.get('error', 'unknown error')}")
        self.last_model = out.get("model") or self.cfg.model
        return out


def as_dicts(plugins: list[PluginInfo]) -> list[dict]:
    return [{k: v for k, v in asdict(p).items() if k not in ("command", "env")} for p in plugins]
