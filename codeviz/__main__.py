"""Command line entry point.

    uv run codeviz [serve] [--port 8765] [--host 127.0.0.1]   start the web backend + UI
    codeviz serve --remote --token-file F --root DIR [--root DIR…] [--allow-provider P…]
        [--caps web,mcp] [--mcp-server NAME…] [--command-group ID…] [--run-dir D] [--port 0]
        remote mode on a dev box (D-030): loopback only, token on every request, sources
        confined to the roots, approved providers only. Writes <run-dir>/server.json (0600).
    uv run codeviz mcp
        MCP server on stdio for other assistants (D-038): codebases, overviews, components,
        questions answered from the code, search / read / symbols.
    uv run codeviz open <path-or-git-url> [--path LEVEL] [--select PART]
        open a codebase in the Codeviz desktop app (via the codeviz:// URL scheme); if the app
        isn't installed, start/reuse a local server and open the browser instead.

See docs/INTEGRATION.md for how third-party apps can drive Codeviz.
"""

import argparse
import os
import subprocess
import sys
import urllib.parse
from pathlib import Path


def open_url(source: str, path: str = "", select: str = "") -> str:
    q = {"source": source}
    if path:
        q["path"] = path
    if select:
        q["sel"] = select
    return "codeviz://open?" + urllib.parse.urlencode(q)


def app_installed() -> bool:
    return any(Path(p).exists() for p in ("/Applications/Codeviz.app",
                                          os.path.expanduser("~/Applications/Codeviz.app")))


def cmd_open(args) -> int:
    src = args.source
    if "://" not in src and not src.startswith("git@"):
        src = str(Path(src).expanduser().resolve())
    if sys.platform == "darwin" and app_installed():
        return subprocess.call(["open", open_url(src, args.path, args.select)])
    # Fallback: web UI in the browser.
    import webbrowser
    q = {"open": src, **({"path": args.path} if args.path else {}), **({"sel": args.select} if args.select else {})}
    url = f"http://{args.host}:{args.port}/#" + urllib.parse.urlencode(q)
    print(f"Codeviz desktop app not found; open {url} (start the server with `uv run codeviz` if needed)")
    webbrowser.open(url)
    return 0


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def write_private(path: Path, text: str) -> None:
    """Write a file only the owner can read (created 0600; replaced atomically)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def cmd_serve(args) -> int:
    import uvicorn
    if not args.remote:
        print(f"codeviz: open http://{args.host}:{args.port}")
        uvicorn.run("codeviz.server:app", host=args.host, port=args.port)
        return 0
    return serve_remote(args)


def serve_remote(args) -> int:
    """Remote mode (D-030). Binds loopback itself (port 0 = any free port), then records the port
    in server.json for the Mac to read over SSH."""
    import json
    import socket
    import time

    import uvicorn

    from .jobs import JobManager
    from .llm.plugins import default_plugin_dirs
    from .remote import PROTOCOL, RemoteConfig
    from .server import create_app
    from .settings import AppSettings
    from .store import Store

    if args.host not in LOOPBACK:
        print("codeviz: remote mode only listens on 127.0.0.1 (use an SSH tunnel)", file=sys.stderr)
        return 2
    run_dir = Path(args.run_dir).expanduser()
    home = Path(os.environ.get("CODEVIZ_HOME", Path.home() / ".codeviz" / "data")).expanduser()
    cfg = RemoteConfig(token_file=Path(args.token_file).expanduser(), roots=args.root,
                       allow_providers=args.allow_provider or [],
                       caps=[c for c in (args.caps or "").split(",") if c], run_dir=run_dir,
                       mcp_servers=args.mcp_server or None, command_groups=args.command_group or [])
    settings = AppSettings(home)
    app = create_app(Store(settings.data_dir), JobManager(), home / "repos",
                     plugin_dirs=default_plugin_dirs(home), settings=settings, remote=cfg)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", args.port))
    port = sock.getsockname()[1]
    write_private(run_dir / "server.json", json.dumps({
        "pid": os.getpid(), "port": port, "protocol": PROTOCOL, "bundle": os.environ.get("CODEVIZ_BUNDLE", ""),
        "started": time.time(), "data": str(home)}))
    print(f"codeviz: remote backend on 127.0.0.1:{port} (pid {os.getpid()})", flush=True)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))   # no paths in logs
    try:
        server.run(sockets=[sock])
    finally:
        try:
            info = json.loads((run_dir / "server.json").read_text())
            if info.get("pid") == os.getpid():
                (run_dir / "server.json").unlink()
        except (OSError, ValueError):
            pass
    return 0


def main() -> None:
    from .sources import repair_git_config_env
    repair_git_config_env(os.environ)        # D-039: incomplete inherited git settings break every git call
    ap = argparse.ArgumentParser(prog="codeviz", description="Codebase visualizer")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    sub = ap.add_subparsers(dest="cmd")
    sp = sub.add_parser("serve", help="start the web backend + UI (default)")
    sp.add_argument("--remote", action="store_true", help="remote mode on a dev box (see docs/REMOTE.md)")
    sp.add_argument("--token-file", default="~/.codeviz/run/token")
    sp.add_argument("--root", action="append", default=[], help="folder codebases must live under (repeatable)")
    sp.add_argument("--allow-provider", action="append", default=[], help="approved AI provider id (repeatable)")
    sp.add_argument("--caps", default="", help="chat capabilities allowed here: web,mcp (never shell)")
    sp.add_argument("--mcp-server", action="append", default=[],
                    help="MCP server the chat agent may use (repeatable; none given = all of the CLI's servers)")
    sp.add_argument("--command-group", action="append", default=[],
                    help="read-only command group (declared by a plugin) the chat agent may use (repeatable)")
    sp.add_argument("--run-dir", default="~/.codeviz/run")
    sp.add_argument("--port", dest="sport", type=int, default=None)
    sp.add_argument("--host", dest="shost", default=None)
    op = sub.add_parser("open", help="open a codebase in the Codeviz app")
    op.add_argument("source", help="local path or git URL")
    op.add_argument("--path", default="", help="diagram level to show, e.g. 'scheduler'")
    op.add_argument("--select", default="", help="part id to select on that level")
    sub.add_parser("mcp", help="MCP server (stdio) so other assistants can ask Codeviz about codebases (docs/INTEGRATION.md)")
    args = ap.parse_args()
    if args.cmd == "mcp":
        from .mcp_server import main as mcp_main
        sys.exit(mcp_main())
    if args.cmd in (None, "serve"):
        args.remote = getattr(args, "remote", False)
        if getattr(args, "sport", None) is not None:
            args.port = args.sport
        elif args.remote:
            args.port = 0
        if getattr(args, "shost", None):
            args.host = args.shost
    sys.exit(cmd_open(args) if args.cmd == "open" else cmd_serve(args))


if __name__ == "__main__":
    main()
