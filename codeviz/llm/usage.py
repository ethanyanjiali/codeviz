"""What a chat turn actually used (D-050).

Every provider reports tool calls as progress lines shaped `[n] name(args)` (Claude Code, Codex,
Antigravity, Grok, API providers). `track(emit)` wraps the job's emit function and classifies
those lines, so an answer can say what really ran ("searched the web 2×, read Google Drive via
MCP") instead of which capabilities were switched on.
"""

from __future__ import annotations

import re

_STEP = re.compile(r"^\[\d+\]\s+(?P<name>[^\s(]+)\(")
_WEB = {"websearch", "webfetch", "web_search", "web_fetch", "google_web_search", "read_url_content",
        "search_web", "fetch_url", "browse", "browser", "fetch"}
_SHELL = {"bash", "shell", "run_command", "run_shell_command", "exec_command"}
INTERNAL_MCP = {"codeviz_remote"}            # Codeviz's own dev-box reader: reported by the access tags


class ToolUsage:
    def __init__(self):
        self.web = 0
        self.shell = 0
        self.mcp: dict[str, int] = {}
        self.other = 0

    def see(self, line: str) -> None:
        m = _STEP.match(line or "")
        if not m:
            return
        name = m["name"]
        low = name.lower()
        if low.startswith("mcp__"):                          # Claude Code: mcp__<server>__<tool>
            server = name.split("__")[1] if name.count("__") >= 2 else "mcp"
        elif "." in name and not low.startswith(("shell", "bash")):   # Codex: <server>.<tool>
            server = name.split(".", 1)[0]
        else:
            server = None
        if server is not None:
            if server not in INTERNAL_MCP:
                self.mcp[server] = self.mcp.get(server, 0) + 1
        elif low in _WEB or "websearch" in low or "webfetch" in low or "web_" in low:
            self.web += 1
        elif low in _SHELL:
            self.shell += 1
        else:
            self.other += 1

    def summary(self) -> dict:
        """{"web": n, "mcp": {server: n}, "shell": n} with zero entries left out."""
        out: dict = {}
        if self.web:
            out["web"] = self.web
        if self.mcp:
            out["mcp"] = dict(self.mcp)
        if self.shell:
            out["shell"] = self.shell
        return out


def track(emit):
    """(wrapped emit, usage). The wrapper passes every line through unchanged."""
    usage = ToolUsage()

    def wrapped(line):
        usage.see(str(line))
        return emit(line)
    return wrapped, usage
