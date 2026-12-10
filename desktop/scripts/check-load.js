// Pre-build smoke test: load main.js with a stubbed `electron` module to catch load-time errors
// (e.g. a const read before its declaration — a bug that once made every packaged app hang on
// launch with an invisible error dialog). Run automatically by `npm run build` / `npm run release`.
const Module = require("node:module");
const path = require("node:path");

const stub = {
  app: {
    getPath: () => path.join(require("node:os").tmpdir(), "codeviz-check-load"),
    isPackaged: false, getVersion: () => "0.0.0", requestSingleInstanceLock: () => false,
    quit() {}, on() {}, whenReady: () => new Promise(() => {}), setAsDefaultProtocolClient() {},
  },
  BrowserWindow: class { static getAllWindows() { return []; } }, nativeTheme: {}, shell: {}, dialog: {}, ipcMain: { handle() {} }, session: {},
  protocol: { registerSchemesAsPrivileged() {}, handle() {} }, net: { fetch: () => Promise.reject(new Error("stub")) },
};
const load = Module._load;
Module._load = function (request, ...rest) {
  return request === "electron" ? stub : load.call(this, request, ...rest);
};
require(path.join(__dirname, "..", "main.js"));
console.log("check-load: main.js loads cleanly");
