# Plan 0.8 — Remote dev machines (and huge repos)

Status: **Phase 1 implemented (D-030), awaiting the test ladder on a real box.** Revised after review: keep the phase order, ship Phase 1 against a
single-user remote dev box first, defer the source-snapshot plugin and Phase 3 routing until the remote
path works.

## Problem
Some repos are too big to pull to a laptop and are best read where they already live — e.g. a
Chromium- or LLVM-sized checkout on a cloud VM, possibly on a virtual filesystem such as VFS for Git. Typical setup: a single-user, always-on remote dev box (a cloud VM, a Codespace-style
workstation) reachable over SSH. An AI agent may be installed there, possibly with limited access
(e.g. no web, no MCP servers, no shell).

## Data boundary (what crosses to the Mac)
"Nothing is copied" really means: **no local clone and no persistent source mirror on the Mac.**
- *Transient, in memory only:* what the window renders — file views, search excerpts, diagram text,
  explanations, chat messages. The remote window uses an in-memory browser session (no disk cache).
- *Stored on the dev machine only:* the index, diagrams, code guides, chats (`~/.codeviz/data`).
- *Stored on the Mac:* the connection list (host alias, folders, approved providers). No source, no
  tokens, no credentials. Remote data never goes to the Mac's data folder (so never to iCloud) and
  there is no export.
- Diagnostics (desktop.log, backend log) never contain tokens or source text; the backend's HTTP
  access log is off in remote mode.

## Phase 1 — remote backend (AI on the dev machine)
- **Explicit host enrollment.** The user adds an SSH host (an alias from their SSH config) in
  Settings → Connections. Codeviz never derives a host or command from a pasted URL. System `ssh`
  with `BatchMode=yes` and `StrictHostKeyChecking=yes` — host keys/certificates are verified, never
  auto-accepted (unknown host → "connect once in Terminal first").
- **Loopback only on both ends.** Backend binds 127.0.0.1 on the dev machine (refuses anything else
  in remote mode); the forward binds 127.0.0.1 on the Mac.
- **Per-launch token** on every request except `/api/health`. The Mac writes it to a 0600 file on the
  dev machine through SSH stdin; the backend re-reads it when it changes, so reconnecting rotates it
  without killing running jobs. The Electron window adds it as a header; it never appears in a URL,
  argv, or log.
- **Protocol version ≠ app version.** `/api/health` reports `protocol: {name: "codeviz-remote",
  version}` and `features`. The app checks both at connect and shows a clear mismatch error.
- **Explicit server-side source roots** (`--root`, set at enrollment). Codebases must live under a
  root; browse, search and file reads are confined to the selected codebase folder. Absolute paths,
  `..`, symlinks and writes are rejected; git cloning is off in remote mode.
- **Approved providers only** (`--allow-provider`, set at enrollment): the backend rejects others,
  never accepts API keys from the Mac, and forces chat shell off. No approved provider ⇒ browse-only
  (code browser + search work; diagrams/chat are disabled with an explanation).
- **Isolated install, no GitHub, no package index needed** (works on boxes that only see a private
  index such as devpi or Artifactory, or none at all). The Mac builds a bundle — backend source + its
  locked dependencies for the dev machine's platform/Python (`uv pip install --target
  --python-platform … --require-hashes` from the lockfile) — pushes it over SSH into
  `~/.codeviz/bundles/<sha256>/`, and the dev machine verifies the checksum before unpacking. Runs
  with the system `python3 -s` and `PYTHONPATH`; no venv activation, no system Python changes.
- **Revision-aware index identity.** The index records the VCS revision (git / Sapling / Mercurial,
  with timeouts); diagrams record the revision they were made at and the UI marks them if the code
  moved on. Walks are budgeted (file count + time); over budget ⇒ "folder too large, pick a
  subfolder". Search has a timeout and result cap. Indexing can be cancelled.
- **Lifecycle.** `~/.codeviz/run/{server.json, backend.log, token}` (0600). Reuse a healthy backend
  of the same bundle; replace stale ones (dead pid, other bundle). Port 0 + `server.json` avoids port
  conflicts. The tunnel is monitored and re-established after sleep or a drop. Jobs are in memory:
  results are saved as they finish; after a backend restart the UI says the job was lost (vs.
  "reconnecting").
- **Test ladder** (on the dev machine): baseline `uname -sm`, Python, SSH + loopback forward; a
  synthetic repo; then a small real project; then a large one (Chromium/LLVM-sized) — measuring time to
  first browse and first search, and confirming rendered output is the only source data returned.

## Phase 2 — AI on the Mac, code via narrow MCP (after Phase 1 works)
- Decide the transport first: dev → Mac needs a reverse channel (`ssh -R`, a back-channel over the
  existing connection, or Mac polling); verify the SSH setup allows it.
- The Mac orchestrates provider calls; the dev machine exposes a narrow MCP only: `list_dir`,
  `read_file`, scoped `search` — session root, byte caps, cancel, no shell or writes, server-side
  path checks.
- Providers drop local `workdir` assumptions (Mac CLIs can't use the dev checkout as cwd).
- Gate providers by data approval (public APIs need explicit approval per connection); browse-only
  when none is approved. Never expose Mac credentials to the dev machine.

## Phase 3 — agent declarations (after two execution paths exist)
Versioned declarations (host, provider, operations, repo-tool access, data policy) enforced on both
sides. Test a dev-local approved agent first — it may beat the Mac bridge.

## Later
Folder-scoped sparse git clones for `/tree/<branch>/<dir>` links; `codeviz-source/1` plugins;
optional `compare` between revisions.

## Backward compatibility (D-027)
Local mode stays the default and unchanged; existing data, providers and plugins work as before.
