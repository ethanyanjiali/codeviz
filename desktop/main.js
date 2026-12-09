// Codeviz desktop shell (D-015).
//
// Starts the Python backend (`uv run codeviz --port <free port>`) from the project folder,
// waits until it answers, and shows the web UI in a native window. Also the entry point for
// integrations (docs/INTEGRATION.md):
//   - URL scheme:  codeviz://open?source=<path or git URL>[&path=<level>][&sel=<part>]
//   - CLI args:    Codeviz --open <path or git URL> [--path <level>] [--select <part>]
//   - Discovery:   <userData>/server.json = {url, port, pid, api} while the app runs
// A second launch hands its request to the running instance (single-instance lock).
"use strict";

const { app, BrowserWindow, nativeTheme, shell, dialog, ipcMain } = require("electron");
const { spawn, execFileSync } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const updater = require("./updater");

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
  return { source: argv[i + 1], path: get("--path"), sel: get("--select") };
}

function parseUrl(url) {
  try {
    const u = new URL(url);
    if (u.protocol !== "codeviz:") return null;
    const q = u.searchParams;
    if ((u.hostname || u.pathname.replace(/^\/+/, "")) !== "open" || !q.get("source")) return null;
    return { source: q.get("source"), path: q.get("path") || "", sel: q.get("sel") || q.get("select") || "" };
  } catch { return null; }
}

function hashFor(req) {
  const q = new URLSearchParams({ open: req.source });
  if (req.path) q.set("path", req.path);
  if (req.sel) q.set("sel", req.sel);
  return `#${q}`;
}

function handleOpen(req) {
  if (!req) return;
  if (!win || !baseUrl) { pendingOpen = req; return; }
  if (win.isMinimized()) win.restore();
  win.show(); win.focus();
  win.loadURL(baseUrl + hashFor(req));                      // same page + new hash -> UI's hashchange router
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
  const env = { ...process.env, PATH: shellPath, CODEVIZ_HOME: DATA_DIR, PYTHONUNBUFFERED: "1" };
  const uvArgs = ["run", "--project", PROJECT_DIR];
  if (USING_BUNDLE) {
    // Never write into the (signed, possibly read-only) app bundle: keep the venv in user data,
    // and install exactly the bundled lockfile.
    env.UV_PROJECT_ENVIRONMENT = path.join(DATA_DIR, "venv");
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
  fs.writeFileSync(DISCOVERY, JSON.stringify({ url, port, pid: process.pid, api: 1 }, null, 2));
  return url;
}

function setSplash(text) {
  if (!win) return;
  const js = `(() => { const el = document.getElementById("status"); if (el) el.textContent = ${JSON.stringify(text)}; })()`;
  const run = () => win && win.webContents.executeJavaScript(js).catch(() => {});
  if (win.webContents.isLoading()) win.webContents.once("did-finish-load", run); else run();
}

function stopBackend() {
  try { fs.unlinkSync(DISCOVERY); } catch { /* already gone */ }
  if (backend) {
    try { process.kill(-backend.pid, "SIGTERM"); } catch { /* exited */ }
    backend = null;
  }
}

// ------------------------------------------------------------ window

function createWindow() {
  win = new BrowserWindow({
    width: 1440, height: 920, minWidth: 900, minHeight: 600,
    title: "Codeviz",
    titleBarStyle: "hiddenInset",
    trafficLightPosition: { x: 18, y: 22 },
    backgroundColor: nativeTheme.shouldUseDarkColors ? "#08090d" : "#f4f5f8",
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, sandbox: true },
  });
  win.loadFile(path.join(__dirname, "splash.html"));
  // Links in chat answers etc. open in the default browser, never inside the app window.
  win.webContents.setWindowOpenHandler(({ url }) => { shell.openExternal(url); return { action: "deny" }; });
  win.webContents.on("will-navigate", (e, url) => {
    if (baseUrl && url.startsWith(baseUrl)) return;
    if (url.startsWith("file:")) return;
    e.preventDefault();
    shell.openExternal(url);
  });
  win.on("closed", () => { win = null; });
}

// ------------------------------------------------------------ lifecycle

dlog(`launch ${app.getVersion()} argv=${JSON.stringify(process.argv.slice(1))}`);
if (!app.requestSingleInstanceLock()) {
  dlog("another instance holds the lock; handing over and quitting");
  app.quit();                                                // the running instance gets our argv
} else {
  app.setAsDefaultProtocolClient("codeviz");
  app.on("second-instance", (_e, argv) => handleOpen(parseArgs(argv) || parseUrl(argv.find((a) => a.startsWith("codeviz:")) || "")));
  app.on("open-url", (e, url) => { e.preventDefault(); handleOpen(parseUrl(url)); });   // macOS URL scheme
  pendingOpen = parseArgs(process.argv);

  ipcMain.handle("codeviz:reveal", (_e, p) => {
    const target = path.resolve(p);
    if (target !== DATA_DIR && !target.startsWith(DATA_DIR + path.sep)) return false;   // data folder only
    fs.mkdirSync(target, { recursive: true });
    return shell.openPath(target);
  });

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
      newAppPath: newApp, logPath: path.join(DATA_DIR, "desktop.log") }), { mode: 0o755 });
    dlog(`update ${r.latest}: installing via ${script}`);
    spawn("/bin/sh", [script], { detached: true, stdio: "ignore" }).unref();
    setTimeout(() => { app.isQuitting = true; app.quit(); }, 300);
    return { done: "installing", version: r.latest };
  });

  app.whenReady().then(async () => {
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
    if (win) win.loadURL(baseUrl + (req ? hashFor(req) : ""));
  });

  app.on("activate", () => { if (!win && baseUrl) { createWindow(); win.loadURL(baseUrl); } });
  app.on("before-quit", () => { app.isQuitting = true; stopBackend(); });
  app.on("window-all-closed", () => { /* macOS: keep running in the Dock until Quit */ });
}
