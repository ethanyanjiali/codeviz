# Remote dev boxes

Some codebases are best read where they already live: a Chromium- or LLVM-sized checkout on a cloud
VM, a repo on a virtual filesystem such as VFS for Git, or anything you'd rather not pull
to a laptop. Codeviz can run its backend on such a box over SSH and show it in a window on your Mac.

What runs where:

| On the dev box | On the Mac |
|---|---|
| Indexing, code browser, search, diagrams, chat; the AI provider (with the box's own sign-in) | The window; the list of connections |
| Data: `~/.codeviz/data` (indexes, diagrams, chats) | Nothing from the box is stored — the window uses an in-memory session |

## Requirements

- SSH access that works non-interactively (keys or agent): `ssh devbox true` must succeed in Terminal.
- The box's host key is already trusted (run `ssh devbox` once and confirm it, or use your SSH CA).
- Linux x86_64 or aarch64 with Python 3.13+ (`python3.14`, `python3.13` or `python3`).
- An AI tool on the box if you want diagrams and chat (e.g. the `claude` or `codex` CLI, signed in).
  Without one, a connection is **browse only** (code browser and search still work).

The box needs **no package index**: the Mac builds Codeviz's Python packages for the box's
platform from the lockfile (with hashes) and copies them over SSH. Only the Mac downloads packages
(from PyPI, or from the index in `UV_INDEX_URL` — e.g. a devpi or Artifactory proxy).

## Add a box

Settings → **Connections** (desktop app):

- **SSH host** — an alias from `~/.ssh/config`, a hostname, or `user@host`.
- **Source folders** — absolute paths on the box (`/…` or `~/…`). Codeviz can only open and read
  codebases inside these.
- **AI providers approved for this code** — ids the box may use: `claude_code`, `codex_cli`,
  `antigravity_cli`, `grok_cli`, `anthropic` (key from the box's environment), `plugin:<id>`,
  `openai_compat=<base URL>`. Anything else is refused by the box. None ⇒ browse only.
- **Chat agent may use** — web and/or the box's MCP servers. Shell is never allowed remotely.

**Connect** opens a new window for the box. Add a codebase there by its folder path on the box.

## What happens on connect

1. `uname`/Python probe over SSH.
2. Package bundle for that platform + Python (built once on the Mac, cached) → copied to
   `~/.codeviz/bundles/<sha256>/` and checksum-verified on the box before unpacking.
3. A fresh random token → `~/.codeviz/run/token` (mode 0600), sent through SSH stdin.
4. The backend is reused if it's healthy and was started with the same bundle and settings;
   otherwise it's (re)started: `python3 -s -m codeviz serve --remote --port 0 …`, listening on
   127.0.0.1 only, logging to `~/.codeviz/run/backend.log`, port in `~/.codeviz/run/server.json`.
5. `ssh -N -L 127.0.0.1:<local>:127.0.0.1:<remote>`; the app checks `/api/health` (protocol
   `codeviz-remote` v1 + features) and opens the window.

If the tunnel drops (sleep, network), the window shows "Reconnecting…" and the app reconnects with a
new token. Closing the window closes the tunnel; the backend keeps running on the box so long jobs
finish. If the backend itself restarted, jobs that were running are reported as stopped (finished
results are kept).

## Security model

- Host keys are verified by your SSH (`StrictHostKeyChecking=yes`, `BatchMode=yes`); Codeviz never
  accepts a new host key and never derives a host from a pasted link.
- Both ends bind 127.0.0.1. Every request except `/api/health` needs the per-launch token, sent as a
  header by the app; it never appears in URLs, process arguments or logs.
- Codebases must be inside the configured source folders; file reads reject absolute paths, `..` and
  symlinks; git cloning is off; nothing is written to source folders.
- Only approved providers run; API keys typed on the Mac are never sent to the box.
- The HTTP access log is off in remote mode.

## Limits and budgets

Indexing stops after 1,000,000 directory entries or 20 minutes and suggests narrower folders; you
can cancel it from the progress line. Text search stops after 15 s or 200 hits.

## Run it by hand (debugging)

```sh
# on the box, from an installed bundle
cd ~/.codeviz/bundles/<sha256>
CODEVIZ_HOME=~/.codeviz/data PYTHONPATH=site:src python3 -s -m codeviz serve --remote \
  --token-file ~/.codeviz/run/token --root ~/src/llvm-project --allow-provider claude_code
```
