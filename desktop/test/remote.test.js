// Unit tests for desktop/remote.js (D-030). Run: npm test.
"use strict";
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const R = require("../remote");

const CONN = { host: "devbox", roots: ["~/src/llvm-project"], providers: ["claude_code"], caps: ["web"] };

test("hosts can't inject ssh options or shell", () => {
  for (const bad of ["-oProxyCommand=x", "a;b", "a b", "$(x)", "", "host\nx"]) assert.throws(() => R.validateHost(bad));
  for (const ok of ["devbox", "me@devbox.example.com", "dev-box_1"]) assert.equal(R.validateHost(ok), ok);
});

test("connections need absolute, non-escaping roots and drop shell from caps", () => {
  assert.throws(() => R.validateConnection({ ...CONN, roots: [] }));
  assert.throws(() => R.validateConnection({ ...CONN, roots: ["src"] }));
  assert.throws(() => R.validateConnection({ ...CONN, roots: ["/a/../etc"] }));
  const v = R.validateConnection({ ...CONN, caps: ["web", "shell", "mcp"] });
  assert.deepEqual(v.caps, ["web", "mcp"]);
});

test("ssh errors are explained; host keys are never auto-accepted", () => {
  assert.match(R.explainSsh("Host key verification failed.", "devbox").title, /host key/);
  assert.match(R.explainSsh("Permission denied (publickey).", "devbox").title, /refused/);
  assert.ok(R.SSH_OPTS.includes("StrictHostKeyChecking=yes") && R.SSH_OPTS.includes("BatchMode=yes"));
});

test("probe parsing and platforms", () => {
  const p = R.parseProbe("Linux x86_64\nPY /usr/bin/python3.14 3.14\nHOME=/home/me\n");
  assert.deepEqual(p, { os: "Linux", arch: "x86_64", python: "/usr/bin/python3.14", pythonVersion: "3.14", home: "/home/me" });
  assert.equal(R.platformFor(p), "x86_64-manylinux_2_28");
  assert.throws(() => R.parseProbe("Linux x86_64\nHOME=/h\n"), /Python/);
  assert.throws(() => R.platformFor({ os: "SunOS", arch: "sparc" }));
});

test("backend script: loopback, port 0, token file, no token value", () => {
  const conn = R.validateConnection(CONN);
  const s = R.backendScript({ sha: "a".repeat(64), conn, python: "/usr/bin/python3.14", launch: R.launchId("a".repeat(64), conn) });
  assert.match(s, /--port' '0'/);
  assert.match(s, /--token-file/);
  assert.match(s, /--root' ~\/'src\/llvm-project'/);
  assert.match(s, /--allow-provider' 'claude_code'/);
  assert.doesNotMatch(s, /0\.0\.0\.0/);
  // launch id changes with config, so a backend started with other roots/providers isn't reused
  assert.notEqual(R.launchId("a".repeat(64), conn), R.launchId("a".repeat(64), { ...conn, providers: [] }));
});

test("protocol check", () => {
  const h = { app: "codeviz", mode: "remote", protocol: R.PROTOCOL, features: R.REQUIRED_FEATURES };
  assert.equal(R.checkProtocol(h), h);
  assert.throws(() => R.checkProtocol({ ...h, protocol: { name: "codeviz-remote", version: 2 } }), /different Codeviz protocol/);
  assert.throws(() => R.checkProtocol({ ...h, mode: "local" }));
  assert.throws(() => R.checkProtocol({ ...h, features: [] }), /missing/);
});

function fakeIo({ installed = false } = {}) {
  const calls = [];
  const tgz = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "cv-")), "b.tgz");
  fs.writeFileSync(tgz, "bundle");
  const io = {
    calls,
    ssh: async (args, { input } = {}) => {
      const cmd = args[args.length - 1];
      calls.push({ args, cmd, input: input ? String(input) : null });
      if (cmd.includes("uname -sm")) return { code: 0, stdout: "Linux x86_64\nPY /usr/bin/python3.14 3.14\nHOME=/home/me\n", stderr: "" };
      if (cmd.startsWith("sh -c 'test -f")) return { code: installed ? 0 : 1, stdout: "", stderr: "" };
      if (cmd.includes("serve")) return { code: 0, stdout: JSON.stringify({ pid: 9, port: 41234 }) + "\n", stderr: "" };
      return { code: 0, stdout: "", stderr: "" };
    },
    spawnTunnel: (args) => { calls.push({ tunnel: args }); return { killed: false, kill() { this.killed = true; }, on() {} }; },
    freePort: async () => 50123,
    fetch: async () => ({ json: async () => ({ app: "codeviz", mode: "remote", protocol: R.PROTOCOL, features: R.REQUIRED_FEATURES }) }),
    buildBundle: async () => ({ tgz, sha: "b".repeat(64) }),
    log: () => {},
  };
  return io;
}

test("connect: install, token via stdin only, backend, loopback tunnel", async () => {
  const io = fakeIo();
  const c = new R.Connection(CONN, io);
  const r = await c.connect();
  assert.equal(r.url, "http://127.0.0.1:50123");
  assert.equal(r.token.length, 64);
  const all = JSON.stringify(io.calls.map((x) => x.args || x.tunnel));
  assert.ok(!all.includes(r.token), "token never in argv");
  const tok = io.calls.find((x) => x.input && x.input.trim() === r.token);
  assert.ok(tok && tok.cmd.includes("umask 077"), "token written through stdin, 0600");
  assert.ok(io.calls.some((x) => x.cmd && x.cmd.includes("checksum mismatch") && x.input === "bundle"), "bundle streamed + verified");
  const t = io.calls.find((x) => x.tunnel).tunnel;
  assert.ok(t.includes("127.0.0.1:50123:127.0.0.1:41234") && t.includes("ExitOnForwardFailure=yes"));
  assert.ok(t.indexOf("--") < t.indexOf("devbox"), "host after --");
});

test("connect skips the copy when the bundle is already installed; reconnect rotates the token", async () => {
  const io = fakeIo({ installed: true });
  const c = new R.Connection(CONN, io);
  const first = await c.connect();
  assert.ok(!io.calls.some((x) => x.cmd && x.cmd.includes("checksum mismatch")));
  const r = await c.reconnect();
  assert.notEqual(c.token, first.token);
  assert.equal(r.url, first.url);
});
