// Node colours, sizes and starting positions.
export const CYCLE = "#e5484d";
export const GHOST = "#c4c4c8";
export const CROSS_REPO = "#f59e0b";
export const BUILD = "#a855f7";
export const EDGE = "rgba(80, 80, 90, 0.15)";
export const EDGE_DARK = "rgba(80, 80, 90, 0.45)";

function hash(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return h >>> 0;
}

export function nodeColour(node, mode) {
  if (node.ghost) return GHOST;
  if (mode === "cycle") return node.cycle ? CYCLE : "#9ca3af";
  if (mode === "service") return `hsl(${hash(node.service || node.id) % 360}, 55%, 50%)`;
  return repoColour(node.repo);
}

/** Each repo gets a fixed colour from its id, so it keeps it across pages and snapshots. */
export function repoColour(repo) {
  return repo ? `hsl(${hash(repo) % 360}, 65%, 42%)` : "#6b7280";
}

export function nodeSize(node, maxFiles) {
  if (node.ghost) return 3;
  return 2 + 14 * Math.sqrt((node.files || 1) / Math.max(maxFiles, 1));
}

// Start each node near the other nodes of its group, so the force layout settles quickly.
export function startPosition(node, groupKey) {
  const group = hash(groupKey || node.id);
  const angle = (group % 3600) / 3600 * 2 * Math.PI;
  const radius = 200 + (group % 997);
  const jitter = hash(node.id);
  return {
    x: radius * Math.cos(angle) + ((jitter % 200) - 100),
    y: radius * Math.sin(angle) + (((jitter >> 8) % 200) - 100),
  };
}
