// Source grants (D-044): let one comparison read one dev-box codebase, read-only, without sharing
// the whole connection with every tool ("Let tools on this Mac query this box").
//
// A grant is {scope, machine, repo, ops, created}: `scope` is the comparison id (sent by the backend
// as X-Codeviz-Grant), `machine` the connection id, `repo` the box-side codebase id, `ops` the
// read-only repo tools it allows. The agent gateway calls `allows()` before forwarding a call to an
// unshared connection; only the user (through the app's IPC) adds or revokes grants.
"use strict";
const fs = require("node:fs");

const READ_OPS = ["list_dir", "read_file", "search", "find_symbol"];

function load(file) {
  try {
    const g = JSON.parse(fs.readFileSync(file, "utf8"));
    return Array.isArray(g) ? g.filter((x) => x && x.scope && x.machine && x.repo) : [];
  } catch { return []; }
}

function save(file, grants) {
  fs.writeFileSync(file, JSON.stringify(grants, null, 2), { mode: 0o600 });
}

const same = (a, b) => a.scope === b.scope && a.machine === b.machine && a.repo === b.repo;

function add(file, { scope, machine, repo, ops = READ_OPS }) {
  if (!scope || !machine || !repo || machine === "local") throw new Error("A grant needs a comparison, a dev box and a codebase");
  const okOps = ops.filter((o) => READ_OPS.includes(o));
  const g = load(file).filter((x) => !same(x, { scope, machine, repo }));
  g.push({ scope: String(scope), machine: String(machine), repo: String(repo), ops: okOps, created: new Date().toISOString() });
  save(file, g);
  return g;
}

function revoke(file, { scope, machine, repo }) {
  const g = load(file).filter((x) => !same(x, { scope, machine, repo }));
  save(file, g);
  return g;
}

const list = (file, scope) => load(file).filter((x) => !scope || x.scope === scope);

// Is this gateway call allowed by a grant? Only `/tool` with a granted read-only tool.
function allows(grants, { scope, machine, repo, op, tool }) {
  if (!scope || op !== "/tool" || !READ_OPS.includes(tool)) return false;
  return grants.some((x) => same(x, { scope, machine, repo }) && x.ops.includes(tool));
}

module.exports = { READ_OPS, load, add, revoke, list, allows };
