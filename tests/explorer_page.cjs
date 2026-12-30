// Runs the Explorer page's own script with a stand-in for the browser and d3.
// Usage: node explorer_page.cjs <index.html>. Exits with 1 on a failed check.
const assert = require("assert");
const fs = require("fs");
const vm = require("vm");

const html = fs.readFileSync(process.argv[2], "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const settle = () => new Promise((done) => setTimeout(done, 5));

function openPage(map) {
  const cleared = new Set();
  const styled = {}; // class name -> what the page last decided for each node
  const handlers = {}; // "<selection> <event>" -> the page's own handler
  let nodes = [];

  function selection(name) {
    const target = () => proxy;
    const proxy = new Proxy(target, {
      get(_, key) {
        if (key === Symbol.toPrimitive) return () => 0;
        if (key === "append") return () => selection("");
        if (key === "attr") return (k, v) => (k === "class" && !name && (name = v), proxy);
        if (key === "selectAll") return (what) => selection(`${name} ${what}`);
        if (key === "on") return (type, run) => (run && (handlers[`${name} ${type}`] = run), proxy);
        if (key === "remove") return () => (cleared.add(name), proxy);
        if (key === "node") return () => ({ addEventListener() {} });
        if (key === "classed" && name === "nodes g.node") {
          return (cls, test) => {
            if (typeof test === "function") styled[cls] = nodes.filter(test).map((n) => n.id);
            return proxy;
          };
        }
        return () => proxy;
      },
    });
    return proxy;
  }

  const elements = {};
  function element(id) {
    if (elements[id]) return elements[id];
    const classes = new Set();
    return (elements[id] = {
      textContent: "", innerHTML: "", value: "", style: {}, dataset: {}, listeners: {},
      classList: {
        add: (c) => classes.add(c),
        remove: (c) => classes.delete(c),
        contains: (c) => classes.has(c),
        toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
      },
      addEventListener(type, run) { this.listeners[type] = run; },
      querySelectorAll: () => [],
      appendChild() {},
    });
  }

  const page = { map, requests: [], cleared, styled, handlers, element, confirmed: [] };
  const context = {
    console, URLSearchParams, encodeURIComponent, setTimeout, clearTimeout,
    AbortController: class {
      constructor() { this.signal = { aborted: false }; }
      abort() { this.signal.aborted = true; }
    },
    requestAnimationFrame() {},
    d3: selection("d3"),
    document: {
      hidden: false, getElementById: element, querySelectorAll: () => [],
      createElement: () => element(`made-${Math.random()}`), addEventListener() {},
    },
    fetch(path, options = {}) {
      if (path.startsWith("/api/v1/search")) {
        return new Promise((resolve) => {
          const answer = (ids) =>
            resolve({ ok: true, json: async () => ({ hits: ids.map((id) => ({ id })) }) });
          page.requests.push({ query: decodeURIComponent(path.match(/q=([^&]*)/)[1]), answer, options });
        });
      }
      if (options.method) {
        page.requests.push({ path, options });
        return Promise.resolve({ ok: true, json: async () => ({ node: {} }) });
      }
      nodes = page.map.nodes;
      const body = path.includes("torsion") ? { reports: [] } : page.map;
      return Promise.resolve({ ok: true, json: async () => body });
    },
  };
  context.window = {
    innerWidth: 800, innerHeight: 600, addEventListener() {}, matchMedia: () => ({ matches: true }),
    setTimeout, clearTimeout, confirm: (text) => (page.confirmed.push(text), true),
  };
  vm.createContext(context);
  vm.runInContext(script, context);
  page.run = (code) => vm.runInContext(code, context);
  page.status = () => element("status").textContent;
  return page;
}

const node = (id, drawer = "general") => ({
  id, drawer, text: id, tags: [], domain: "insight", torsion_status: "clear",
  p_effective: 50, p_magnitude: 50, retrieval_count: 0,
});
const mapOf = (...nodes) => ({ store: "s.db", count: nodes.length, torsion_count: 0, nodes, links: [] });

const checks = {
  async "an older answer does not replace a newer one"() {
    const page = openPage(mapOf(node("a"), node("b")));
    await settle();
    page.run('runSearch("ol"); runSearch("new")');
    const [older, newer] = page.requests;
    assert.strictEqual(older.options.signal.aborted, true);
    newer.answer(["b"]);
    await settle();
    older.answer(["a"]);
    await settle();
    assert.deepStrictEqual(page.styled["search-hit"], ["b"]);
    assert.deepStrictEqual(page.styled["search-dim"], ["a"]);
  },
  async "an answer that comes after the field was cleared is dropped"() {
    const page = openPage(mapOf(node("a"), node("b")));
    await settle();
    page.run('runSearch("a"); runSearch("")');
    page.requests[0].answer(["a"]);
    await settle();
    assert.deepStrictEqual(page.styled["search-dim"], []);
    assert.match(page.status(), /^2 signatures/);
  },
  async "no match is said and dims every node"() {
    const page = openPage(mapOf(node("a"), node("b")));
    await settle();
    page.run('runSearch("zzz")');
    page.requests[0].answer([]);
    await settle();
    assert.strictEqual(page.status(), "Nothing found for “zzz”");
    assert.deepStrictEqual(page.styled["search-dim"], ["a", "b"]);
    page.run('runSearch("")');
    assert.deepStrictEqual(page.styled["search-dim"], []);
    assert.match(page.status(), /^2 signatures/);
  },
  async "ctrl+click on a node does not freeze the camera"() {
    const page = openPage(mapOf(node("a")));
    await settle();
    const press = Object.entries(page.handlers).find(([name]) => name.endsWith(" mousedown"))[1];
    press({ button: 0, ctrlKey: true });
    assert.strictEqual(page.run("isNodeDragging"), false);
    press({ button: 0, ctrlKey: false });
    assert.strictEqual(page.run("isNodeDragging"), true);
  },
  async "deleting the last memory from the menu empties the graph"() {
    const page = openPage(mapOf(node("a", "work")));
    await settle();
    page.run('setDrawerFilter("work"); setFocus(graphData.nodes[0])');
    let stopped = false;
    const click = { clientX: 0, clientY: 0, preventDefault() {}, stopPropagation() { stopped = true; } };
    page.run("showContextMenu")(click, page.run("graphData.nodes[0]"));
    assert.ok(stopped, "the page's own handler closes the menu at once");
    page.map = mapOf();
    page.cleared.clear();
    const button = { dataset: { action: "delete" } };
    page.element("ctx-menu").listeners.click({ target: { closest: () => button } });
    await settle();
    assert.strictEqual(page.requests[0].path, "/api/v1/memories/a");
    assert.strictEqual(page.requests[0].options.method, "DELETE");
    assert.match(page.confirmed[0], /permanently/);
    for (const group of ["nodes", "links", "torsion-links", "signals"]) {
      assert.ok(page.cleared.has(`${group} *`), `${group} stay on screen`);
    }
    assert.strictEqual(page.status(), "No memories in store.");
    assert.strictEqual(page.element("empty").classList.contains("hidden"), false);
    assert.strictEqual(page.element("detail").classList.contains("hidden"), true);
    assert.strictEqual(page.run("activeDrawer"), "__all__");
  },
};

(async () => {
  let failed = 0;
  for (const [name, check] of Object.entries(checks)) {
    try {
      await check();
      console.log(`ok ${name}`);
    } catch (error) {
      failed += 1;
      console.log(`FAILED ${name}\n${error.stack}`);
    }
  }
  process.exit(failed ? 1 : 0);
})();
