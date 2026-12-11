"""Provider that runs Claude Code headless (`claude -p`), billing whatever account Claude
Code is logged in with — e.g. a Claude Pro/Max subscription via `/login` (see D-010).

Mapping onto the Provider interface:
- structured(): `claude -p --json-schema ... --tools ""` → result.structured_output
- chat():       `claude -p` with Claude Code's built-in read-only tools (Read, Grep, Glob) on
  `--add-dir <repo>`; the conversation so far is sent as a transcript on stdin and the
  reply is result.result. The task's own tool specs / run_tool are not used; the system
  prompt tells the model which tools it actually has.

Isolation: runs in an empty temp cwd (so the analysed repo's CLAUDE.md / .claude settings are
not loaded), `--setting-sources ""`, `--strict-mcp-config` (no MCP servers),
`--permission-mode dontAsk` (only the allow-listed read-only tools can run),
`--no-session-persistence`. Requires the `claude` CLI on PATH.
"""

from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import tempfile
import threading

from .providers import claude_mcp_rule, mcp_allowlist, Provider, ProviderConfig, ProviderError, caps, inline_schema

READ_ONLY_TOOLS = ["Read", "Grep", "Glob"]
WEB_TOOLS = ["WebSearch", "WebFetch"]
TIMEOUT_S = 45 * 60
MODELS = ["default", "opus", "sonnet", "haiku", "fable"]


class ClaudeCodeProvider(Provider):
    remote_code = "mcp"

    def __init__(self, cfg: ProviderConfig):
        super().__init__(cfg)
        self.binary = cfg.extra.get("binary") or shutil.which("claude")

    def list_models(self) -> list[str]:
        if not self.binary:
            raise ProviderError("Claude Code CLI (`claude`) not found on PATH.")
        return MODELS

    # ------------------------------------------------------------ public ops

    def structured(self, system, user, schema, emit):
        cmd = self.command(system, json.dumps(inline_schema(schema)), [], None)
        result = self._exec(cmd, user, None, emit)
        if result.get("structured_output") is None:
            raise ProviderError(f"Claude Code returned no structured result: {str(result.get('result'))[:300]}")
        try:
            return schema.model_validate(result["structured_output"])
        except Exception as e:
            raise ProviderError(f"Claude Code output did not match {schema.__name__}: {e}") from e

    def chat(self, system, history, tools, run_tool, emit, workdir=None, max_turns=30, capabilities=None, extra_dirs=None,
             remote_mcp=None):
        if not workdir:
            raise ProviderError("Claude Code provider needs the repository directory (workdir).")
        c = caps(capabilities)
        remote_rule = [claude_mcp_rule(remote_mcp["name"])] if remote_mcp else []
        allow = mcp_allowlist(capabilities) if c["mcp"] else None
        names = READ_ONLY_TOOLS + (WEB_TOOLS if c["web"] else []) + (["Bash"] if c["shell"] else [])
        note = (f"\n\n## Tools in this session\nThe repository is at {workdir}. Use Claude Code's "
                f"Read, Grep and Glob tools on it" + (", WebSearch/WebFetch for the web" if c["web"] else "")
                + (", your MCP tools (e.g. internal docs)" if c["mcp"] else "")
                + (", and Bash for commands (cd into the repository first)" if c["shell"] else "")
                + ". Refer to files by paths RELATIVE to the repository root."
                + (f" Other codebases you can read the same way: {', '.join(extra_dirs)}." if extra_dirs else ""))
        if allow is not None:
            # Only the approved servers' tools may run (D-032): dontAsk + an explicit allow list
            # instead of bypassPermissions, so other servers' tools (e.g. ones that change configs)
            # are refused even though their servers start.
            cmd = self.command(system + note, None, names, workdir, mcp=True, open_perms=False,
                               allowed=names + [claude_mcp_rule(x) for x in allow] + remote_rule)
        else:
            cmd = self.command(system + note, None, names, workdir, mcp=c["mcp"], open_perms=c["mcp"] or c["shell"],
                               allowed=(names + remote_rule) if remote_rule else None)
        if remote_mcp:                                   # code on other machines, via the gateway (D-043)
            # With --strict-mcp-config (user MCP off) this is the only server that loads.
            cmd += ["--mcp-config", json.dumps({"mcpServers": {remote_mcp["name"]: {
                "type": "stdio", "command": remote_mcp["command"], "args": remote_mcp["args"], "env": remote_mcp["env"]}}})]
        for d in extra_dirs or []:                       # compared codebases (D-034)
            cmd += ["--add-dir", d]
        result = self._exec(cmd, self.transcript(history), workdir, emit)
        return str(result.get("result") or "").strip()

    def list_mcp_servers(self) -> list[dict] | None:
        """`claude mcp list` (it health-checks each server, so it can take a while)."""
        if not self.binary:
            return None
        with tempfile.TemporaryDirectory(prefix="codeviz-cc-") as cwd:
            try:
                out = subprocess.run([self.binary, "mcp", "list"], cwd=cwd, capture_output=True, text=True,
                                     timeout=120).stdout
            except (OSError, subprocess.SubprocessError):
                return None
        return parse_claude_mcp_list(out)

    @staticmethod
    def transcript(history: list[dict]) -> str:
        """Render the conversation for a single headless turn (the CLI keeps no session)."""
        if len(history) == 1:
            return history[0]["content"]
        turns = "\n\n".join(f"<{m['role']}>\n{m['content']}\n</{m['role']}>" for m in history[:-1])
        return (f"<conversation_so_far>\n{turns}\n</conversation_so_far>\n\n"
                f"Reply to the user's new message:\n{history[-1]['content']}")

    # ------------------------------------------------------------ internals

    def command(self, system: str, schema_json: str | None, tools: list[str], workdir: str | None,
                mcp: bool = False, open_perms: bool = False, allowed: list[str] | None = None) -> list[str]:
        """`tools` = the built-in tools that exist in the session. MCP servers (the user's own
        Claude Code setup) load only with mcp=True. open_perms lets every available tool run
        without asking (needed for MCP tools and Bash); otherwise only `tools` may run."""
        cmd = [self.binary, "-p", "--output-format", "stream-json", "--verbose",
               "--system-prompt", system, "--tools", ",".join(tools),
               "--permission-mode", "bypassPermissions" if open_perms else "dontAsk",
               "--setting-sources", "", "--no-session-persistence"]
        if not mcp:
            cmd.append("--strict-mcp-config")
        if schema_json:
            cmd += ["--json-schema", schema_json]
        if (allowed or tools) and not open_perms:
            cmd += ["--allowedTools", *(allowed or tools)]
        if workdir:
            cmd += ["--add-dir", workdir]
        if self.cfg.model and self.cfg.model != "default":
            cmd += ["--model", self.cfg.model]
        if self.cfg.effort:
            cmd += ["--effort", self.cfg.effort]
        return cmd

    def _exec(self, cmd: list[str], stdin_text: str, workdir: str | None, emit) -> dict:
        if not self.binary:
            raise ProviderError("Claude Code CLI (`claude`) not found on PATH.")
        with tempfile.TemporaryDirectory(prefix="codeviz-cc-") as cwd:
            proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, env=os.environ.copy())
            timer = threading.Timer(TIMEOUT_S, proc.kill)
            timer.start()
            try:
                proc.stdin.write(stdin_text)
                proc.stdin.close()
                result = self._consume(proc.stdout, workdir, emit, self)
                stderr = proc.stderr.read()
                proc.wait()
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
        if result is None:
            raise ProviderError(f"Claude Code exited ({proc.returncode}) without a result. "
                                f"{stderr.strip()[-400:]}")
        if result.get("is_error"):
            raise ProviderError(f"Claude Code error ({result.get('subtype')}): "
                                f"{str(result.get('result') or result.get('api_error_status'))[:400]}")
        emit(f"Claude Code: {result.get('num_turns')} turns")
        return result

    @staticmethod
    def _consume(lines, workdir, emit, owner=None) -> dict | None:
        """Parse stream-json events: report auth + tool calls as progress, return the result event."""
        result = None
        turn = 0
        for line in lines:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            t = ev.get("type")
            if t == "system" and ev.get("subtype") == "init":
                if owner is not None:
                    owner.last_model = ev.get("model")
                emit(f"Claude Code {ev.get('claude_code_version', '')} · model {ev.get('model')} · "
                     f"auth: {_auth_label(ev.get('apiKeySource'))}")
            elif t == "assistant":
                for b in ev.get("message", {}).get("content", []):
                    if b.get("type") == "tool_use" and b.get("name") != "StructuredOutput":
                        turn += 1
                        args = json.dumps(b.get("input", {}))
                        if workdir:
                            args = args.replace(workdir.rstrip("/") + "/", "")
                        emit(f"[{turn}] {b.get('name')}({args[:110]})")
            elif t == "result":
                result = ev
        return result


def _auth_label(source) -> str:
    """Claude Code reports apiKeySource "none" when it runs on a claude.ai subscription login."""
    return "Claude subscription" if source in (None, "", "none") else f"API key ({source})"


MCP_LINE = re.compile(r"^(?P<name>[^:]+?): (?P<target>.+) - (?P<sym>[✔✓✗✘⚠!]) (?P<status>.+)$")


def parse_claude_mcp_list(out: str) -> list[dict]:
    """Only lines shaped like `name: <command or URL> - ✔ Connected` count as servers (names may
    contain spaces); banners and warnings ("Warning: …", "Checking …") are ignored."""
    servers = []
    for line in out.splitlines():
        m = MCP_LINE.match(line.strip())
        if m:
            name = m["name"].strip()
            if name.startswith("claude.ai "):
                # Connectors from the claude.ai account load only in interactive Claude Code, never
                # in the headless runs Codeviz uses (checked with plain `claude -p`), D-050.
                servers.append({"name": name, "status": "claude.ai connector — not available to Codeviz", "usable": False})
            else:
                servers.append({"name": name, "status": m["status"].strip()})
    return servers
