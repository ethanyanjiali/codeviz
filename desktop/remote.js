// Remote connections (PLAN-0.8 Phase 1, D-030): run the Codeviz backend on a remote dev box over
// SSH and show it in a window on the Mac.
//
// Everything here goes through the system `ssh` (the user's config, keys, agent, certificates).
// Host keys are always verified (StrictHostKeyChecking=yes, BatchMode=yes): an unknown host fails
// with "connect once in Terminal first" instead of being accepted silently.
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
const path = require("node:path");

const PROTOCOL = { name: "codeviz-remote", version: 1 };
const REQUIRED_FEATURES = ["token-auth", "source-roots", "provider-allowlist"];
const SSH_OPTS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15"];
const REMOTE_HOME = "~/.codeviz";

class RemoteError extends Error {
  constructor(title, hint = "", detail = "") { super(title); this.title = title; this.hint = hint; this.detail = detail; }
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
    python: String(c.python || "").trim(),
  };
  if (!out.roots.length) throw new RemoteError("Add at least one source folder", "The folder(s) on the dev box that Codeviz may read, e.g. ~/src/llvm-project.");
  for (const r of out.roots) {
    if (!(r.startsWith("/") || r.startsWith("~/")) || r.split("/").includes("..") || /[\n\r\0]/.test(r))
      throw new RemoteError("Source folders must be absolute paths", `"${r}" — use /path or ~/path, without "..".`);
  }
  for (const p of out.providers) if (!/^[A-Za-z0-9_:.=\/-]{2,200}$/.test(p)) throw new RemoteError("Not a valid provider id", p);
  if (out.python && !/^[A-Za-z0-9_./-]+$/.test(out.python)) throw new RemoteError("Not a valid Python path", out.python);
  return out;
}

// What a failed ssh means, in words (stderr is kept as detail).
function explainSsh(stderr, host) {
  const s = String(stderr || "");
  if (/Host key verification failed|No .* host key is known|REMOTE HOST IDENTIFICATION HAS CHANGED/i.test(s))
    return new RemoteError("The dev box's host key isn't verified",
      `Run \`ssh ${host}\` once in Terminal and confirm the host key (or install your organization's SSH certificate authority). Codeviz never accepts host keys on its own.`, s);
  if (/Permission denied|Too many authentication failures|no such identity/i.test(s))
    return new RemoteError("SSH sign-in was refused", `Check that \`ssh ${host}\` works in Terminal without a password prompt (keys or agent).`, s);
  if (/Could not resolve hostname|Name or service not known|nodename nor servname/i.test(s))
    return new RemoteError("Unknown SSH host", `"${host}" isn't in your SSH config or DNS.`, s);
  if (/Connection timed out|Operation timed out|No route to host|Connection refused|Network is unreachable/i.test(s))
    return new RemoteError("Can't reach the dev box", "Check the network or VPN, and that the box is running.", s);
  return new RemoteError("SSH command failed", "", s);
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
    .update(JSON.stringify([conn.roots, conn.providers, conn.caps])).digest("hex").slice(0, 12);
}

function backendScript({ sha, conn, python, launch }) {
  const R = `${REMOTE_HOME}/run`;
  const args = ["-s", "-m", "codeviz", "serve", "--remote", "--port", "0",
    "--token-file", `${R}/token`, "--run-dir", `${R}`,
    ...conn.roots.flatMap((r) => ["--root", r]),
    ...conn.providers.flatMap((p) => ["--allow-provider", p]),
    ...(conn.caps.length ? ["--caps", conn.caps.join(",")] : [])];
  // `~/` paths expand on the box: quote everything except the leading ~/
  const q = (a) => (a.startsWith("~/") ? `~/${shQuote(a.slice(2))}` : shQuote(a));
  return [
    "set -u",
    `R=${R}; S="$R/server.json"; B=${REMOTE_HOME}/bundles/${sha}`,
    "umask 077; mkdir -p \"$R\" && chmod 700 \"$R\"",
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
    `SETSID=$(command -v setsid || true)`,
    `CODEVIZ_HOME=${REMOTE_HOME}/data CODEVIZ_BUNDLE=${shQuote(launch)} PYTHONPATH="$B/site:$B/src" PYTHONNOUSERSITE=1 \\`,
    `  nohup $SETSID ${shQuote(python)} ${args.map(q).join(" ")} >> "$R/backend.log" 2>&1 < /dev/null &`,
    `for i in $(seq 1 240); do [ -f "$S" ] && { cat "$S"; exit 0; }; sleep 0.5; done`,
    `echo "backend did not start; last log lines:" >&2; tail -n 25 "$R/backend.log" >&2; exit 4`,
  ].join("\n");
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

// io: { ssh(args, {input}) -> Promise<{code, stdout, stderr}>, spawnTunnel(args) -> ChildProcess,
//       freePort() -> Promise<number>, fetch, buildBundle(probe) -> Promise<{tgz, sha}>, log(line) }
class Connection {
  constructor(conn, io) {
    this.conn = validateConnection(conn);
    this.io = io;
    this.token = null;
    this.tunnel = null;
    this.localPort = null;
    this.remotePort = null;
  }

  // Scripts run under `sh -c` so the box's login shell (bash, zsh, fish…) doesn't matter.
  async sh(script, input) {
    const r = await this.io.ssh([...SSH_OPTS, "--", this.conn.host, `sh -c ${shQuote(script)}`], { input });
    if (r.code === 255) throw explainSsh(r.stderr, this.conn.host);
    return r;
  }

  async probe() {
    const env = this.conn.python ? `CODEVIZ_PYTHON=${shQuote(this.conn.python)}\n` : "";
    const r = await this.sh(env + PROBE_SCRIPT);
    if (r.code) throw new RemoteError("Couldn't inspect the dev box", "", r.stderr);
    return parseProbe(r.stdout);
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
    const args = [...SSH_OPTS, "-N", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15",
      "-o", "ServerAliveCountMax=3", "-L", `127.0.0.1:${this.localPort}:127.0.0.1:${this.remotePort}`, "--", this.conn.host];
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

module.exports = { PROTOCOL, REQUIRED_FEATURES, SSH_OPTS, RemoteError, Connection, validateHost, validateConnection,
  explainSsh, platformFor, parseProbe, launchId, backendScript, installScript, buildBundle, checkProtocol, shQuote, PROBE_SCRIPT };
