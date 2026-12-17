const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const vm = require("node:vm");

// Run the actual source without its rendering imports or automatic startup.
const source = readFileSync(`${__dirname}/../src/main.js`, "utf8")
  .replace(/^import .*;\n/gm, "")
  .replace(/^init\(\);\s*$/m, "");

class Element {
  constructor(tagName) {
    this.tagName = tagName;
    this.children = [];
    this.dataset = {};
    this.listeners = {};
  }
  set innerHTML(value) {
    assert.fail("Breadcrumbs must not be interpreted as HTML");
  }
  set textContent(value) {
    this.children = [String(value)];
  }
  get textContent() {
    return this.children.map((child) => typeof child === "string" ? child : child.textContent).join("");
  }
  replaceChildren(...children) {
    this.children = children;
  }
  append(...children) {
    this.children.push(...children);
  }
  querySelectorAll(tagName) {
    return this.children.filter((child) => child.tagName === tagName)
      .flatMap((child) => [child, ...child.querySelectorAll(tagName)]);
  }
  addEventListener(type, listener) {
    this.listeners[type] = listener;
  }
}

function fixture(scope = [], level = "service") {
  const elements = { crumbs: new Element("div"), level: { value: level } };
  const context = vm.createContext({
    document: {
      getElementById: (id) => elements[id],
      createElement: (tagName) => new Element(tagName),
    },
    URLSearchParams,
    location: { hash: `#${new URLSearchParams({ level, scope: JSON.stringify(scope) })}` },
    reloads: 0,
  });
  vm.runInContext(`${source}\nload = () => { reloads++; }; restoreHash(); renderCrumbs();`, context);
  return {
    ...elements,
    context,
    scope: () => JSON.parse(vm.runInContext("JSON.stringify(state.scope)", context)),
  };
}

const scope = [
  { id: "repo:acme/demo", kind: "repo", label: "acme/demo" },
  { id: "service:acme/demo:api", kind: "service", label: "api" },
  { id: "module:acme/demo:core", kind: "module", label: "core" },
  { id: "package:acme/demo:com.example", kind: "package", label: "com.example" },
];

test("empty scope renders all and the current level", () => {
  const { crumbs } = fixture();
  assert.equal(crumbs.textContent, "all · services");
  assert.equal(crumbs.querySelectorAll("a").length, 1);
  assert.equal(crumbs.querySelectorAll("a")[0].dataset.depth, "0");
  assert.equal(crumbs.querySelectorAll("span")[0].className, "muted");
});

test("multiple scopes retain order, separators, and depth", () => {
  const { crumbs } = fixture(scope, "file");
  assert.equal(crumbs.textContent, "all › acme/demo › api › core › com.example · files");
  assert.deepEqual(crumbs.querySelectorAll("a").map((link) => link.dataset.depth), ["0", "1", "2", "3", "4"]);
});

test("fragment-restored labels remain literal text, never elements", () => {
  for (const label of [
    '<em data-marker="literal-label">demo</em>',
    '< > & "quotes" \'apostrophes\' &lt;em&gt; &#60; &amp;',
  ]) {
    const { crumbs } = fixture([{ ...scope[0], label }]);
    const links = crumbs.querySelectorAll("a");
    assert.equal(links[1].textContent, label);
    assert.deepEqual(links[1].children, [label]);
    assert.equal(crumbs.textContent, `all › ${label} · services`);
    assert.deepEqual(crumbs.children.filter((child) => typeof child !== "string").map((child) => child.tagName), ["a", "a", "span"]);
    assert.equal(crumbs.querySelectorAll("em").length, 0);
  }
});

test("each breadcrumb truncates scope, selects the next level, and reloads", () => {
  const levels = ["service", "service", "module", "package", "file"];
  for (let depth = 0; depth <= scope.length; depth++) {
    const view = fixture(scope, "file");
    view.crumbs.querySelectorAll("a")[depth].listeners.click();
    assert.deepEqual(view.scope(), scope.slice(0, depth));
    assert.equal(view.level.value, levels[depth]);
    assert.equal(view.context.reloads, 1);
  }
});

test("all reloads the empty-scope view", () => {
  const view = fixture([], "repo");
  view.crumbs.querySelectorAll("a")[0].listeners.click();
  assert.deepEqual(view.scope(), []);
  assert.equal(view.level.value, "service");
  assert.equal(view.context.reloads, 1);
});

test("repeated renders replace content and do not duplicate click listeners", () => {
  const view = fixture(scope, "file");
  vm.runInContext("renderCrumbs(); renderCrumbs();", view.context);
  assert.equal(view.crumbs.querySelectorAll("a").length, 5);
  assert.equal(view.crumbs.querySelectorAll("span").length, 1);
  view.crumbs.querySelectorAll("a")[1].listeners.click();
  vm.runInContext("renderCrumbs();", view.context);
  assert.equal(view.crumbs.textContent, "all › acme/demo · services");
  assert.equal(view.context.reloads, 1);
});
