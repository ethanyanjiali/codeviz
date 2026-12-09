// Release build (D-020): an app with the backend bundled inside, zipped for GitHub Releases.
// Unlike `npm run build`, it does not record the local project folder, so the app runs anywhere
// that has `uv`. Output: dist/Codeviz-<version>-mac-<arch>.zip
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const here = path.join(__dirname, "..");
const pkg = require(path.join(here, "package.json"));
const projectJson = path.join(here, "project.json");
if (fs.existsSync(projectJson)) fs.unlinkSync(projectJson);   // release apps use the bundled backend

execFileSync("npx", ["electron-builder", "--mac", "--dir"], { cwd: here, stdio: "inherit" });

const dist = path.join(here, "dist");
const dir = fs.readdirSync(dist).find((d) => fs.existsSync(path.join(dist, d, "Codeviz.app")));
const arch = dir.replace(/^mac-?/, "") || "x64";
const zip = path.join(dist, `Codeviz-${pkg.version}-mac-${arch}.zip`);
if (fs.existsSync(zip)) fs.unlinkSync(zip);
// ditto keeps the bundle's symlinks and metadata intact (plain zip breaks Electron apps).
execFileSync("ditto", ["-c", "-k", "--sequesterRsrc", "--keepParent", path.join(dist, dir, "Codeviz.app"), zip]);
console.log("release zip ->", zip);
