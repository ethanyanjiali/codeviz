// Build step: record where the Python project lives, so the packaged app can start the backend.
// (The app runs the backend from this folder with `uv`; it does not bundle Python — see D-015.)
const fs = require("node:fs");
const path = require("node:path");
const projectDir = process.env.CODEVIZ_PROJECT || path.resolve(__dirname, "..", "..");
fs.writeFileSync(path.join(__dirname, "..", "project.json"), JSON.stringify({ projectDir }, null, 2) + "\n");
console.log("project.json ->", projectDir);
