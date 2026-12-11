// Diagram export (D-048): a standalone, light-themed SVG of the current diagram level, and a PNG
// made from it. `diagramSvg(model)` is pure (no DOM), so it runs in Node tests too; app.js builds
// the model from the laid-out level. `svgToPng` needs a browser.
//
// model = { title, subtitle, width, height,
//           nodes: [{ x, y, w, h, name, color, ext, tag, icon }],   // x/y = centre; icon = SVG path markup
//           edges: [{ d, ext, color }],
//           labels: [{ x, y, text }] }
(function (root) {
  "use strict";
  const FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif";
  const T = { bg: "#f6f7fb", card: "#ffffff", text: "#1c2030", text2: "#5b6178", text3: "#868c9f", line: "#d9dce6", edge: "#a3a9bb" };
  const HEAD = 76, PAD = 24;

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const safeColor = (c) => (/^(#[0-9a-f]{3,8}|rgba?\([\d\s.,%]+\)|hsla?\([\d\s.,%deg]+\)|[a-z]+)$/i.test(String(c || "").trim()) ? String(c).trim() : "#6b7aff");

  // Greedy word wrap by an average glyph width; at most `max` lines, the last one ellipsized.
  function wrap(text, width, px, max = 2) {
    const per = Math.max(4, Math.floor(width / (px * 0.56)));
    const words = String(text || "").split(/\s+/).filter(Boolean), lines = [];
    let cur = "";
    for (const w of words) {
      if (!cur) cur = w;
      else if ((cur + " " + w).length <= per) cur += " " + w;
      else { lines.push(cur); cur = w; }
    }
    if (cur) lines.push(cur);
    if (lines.length > max) { lines.length = max; lines[max - 1] = lines[max - 1].slice(0, per - 1).replace(/\s+\S*$/, "") + "…"; }
    return lines.map((l) => (l.length > per ? l.slice(0, per - 1) + "…" : l));
  }

  function node(n) {
    const c = safeColor(n.color), x = n.x - n.w / 2, y = n.y - n.h / 2;
    const iconX = x + 14, iconY = n.y - 16, textX = x + 58, textW = n.w - 58 - 16;
    const lines = wrap(n.name, textW, 14.5, n.tag ? 1 : 2);
    const lh = 18, top = n.y - ((lines.length - 1) * lh) / 2 + 5 - (n.tag ? 7 : 0);
    return `<g class="node"${n.ext ? ' opacity="0.78"' : ""}>
  <rect x="${x}" y="${y}" width="${n.w}" height="${n.h}" rx="14" fill="${T.card}" stroke="${c}" stroke-opacity="0.45"${n.ext ? ' stroke-dasharray="5 4"' : ""}/>
  <rect x="${x + 14}" y="${y - 1}" width="${Math.max(0, n.w - 28)}" height="2" rx="1" fill="${c}" opacity="0.85"/>
  <rect x="${iconX}" y="${iconY}" width="32" height="32" rx="10" fill="${c}" fill-opacity="0.14"/>
  <g transform="translate(${iconX + 7.5} ${iconY + 7.5}) scale(0.7083)" fill="none" stroke="${c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${n.icon || '<circle cx="12" cy="12" r="5"/>'}</g>
  ${lines.map((l, i) => `<text x="${textX}" y="${top + i * lh}" font-size="14.5" font-weight="600" fill="${T.text}">${esc(l)}</text>`).join("")}
  ${n.tag ? `<text x="${textX}" y="${top + lh}" font-size="11" fill="${T.text3}">${esc(n.tag)}</text>` : ""}
</g>`;
  }

  function label(l) {
    const lines = wrap(l.text, 176, 11.5, 3);
    const w = Math.min(190, Math.max(...lines.map((s) => s.length * 11.5 * 0.56)) + 20), h = lines.length * 15.5 + 7;
    return `<g class="label"><rect x="${l.x - w / 2}" y="${l.y - h / 2}" width="${w}" height="${h}" rx="9" fill="${T.card}" stroke="${T.line}"/>
  ${lines.map((s, i) => `<text x="${l.x}" y="${l.y - h / 2 + 15 + i * 15.5}" font-size="11.5" text-anchor="middle" fill="${T.text}">${esc(s)}</text>`).join("")}</g>`;
  }

  function diagramSvg(m) {
    const W = Math.max(320, Math.ceil(m.width)), H = Math.ceil(m.height) + HEAD;
    const title = wrap(m.title || "Diagram", W - 2 * PAD, 18, 1)[0] || "";
    return `<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" font-family="${esc(FONT)}">
<title>${esc(m.title || "Diagram")}</title>
<defs><marker id="cvz-arrow" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
  <path d="M1,1 L9,5 L1,9" fill="none" stroke="${T.edge}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></marker></defs>
<rect width="100%" height="100%" fill="${T.bg}"/>
<text x="${PAD}" y="34" font-size="18" font-weight="700" fill="${T.text}">${esc(title)}</text>
${m.subtitle ? `<text x="${PAD}" y="56" font-size="12" fill="${T.text2}">${esc(m.subtitle)}</text>` : ""}
<g transform="translate(0 ${HEAD})">
${(m.edges || []).map((e) => `<path d="${esc(e.d)}" fill="none" stroke="${e.color ? safeColor(e.color) : T.edge}" stroke-opacity="${e.color ? 0.55 : 1}" stroke-width="1.6"${e.ext ? ' stroke-dasharray="5 4"' : ""} marker-end="url(#cvz-arrow)"/>`).join("\n")}
${(m.nodes || []).map(node).join("\n")}
${(m.labels || []).filter((l) => l.text).map(label).join("\n")}
</g>
</svg>
`;
  }

  // Browser only: rasterize at `scale`× for crisp text. Resolves to a PNG Blob.
  function svgToPng(svg, scale = 2) {
    return new Promise((resolve, reject) => {
      const w = +(/width="(\d+)"/.exec(svg) || [])[1], h = +(/height="(\d+)"/.exec(svg) || [])[1];
      const img = new Image();
      img.onload = () => {
        const cv = document.createElement("canvas");
        cv.width = Math.round(w * scale); cv.height = Math.round(h * scale);
        const ctx = cv.getContext("2d");
        ctx.scale(scale, scale);
        ctx.drawImage(img, 0, 0, w, h);
        cv.toBlob((b) => (b ? resolve(b) : reject(new Error("Couldn't make the PNG"))), "image/png");
      };
      img.onerror = () => reject(new Error("Couldn't render the diagram"));
      img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
    });
  }

  const api = { diagramSvg, svgToPng, wrap };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.CodevizExport = api;
})(typeof window !== "undefined" ? window : globalThis);
