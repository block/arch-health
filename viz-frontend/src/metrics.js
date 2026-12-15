// What each metric in `results` means, how to print it, and which ones the children table shows.

const PERCENT = (v) => `${(100 * v).toFixed(1)}%`;
const COUNT = (v) => Math.round(v).toLocaleString();
const DECIMAL = (v) => (Math.abs(v) >= 100 ? COUNT(v) : v.toFixed(Math.abs(v) >= 10 ? 1 : 2));
const COMPACT = new Intl.NumberFormat(undefined, { notation: "compact", maximumSignificantDigits: 3 });
const CLASS = (v) => ["periphery", "control", "shared", "core"][Math.round(v)] ?? String(v);

export const METRICS = {
  // A node's own metrics.
  cycle_size: { label: "Cycle size", help: "Members of the dependency cycle it is in; 1 when in none.", format: COUNT },
  vfi: { label: "Visibility fan-in", help: "Nodes that depend on it, directly or not, itself included.", format: COUNT },
  vfo: { label: "Visibility fan-out", help: "Nodes it depends on, directly or not, itself included.", format: COUNT },
  core_periphery_class: { label: "Core/periphery", help: "core: high fan-in and fan-out (MacCormack).", format: CLASS, chart: false },
  instability: { label: "Instability", help: "Outgoing / (incoming + outgoing) dependencies (Martin).", format: DECIMAL },
  sdp_violations: { label: "Stable-dependency violations", help: "Dependencies on nodes less stable than it (Martin's SDP).", format: COUNT },
  fan_in: { label: "Fan-in", help: "Distinct nodes that depend on it directly.", format: COUNT },
  fan_out: { label: "Fan-out", help: "Distinct nodes it depends on directly.", format: COUNT },
  interface_file: { label: "Interface file", help: "1 when other modules use it.", format: COUNT, chart: false },
  interface_width: { label: "Interface width", help: "Share of its files that other modules use.", format: PERCENT },
  undeclared_dependency_count: { label: "Undeclared dependencies", help: "Modules it uses with no build dependency either way.", format: COUNT },
  unused_declared_dependency_count: { label: "Unused build dependencies", help: "Declared build dependencies with no code use.", format: COUNT },
  distinct_authors: { label: "Authors", help: "Distinct authors over the year before.", format: COUNT },
  minor_contributors: { label: "Minor contributors", help: "Authors with under 5% of its changes (Bird).", format: COUNT },
  top_owner_share: { label: "Top owner share", help: "Share of changes by its most active author.", format: PERCENT },
  change_frequency: { label: "Changes per 30 days", help: "Over the year before, bulk changes left out.", format: DECIMAL },
  cross_service_change_share: { label: "Tasks crossing services", help: "Share of tasks (PRs that are one piece of work) that changed more than one service.", format: PERCENT },
  change_coupled_services: { label: "Change-coupled services", help: "Services it changed together with in 5 or more tasks.", format: COUNT },
  // The graph inside a node, per level.
  cycle_count: { label: "Cycles", help: "Dependency cycles (strongly connected components).", format: COUNT },
  cycle_largest: { label: "Largest cycle", help: "Members of the largest cycle.", format: COUNT },
  cycle_node_pct: { label: "Nodes in cycles", help: "Share of nodes in any cycle.", format: PERCENT },
  cyclicity: { label: "Cyclicity", help: "Sum of squared cycle sizes (Sonargraph).", format: COUNT },
  propagation_cost: { label: "Propagation cost", help: "Mean share of nodes a change can reach.", format: PERCENT },
  sdp_violation_pct: { label: "Stable-dependency violations", help: "Share of dependencies on a less stable node.", format: PERCENT },
  core_size_pct: { label: "Core size", help: "Share of nodes in the core.", format: PERCENT },
  node_count: { label: "Nodes", help: "Nodes at this level.", format: COUNT },
  edge_count: { label: "Edges", help: "Dependencies between them.", format: COUNT },
  cross_service_pr_share: { label: "PRs crossing services", help: "Share of single PRs that changed more than one service.", format: PERCENT },
  change_coupled_pairs: { label: "Change-coupled pairs", help: "Service pairs changed together in 5 or more tasks.", format: COUNT },
  // Size, for dividing by.
  loc: { label: "Lines of code", help: "Non-test lines.", format: COUNT },
  file_count: { label: "Files", help: "Non-test files.", format: COUNT },
};

// Counts that grow with size whatever happens to the structure, and how the "per size" view divides
// them: graph metrics by the nodes at the same level inside the same scope, a node's own counts by its
// own lines of code.
export const PER_SIZE = {
  cycle_count: { by: "node_count", scale: 100, label: "Cycles per 100 nodes", format: DECIMAL },
  cycle_largest: { by: "node_count", scale: 1, label: "Largest cycle, share of nodes", format: PERCENT },
  cyclicity: { by: "node_count", scale: 1, label: "Cyclicity per node", help: "Mean size of the cycle a node is in, 0 when in none.", format: DECIMAL },
  edge_count: { by: "node_count", scale: 1, label: "Edges per node", format: DECIMAL },
  change_coupled_pairs: { by: "node_count", scale: 100, label: "Change-coupled pairs per 100 services", format: DECIMAL },
  fan_in: { by: "loc", scale: 1e5, label: "Fan-in per 100k lines", format: DECIMAL },
  fan_out: { by: "loc", scale: 1e5, label: "Fan-out per 100k lines", format: DECIMAL },
  sdp_violations: { by: "loc", scale: 1e5, label: "SDP violations per 100k lines", format: DECIMAL },
  undeclared_dependency_count: { by: "loc", scale: 1e5, label: "Undeclared dependencies per 100k lines", format: DECIMAL },
  unused_declared_dependency_count: { by: "loc", scale: 1e5, label: "Unused build deps per 100k lines", format: DECIMAL },
  distinct_authors: { by: "loc", scale: 1e5, label: "Authors per 100k lines", format: DECIMAL },
  minor_contributors: { by: "loc", scale: 1e5, label: "Minor contributors per 100k lines", format: DECIMAL },
  change_frequency: { by: "loc", scale: 1e5, label: "Changes per 30 days per 100k lines", format: DECIMAL },
  change_coupled_services: { by: "loc", scale: 1e5, label: "Change-coupled services per 100k lines", format: DECIMAL },
};
for (const [metric, info] of Object.entries(PER_SIZE)) {
  METRICS[`${metric}/size`] = { help: METRICS[metric]?.help ?? "", ...info };
}

/** The key a cohort mean of `metric` charts under: counts get decimals, since a mean of counts isn't one. */
export function meanMetric(metric) {
  const info = metricInfo(metric);
  if (info.format !== COUNT) return metric;
  const key = `${metric}/mean`;
  METRICS[key] ??= { ...info, format: DECIMAL };
  return key;
}

// Above this rank correlation with lines of code, a chart says the metric mostly tracks size.
export const TRACKS_SIZE = 0.5;

export const TABLE_METRICS = ["cycle_size", "vfi", "vfo", "instability", "sdp_violations", "distinct_authors", "change_frequency"];

export function metricInfo(metric) {
  return METRICS[metric] ?? { label: metric.replaceAll("_", " "), help: "", format: DECIMAL };
}

// Order of the cards: METRICS' own order, then anything unknown by name.
export function metricOrder(a, b) {
  const keys = Object.keys(METRICS);
  const rank = (m) => (keys.includes(m) ? keys.indexOf(m) : keys.length);
  return rank(a) - rank(b) || a.localeCompare(b);
}

/** Axis ticks: short, and with enough precision to tell neighbouring ticks apart. */
export function formatTick(metric, value, span) {
  if (metricInfo(metric).format === PERCENT) {
    const digits = Math.max(0, Math.min(3, Math.ceil(-Math.log10(Math.max(100 * span, 1e-9))) + 1));
    return `${(100 * value).toFixed(digits)}%`;
  }
  return Math.abs(value) >= 1000 ? COMPACT.format(value) : formatValue(metric, value);
}

export function formatValue(metric, value) {
  return value === undefined || value === null ? "" : metricInfo(metric).format(value);
}
