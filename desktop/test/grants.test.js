// Unit tests for desktop/grants.js (D-044): per-comparison, per-repo, read-only grants.
"use strict";
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const grants = require("../grants");

const tmp = () => path.join(fs.mkdtempSync(path.join(os.tmpdir(), "cvg-")), "source-grants.json");

test("a grant allows only read-only /tool calls for its comparison, machine and repo", () => {
  const f = tmp();
  grants.add(f, { scope: "cmp-1", machine: "box", repo: "r1" });
  const g = grants.load(f);
  const ok = { scope: "cmp-1", machine: "box", repo: "r1", op: "/tool", tool: "read_file" };
  assert.equal(grants.allows(g, ok), true);
  for (const tool of grants.READ_OPS) assert.equal(grants.allows(g, { ...ok, tool }), true);
  assert.equal(grants.allows(g, { ...ok, tool: "run_command" }), false);   // never the shell
  assert.equal(grants.allows(g, { ...ok, op: "/ask" }), false);            // not other endpoints
  assert.equal(grants.allows(g, { ...ok, op: "/overview" }), false);
  assert.equal(grants.allows(g, { ...ok, repo: "r2" }), false);            // another codebase
  assert.equal(grants.allows(g, { ...ok, machine: "box2" }), false);
  assert.equal(grants.allows(g, { ...ok, scope: "cmp-2" }), false);        // another comparison
  assert.equal(grants.allows(g, { ...ok, scope: "" }), false);
});

test("revoking removes the grant; adding twice keeps one; local machine can't be granted", () => {
  const f = tmp();
  grants.add(f, { scope: "cmp-1", machine: "box", repo: "r1" });
  grants.add(f, { scope: "cmp-1", machine: "box", repo: "r1" });
  grants.add(f, { scope: "cmp-2", machine: "box", repo: "r1" });
  assert.equal(grants.list(f, "cmp-1").length, 1);
  grants.revoke(f, { scope: "cmp-1", machine: "box", repo: "r1" });
  assert.equal(grants.list(f, "cmp-1").length, 0);
  assert.equal(grants.list(f, "cmp-2").length, 1);
  assert.throws(() => grants.add(f, { scope: "cmp-1", machine: "local", repo: "r1" }));
  assert.deepEqual(grants.load(path.join(os.tmpdir(), "missing-cvg.json")), []);
  assert.equal((fs.statSync(f).mode & 0o777).toString(8), "600");
});

test("ops outside the read-only set are dropped", () => {
  const f = tmp();
  grants.add(f, { scope: "s", machine: "box", repo: "r", ops: ["read_file", "run_command"] });
  assert.deepEqual(grants.load(f)[0].ops, ["read_file"]);
});
