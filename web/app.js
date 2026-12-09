/* codeviz web UI — plain JS, no build step.
 *
 * One zoomable diagram (D-011). Each level = parts of one scope + links, laid out with dagre
 * and drawn as HTML cards over an SVG edge layer. Click a part -> side panel (Explain / Chat);
 * dive button -> the part's own level (generated on demand by the server, then cached).
 * Long operations return a job; we poll /api/jobs/{id} and stream its log into the UI.
 */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const md = (s) => DOMPurify.sanitize(marked.parse(String(s ?? "")));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const COLORS = ["--c1", "--c2", "--c3", "--c4", "--c5", "--c6", "--c7", "--c8"];
const colorVar = (i) => `var(${COLORS[i % COLORS.length]})`;

/* ------------------------------------------------------------ icons */
const ICON_PATHS = {
  chevron: '<path d="m6 9 6 6 6-6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  minus: '<path d="M5 12h14"/>',
  fit: '<path d="M4 9V5a1 1 0 0 1 1-1h4M15 4h4a1 1 0 0 1 1 1v4M20 15v4a1 1 0 0 1-1 1h-4M9 20H5a1 1 0 0 1-1-1v-4"/>',
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  dive: '<path d="m12 3 9 5-9 5-9-5 9-5z"/><path d="m3 13 9 5 9-5"/>',
  send: '<path d="M12 19V5M5 12l7-7 7 7"/>',
  reset: '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  trash: '<path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/>',
  service: '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/>',
  subsystem: '<rect x="3" y="3" width="8" height="8" rx="2"/><rect x="13" y="3" width="8" height="8" rx="2"/><rect x="3" y="13" width="8" height="8" rx="2"/><rect x="13" y="13" width="8" height="8" rx="2"/>',
  library: '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5z"/><path d="M4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5"/>',
  data: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
  interface: '<path d="M9 2v6M15 2v6M6 8h12v4a6 6 0 0 1-12 0zM12 18v4"/>',
  external: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>',
};
// Single quotes: the value is injected into style="..." attributes.
const iconUrl = (name) => `url('data:image/svg+xml;utf8,${encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICON_PATHS[name] || ICON_PATHS.subsystem}</svg>`)}')`;
const icon = (name) => `<i class="ic" style="--m:${iconUrl(name)}"></i>`;
const hydrateIcons = (root = document) => $$("[data-ic]", root).forEach((el) => el.style.setProperty("--m", iconUrl(el.dataset.ic)));

/* ------------------------------------------------------------ state */
const state = {
  repos: [],
  repo: null,              // repo meta
  path: "",                // current level path ("" = top)
  trail: [],               // [{path, name}] for breadcrumbs below the repo
  level: null,             // current level record {meta, result}
  sel: null,               // selected part id
  view: "explain",
  presets: [],
  provider: JSON.parse(localStorage.getItem("codeviz.provider") || "null"),
  apiKey: "",              // memory only
  cam: { x: 0, y: 0, k: 1 },
  graph: { w: 0, h: 0, nodes: {} },
  chatBusy: {},            // part path -> true while a reply is pending
};

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    const e = new Error(msg); e.status = r.status; throw e;
  }
  return r.json();
}

async function waitJob(job, onLog = () => {}) {
  if (job.cached) return job.result;
  let j = job;
  for (;;) {
    onLog(j.log || []);
    if (j.status === "done") return j.result;
    if (j.status === "error") throw new Error(j.error || "Job failed");
    await sleep(900);
    try { j = await api(`/api/jobs/${job.id}`); } catch { /* transient; keep polling */ }
  }
}

/* ------------------------------------------------------------ provider */
function providerBody() {
  return { ...state.provider, api_key: state.apiKey || null };
}

async function loadPresets() {
  state.presets = await api("/api/presets");
  $("#pvPreset").innerHTML = state.presets.map((p) => `<option value="${esc(p.id)}">${esc(p.label)}</option>`).join("");
  if (!state.provider || !state.presets.some((p) => p.id === state.provider.preset)) applyPreset(state.presets[0].id);
  syncProviderForm();
}

function applyPreset(id) {
  const p = state.presets.find((x) => x.id === id);
  state.provider = { preset: p.id, kind: p.kind, model: p.model || "", base_url: p.base_url || null,
    api_key_env: p.api_key_env || null, effort: p.effort || null, plugin: p.plugin || null };
  saveProvider();
}

function syncProviderForm() {
  const pv = state.provider, p = state.presets.find((x) => x.id === pv.preset);
  $("#pvPreset").value = pv.preset;
  $("#pvModel").value = pv.model || "";
  $("#pvBaseUrl").value = pv.base_url || "";
  $("#pvEffort").value = pv.effort || "";
  $("#pvKey").value = state.apiKey;
  $("#pvBaseRow").classList.toggle("hidden", pv.kind !== "openai_compat");
  $("#pvKeyRow").classList.toggle("hidden", pv.kind === "claude_code" || pv.kind === "plugin");
  $("#pvNote").textContent = p?.note || (p?.api_key_env ? `Key from $${p.api_key_env}${p.key_present ? " (found)" : " (not set)"}` : "");
  const short = pv.kind === "claude_code" ? "Claude · subscription" : pv.kind === "anthropic" ? "Claude API"
    : (p?.label || pv.plugin || pv.kind).split(" (")[0];
  $("#modelName").textContent = pv.model && pv.model !== "default" ? `${short} · ${pv.model}` : short;
  api("/api/models", { method: "POST", body: { ...providerBody(), model: pv.model || "-" } })
    .then((r) => { $("#pvModels").innerHTML = r.models.map((m) => `<option value="${esc(m)}">`).join(""); })
    .catch(() => { $("#pvModels").innerHTML = ""; });
}

function saveProvider() { localStorage.setItem("codeviz.provider", JSON.stringify(state.provider)); }

/* ------------------------------------------------------------ repos */
async function loadRepos() {
  state.repos = await api("/api/repos");
  $("#repoList").innerHTML = state.repos.map((r) =>
    `<div class="pop-item${state.repo?.id === r.id ? " cur" : ""}" data-id="${esc(r.id)}">
      <span>${esc(r.repo_name)}</span><small>${r.stats.modules.toLocaleString()} files</small></div>`).join("")
    || `<div class="note" style="margin:0 4px 6px">No codebases yet.</div>`;
  $$("#repoList .pop-item").forEach((el) => el.onclick = () => { closePopovers(); selectRepo(el.dataset.id); });
  $("#heroRecent").innerHTML = state.repos.slice(0, 5).map((r) => `<button data-id="${esc(r.id)}">${esc(r.repo_name)}</button>`).join("");
  $$("#heroRecent button").forEach((b) => b.onclick = () => selectRepo(b.dataset.id));
}

async function addRepo(source, statusEl) {
  statusEl.classList.remove("hidden");
  statusEl.textContent = "Starting…";
  try {
    const job = await api("/api/repos", { method: "POST", body: { source } });
    const res = await waitJob(job, (log) => { if (log.length) statusEl.textContent = log[log.length - 1]; });
    statusEl.classList.add("hidden");
    closePopovers();
    await loadRepos();
    await selectRepo(res.repo_id);
  } catch (e) {
    statusEl.textContent = e.message;
  }
}

async function selectRepo(id, path = "", sel = null) {
  closePanel(true);
  state.repo = await api(`/api/repos/${id}`);
  localStorage.setItem("codeviz.repo", id);
  $("#repoName").textContent = state.repo.repo_name;
  $("#hero").classList.add("hidden");
  state.trail = await trailFor(path);
  path = state.trail.length ? state.trail[state.trail.length - 1].path : "";
  await openLevel(path, { sel });
  loadRepos();
}

async function trailFor(path) {
  // Rebuild breadcrumb names for a deep path (used when restoring from the URL).
  const trail = [];
  let lp = "";
  for (const pid of path.split("/").filter(Boolean)) {
    try {
      const rec = await api(`/api/repos/${state.repo.id}/level?path=${encodeURIComponent(lp)}`);
      const part = rec.result.parts.find((p) => p.id === pid);
      if (!part) break;
      lp = lp ? `${lp}/${pid}` : pid;
      trail.push({ path: lp, name: part.name });
    } catch { break; }
  }
  return trail;
}

/* ------------------------------------------------------------ levels */
function renderCrumbs() {
  const items = [{ path: "", name: "Overview" }, ...state.trail];
  $("#crumbs").innerHTML = items.length < 2 ? "" : items.map((t, i) =>
    `${i ? '<span class="sep">›</span>' : ""}<a data-path="${esc(t.path)}" class="${i === items.length - 1 ? "cur" : ""}">${esc(t.name)}</a>`).join("");
  $$("#crumbs a:not(.cur)").forEach((a) => a.onclick = () => goUp(a.dataset.path));
}

async function openLevel(path, { sel = null, force = false } = {}) {
  state.path = path;
  state.sel = null;
  renderCrumbs();
  writeHash();
  let rec = null;
  if (!force) {
    try { rec = await api(`/api/repos/${state.repo.id}/level?path=${encodeURIComponent(path)}`); }
    catch (e) { if (e.status !== 404) return showBusyError(e.message, path); }
  }
  if (!rec) {
    clearDiagram();
    const name = state.trail.length ? state.trail[state.trail.length - 1].name : state.repo.repo_name;
    showBusy(path ? `Mapping inside ${name}` : `Mapping ${name}`, "Reading the code structure…");
    try {
      const job = await api(`/api/repos/${state.repo.id}/level`, { method: "POST", body: { provider: providerBody(), path, force } });
      rec = await waitJob(job, (log) => {
        const last = [...log].reverse().find((l) => l && !l.startsWith("Traceback"));
        if (last && state.path === path) $("#busyLine").textContent = last;
      });
    } catch (e) { if (state.path === path) showBusyError(e.message, path); return; }
    if (state.path !== path) return;   // user navigated away meanwhile
  }
  hideBusy();
  state.level = rec;
  renderLevel(rec, true);
  renderMeta(rec.meta);
  if (sel && rec.result.parts.some((p) => p.id === sel)) selectPart(sel);
}

function showBusy(title, line) {
  $("#busy").classList.remove("hidden", "error");
  $("#busyTitle").textContent = title;
  $("#busyLine").textContent = line || "";
  $("#busyRetry").classList.add("hidden");
}
function showBusyError(msg, path) {
  showBusy("Couldn't build this view", msg);
  $("#busy").classList.add("error");
  $("#busyRetry").classList.remove("hidden");
  $("#busyRetry").onclick = () => openLevel(path);
}
function hideBusy() { $("#busy").classList.add("hidden"); }

function clearDiagram() {
  $("#levelMeta").classList.add("hidden");
  $("#nodes").innerHTML = ""; $("#edgeLabels").innerHTML = "";
  $$("#edges g").forEach((g) => g.remove());
  state.graph = { w: 0, h: 0, nodes: {} };
}

const LABEL_MAX_W = 190;
function labelSize(text) {
  // Rough metrics for 11.5px text in a 10px-padded pill that wraps at LABEL_MAX_W (see .elabel).
  const textW = String(text).length * 6.1;
  const lines = Math.max(1, Math.ceil(textW / (LABEL_MAX_W - 20)));
  return { width: Math.min(LABEL_MAX_W, textW + 22), height: lines * 15.5 + 8 };
}

function nodeSize(name) {
  return { width: clamp(Math.round(92 + name.length * 7.6), 170, 270), height: 64 };
}

function renderLevel(rec, enter) {
  const level = rec.result;
  clearDiagram();
  const g = new dagre.graphlib.Graph({ multigraph: true });
  // Edge labels get real size in the layout (dagre reserves space and places them), so labels
  // never overlap each other or cards — even long, wrapped ones on two-way pairs.
  g.setGraph({ rankdir: "TB", nodesep: 48, edgesep: 24, ranksep: 44, marginx: 48, marginy: 48 });
  g.setDefaultEdgeLabel(() => ({}));
  level.parts.forEach((p) => g.setNode(p.id, nodeSize(p.name)));
  level.links.forEach((l, i) => g.setEdge(l.source, l.target, { ...labelSize(l.label), labelpos: "c" }, `e${i}`));
  // D-014: the parent's neighbours of this part, drawn as faded "outside" cards linked to the
  // sub-part they talk to. Inbound ones show where requests enter this level.
  // A neighbour that both sends in and receives gets two cards — an entry above, an exit below —
  // so the level still reads top-to-bottom instead of looping back.
  const byId = Object.fromEntries((rec.meta.externals || []).map((x) => [x.id, x]));
  const externals = {};   // card id -> neighbour
  const extLinks = (level.external_links || []).filter((x) => byId[x.external]).map((x) => {
    const card = `ext:${x.external}:${x.direction}`;
    externals[card] = byId[x.external];
    return x.direction === "in" ? { source: card, target: x.part, label: x.label, entry: true }
                                : { source: x.part, target: card, label: x.label, entry: false };
  });
  const usedExt = new Set(Object.keys(externals));
  usedExt.forEach((id) => g.setNode(id, nodeSize(externals[id].name)));
  extLinks.forEach((l, i) => g.setEdge(l.source, l.target, { ...labelSize(l.label), labelpos: "c" }, `x${i}`));
  dagre.layout(g);
  const gw = g.graph().width, gh = g.graph().height;
  state.graph = { w: gw, h: gh, nodes: {} };

  const colorOf = {};
  level.parts.forEach((p, i) => { colorOf[p.id] = colorVar(i); });
  usedExt.forEach((id) => { colorOf[id] = colorVar(externals[id].index); });

  // nodes
  $("#nodes").innerHTML = level.parts.map((p) => {
    const n = g.node(p.id);
    state.graph.nodes[p.id] = n;
    return `<div class="node" data-id="${esc(p.id)}" style="--c:${colorOf[p.id]};left:${n.x - n.width / 2}px;top:${n.y - n.height / 2}px;width:${n.width}px;height:${n.height}px">
      <div class="node-ic">${icon(p.kind)}</div>
      <div class="node-name">${esc(p.name)}</div>
      ${p.can_dive ? `<button class="dive" title="Dive into ${esc(p.name)}">${icon("dive")}</button>` : ""}
    </div>`;
  }).join("") + [...usedExt].map((id) => {
    const n = g.node(id), x = externals[id];
    state.graph.nodes[id] = n;
    const entry = id.endsWith(":in");
    return `<div class="node ext" data-id="${esc(id)}" style="--c:${colorOf[id]};left:${n.x - n.width / 2}px;top:${n.y - n.height / 2}px;width:${n.width}px;height:${n.height}px">
      <div class="node-ic">${icon(x.kind)}</div>
      <div class="node-name">${esc(x.name)}</div>
      <span class="ext-tag${entry ? " in" : ""}">${entry ? "entry · outside" : "outside"}</span>
    </div>`;
  }).join("");

  // edges
  const svg = $("#edges");
  svg.setAttribute("width", gw); svg.setAttribute("height", gh);
  const NS = "http://www.w3.org/2000/svg";
  level.links.forEach((l, i) => {
    const e = g.edge(l.source, l.target, `e${i}`);
    if (!e) return;
    const d = smoothPath(e.points);
    const grp = document.createElementNS(NS, "g");
    grp.dataset.s = l.source; grp.dataset.t = l.target;
    grp.innerHTML = `<path class="edge" d="${d}" marker-end="url(#arrow)"/><path class="edge-flow" d="${d}" stroke="${colorOf[l.source]}"/>`;
    svg.appendChild(grp);
    const lab = document.createElement("div");
    lab.className = "elabel"; lab.dataset.s = l.source; lab.dataset.t = l.target;
    lab.style.left = `${e.x}px`; lab.style.top = `${e.y}px`;
    lab.textContent = l.label;
    $("#edgeLabels").appendChild(lab);
  });
  extLinks.forEach((l, i) => {
    const e = g.edge(l.source, l.target, `x${i}`);
    if (!e) return;
    const d = smoothPath(e.points);
    const grp = document.createElementNS(NS, "g");
    grp.dataset.s = l.source; grp.dataset.t = l.target;
    grp.innerHTML = `<path class="edge ext" d="${d}" marker-end="url(#arrow)"/><path class="edge-flow${l.entry ? " entry" : ""}" d="${d}" stroke="${colorOf[l.source]}"/>`;
    svg.appendChild(grp);
    const lab = document.createElement("div");
    lab.className = "elabel"; lab.dataset.s = l.source; lab.dataset.t = l.target;
    lab.style.left = `${e.x}px`; lab.style.top = `${e.y}px`;
    lab.textContent = l.label;
    $("#edgeLabels").appendChild(lab);
  });

  bindNodes(level, externals);
  fit(false);
  if (enter) enterAnimation();
}

function smoothPath(pts) {
  // Catmull-Rom through dagre's points -> cubic Béziers.
  let d = `M${pts[0].x},${pts[0].y}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] || pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] || p2;
    d += ` C${p1.x + (p2.x - p0.x) / 6},${p1.y + (p2.y - p0.y) / 6} ${p2.x - (p3.x - p1.x) / 6},${p2.y - (p3.y - p1.y) / 6} ${p2.x},${p2.y}`;
  }
  return d;
}

function bindNodes(level, externals) {
  $$("#nodes .node.ext").forEach((el) => {
    const x = externals[el.dataset.id];
    const parentPath = state.path.split("/").slice(0, -1).join("/");
    el.addEventListener("click", (ev) => { ev.stopPropagation(); hideTip(); goUp(parentPath, x.id); });
    el.addEventListener("mouseenter", () => { if (!state.sel) highlight(el.dataset.id); showTip(el, `Outside this level · ${x.tagline} — click to go there`); });
    el.addEventListener("mouseleave", () => { highlight(state.sel); hideTip(); });
  });
  $$("#nodes .node:not(.ext)").forEach((el) => {
    const part = level.parts.find((p) => p.id === el.dataset.id);
    el.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (ev.target.closest(".dive")) return diveInto(part);
      selectPart(part.id);
    });
    el.addEventListener("dblclick", (ev) => { ev.stopPropagation(); if (part.can_dive) diveInto(part); });
    el.addEventListener("mouseenter", () => { if (!state.sel) highlight(part.id); showTip(el, part.tagline); });
    el.addEventListener("mouseleave", () => { highlight(state.sel); hideTip(); });
  });
}

function highlight(id) {
  $("#edges").classList.toggle("focus", !!id);
  const near = new Set(id ? [id] : []);
  $$("#edges g").forEach((g) => {
    const on = !!id && (g.dataset.s === id || g.dataset.t === id);
    $$("path", g).forEach((p) => p.classList.toggle("hl", on));
    if (on) { near.add(g.dataset.s); near.add(g.dataset.t); }
  });
  $$("#edgeLabels .elabel").forEach((l) => l.classList.toggle("show", !!id && (l.dataset.s === id || l.dataset.t === id)));
  $$("#nodes .node").forEach((n) => n.classList.toggle("dim", !!id && !near.has(n.dataset.id)));
}

/* ------------------------------------------------------------ level provenance */
function renderMeta(meta) {
  const el = $("#levelMeta");
  if (!meta?.model) { el.classList.add("hidden"); return; }
  el.textContent = `Mapped by ${meta.model} · ${ago(meta.created_at)}`;
  el.title = new Date(meta.created_at * 1000).toLocaleString();
  el.classList.remove("hidden");
}
function ago(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  if (s < 86400 * 7) return `${Math.round(s / 86400)} d ago`;
  return new Date(ts * 1000).toLocaleDateString();
}

/* ------------------------------------------------------------ tooltip */
function showTip(el, text) {
  if (!text) return;
  const r = el.getBoundingClientRect(), tip = $("#tooltip");
  tip.textContent = text;
  tip.classList.remove("hidden");
  tip.style.left = `${clamp(r.left + r.width / 2 - tip.offsetWidth / 2, 8, innerWidth - tip.offsetWidth - 8)}px`;
  tip.style.top = `${r.top - tip.offsetHeight - 10}px`;
}
function hideTip() { $("#tooltip").classList.add("hidden"); }

/* ------------------------------------------------------------ camera */
const world = $("#world"), stage = $("#stage");

function applyCam(mode) {
  world.classList.toggle("animate", mode === "animate");
  const { x, y, k } = state.cam;
  world.style.transform = `translate(${x}px, ${y}px) scale(${k})`;
}

function viewport() {
  const panelOpen = $("#panel").classList.contains("open");
  const left = 24, top = 76, right = innerWidth - (panelOpen ? 440 + 40 : 24), bottom = innerHeight - 24;
  return { left, top, w: right - left, h: bottom - top };
}

function fit(animate = true) {
  const v = viewport(), { w, h } = state.graph;
  if (!w) return;
  const k = clamp(Math.min(v.w / w, v.h / h), 0.25, 1.15);
  state.cam = { k, x: v.left + (v.w - w * k) / 2, y: v.top + (v.h - h * k) / 2 };
  applyCam(animate ? "animate" : null);
}

function zoomAt(factor, cx, cy, animate) {
  const { x, y, k } = state.cam, nk = clamp(k * factor, 0.2, 2.5);
  state.cam = { k: nk, x: cx - (cx - x) * (nk / k), y: cy - (cy - y) * (nk / k) };
  applyCam(animate ? "animate" : null);
}

function enterAnimation() {
  world.classList.remove("animate");
  const { x, y, k } = state.cam, { w, h } = state.graph;
  world.style.opacity = "0";
  world.style.transform = `translate(${x + w * k * 0.04}px, ${y + h * k * 0.04}px) scale(${k * 0.92})`;
  requestAnimationFrame(() => requestAnimationFrame(() => {
    world.classList.add("fade");
    world.style.opacity = "1";
    const c = state.cam;                       // read late: a panel may have re-fitted meanwhile
    world.style.transform = `translate(${c.x}px, ${c.y}px) scale(${c.k})`;
    setTimeout(() => world.classList.remove("fade"), 500);
  }));
}

async function exitAnimation(towardId, zoomIn) {
  world.classList.remove("animate");
  world.classList.add("fade");
  const { x, y, k } = state.cam, v = viewport();
  const nk = k * (zoomIn ? 2.4 : 0.7);
  const n = towardId && state.graph.nodes[towardId];
  const cx = n ? n.x : state.graph.w / 2, cy = n ? n.y : state.graph.h / 2;
  // keep the focus point where it is on screen while scaling
  const sx = x + cx * k, sy = y + cy * k;
  world.style.transform = `translate(${sx - cx * nk + (zoomIn ? (v.left + v.w / 2 - sx) * 0.3 : 0)}px, ${sy - cy * nk}px) scale(${nk})`;
  world.style.opacity = "0";
  await sleep(380);
  world.classList.remove("fade");
}

/* ------------------------------------------------------------ navigation */
async function diveInto(part) {
  hideTip();
  const child = state.path ? `${state.path}/${part.id}` : part.id;
  await exitAnimation(part.id, true);
  closePanel(true);
  state.trail = [...state.trail, { path: child, name: part.name }];
  await openLevel(child);
}

async function goUp(path, select = null) {
  const from = state.path.split("/").filter(Boolean);
  const depth = path ? path.split("/").length : 0;
  const selectAfter = select || from[depth] || null;   // default: re-select the part we came out of
  await exitAnimation(null, false);
  closePanel(true);
  state.trail = state.trail.filter((t) => t.path.split("/").length <= depth);
  await openLevel(path, { sel: selectAfter });
}

/* ------------------------------------------------------------ panel */
const partPath = (id) => (state.path ? `${state.path}/${id}` : id);
const partById = (id) => state.level?.result.parts.find((p) => p.id === id);

function selectPart(id) {
  const part = partById(id);
  if (!part) return;
  state.sel = id;
  $$("#nodes .node").forEach((n) => n.classList.toggle("sel", n.dataset.id === id));
  highlight(id);
  hideTip();
  const idx = state.level.result.parts.indexOf(part);
  const panel = $("#panel");
  panel.style.setProperty("--c", colorVar(idx));
  $("#pName").textContent = part.name;
  $("#pTag").textContent = part.tagline;
  $("#pDive").classList.toggle("hidden", !part.can_dive);
  $("#pDive").onclick = () => diveInto(part);
  const wasOpen = panel.classList.contains("open");
  panel.classList.add("open");
  panel.setAttribute("aria-hidden", "false");
  renderExplain(part);
  setView(state.view);
  writeHash();
  if (!wasOpen) fit(true);                     // re-fit into the space left of the panel
}

function closePanel(silent) {
  const panel = $("#panel");
  panel.classList.remove("open");
  panel.setAttribute("aria-hidden", "true");
  state.sel = null;
  $$("#nodes .node").forEach((n) => n.classList.remove("sel"));
  highlight(null);
  if (!silent) { writeHash(); fit(true); }
}

function setView(view) {
  state.view = view;
  // Scoped to the panel's tabs: other segmented controls (Settings → Appearance) share .seg.
  $$(".panel-bar .seg button").forEach((b) => b.classList.toggle("on", b.dataset.view === view));
  const on = $(".panel-bar .seg button.on"), ind = $(".panel-bar .seg-ind");
  ind.style.left = `${on.offsetLeft}px`; ind.style.width = `${on.offsetWidth}px`;
  $("#vExplain").classList.toggle("hidden", view !== "explain");
  $("#vChat").classList.toggle("hidden", view !== "chat");
  if (view === "chat" && state.sel) { loadChat(partPath(state.sel)); setTimeout(() => $("#chatInput").focus(), 50); }
}

function renderExplain(part) {
  const ex = part.explain;
  $("#vExplain").innerHTML = `
    <div class="sec"><h4>What it does</h4><ul class="bullets">${ex.what.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></div>
    ${ex.interfaces.length ? `<div class="sec"><h4>Interfaces</h4><div class="ifaces">${ex.interfaces.map((i) => `
      <div class="iface"><div class="iface-top"><span class="iface-name">${esc(i.name)}</span><span class="badge">${esc(i.kind)}</span></div>
      <div class="iface-desc">${esc(i.description)}</div></div>`).join("")}</div></div>` : ""}
    ${ex.key_terms.length ? `<div class="sec"><h4>Key terms</h4><div class="chips">${ex.key_terms.map((t) => `<span class="chip">${esc(t)}</span>`).join("")}</div></div>` : ""}`;
}

/* ------------------------------------------------------------ chat */
async function loadChat(path) {
  const part = partById(state.sel);
  const crumbs = [state.repo.repo_name, ...state.trail.map((t) => t.name), part.name];
  $("#ctxText").innerHTML = `Context · <b>${esc(crumbs.join(" › "))}</b>`;
  $("#chatSend").disabled = !!state.chatBusy[path];
  if (state.chatBusy[path]) return;            // a reply is on its way; keep the live view
  const rec = await api(`/api/repos/${state.repo.id}/chat?path=${encodeURIComponent(path)}`);
  if (state.sel && partPath(state.sel) === path) renderMessages(rec.messages, part);
}

function renderMessages(messages, part) {
  const box = $("#msgs");
  if (!messages.length) {
    const qs = [`How does ${part.name} work internally?`, `Walk me through what happens when a request reaches ${part.name}.`,
      "Which classes and files matter most here?"];
    box.innerHTML = `<div class="suggest">${qs.map((q) => `<button>${esc(q)}</button>`).join("")}</div>`;
    $$(".suggest button", box).forEach((b) => b.onclick = () => sendChat(b.textContent));
    return;
  }
  box.innerHTML = messages.map(msgHtml).join("");
  box.scrollTop = box.scrollHeight;
}

const msgHtml = (m) => m.role === "user" ? `<div class="msg user">${esc(m.content)}</div>` : `<div class="msg bot">${md(m.content)}</div>`;

async function sendChat(text) {
  text = text.trim();
  if (!state.sel) return;
  const path = partPath(state.sel);
  if (!text || state.chatBusy[path]) return;
  state.chatBusy[path] = true;
  $("#chatSend").disabled = true;
  const box = $("#msgs");
  if ($(".suggest", box)) box.innerHTML = "";
  box.insertAdjacentHTML("beforeend", msgHtml({ role: "user", content: text }) +
    `<div class="msg bot thinking" id="pending"><span class="shimmer">Reading the code…</span><div class="steps"></div></div>`);
  box.scrollTop = box.scrollHeight;
  $("#chatInput").value = ""; autosize();
  const here = () => state.sel && partPath(state.sel) === path;
  try {
    const job = await api(`/api/repos/${state.repo.id}/chat`, { method: "POST", body: { provider: providerBody(), path, message: text } });
    const rec = await waitJob(job, (log) => {
      if (!here()) return;
      const all = log.filter((l) => /^\[\d+\]/.test(l));
      const el = $("#pending .steps");
      if (el) el.innerHTML = all.slice(-4).map((s) => `<div>${esc(s.replace(/^\[\d+\]\s*/, ""))}</div>`).join("");
      const lab = $("#pending .shimmer");
      if (lab && all.length) lab.textContent = `Reading the code · ${all.length} step${all.length > 1 ? "s" : ""}`;
      box.scrollTop = box.scrollHeight;
    });
    delete state.chatBusy[path];
    if (here()) renderMessages(rec.messages, partById(state.sel));
  } catch (e) {
    delete state.chatBusy[path];
    const p = $("#pending");
    if (p && here()) p.outerHTML = `<div class="msg err">${esc(e.message)}</div>`;
  } finally {
    if (here()) $("#chatSend").disabled = false;
  }
}

function autosize() {
  const t = $("#chatInput");
  t.style.height = "auto";
  t.style.height = `${Math.min(t.scrollHeight, 160)}px`;
}

/* ------------------------------------------------------------ URL state */
let lastHash = "";
function writeHash() {
  if (!state.repo) return;
  const q = new URLSearchParams({ repo: state.repo.id });
  if (state.path) q.set("path", state.path);
  if (state.sel) q.set("sel", state.sel);
  if (state.sel && state.view !== "explain") q.set("view", state.view);
  lastHash = `#${q}`;
  history.replaceState(null, "", lastHash);
}

// Deep links (also how the desktop app and integrations drive the UI, see docs/INTEGRATION.md):
//   #repo=<id>[&path=<level>][&sel=<part>][&view=chat]   show a cached repo
//   #open=<local path or git URL>[&path=..][&sel=..]      open by source, indexing it first if needed
//   #settings=<codebases|model|plugins|storage|appearance>  open the settings page (on load)
async function routeHash() {
  if (location.hash === lastHash) return;     // our own replaceState
  const h = Object.fromEntries(new URLSearchParams(location.hash.slice(1)));
  if (h.view === "chat") state.view = "chat";
  if (h.open) return openSource(h.open, h.path || "", h.sel || null);
  if (h.repo && state.repos.some((r) => r.id === h.repo)) return selectRepo(h.repo, h.path || "", h.sel || null);
  return false;
}

async function openSource(source, path = "", sel = null) {
  closePanel(true);
  clearDiagram();
  $("#hero").classList.add("hidden");
  const name = source.replace(/\/+$/, "").split(/[\/:]/).pop().replace(/\.git$/, "");
  showBusy(`Opening ${name}`, source);
  try {
    const job = await api("/api/open", { method: "POST", body: { source } });
    const res = await waitJob(job, (log) => { if (log.length) $("#busyLine").textContent = log[log.length - 1]; });
    hideBusy();
    await loadRepos();
    await selectRepo(res.repo_id, path, sel);
  } catch (e) {
    showBusy(`Couldn't open ${name}`, e.message);
    $("#busy").classList.add("error");
    $("#busyRetry").classList.remove("hidden");
    $("#busyRetry").onclick = () => openSource(source, path, sel);
  }
}

/* ------------------------------------------------------------ theme */
// The <head> script sets data-theme before paint; this keeps the toggle icon in sync and follows
// the OS setting until the user picks a theme explicitly (then the choice is stored).
function syncThemeIcon() {
  const light = document.documentElement.dataset.theme === "light";
  const ic = $("#themeBtn .ic");
  ic.style.setProperty("--m", iconUrl(light ? "moon" : "sun"));   // show what a click switches to
  $("#themeBtn").title = light ? "Switch to dark mode" : "Switch to light mode";
}
function setTheme(theme, remember) {
  document.documentElement.dataset.theme = theme;
  if (remember) localStorage.setItem("codeviz.theme", theme);
  syncThemeIcon();
}

/* ------------------------------------------------------------ settings (D-016) */
function openSettings(section = "codebases") {
  closePopovers();
  $("#settings").classList.remove("hidden");
  if (!window.codevizDesktop?.reveal) $("#plReveal").textContent = "Copy path";
  showSection(section);
}
function closeSettings() { $("#settings").classList.add("hidden"); }

function showSection(sec) {
  $$(".settings-nav a").forEach((a) => a.classList.toggle("on", a.dataset.sec === sec));
  $$(".settings-body section").forEach((s) => s.classList.toggle("hidden", s.dataset.sec !== sec));
  if (sec === "codebases") renderCodebases();
  if (sec === "plugins") renderPlugins();
  if (sec === "model") syncProviderForm();
  if (sec === "appearance") syncThemeSeg();
  if (sec === "storage") renderStorage();
}

/* Storage (D-018): data location, e.g. iCloud Drive */
async function renderStorage() {
  const st = await api("/api/settings");
  state.storage = st;
  $("#stDir").textContent = st.data_dir;
  const inCloud = st.data_dir.includes("/Mobile Documents/com~apple~CloudDocs/");
  $("#stBadge").classList.toggle("hidden", !inCloud);
  $("#stIcloud").classList.toggle("hidden", !st.icloud_suggestion || inCloud);
  $("#stReset").classList.toggle("hidden", !st.default_data_dir || st.data_dir === st.default_data_dir);
  $("#stConfirm").classList.add("hidden");
  $("#stManual").classList.add("hidden");
  $$(".store-actions button").forEach((b) => { b.disabled = !st.configurable; });
}

async function proposeLocation(path) {
  const info = await api(`/api/settings/inspect?path=${encodeURIComponent(path)}`);
  const box = $("#stConfirm");
  box.classList.remove("hidden");
  const here = `<code>${esc(info.path)}</code>`;
  box.innerHTML = info.has_data
    ? `<div>${here} already has Codeviz data (${info.codebases} codebase${info.codebases === 1 ? "" : "s"}) — e.g. from another Mac.</div>
       <div class="store-actions"><button class="btn primary sm" data-mode="use">Use the data there</button>
       <button class="btn sm ghost" data-cancel>Cancel</button></div>`
    : `<div>Move your Codeviz data to ${here}?</div>
       <div class="store-actions"><button class="btn primary sm" data-mode="move">Move data</button>
       <button class="btn sm" data-mode="copy" title="Keep the current folder as a backup">Copy instead</button>
       <button class="btn sm ghost" data-cancel>Cancel</button></div>`;
  $$("[data-mode]", box).forEach((b) => b.onclick = () => applyLocation(info.path, b.dataset.mode, b));
  $("[data-cancel]", box).onclick = () => box.classList.add("hidden");
}

async function applyLocation(path, mode, btn) {
  const box = $("#stConfirm");
  $$("button", box).forEach((b) => { b.disabled = true; });
  if (btn) btn.textContent = mode === "use" ? "Switching…" : mode === "copy" ? "Copying…" : "Moving…";
  try {
    await api("/api/settings/data-location", { method: "POST", body: { path, mode } });
    await renderStorage();
    // Everything shown may come from a different folder now: reload codebases and the view.
    await loadRepos();
    if (state.repos.some((r) => r.id === state.repo?.id)) await selectRepo(state.repo.id, state.path);
    else if (state.repos.length) await selectRepo(state.repos[0].id);
    else { state.repo = null; clearDiagram(); $("#repoName").textContent = "No codebase"; $("#crumbs").innerHTML = ""; }
  } catch (e) {
    box.insertAdjacentHTML("beforeend", `<div class="pl-err">${esc(e.message)}</div>`);
    $$("button", box).forEach((b) => { b.disabled = false; });
  }
}

function syncThemeSeg() {
  const stored = localStorage.getItem("codeviz.theme") || "system";
  $$("[data-theme-opt]").forEach((b) => b.classList.toggle("on", b.dataset.themeOpt === stored));
}

const isGitUrl = (s) => /^(https:\/\/|ssh:\/\/|git@)/.test(s || "");
const shQuote = (s) => `'${String(s).split("'").join("'\\''")}'`;

function openCommands(repo, partIds) {
  // Prefer the git URL when the codebase came from one (portable); else the absolute local path.
  const source = isGitUrl(repo.source) ? repo.source : repo.path;
  const url = `codeviz://open?source=${encodeURIComponent(source)}`;
  const cmd = `open "${url}"`;
  const cli = `open -a Codeviz --args --open ${shQuote(source)}`;
  const parts = partIds.length
    ? `\nTop-level part ids: ${partIds.join(", ")} (append &path=<id> to open inside one, &sel=<id> to select it).` : "";
  const agent = `To show the user the architecture of ${repo.repo_name} as an interactive diagram, run:\n${cmd}${parts}`;
  return { cmd, cli, agent };
}

async function renderCodebases() {
  await loadRepos();
  const box = $("#cbList");
  if (!state.repos.length) { box.innerHTML = `<p class="note">No codebases yet — add one from the repo menu.</p>`; return; }
  const tops = await Promise.all(state.repos.map((r) =>
    api(`/api/repos/${r.id}/level?path=`).then((l) => l.result.parts.map((p) => p.id)).catch(() => [])));
  box.innerHTML = state.repos.map((r, i) => {
    const c = openCommands(r, tops[i]);
    return `<div class="cb" data-id="${esc(r.id)}">
      <div class="cb-head"><div><div class="cb-name">${esc(r.repo_name)}</div>
        <div class="cb-path">${esc(isGitUrl(r.source) ? r.source : r.path)} · ${r.stats.modules.toLocaleString()} files</div></div>
        <button class="icon-btn sm cb-del" title="Remove from Codeviz (keeps the source)">${icon("trash")}</button></div>
      <div class="cmd"><code>${esc(c.cmd)}</code><button class="copy" data-copy="${esc(c.cmd)}" title="Copy">${icon("copy")}</button></div>
      <details class="cb-more"><summary>More ways to open</summary>
        <div class="cmd-label">Command line</div>
        <div class="cmd"><code>${esc(c.cli)}</code><button class="copy" data-copy="${esc(c.cli)}" title="Copy">${icon("copy")}</button></div>
        <div class="cmd-label">Instructions for an agent</div>
        <div class="cmd multi"><code>${esc(c.agent)}</code><button class="copy" data-copy="${esc(c.agent)}" title="Copy">${icon("copy")}</button></div>
        <div class="cmd-label">HTTP API</div>
        <p class="note">POST <code>{"source": …}</code> to <code>/api/open</code> on the URL in
          <code>~/Library/Application Support/Codeviz/server.json</code> — see docs/INTEGRATION.md.</p>
      </details>
    </div>`;
  }).join("");
  $$(".copy", box).forEach((b) => b.onclick = () => copyText(b.dataset.copy, b));
  $$(".cb-del", box).forEach((b) => b.onclick = async () => {
    const id = b.closest(".cb").dataset.id, r = state.repos.find((x) => x.id === id);
    if (!confirm(`Remove ${r.repo_name} from Codeviz? Its diagrams and chats are deleted; the source folder is not touched.`)) return;
    await api(`/api/repos/${id}`, { method: "DELETE" });
    if (state.repo?.id === id) {
      state.repo = null; clearDiagram(); closePanel(true);
      $("#repoName").textContent = "No codebase"; $("#crumbs").innerHTML = "";
    }
    await renderCodebases();
    if (!state.repo && !state.repos.length) $("#hero").classList.remove("hidden");
  });
}

async function copyText(text, btn) {
  try { await navigator.clipboard.writeText(text); }
  catch {
    const t = document.createElement("textarea");
    t.value = text; document.body.appendChild(t); t.select(); document.execCommand("copy"); t.remove();
  }
  if (!btn) return;
  const old = btn.innerHTML;
  btn.innerHTML = btn.classList.contains("copy") ? icon("check") : "Copied";
  btn.classList.add("done");
  setTimeout(() => { btn.innerHTML = old; btn.classList.remove("done"); }, 1400);
}

async function renderPlugins(reload) {
  const info = await api("/api/plugins");
  $("#plDir").textContent = info.dirs[0] || "(no plugins folder)";
  if (reload) await loadPresets();
  const box = $("#plList");
  box.innerHTML = info.plugins.length ? info.plugins.map((p) => `
    <div class="pl ${p.error ? "bad" : ""}">
      <div class="pl-head"><div><div class="cb-name">${esc(p.label)}</div>
        <div class="cb-path">${esc(p.type)} plugin · ${esc(p.path)}</div></div>
        ${p.error ? `<span class="badge err">error</span>` : state.provider?.plugin === p.id
          ? `<span class="badge on">in use</span>` : `<button class="btn sm pl-use" data-id="${esc(p.id)}">Use</button>`}</div>
      ${p.error ? `<div class="pl-err">${esc(p.error)}</div>`
        : `<div class="note">${esc(p.note || "")} Models: ${esc(p.models.join(", "))}</div>`}
    </div>`).join("")
    : `<p class="note">No plugins installed. Examples to copy: <code>examples/plugins/</code> in the project folder.</p>`;
  $$(".pl-use", box).forEach((b) => b.onclick = async () => {
    await loadPresets();
    applyPreset(`plugin:${b.dataset.id}`); syncProviderForm(); renderPlugins();
  });
}

/* ------------------------------------------------------------ popovers */
function togglePopover(id) {
  const el = $(id), open = el.classList.contains("hidden");
  closePopovers();
  if (open) el.classList.remove("hidden");
}
function closePopovers() { $$(".popover").forEach((p) => p.classList.add("hidden")); }

/* ------------------------------------------------------------ wiring */
function wire() {
  hydrateIcons();
  // pan & zoom: drag the canvas to pan; scroll or pinch to zoom
  let drag = null;
  stage.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".node")) return;
    drag = { x: e.clientX, y: e.clientY, cx: state.cam.x, cy: state.cam.y, moved: false };
    stage.setPointerCapture(e.pointerId);
  });
  stage.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    drag.moved = true;
    stage.classList.add("dragging");
    state.cam.x = drag.cx + dx; state.cam.y = drag.cy + dy;
    applyCam();
  });
  stage.addEventListener("pointerup", () => {
    if (drag && !drag.moved && state.sel) closePanel();
    drag = null;
    stage.classList.remove("dragging");
  });
  stage.addEventListener("wheel", (e) => {
    // Scroll (mouse wheel or trackpad) zooms around the cursor; drag pans. Pinch arrives as ctrl+wheel
    // with small deltas, so it gets a stronger factor; line-mode wheels (Firefox) are scaled to pixels.
    e.preventDefault();
    const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
    zoomAt(Math.exp(-dy * (e.ctrlKey ? 0.01 : 0.0025)), e.clientX, e.clientY);
  }, { passive: false });
  $("#zoomIn").onclick = () => zoomAt(1.25, innerWidth / 2, innerHeight / 2, true);
  $("#zoomOut").onclick = () => zoomAt(0.8, innerWidth / 2, innerHeight / 2, true);
  $("#zoomFit").onclick = () => fit(true);
  addEventListener("resize", () => fit(false));

  // theme
  syncThemeIcon();
  $("#themeBtn").onclick = () => setTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light", true);
  matchMedia("(prefers-color-scheme: light)").addEventListener("change", (e) => {
    if (!localStorage.getItem("codeviz.theme")) setTheme(e.matches ? "light" : "dark", false);
  });

  // top bar
  $("#repoBtn").onclick = (e) => { e.stopPropagation(); togglePopover("#repoPop"); };
  $("#modelBtn").onclick = (e) => { e.stopPropagation(); openSettings("model"); };
  $("#settingsBtn").onclick = (e) => { e.stopPropagation(); openSettings("codebases"); };
  $("#settingsClose").onclick = closeSettings;
  $("#settings").addEventListener("click", (e) => { if (e.target.id === "settings") closeSettings(); });
  $$(".settings-nav a").forEach((a) => a.onclick = () => showSection(a.dataset.sec));
  $("#plReload").onclick = () => renderPlugins(true);
  $("#plGuideCopy").onclick = async () => {
    // Write the guide into the plugins folder, then copy a prompt that points an agent at it (D-019).
    const { path } = await api("/api/plugins/guide", { method: "POST" });
    copyText(`Build a Codeviz provider plugin for <the tool you want, e.g. our internal Codex CLI>. ` +
      `Follow the instructions in ${path} exactly, install the plugin in that folder, and run its test commands.`,
      $("#plGuideCopy"));
  };
  $("#stIcloud").onclick = () => proposeLocation(state.storage.icloud_suggestion);
  $("#stReset").onclick = () => proposeLocation(state.storage.default_data_dir);
  $("#stChoose").onclick = async () => {
    if (window.codevizDesktop?.chooseFolder) {
      const dir = await window.codevizDesktop.chooseFolder();
      if (dir) proposeLocation(dir);
    } else { $("#stManual").classList.remove("hidden"); $("#stInput").focus(); }
  };
  $("#stManual").onsubmit = (e) => { e.preventDefault(); const v = $("#stInput").value.trim(); if (v) proposeLocation(v); };
  $("#plReveal").onclick = () => {
    const dir = $("#plDir").textContent;
    if (window.codevizDesktop?.reveal) window.codevizDesktop.reveal(dir); else copyText(dir, $("#plReveal"));
  };
  $$("[data-theme-opt]").forEach((b) => b.onclick = () => {
    const opt = b.dataset.themeOpt;
    if (opt === "system") {
      localStorage.removeItem("codeviz.theme");
      setTheme(matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark", false);
    } else setTheme(opt, true);
    syncThemeSeg();
  });
  $$(".popover").forEach((p) => p.addEventListener("click", (e) => e.stopPropagation()));
  document.addEventListener("click", closePopovers);
  $("#addForm").onsubmit = (e) => { e.preventDefault(); const v = $("#addInput").value.trim(); if (v) addRepo(v, $("#addStatus")); };
  $("#heroForm").onsubmit = (e) => {
    e.preventDefault();
    const v = $("#heroInput").value.trim();
    if (!v) return;
    let st = $(".hero-card .status-line");
    if (!st) { st = document.createElement("div"); st.className = "status-line"; $(".hero-card").appendChild(st); }
    addRepo(v, st);
  };

  // provider form
  $("#pvPreset").onchange = (e) => { applyPreset(e.target.value); syncProviderForm(); };
  const upd = () => {
    Object.assign(state.provider, { model: $("#pvModel").value.trim(), base_url: $("#pvBaseUrl").value.trim() || null,
      effort: $("#pvEffort").value || null });
    state.apiKey = $("#pvKey").value;
    saveProvider(); syncProviderForm();
  };
  ["#pvModel", "#pvBaseUrl", "#pvKey"].forEach((s) => $(s).addEventListener("change", upd));
  $("#pvEffort").onchange = upd;

  // panel
  $("#pClose").onclick = () => closePanel();
  $$(".panel-bar .seg button").forEach((b) => b.onclick = () => { setView(b.dataset.view); writeHash(); });
  $("#chatForm").onsubmit = (e) => { e.preventDefault(); sendChat($("#chatInput").value); };
  $("#chatInput").addEventListener("input", autosize);
  $("#chatInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendChat($("#chatInput").value); }
  });
  $("#chatReset").onclick = async () => {
    const path = partPath(state.sel);
    if (state.chatBusy[path]) return;
    await api(`/api/repos/${state.repo.id}/chat?path=${encodeURIComponent(path)}`, { method: "DELETE" });
    loadChat(path);
  };
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.target.closest("textarea, input")) return;
    if (!$("#settings").classList.contains("hidden")) return closeSettings();
    if (!$$(".popover").every((p) => p.classList.contains("hidden"))) return closePopovers();
    if (state.sel) return closePanel();
    if (state.trail.length) goUp(state.trail.length > 1 ? state.trail[state.trail.length - 2].path : "");
  });
}

(async function main() {
  wire();
  await loadPresets();
  await loadRepos();
  addEventListener("hashchange", routeHash);
  const want = new URLSearchParams(location.hash.slice(1)).get("settings");   // #settings=<section>
  const routed = await routeHash();
  if (want) openSettings(want);
  if (routed !== false) return;
  const id = localStorage.getItem("codeviz.repo");
  if (id && state.repos.some((r) => r.id === id)) await selectRepo(id);
  else if (state.repos.length) await selectRepo(state.repos[0].id);
  else $("#hero").classList.remove("hidden");
})();
