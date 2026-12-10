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

test("ssh errors are explained by kind; host keys are never auto-accepted", () => {
  const k = (s) => R.explainSsh(s, "devbox").kind;
  assert.equal(k("Host key verification failed."), "host_key");
  assert.equal(k("Permission denied (publickey)."), "key_rejected");
  assert.equal(k("devbox: Permission denied (keyboard-interactive)."), "second_factor");
  assert.equal(k("Authenticated using \"publickey\" with partial success.\nPermission denied (keyboard-interactive)."), "second_factor");
  assert.equal(k("Permission denied (publickey,password)."), "second_factor");
  assert.equal(k("ssh: Could not resolve hostname devbox"), "unknown_host");
  assert.equal(k("connect to host devbox port 22: Operation timed out"), "unreachable");
  assert.match(R.explainSsh("Permission denied (publickey).", "devbox").title, /rejected/);
  assert.ok(R.SSH_OPTS.includes("StrictHostKeyChecking=yes") && R.SSH_OPTS.includes("BatchMode=yes"));
});

test("shared sign-in options: control connection on every call; Terminal script never relaxes host keys", () => {
  const o = R.sshOpts("/Users/me/.codeviz/ssh/%C");
  assert.ok(o.includes("ControlMaster=auto") && o.includes("ControlPath=/Users/me/.codeviz/ssh/%C") && o.includes("ControlPersist=8h"));
  assert.ok(o.includes("BatchMode=yes"));
  assert.deepEqual(R.sshOpts(null), R.SSH_OPTS);
  const s = R.signInScript("/usr/bin/ssh", "devbox", "/Users/me/.codeviz/ssh/%C");
  assert.match(s, /'ControlMaster=yes'/);
  assert.match(s, /'StrictHostKeyChecking=yes'/);
  assert.match(s, /'-f' '-N' '--' 'devbox'/);
  assert.doesNotMatch(s, /BatchMode/);
  assert.throws(() => R.signInScript("/usr/bin/ssh", "-oProxyCommand=x", "/x/%C"));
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

test("a box that wants a second factor: one Terminal sign-in, then the same step is retried", async () => {
  const io = fakeIo({ installed: true });
  const base = io.ssh;
  let signedIn = false, signIns = 0, checks = 0;
  io.controlPath = "/tmp/cv/%C";
  io.signInPollMs = 1;
  io.signIn = async (host, cp) => { signIns++; assert.equal(host, "devbox"); assert.equal(cp, "/tmp/cv/%C"); setTimeout(() => { signedIn = true; }, 5); };
  io.ssh = async (args, o) => {
    if (args.includes("-O")) {
      const op = args[args.indexOf("-O") + 1];
      io.calls.push({ mux: op, args });
      if (op === "check") { checks++; return { code: signedIn ? 0 : 255, stdout: "", stderr: "" }; }
      return { code: 0, stdout: "", stderr: "" };
    }
    if (!signedIn) return { code: 255, stdout: "", stderr: "Authenticated using \"publickey\" with partial success.\ndevbox: Permission denied (keyboard-interactive)." };
    return base(args, o);
  };
  const c = new R.Connection(CONN, io);
  const r = await c.connect();
  assert.equal(signIns, 1);
  assert.ok(checks >= 1);
  assert.ok(io.calls.filter((x) => x.args && !x.mux).every((x) => x.args.includes("ControlPath=/tmp/cv/%C")), "every call shares the sign-in");
  // multiplexed tunnel = a forward on the control connection, not an ssh -N process
  assert.ok(!io.calls.some((x) => x.tunnel));
  const fwd = io.calls.find((x) => x.mux === "forward");
  assert.ok(fwd.args.includes("127.0.0.1:50123:127.0.0.1:41234") && fwd.args.indexOf("--") < fwd.args.indexOf("devbox"));
  assert.equal(r.url, "http://127.0.0.1:50123");
  c.close();
  await new Promise((res) => setTimeout(res, 5));
  assert.ok(io.calls.some((x) => x.mux === "cancel"), "closing cancels the forward");
});

test("key rejected or host key untrusted never opens Terminal", async () => {
  for (const stderr of ["Permission denied (publickey).", "Host key verification failed."]) {
    const io = fakeIo();
    io.controlPath = "/tmp/cv/%C";
    let opened = false;
    io.signIn = async () => { opened = true; };
    io.ssh = async () => ({ code: 255, stdout: "", stderr });
    await assert.rejects(new R.Connection(CONN, io).connect(), (e) => e.kind !== "second_factor");
    assert.equal(opened, false);
  }
});

test("mux tunnel reports exit when the control connection is gone", async () => {
  let alive = true;
  const fake = { mux: async (op) => ({ code: op === "check" && !alive ? 255 : 0 }) };
  const t = new R.MuxTunnel(fake, "127.0.0.1:1:127.0.0.1:2");
  let exited = null;
  t.on("exit", (code) => { exited = code; });
  await t.poll(); assert.equal(exited, null);
  alive = false;
  await t.poll(); assert.equal(exited, 255);
  assert.ok(t.killed);
});

test("connection MCP server list: validated, passed as --mcp-server only with the MCP switch, part of the launch id", () => {
  const conn = R.validateConnection({ ...CONN, caps: ["mcp"], mcp_servers: ["docs-search", " docs-search ", "claude.ai Docs"] });
  assert.deepEqual(conn.mcp_servers, ["docs-search", "claude.ai Docs"]);
  const s = R.backendScript({ sha: "a".repeat(64), conn, python: "/usr/bin/python3", launch: "x" });
  assert.match(s, /'--mcp-server' 'docs-search' '--mcp-server' 'claude.ai Docs'/);
  const noMcp = R.validateConnection({ ...CONN, caps: ["web"], mcp_servers: ["docs-search"] });
  assert.doesNotMatch(R.backendScript({ sha: "a".repeat(64), conn: noMcp, python: "/usr/bin/python3", launch: "x" }), /--mcp-server/);
  assert.notEqual(R.launchId("a".repeat(64), conn), R.launchId("a".repeat(64), { ...conn, mcp_servers: [] }));
  // connections saved before D-032 keep their launch id (no needless backend restart)
  const old = R.validateConnection(CONN);
  assert.equal(R.launchId("a".repeat(64), old), "a".repeat(16) + "-" + require("node:crypto").createHash("sha256")
    .update(JSON.stringify([old.roots, old.providers, old.caps])).digest("hex").slice(0, 12));
  assert.throws(() => R.validateConnection({ ...CONN, mcp_servers: ["$(x)"] }));
});
