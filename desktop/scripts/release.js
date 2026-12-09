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

execFileSync("npx", ["electron-builder", "--mac", "--dir"], { cwd: here, stdio: "inherit" });



const dist = path.join(here, "dist");
const dir = fs.readdirSync(dist).find((d) => fs.existsSync(path.join(dist, d, "Codeviz.app")));
const arch = dir.replace(/^mac-?/, "") || "x64";
const uvInApp = path.join(dist, dir, "Codeviz.app", "Contents", "Resources", "vendor", "uv");
console.log("bundled", execFileSync(uvInApp, ["--version"], { encoding: "utf8" }).trim());
const zip = path.join(dist, `Codeviz-${pkg.version}-mac-${arch}.zip`);
if (fs.existsSync(zip)) fs.unlinkSync(zip);
// ditto keeps the bundle's symlinks and metadata intact (plain zip breaks Electron apps).
execFileSync("ditto", ["-c", "-k", "--sequesterRsrc", "--keepParent", path.join(dist, dir, "Codeviz.app"), zip]);
console.log("release zip ->", zip);
