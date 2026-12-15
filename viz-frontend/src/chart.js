// A small single-series line chart over time, drawn in SVG, with a crosshair tooltip.

import { formatTick, formatValue } from "./metrics.js";

const WIDTH = 260;
const HEIGHT = 96;
const PAD = { left: 40, right: 6, top: 6, bottom: 16 };
const SVG = "http://www.w3.org/2000/svg";
const DATE = new Intl.DateTimeFormat(undefined, { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });
const MONTH = new Intl.DateTimeFormat(undefined, { month: "short", timeZone: "UTC" });

function el(name, attrs = {}, parent = null) {
  const node = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  parent?.appendChild(node);
  return node;
}

function yDomain(values) {
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  if (lo === hi) {
    const pad = Math.abs(lo) * 0.1 || 1;
    lo -= pad;
    hi += pad;
  }
  if (lo >= 0 && lo < (hi - lo) * 0.5) lo = 0; // anchor at zero when it costs little resolution
  return [lo, hi];
}

/** Draws `points` ([[epochMs, value], …]) into `container`; the tooltip lives in `container` too. */
export function lineChart(container, metric, points) {
  const svg = el("svg", { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, role: "img" });
  container.appendChild(svg);
  const times = points.map((p) => p[0]);
  const values = points.map((p) => p[1]);
  const [t0, t1] = [times[0], times.at(-1)];
  const [lo, hi] = yDomain(values);
  const x = (t) => PAD.left + (t1 === t0 ? 0.5 : (t - t0) / (t1 - t0)) * (WIDTH - PAD.left - PAD.right);
  const y = (v) => HEIGHT - PAD.bottom - ((v - lo) / (hi - lo)) * (HEIGHT - PAD.top - PAD.bottom);

  const drawn = new Set(); // a narrow integer range would otherwise label 1, 2, 2
  for (const v of [lo, hi, (lo + hi) / 2]) {
    const text = formatTick(metric, v, hi - lo);
    if (drawn.has(text)) continue;
    drawn.add(text);
    el("line", { class: "gridline", x1: PAD.left, x2: WIDTH - PAD.right, y1: y(v), y2: y(v) }, svg);
    const label = el("text", { class: "axis", x: PAD.left - 4, y: y(v) + 3, "text-anchor": "end" }, svg);
    label.textContent = text;
  }
  const { ticks, yearly } = monthTicks(t0, t1);
  for (const t of ticks) {
    const label = el("text", { class: "axis", x: x(t), y: HEIGHT - 3, "text-anchor": "middle" }, svg);
    label.textContent = yearly ? String(new Date(t).getUTCFullYear()) : MONTH.format(t);
  }
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join("");
  el("path", { class: "line", d: path }, svg);
  if (points.length === 1) el("circle", { class: "marker", cx: x(t0), cy: y(values[0]), r: 4 }, svg);
  svg.setAttribute("aria-label", `${metric}: ${points.map((p) => `${DATE.format(p[0])} ${formatValue(metric, p[1])}`).join(", ")}`);
  addCrosshair(container, { svg, metric, points, x, y });
}

function monthTicks(t0, t1) {
  const months = (t1 - t0) / (30 * 86400e3);
  const step = months > 24 ? 12 : months > 8 ? 3 : 1;
  const ticks = [];
  const start = new Date(t0);
  let month = Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 1);
  if (step === 12) month = Date.UTC(start.getUTCFullYear() + 1, 0, 1);
  while (month <= t1) {
    ticks.push(month);
    const d = new Date(month);
    month = Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + step, 1);
  }
  return { ticks, yearly: step === 12 };
}

function addCrosshair(container, { svg, metric, points, x, y }) {
  const line = el("line", { class: "crosshair", y1: PAD.top, y2: HEIGHT - PAD.bottom, visibility: "hidden" }, svg);
  const marker = el("circle", { class: "marker", r: 4, visibility: "hidden" }, svg);
  const tip = document.createElement("div");
  tip.className = "tooltip";
  tip.hidden = true;
  container.appendChild(tip);
  const hide = () => {
    line.setAttribute("visibility", "hidden");
    marker.setAttribute("visibility", "hidden");
    tip.hidden = true;
  };
  svg.addEventListener("pointerleave", hide);
  svg.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const px = ((event.clientX - box.left) / box.width) * WIDTH;
    let nearest = points[0];
    for (const p of points) if (Math.abs(x(p[0]) - px) < Math.abs(x(nearest[0]) - px)) nearest = p;
    const [cx, cy] = [x(nearest[0]), y(nearest[1])];
    for (const [key, value] of [["x1", cx], ["x2", cx]]) line.setAttribute(key, value);
    marker.setAttribute("cx", cx);
    marker.setAttribute("cy", cy);
    line.setAttribute("visibility", "visible");
    marker.setAttribute("visibility", "visible");
    tip.textContent = `${DATE.format(nearest[0])}: ${formatValue(metric, nearest[1])}`;
    tip.hidden = false;
    const scale = box.width / WIDTH;
    const left = svg.offsetLeft + cx * scale;
    tip.style.left = `${Math.min(left + 8, container.clientWidth - tip.offsetWidth - 4)}px`;
    tip.style.top = `${svg.offsetTop + cy * (box.height / HEIGHT) - 30}px`;
  });
}
