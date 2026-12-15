// The data explorer: walk repo → service → module → package → file, and chart each node's metrics
// over the weekly snapshots.

import { getJson } from "./api.js";
import { lineChart } from "./chart.js";
import { PER_SIZE, TABLE_METRICS, TRACKS_SIZE, formatValue, meanMetric, metricInfo, metricOrder } from "./metrics.js";

const $ = (id) => document.getElementById(id);
const LEVEL_OF = { system: "system", repo: "repo", service: "service", module: "module", package: "package", file: "file" };
const CHILD_KIND = { system: "repo", repo: "service", service: "module", module: "package", package: "file" };
// Package level first: the default scope for cycle metrics.
const SCOPE_LEVELS = ["package", "module", "service", "repo", "file"];
const state = {
  selected: null,
  sort: { key: "loc", descending: true },
  children: [],
  view: "measured", // measured, size (counts divided by size) or cohort
  cohortLevel: null,
  cohortSince: null,
  rho: new Map(), // `${role}|${metric}|${level}` → rank correlation with lines of code
  node: null,
  series: null,
};

const escape = (text) => String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

// --- tree ----------------------------------------------------------------------------------

async function expand(li, id) {
  if (li.dataset.loading) return;
  let list = li.querySelector(":scope > ul");
  if (list) {
    list.hidden = !list.hidden;
    li.querySelector(":scope > .tree-row .toggle").textContent = list.hidden ? "▸" : "▾";
    return;
  }
  li.dataset.loading = "1";
  const node = await getJson("/api/tree", { id }).finally(() => delete li.dataset.loading);
  list = document.createElement("ul");
  list.className = "tree";
  for (const child of node.children) list.appendChild(treeItem(child));
  li.appendChild(list);
  const toggle = li.querySelector(":scope > .tree-row .toggle");
  if (toggle) toggle.textContent = "▾";
}

function treeItem(node) {
  const li = document.createElement("li");
  li.dataset.id = node.id;
  const row = document.createElement("div");
  row.className = "tree-row";
  const leaf = node.children === 0;
  row.innerHTML = `<span class="toggle">${leaf ? "" : "▸"}</span><span class="name" title="${escape(node.id)}">${escape(node.name)}</span>`
    + `<span class="size">${node.files ? node.files.toLocaleString() : ""}</span>`;
  row.querySelector(".toggle").addEventListener("click", (event) => {
    event.stopPropagation();
    if (!leaf) expand(li, node.id);
  });
  row.addEventListener("click", () => select(node.id));
  li.appendChild(row);
  return li;
}

function isCollapsed(li) {
  const list = li.querySelector(":scope > ul");
  return !list || list.hidden;
}

async function revealInTree(path) {
  let container = $("tree");
  for (const step of path.slice(1)) {
    let li = container.querySelector(`:scope > ul > li[data-id="${CSS.escape(step.id)}"]`);
    if (!li) return;
    if (step !== path.at(-1) && isCollapsed(li)) await expand(li, step.id);
    container = li;
  }
  document.querySelectorAll(".tree-row.selected").forEach((row) => row.classList.remove("selected"));
  const row = container.querySelector(":scope > .tree-row");
  row?.classList.add("selected");
  row?.scrollIntoView({ block: "nearest" });
}

// --- selected node -------------------------------------------------------------------------

async function select(id) {
  state.selected = id;
  saveHash();
  $("body").innerHTML = '<p class="muted">Loading…</p>';
  let node, series;
  try {
    [node, series] = await Promise.all([getJson("/api/tree", { id }), getJson("/api/series", { id })]);
  } catch (error) {
    $("body").innerHTML = `<p class="muted">Can't show <code>${escape(id)}</code>: ${escape(error.message)}</p>`;
    return;
  }
  if (state.selected !== id) return;
  state.node = node;
  state.series = series;
  renderHeader(node);
  await renderBody();
  revealInTree(node.path);
}

function saveHash() {
  const params = { id: state.selected, view: state.view === "measured" ? "" : state.view };
  if (state.view === "cohort") Object.assign(params, { level: state.cohortLevel ?? "", since: state.cohortSince ?? "" });
  history.replaceState(null, "", `#${new URLSearchParams(Object.entries(params).filter(([, v]) => v))}`);
}

async function renderBody() {
  const { node, series } = state;
  $("body").innerHTML = "";
  $("body").appendChild(viewControls(node));
  if (state.view === "cohort") {
    await renderCohort(node);
  } else {
    renderSeries(node, state.view === "size" ? perSize(series) : series);
  }
  state.children = node.children;
  renderChildren(node);
}

// --- size-free views -----------------------------------------------------------------------

const COHORT_LEVELS = ["repo", "service", "module", "package"];
const SIZE_METRICS = new Set(["loc", "file_count", "node_count"]);

/** The levels a cohort can be drawn from below a node: none below a package. */
function cohortLevels(node) {
  const first = COHORT_LEVELS.indexOf(CHILD_KIND[node.kind]);
  return first < 0 ? [] : COHORT_LEVELS.slice(first);
}

/** The cohort level and date pickers, built as nodes: both values come from the URL. */
function cohortControls(bar, below) {
  const level = document.createElement("select");
  level.id = "cohort-level";
  level.append(...below.map((l) => new Option(l, l, false, l === state.cohortLevel)));
  const since = document.createElement("input");
  since.type = "date";
  since.id = "cohort-since";
  since.value = state.cohortSince ?? "";
  bar.append(" of ", level, " that existed on ", since);
}

function viewControls(node) {
  const bar = document.createElement("div");
  bar.className = "view-controls";
  const below = cohortLevels(node);
  if (!below.length && state.view === "cohort") state.view = "measured";
  if (!below.includes(state.cohortLevel)) state.cohortLevel = below[0] ?? null;
  bar.innerHTML = `View <select id="view">
      <option value="measured">as measured</option>
      <option value="size">per size</option>
      ${below.length ? '<option value="cohort">fixed cohort</option>' : ""}
    </select>`;
  if (state.view === "cohort") cohortControls(bar, below);
  saveHash();
  bar.querySelector("#view").value = state.view;
  bar.querySelector("#view").addEventListener("change", (e) => { state.view = e.target.value; renderBody(); });
  bar.querySelector("#cohort-level")?.addEventListener("change", (e) => { state.cohortLevel = e.target.value; renderBody(); });
  bar.querySelector("#cohort-since")?.addEventListener("change", (e) => { state.cohortSince = e.target.value || null; renderBody(); });
  return bar;
}

/** The size series a count is divided by: the scope's node count at the same level, or the node's lines. */
function divisorOf(all, s) {
  const by = PER_SIZE[s.metric]?.by;
  const sameLevel = (d) => by === "loc" || d.level === s.level;
  const match = by && all.find((d) => d.metric === by && d.role === s.role && sameLevel(d));
  return match ? new Map(match.points) : null;
}

function divided(s, by) {
  const scale = PER_SIZE[s.metric].scale;
  const points = s.points.filter(([t]) => by.get(t)).map(([t, v]) => [t, (scale * v) / by.get(t)]);
  return { ...s, metric: `${s.metric}/size`, points, base: s.metric, normalized: true };
}

/** Counts divided by size, week by week; other metrics as they are. */
function perSize(data) {
  const series = data.series
    .filter((s) => !SIZE_METRICS.has(s.metric))
    .map((s) => {
      const by = divisorOf(data.series, s);
      return by ? divided(s, by) : s;
    })
    .filter((s) => s.points.length);
  return { ...data, series };
}

async function renderCohort(node) {
  const body = $("body");
  const params = { id: node.id, level: state.cohortLevel };
  if (state.cohortSince) params.since = Date.parse(`${state.cohortSince}T00:00:00Z`);
  const data = await getJson("/api/cohort", params);
  if (state.node !== node || state.view !== "cohort") return;
  if (!data.members) {
    body.insertAdjacentHTML("beforeend", '<p class="muted">No cohort: nothing at that level here, or no metrics over time yet.</p>');
    return;
  }
  const start = new Date(data.start).toISOString().slice(0, 10);
  if (!state.cohortSince) body.querySelector("#cohort-since").value = start;
  body.insertAdjacentHTML(
    "beforeend",
    `<h2>Mean over the ${data.members.toLocaleString()} ${escape(data.level)}s here that existed on ${start}</h2>`
      + '<p class="muted">Nodes that arrive later never join, so growth by adding or moving in code drops out. '
      + "Nodes deleted since are left out of the cohort.</p>",
  );
  const series = data.series
    .filter((s) => metricInfo(s.metric).chart !== false)
    .map((s) => ({ ...s, metric: meanMetric(s.metric), base: s.metric }));
  body.appendChild(chartGrid(series));
}

function sizeBadge(s) {
  const metric = s.base ?? s.metric;
  if (s.normalized || SIZE_METRICS.has(metric)) return "";
  const role = s.role === "cohort" ? "node" : s.role;
  const rho = state.rho.get(`${role}|${metric}|${s.level}`) ?? 0;
  if (Math.abs(rho) < TRACKS_SIZE) return "";
  return `<span class="badge" title="Rank correlation with lines of code across ${escape(s.level)}s in the latest snapshot">tracks size (ρ ${rho.toFixed(2)})</span>`;
}

function renderHeader(node) {
  $("crumbs").innerHTML = node.path
    .map((step) => (step.id === node.id ? escape(step.name) : `<a data-id="${escape(step.id)}">${escape(step.name)}</a>`))
    .join(" › ");
  $("crumbs").querySelectorAll("a").forEach((a) => a.addEventListener("click", () => select(a.dataset.id)));
  $("title").textContent = node.name;
  const graph = graphLink(node);
  $("subtitle").innerHTML = `${node.kind} · <code>${escape(node.id)}</code>${graph ? ` · <a href="${graph}">open in graph view</a>` : ""}`;
}

function graphLink(node) {
  // The graph view drills in by scope: show this node's children, or a file among its package's files.
  const scoped = node.kind === "file" ? node.path.slice(1, -1) : node.path.slice(1);
  if (node.kind === "system") return "graph.html";
  const level = node.kind === "file" ? "file" : CHILD_KIND[node.kind];
  const scope = scoped.map((step) => ({ id: step.id, kind: LEVEL_OF[step.kind], label: step.name }));
  return `graph.html#${new URLSearchParams({ level, scope: JSON.stringify(scope) })}`;
}

function renderSeries(node, data) {
  const body = $("body");
  if (!data.weeks) {
    body.insertAdjacentHTML("beforeend", '<p class="muted">No metrics over time yet. Run <code>archhealth weekly</code> to build them.</p>');
    return;
  }
  const own = data.series.filter((s) => s.role === "node" && metricInfo(s.metric).chart !== false);
  if (own.length) {
    body.insertAdjacentHTML("beforeend", `<h2>This ${escape(node.kind)} over ${data.weeks} week${data.weeks === 1 ? "" : "s"}</h2>`);
    body.appendChild(chartGrid(own));
  }
  const inside = data.series.filter((s) => s.role === "scope");
  const levels = [...new Set(inside.map((s) => s.level))];
  if (levels.length) body.insertAdjacentHTML("beforeend", `<h2>Inside this ${escape(node.kind)}</h2>`);
  for (const level of SCOPE_LEVELS.filter((l) => levels.includes(l))) {
    body.insertAdjacentHTML("beforeend", `<h3>${level} graph</h3>`);
    body.appendChild(chartGrid(inside.filter((s) => s.level === level)));
  }
}

function chartGrid(series) {
  const grid = document.createElement("div");
  grid.className = "charts";
  for (const s of [...series].sort((a, b) => metricOrder(a.metric, b.metric))) {
    const info = metricInfo(s.metric);
    const card = document.createElement("div");
    card.className = "chart";
    const latest = s.points.at(-1)[1];
    card.innerHTML = `<div class="label">${escape(info.label)} ${sizeBadge(s)}</div><div class="value">${escape(formatValue(s.metric, latest))}</div>`
      + `<div class="help">${escape(info.help)}</div>`;
    grid.appendChild(card);
    lineChart(card, s.metric, s.points);
  }
  return grid;
}

// --- children table ------------------------------------------------------------------------

function renderChildren(node) {
  const old = $("children");
  if (old) old.remove();
  if (!state.children.length) return;
  const section = document.createElement("section");
  section.id = "children";
  const kind = CHILD_KIND[node.kind] ?? "child";
  section.innerHTML = `<h2>${state.children.length.toLocaleString()} ${kind === "package" ? "packages" : `${kind}s`} in the latest snapshot</h2>`;
  const columns = [
    { key: "name", label: "Name", value: (c) => c.name },
    { key: "files", label: "Files", value: (c) => c.files, format: (v) => v.toLocaleString() },
    { key: "loc", label: "Lines", value: (c) => c.loc, format: (v) => v.toLocaleString() },
    ...TABLE_METRICS.filter((m) => state.children.some((c) => m in c.metrics)) // only what this level has
      .map((m) => ({ key: m, label: metricInfo(m).label, value: (c) => c.metrics[m], format: (v) => formatValue(m, v) })),
  ];
  const sortColumn = columns.find((c) => c.key === state.sort.key) ?? columns.find((c) => c.key === "loc");
  const sorted = [...state.children].sort(compareBy(sortColumn));
  const table = document.createElement("table");
  const arrow = (key) => (state.sort.key === key ? (state.sort.descending ? " ↓" : " ↑") : "");
  table.innerHTML = `<thead><tr>${columns.map((c) => `<th data-key="${c.key}">${escape(c.label)}${arrow(c.key)}</th>`).join("")}</tr></thead>`
    + `<tbody>${sorted.map((child) => `<tr data-id="${escape(child.id)}">${columns.map((c) => {
      const v = c.value(child);
      return `<td>${escape(v === undefined ? "" : c.format ? c.format(v) : v)}</td>`;
    }).join("")}</tr>`).join("")}</tbody>`;
  table.querySelectorAll("th").forEach((th) => th.addEventListener("click", () => {
    const key = th.dataset.key;
    state.sort = { key, descending: state.sort.key === key ? !state.sort.descending : key !== "name" };
    renderChildren(node);
  }));
  table.querySelectorAll("tbody tr").forEach((tr) => tr.addEventListener("click", () => select(tr.dataset.id)));
  section.appendChild(table);
  $("body").appendChild(section);
}

function compareBy(column) {
  const sign = state.sort.descending ? -1 : 1;
  return (a, b) => {
    const [x, y] = [column.value(a), column.value(b)];
    if (x === undefined || y === undefined) return x === undefined ? (y === undefined ? 0 : 1) : -1;
    return sign * (typeof x === "string" ? x.localeCompare(y) : x - y);
  };
}

// --- search and start-up -------------------------------------------------------------------

function wireSearch() {
  let timer = null;
  $("search").addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const text = $("search").value.trim();
      const results = text.length < 2 ? [] : await getJson("/api/search", { q: text });
      $("results").innerHTML = results
        .map((r) => `<li><a data-id="${escape(r.id)}">${escape(r.name)}</a> <span class="muted">${escape(r.kind)}</span></li>`)
        .join("");
      $("results").querySelectorAll("a").forEach((a) => a.addEventListener("click", () => select(a.dataset.id)));
    }, 200);
  });
}

async function start() {
  const [meta, rho] = await Promise.all([getJson("/api/meta"), getJson("/api/size-correlation").catch(() => [])]);
  for (const r of rho) state.rho.set(`${r.role}|${r.metric}|${r.level}`, r.rho);
  $("meta").textContent = `snapshot ${meta.snapshot}`;
  const root = await getJson("/api/tree", {});
  const list = document.createElement("ul");
  list.className = "tree";
  for (const child of root.children) list.appendChild(treeItem(child));
  $("tree").appendChild(list);
  wireSearch();
  const hash = new URLSearchParams(location.hash.slice(1));
  state.view = ["size", "cohort"].includes(hash.get("view")) ? hash.get("view") : "measured";
  state.cohortLevel = hash.get("level");
  state.cohortSince = hash.get("since");
  select(hash.get("id") || root.id);
}

start();
