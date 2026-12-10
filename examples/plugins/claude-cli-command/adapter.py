#!/usr/bin/env python3
"""Example Codeviz command plugin (protocol codeviz-provider/1.2, see docs/PLUGINS.md).

Reads ONE JSON request from stdin, writes ONE JSON response to stdout, and prints progress to
stderr. This one drives the public `claude` CLI; to wrap an internal agent CLI (e.g. an internal
Codex or Claude Code build), change CLI and the flags in `structured()` / `chat()` below.
Chat requests carry `capabilities` ({"web", "mcp", "shell"}): what the user enabled for the chat
agent, limited to what plugin.json declares. Map each to your CLI's own flags (see chat()).
Protocol 1.2 (plugin.json has "mcp_allowlist": true): `capabilities.mcp_servers`, when present,
names the only MCP servers the agent may use; op "mcp_servers" lists the CLI's servers so the user
can pick. `capabilities.commands` (1.2, from plugin.json "command_groups") lists read-only command
prefixes the user approved; they become `Bash(<prefix>:*)` rules, so only those commands run (not a
general shell). Standard library only.
"""

import json
import re
import subprocess
import sys

CLI = "claude"   # <- change to your internal agent CLI


def progress(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def run(args: list[str], prompt: str, cwd: str | None = None) -> dict:
    """Run the CLI headless with stream-json output; return its final result event."""
    proc = subprocess.Popen([CLI, "-p", "--output-format", "stream-json", "--verbose", *args], cwd=cwd,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    proc.stdin.write(prompt)
    proc.stdin.close()
    result = None
    for line in proc.stdout:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "assistant":
            for b in ev.get("message", {}).get("content", []):
                if b.get("type") == "tool_use" and b.get("name") != "StructuredOutput":
                    progress(f"[tool] {b['name']} {json.dumps(b.get('input', {}))[:100]}")
        elif ev.get("type") == "system" and ev.get("subtype") == "init":
            result = {"model": ev.get("model")}
        elif ev.get("type") == "result":
            result = {**(result or {}), **ev}
    proc.wait()
    if not result or result.get("is_error") or "subtype" not in result:
        raise RuntimeError((result or {}).get("result") or proc.stderr.read()[-400:] or "CLI failed")
    return result


def common(req: dict, mcp: bool = False, open_perms: bool = False) -> list[str]:
    args = ["--setting-sources", "", "--no-session-persistence", "--system-prompt", req["system"],
            "--permission-mode", "bypassPermissions" if open_perms else "dontAsk"]
    if not mcp:
        args.append("--strict-mcp-config")             # don't load the user's MCP servers
    if req.get("model") and req["model"] != "default":
        args += ["--model", req["model"]]
    if req.get("effort"):
        args += ["--effort", req["effort"]]
    return args


def structured(req: dict) -> dict:
    res = run([*common(req), "--tools", "", "--json-schema", json.dumps(req["schema"])], req["user"])
    return {"ok": True, "output": res.get("structured_output"), "model": res.get("model")}


def chat(req: dict) -> dict:
    msgs = req["messages"]
    if len(msgs) == 1:
        prompt = msgs[0]["content"]
    else:
        past = "\n\n".join(f"<{m['role']}>\n{m['content']}\n</{m['role']}>" for m in msgs[:-1])
        prompt = f"<conversation_so_far>\n{past}\n</conversation_so_far>\n\nReply to:\n{msgs[-1]['content']}"
    caps = req.get("capabilities") or {}               # absent in 1.0 requests: read-only
    tools = ["Read", "Grep", "Glob"]
    if caps.get("web"):
        tools += ["WebSearch", "WebFetch"]
    if caps.get("shell"):
        tools += ["Bash"]
    servers = caps.get("mcp_servers") if caps.get("mcp") else None   # 1.2: only these MCP servers
    commands = [] if caps.get("shell") else caps.get("commands") or []   # 1.2: approved read-only commands
    if commands and "Bash" not in tools:
        tools += ["Bash"]                                  # the tool exists, but only these rules may run
    cmd_rules = [f"Bash({c}:*)" for c in commands]
    if servers is not None or commands:
        # Explicit allow list + dontAsk: only `tools`, the named MCP servers' tools and the
        # approved command prefixes may run; everything else (e.g. `ls /`) is refused.
        open_perms = False
        allow = ["--allowedTools", *[t for t in tools if t != "Bash" or caps.get("shell")],
                 *("mcp__" + re.sub(r"[^A-Za-z0-9_-]", "_", n) for n in servers or []), *cmd_rules]
    else:
        open_perms = bool(caps.get("mcp") or caps.get("shell"))   # MCP tools / Bash run without prompts
        allow = [] if open_perms else ["--allowedTools", *tools]
    res = run([*common(req, mcp=bool(caps.get("mcp")), open_perms=open_perms), "--tools", ",".join(tools),
               *allow, "--add-dir", req["workdir"]],
              prompt + f"\n\n(The repository is at {req['workdir']}; use repo-relative paths.)",
              cwd=req["workdir"] if commands else None)   # approved commands (e.g. `git log`) run in the repo
    return {"ok": True, "text": res.get("result", ""), "model": res.get("model")}


MCP_LINE = re.compile(r"^(?P<name>[^:]+?): (?P<target>.+) - (?P<sym>[✔✓✗✘⚠!]) (?P<status>.+)$")


def mcp_servers(req: dict) -> dict:
    """List the CLI's MCP servers. Only lines shaped like `name: target - ✔ Status` count; banners
    and warnings such as "Warning: core MCP is disabled" are ignored."""
    out = subprocess.run([CLI, "mcp", "list"], capture_output=True, text=True, timeout=120).stdout
    servers = [{"name": m["name"].strip(), "status": m["status"].strip()}
               for m in (MCP_LINE.match(line.strip()) for line in out.splitlines()) if m]
    return {"ok": True, "servers": servers}


def main() -> None:
    req = json.loads(sys.stdin.read())
    try:
        if req.get("protocol") not in ("codeviz-provider/1", "codeviz-provider/1.1", "codeviz-provider/1.2"):
            raise ValueError(f"unsupported protocol {req.get('protocol')}")
        out = {"structured": structured, "chat": chat, "mcp_servers": mcp_servers}[req["op"]](req)
    except Exception as e:  # report errors in-band so Codeviz can show them
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
