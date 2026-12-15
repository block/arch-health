"""Service dependencies. Both RPC and pub/sub point from dependent to dependency."""

from __future__ import annotations

import json
from collections import defaultdict

import numpy as np
import pyarrow as pa
from scipy import sparse
from scipy.sparse import csgraph

from archhealth.core.graph import DEFAULT_MIN_CONFIDENCE
from archhealth.schema import RESULTS, SYSTEM_ID

# Native graph edges are usable when their endpoints have the specified types. Imports and
# extractor facts can use external service IDs even when a service has no scanned files.
FACTS = """
    SELECT kind, src, dst, source, confidence, confidence_score, attrs FROM service_facts
    UNION ALL
    SELECT e.kind, e.src, e.dst, e.source, e.confidence, e.confidence_score, e.attrs
    FROM edges e
    JOIN nodes a ON e.src = a.id JOIN nodes b ON e.dst = b.id
    WHERE (e.kind IN ('rpc','pubsub') AND a.kind = 'service' AND b.kind = 'service')
       OR (e.kind = 'produces' AND a.kind = 'service' AND b.kind = 'topic')
       OR (e.kind = 'consumes' AND a.kind = 'topic' AND b.kind = 'service')
"""

PEERS = """
    WITH publishers AS (SELECT DISTINCT src, dst FROM selected_facts WHERE kind = 'produces'),
    subscribers AS (SELECT DISTINCT src, dst FROM selected_facts WHERE kind = 'consumes'),
    hubs AS (SELECT src FROM subscribers GROUP BY src ORDER BY count(*) DESC, src LIMIT ?)
    SELECT DISTINCT kind, src, dst, null::varchar AS topic FROM selected_facts
        WHERE kind IN ('rpc','pubsub') AND src <> dst
    UNION ALL
    SELECT 'pubsub', s.dst, p.src, s.src FROM subscribers s
        JOIN publishers p ON s.src = p.dst ANTI JOIN hubs h ON s.src = h.src
        WHERE s.dst <> p.src ORDER BY 1, 2, 3, 4
"""

COVERAGE = """
    SELECT DISTINCT transport, service FROM (
        SELECT CASE WHEN kind IN ('rpc','covered_rpc') THEN 'rpc' ELSE 'pubsub' END AS transport,
            unnest(CASE WHEN kind IN ('rpc','pubsub') THEN [src,dst]
                        WHEN kind = 'consumes' THEN [dst] ELSE [src] END) AS service
        FROM selected_facts
    ) ORDER BY 1, 2
"""


def service_report(con, observed_only=False, exclude_top_topics=0):
    if exclude_top_topics < 0:
        raise ValueError("exclude_top_topics must be nonnegative")
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE selected_facts AS SELECT * FROM ({FACTS})
        WHERE coalesce(confidence_score, 1) >= ?
        AND (NOT ? OR confidence IN ('observed_code','observed_runtime'))""",
        [DEFAULT_MIN_CONFIDENCE, observed_only],
    )
    coverage = defaultdict(set)
    for kind, node in con.execute(COVERAGE).fetchall():
        coverage[kind].add(node)
    peers = _projected_peers(con, exclude_top_topics)
    graphs = {
        kind: _metrics(coverage[kind], {p: e for p, e in peers.items() if kind in e})
        for kind in ("rpc", "pubsub")
    }
    graphs["combined"] = _metrics(coverage["rpc"] | coverage["pubsub"], peers)
    return {
        "graphs": graphs,
        "edges": [{"src": a, "dst": b, "via": evidence} for (a, b), evidence in sorted(peers.items())],
    }


def _projected_peers(con, exclude_top_topics):
    peers = defaultdict(dict)
    for kind, src, dst, topic in con.execute(PEERS, [exclude_top_topics]).fetchall():
        pair = peers[(src, dst)].setdefault(kind, [])
        if topic is not None:
            pair.append(topic)
    return peers


def _metrics(covered, peers):
    nodes = sorted(covered)
    index = {node: i for i, node in enumerate(nodes)}
    row = [index[a] for a, _ in peers]
    col = [index[b] for _, b in peers]
    matrix = sparse.csr_matrix((np.ones(len(peers)), (row, col)), shape=(len(nodes), len(nodes)))
    _, labels = csgraph.connected_components(matrix, directed=True, connection="strong")
    members = defaultdict(list)
    for i, label in enumerate(labels):
        members[int(label)].append(i)
    fan_in = matrix.getnnz(axis=0)
    metrics = {
        node: {
            "fan_in": int(fan_in[i]),
            "fan_out": int(matrix.indptr[i + 1] - matrix.indptr[i]),
            "cycle_size": len(members[int(labels[i])]),
        }
        for i, node in enumerate(nodes)
    }
    cycles = [_cycle(nodes, matrix, group) for group in members.values() if len(group) > 1]
    return {"nodes": metrics, "cycles": sorted(cycles, key=lambda c: (-len(c["members"]), c["members"][0]))}


def _cycle(nodes, matrix, members):
    sub = matrix[members][:, members].tocsr()
    # Inside a non-trivial SCC every node can return to the first one.
    start = sub.indices[sub.indptr[0]]
    _, previous = csgraph.breadth_first_order(sub, start, directed=True)
    route = [0]
    while route[-1] != start:
        route.append(int(previous[route[-1]]))
    return {
        "members": [nodes[i] for i in members],
        "example": [nodes[members[i]] for i in [0, *reversed(route)]],
    }


def service_results(con):
    graphs = service_report(con)["graphs"]
    rows = []
    for transport, graph in graphs.items():
        params = json.dumps({"transport": transport, "min_confidence": DEFAULT_MIN_CONFIDENCE})
        for node, values in graph["nodes"].items():
            for metric, value in values.items():
                rows.append(
                    {
                        "level": "service",
                        "scope_node": SYSTEM_ID,
                        "node": node,
                        "params": params,
                        "metric": f"{transport}_{metric}",
                        "value": value,
                    }
                )
    return pa.Table.from_pylist(rows, schema=RESULTS)
