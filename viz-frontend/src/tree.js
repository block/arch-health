// The tree navigator: repo → service → module → package → file as an expandable table, each row with its
// scores rolled up from everything below it.

import { getJson } from "./api.js";

const COMPACT = new Intl.NumberFormat(undefined, { notation: "compact", maximumSignificantDigits: 3 });
const COUNT = (v) => Math.round(v).toLocaleString();
const PERCENT = (v) => `${(100 * v).toFixed(1)}%`;
const DECIMAL = (v) => (v >= 100 ? COUNT(v) : v.toFixed(v >= 10 ? 0 : 1));

// `worse`: higher is worse, so the column is shaded against the row's siblings.
const COLUMNS = [
  { key: "loc", label: "Lines", help: "Non-test lines of code below it.", format: (v) => COMPACT.format(v) },
  { key: "files", label: "Files", help: "Non-test files below it.", format: COUNT },
  { key: "cycle_loc_share", label: "Lines in package cycles", help: "Share of its lines in packages that are in a package dependency cycle.", format: PERCENT, worse: true },
  { key: "largest_cycle", label: "Largest cycle", help: "Packages in the largest package cycle any of its packages is in; 1 when none is.", format: COUNT, worse: true },
  { key: "sdp_violation_pct", label: "Stable-dependency violations", help: "Of its packages' dependencies, the share on a less stable package (Martin's SDP).", format: PERCENT, worse: true },
  { key: "undeclared", label: "Undeclared deps", help: "Code dependencies on modules its build files don't declare, summed over its modules.", format: COUNT, worse: true },
  { key: "cross_service_share", label: "Tasks crossing services", help: "Share of its tasks (PRs that are one piece of work) that changed more than one service.", format: PERCENT, worse: true },
  { key: "changes_30d", label: "Changes / 30 days", help: "Distinct commits that changed it, per 30 days over the history window; merges and bulk changes left out.", format: DECIMAL },
  { key: "authors", label: "Authors", help: "Distinct authors of those commits.", format: COUNT },
  { key: "findings", label: "Findings", help: "Findings (cycles, hubs, ownership and coupling problems) with a member below it.", format: COUNT, worse: true },
  { key: "top_priority", label: "Top priority", help: "The highest priority among those findings.", format: DECIMAL, worse: true },
];
const KIND_LABEL = { repo: "repo", service: "service", module: "module", package: "package", file: "file" };
const MAX_SHADE = 45;

const state = {
  root: null, // the system node's id, from /api/meta
  rows: new Map(), // id → row with its scores
  children: new Map(), // id → child ids, once loaded
  open: new Set(),
  sort: { key: "loc", desc: true },
  selected: null,
};

const $ = (id) => document.getElementById(id);
const escape = (text) =>
  String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

// --- data ------------------------------------------------------------------------------------

async function load(id) {
  if (state.children.has(id)) return;
  const data = await getJson("/api/rollup", { id });
  if (!state.rows.has(data.id)) state.rows.set(data.id, { id: data.id, kind: "system", name: "all repos", children: data.children.length, ...data.scores });
  for (const child of data.children) state.rows.set(child.id, child);
  state.children.set(data.id, data.children.map((child) => child.id));
}

function sortedChildren(id) {
  const { key, desc } = state.sort;
  const value = (childId) => state.rows.get(childId)[key] ?? -Infinity;
  const ids = [...(state.children.get(id) ?? [])];
  return ids.sort((a, b) => (desc ? value(b) - value(a) : value(a) - value(b)));
}

// --- rendering -------------------------------------------------------------------------------

function render() {
  $("columns").innerHTML = ["<th data-key=\"name\">Name</th>", ...COLUMNS.map(header)].join("");
  const html = [];
  const root = state.rows.get(state.root);
  html.push(rowHtml(root, 0, {}));
  appendChildren(state.root, 1, html);
  $("rows").innerHTML = html.join("");
}

function header(column) {
  const sorted = state.sort.key === column.key;
  const arrow = sorted ? (state.sort.desc ? " ↓" : " ↑") : "";
  return `<th data-key="${column.key}" title="${escape(column.help)}" class="${sorted ? "sorted" : ""}">${column.label}${arrow}</th>`;
}

function appendChildren(id, depth, html) {
  if (!state.open.has(id)) return;
  const ids = sortedChildren(id);
  const peaks = siblingPeaks(ids);
  const parentName = state.rows.get(id).name;
  for (const childId of ids) {
    html.push(rowHtml(state.rows.get(childId), depth, peaks, parentName));
    appendChildren(childId, depth + 1, html);
  }
}

function siblingPeaks(ids) {
  const peaks = {};
  for (const column of COLUMNS.filter((c) => c.worse)) {
    peaks[column.key] = Math.max(0, ...ids.map((id) => state.rows.get(id)[column.key] ?? 0));
  }
  return peaks;
}

// A module repeats its service's directory: show the part below it.
function shortName(name, parentName) {
  return parentName && name.startsWith(`${parentName}/`) ? name.slice(parentName.length + 1) : name;
}

function rowHtml(row, depth, peaks, parentName = "") {
  const expandable = row.children > 0;
  const toggle = expandable ? (state.open.has(row.id) ? "▾" : "▸") : "";
  const classes = [row.kind === "system" ? "system" : "", state.selected === row.id ? "selected" : ""].join(" ");
  const name =
    `<td style="padding-left:${8 + depth * 16}px" title="${escape(row.id)}">` +
    `<span class="toggle">${toggle}</span>${escape(shortName(row.name, parentName))}<span class="kind">${KIND_LABEL[row.kind] ?? ""}</span>` +
    `<a class="charts" href="explorer.html#id=${encodeURIComponent(row.id)}">charts</a></td>`;
  const cells = COLUMNS.map((column) => cell(column, row[column.key], peaks[column.key]));
  return `<tr data-id="${escape(row.id)}" class="${classes}">${name}${cells.join("")}</tr>`;
}

function cell(column, value, peak) {
  if (value === null || value === undefined) return `<td class="muted">–</td>`;
  return `<td${shade(column, value, peak)}>${column.format(value)}</td>`;
}

function shade(column, value, peak) {
  if (!column.worse || !peak) return "";
  const strength = Math.round((MAX_SHADE * value) / peak);
  return strength ? ` style="background:color-mix(in oklab, var(--heat) ${strength}%, transparent)"` : "";
}

// --- interaction -----------------------------------------------------------------------------

async function toggle(id) {
  if (state.open.has(id)) {
    state.open.delete(id);
  } else {
    await load(id);
    state.open.add(id);
  }
  state.selected = id;
  render();
  saveHash();
}

function sortBy(key) {
  if (!COLUMNS.some((column) => column.key === key)) return;
  state.sort = { key, desc: state.sort.key === key ? !state.sort.desc : true };
  render();
  saveHash();
}

async function reveal(id) {
  const node = await getJson("/api/tree", { id });
  for (const step of node.path.slice(0, -1)) {
    await load(step.id);
    state.open.add(step.id);
  }
  state.selected = id;
  render();
  saveHash();
  document.querySelector(`tr[data-id="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "center" });
}

function wireTable() {
  $("columns").addEventListener("click", (event) => {
    const th = event.target.closest("th");
    if (th) sortBy(th.dataset.key);
  });
  $("rows").addEventListener("click", (event) => {
    if (event.target.closest("a")) return;
    const tr = event.target.closest("tr");
    if (tr) toggle(tr.dataset.id);
  });
}

function wireSearch() {
  let timer = null;
  $("search").addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const text = $("search").value.trim();
      const results = text.length < 2 ? [] : await getJson("/api/search", { q: text });
      $("results").innerHTML = results
        .map((r) => `<li data-id="${escape(r.id)}">${escape(r.id)} <span class="muted">${escape(r.kind)}</span></li>`)
        .join("");
    }, 200);
  });
  $("results").addEventListener("click", (event) => {
    const li = event.target.closest("li");
    if (!li) return;
    $("results").innerHTML = "";
    reveal(li.dataset.id);
  });
}

// --- start-up and the URL --------------------------------------------------------------------

function saveHash() {
  const params = new URLSearchParams({ sort: `${state.sort.key}${state.sort.desc ? "" : ":asc"}` });
  if (state.open.size) params.set("open", [...state.open].join(","));
  if (state.selected) params.set("sel", state.selected);
  history.replaceState(null, "", `#${params}`);
}

async function restoreHash() {
  const hash = new URLSearchParams(location.hash.slice(1));
  const [key, direction] = (hash.get("sort") ?? "loc").split(":");
  if (COLUMNS.some((column) => column.key === key)) state.sort = { key, desc: direction !== "asc" };
  state.selected = hash.get("sel");
  for (const id of (hash.get("open") ?? state.root).split(",")) {
    await load(id).catch(() => null);
    if (state.children.has(id)) state.open.add(id);
  }
}

async function start() {
  const meta = await getJson("/api/meta");
  $("meta").textContent = `snapshot ${meta.snapshot}`;
  state.root = meta.root;
  await load(state.root);
  await restoreHash();
  state.open.add(state.root);
  wireTable();
  wireSearch();
  render();
}

start();
