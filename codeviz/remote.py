"""Remote mode (PLAN-0.8 Phase 1, D-030): the backend runs on a dev machine, the window on the Mac.

Everything that makes a backend safe to reach through an SSH tunnel lives here, so it can be tested
on its own and the server only has to call it:

- `RemoteConfig`  — the policy a remote backend is started with: source roots, approved providers,
  chat-capability ceiling, token file.
- `TokenGate`     — per-launch token check (header `X-Codeviz-Token`), re-read when the file changes
  so the Mac can rotate it on reconnect without restarting the backend.
- `check_source`  — codebases must be local folders under a root (no git, no escaping paths).
- `check_provider`— only approved providers; never API keys sent from the Mac.

Local mode (the default) uses none of this and behaves exactly as before (D-027).
"""

from __future__ import annotations

import hmac
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from .errors import UserError

PROTOCOL = {"name": "codeviz-remote", "version": 1}
# What this backend can do over the remote protocol; the app checks the ones it needs at connect.
FEATURES = ["token-auth", "source-roots", "provider-allowlist", "revision", "job-cancel", "boot-id"]
TOKEN_HEADER = "x-codeviz-token"
OPEN_PATHS = {"/api/health"}           # liveness/protocol check only; reveals nothing about code


class RemoteError(UserError):
    pass


def read_token_file(path: Path) -> str:
    """The token, from a file only its owner can read (0600-style); refuses anything looser."""
    st = path.stat()
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise RemoteError("Token file is readable by others",
                          f"Run `chmod 600 {path}`; Codeviz writes it that way itself.", kind="token")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise RemoteError("Token file belongs to another user", str(path), kind="token")
    tok = path.read_text().strip()
    if len(tok) < 32:
        raise RemoteError("Token file is empty or too short", str(path), kind="token")
    return tok


class TokenGate:
    """Checks the per-launch token; re-reads the file when its mtime/size changes."""

    def __init__(self, token_file: Path):
        self.path = Path(token_file)
        self._sig: tuple | None = None
        self._token = ""
        self.current()                  # fail fast at startup if the file is missing or loose

    def current(self) -> str:
        st = self.path.stat()
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        if sig != self._sig:
            self._token, self._sig = read_token_file(self.path), sig
        return self._token

    def allows(self, presented: str | None) -> bool:
        if not presented:
            return False
        try:
            tok = self.current()
        except (OSError, RemoteError):
            return False
        return hmac.compare_digest(presented.encode(), tok.encode())


@dataclass
class RemoteConfig:
    token_file: Path
    roots: list[Path]
    # "claude_code", "codex_cli", "antigravity_cli", "grok_cli", "anthropic", "plugin:<id>",
    # "openai_compat=<base_url>". Empty = browse-only.
    allow_providers: list[str] = field(default_factory=list)
    caps: list[str] = field(default_factory=list)       # chat-capability ceiling: subset of web, mcp
    mcp_servers: list[str] | None = None                # D-032: only these MCP servers (None = all)
    command_groups: list[str] = field(default_factory=list)   # D-035: read-only command groups allowed (none by default)
    run_dir: Path | None = None
    max_entries: int = 1_000_000                      # scan budget per indexing run
    scan_seconds: float = 1200

    def __post_init__(self):
        self.roots = [Path(r).expanduser().resolve() for r in self.roots]
        self.caps = [c for c in self.caps if c in ("web", "mcp")]   # shell is never allowed remotely
        if not self.roots:
            raise RemoteError("No source folder configured",
                              "Start the remote backend with at least one --root.", kind="config")

    # ---- sources
    def check_source(self, source: str) -> Path:
        """A codebase on a remote backend: an existing folder under one of the roots."""
        src = (source or "").strip()
        if "://" in src or src.startswith("git@"):
            raise RemoteError("Cloning is off on remote connections",
                              "Use a folder that already exists on the dev machine, under: "
                              + ", ".join(map(str, self.roots)), kind="source")
        p = Path(src).expanduser()
        if not p.is_absolute():
            raise RemoteError("Use an absolute folder path", src, kind="source")
        if ".." in p.parts:
            raise RemoteError("Paths with '..' aren't allowed", src, kind="source")
        # Symlinked paths (e.g. ~/checkout -> /data/users/me/checkout) are resolved to the real
        # folder, which is what gets checked, indexed and stored (D-035): the same codebase
        # reached through a link and through its real path is one codebase.
        real = p.resolve()
        shown = src if str(real) == str(p) else f"{src} (really {real})"
        if not real.is_dir():
            raise RemoteError("Folder not found on the dev machine", shown, kind="source")
        if not any(real == r or r in real.parents for r in self.roots):
            raise RemoteError("Folder is outside the approved source folders",
                              f"{shown} isn't under the approved folders: " + ", ".join(map(str, self.roots))
                              + ". Change them in Settings → Connections on the Mac.", kind="source")
        return real

    # ---- providers
    def provider_id(self, kind: str, plugin: str | None, base_url: str | None) -> str:
        if kind == "plugin":
            return f"plugin:{plugin}"
        if kind == "openai_compat":
            return f"openai_compat={(base_url or '').rstrip('/')}"
        return kind

    def check_provider(self, kind: str, plugin: str | None, base_url: str | None, api_key: str | None) -> None:
        if api_key:
            raise RemoteError("API keys from the Mac aren't sent to the dev machine",
                              "Set the key in the dev machine's environment instead.", kind="provider")
        pid = self.provider_id(kind, plugin, base_url)
        if pid not in self.allow_providers:
            raise RemoteError("This AI provider isn't approved for this connection",
                              (f"Approved: {', '.join(self.allow_providers)}." if self.allow_providers
                               else "No provider is approved, so this connection is browse-only.")
                              + " Change it in Settings → Connections on the Mac.", kind="provider")

    def preset_allowed(self, preset: dict) -> bool:
        kind = preset.get("kind")
        if kind == "plugin":
            return f"plugin:{preset.get('plugin')}" in self.allow_providers
        return self.provider_id(kind, preset.get("plugin"), preset.get("base_url")) in self.allow_providers

    def describe(self) -> dict:
        return {"roots": [str(r) for r in self.roots], "providers": list(self.allow_providers),
                "caps": list(self.caps), "mcp_servers": self.mcp_servers, "command_groups": list(self.command_groups),
                "browse_only": not self.allow_providers}
