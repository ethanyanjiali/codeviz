// Unit tests for desktop/updater.js (D-023). Run: npm test (node --test, no Electron needed).
"use strict";
const test = require("node:test");
const assert = require("node:assert");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const u = require("../updater");
const { execFileSync } = require("node:child_process");

const PREFIX = `https://github.com/${u.REPO}/releases/download/`;
const release = (tag, assets, body = "notes") => ({ tag_name: tag, body, html_url: "page", assets });
const asset = (name, sha = "a".repeat(64)) => ({ name, size: 3, browser_download_url: PREFIX + "v1/" + name, digest: `sha256:${sha}` });

test("isNewer compares major.minor.patch numerically", () => {
  assert.ok(u.isNewer("0.6.1", "0.6.0"));
  assert.ok(u.isNewer("v0.10.0", "0.9.9"));
  assert.ok(u.isNewer("1.0.0", "0.99.99"));
  assert.ok(!u.isNewer("0.6.0", "0.6.0"));
  assert.ok(!u.isNewer("0.5.9", "0.6.0"));
  assert.ok(!u.isNewer("garbage", "0.6.0"));
});

test("pickAsset chooses this arch's zip and parses the digest", () => {
  const r = release("v0.6.1", [asset("Codeviz-0.6.1-mac-x64.zip"), asset("Codeviz-0.6.1-mac-arm64.zip", "b".repeat(64))]);
  assert.deepStrictEqual(u.pickAsset(r, "arm64").sha256, "b".repeat(64));
  assert.strictEqual(u.pickAsset(r, "ia32"), null);
  assert.strictEqual(u.pickAsset(release("v1", [{ name: "Codeviz-1-mac-arm64.zip", browser_download_url: "x" }]), "arm64").sha256, null);
});

test("checkLatest summarizes the GitHub answer", async () => {
  const fetchImpl = async (url) => {
    assert.ok(url.endsWith(`/repos/${u.REPO}/releases/latest`));
    return { ok: true, json: async () => release("v0.7.0", [asset("Codeviz-0.7.0-mac-arm64.zip")]) };
  };
  const r = await u.checkLatest({ current: "0.6.0", arch: "arm64", fetchImpl });
  assert.strictEqual(r.latest, "0.7.0");
  assert.ok(r.newer);
  assert.strictEqual(r.asset.name, "Codeviz-0.7.0-mac-arm64.zip");
  await assert.rejects(u.checkLatest({ current: "0.6.0", arch: "arm64", fetchImpl: async () => ({ ok: false, status: 403 }) }), /403/);
});

function fakeDownload(bytes) {
  return async () => ({ ok: true, headers: new Map([["content-length", String(bytes.length)]]),
    body: (async function* () { yield bytes.subarray(0, 2); yield bytes.subarray(2); })() });
}

test("download verifies the sha256 and reports progress", async () => {
  const data = Buffer.from("zip!");
  const sha = crypto.createHash("sha256").update(data).digest("hex");
  const dest = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "cvu-")), "a.zip");
  const seen = [];
  await u.download({ url: PREFIX + "v1/a.zip", sha256: sha, size: 4 }, dest,
    { fetchImpl: fakeDownload(data), onProgress: (g, t) => seen.push([g, t]) });
  assert.deepStrictEqual(fs.readFileSync(dest), data);
  assert.deepStrictEqual(seen, [[2, 4], [4, 4]]);
});

test("download rejects bad checksums, foreign URLs and missing digests", async () => {
  const dest = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "cvu-")), "a.zip");
  await assert.rejects(u.download({ url: PREFIX + "v1/a.zip", sha256: "0".repeat(64) }, dest,
    { fetchImpl: fakeDownload(Buffer.from("zip!")) }), /Checksum mismatch/);
  assert.ok(!fs.existsSync(dest));
  await assert.rejects(u.download({ url: "https://evil.example/a.zip", sha256: "0".repeat(64) }, dest), /Not a Codeviz/);
  await assert.rejects(u.download({ url: PREFIX + "v1/a.zip", sha256: null }, dest), /checksum/);
});

test("appBundlePath and selfUpdateBlocker", () => {
  assert.strictEqual(u.appBundlePath("/Applications/Codeviz.app/Contents/MacOS/Codeviz"), "/Applications/Codeviz.app");
  assert.strictEqual(u.appBundlePath("/usr/local/bin/electron"), null);
  assert.match(u.selfUpdateBlocker({ usingBundle: false, appPath: "/x/Codeviz.app" }), /project folder/);
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "cvu-"));
  assert.strictEqual(u.selfUpdateBlocker({ usingBundle: true, appPath: path.join(dir, "Codeviz.app"), probe: () => true }), null);
  assert.match(u.selfUpdateBlocker({ usingBundle: true, appPath: "/private/var/folders/x/AppTranslocation/y/Codeviz.app" }) || "", /./);
});

test("installScript stages and verifies before swapping, quoting paths", () => {
  const s = u.installScript({ pid: 42, appPath: "/Applications/Code viz's.app", newAppPath: "/tmp/w/unpacked/Codeviz.app",
    logPath: "/l.log", statusPath: "/s.json", version: "1.2.3" });
  assert.match(s, /kill -0 42/);
  assert.match(s, /APP='\/Applications\/Code viz'\\''s\.app'/);
  assert.match(s, /ditto "\$NEW" "\$STAGE"/);
  assert.match(s, /codesign --verify --deep --strict "\$STAGE"/);
  assert.doesNotMatch(s, /rm -rf "\$APP"/);          // never deletes the live app (the 0.10.x bug)
  assert.match(s, /open "\$APP"/);
});

// Run the real script against throwaway bundles (macOS: needs ditto + codesign).
const darwin = process.platform === "darwin";
function scenario({ lockApp = false, signedNew = true }) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "cvu-")), app = path.join(dir, "Codeviz.app");
  fs.mkdirSync(path.join(app, "Contents", "MacOS"), { recursive: true });
  fs.writeFileSync(path.join(app, "Contents", "MacOS", "old"), "old");
  const work = path.join(dir, "work"), newApp = path.join(work, "unpacked", "Codeviz.app");
  fs.mkdirSync(path.dirname(newApp), { recursive: true });
  fs.mkdirSync(path.join(newApp, "Contents", "MacOS"), { recursive: true });
  fs.copyFileSync("/usr/bin/true", path.join(newApp, "Contents", "MacOS", "Codeviz"));
  fs.writeFileSync(path.join(newApp, "Contents", "Info.plist"), `<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict><key>CFBundleExecutable</key><string>Codeviz</string><key>CFBundleIdentifier</key><string>test.codeviz</string></dict></plist>`);
  if (signedNew) execFileSync("codesign", ["-s", "-", "--force", newApp]);                 // ad-hoc: verifies
  else fs.writeFileSync(path.join(newApp, "Contents", "MacOS", "extra"), "x");             // unsigned: doesn't
  if (lockApp) execFileSync("chflags", ["uchg", app]);
  const status = path.join(dir, "status.json"), log = path.join(dir, "log");
  const sh = path.join(dir, "install.sh");
  // `open` is replaced so the test doesn't launch anything.
  fs.writeFileSync(sh, u.installScript({ pid: 999999, appPath: app, newAppPath: newApp, logPath: log, statusPath: status,
    version: "9.9.9", workDir: work }).replace(/\bopen "\$APP"/g, `echo opened "$APP"`));
  execFileSync("/bin/sh", [sh]);
  if (lockApp) execFileSync("chflags", ["nouchg", app]);
  return { dir, app, st: u.takeStatus(status), log: fs.readFileSync(log, "utf8") };
}

test("install: success swaps in the new app and relaunches it", { skip: !darwin }, () => {
  const r = scenario({});
  assert.equal(r.st.result, "installed");
  assert.ok(fs.existsSync(path.join(r.app, "Contents", "Info.plist")));          // the new copy
  assert.ok(!fs.existsSync(path.join(r.app, "Contents", "MacOS", "old")));
  assert.ok(!fs.existsSync(`${r.app}.old`) && !fs.existsSync(`${r.app}.new`));
  assert.match(r.log, /opened/);
});

test("install: when macOS won't let the app move, the old app is untouched and relaunched", { skip: !darwin }, () => {
  const r = scenario({ lockApp: true });
  assert.equal(r.st.result, "failed");
  assert.match(r.st.reason, /didn't allow replacing/);
  assert.equal(fs.readFileSync(path.join(r.app, "Contents", "MacOS", "old"), "utf8"), "old");
  assert.ok(!fs.existsSync(`${r.app}.new`));
  assert.match(r.log, /opened/);
});

test("install: an unverifiable download is refused before touching the app", { skip: !darwin }, () => {
  const r = scenario({ signedNew: false });
  assert.equal(r.st.result, "failed");
  assert.match(r.st.reason, /signature/);
  assert.equal(fs.readFileSync(path.join(r.app, "Contents", "MacOS", "old"), "utf8"), "old");
});

test("selfUpdateBlocker reports App Management blocking", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "cvb-")), app = path.join(dir, "Codeviz.app");
  fs.mkdirSync(path.join(app, "Contents"), { recursive: true });
  assert.equal(u.selfUpdateBlocker({ usingBundle: true, appPath: app }), null);
  assert.match(u.selfUpdateBlocker({ usingBundle: true, appPath: app, probe: () => false }), /App Management/);
});
