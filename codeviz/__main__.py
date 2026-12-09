"""Command line entry point.

    uv run codeviz [serve] [--port 8765] [--host 127.0.0.1]   start the web backend + UI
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


def cmd_serve(args) -> int:
    import uvicorn
    print(f"codeviz: open http://{args.host}:{args.port}")
    uvicorn.run("codeviz.server:app", host=args.host, port=args.port)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="codeviz", description="Codebase visualizer")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="start the web backend + UI (default)")
    op = sub.add_parser("open", help="open a codebase in the Codeviz app")
    op.add_argument("source", help="local path or git URL")
    op.add_argument("--path", default="", help="diagram level to show, e.g. 'scheduler'")
    op.add_argument("--select", default="", help="part id to select on that level")
    args = ap.parse_args()
    sys.exit(cmd_open(args) if args.cmd == "open" else cmd_serve(args))


if __name__ == "__main__":
    main()
