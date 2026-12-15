// The right-hand panel: node details and findings.
import { getJson } from "./api.js";

const short = (id) => id.split(":").slice(2).join(":") || id;
const esc = (text) => String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

export async function showFindings(panel, level, scope, onSelect) {
  const findings = await getJson("/api/findings", { level, scope, limit: 50 });
  const where = scope ? ` in ${esc(short(scope))}` : "";
  panel.innerHTML = `<h2>Cycles at ${esc(level)} level${where}</h2>` + (findings.length
    ? findings.map((f) => `<div class="finding" data-id="${esc(f.sample[0])}">
        <b>${f.size}</b> ${esc(f.level)}s <span class="badge">priority ${f.priority.toFixed(2)}</span><br>
        <span class="muted">interest ${f.interest} · cut ${f.effort} refs · confidence ${f.confidence.toFixed(2)}</span><br>
        <code>${f.sample.slice(0, 3).map(short).map(esc).join("<br>")}</code></div>`).join("")
    : `<div class="muted">No cycles at this level.</div>`);
  panel.querySelectorAll(".finding").forEach((el) => el.addEventListener("click", () => onSelect(el.dataset.id)));
}

export async function showNode(panel, id, actions) {
  const node = await getJson("/api/node", { id });
  const crumbs = node.ancestors.map((a) => `<a class="node" data-id="${esc(a.id)}">${esc(a.name)}</a>`).join(" › ");
  const list = (items) => items.length
    ? `<ul>${items.map((n) => `<li><a class="node" data-id="${esc(n.id)}">${esc(short(n.id))}</a> <span class="muted">${n.refs} refs, e.g. <code>${esc(short(n.example[0]))}</code> → <code>${esc(short(n.example[1]))}</code></span></li>`).join("")}</ul>`
    : `<div class="muted">none</div>`;
  const findings = node.findings.map((f) => `<div class="finding"><b>${f.size}-${esc(f.level)} cycle</b>
      <span class="badge">priority ${f.priority.toFixed(2)}</span><br>
      <span class="muted">Cheapest cut: ${f.cut_edges} edges</span>
      <ul>${f.cut.map((c) => `<li><code>${esc(short(c.src))}</code> → <code>${esc(short(c.dst))}</code> (${c.weight} refs)${c.examples.map((e) => `<br><span class="muted">${esc(short(e.src))} → ${esc(short(e.dst))}</span>`).join("")}</li>`).join("")}</ul></div>`).join("");
  panel.innerHTML = `<h2>${esc(node.kind)}</h2><div><b>${esc(node.name)}</b></div>
    <div class="muted">${crumbs}</div>
    <div class="muted"><code>${esc(node.id)}</code></div>
    <div style="margin:8px 0">${node.children ? `<button id="drill">Show the ${node.children} children</button>` : ""}
      <button id="back">Back to findings</button></div>
    ${node.attrs.loc ? `<div class="muted">${node.attrs.language}, ${node.attrs.loc} lines${node.attrs.is_test ? ", test" : ""}</div>` : ""}
    <h2>Cycles</h2>${findings || '<div class="muted">Not in a cycle at its level.</div>'}
    <h2>Depends on</h2>${list(node.depends_on)}
    <h2>Used by</h2>${list(node.used_by)}`;
  panel.querySelector("#drill")?.addEventListener("click", () => actions.drill(node.id, node.kind));
  panel.querySelector("#back").addEventListener("click", actions.back);
  panel.querySelectorAll("a.node").forEach((el) => el.addEventListener("click", () => actions.select(el.dataset.id)));
}
