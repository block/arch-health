import Graph from "graphology";
import Sigma from "sigma";
import forceAtlas2 from "graphology-layout-forceatlas2";
import FA2Layout from "graphology-layout-forceatlas2/worker";
import { getJson } from "./api.js";
import { showFindings, showNode } from "./detail.js";
import { BUILD, CROSS_REPO, CYCLE, EDGE, EDGE_DARK, nodeColour, nodeSize, repoColour, startPosition } from "./style.js";

const NEXT_LEVEL = { repo: "service", service: "module", module: "package", package: "file" };
const $ = (id) => document.getElementById(id);

const state = { level: "service", scope: [], selected: null, hovered: null };
let renderer = null;
let layout = null;
let graph = null;

function options() {
  return {
    level: $("level").value,
    edges: $("edges").value,
    colour: $("colour").value,
    tests: $("tests").checked ? "1" : "0",
    minWeight: $("minWeight").value || "1",
    cyclesOnly: $("cyclesOnly").checked,
    crossOnly: $("crossOnly").checked,
  };
}

function saveHash() {
  const params = new URLSearchParams({ level: $("level").value, colour: $("colour").value, edges: $("edges").value });
  if (state.scope.length) params.set("scope", JSON.stringify(state.scope));
  history.replaceState(null, "", `#${params}`);
}

function restoreHash() {
  const params = new URLSearchParams(location.hash.slice(1));
  for (const key of ["level", "colour", "edges"]) if (params.get(key)) $(key).value = params.get(key);
  if (params.get("scope")) state.scope = JSON.parse(params.get("scope"));
}

async function load() {
  saveHash();
  const opts = options();
  const scope = state.scope.at(-1)?.id;
  setStatus("Loading…");
  let data;
  try {
    data = await getJson("/api/graph", { level: opts.level, scope, edges: opts.edges, tests: opts.tests, min_weight: opts.minWeight });
  } catch (error) {
    setStatus(error.message);
    return;
  }
  graph = buildGraph(data, opts);
  render(opts);
  renderCrumbs();
  showFindings($("findings") || resetDetail(), opts.level, scope, select);
  setStatus(`${graph.order.toLocaleString()} nodes, ${graph.size.toLocaleString()} edges${data.truncated ? " (truncated)" : ""}`);
}

function buildGraph(data, opts) {
  const g = new Graph({ type: "directed", multi: false });
  const inCycle = new Set(data.nodes.filter((n) => n.cycle).map((n) => n.id));
  addNodes(g, data.nodes, inCycle, opts);
  addEdges(g, data.edges, inCycle, opts);
  renderRepoLegend(data.nodes);
  return g;
}

/** One legend row per repo drawn, built as nodes: repo names come from the store. */
function renderRepoLegend(nodes) {
  const legend = $("repo-legend");
  if (!legend) return;
  const repos = [...new Set(nodes.filter((n) => !n.ghost && n.repo).map((n) => n.repo))].sort();
  legend.replaceChildren(...repos.map((repo) => {
    const row = document.createElement("div");
    const swatch = document.createElement("span");
    swatch.style.background = repoColour(repo);
    row.append(swatch, repo.replace(/^repo:/, ""));
    return row;
  }));
}

function addNodes(g, nodes, inCycle, opts) {
  const keep = opts.cyclesOnly ? (n) => inCycle.has(n.id) || n.ghost : () => true;
  const maxFiles = Math.max(...nodes.map((n) => n.files || 1));
  const byModule = opts.level === "file" || opts.level === "package";
  for (const node of nodes.filter(keep)) {
    g.addNode(node.id, {
      ...startPosition(node, byModule ? node.module : node.service),
      label: node.label,
      size: nodeSize(node, maxFiles),
      color: nodeColour(node, opts.colour),
      cycle: node.cycle?.finding,
      ghost: node.ghost,
    });
  }
}

function addEdges(g, edges, inCycle, opts) {
  const sameCycle = (a, b) => inCycle.has(a) && g.getNodeAttribute(a, "cycle") === g.getNodeAttribute(b, "cycle");
  for (const edge of edges) {
    if (!canAdd(g, edge)) continue;
    g.addEdge(edge.src, edge.dst, {
      size: Math.min(4, 0.5 + Math.log10(edge.weight)),
      color: edgeColour(edge, sameCycle(edge.src, edge.dst), opts, edges.length),
      type: "arrow",
      weight: edge.weight,
    });
  }
}

// Both ends drawn (cycles-only hides some) and not already added.
function canAdd(g, edge) {
  return g.hasNode(edge.src) && g.hasNode(edge.dst) && !g.hasEdge(edge.src, edge.dst);
}

function edgeColour(edge, cyclic, opts, edgeCount) {
  if (edge.type === "build") return BUILD;
  if (opts.crossOnly && edge.cross_repo) return CROSS_REPO;
  if (opts.colour === "cycle" && cyclic) return CYCLE;
  return edgeCount < 3000 ? EDGE_DARK : EDGE;
}

function render(opts) {
  layout?.kill();
  renderer?.kill();
  renderer = new Sigma(graph, $("graph"), {
    renderEdgeLabels: false,
    defaultEdgeType: "arrow",
    labelRenderedSizeThreshold: graph.order > 2000 ? 12 : 6,
    nodeReducer: (node, data) => highlight(node, data),
    edgeReducer: (edge, data) => highlightEdge(edge, data),
    hideEdgesOnMove: graph.size > 20000,
    stagePadding: 40,
  });
  renderer.on("clickNode", ({ node }) => select(node));
  renderer.on("doubleClickNode", (event) => {
    event.preventSigmaDefault();
    drill(event.node, opts.level);
  });
  renderer.on("enterNode", ({ node }) => { state.hovered = node; renderer.refresh(); });
  renderer.on("leaveNode", () => { state.hovered = null; renderer.refresh(); });
  renderer.on("clickStage", () => { state.selected = null; renderer.refresh(); });
  if (graph.order > 1) {
    const settings = { ...forceAtlas2.inferSettings(graph), barnesHutOptimize: graph.order > 500, strongGravityMode: true, gravity: 0.5 };
    layout = new FA2Layout(graph, { settings });
    layout.start();
    $("layoutToggle").textContent = "Pause layout";
    setTimeout(() => stopLayout(), Math.min(60000, 4000 + graph.order * 2));
  }
}

function stopLayout() {
  if (layout?.isRunning()) layout.stop();
  $("layoutToggle").textContent = "Resume layout";
}

function focus() {
  return state.hovered || state.selected;
}

function highlight(node, data) {
  const current = focus();
  if (!current || !graph.hasNode(current)) return data;
  if (node === current || graph.areNeighbors(node, current)) return { ...data, zIndex: 1, forceLabel: node === current };
  return { ...data, color: "#e5e7eb", label: "" };
}

function highlightEdge(edge, data) {
  const current = focus();
  if (!current || !graph.hasNode(current)) return data;
  return graph.hasExtremity(edge, current) ? { ...data, color: data.color === EDGE || data.color === EDGE_DARK ? "#52525b" : data.color, size: data.size + 0.5 } : { ...data, hidden: true };
}

function select(id) {
  state.selected = id;
  renderer?.refresh();
  if (graph?.hasNode(id)) {
    const position = renderer.getNodeDisplayData(id);
    if (position) renderer.getCamera().animate({ x: position.x, y: position.y, ratio: 0.5 }, { duration: 400 });
  }
  showNode(resetDetail(), id, { drill: (nodeId, kind) => drill(nodeId, kind), back: () => load(), select });
}

function drill(id, kind) {
  const level = kind || $("level").value;
  const next = NEXT_LEVEL[level];
  if (!next || graph?.getNodeAttribute(id, "ghost")) return;
  state.scope.push({ id, kind: level, label: graph?.hasNode(id) ? graph.getNodeAttribute(id, "label") : id });
  $("level").value = next;
  load();
}

function renderCrumbs() {
  const crumbs = $("crumbs");
  crumbs.replaceChildren();
  const all = document.createElement("a");
  all.dataset.depth = "0";
  all.textContent = "all";
  crumbs.append(all);
  state.scope.forEach((s, i) => {
    const link = document.createElement("a");
    link.dataset.depth = String(i + 1);
    link.textContent = s.label;
    crumbs.append(" › ", link);
  });
  const level = document.createElement("span");
  level.className = "muted";
  level.textContent = `· ${$("level").value}s`;
  crumbs.append(" ", level);
  $("crumbs").querySelectorAll("a").forEach((el) => el.addEventListener("click", () => {
    const depth = Number(el.dataset.depth);
    const target = state.scope[depth - 1];
    state.scope = state.scope.slice(0, depth);
    $("level").value = target ? NEXT_LEVEL[target.kind] : "service";
    load();
  }));
}

function resetDetail() {
  $("detail").innerHTML = `<div id="findings"></div>`;
  return $("findings");
}

function setStatus(text) {
  $("status").textContent = text;
}

async function search() {
  const text = $("search").value.trim();
  const results = await getJson("/api/search", { q: text });
  $("results").innerHTML = results.map((r) => `<li><a class="node" data-id="${r.id}" data-kind="${r.kind}">${r.id.split(":").slice(2).join(":") || r.id}</a> <span class="muted">${r.kind}</span></li>`).join("");
  $("results").querySelectorAll("a").forEach((el) => el.addEventListener("click", () => select(el.dataset.id)));
}

async function init() {
  const meta = await getJson("/api/meta");
  $("meta").innerHTML = `snapshot ${meta.snapshot}<br>${Object.entries(meta.inputs).map(([r, sha]) => `${r} @ ${sha.slice(0, 10)}`).join("<br>")}<br>${(meta.counts.file || 0).toLocaleString()} files, ${meta.code_edges.toLocaleString()} file edges`;
  for (const id of ["edges", "colour", "tests", "minWeight", "cyclesOnly", "crossOnly"]) $(id).addEventListener("change", load);
  $("level").addEventListener("change", () => { state.scope = state.scope.filter((s) => NEXT_LEVEL[s.kind] && levelIndex(s.kind) < levelIndex($("level").value)); load(); });
  $("layoutToggle").addEventListener("click", () => {
    if (layout?.isRunning()) stopLayout(); else { layout?.start(); $("layoutToggle").textContent = "Pause layout"; }
  });
  let timer;
  $("search").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 250); });
  restoreHash();
  load();
}

function levelIndex(level) {
  return ["repo", "service", "module", "package", "file"].indexOf(level);
}

init();
