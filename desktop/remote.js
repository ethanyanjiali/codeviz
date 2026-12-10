// Remote connections (PLAN-0.8 Phase 1, D-030): run the Codeviz backend on a remote dev box over
// SSH and show it in a window on the Mac.
//
// Everything here goes through the system `ssh` (the user's config, keys, agent, certificates).
// Host keys are always verified (StrictHostKeyChecking=yes, BatchMode=yes): an unknown host fails
// with "connect once in Terminal first" instead of being accepted silently.
//
// Shared sign-in (D-032): every ssh call runs over one app-managed control connection
// (ControlMaster=auto, ControlPath=<short app dir>/%C, ControlPersist=8h), so the user signs in at
// most once per 8 hours. Boxes that ask for a passcode or second factor after the key/certificate
// (keyboard-interactive) can't be signed into with BatchMode; for those the app opens Terminal
// with `ssh -o ControlMaster=yes … -fN <host>`, waits until `ssh -O check` succeeds and continues.
// Reconnects go through the same path, so a dropped connection becomes a sign-in prompt, not an
// error. With multiplexing the tunnel is a forward on the control connection (`-O forward`), not a
// long-running `ssh -N` process (a multiplexed `ssh -N -L` exits at once).
//
// Steps of a connect:
//   probe      uname/python on the box
//   bundle     backend source + locked deps for the box's platform/Python, built on the Mac with
//              the bundled uv from uv.lock (--require-hashes) and cached; no index needed on the box
//   install    streamed over SSH into ~/.codeviz/bundles/<sha256>/, checksum verified on the box
//   token      fresh random token written to ~/.codeviz/run/token (0600) through SSH stdin
//   backend    reuse a healthy one of the same bundle+config, else (re)start it (port 0, loopback)
//   tunnel     ssh -N -L 127.0.0.1:<local>:127.0.0.1:<remote>
//   check      /api/health protocol + features
// The module takes its process helpers as arguments so tests can drive it with fakes.
"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const PROTOCOL = { name: "codeviz-remote", version: 1 };
const REQUIRED_FEATURES = ["token-auth", "source-roots", "provider-allowlist"];
const SSH_OPTS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15"];
const REMOTE_HOME = "~/.codeviz";
// Codebases copied from the Mac (D-034) live here on the box; always an approved source folder.
const IMPORTS = `${REMOTE_HOME}/imports`;
const IMPORT_MAX_BYTES = 1024 * 1024 * 1024;
const CONTROL_PERSIST = "8h";
const SIGN_IN_WAIT_MS = 5 * 60 * 1000;
const MUX_CHECK_MS = 5000;

class RemoteError extends Error {
  constructor(title, hint = "", detail = "", kind = "") { super(title); this.title = title; this.hint = hint; this.detail = detail; this.kind = kind; }
}

// Options for every non-interactive ssh call. With a control path, calls share one sign-in.
function sshOpts(controlPath) {
  return controlPath
    ? [...SSH_OPTS, "-o", "ControlMaster=auto", "-o", `ControlPath=${controlPath}`, "-o", `ControlPersist=${CONTROL_PERSIST}`]
    : [...SSH_OPTS];
}

// The interactive sign-in run in Terminal: becomes the control connection, then goes to the
// background (-f) once signed in. No BatchMode (it may prompt), host keys still strictly checked.
function signInArgs(host, controlPath) {
  return ["-o", "ControlMaster=yes", "-o", `ControlPath=${controlPath}`, "-o", `ControlPersist=${CONTROL_PERSIST}`,
    "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=30", "-f", "-N", "--", validateHost(host)];
}

// A Terminal `.command` script for signInArgs; deletes itself when done.
function signInScript(sshPath, host, controlPath) {
  const h = validateHost(host);
  return ["#!/bin/sh",
    `echo "Codeviz: signing in to ${h}. Enter your passcode or approve the second factor when asked."`,
    `if ${shQuote(sshPath)} ${signInArgs(h, controlPath).map(shQuote).join(" ")}; then`,
    `  echo; echo "Signed in. Codeviz continues on its own; you can close this window."`,
    "else",
    `  echo; echo "Sign-in failed. Try Connect again in Codeviz."`,
    "fi",
    'rm -f -- "$0"', ""].join("\n");
}

// An SSH host as the user names it: an alias from ~/.ssh/config, host, or user@host. Never starts
// with "-" (no option injection) and has no shell characters.
function validateHost(host) {
  const h = String(host || "").trim();
  if (!/^[A-Za-z0-9_][A-Za-z0-9._@-]{0,252}$/.test(h)) throw new RemoteError("Not a valid SSH host", "Use an alias from your SSH config, a hostname, or user@host.");
  return h;
}

const shQuote = (s) => `'${String(s).replace(/'/g, `'\\''`)}'`;

function validateConnection(c) {
  const out = {
    id: String(c.id || crypto.randomBytes(6).toString("hex")).replace(/[^a-z0-9-]/gi, "").slice(0, 32),
    name: String(c.name || c.host || "").trim().slice(0, 60),
    host: validateHost(c.host),
    roots: (c.roots || []).map((r) => String(r).trim()).filter(Boolean),
    providers: (c.providers || []).map((p) => String(p).trim()).filter(Boolean),
    caps: (c.caps || []).filter((x) => x === "web" || x === "mcp"),
    // D-032: MCP servers the chat agent may use on the box; empty = all of the box CLI's servers.
    mcp_servers: [...new Set((c.mcp_servers || []).map((x) => String(x).trim()).filter(Boolean))].slice(0, 50),
    // D-035: read-only command groups (declared by a plugin on the box) the chat agent may use.
    command_groups: [...new Set((c.command_groups || []).map((x) => String(x).trim()).filter(Boolean))].slice(0, 20),
    python: String(c.python || "").trim(),
    // D-038: let tools on this Mac (MCP clients, a knowledge app) query this box's codebases.
    share_with_tools: !!c.share_with_tools,
  };
  for (const m of out.mcp_servers) if (!/^[A-Za-z0-9_][A-Za-z0-9 ._:@-]{0,99}$/.test(m)) throw new RemoteError("Not a valid MCP server name", m);
  for (const g of out.command_groups) if (!/^[a-z0-9][a-z0-9_-]{0,40}$/.test(g)) throw new RemoteError("Not a valid command group id", g);
  if (!out.roots.length) throw new RemoteError("Add at least one source folder", "The folder(s) on the dev box that Codeviz may read, e.g. ~/src/llvm-project.");
  for (const r of out.roots) {
    if (!(r.startsWith("/") || r.startsWith("~/")) || r.split("/").includes("..") || /[\n\r\0]/.test(r))
      throw new RemoteError("Source folders must be absolute paths", `"${r}" — use /path or ~/path, without "..".`);
  }
  for (const p of out.providers) if (!/^[A-Za-z0-9_:.=\/-]{2,200}$/.test(p)) throw new RemoteError("Not a valid provider id", p);
  if (out.python && !/^[A-Za-z0-9_./-]+$/.test(out.python)) throw new RemoteError("Not a valid Python path", out.python);
  return out;
}

// What a failed ssh means, in words (stderr is kept as detail). `kind` lets callers react:
// host_key | second_factor | key_rejected | unknown_host | unreachable | failed.
function explainSsh(stderr, host) {
  const s = String(stderr || "");
  if (/Host key verification failed|No .* host key is known|REMOTE HOST IDENTIFICATION HAS CHANGED/i.test(s))
    return new RemoteError("The dev box's host key isn't trusted",
      `Run \`ssh ${host}\` once in Terminal and confirm the host key (or install your organization's SSH certificate authority). Codeviz never accepts host keys on its own.`, s, "host_key");
  const denied = /Permission denied \(([^)]*)\)/i.exec(s);
  const methods = denied ? denied[1].split(",").map((m) => m.trim()) : [];
  if (/partial success/i.test(s) || methods.includes("keyboard-interactive") || methods.includes("password"))
    return new RemoteError("The dev box asks for a passcode or second factor",
      "Codeviz will open Terminal so you can finish signing in; the sign-in is then shared by all of Codeviz's connections to this box for 8 hours.", s, "second_factor");
  if (denied || /Too many authentication failures|no such identity|Permission denied/i.test(s))
    return new RemoteError("Your SSH key or certificate was rejected",
      `Check that \`ssh ${host}\` works in Terminal (key loaded in your agent, certificate not expired).`, s, "key_rejected");
  if (/Could not resolve hostname|Name or service not known|nodename nor servname/i.test(s))
    return new RemoteError("Unknown SSH host", `"${host}" isn't in your SSH config or DNS.`, s, "unknown_host");
  if (/Connection timed out|Operation timed out|No route to host|Connection refused|Network is unreachable/i.test(s))
    return new RemoteError("Can't reach the dev box", "Check the network or VPN, and that the box is running.", s, "unreachable");
  return new RemoteError("SSH command failed", "", s, "failed");
}

// Which wheels to build for the box (manylinux for Linux; macOS for local end-to-end tests).
function platformFor(probe) {
  const os = probe.os.toLowerCase(), arch = probe.arch;
  if (os === "linux" && arch === "x86_64") return "x86_64-manylinux_2_28";
  if (os === "linux" && (arch === "aarch64" || arch === "arm64")) return "aarch64-manylinux_2_28";
  if (os === "darwin" && arch === "arm64") return "aarch64-apple-darwin";
  if (os === "darwin" && arch === "x86_64") return "x86_64-apple-darwin";
  throw new RemoteError("Unsupported dev box", `${probe.os} ${probe.arch} — Codeviz supports Linux x86_64/aarch64.`);
}

const PROBE_SCRIPT = [
  "uname -sm",
  "for p in \"$CODEVIZ_PYTHON\" python3.14 python3.13 python3; do",
  "  [ -n \"$p\" ] || continue; b=$(command -v \"$p\" 2>/dev/null) || continue",
  "  v=$(\"$b\" -c 'import sys;print(\"%d.%d\"%sys.version_info[:2])' 2>/dev/null) || continue",
  "  case \"$v\" in 3.1[3-9]|3.[2-9][0-9]) echo \"PY $b $v\"; break;; esac",
  "done",
  "echo HOME=$HOME",
].join("\n");

function parseProbe(out) {
  const lines = String(out).trim().split("\n");
  const [os, arch] = (lines[0] || "").trim().split(/\s+/);
  const py = lines.find((l) => l.startsWith("PY "));
  const home = (lines.find((l) => l.startsWith("HOME=")) || "").slice(5);
  if (!py) throw new RemoteError("No Python 3.13+ on the dev box", "Codeviz needs python3.13 or newer on the box (it brings its own packages). Set the Python path in the connection if it's not on PATH.");
  const [, bin, version] = py.split(" ");
  return { os, arch, python: bin, pythonVersion: version, home };
}

// A launch config hash: a running backend is reused only if it was started with the same bundle
// and the same roots/providers/caps.
function launchId(sha, conn) {
  return sha.slice(0, 16) + "-" + crypto.createHash("sha256")
    .update(JSON.stringify([conn.roots, conn.providers, conn.caps, ...(conn.mcp_servers?.length ? [conn.mcp_servers] : []), "imports-1",
      ...(conn.command_groups?.length ? [conn.command_groups] : [])])).digest("hex").slice(0, 12);
}

function backendScript({ sha, conn, python, launch }) {
  const R = `${REMOTE_HOME}/run`;
  const args = ["-s", "-m", "codeviz", "serve", "--remote", "--port", "0",
    "--token-file", `${R}/token`, "--run-dir", `${R}`,
    ...conn.roots.flatMap((r) => ["--root", r]), "--root", `${IMPORTS}`,
    ...conn.providers.flatMap((p) => ["--allow-provider", p]),
    ...(conn.caps.length ? ["--caps", conn.caps.join(",")] : []),
    ...(conn.caps.includes("mcp") ? (conn.mcp_servers || []).flatMap((m) => ["--mcp-server", m]) : []),
    ...(conn.command_groups || []).flatMap((g) => ["--command-group", g])];
  // `~/` paths expand on the box: quote everything except the leading ~/
  const q = (a) => (a.startsWith("~/") ? `~/${shQuote(a.slice(2))}` : shQuote(a));
  return [
    "set -u",
    `R=${R}; S="$R/server.json"; B=${REMOTE_HOME}/bundles/${sha}`,
    `umask 077; mkdir -p "$R" ${IMPORTS} && chmod 700 "$R"`,
    // Reuse: alive pid + same launch id. Stale: kill it (same user, our own process) and start fresh.
    `if [ -f "$S" ]; then`,
    `  info=$(${shQuote(python)} -c 'import json,os,sys
d=json.load(open(sys.argv[1]))
try: os.kill(d["pid"],0); alive=1
except OSError: alive=0
print(d["pid"], alive, d.get("bundle",""), d["port"])' "$S" 2>/dev/null || echo "0 0 - 0")`,
    `  set -- $info`,
    `  if [ "$2" = 1 ] && [ "$3" = ${shQuote(launch)} ]; then cat "$S"; exit 0; fi`,
    `  if [ "$2" = 1 ]; then kill "$1" 2>/dev/null; sleep 1; fi`,
    `  rm -f "$S"`,
    `fi`,
    `cd "$B" || { echo "bundle missing" >&2; exit 3; }`,
    // Detach: setsid where it exists (Linux) plus an ignored SIGHUP, in a subshell. Not `nohup`:
    // macOS's nohup tries to detach from the console and breaks when run from an ssh session.
    `SETSID=$(command -v setsid || true)`,
    `( trap '' HUP; CODEVIZ_HOME=${REMOTE_HOME}/data CODEVIZ_BUNDLE=${shQuote(launch)} PYTHONPATH="$B/site:$B/src" PYTHONNOUSERSITE=1 \\`,
    `  exec $SETSID ${shQuote(python)} ${args.map(q).join(" ")} >> "$R/backend.log" 2>&1 < /dev/null ) &`,
    `for i in $(seq 1 240); do [ -f "$S" ] && { cat "$S"; exit 0; }; sleep 0.5; done`,
    `echo "backend did not start; last log lines:" >&2; tail -n 25 "$R/backend.log" >&2; exit 4`,
  ].join("\n");
}

// Receives a codebase copied from the Mac (a .tar.gz on stdin) into ~/.codeviz/imports/<slug>,
// replacing an earlier copy only once the new one is fully unpacked. Prints the final path.
function importScript(slug) {
  if (!/^[a-z0-9][a-z0-9._-]{0,80}$/.test(slug)) throw new RemoteError("Not a valid codebase name", slug);
  const D = `${IMPORTS}/${slug}`;
  return [
    "set -eu",
    `mkdir -p ${IMPORTS}`,
    `D=${D}; T="$D.part.$$"`,
    'mkdir -p "$T"',
    'if ! tar xzf - -C "$T"; then rm -rf "$T"; echo "unpack failed" >&2; exit 6; fi',
    'if [ -e "$D" ]; then mv "$D" "$D.old.$$"; fi',
    'mv "$T" "$D"',
    'rm -rf "$D.old.$$"',
    'cd "$D" && pwd -P',
  ].join("\n");
}

// Pack a Mac codebase for the box: tracked + untracked-but-not-ignored files when it's a git
// checkout (no .git, no build output), else the folder minus common junk. Adds
// .codeviz-source.json (name, origin, revision) so the box knows what the copy is.
async function packCodebase(repo, runCmd) {
  const src = repo.path;
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "codeviz-copy-"));
  const tgz = path.join(tmp, "codebase.tgz");
  const git = async (...args) => runCmd("git", ["-C", src, ...args], { timeout: 60000 });
  const info = { name: repo.repo_name, copied_from: "mac", copied_at: new Date().toISOString(),
    revision: repo.revision?.id || "", origin: "" };
  const origin = await git("config", "--get", "remote.origin.url");
  if (origin.code === 0) info.origin = origin.stdout.trim().replace(/\/\/[^/@]*@/, "//");   // drop credentials
  fs.writeFileSync(path.join(tmp, ".codeviz-source.json"), JSON.stringify(info, null, 2) + "\n");
  const files = await git("ls-files", "-z", "--cached", "--others", "--exclude-standard");
  const tar = path.join(tmp, "codebase.tar");
  const T = { timeout: 10 * 60 * 1000 };
  let r;
  if (files.code === 0 && files.stdout.length) {
    fs.writeFileSync(path.join(tmp, "files"), files.stdout);
    r = await runCmd("/usr/bin/tar", ["-cf", tar, "-C", src, "--null", "-T", path.join(tmp, "files")], T);
  } else {
    r = await runCmd("/usr/bin/tar", ["-cf", tar, "--exclude", ".git", "--exclude", "node_modules", "--exclude", ".venv",
      "--exclude", "__pycache__", "--exclude", "*.pyc", "-C", src, "."], T);
  }
  // Separate steps: BSD tar applies a later -C to a -T file list too.
  if (!r.code) r = await runCmd("/usr/bin/tar", ["-rf", tar, "-C", tmp, ".codeviz-source.json"], T);
  if (!r.code) r = await runCmd("/usr/bin/gzip", ["-n", tar], T);
  if (r.code) throw new RemoteError("Couldn't pack the codebase", "", r.stderr);
  fs.renameSync(tar + ".gz", tgz);
  return tgz;
}

// Stop Codeviz on the box and delete everything it keeps there (~/.codeviz: bundles, run files,
// data with diagrams/chats, copied codebases). Only after the user confirmed in the UI.
function purgeScript() {
  return [
    "set -u",
    `S=${REMOTE_HOME}/run/server.json`,
    'if [ -f "$S" ]; then pid=$(sed -n \'s/.*"pid": *\\([0-9]*\\).*/\\1/p\' "$S"); [ -n "$pid" ] && kill "$pid" 2>/dev/null; sleep 1; fi',
    `rm -rf ${REMOTE_HOME}`,
    "echo removed",
  ].join("\n");
}

// Add imported connections (from an export file) to `list`: each validated, given a fresh id;
// hosts that already have a connection are skipped (one connection per host).
function mergeConnections(list, incoming) {
  if (!Array.isArray(incoming)) throw new RemoteError("Not a Codeviz connections file", "Expected a list of connections.");
  const out = [...list], added = [], skipped = [];
  for (const raw of incoming) {
    let v;
    try { v = validateConnection({ ...raw, id: undefined }); } catch (e) { skipped.push(`${raw?.host || "?"}: ${e.title || e.message}`); continue; }
    if (out.some((x) => x.host === v.host)) { skipped.push(`${v.host}: already has a connection`); continue; }
    out.push(v); added.push(v.name || v.host);
  }
  return { list: out, added, skipped };
}

function installScript(sha) {
  const D = `${REMOTE_HOME}/bundles/${sha}`;
  return [
    "set -eu",
    `D=${D}`,
    "mkdir -p \"$D\" && cd \"$D\"",
    "cat > b.tgz.part && mv b.tgz.part b.tgz",
    "got=$( (sha256sum b.tgz 2>/dev/null || shasum -a 256 b.tgz) | cut -d' ' -f1)",
    `[ "$got" = ${shQuote(sha)} ] || { echo "checksum mismatch: $got" >&2; rm -f b.tgz; exit 5; }`,
    "tar xzf b.tgz && rm -f b.tgz && touch .ok",
  ].join("\n");
}

// ---------------------------------------------------------------- bundle (on the Mac)

// deps: { run(cmd, args, opts) -> Promise<{code, stdout, stderr}> }
async function buildBundle({ uv, backendDir, cacheDir, platform, pythonVersion, appVersion, run, log = () => {} }) {
  const key = crypto.createHash("sha256").update([appVersion, platform, pythonVersion,
    fs.readFileSync(path.join(backendDir, "uv.lock"))].join("|")).digest("hex").slice(0, 20);
  const dir = path.join(cacheDir, key);
  const tgz = path.join(dir, "bundle.tgz");
  const shaFile = path.join(dir, "bundle.sha256");
  if (fs.existsSync(tgz) && fs.existsSync(shaFile)) return { tgz, sha: fs.readFileSync(shaFile, "utf8").trim(), cached: true };
  const work = path.join(dir, "work");
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(path.join(work, "src"), { recursive: true });
  log(`Preparing packages for ${platform}, Python ${pythonVersion}…`);
  const req = path.join(dir, "requirements.txt");
  let r = await run(uv, ["export", "--frozen", "--no-dev", "--no-emit-project", "--format", "requirements-txt",
    "--project", backendDir, "-o", req, "-q"]);
  if (r.code) throw new RemoteError("Couldn't list Codeviz's packages", "", r.stderr);
  r = await run(uv, ["pip", "install", "--target", path.join(work, "site"), "--python-platform", platform,
    "--python-version", pythonVersion, "--require-hashes", "--no-deps", "-r", req, "-q"]);
  if (r.code) throw new RemoteError("Couldn't download Codeviz's packages for the dev box",
    "This step runs on the Mac and needs its package index (PyPI, or the one set in UV_INDEX_URL).", r.stderr);
  for (const d of ["codeviz", "web"]) {
    fs.cpSync(path.join(backendDir, d), path.join(work, "src", d), { recursive: true,
      filter: (src) => !src.includes("__pycache__") && !src.endsWith(".pyc") });
  }
  fs.writeFileSync(path.join(work, "BUNDLE.json"), JSON.stringify({ app: appVersion, platform, python: pythonVersion, protocol: PROTOCOL }));
  r = await run("tar", ["czf", tgz, "-C", work, "."]);
  if (r.code) throw new RemoteError("Couldn't pack the backend bundle", "", r.stderr);
  const sha = crypto.createHash("sha256").update(fs.readFileSync(tgz)).digest("hex");
  fs.writeFileSync(shaFile, sha + "\n");
  fs.rmSync(work, { recursive: true, force: true });
  return { tgz, sha, cached: false };
}

// ---------------------------------------------------------------- connection

// A tunnel that is a forward on the shared control connection. Looks like the ChildProcess the
// non-multiplexed path returns (on("exit"), kill(), killed): "exit" fires when the control
// connection is gone (sleep, network change, ControlPersist expiry), which triggers a reconnect.
class MuxTunnel {
  constructor(conn, spec) {
    this.c = conn; this.spec = spec; this.killed = false; this.handlers = [];
    this.timer = setInterval(() => this.poll(), MUX_CHECK_MS);
    if (this.timer.unref) this.timer.unref();
  }
  on(ev, fn) { if (ev === "exit") this.handlers.push(fn); return this; }
  async poll() {
    if (this.killed || this.polling) return;
    this.polling = true;
    try {
      const r = await this.c.mux("check");
      if (r.code !== 0 && !this.killed) { this.stop(); for (const fn of this.handlers) fn(255); }
    } finally { this.polling = false; }
  }
  stop() { this.killed = true; clearInterval(this.timer); }
  kill() {
    if (this.killed) return;
    this.stop();
    this.c.mux("cancel", ["-L", this.spec]).catch(() => {});   // the control connection itself stays (ControlPersist)
  }
}

// io: { ssh(args, {input}) -> Promise<{code, stdout, stderr}>, spawnTunnel(args) -> ChildProcess,
//       freePort() -> Promise<number>, fetch, buildBundle(probe) -> Promise<{tgz, sha}>, log(line),
//       controlPath?: "<dir>/%C" (enables the shared sign-in), signIn?(host, controlPath) -> opens Terminal }
class Connection {
  constructor(conn, io) {
    this.conn = validateConnection(conn);
    this.io = io;
    this.token = null;
    this.tunnel = null;
    this.localPort = null;
    this.remotePort = null;
    this.opts = sshOpts(io.controlPath);
  }

  // Scripts run under `sh -c` so the box's login shell (bash, zsh, fish…) doesn't matter.
  // A box that wants a passcode or second factor gets one interactive sign-in, then a retry.
  async sh(script, input) {
    const run = () => this.io.ssh([...this.opts, "--", this.conn.host, `sh -c ${shQuote(script)}`], { input });
    let r = await run();
    if (r.code === 255) {
      const err = explainSsh(r.stderr, this.conn.host);
      if (err.kind !== "second_factor" || !this.io.controlPath || !this.io.signIn) throw err;
      await this.signIn();
      r = await run();
      if (r.code === 255) throw explainSsh(r.stderr, this.conn.host);
    }
    return r;
  }

  // Control-connection commands: check | forward | cancel | exit.
  mux(op, extra = []) {
    return this.io.ssh([...this.opts, "-O", op, ...extra, "--", this.conn.host], {});
  }

  async signIn() {
    this.io.log("This dev box asks for a passcode or second factor: finish signing in in the Terminal window Codeviz opened…");
    await this.io.signIn(this.conn.host, this.io.controlPath);
    const until = Date.now() + SIGN_IN_WAIT_MS;
    while (Date.now() < until) {
      if ((await this.mux("check")).code === 0) { this.io.log("Signed in."); return; }
      await new Promise((r) => setTimeout(r, this.io.signInPollMs || 1500));
    }
    throw new RemoteError("Sign-in wasn't completed", "Finish the passcode / second-factor prompt in Terminal within 5 minutes, then click Connect again.", "", "second_factor");
  }

  async probe() {
    const env = this.conn.python ? `CODEVIZ_PYTHON=${shQuote(this.conn.python)}\n` : "";
    const r = await this.sh(env + PROBE_SCRIPT);
    if (r.code) throw new RemoteError("Couldn't inspect the dev box", "", r.stderr);
    return parseProbe(r.stdout);
  }

  // Copy a Mac codebase (already packed as .tar.gz) to the box; returns its absolute path there.
  async importCodebase(slug, tgz) {
    const size = fs.statSync(tgz).size;
    if (size > IMPORT_MAX_BYTES) throw new RemoteError("That codebase is too big to copy", `${Math.round(size / 1e6)} MB packed; the limit is 1 GB. Put a checkout on the box instead.`);
    this.io.log(`Copying ${slug} to the dev box (${Math.max(1, Math.round(size / 1e6))} MB)…`);
    const r = await this.sh(importScript(slug), fs.readFileSync(tgz));
    if (r.code) throw new RemoteError("Couldn't copy the codebase to the dev box", "", r.stderr);
    return r.stdout.trim().split("\n").pop();
  }

  async install(probe) {
    const { tgz, sha } = await this.io.buildBundle(probe);
    const ok = await this.sh(`test -f ${REMOTE_HOME}/bundles/${sha}/.ok`);
    if (ok.code !== 0) {
      this.io.log("Copying Codeviz to the dev box…");
      const r = await this.sh(installScript(sha), fs.readFileSync(tgz));
      if (r.code) throw new RemoteError("Couldn't install Codeviz on the dev box", "", r.stderr);
    }
    return sha;
  }

  async writeToken() {
    this.token = crypto.randomBytes(32).toString("hex");
    const r = await this.sh(`umask 077; mkdir -p ${REMOTE_HOME}/run && chmod 700 ${REMOTE_HOME}/run && cat > ${REMOTE_HOME}/run/token.tmp && mv ${REMOTE_HOME}/run/token.tmp ${REMOTE_HOME}/run/token`, this.token + "\n");
    if (r.code) throw new RemoteError("Couldn't write the session token on the dev box", "", r.stderr);
  }

  async ensureBackend(probe, sha) {
    const launch = launchId(sha, this.conn);
    const r = await this.sh(backendScript({ sha, conn: this.conn, python: probe.python, launch }));
    if (r.code) throw new RemoteError("The Codeviz backend didn't start on the dev box", "The last lines of its log are below.", r.stderr);
    const info = JSON.parse(r.stdout.trim().split("\n").pop());
    this.remotePort = info.port;
    return info;
  }

  async openTunnel() {
    if (!this.localPort) this.localPort = await this.io.freePort();
    const spec = `127.0.0.1:${this.localPort}:127.0.0.1:${this.remotePort}`;
    if (this.io.controlPath) {
      // The control connection exists by now (every earlier step ran over it).
      const r = await this.mux("forward", ["-o", "ExitOnForwardFailure=yes", "-L", spec]);
      if (r.code !== 0) throw new RemoteError("Couldn't open the tunnel to the dev box", "", r.stderr);
      this.tunnel = new MuxTunnel(this, spec);
      return this.tunnel;
    }
    const args = [...SSH_OPTS, "-N", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15",
      "-o", "ServerAliveCountMax=3", "-L", spec, "--", this.conn.host];
    this.tunnel = this.io.spawnTunnel(args);
    return this.tunnel;
  }

  get url() { return `http://127.0.0.1:${this.localPort}`; }

  async check(timeoutMs = 20000) {
    const until = Date.now() + timeoutMs;
    let last = null;
    while (Date.now() < until) {
      try {
        const h = await (await this.io.fetch(`${this.url}/api/health`)).json();
        return checkProtocol(h);
      } catch (e) {
        if (e instanceof RemoteError) throw e;
        last = e;
      }
      await new Promise((r) => setTimeout(r, 300));
    }
    throw new RemoteError("The tunnel to the dev box didn't come up", "", String(last && last.message));
  }

  async connect() {
    this.io.log(`Checking ${this.conn.host}…`);
    const probe = this.probeInfo = await this.probe();
    this.io.log(`${probe.os} ${probe.arch}, Python ${probe.pythonVersion}`);
    const sha = this.sha = await this.install(probe);
    await this.writeToken();
    this.io.log("Starting Codeviz on the dev box…");
    await this.ensureBackend(probe, sha);
    await this.openTunnel();
    const health = await this.check();
    this.io.log("Connected.");
    return { url: this.url, token: this.token, health, probe };
  }

  // After a dropped tunnel (sleep, network): new token, reuse or restart the backend, new tunnel.
  // Keeps the same local port when it can, so the window's address doesn't change.
  async reconnect({ newPort = false } = {}) {
    this.close();
    if (newPort) this.localPort = null;
    await this.writeToken();
    const before = this.remotePort;
    await this.ensureBackend(this.probeInfo, this.sha);
    await this.openTunnel();
    const health = await this.check(15000);
    return { url: this.url, health, backendRestarted: before !== this.remotePort };
  }

  close() {
    if (this.tunnel && !this.tunnel.killed) this.tunnel.kill();
    this.tunnel = null;
  }
}

function checkProtocol(h) {
  if (!h || h.app !== "codeviz" || h.mode !== "remote") throw new RemoteError("That port isn't a Codeviz remote backend");
  const p = h.protocol || {};
  if (p.name !== PROTOCOL.name || p.version !== PROTOCOL.version)
    throw new RemoteError("The dev box runs a different Codeviz protocol",
      `It speaks ${p.name || "?"} v${p.version ?? "?"}; this app needs ${PROTOCOL.name} v${PROTOCOL.version}. Reconnect to reinstall the matching version.`);
  const missing = REQUIRED_FEATURES.filter((f) => !(h.features || []).includes(f));
  if (missing.length) throw new RemoteError("The dev box's Codeviz is missing features", missing.join(", "));
  return h;
}

module.exports = { PROTOCOL, REQUIRED_FEATURES, SSH_OPTS, RemoteError, Connection, MuxTunnel, validateHost, validateConnection,
  sshOpts, signInArgs, signInScript, explainSsh, importScript, packCodebase, purgeScript, mergeConnections, IMPORTS, platformFor, parseProbe, launchId, backendScript, installScript, buildBundle, checkProtocol, shQuote, PROBE_SCRIPT };
