// Marks the page as running inside the desktop app (CSS leaves room for the traffic lights and
// makes the top bar a window drag region). Exposes only `codevizDesktop.reveal` / `.chooseFolder` to the page.
"use strict";
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("codevizDesktop", {
  platform: process.platform,
  // Reveal a folder in Finder; main only allows paths inside Codeviz's data folder.
  reveal: (p) => ipcRenderer.invoke("codeviz:reveal", String(p)),
  // Native folder picker (Settings → Storage); resolves to a path or null.
  chooseFolder: () => ipcRenderer.invoke("codeviz:choose-folder"),
});
window.addEventListener("DOMContentLoaded", () => document.documentElement.classList.add("electron"));
