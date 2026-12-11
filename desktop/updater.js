// In-app updates (D-023): check GitHub Releases, download the zip for this Mac, verify its
// sha256 against the digest GitHub publishes, then swap the app bundle and relaunch.
//
// Pure / injectable pieces (version compare, asset pick, release summary, install script) are
// unit-tested in test/updater.test.js; network and fs effects take `fetchImpl` so tests can fake
// them. main.js owns the IPC wiring and decides whether this copy may replace itself.
"use strict";
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const REPO = require("./package.json").codeviz.updateRepo;          // "owner/name"
const RELEASES_URL = `https://github.com/${REPO}/releases`;
const DOWNLOAD_PREFIX = `https://github.com/${REPO}/releases/download/`;

function parseVersion(v) {
  const m = String(v || "").trim().replace(/^v/i, "").match(/^(\d+)\.(\d+)\.(\d+)/);
  return m ? m.slice(1).map(Number) : null;
}

/** True when version `a` is newer than `b` (major.minor.patch; pre-release tags ignored). */
function isNewer(a, b) {
  const pa = parseVersion(a), pb = parseVersion(b);
  if (!pa || !pb) return false;
  for (let i = 0; i < 3; i++) if (pa[i] !== pb[i]) return pa[i] > pb[i];
  return false;
}

/** The release asset for this Mac: Codeviz-<ver>-mac-<arch>.zip. */
function pickAsset(release, arch) {
  const re = new RegExp(`-mac-${arch}\\.zip$`);
  const a = (release.assets || []).find((x) => re.test(x.name));
  if (!a) return null;
  const digest = /^sha256:([0-9a-f]{64})$/i.exec(a.digest || "");
  return { name: a.name, url: a.browser_download_url, size: a.size, sha256: digest ? digest[1].toLowerCase() : null };
}

function summarize(release, current, arch) {
  const latest = String(release.tag_name || "").replace(/^v/i, "");
  return {
    current, latest, newer: isNewer(latest, current),
    notes: release.body || "", page: release.html_url || RELEASES_URL,
    publishedAt: release.published_at || null, asset: pickAsset(release, arch),
  };
}

async function checkLatest({ current, arch, fetchImpl = fetch }) {
  const r = await fetchImpl(`https://api.github.com/repos/${REPO}/releases/latest`, {
    headers: { Accept: "application/vnd.github+json", "User-Agent": "codeviz-update-check" },
  });
  if (!r.ok) throw new Error(`GitHub answered ${r.status}`);
  return summarize(await r.json(), current, arch);
}

/** Stream the asset to `dest`, reporting progress; refuses foreign URLs and checksum mismatches. */
async function download(asset, dest, { onProgress = () => {}, fetchImpl = fetch } = {}) {
  if (!asset || !String(asset.url).startsWith(DOWNLOAD_PREFIX)) throw new Error("Not a Codeviz release download");
  if (!asset.sha256) throw new Error("Release has no published checksum; download it from GitHub instead");
  const r = await fetchImpl(asset.url, { headers: { "User-Agent": "codeviz-update-check" } });
  if (!r.ok || !r.body) throw new Error(`Download failed (${r.status})`);
  const total = Number(r.headers.get("content-length")) || asset.size || 0;
  const hash = crypto.createHash("sha256");
  const out = fs.createWriteStream(dest);
  let got = 0;
  try {
    for await (const chunk of r.body) {
      hash.update(chunk);
      got += chunk.length;
      if (!out.write(chunk)) await new Promise((res) => out.once("drain", res));
      onProgress(got, total);
    }
  } finally {
    await new Promise((res) => out.end(res));
  }
  const actual = hash.digest("hex");
  if (actual !== asset.sha256) {
    fs.rmSync(dest, { force: true });
    throw new Error("Checksum mismatch: the download was corrupted or tampered with");
  }
  return dest;
}

/** The app bundle this process runs from (…/Codeviz.app) or null when not a bundle. */
function appBundlePath(exePath) {
  const m = /^(.*?\.app)\/Contents\/MacOS\//.exec(exePath || "");
  return m ? m[1] : null;
}

/** Can this copy replace itself? Only release builds whose folder we can write, and only if macOS
 *  lets this app change its own bundle (App Management, macOS 13+). `probe` is for tests. */
function selfUpdateBlocker({ usingBundle, appPath, probe = bundleWritable }) {
  if (!usingBundle) return "This copy runs from your project folder; update it with git pull and restart.";
  if (!appPath) return "Not running from an app bundle.";
  try { fs.accessSync(path.dirname(appPath), fs.constants.W_OK); } catch {
    return `Codeviz can't write to ${path.dirname(appPath)}.`;
  }
  if (appPath.includes("/AppTranslocation/")) return "macOS is running Codeviz from a temporary location; move it to Applications first.";
  if (!probe(appPath)) {
    return "macOS isn't letting Codeviz replace itself. Allow it in System Settings → Privacy & Security → App Management, or download the update.";
  }
  return null;
}

// Write and remove a probe file inside the bundle: fails with EPERM when App Management blocks it.
function bundleWritable(appPath) {
  const f = path.join(appPath, "Contents", ".codeviz-update-probe");
  try { fs.writeFileSync(f, ""); fs.unlinkSync(f); return true; } catch { return false; }
}

/** Shell script run detached after the app quits (D-045). The live app is never removed until the new
 *  copy is complete and verified next to it: stage → verify → two renames (rollback if the second
 *  fails). Whatever happens, it relaunches a working copy and records the outcome in `statusPath`
 *  for the next start to report. */
function installScript({ pid, appPath, newAppPath, logPath, statusPath, version = "", workDir = null }) {
  const q = (s) => `'${String(s).replace(/'/g, `'\\''`)}'`;
  return `#!/bin/sh
exec >> ${q(logPath)} 2>&1
say() { echo "$(date) update: $*"; }
status() { printf '{"result": "%s", "version": %s, "reason": "%s"}\\n' "$1" ${q(JSON.stringify(String(version)))} "$2" > ${q(statusPath)}; }
say "waiting for pid ${pid}"
i=0; while kill -0 ${pid} 2>/dev/null && [ $i -lt 120 ]; do sleep 0.5; i=$((i+1)); done
APP=${q(appPath)}; NEW=${q(newAppPath)}; STAGE="$APP.new"; OLD="$APP.old"
rm -rf "$STAGE" 2>/dev/null
[ -d "$OLD" ] && [ -d "$APP/Contents/MacOS" ] && rm -rf "$OLD" 2>/dev/null
if ! ditto "$NEW" "$STAGE"; then
  say "failed: couldn't copy the new version next to the app"; status failed "couldn't copy the new version next to the app"
elif ! codesign --verify --deep --strict "$STAGE" 2>/dev/null; then
  say "failed: the downloaded app's signature didn't verify"; status failed "the downloaded app's signature didn't verify"
elif ! mv "$APP" "$OLD"; then
  say "failed: macOS didn't allow replacing the app (App Management?)"; status failed "macOS didn't allow replacing the app"
elif ! mv "$STAGE" "$APP"; then
  say "failed: swap failed, restoring"; mv "$OLD" "$APP"; status failed "couldn't move the new version into place"
else
  say "installed"; status installed ""
  rm -rf "$OLD" 2>/dev/null || say "couldn't remove the old copy (removed on next start)"
fi
rm -rf "$STAGE" 2>/dev/null
xattr -dr com.apple.quarantine "$APP" 2>/dev/null
${workDir ? `rm -rf ${q(workDir)}` : `rm -rf ${q(path.dirname(newAppPath))}`}
if [ -d "$APP/Contents/MacOS" ]; then open "$APP"; elif [ -d "$OLD/Contents/MacOS" ]; then mv "$OLD" "$APP" && open "$APP"; fi
`;
}

/** The last install's outcome ({result, version, reason}) once, then forgotten. */
function takeStatus(statusPath) {
  try {
    const s = JSON.parse(fs.readFileSync(statusPath, "utf8"));
    fs.unlinkSync(statusPath);
    return s;
  } catch { return null; }
}

module.exports = { REPO, RELEASES_URL, parseVersion, isNewer, pickAsset, summarize, checkLatest, download,
  appBundlePath, selfUpdateBlocker, bundleWritable, installScript, takeStatus };
