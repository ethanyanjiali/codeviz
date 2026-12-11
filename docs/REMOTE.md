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

- SSH access with keys, an agent or an SSH certificate: `ssh devbox true` must succeed in Terminal.
  Boxes that ask for a **passcode or second factor** after the key/certificate are fine (see
  "Signing in" below); plain passwords instead of keys aren't supported.
- The box's host key is already trusted (run `ssh devbox` once and confirm it, or use your SSH CA).
- Linux x86_64 or aarch64 with Python 3.13+ (`python3.14`, `python3.13` or `python3`).
- An AI tool on the box if you want diagrams and chat (e.g. the `claude` or `codex` CLI, signed in).
  Without one, a connection is **browse only** (code browser and search still work).

The box needs **no package index**: the Mac builds Codeviz's Python packages for the box's
platform from the lockfile (with hashes) and copies them over SSH. Only the Mac downloads packages:
from PyPI, or from a private index such as a devpi or Artifactory proxy. For a private index, set
`UV_INDEX_URL` (and `SSL_CLIENT_CERT=/path/to/client.pem` if the index requires a client
certificate, `SSL_CERT_FILE` for a custom CA, `HTTPS_PROXY` for a proxy) in your shell profile;
the desktop app reads these from your login shell when it builds the bundle, since apps started
from Finder don't inherit the shell's environment.

Installing Codeviz *directly* on a box from a private index (instead of letting the app copy it)
works too; its dependency floors are kept low enough for slightly older mirrors (e.g. FastAPI
0.165.2+).

## Add a box

Settings → **Connections** (desktop app):

- **SSH host** — an alias from `~/.ssh/config`, a hostname, or `user@host`.
- **Source folders** — absolute paths on the box (`/…` or `~/…`). Codeviz can only open and read
  codebases inside these.
- **AI providers approved for this code** — ids the box may use: `claude_code`, `codex_cli`,
  `antigravity_cli`, `grok_cli`, `anthropic` (key from the box's environment), `plugin:<id>`,
  `openai_compat=<base URL>`. Anything else is refused by the box. None ⇒ browse only.
- **Chat agent may use** — web and/or the box's MCP servers. Shell is never allowed remotely.
- **Only these MCP servers** — optional, comma-separated server names (as `claude mcp list` /
  `codex mcp list` print them on the box). Empty = all of the box CLI's servers. Use it to allow
  read-only servers such as docs or code search while servers that change things stay off. In the
  box's window, Settings → Model → Chat agent then shows the box's servers and lets you narrow
  further. Providers that can't limit servers get no MCP when a list applies (D-032).

**Connect** adds the box to the main window (D-035): its codebases appear in the codebase menu
under the box's name, next to this Mac's. Add one with **Add** → pick the box in the "where" menu →
its folder path on the box. Each machine has its own Model / Chat agent choice (Settings → Model →
Machine). **Own window** opens the box in a separate window instead, the way 0.8 did.

Managing boxes (Settings → Connections): edit any field (saving restarts a connected box's backend
when folders, providers or permissions change, so narrowing takes effect at once; the card shows
what the box allows right now), Connect / Disconnect / Sign in again, Duplicate (for the next box),
Remove (optionally stopping Codeviz on the box and deleting `~/.codeviz` there), Export / Import (no
secrets). One connection per host.

- **Read-only command groups** — optional ids of command groups the box's plugin declares (e.g. a
  CLI that searches internal docs). The chat agent may run only those command prefixes; full shell
  stays off. None by default.

Deep links name the machine: `codeviz://open?source=<folder on the box>&backend=<host>` (or
`--backend <host>`); the app connects first if needed.

## Comparison chat reads the box's code

A comparison made on your Mac can include codebases on a box. The matrix is built from the box's
saved diagram (a snapshot). When you ask the comparison chat a question, though, it reads the box's
real code through the connection when the box is **connected** and either **"Let tools on this Mac
query this box"** is on for it (Settings → Connections) or you **allowed this comparison** to read
that codebase (D-044). The chat panel shows each codebase's source access before you ask, with the
fix when one is needed: *Allow comparison chat* (read-only: search, folder listing, symbols, file
reads, for that codebase and comparison only; revocable), *Connect*, *Re-link connection* (the
connection was removed and re-added) or *Switch provider*. Each answer then shows what actually
happened per codebase: read on the dev box, available but not read, read failed, or not read. This
works with API providers, Claude Code and Codex (D-043).

## Comparing with code from your Mac

Comparisons (D-034) run where the code is, so every compared codebase must be on the box. If one
of them only exists on your Mac — typically the open-source upstream of an out-of-tree variant
that lives on the box, when the box can't reach public Git hosts — open **Compare** in the box's
window and use **Copy a codebase from this Mac…**:

- Copies the files of a codebase already in Codeviz on the Mac: for a git checkout the tracked and
  untracked-but-not-ignored files (no `.git`, no build output), plus `.codeviz-source.json` with
  its name, origin URL (credentials removed) and revision.
- Streams them over the existing SSH connection into `~/.codeviz/imports/<name>-<id>` on the box,
  which is always an approved source folder; copying again replaces the earlier copy in place.
  Limit: 1 GB packed.
- Copies only go from the Mac to the box. Nothing from the box is stored on the Mac.

## Signing in

All of Codeviz's SSH calls to a box share **one sign-in**: the app runs ssh with its own control
connection (`ControlMaster=auto`, `ControlPath=~/.codeviz/ssh/%C` — a short path, because macOS
limits socket paths to about 104 characters — `ControlPersist=8h`), so you don't need to change
`~/.ssh/config`.

If the box asks for a **passcode or second factor** after your key/certificate (ssh reports
`keyboard-interactive` or "partial success"), Codeviz opens **Terminal** with
`ssh -o ControlMaster=yes … -f -N <host>`. Enter the passcode there; once `ssh -O check` succeeds
Codeviz continues by itself. The sign-in then lasts until the control connection has been idle for
8 hours. Reconnects (sleep, network change) go through the same flow, so a dropped connection turns
into a sign-in prompt; if you don't finish it, the box's window offers **Sign in again**.

SSH problems get their own error cards: *passcode or second factor needed*, *key or certificate
rejected*, *host key not trusted*, *unknown host*, *can't reach the box*.

## What happens on connect

1. `uname`/Python probe over SSH.
2. Package bundle for that platform + Python (built once on the Mac, cached) → copied to
   `~/.codeviz/bundles/<sha256>/` and checksum-verified on the box before unpacking.
3. A fresh random token → `~/.codeviz/run/token` (mode 0600), sent through SSH stdin.
4. The backend is reused if it's healthy and was started with the same bundle and settings;
   otherwise it's (re)started: `python3 -s -m codeviz serve --remote --port 0 …`, listening on
   127.0.0.1 only, logging to `~/.codeviz/run/backend.log`, port in `~/.codeviz/run/server.json`.
5. A port forward `127.0.0.1:<local> → 127.0.0.1:<remote>` on the shared control connection
   (`ssh -O forward -L …`); the app checks `/api/health` (protocol `codeviz-remote` v1 + features)
   and opens the window.

If the control connection drops (sleep, network, 8 hours idle), the window shows "Reconnecting…" and
the app reconnects with a new token (signing in again if the box needs it). Closing the window closes the tunnel; the backend keeps running on the box so long jobs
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
can cancel it from the progress line. Text search stops after 15 s or 200 hits. Ignore files *above*
the codebase folder (common in monorepo checkouts) don't hide its files from search; if ripgrep
finds nothing or fails, a smaller codebase is re-scanned file by file.

## Run it by hand (debugging)

```sh
# on the box, from an installed bundle
cd ~/.codeviz/bundles/<sha256>
CODEVIZ_HOME=~/.codeviz/data PYTHONPATH=site:src python3 -s -m codeviz serve --remote \
  --token-file ~/.codeviz/run/token --root ~/src/llvm-project --allow-provider claude_code \
  --caps mcp --mcp-server docs-search
```

`CODEVIZ_HOME` decides where the backend keeps its data **and looks for plugins**
(`$CODEVIZ_HOME/plugins`). The app sets it to `~/.codeviz/data`, which is also the default for
`codeviz serve --remote`. A plain local-mode backend (`codeviz --port 8765`) instead uses the folder
it was started from (`./plugins`, `./.codeviz-data`), so plugins installed in
`~/.codeviz/data/plugins/` won't be found there unless you set `CODEVIZ_HOME=~/.codeviz/data`.
