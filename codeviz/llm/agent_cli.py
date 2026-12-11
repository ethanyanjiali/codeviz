"""Providers that drive a locally installed *coding-agent CLI* headless, billing whatever account
that CLI is signed in with (ChatGPT plan for Codex, Google account for Antigravity, Grok/Cursor
login for Grok Build). See D-021.

One base class, `AgentCLIProvider`, owns everything the CLIs have in common:
- runs the CLI in an empty temp cwd (so the analysed repo's AGENTS.md / rules are not loaded) and
  points it at the repository by absolute path, read-only;
- `structured()`: uses the CLI's native JSON-schema flag when it has one that works, otherwise
  embeds the schema in the prompt, extracts the JSON from the reply, validates it with pydantic
  and asks once more with the validation error (repair);
- `chat()`: renders the conversation as a transcript (the CLIs keep no session for us);
- timeout, error reporting and progress (`emit`) for every tool call the agent makes.

A subclass (one per CLI) only says how to build the command line and how to read its event
stream: `command()` and `parse()`. Adding another CLI = one small subclass + a PRESETS entry.
"""

from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from .providers import mcp_allowlist, Provider, ProviderConfig, ProviderError, _extract_json, caps, inline_schema

TIMEOUT_S = 45 * 60


@dataclass
class Invocation:
    """How to run one CLI call: argv, optional stdin text, files to write into the temp cwd."""
    argv: list[str]
    stdin: str = ""
    files: dict[str, str] = field(default_factory=dict)


@dataclass
class CLIResult:
    """What a CLI run produced, normalised across CLIs."""
    text: str = ""                     # final assistant reply
    structured: dict | None = None     # schema-enforced output, when the CLI supports it natively
    model: str | None = None
    error: str | None = None


class AgentCLIProvider(Provider):
    NAME = "agent CLI"          # shown in progress + errors
    remote_code: str | None = None   # D-043: only CLIs that can be handed an MCP server ("mcp")
    BINARY = ""                 # executable looked up on PATH (override with extra.binary)
    MODELS = ["default"]
    native_schema = True        # CLI can enforce a JSON schema on the final answer

    def __init__(self, cfg: ProviderConfig):
        super().__init__(cfg)
        self.binary = cfg.extra.get("binary") or shutil.which(self.BINARY)

    # ------------------------------------------------------------ subclass hooks

    def command(self, prompt: str, system: str, schema: dict | None, workdir: str | None,
                cwd: str, c: dict | None = None) -> Invocation:
        """c = normalised capabilities ({"web","mcp","shell"}); all off for diagram generation."""
        raise NotImplementedError

    def parse(self, lines, workdir: str | None, emit) -> CLIResult:
        raise NotImplementedError

    # ------------------------------------------------------------ Provider interface

    def list_models(self) -> list[str]:
        self._require()
        return self.MODELS

    def structured(self, system, user, schema: type[BaseModel], emit):
        js = inline_schema(schema)
        if self.native_schema:
            res = self._exec(user, system, js, None, emit)
            data = res.structured
            if data is None:
                try:
                    data = _extract_json(res.text)
                except (ValueError, json.JSONDecodeError) as e:
                    raise ProviderError(f"{self.NAME} returned no structured result: {res.text[:300]}") from e
            return self._validate(schema, data)

        prompt = (f"{user}\n\n## Output format\nReply with ONE JSON object and nothing else (no prose, "
                  f"no code fences). It must validate against this JSON Schema:\n{json.dumps(js)}")
        res = self._exec(prompt, system, None, None, emit)
        try:
            return self._validate(schema, _extract_json(res.text))
        except (ValueError, json.JSONDecodeError, ProviderError) as e:
            emit(f"{self.NAME}: output did not match the schema, asking it to fix it")
            repair = (f"{prompt}\n\n## Your previous reply\n{res.text[:20000]}\n\n## Problem\n{e}\n\n"
                      f"Reply again with only the corrected JSON object.")
            res = self._exec(repair, system, None, None, emit)
            try:
                return self._validate(schema, _extract_json(res.text))
            except (ValueError, json.JSONDecodeError) as e2:
                raise ProviderError(f"{self.NAME} did not return valid JSON: {e2}") from e2

    def chat(self, system, history, tools, run_tool, emit, workdir=None, max_turns=30, capabilities=None, extra_dirs=None,
             remote_mcp=None):
        if not workdir:
            raise ProviderError(f"{self.NAME} provider needs the repository directory (workdir).")
        self._remote_mcp = remote_mcp if self.remote_code == "mcp" else None   # D-043, see command()
        c = caps(capabilities)
        extras = [x for x, on in (("search the web", c["web"]), ("use your MCP tools (e.g. internal docs)", c["mcp"]),
                                  ("run shell commands (cd into the repository first)", c["shell"])) if on]
        note = (f"\n\n## Tools in this session\nThe repository is at {workdir}. Use your built-in file "
                f"tools (read, search, list) on it" + (f"; you may also {', '.join(extras)}" if extras else
                "; do not modify anything") + ". Refer to files by paths RELATIVE to the repository root."
                + (f" Other codebases you can read the same way: {', '.join(extra_dirs)}." if extra_dirs else ""))
        self._extra_dirs = list(extra_dirs or [])        # compared codebases (D-034), see command()
        try:
            res = self._exec(transcript(history), system + note, None, workdir, emit, c)
        finally:
            self._extra_dirs = []
            self._remote_mcp = None
        return res.text.strip()

    # ------------------------------------------------------------ shared machinery

    def _require(self):
        if not self.binary:
            raise ProviderError(f"{self.NAME} CLI (`{self.BINARY}`) not found on PATH.")

    def _validate(self, schema: type[BaseModel], data) -> BaseModel:
        try:
            return schema.model_validate(data)
        except Exception as e:
            raise ProviderError(f"{self.NAME} output did not match {schema.__name__}: {e}") from e

    def _exec(self, prompt: str, system: str, schema: dict | None, workdir: str | None, emit,
              c: dict | None = None) -> CLIResult:
        self._require()
        with tempfile.TemporaryDirectory(prefix=f"codeviz-{self.BINARY}-") as cwd:
            inv = self.command(prompt, system, schema, workdir, cwd, {**caps(c), "mcp_servers": mcp_allowlist(c)})
            for name, content in inv.files.items():
                Path(cwd, name).write_text(content)
            proc = subprocess.Popen(inv.argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, env=os.environ.copy())
            timer = threading.Timer(TIMEOUT_S, proc.kill)
            timer.start()
            stderr_lines: list[str] = []
            drain = threading.Thread(target=lambda: stderr_lines.extend(proc.stderr), daemon=True)
            drain.start()
            try:
                if inv.stdin:
                    proc.stdin.write(inv.stdin)
                proc.stdin.close()
                res = self.parse(proc.stdout, workdir, emit)
                proc.wait()
                drain.join(timeout=5)
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
        if res.model:
            self.last_model = res.model
        elif self.cfg.model and self.cfg.model != "default":
            self.last_model = self.cfg.model
        tail = "".join(stderr_lines).strip()[-400:]
        if res.error:
            raise ProviderError(f"{self.NAME} error: {res.error[:400]}")
        if not res.text and res.structured is None:
            raise ProviderError(f"{self.NAME} exited ({proc.returncode}) without a reply. {tail}")
        return res

    def _model_flag(self, flag: str) -> list[str]:
        m = self.cfg.model
        return [flag, m] if m and m != "default" else []


def transcript(history: list[dict]) -> str:
    """Render the conversation for a single headless turn (the CLIs keep no session for us)."""
    if len(history) == 1:
        return history[0]["content"]
    turns = "\n\n".join(f"<{m['role']}>\n{m['content']}\n</{m['role']}>" for m in history[:-1])
    return (f"<conversation_so_far>\n{turns}\n</conversation_so_far>\n\n"
            f"Reply to the user's new message:\n{history[-1]['content']}")


def _with_system(system: str, prompt: str) -> str:
    """For CLIs without a system-prompt flag: put the instructions in front of the task."""
    return f"<instructions>\n{system}\n</instructions>\n\n{prompt}"


def _short(args, workdir: str | None, n: int = 110) -> str:
    s = args if isinstance(args, str) else json.dumps(args)
    if workdir:
        s = s.replace(workdir.rstrip("/") + "/", "")
    return s[:n]


def _events(lines):
    for line in lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict):
            yield ev


# ================================================================ Codex (OpenAI)

class CodexProvider(AgentCLIProvider):
    """`codex exec --json -s read-only`: prompt on stdin, schema via --output-schema <file>.
    Billed to the ChatGPT plan (or API key) Codex is logged in with."""
    NAME, BINARY = "Codex", "codex"
    remote_code = "mcp"

    def list_mcp_servers(self) -> list[dict] | None:
        """`codex mcp list --json` (configured servers; no health check)."""
        if not self.binary:
            return None
        try:
            out = subprocess.run([self.binary, "mcp", "list", "--json"], capture_output=True, text=True, timeout=30).stdout
            return [{"name": x["name"], "status": "enabled" if x.get("enabled", True) else "disabled"}
                    for x in json.loads(out or "[]") if x.get("name")]
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
            return None

    def _mcp_names(self) -> list[str] | None:
        servers = self.list_mcp_servers()
        return None if servers is None else [x["name"] for x in servers]

    def command(self, prompt, system, schema, workdir, cwd, c=None):
        allow = mcp_allowlist(c)
        c = caps(c)
        # `--search` is a top-level Codex option: it must come before `exec` (D-041; newer CLIs reject
        # `codex exec --search`, older ones accept it in both places).
        argv = [self.binary, *(["--search"] if c["web"] else []), "exec", "--json", "--ephemeral", "--skip-git-repo-check",
                "-s", "danger-full-access" if c["shell"] else "read-only", "-C", cwd, *self._model_flag("-m")]
        for d in getattr(self, "_extra_dirs", []):       # compared codebases (D-034)
            argv += ["--add-dir", d]
        if not c["mcp"]:
            argv += ["-c", "mcp_servers={}"]      # don't start the user's MCP servers
        elif allow is not None:
            # Only the approved servers (D-032): disable every other configured one. If the list
            # can't be read, fail closed (no MCP at all).
            names = self._mcp_names()
            if names is None:
                argv += ["-c", "mcp_servers={}"]
            for n in names or []:
                if n not in allow:
                    argv += ["-c", f"mcp_servers.{_toml_key(n)}.enabled=false"]
        if rm := getattr(self, "_remote_mcp", None):       # code on other machines, via the gateway (D-043)
            k = f"mcp_servers.{_toml_key(rm['name'])}"
            env = ", ".join(f"{_toml_key(n)} = {json.dumps(v)}" for n, v in rm["env"].items())
            # Headless exec can't answer approval prompts: pre-approve this server's tools. It is ours,
            # read-only, and limited to the codebases in this chat.
            argv += ["-c", f"{k}.command={json.dumps(rm['command'])}", "-c", f"{k}.args={json.dumps(rm['args'])}",
                     "-c", f"{k}.env={{{env}}}", "-c", f'{k}.default_tools_approval_mode="approve"']
        if self.cfg.effort:
            argv += ["-c", f"model_reasoning_effort={self.cfg.effort}"]
        files = {}
        if schema:
            files["schema.json"] = json.dumps(_strict(schema))
            argv += ["--output-schema", str(Path(cwd, "schema.json"))]
        argv.append("-")
        return Invocation(argv, _with_system(system, prompt), files)

    def parse(self, lines, workdir, emit):
        res, n = CLIResult(), 0
        for ev in _events(lines):
            t, item = ev.get("type"), ev.get("item") or {}
            if t == "thread.started":
                emit(f"Codex · model {self.cfg.model or 'default'} · auth: Codex login")
            elif t == "item.started" and item.get("type") == "command_execution":
                n += 1
                emit(f"[{n}] shell({_short(item.get('command', ''), workdir)})")
            elif t == "item.started" and item.get("type") == "mcp_tool_call":
                n += 1
                emit(f"[{n}] {item.get('server', 'mcp')}.{item.get('tool', '?')}({_short(item.get('arguments') or {}, workdir)})")
            elif t == "item.started" and item.get("type") == "web_search":
                n += 1                                   # D-050: counted as web use
                emit(f"[{n}] web_search({_short(item.get('query') or '', workdir)})")
            elif t == "item.completed" and item.get("type") == "agent_message":
                res.text = item.get("text", "")
            elif t in ("turn.failed", "error"):
                err = ev.get("error") or {}
                res.error = err.get("message") if isinstance(err, dict) else str(err or ev.get("message"))
        if n:
            emit(f"Codex: {n} tool calls")
        return res


def _strict(schema: dict) -> dict:
    """OpenAI strict schemas: every object lists all properties as required, no extras."""
    if isinstance(schema, dict):
        out = {k: _strict(v) for k, v in schema.items()}
        if out.get("type") == "object" and "properties" in out:
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out
    if isinstance(schema, list):
        return [_strict(x) for x in schema]
    return schema


# ================================================================ Antigravity (Google)

class AntigravityProvider(AgentCLIProvider):
    """`agy -p=<prompt> --output-format stream-json --mode plan --sandbox`, schema via --json-schema.
    In headless mode any tool that needs a permission (shell, edits) is auto-denied, so the
    agent can only read. Billed to the Google account Antigravity is signed in with."""
    NAME, BINARY = "Antigravity", "agy"

    def list_models(self):
        self._require()
        try:
            out = subprocess.run([self.binary, "models"], capture_output=True, text=True, timeout=30).stdout
            ids = [ln.split("\t")[0].strip() for ln in out.splitlines() if "\t" in ln]
            return ["default", *ids] if ids else self.MODELS
        except (OSError, subprocess.SubprocessError):
            return self.MODELS

    def command(self, prompt, system, schema, workdir, cwd, c=None):
        c = caps(c)
        # Without shell: plan mode + sandbox, and headless mode auto-denies anything needing permission.
        # With shell: let every tool run. Web and MCP follow Antigravity's own setup either way.
        argv = [self.binary, f"-p={_with_system(system, prompt)}", "--output-format", "stream-json",
                "--disable-slash-commands", *self._model_flag("--model")]
        argv += ["--dangerously-skip-permissions"] if c["shell"] else ["--mode", "plan", "--sandbox"]
        if self.cfg.effort:
            argv += ["--effort", self.cfg.effort]
        if schema:
            argv += ["--json-schema", json.dumps(schema)]
        if workdir:
            argv += ["--add-dir", workdir]
            for d in getattr(self, "_extra_dirs", []):
                argv += ["--add-dir", d]
        return Invocation(argv)

    def parse(self, lines, workdir, emit):
        res, n = CLIResult(), 0
        for ev in _events(lines):
            kind = ev.get("event")
            if kind == "init":
                emit(f"Antigravity · model {self.cfg.model or 'default'} · auth: Antigravity login")
            elif kind == "step_update":
                st = ev.get("step_update") or {}
                if st.get("step_type") == "tool" and st.get("state") == "ACTIVE":
                    n += 1
                    info = st.get("tool_info") or {}
                    emit(f"[{n}] {st.get('tool_name')}({_short(info.get('parameters', {}), workdir)})")
            elif kind == "result":
                r = ev.get("result") or {}
                res.text = r.get("response") or ""
                res.structured = r.get("structured_output")
                res.model = r.get("model")
                if r.get("status") not in (None, "SUCCESS"):
                    res.error = f"{r.get('status')}: {r.get('error') or res.text}"
        if n:
            emit(f"Antigravity: {n} tool calls")
        return res


# ================================================================ Grok Build (xAI)

class GrokProvider(AgentCLIProvider):
    """`grok -p --prompt-file ... --output-format stream-json --tools read_file,grep,glob`.
    Grok's --json-schema is unavailable on Cursor-managed logins, so structured output goes
    through the prompt + validate + repair path. Billed to the account `grok whoami` shows."""
    NAME, BINARY = "Grok", "grok"
    native_schema = False
    TOOLS = "read_file,grep,glob"

    def list_models(self):
        self._require()
        try:
            out = subprocess.run([self.binary, "models"], capture_output=True, text=True, timeout=30).stdout
            ids = [ln.strip().lstrip("*").split()[0] for ln in out.splitlines()
                   if ln.startswith("  ") and ln.strip()]
            return ["default", *ids] if ids else self.MODELS
        except (OSError, subprocess.SubprocessError):
            return self.MODELS

    def command(self, prompt, system, schema, workdir, cwd, c=None):
        c = caps(c)
        argv = [self.binary, "--prompt-file", str(Path(cwd, "prompt.md")),
                "--rules", system, "--output-format", "stream-json",
                "--permission-mode", "bypassPermissions" if (c["shell"] or c["mcp"]) else "dontAsk",
                "--no-memory", "--no-subagents", "--no-plan", *self._model_flag("-m")]
        if not c["web"]:
            argv.append("--disable-web-search")
        # Always pin the tool set: an empty --tools list does not mean "no tools".
        tools = self.TOOLS + (",web_search,web_fetch" if c["web"] else "") + (",bash" if c["shell"] else "")
        argv += ["--tools", tools]
        if workdir:
            argv += ["--add-dir", workdir]
            for d in getattr(self, "_extra_dirs", []):
                argv += ["--add-dir", d]
        if self.cfg.effort:
            argv += ["--reasoning-effort", self.cfg.effort]
        return Invocation(argv, files={"prompt.md": prompt})

    def parse(self, lines, workdir, emit):
        res, n, last_text = CLIResult(), 0, ""
        for ev in _events(lines):
            t = ev.get("type")
            if t == "system" and ev.get("subtype") == "init":
                res.model = ev.get("model")
                emit(f"Grok · model {res.model} · auth: {ev.get('apiKeySource')}")
            elif t == "assistant":
                text = "".join(b.get("text", "") for b in ev.get("message", {}).get("content", [])
                               if b.get("type") == "text")
                if text:
                    last_text = text
            elif t == "tool_call" and ev.get("subtype") == "started":
                call = ev.get("tool_call") or {}
                for name, body in call.items():
                    if isinstance(body, dict) and "args" in body:
                        n += 1
                        emit(f"[{n}] {name.removesuffix('ToolCall')}({_short(body['args'], workdir)})")
            elif t == "result":
                if ev.get("is_error"):
                    res.error = str(ev.get("result") or ev.get("subtype"))
                # `result` concatenates every assistant message; the last one is the answer.
                res.text = last_text or str(ev.get("result") or "")
        if n:
            emit(f"Grok: {n} tool calls")
        return res


CLI_PROVIDERS = {"codex_cli": CodexProvider, "antigravity_cli": AntigravityProvider, "grok_cli": GrokProvider}


def _toml_key(name: str) -> str:
    """A TOML dotted-key segment for a server name (quoted unless it's a bare key)."""
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name)
