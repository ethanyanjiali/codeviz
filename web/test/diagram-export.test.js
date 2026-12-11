// Unit tests for web/diagram-export.js (D-048). Run: node --test web/test/
"use strict";
const test = require("node:test");
const assert = require("node:assert");
const { diagramSvg, wrap } = require("../diagram-export.js");

const model = {
  title: "sglang · Scheduler", subtitle: "Codeviz · revision 3bcbf26 · 2026-12-10",
  width: 600, height: 300,
  nodes: [{ x: 150, y: 80, w: 220, h: 64, name: "Request Intake & <Batching>", color: "#6b7aff", icon: '<path d="M1 1"/>' },
    { x: 450, y: 220, w: 220, h: 64, name: "Tokenizer", color: "rgb(10, 20, 30)", ext: true, tag: "entry · outside" }],
  edges: [{ d: "M150,112 C150,160 450,160 450,188" }, { d: "M1,1 L2,2", ext: true }],
  labels: [{ x: 300, y: 150, text: "batches of requests" }, { x: 0, y: 0, text: "" }],
};

test("produces a standalone, escaped SVG with every card, edge and label", () => {
  const s = diagramSvg(model);
  assert.match(s, /^<\?xml/);
  assert.match(s, /<svg xmlns="http:\/\/www.w3.org\/2000\/svg" width="600" height="376"/);   // + header band
  assert.match(s, />Request Intake &amp;</); assert.match(s, />&lt;Batching&gt;</);
  assert.doesNotMatch(s, /<Batching>/);
  assert.equal((s.match(/<g class="node"/g) || []).length, 2);
  assert.equal((s.match(/marker-end="url\(#cvz-arrow\)"/g) || []).length, 2);
  assert.equal((s.match(/<g class="label">/g) || []).length, 1);                           // empty label skipped
  assert.match(s, /stroke-dasharray="5 4"/);                                                 // outside card/edge
  assert.match(s, /entry · outside/);
  assert.doesNotMatch(s, /var\(--/);                                                         // no CSS variables
  assert.doesNotMatch(s, /<script|onload=/i);
});

test("unsafe colours fall back; long names wrap and ellipsize", () => {
  const s = diagramSvg({ ...model, nodes: [{ ...model.nodes[0], color: 'red" onload="x' }] });
  assert.doesNotMatch(s, /onload/);
  assert.match(s, /#6b7aff/);
  const lines = wrap("a very long component name that will not fit in one small card at all", 120, 14.5, 2);
  assert.equal(lines.length, 2);
  assert.ok(lines[1].endsWith("…"));
});
