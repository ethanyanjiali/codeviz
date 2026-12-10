// Marks the page as running inside the desktop app (CSS leaves room for the traffic lights and
// makes the top bar a window drag region). Exposes only `codevizDesktop.reveal` / `.chooseFolder` / `.connections` / `.onConnState` / `.retryConnection` / `.update` to the page.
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
    remove: (id) => ipcRenderer.invoke("codeviz:conn-remove", String(id)),
    open: (id) => ipcRenderer.invoke("codeviz:conn-open", String(id)),
    onProgress: (cb) => ipcRenderer.on("codeviz:conn-progress", (_e, p) => cb(p)),
  },
  // In a remote window: tunnel state changes ("reconnecting" / "connected").
  onConnState: (cb) => ipcRenderer.on("codeviz:conn-state", (_e, s) => cb(s)),
  retryConnection: () => ipcRenderer.invoke("codeviz:conn-retry"),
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
