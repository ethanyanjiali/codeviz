// Codeviz desktop shell (D-015).
//
// Starts the Python backend (`uv run codeviz --port <free port>`) from the project folder,
// waits until it answers, and shows the web UI in a native window. Also the entry point for
// integrations (docs/INTEGRATION.md):
//   - URL scheme:  codeviz://open?source=<path or git URL>[&path=<level>][&sel=<part>][&backend=<box>]
//   - CLI args:    Codeviz --open <path or git URL> [--path <level>] [--select <part>] [--backend <box>]
// One window shows codebases from this Mac and every connected dev box (D-035): the page loads from
// the app-owned origin codeviz-app://app, and main routes `/b/<backend>/api/...` to that box's
// tunnel (adding its token) and everything else to the local backend. Tokens never reach the page.
//   - Discovery:   <userData>/server.json = {url, port, pid, api} while the app runs
// A second launch hands its request to the running instance (single-instance lock).
"use strict";

const { app, BrowserWindow, nativeTheme, shell, dialog, ipcMain, session, protocol, net: enet } = require("electron");
const { spawn, execFileSync } = require("node:child_process");
const http = require("node:http");
const crypto = require("node:crypto");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const updater = require("./updater");
const remote = require("./remote");
const grants = require("./grants");

// Where the Python backend comes from (D-020), in order:
//   1. $CODEVIZ_PROJECT
//   2. dev run (`npm start`): the repository this folder lives in
//   3. local build: project.json written by scripts/write-project-path.js (live project folder,
//      so edits apply on restart)
//   4. release build: the backend bundled in the app (Contents/Resources/backend)
// (Declared before PROJECT_DIR: resolveProjectDir() reads them at load time.)
const BUNDLED_BACKEND = path.join(process.resourcesPath || "", "backend");
// Release builds ship their own uv (D-022) so a fresh Mac needs nothing preinstalled.
const BUNDLED_UV = path.join(process.resourcesPath || "", "vendor", "uv");
const USING_BUNDLE = !process.env.CODEVIZ_PROJECT && app.isPackaged
  && !fs.existsSync(path.join(__dirname, "project.json")) && fs.existsSync(BUNDLED_BACKEND);
const PROJECT_DIR = resolveProjectDir();
// CODEVIZ_USER_DATA: alternate data folder (used to test a "fresh machine" launch without
// touching the real one).
if (process.env.CODEVIZ_USER_DATA) app.setPath("userData", process.env.CODEVIZ_USER_DATA);
const DATA_DIR = app.getPath("userData");                 // ~/Library/Application Support/Codeviz
const DISCOVERY = path.join(DATA_DIR, "server.json");

let backend = null;
let baseUrl = null;
const APP_SCHEME = "codeviz-app";
const APP_ORIGIN = `${APP_SCHEME}://app`;               // fixed origin: page settings survive restarts
protocol.registerSchemesAsPrivileged([{ scheme: APP_SCHEME,
  privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true } }]);
let win = null;
let pendingOpen = null;                                     // open request received before the UI was ready

// Startup diagnostics: <userData>/desktop.log (the backend's own output goes to backend.log).
function dlog(msg) {
  try { fs.mkdirSync(DATA_DIR, { recursive: true }); fs.appendFileSync(path.join(DATA_DIR, "desktop.log"), `${new Date().toISOString()} ${msg}\n`); }
  catch { /* logging must never break startup */ }
}

// ------------------------------------------------------------ open requests

function parseArgs(argv) {
  const i = argv.indexOf("--open");
  if (i < 0 || !argv[i + 1]) return null;
  const get = (flag) => { const j = argv.indexOf(flag); return j >= 0 ? argv[j + 1] : ""; };
  return { source: argv[i + 1], path: get("--path"), sel: get("--select"), backend: get("--backend") };
}

function parseUrl(url) {
  try {
    const u = new URL(url);
    if (u.protocol !== "codeviz:") return null;
    const q = u.searchParams;
    if ((u.hostname || u.pathname.replace(/^\/+/, "")) !== "open" || !q.get("source")) return null;
    return { source: q.get("source"), path: q.get("path") || "", sel: q.get("sel") || q.get("select") || "",
      backend: q.get("backend") || "" };
  } catch { return null; }
}

function hashFor(req) {
  const q = new URLSearchParams({ open: req.source });
  if (req.path) q.set("path", req.path);
  if (req.sel) q.set("sel", req.sel);
  if (req.backend) {                                       // a connection id, host or name
    const c = readConns().find((x) => x.id === req.backend || x.host === req.backend || x.name === req.backend);
    q.set("backend", c ? c.id : req.backend);
  }
  return `#${q}`;
}

function handleOpen(req) {
  if (!req) return;
  if (!win || !baseUrl) { pendingOpen = req; return; }
  if (win.isMinimized()) win.restore();
  win.show(); win.focus();
  win.loadURL(`${APP_ORIGIN}/${hashFor(req)}`);           // same page + new hash -> UI's hashchange router
}

// ------------------------------------------------------------ backend


function resolveProjectDir() {
  if (process.env.CODEVIZ_PROJECT) return process.env.CODEVIZ_PROJECT;
  if (!app.isPackaged) return path.resolve(__dirname, "..");
  if (USING_BUNDLE) return BUNDLED_BACKEND;
  return JSON.parse(fs.readFileSync(path.join(__dirname, "project.json"), "utf8")).projectDir;
}

function loginShellPath() {
  // Apps launched from Finder get a minimal PATH; borrow the user's login-shell PATH so `uv`
  // and `claude` (needed by the Claude-subscription provider) resolve as in Terminal.
  try {
    const shellBin = process.env.SHELL || "/bin/zsh";
    const out = execFileSync(shellBin, ["-ilc", "printf '__P__%s__P__' \"$PATH\""], { encoding: "utf8", timeout: 8000 });
    const m = out.match(/__P__(.*)__P__/);
    if (m) return m[1];
  } catch { /* fall through */ }
  return [process.env.PATH, "/opt/homebrew/bin", "/usr/local/bin", path.join(process.env.HOME || "", ".local/bin")]
    .filter(Boolean).join(":");
}

// Package-index settings from the login shell (D-032). Building a dev-box bundle runs `uv` from
// the app, which Finder starts without the shell's environment, so a private index (UV_INDEX_URL,
// e.g. a devpi/Artifactory proxy), a client certificate it requires (SSL_CLIENT_CERT), custom CAs
// or proxies set in ~/.zshrc would otherwise be missed. Only these names are copied.
const INDEX_ENV = ["UV_INDEX_URL", "UV_DEFAULT_INDEX", "UV_EXTRA_INDEX_URL", "UV_INDEX", "UV_NATIVE_TLS", "UV_KEYRING_PROVIDER",
  "SSL_CLIENT_CERT", "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY",
  "https_proxy", "http_proxy", "all_proxy", "no_proxy"];
let indexEnvCache = null;
function loginShellIndexEnv() {
  if (indexEnvCache) return indexEnvCache;
  indexEnvCache = {};
  try {
    const shellBin = process.env.SHELL || "/bin/zsh";
    const script = INDEX_ENV.map((n) => `printf '__E__${n}=%s__E__\\n' "\${${n}-}"`).join("; ");
    const out = execFileSync(shellBin, ["-ilc", script], { encoding: "utf8", timeout: 8000 });
    for (const m of out.matchAll(/__E__([A-Za-z_]+)=(.*?)__E__/g)) if (m[2] && !process.env[m[1]]) indexEnvCache[m[1]] = m[2];
  } catch { /* keep what the app has */ }
  return indexEnvCache;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => { const { port } = srv.address(); srv.close(() => resolve(port)); });
  });
}

function importExistingData() {
  // Once, on first run: carry over the cache created by running the web app from the project
  // folder. Never again — after the user moves their data (e.g. to iCloud, D-018) the default
  // folder is legitimately empty and must not be refilled with stale data.
  const marker = path.join(DATA_DIR, ".imported-project-data");
  if (fs.existsSync(marker)) return;
  const src = path.join(PROJECT_DIR, ".codeviz-data");
  const dst = path.join(DATA_DIR, ".codeviz-data");
  const custom = fs.existsSync(path.join(DATA_DIR, "settings.json"));
  if (!custom && !fs.existsSync(dst) && fs.existsSync(src)) fs.cpSync(src, dst, { recursive: true });
  fs.writeFileSync(marker, new Date().toISOString() + "\n");
}

async function startBackend() {
  dlog(`start: packaged=${app.isPackaged} bundle=${USING_BUNDLE} project=${PROJECT_DIR}`);
  fs.mkdirSync(DATA_DIR, { recursive: true });
  importExistingData();
  const port = await freePort();
  const shellPath = loginShellPath();
  const uvBin = app.isPackaged && fs.existsSync(BUNDLED_UV) ? BUNDLED_UV : "uv";
  dlog(`port=${port} uv=${uvBin} PATH has uv: ${shellPath.split(":").some((d) => fs.existsSync(path.join(d, "uv")))}`);
  const firstRun = USING_BUNDLE && !fs.existsSync(path.join(DATA_DIR, "venv"));
  if (firstRun) setSplash("First launch: setting up Python and packages (a minute or two)…");
  // CODEVIZ_DISCOVERY: the backend reaches dev-box code through this app's agent gateway (D-043).
  const env = { ...process.env, PATH: shellPath, CODEVIZ_HOME: DATA_DIR, CODEVIZ_DISCOVERY: DISCOVERY, PYTHONUNBUFFERED: "1" };
  const uvArgs = ["run", "--project", PROJECT_DIR];
  if (USING_BUNDLE) {
    // Never write into the (signed, possibly read-only) app bundle: keep the venv in user data,
    // and install exactly the bundled lockfile.
    env.UV_PROJECT_ENVIRONMENT = path.join(DATA_DIR, "venv");
    env.PYTHONPYCACHEPREFIX = path.join(DATA_DIR, "pycache");   // __pycache__ inside would break the signature (D-042)
    uvArgs.push("--frozen");
  }
  const log = fs.openSync(path.join(DATA_DIR, "backend.log"), "a");
  dlog(`spawn: ${uvBin} ${uvArgs.join(" ")} codeviz --port ${port}`);
  backend = spawn(uvBin, [...uvArgs, "codeviz", "--port", String(port)],
    { cwd: PROJECT_DIR, env, stdio: ["ignore", log, log], detached: true });
  backend.on("error", (err) => {                         // e.g. `uv` not installed
    dlog(`spawn error: ${err.message}`);
    dialog.showErrorBox("Codeviz couldn't start its backend",
      `Couldn't run ${uvBin} (${err.message}).` + (uvBin === "uv" ? " Install uv with: brew install uv" : ""));
    app.isQuitting = true;
    app.quit();
  });
  backend.on("exit", (code) => {
    dlog(`backend exited: ${code}`);
    backend = null;
    if (!app.isQuitting) {
      dialog.showErrorBox("Codeviz backend stopped",
        `The backend exited (code ${code}). See ${path.join(DATA_DIR, "backend.log")}.`);
      app.quit();
    }
  });
  const url = `http://127.0.0.1:${port}`;
  // First run on a fresh Mac downloads Python + dependencies: allow up to 10 minutes.
  const deadline = Date.now() + (firstRun ? 600 : 120) * 1000;
  for (let up = false; !up;) {
    try {
      up = (await fetch(`${url}/api/health`)).ok;
    } catch { /* not up yet */ }
    if (!backend) throw new Error("backend exited during startup");
    if (!up && Date.now() > deadline) throw new Error("backend did not start in time");
    if (!up) await new Promise((r) => setTimeout(r, 250));
  }
  writeDiscovery({ url, port });
  return url;
}

function setSplash(text) {
  if (!win) return;
  const js = `(() => { const el = document.getElementById("status"); if (el) el.textContent = ${JSON.stringify(text)}; })()`;
  const run = () => win && win.webContents.executeJavaScript(js).catch(() => {});
  if (win.webContents.isLoading()) win.webContents.once("did-finish-load", run); else run();
}

// Discovery file (docs/INTEGRATION.md): the local backend, and the agent gateway (D-038).
let discovery = {};
function writeDiscovery(extra) {
  discovery = { ...discovery, ...extra, pid: process.pid, api: 1 };
  fs.writeFileSync(DISCOVERY, JSON.stringify(discovery, null, 2));
}

// ------------------------------------------------------------ agent gateway (D-038)
// A loopback HTTP server for other assistants (the `codeviz mcp` server, a knowledge app). It
// requires the token in <userData>/agent-token (0600; Settings → Integrations can replace it) and
// only forwards the read-mostly knowledge API (/api/kb/v1/...) and its job polling — nothing that
// changes or deletes. `/tool` runs the read-only repo tools (D-043; never the shell tool). Codebases on a dev box are reachable only while it is connected AND the user
// switched on "Let tools on this Mac query this box" for that connection.
const AGENT_TOKEN = path.join(DATA_DIR, "agent-token");
// Per-comparison read-only grants for unshared connections (D-044, desktop/grants.js).
const GRANTS_FILE = path.join(DATA_DIR, "source-grants.json");
const UPDATE_STATUS = path.join(DATA_DIR, "update-status.json");   // written by the install script (D-045)
let gatewayUrl = null;

function agentToken({ rotate = false } = {}) {
  if (!rotate) { try { const t = fs.readFileSync(AGENT_TOKEN, "utf8").trim(); if (t.length >= 32) return t; } catch { /* create */ } }
  const t = crypto.randomBytes(32).toString("hex");
  fs.writeFileSync(AGENT_TOKEN, t + "\n", { mode: 0o600 });
  fs.chmodSync(AGENT_TOKEN, 0o600);
  return t;
}

function gatewayMachines() {
  return [{ id: "local", label: "This Mac", state: baseUrl ? "connected" : "starting" },
    ...readConns().filter((c) => c.share_with_tools).map((c) => ({ id: c.id, label: c.name || c.host, host: c.host,
      state: remoteSessions.get(c.id)?.state || "offline" }))];
}

// Every connection (shared or not) and this scope's grants — for the comparison chat's access check.
function gatewayAccess(scope) {
  return { connections: readConns().map((c) => ({ id: c.id, label: c.name || c.host, host: c.host, shared: !!c.share_with_tools,
    state: remoteSessions.get(c.id)?.state || "offline" })),
  grants: scope ? grants.list(GRANTS_FILE, scope).map((g) => ({ machine: g.machine, repo: g.repo, ops: g.ops })) : [] };
}

// Where to send a knowledge-API call for `machine`: {base, headers} or an error object.
// `call` = {scope, repo, op, tool}: an unshared connection is reachable only through a grant (D-044).
function gatewayTarget(machine, call = {}) {
  if (machine === "local") return baseUrl ? { base: baseUrl, headers: {} } : { status: 503, error: "Codeviz is starting" };
  const c = readConns().find((x) => x.id === machine);
  if (!c) return { status: 404, error: `Unknown machine '${machine}'` };
  if (!c.share_with_tools && !grants.allows(grants.load(GRANTS_FILE), { machine, ...call })) return { status: 403, error: `${c.name || c.host} isn't shared with tools`, hint: "Turn on \"Let tools on this Mac query this box\" for it in Codeviz → Settings → Connections." };
  const s = remoteSessions.get(machine);
  if (s?.state !== "connected" || !s.conn) return { status: 503, error: `${c.name || c.host} isn't connected`, hint: "Connect it in Codeviz first." };
  return { base: s.conn.url, headers: { "X-Codeviz-Token": s.conn.token } };
}

async function gatewayHandle(req, res) {
  const send = (status, body) => { res.writeHead(status, { "Content-Type": "application/json" }); res.end(JSON.stringify(body)); };
  const fail = (status, error, hint = "") => send(status, { detail: error, error_info: { kind: "gateway", title: error, hint } });
  const auth = String(req.headers.authorization || "");
  const want = Buffer.from(`Bearer ${agentToken()}`), got = Buffer.from(auth);
  if (got.length !== want.length || !crypto.timingSafeEqual(got, want)) return fail(401, "Missing or wrong Codeviz agent token");
  const u = new URL(req.url, "http://gateway");
  const body = await new Promise((resolve) => { const chunks = []; req.on("data", (d) => chunks.push(d)); req.on("end", () => resolve(Buffer.concat(chunks))); });
  const fwd = async (machine, apiPath, call = {}) => {
    const t = gatewayTarget(machine, call);
    if (t.error) return { status: t.status, json: { detail: t.error, error_info: { kind: "gateway", title: t.error, hint: t.hint || "" } } };
    const r = await fetch(t.base + apiPath, { method: req.method, headers: { "Content-Type": "application/json", ...t.headers },
      body: ["GET", "HEAD"].includes(req.method) ? undefined : body });
    return { status: r.status, json: await r.json().catch(() => ({})) };
  };
  try {
    if (u.pathname === "/v1/health") return send(200, { ok: true, app: "codeviz", gateway: 1, machines: gatewayMachines() });
    if (u.pathname === "/v1/access" && req.method === "GET") return send(200, gatewayAccess(u.searchParams.get("scope") || ""));
    if (u.pathname === "/v1/codebases" && req.method === "GET") {
      const machines = gatewayMachines(), all = [];
      for (const m of machines.filter((x) => x.state === "connected")) {
        const r = await fwd(m.id, "/api/kb/v1/codebases");
        for (const cb of r.json.codebases || []) all.push({ ...cb, id: `${m.id}/${cb.id}`, machine: m.id, machine_label: m.label });
      }
      return send(200, { machines, codebases: all });
    }
    let m = /^\/v1\/codebases\/([A-Za-z0-9-]+)\/([A-Za-z0-9_.-]+)(\/(?:overview|component|ask|walkthrough|walkthroughs|search|file|symbols|tool))$/.exec(u.pathname);
    if (m) {
      if (req.method !== (["/ask", "/walkthrough", "/tool"].includes(m[3]) ? "POST" : "GET")) return fail(405, `${req.method} isn't allowed here`);
      let tool = null;
      if (m[3] === "/tool") { try { tool = JSON.parse(body.toString() || "{}").name; } catch { /* not a grant call */ } }
      const call = { scope: String(req.headers["x-codeviz-grant"] || ""), repo: m[2], op: m[3], tool };
      const r = await fwd(m[1], `/api/kb/v1/codebases/${m[2]}${m[3]}${u.search}`, call);
      return send(r.status, r.json);
    }
    m = /^\/v1\/jobs\/([A-Za-z0-9-]+)\/([A-Za-z0-9]+)$/.exec(u.pathname);
    if (m && req.method === "GET") {
      const r = await fwd(m[1], `/api/jobs/${m[2]}`);
      return send(r.status, r.json);
    }
    return fail(404, "Not a Codeviz agent API path");
  } catch (e) { return fail(502, `Couldn't reach the backend: ${e.message}`); }
}

async function startGateway() {
  agentToken();
  const port = await freePort();
  const srv = http.createServer((req, res) => { gatewayHandle(req, res); });
  await new Promise((resolve) => srv.listen(port, "127.0.0.1", resolve));
  gatewayUrl = `http://127.0.0.1:${port}`;
  writeDiscovery({ agent_url: gatewayUrl, agent_token_file: AGENT_TOKEN });
  dlog(`agent gateway on ${gatewayUrl}`);
}

// How other apps start `codeviz mcp` with this installation (Settings → Integrations).
function mcpCommand() {
  // An absolute path: apps launched from the Dock (and the agents they start) may not have uv on PATH.
  let uvBin = app.isPackaged && fs.existsSync(BUNDLED_UV) ? BUNDLED_UV : "uv";
  if (uvBin === "uv") {
    const dirs = (shellPathCache || loginShellPath()).split(":");
    uvBin = dirs.map((d) => path.join(d, "uv")).find((f) => fs.existsSync(f)) || "uv";
  }
  const args = ["run", "--project", PROJECT_DIR, ...(USING_BUNDLE ? ["--frozen"] : []), "codeviz", "mcp"];
  const env = USING_BUNDLE ? { UV_PROJECT_ENVIRONMENT: path.join(DATA_DIR, "venv"), PYTHONPYCACHEPREFIX: path.join(DATA_DIR, "pycache") } : {};
  return { command: uvBin, args, env };
}

function stopBackend() {
  try { fs.unlinkSync(DISCOVERY); } catch { /* already gone */ }
  if (backend) {
    try { process.kill(-backend.pid, "SIGTERM"); } catch { /* exited */ }
    backend = null;
  }
}

// ------------------------------------------------------------ remote connections (D-030)
// Connection list lives on the Mac (<userData>/connections.json, 0600): host alias, source folders,
// approved providers, chat capabilities. No tokens, keys or source. Each connection opens its own
// window on an in-memory browser session (nothing from the dev box is cached on disk); main adds
// the per-launch token header to that session's requests only.

const CONN_FILE = path.join(DATA_DIR, "connections.json");
const SSH = process.env.CODEVIZ_SSH || "/usr/bin/ssh";             // override for end-to-end tests only
const remoteSessions = new Map();                            // id -> {conn, win, closing}
let shellPathCache = null;

const readConns = () => { try { return JSON.parse(fs.readFileSync(CONN_FILE, "utf8")); } catch { return []; } };
const writeConns = (list) => fs.writeFileSync(CONN_FILE, JSON.stringify(list, null, 2) + "\n", { mode: 0o600 });

function runCmd(cmd, args, { input = null, timeout = 15 * 60 * 1000 } = {}) {
  return new Promise((resolve) => {
    shellPathCache = shellPathCache || loginShellPath();
    const p = spawn(cmd, args, { env: { ...loginShellIndexEnv(), ...process.env, PATH: shellPathCache }, stdio: ["pipe", "pipe", "pipe"] });
    let stdout = "", stderr = "";
    const timer = setTimeout(() => p.kill(), timeout);
    p.stdout.on("data", (d) => { stdout += d; });
    p.stderr.on("data", (d) => { stderr += d; if (stderr.length > 200000) stderr = stderr.slice(-100000); });
    p.on("error", (e) => { clearTimeout(timer); resolve({ code: 127, stdout, stderr: String(e.message) }); });
    p.on("close", (code) => { clearTimeout(timer); resolve({ code: code ?? 1, stdout, stderr }); });
    if (input != null) p.stdin.end(input); else p.stdin.end();
  });
}

// Directory for the shared SSH control sockets (D-032). macOS limits a socket path to 104 bytes
// and ssh appends ".XXXXXXXXXXXXXXXX" while creating one, so the directory must be short and have
// no spaces (the app data folder has both problems): ~/.codeviz/ssh, else /tmp/codeviz-<uid>.
function controlPath() {
  const candidates = [path.join(os.homedir(), ".codeviz", "ssh"), `/tmp/codeviz-${process.getuid()}`];
  for (const dir of candidates) {
    if (dir.length + 1 + 40 + 17 > 100 || /\s/.test(dir)) continue;          // %C is 40 hex chars
    try {
      fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
      const st = fs.lstatSync(dir);
      if (!st.isDirectory() || st.uid !== process.getuid()) continue;     // not a symlink, not someone else's
      fs.chmodSync(dir, 0o700);
      return path.join(dir, "%C");
    } catch { /* try the next one */ }
  }
  return null;                                                            // no shared sign-in; plain ssh
}

// Opens Terminal for a box that wants a passcode or second factor after the key/certificate.
function signInTerminal(host, cp) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "codeviz-signin-"));
  const file = path.join(dir, "Codeviz sign-in.command");
  fs.writeFileSync(file, remote.signInScript(SSH, host, cp), { mode: 0o700 });
  dlog(`remote: opening Terminal to sign in to ${host}`);
  spawn("/usr/bin/open", ["-a", "Terminal", file], { detached: true, stdio: "ignore" }).unref();
}

// The remote session an IPC message is about: the box's own window that sent it, or (main window)
// the backend id it names. Returns [id, session] only when connected.
function sessionFor(e, backendId = null) {
  for (const entry of remoteSessions) {
    const [id, s] = entry;
    if (s.state !== "connected") continue;
    if (backendId ? id === backendId : (s.win && !s.win.isDestroyed() && s.win.webContents === e.sender)) return entry;
  }
  return null;
}

function remoteIo(progress) {
  const uvBin = app.isPackaged && fs.existsSync(BUNDLED_UV) ? BUNDLED_UV : "uv";
  return {
    controlPath: controlPath(),
    signIn: async (host, cp) => signInTerminal(host, cp),
    ssh: (args, { input } = {}) => runCmd(SSH, args, { input }),
    spawnTunnel: (args) => {
      const p = spawn(SSH, args, { stdio: ["ignore", "ignore", "pipe"] });
      p.stderr.on("data", (d) => dlog(`tunnel: ${String(d).trim().slice(0, 300)}`));
      return p;
    },
    freePort,
    fetch: (url) => fetch(url),
    buildBundle: (probe) => remote.buildBundle({ uv: uvBin, backendDir: PROJECT_DIR, cacheDir: path.join(DATA_DIR, "remote-bundles"),
      platform: remote.platformFor(probe), pythonVersion: probe.pythonVersion, appVersion: app.getVersion(), run: runCmd, log: progress }),
    log: (line) => { dlog(`remote: ${line}`); progress(line); },
  };
}

// Where a connection's progress lines go: Settings (the window that clicked Connect) and, while
// reconnecting, the box's own window banner.
function progressTo(sender, id) {
  return (line) => {
    if (sender && !sender.isDestroyed()) sender.send("codeviz:conn-progress", { id, line });
    const s = remoteSessions.get(id);
    if (s?.reconnecting && s.win && !s.win.isDestroyed()) s.win.webContents.send("codeviz:conn-state", { state: "reconnecting", note: line });
    if (s?.reconnecting || s?.state === "connecting") for (const w of BrowserWindow.getAllWindows()) if (!w.isDestroyed()) w.webContents.send("codeviz:conn-progress", { id, line });
  };
}

function authorize(conn, id) {
  // Header on this window's session only, for this backend's address only. Re-registering
  // replaces the previous listener (the port can change after a reconnect).
  session.fromPartition(`remote-${id}`).webRequest.onBeforeSendHeaders({ urls: [`${conn.url}/*`] }, (d, cb) => {
    d.requestHeaders["X-Codeviz-Token"] = conn.token;
    cb({ requestHeaders: d.requestHeaders });
  });
}

// ---- backends (D-035): one registry of dev-box connections used by the main window (through
// the codeviz-app:// router) and, optionally, by a box's own window.
//   remoteSessions: id -> { conn, state: connecting|connected|reconnecting|signed-out|offline,
//                           error, win (own window or null), closing, reconnecting }
function backendList() {
  return [{ id: "local", label: "This Mac", kind: "local", state: baseUrl ? "connected" : "connecting" },
    ...readConns().map((c) => {
      const s = remoteSessions.get(c.id);
      return { ...c, id: c.id, label: c.name || c.host, kind: "remote", state: s?.state || "offline",
        error: s?.error || null, window: !!(s?.win && !s.win.isDestroyed()) };
    })];
}

function broadcast() {
  const list = backendList();
  for (const w of BrowserWindow.getAllWindows()) if (!w.isDestroyed()) w.webContents.send("codeviz:backends", list);
}

function setState(s, id, state, error = null) {
  s.state = state; s.error = error;
  broadcast();
  if (s.win && !s.win.isDestroyed()) s.win.webContents.send("codeviz:conn-state", { state, ...(error || {}) });
}

const errInfo = (e) => ({ title: e.title || e.message, hint: e.hint || "", kind: e.kind || "", detail: e.detail || "" });

async function connectBackend(id, progress = () => {}) {
  const saved = readConns().find((c) => c.id === id);
  if (!saved) throw new remote.RemoteError("Unknown connection");
  let s = remoteSessions.get(id);
  if (s?.state === "connected") return s;
  if (s?.connecting) return s.connecting;
  s = s || { win: null };
  s.closing = false;
  remoteSessions.set(id, s);
  setState(s, id, "connecting");
  s.connecting = (async () => {
    try {
      const conn = new remote.Connection(saved, remoteIo(progress));
      await conn.connect();
      s.conn = conn;
      writeConns(readConns().map((c) => (c.id === id ? { ...c, last_connected: new Date().toISOString() } : c)));
      setState(s, id, "connected");
      watchTunnel(s, id);
      return s;
    } catch (e) {
      setState(s, id, ["second_factor", "host_key", "key_rejected"].includes(e.kind) ? "signed-out" : "offline", errInfo(e));
      throw e;
    } finally { s.connecting = null; }
  })();
  return s.connecting;
}

function disconnectBackend(id) {
  const s = remoteSessions.get(id);
  if (!s) return;
  s.closing = true;
  if (s.conn) s.conn.close();
  if (s.win && !s.win.isDestroyed()) s.win.close();
  s.win = null;
  setState(s, id, "offline");
  dlog(`remote ${id}: disconnected (the backend keeps running on the box)`);
}

// One window per box (the D-030 way), kept as an option.
async function openRemoteWindow(id, progress) {
  const s = await connectBackend(id, progress);
  if (s.win && !s.win.isDestroyed()) { s.win.focus(); return { focused: true }; }
  const saved = readConns().find((c) => c.id === id);
  authorize(s.conn, id);
  const w = createWindow({ partition: `remote-${id}`, title: `Codeviz — ${saved.name || saved.host}`, allowed: () => s.conn.url });
  s.win = w;
  w.loadURL(s.conn.url);
  w.on("closed", () => { s.win = null; broadcast(); });
  broadcast();
  return { url: s.conn.url };
}

// codeviz-app:// router: `/b/<backend>/...` -> that box (token added here), anything else -> local.
async function routeRequest(req) {
  const u = new URL(req.url);
  const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  if (u.host !== "app") return json(404, { detail: "not found" });
  const headers = new Headers(req.headers);
  headers.delete("x-codeviz-token");                      // the page never supplies tokens
  headers.delete("origin");
  let target;
  const m = /^\/b\/([a-z0-9-]{1,40})(\/.*)$/i.exec(u.pathname);
  if (m) {
    const c = readConns().find((x) => x.id === m[1]);
    const s = remoteSessions.get(m[1]);
    if (!c) return json(404, { detail: "Unknown dev box", error_info: { kind: "backend_unknown", title: "Unknown dev box", hint: "It may have been removed in Settings → Connections." } });
    if (s?.state !== "connected" || !s.conn) {
      const signedOut = s?.state === "signed-out";
      const title = signedOut ? `Signed out of ${c.name || c.host}` : `${c.name || c.host} isn't connected`;
      return json(503, { detail: title, error_info: { kind: "backend_offline", backend: c.id, state: s?.state || "offline", title,
        hint: signedOut ? "Sign in again to continue." : "Connect to it to continue; codebases on this Mac keep working." } });
    }
    target = s.conn.url + m[2] + u.search;
    headers.set("X-Codeviz-Token", s.conn.token);
  } else {
    if (!baseUrl) return json(503, { detail: "Starting…" });
    target = baseUrl + u.pathname + u.search;
  }
  const init = { method: req.method, headers };
  if (!["GET", "HEAD"].includes(req.method)) { init.body = await req.arrayBuffer(); }
  try { return await enet.fetch(target, init); }
  catch (e) { return json(502, { detail: `Couldn't reach the backend: ${e.message}`, error_info: { kind: "backend_offline", backend: m ? m[1] : "local", title: "Couldn't reach the backend", hint: "" } }); }
}

function watchTunnel(s, id) {
  const t = s.conn.tunnel;
  t.on("exit", (code) => {
    if (s.closing || s.conn.tunnel !== t) return;
    dlog(`remote ${id}: tunnel exited (${code}); reconnecting`);
    reconnectLoop(s, id);
  });
}

// Retries with backoff. A box that needs a passcode gets one Terminal sign-in per attempt (the
// attempt waits for it); if that sign-in isn't finished, the loop stops at "signed-out" and the UI
// offers "Sign in again" instead of opening Terminal windows forever.
async function reconnectLoop(s, id) {
  if (s.reconnecting) return;
  s.reconnecting = true;
  setState(s, id, "reconnecting");
  try {
    for (let attempt = 0; !s.closing; attempt++) {
      if (attempt) await new Promise((r) => setTimeout(r, Math.min(30000, 2000 * 2 ** Math.min(attempt, 4))));
      if (s.closing) return;
      try {
        const oldUrl = s.conn.url;
        const r = await s.conn.reconnect({ newPort: attempt >= 2 });
        if (s.win && !s.win.isDestroyed()) { authorize(s.conn, id); if (r.url !== oldUrl) s.win.loadURL(r.url); }
        setState(s, id, "connected");
        if (s.win && !s.win.isDestroyed()) s.win.webContents.send("codeviz:conn-state", { state: "connected", backendRestarted: r.backendRestarted });
        watchTunnel(s, id);
        return;
      } catch (e) {
        dlog(`remote ${id}: reconnect failed: ${e.title || e.message}`);
        if (["second_factor", "host_key", "key_rejected"].includes(e.kind)) { setState(s, id, "signed-out", errInfo(e)); return; }
        setState(s, id, "reconnecting", errInfo(e));
      }
    }
  } finally { s.reconnecting = false; }
}

// ------------------------------------------------------------ window

function createWindow({ partition = null, title = "Codeviz", allowed = () => APP_ORIGIN } = {}) {
  const w = new BrowserWindow({
    width: 1440, height: 920, minWidth: 900, minHeight: 600,
    title,
    titleBarStyle: "hiddenInset",
    trafficLightPosition: { x: 18, y: 22 },
    backgroundColor: nativeTheme.shouldUseDarkColors ? "#08090d" : "#f4f5f8",
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, sandbox: true,
      ...(partition ? { partition } : {}) },
  });
  if (!partition) {
    win = w;
    w.loadFile(path.join(__dirname, "splash.html"));
    w.on("closed", () => { win = null; });
  }
  // Links in chat answers etc. open in the default browser, never inside the app window.
  w.webContents.setWindowOpenHandler(({ url }) => { shell.openExternal(url); return { action: "deny" }; });
  w.webContents.on("will-navigate", (e, url) => {
    const base = allowed();
    if (base && url.startsWith(base)) return;
    if (url.startsWith("file:") && !partition) return;
    e.preventDefault();
    shell.openExternal(url);
  });
  return w;
}

// ------------------------------------------------------------ lifecycle

dlog(`launch ${app.getVersion()} argv=${JSON.stringify(process.argv.slice(1))}`);
repairGitConfigEnv(process.env);

// D-039: an app that launched us may pass git settings as GIT_CONFIG_COUNT/KEY_n/VALUE_n with some
// values empty; launching can drop the empty ones, and git then refuses to run at all ("missing
// config value GIT_CONFIG_VALUE_0"). Give such keys their empty value back (the backend, clones,
// packing a codebase for a dev box and the agent CLIs all inherit this environment).
function repairGitConfigEnv(env) {
  const n = Number.parseInt(env.GIT_CONFIG_COUNT || "0", 10);
  if (!Number.isFinite(n)) { delete env.GIT_CONFIG_COUNT; return; }
  for (let i = 0; i < n; i++) {
    if (!(`GIT_CONFIG_KEY_${i}` in env)) { env.GIT_CONFIG_COUNT = String(i); return; }
    if (!(`GIT_CONFIG_VALUE_${i}` in env)) env[`GIT_CONFIG_VALUE_${i}`] = "";
  }
}
if (!app.requestSingleInstanceLock()) {
  dlog("another instance holds the lock; handing over and quitting");
  app.quit();                                                // the running instance gets our argv
} else {
  // Only an installed app may claim codeviz:// links. A development or test run (`npx electron .`,
  // CODEVIZ_USER_DATA) would register the generic Electron runtime from node_modules, and every
  // codeviz:// link would then open a blank Electron window instead of Codeviz.
  if (app.isPackaged && !process.env.CODEVIZ_USER_DATA) app.setAsDefaultProtocolClient("codeviz");
  app.on("second-instance", (_e, argv) => handleOpen(parseArgs(argv) || parseUrl(argv.find((a) => a.startsWith("codeviz:")) || "")));
  app.on("open-url", (e, url) => { e.preventDefault(); handleOpen(parseUrl(url)); });   // macOS URL scheme
  pendingOpen = parseArgs(process.argv);

  ipcMain.handle("codeviz:reveal", (_e, p) => {
    const target = path.resolve(p);
    if (target !== DATA_DIR && !target.startsWith(DATA_DIR + path.sep)) return false;   // data folder only
    fs.mkdirSync(target, { recursive: true });
    return shell.openPath(target);
  });

  // ---- remote connections (D-030). Only the local window manages them.
  const fromLocal = (e) => win && e.sender === win.webContents;
  const wrapErr = (e) => { const err = new Error(JSON.stringify({ title: e.title || e.message, hint: e.hint || "", detail: e.detail || "" })); return err; };
  ipcMain.handle("codeviz:conn-list", (e) => (fromLocal(e) ? backendList().filter((b) => b.kind === "remote") : []));
  ipcMain.handle("codeviz:backends", (e) => (fromLocal(e) ? backendList() : []));
  ipcMain.handle("codeviz:backend-connect", async (e, id) => {
    if (!fromLocal(e)) return null;
    try { await connectBackend(String(id), progressTo(e.sender, String(id))); return { ok: true }; }
    catch (err) { dlog(`remote ${id}: ${err.title || err.message}`); throw wrapErr(err); }
  });
  ipcMain.handle("codeviz:backend-disconnect", (e, id) => { if (fromLocal(e)) disconnectBackend(String(id)); return true; });
  ipcMain.handle("codeviz:conn-save", async (e, c) => {
    if (!fromLocal(e)) return null;
    try {
      const v = remote.validateConnection(c);
      const list = readConns();
      const old = list.find((x) => x.id === v.id);
      const clash = list.find((x) => x.id !== v.id && x.host === v.host);
      if (clash) throw new remote.RemoteError(`${v.host} already has a connection ("${clash.name || clash.host}")`,
        "One connection per host: edit that one instead (its folders, providers and permissions can all change).");
      writeConns([...list.filter((x) => x.id !== v.id), { ...v, last_connected: old?.last_connected }]);
      // Folders, providers or permissions changed on a connected box: restart its backend now, so
      // narrowing takes effect immediately (the box enforces the new limits on every request).
      const s = remoteSessions.get(v.id);
      const changed = old && remote.launchId("x", old) !== remote.launchId("x", v) || old?.host !== v.host;
      let restarted = false;
      if (s?.state === "connected" && changed) {
        disconnectBackend(v.id);
        connectBackend(v.id, progressTo(e.sender, v.id)).catch(() => {});
        restarted = true;
      } else broadcast();
      return { ...v, restarted };
    } catch (err) { throw wrapErr(err); }
  });
  // Codebases on this Mac that can be copied to a box (D-034).
  ipcMain.handle("codeviz:import-list", async (e) => {
    if (!fromLocal(e) && !sessionFor(e)) return [];
    try {
      const list = await (await fetch(`${baseUrl}/api/repos`)).json();
      return list.map((r) => ({ id: r.id, name: r.repo_name, files: r.stats?.modules || 0, revision: r.revision?.id || "" }));
    } catch { return []; }
  });
  // Copy one of them to a box (Mac -> box only; nothing from the box comes back).
  ipcMain.handle("codeviz:import", async (e, repoId, backendId) => {
    const found = sessionFor(e, fromLocal(e) ? String(backendId || "") : null);
    if (!found) throw wrapErr(new remote.RemoteError("That dev box isn't connected"));
    const [id, s] = found;
    try {
      const list = await (await fetch(`${baseUrl}/api/repos`)).json();
      const repo = list.find((r) => r.id === String(repoId));
      if (!repo) throw new remote.RemoteError("That codebase isn't in Codeviz on this Mac");
      const tgz = await remote.packCodebase(repo, runCmd);
      try {
        const slug = repo.repo_name.toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^[^a-z0-9]+/, "").slice(0, 60) || "codebase";
        const where = await s.conn.importCodebase(`${slug}-${repo.id.slice(-6)}`, tgz);
        dlog(`remote ${id}: copied ${repo.repo_name} to ${where}`);
        return { path: where };
      } finally { fs.rmSync(path.dirname(tgz), { recursive: true, force: true }); }
    } catch (err) { dlog(`remote ${id}: copy failed: ${err.title || err.message}`); throw wrapErr(err); }
  });
  // "Sign in again": from the main window (with an id) or a box's own window.
  ipcMain.handle("codeviz:conn-retry", async (e, id) => {
    if (id && fromLocal(e)) {
      const s = remoteSessions.get(String(id));
      if (s?.conn) { reconnectLoop(s, String(id)); return true; }
      try { await connectBackend(String(id), progressTo(e.sender, String(id))); return true; } catch (err) { throw wrapErr(err); }
    }
    for (const [sid, s] of remoteSessions) {
      if (s.win && !s.win.isDestroyed() && s.win.webContents === e.sender) { reconnectLoop(s, sid); return true; }
    }
    return false;
  });
  // Remove: close its tunnel and shared sign-in, forget it here; optionally stop Codeviz on the box
  // and delete its data there (~/.codeviz: diagrams, chats, copies) — the page confirms first.
  ipcMain.handle("codeviz:conn-remove", async (e, id, opts = {}) => {
    if (!fromLocal(e)) return false;
    id = String(id);
    try {
      if (opts.purge) {
        const s = await connectBackend(id, progressTo(e.sender, id));
        const r = await s.conn.sh(remote.purgeScript());
        if (r.code) throw new remote.RemoteError("Couldn't clean up the dev box", "", r.stderr);
      }
      const s = remoteSessions.get(id);
      disconnectBackend(id);
      if (s?.conn) await s.conn.mux("exit").catch(() => {});
      remoteSessions.delete(id);
      writeConns(readConns().filter((x) => x.id !== id));
      broadcast();
      return true;
    } catch (err) { throw wrapErr(err); }
  });
  ipcMain.handle("codeviz:conn-open", async (e, id) => {
    if (!fromLocal(e)) return null;
    try { return await openRemoteWindow(String(id), progressTo(e.sender, String(id))); }
    catch (err) { dlog(`remote ${id}: ${err.title || err.message}`); throw wrapErr(err); }
  });
  // Export / import connection settings (never tokens: none are stored).
  ipcMain.handle("codeviz:conn-export", async (e) => {
    if (!fromLocal(e)) return null;
    const r = await dialog.showSaveDialog(win, { title: "Export connections", defaultPath: "codeviz-connections.json" });
    if (r.canceled || !r.filePath) return null;
    const out = readConns().map(({ id: _id, last_connected: _l, ...rest }) => rest);
    fs.writeFileSync(r.filePath, JSON.stringify({ codeviz_connections: 1, connections: out }, null, 2) + "\n");
    return { path: r.filePath, count: out.length };
  });
  ipcMain.handle("codeviz:conn-import", async (e) => {
    if (!fromLocal(e)) return null;
    const r = await dialog.showOpenDialog(win, { title: "Import connections", properties: ["openFile"], filters: [{ name: "JSON", extensions: ["json"] }] });
    if (r.canceled || !r.filePaths[0]) return null;
    try {
      const data = JSON.parse(fs.readFileSync(r.filePaths[0], "utf8"));
      const res = remote.mergeConnections(readConns(), data.connections || data);
      writeConns(res.list);
      broadcast();
      return { added: res.added, skipped: res.skipped };
    } catch (err) { throw wrapErr(err.title ? err : new remote.RemoteError("Not a Codeviz connections file", err.message)); }
  });

  // Settings → Integrations (D-038).
  // Source grants for a comparison (D-044). Only the app's own page can add or revoke them.
  ipcMain.handle("codeviz:grant-list", (e, scope) => (fromLocal(e) ? grants.list(GRANTS_FILE, String(scope || "")) : []));
  ipcMain.handle("codeviz:grant-add", (e, g) => {
    if (!fromLocal(e)) return null;
    grants.add(GRANTS_FILE, { scope: g?.scope, machine: g?.machine, repo: g?.repo });
    dlog(`source grant: ${g?.machine}/${g?.repo} for ${g?.scope}`);
    return grants.list(GRANTS_FILE, String(g.scope));
  });
  ipcMain.handle("codeviz:grant-revoke", (e, g) => {
    if (!fromLocal(e)) return null;
    grants.revoke(GRANTS_FILE, { scope: g?.scope, machine: g?.machine, repo: g?.repo });
    return grants.list(GRANTS_FILE, String(g?.scope || ""));
  });
  ipcMain.handle("codeviz:integration-info", (e) => (fromLocal(e) ? {
    gateway: gatewayUrl, tokenFile: AGENT_TOKEN, discovery: DISCOVERY, mcp: mcpCommand(), machines: gatewayMachines() } : null));
  ipcMain.handle("codeviz:integration-rotate", (e) => { if (fromLocal(e)) agentToken({ rotate: true }); return true; });

  ipcMain.handle("codeviz:choose-folder", async () => {
    const r = await dialog.showOpenDialog(win, {
      title: "Choose where Codeviz keeps its data",
      buttonLabel: "Use This Folder",
      properties: ["openDirectory", "createDirectory"],
    });
    return r.canceled ? null : r.filePaths[0];
  });

  // ---- updates (D-023): the page asks, main fetches + verifies + installs. The page never
  // supplies a URL: main re-checks GitHub itself before downloading.
  const updateInfo = () => {
    const appPath = updater.appBundlePath(process.execPath);
    return { version: app.getVersion(), arch: process.arch, usingBundle: USING_BUNDLE, releasesUrl: updater.RELEASES_URL,
      blocker: updater.selfUpdateBlocker({ usingBundle: USING_BUNDLE && app.isPackaged, appPath }) };
  };
  ipcMain.handle("codeviz:update-info", () => updateInfo());
  ipcMain.handle("codeviz:update-check", async () => {
    const r = await updater.checkLatest({ current: app.getVersion(), arch: process.arch });
    dlog(`update check: current=${r.current} latest=${r.latest} newer=${r.newer}`);
    return { ...r, ...updateInfo() };
  });
  // After an in-app update (D-045): say if it failed, and tidy a leftover old copy.
  const reportUpdate = () => {
    const st = updater.takeStatus(UPDATE_STATUS);
    const appPath = updater.appBundlePath(process.execPath);
    if (appPath && fs.existsSync(`${appPath}.old`)) fs.rm(`${appPath}.old`, { recursive: true, force: true }, () => {});
    if (!st) return;
    dlog(`last update: ${st.result} ${st.version} ${st.reason || ""}`);
    if (st.result !== "failed") return;
    dialog.showMessageBox(win, { type: "warning", buttons: ["Download from GitHub", "Later"], defaultId: 0,
      message: `Codeviz ${st.version} couldn't be installed`,
      detail: `${st.reason}. Codeviz ${app.getVersion()} is still installed and working. You can download the update and install it by hand.` })
      .then(({ response }) => { if (response === 0) shell.openExternal(updater.RELEASES_URL); });
  };
  ipcMain.handle("codeviz:update-install", async (e, mode) => {
    const r = await updater.checkLatest({ current: app.getVersion(), arch: process.arch });
    if (!r.newer || !r.asset) throw new Error("No newer release for this Mac");
    const progress = (got, total) => e.sender.send("codeviz:update-progress", { got, total });
    const info = updateInfo();
    if (mode === "download" || info.blocker) {
      // Can't (or shouldn't) replace this copy: save the zip to Downloads and show it.
      const dest = path.join(app.getPath("downloads"), r.asset.name);
      await updater.download(r.asset, dest, { onProgress: progress });
      shell.showItemInFolder(dest);
      dlog(`update downloaded to ${dest}`);
      return { done: "downloaded", path: dest };
    }
    const work = fs.mkdtempSync(path.join(os.tmpdir(), "codeviz-update-"));
    const zip = await updater.download(r.asset, path.join(work, r.asset.name), { onProgress: progress });
    const unpacked = path.join(work, "unpacked");
    execFileSync("ditto", ["-x", "-k", zip, unpacked]);
    const newApp = path.join(unpacked, "Codeviz.app");
    if (!fs.existsSync(path.join(newApp, "Contents", "MacOS"))) throw new Error("Downloaded archive has no Codeviz.app");
    const script = path.join(work, "install.sh");
    fs.writeFileSync(script, updater.installScript({ pid: process.pid, appPath: updater.appBundlePath(process.execPath),
      newAppPath: newApp, logPath: path.join(DATA_DIR, "desktop.log"), statusPath: UPDATE_STATUS, version: r.latest,
      workDir: work }), { mode: 0o755 });
    dlog(`update ${r.latest}: installing via ${script}`);
    spawn("/bin/sh", [script], { detached: true, stdio: "ignore" }).unref();
    setTimeout(() => { app.isQuitting = true; app.quit(); }, 300);
    return { done: "installing", version: r.latest };
  });

  app.whenReady().then(async () => {
    protocol.handle(APP_SCHEME, routeRequest);
    createWindow();
    try {
      baseUrl = await startBackend();
    } catch (err) {
      dialog.showErrorBox("Codeviz couldn't start",
        `${err.message}\n\nProject folder: ${PROJECT_DIR}\nLog: ${path.join(DATA_DIR, "backend.log")}\n` +
        (USING_BUNDLE ? "The first launch needs an internet connection to download Python and packages."
                      : "Codeviz needs `uv` (brew install uv) and the project folder above."));
      app.quit();
      return;
    }
    const req = pendingOpen;
    pendingOpen = null;
    if (win) win.loadURL(`${APP_ORIGIN}/${req ? hashFor(req) : ""}`);
    broadcast();
    startGateway().catch((e) => dlog(`agent gateway failed: ${e.message}`));
    reportUpdate();
  });

  app.on("activate", () => { if (!win && baseUrl) { createWindow(); win.loadURL(`${APP_ORIGIN}/`); } });
  app.on("before-quit", () => { app.isQuitting = true; stopBackend(); });
  app.on("window-all-closed", () => { /* macOS: keep running in the Dock until Quit */ });
}
