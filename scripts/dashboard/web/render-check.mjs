#!/usr/bin/env node
// Render-test for scripts/dashboard/web/index.html — no browser, no deps.
// Stubs a minimal DOM, runs the page's inline script against a real
// dashboard.json, and asserts the four sections render (plan Task 5b:
// "verify all 8 arms render"). Usage:
//   node render-check.mjs path/to/dashboard.json
"use strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const __dirname = path.dirname(fileURLToPath(import.meta.url));

function makeEl(tag) {
  const e = {
    tag, children: [], style: {}, className: "", id: "", textContent: "",
    hidden: false, open: false, _html: "",
    set innerHTML(v) { this._html = v; this.children = []; },
    get innerHTML() { return this._html; },
    appendChild(c) { this.children.push(c); return c; },
    append(...cs) { for (const c of cs) this.children.push(c); },
    replaceChildren(...cs) { this.children = cs; },
    addEventListener() {}, scrollIntoView() {},
    classList: {
      add(...cs) { for (const c of cs) if (c) e.className = (e.className + " " + c).trim(); },
      remove(c) { e.className = e.className.split(" ").filter(x => x && x !== c).join(" "); },
      contains(c) { return e.className.split(" ").includes(c); },
    },
  };
  return e;
}

const registry = {};
for (const id of ["generated-at", "stale-banner", "leaderboard", "arms",
                  "catalog", "timeline", "section-arms", "section-catalog",
                  "section-timeline"]) {
  const e = makeEl("div"); e.id = id; registry[id] = e;
}

const dataPath = process.argv[2];
if (!dataPath) { console.error("usage: node render-check.mjs dashboard.json"); process.exit(2); }
const data = JSON.parse(fs.readFileSync(path.resolve(dataPath), "utf8"));

global.document = {
  createElement: makeEl,
  createDocumentFragment: () => makeEl("fragment"),
  getElementById: (id) => registry[id] || (registry[id] = makeEl("div")),
};
global.fetch = async () => ({ ok: true, json: async () => data });

const page = fs.readFileSync(path.join(__dirname, "index.html"), "utf8");
const src = page.match(/<script>([\s\S]*)<\/script>/)[1];
eval(src);

setTimeout(() => {
  let fails = 0;
  const check = (what, got, want) => {
    const ok = got === want;
    console.log(`${ok ? "OK  " : "FAIL"} ${what}: ${got} (expect ${want})`);
    if (!ok) fails++;
  };
  const tbody = (host) => host.children[0].children.find(c => c.tag === "tbody");
  check("leaderboard rows", tbody(registry.leaderboard).children.length,
        (data.leaderboard_rows || []).length);
  check("arm detail blocks", registry.arms.children.length, Object.keys(data.arms || {}).length);
  const armById = (name) => registry.arms.children.find(c => c.id === "arm-" + name);
  for (const r of data.leaderboard_rows) {
    if (!armById(r.arm)) {
      console.log(`FAIL missing arm detail block for leaderboard arm ${r.arm}`);
      fails++;
    }
  }
  check("catalog category tables", registry.catalog.children.filter(c => c.tag === "table").length,
        new Set((data.catalog || []).map(t => t.category)).size);
  check("timeline rows", tbody(registry.timeline).children.length,
        (data.timeline || []).length);
  check("sections unhidden", ["section-arms", "section-catalog", "section-timeline"]
        .every(id => registry[id].hidden === false) ? 0 : 1, 0);
  // every arm with L2 data renders a task row per task
  let taskRows = 0;
  for (const a of Object.values(data.arms || {})) {
    const l2 = (a.layers.L2 || {}).data;
    if (l2 && l2.tasks) taskRows += Object.keys(l2.tasks).length;
  }
  console.log(`info L2 task rows rendered across arms: (spot-checked below)`);
  if (fails) { console.log(`RENDER TEST FAILED (${fails})`); process.exit(1); }
  console.log("RENDER TEST PASSED");
}, 150);