const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const nodes = new Map();
function node(selector) {
  if (!nodes.has(selector)) nodes.set(selector, {
    value: "", children: [], handlers: {},
    addEventListener(event, handler) { this.handlers[event] = handler; },
    replaceChildren() { this.children = []; },
    append(child) { this.children.push(child); },
    classList: { add() {}, remove() {}, toggle() {} },
  });
  return nodes.get(selector);
}
const posts = [], searches = [];
let saved = { person: "Demo Person", exclude: "sample", person_history: ["Demo Person"], exclude_history: ["sample"] };
let failSave = false;
const context = {
  URLSearchParams, location: { search: "?session=demo" },
  document: { querySelector: node, querySelectorAll: () => [], createElement: () => ({}), addEventListener() {} },
  setTimeout: () => 0, clearTimeout() {},
  fetch: async (url, options) => {
    if (url.startsWith("/api/person-funds/history")) {
      if (options.method === "POST") {
        const data = JSON.parse(options.body);
        posts.push(data);
        if (failSave) return { ok: false, json: async () => ({ error: "demo failure" }) };
        for (const field of ["person", "exclude"]) {
          saved[field] = data[field].trim();
          saved[`${field}_history`] = [...new Set([saved[field], ...saved[`${field}_history`]].filter(Boolean))];
        }
      }
      return { ok: true, json: async () => saved };
    }
    searches.push(url);
    return { ok: true, json: async () => ({ rows: [] }) };
  },
};
let source = fs.readFileSync(path.join(__dirname, "../flows/gui/workbench_assets/workbench.js"), "utf8");
source = source.replace('document.addEventListener("DOMContentLoaded", init);',
  'globalThis.testApi = { bind, restorePersonHistory };');
vm.runInNewContext(source, context);

(async () => {
  context.testApi.bind();
  await context.testApi.restorePersonHistory();
  assert.equal(node("#person-name").value, "Demo Person");
  assert.equal(node("#person-exclude").value, "sample");
  assert.equal(node("#person-name-history").children[0].value, "Demo Person");
  assert.equal(posts.length, 0);
  node("#person-name").value = "Sample Person;1234";
  node("#person-exclude").value = "<demo>";
  assert.equal(node("#person-name").handlers.input, undefined);
  await node("#person-search").handlers.click();
  assert.equal(posts.length, 1);
  assert.equal(saved.person, "Sample Person;1234");
  assert.equal(node("#person-exclude-history").children[0].value, "<demo>");
  assert.ok(searches[0].includes("person=Sample%20Person%3B1234"));
  node("#person-sort").handlers.change();
  await new Promise(setImmediate);
  assert.equal(posts.length, 1);
  for (const field of ["person-name", "person-exclude"]) {
    node(`#${field}`).handlers.keydown({ key: "Enter", preventDefault() {} });
    await new Promise(setImmediate);
  }
  assert.equal(posts.length, 3);
  node("#person-exclude").value = "";
  await node("#person-search").handlers.click();
  await context.testApi.restorePersonHistory();
  assert.equal(node("#person-exclude").value, "");
  assert.equal(node("#person-exclude-history").children.length, 2);
  failSave = true;
  const count = searches.length;
  await node("#person-search").handlers.click();
  assert.equal(searches.length, count + 1);
  assert.ok(node("#toast").textContent.includes("保存检索历史失败"));
})().catch(error => { console.error(error); process.exitCode = 1; });
