// Copy the built app to /Applications (replacing an older copy) and register its URL scheme.
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const dist = path.join(__dirname, "..", "dist");
const built = fs.readdirSync(dist).map((d) => path.join(dist, d, "Codeviz.app")).find((p) => fs.existsSync(p));
if (!built) throw new Error("Build first: npm run build");
const dest = "/Applications/Codeviz.app";
fs.rmSync(dest, { recursive: true, force: true });
execFileSync("ditto", [built, dest]);
execFileSync("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister", ["-f", dest]);
console.log("Installed", dest);
