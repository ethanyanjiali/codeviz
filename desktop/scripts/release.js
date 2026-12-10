// Release build (D-020): an app with the backend bundled inside, zipped for GitHub Releases.
// Unlike `npm run build`, it does not record the local project folder, so the app runs anywhere
// (uv is bundled too, D-022). Output: dist/Codeviz-<version>-mac-<arch>.zip
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const here = path.join(__dirname, "..");
const pkg = require(path.join(here, "package.json"));
const projectJson = path.join(here, "project.json");
if (fs.existsSync(projectJson)) fs.unlinkSync(projectJson);   // release apps use the bundled backend

// Bundle uv (D-022): pinned official release for this Mac's arch, checksum-verified.
const UV_VERSION = "0.13.13";
function fetchUv() {
  const triple = `${process.arch === "arm64" ? "aarch64" : "x86_64"}-apple-darwin`;
  const vendor = path.join(here, "vendor");
  const out = path.join(vendor, "uv");
  const stamp = path.join(vendor, ".uv-version");
  if (fs.existsSync(out) && fs.existsSync(stamp) && fs.readFileSync(stamp, "utf8").trim() === `${UV_VERSION} ${triple}`) return;
  const base = `https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-${triple}.tar.gz`;
  const tmp = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "codeviz-uv-"));
  const tgz = path.join(tmp, "uv.tar.gz");
  execFileSync("curl", ["-fsSL", "-o", tgz, base]);
  const expected = execFileSync("curl", ["-fsSL", `${base}.sha256`], { encoding: "utf8" }).trim().split(/\s+/)[0];
  const actual = require("node:crypto").createHash("sha256").update(fs.readFileSync(tgz)).digest("hex");
  if (expected !== actual) throw new Error(`uv checksum mismatch: expected ${expected}, got ${actual}`);
  execFileSync("tar", ["-xzf", tgz, "-C", tmp]);
  fs.mkdirSync(vendor, { recursive: true });
  fs.copyFileSync(path.join(tmp, `uv-${triple}`, "uv"), out);
  fs.chmodSync(out, 0o755);
  fs.writeFileSync(stamp, `${UV_VERSION} ${triple}\n`);
  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(`bundling uv ${UV_VERSION} (${triple}), sha256 verified`);
}
fetchUv();

// Signing + notarization (D-042). Found at build time from this Mac's keychain, never committed:
// - a "Developer ID Application" certificate -> sign with hardened runtime (build/entitlements.mac.plist)
// - a notarytool keychain profile (CODEVIZ_NOTARY_PROFILE, default "codeviz") -> notarize + staple.
// No certificate: ad-hoc build as before (users must approve it once in Privacy & Security).
// Certificate but no profile: stop, unless CODEVIZ_ALLOW_UNNOTARIZED=1 (local test builds).
function developerId() {
  const out = execFileSync("security", ["find-identity", "-v", "-p", "codesigning"], { encoding: "utf8" });
  const m = out.match(/"Developer ID Application: ([^"]+)"/);
  return m ? m[1] : null;
}
function hasNotaryProfile(profile) {
  try { execFileSync("xcrun", ["notarytool", "history", "--keychain-profile", profile], { stdio: "ignore" }); return true; }
  catch { return false; }
}
const ident = developerId();
const profile = process.env.CODEVIZ_NOTARY_PROFILE || "codeviz";
const ebArgs = ["electron-builder", "--mac", "--dir"];
const ebEnv = { ...process.env };
let notarize = false;
if (ident) {
  notarize = hasNotaryProfile(profile);
  if (!notarize && process.env.CODEVIZ_ALLOW_UNNOTARIZED !== "1") {
    console.error(`Signing certificate found but no notarytool profile "${profile}". Create it once with:\n` +
      `  xcrun notarytool store-credentials ${profile} --apple-id <your Apple ID> --team-id <team id>\n` +
      `or set CODEVIZ_ALLOW_UNNOTARIZED=1 for a signed-only local test build.`);
    process.exit(1);
  }
  ebEnv.CSC_NAME = ident;
  ebArgs.push("-c.mac.identity=" + ident, "-c.mac.hardenedRuntime=true",
    "-c.mac.entitlements=build/entitlements.mac.plist", "-c.mac.entitlementsInherit=build/entitlements.mac.plist",
    "-c.mac.notarize=" + notarize);
  if (notarize) {
    ebEnv.APPLE_KEYCHAIN_PROFILE = profile;
    // No APPLE_KEYCHAIN: notarytool stores profiles where it finds them by default; a path breaks that.
  }
  console.log(`signing with Developer ID${notarize ? " + notarizing (takes a few minutes)" : " (NOT notarized)"}`);
} else {
  console.log("no Developer ID certificate: ad-hoc build (not notarized)");
}
execFileSync("npx", ebArgs, { cwd: here, stdio: "inherit", env: ebEnv });



const dist = path.join(here, "dist");
const dir = fs.readdirSync(dist).find((d) => fs.existsSync(path.join(dist, d, "Codeviz.app")));
const arch = dir.replace(/^mac-?/, "") || "x64";
const uvInApp = path.join(dist, dir, "Codeviz.app", "Contents", "Resources", "vendor", "uv");
console.log("bundled", execFileSync(uvInApp, ["--version"], { encoding: "utf8" }).trim());
const appPath = path.join(dist, dir, "Codeviz.app");
if (ident) {
  execFileSync("codesign", ["--verify", "--deep", "--strict", appPath], { stdio: "inherit" });
  if (notarize) {
    execFileSync("xcrun", ["stapler", "validate", appPath], { stdio: "inherit" });
    execFileSync("spctl", ["--assess", "--type", "execute", "-vv", appPath], { stdio: "inherit" });
  }
}
const zip = path.join(dist, `Codeviz-${pkg.version}-mac-${arch}.zip`);
if (fs.existsSync(zip)) fs.unlinkSync(zip);
// ditto keeps the bundle's symlinks and metadata intact (plain zip breaks Electron apps).
execFileSync("ditto", ["-c", "-k", "--sequesterRsrc", "--keepParent", path.join(dist, dir, "Codeviz.app"), zip]);
console.log("release zip ->", zip);
