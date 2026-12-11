// Marks the page as running inside the desktop app (CSS leaves room for the traffic lights and
// makes the top bar a window drag region). Exposes only `codevizDesktop.reveal` / `.chooseFolder` / `.connections` / `.backends` / `.integration` / `.onConnState` / `.retryConnection` / `.importList` / `.importCodebase` / `.update` / `.grants` to the page.
"use strict";
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("codevizDesktop", {
  platform: process.platform,
  // Reveal a folder in Finder; main only allows paths inside Codeviz's data folder.
  reveal: (p) => ipcRenderer.invoke("codeviz:reveal", String(p)),
  // Native folder picker (Settings → Storage); resolves to a path or null.
  chooseFolder: () => ipcRenderer.invoke("codeviz:choose-folder"),
  // Remote connections (Settings → Connections, D-030). Errors arrive as JSON {title, hint, detail}.
  connections: {
    list: () => ipcRenderer.invoke("codeviz:conn-list"),
    save: (c) => ipcRenderer.invoke("codeviz:conn-save", c),
    remove: (id, opts) => ipcRenderer.invoke("codeviz:conn-remove", String(id), { purge: !!opts?.purge }),
    exportAll: () => ipcRenderer.invoke("codeviz:conn-export"),
    importAll: () => ipcRenderer.invoke("codeviz:conn-import"),
    open: (id) => ipcRenderer.invoke("codeviz:conn-open", String(id)),
    onProgress: (cb) => ipcRenderer.on("codeviz:conn-progress", (_e, p) => cb(p)),
  },
  // In a remote window: tunnel state changes ("reconnecting" / "connected").
  onConnState: (cb) => ipcRenderer.on("codeviz:conn-state", (_e, s) => cb(s)),
  retryConnection: (id) => ipcRenderer.invoke("codeviz:conn-retry", id),
  // Settings → Integrations (D-038): agent gateway + how to start `codeviz mcp`.
  integration: {
    info: () => ipcRenderer.invoke("codeviz:integration-info"),
    rotateToken: () => ipcRenderer.invoke("codeviz:integration-rotate"),
  },
  // One window, several machines (D-035).
  backends: {
    list: () => ipcRenderer.invoke("codeviz:backends"),
    connect: (id) => ipcRenderer.invoke("codeviz:backend-connect", String(id)),
    disconnect: (id) => ipcRenderer.invoke("codeviz:backend-disconnect", String(id)),
    onChange: (cb) => ipcRenderer.on("codeviz:backends", (_e, list) => cb(list)),
  },
  // Per-comparison read-only source grants for dev-box codebases (D-044).
  grants: {
    list: (scope) => ipcRenderer.invoke("codeviz:grant-list", String(scope)),
    add: (g) => ipcRenderer.invoke("codeviz:grant-add", { scope: String(g.scope), machine: String(g.machine), repo: String(g.repo) }),
    revoke: (g) => ipcRenderer.invoke("codeviz:grant-revoke", { scope: String(g.scope), machine: String(g.machine), repo: String(g.repo) }),
  },
  // Dev-box windows: copy a codebase from this Mac to the box (D-034).
  importList: () => ipcRenderer.invoke("codeviz:import-list"),
  importCodebase: (repoId, backendId) => ipcRenderer.invoke("codeviz:import", String(repoId), backendId ? String(backendId) : null),
  // Updates (Settings → Updates): info, check GitHub, install ("install" swaps the app and
  // relaunches; "download" saves the zip to Downloads), and download progress events.
  update: {
    info: () => ipcRenderer.invoke("codeviz:update-info"),
    check: () => ipcRenderer.invoke("codeviz:update-check"),
    install: (mode) => ipcRenderer.invoke("codeviz:update-install", mode === "download" ? "download" : "install"),
    onProgress: (cb) => ipcRenderer.on("codeviz:update-progress", (_e, p) => cb(p)),
  },
});
window.addEventListener("DOMContentLoaded", () => document.documentElement.classList.add("electron"));
