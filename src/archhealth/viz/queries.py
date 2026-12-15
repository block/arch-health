"""The visualizer's queries: rolled-up graphs, scoped drill-downs, node details and findings."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

from archhealth.core.graph import GraphSpec
from archhealth.ids import repo_of
from archhealth.schema import SYSTEM_ID, TREE_LEVELS
from archhealth.store import Snapshot

KIND_TO_LEVEL = {kind: kind for kind in TREE_LEVELS}
MAX_EDGES = 400_000


@dataclass(frozen=True)
class GraphView:
    """What the page asked to see: nodes at `level`, optionally only inside the `scope` node.

    Inside a scope, nodes outside it collapse to "ghost" nodes at the scope's own level.
    """

    level: str
    scope: str | None = None
    scope_level: str | None = None
    edges: str = "code"
    include_tests: bool = False
    min_weight: float = 1

    def endpoints(self, a: str, b: str) -> tuple[str, str, str]:
        """SQL for the source and target node at this view's level, and the scope filter."""
        if not self.scope:
            return f"{a}.{self.level}", f"{b}.{self.level}", "true"
        inner, outer = self.level, self.scope_level
        src = f"CASE WHEN {a}.{outer} = $scope THEN {a}.{inner} ELSE {a}.{outer} END"
        dst = f"CASE WHEN {b}.{outer} = $scope THEN {b}.{inner} ELSE {b}.{outer} END"
        return src, dst, f"({a}.{outer} = $scope OR {b}.{outer} = $scope)"

    def params(self, **extra) -> dict:
        return {"scope": self.scope, **extra} if self.scope else extra


class GraphQueries:
    def __init__(self, snapshot: Snapshot):
        self.snapshot = snapshot
        self.con = snapshot.connect()
        self._materialize()

    def _materialize(self) -> None:
        con = self.con
        con.execute("CREATE TABLE ft AS SELECT * FROM file_tree")
        con.execute("CREATE TABLE n AS SELECT id, parent_id, kind, name, attrs FROM nodes")
        spec = GraphSpec("file")
        con.execute(f"""CREATE TABLE code_edges AS
            SELECT e.src, e.dst, e.weight, e.source FROM edges e
            WHERE {spec.edge_filter("e")}""")
        con.execute("""CREATE TABLE mt AS
            SELECT p.node AS module, p.service, p.repo
            FROM node_places p JOIN n ON n.id = p.node WHERE n.kind = 'module'""")
        con.execute("""CREATE TABLE build_edges AS
            SELECT e.src, e.dst, e.weight, e.source FROM edges e WHERE e.kind = 'build_dep'""")
        con.execute("""CREATE TABLE cycle_members AS
            SELECT level, unnest(members) AS node, id AS finding, len(members) AS size FROM findings""")

    # --- API ---------------------------------------------------------------------------------

    def meta(self) -> dict:
        info = self.snapshot.info()
        counts = dict(self.con.execute("SELECT kind, count(*) FROM n GROUP BY 1").fetchall())
        edge_count = self.con.execute("SELECT count(*) FROM code_edges").fetchone()[0]
        return {
            "snapshot": self.snapshot.id,
            "root": SYSTEM_ID,
            "inputs": info["inputs"],
            "counts": counts,
            "code_edges": edge_count,
        }

    def graph(self, view: GraphView) -> dict:
        view = self._resolve_scope(view)
        edge_rows = []
        if view.edges in ("code", "both"):
            edge_rows += self._code_edges(view)
        if view.edges in ("build", "both") and view.level in ("repo", "service", "module"):
            edge_rows += self._build_edges(view)
        return {
            "level": view.level,
            "scope": view.scope,
            "nodes": self._nodes(view, edge_rows),
            "edges": edge_rows[:MAX_EDGES],
            "truncated": len(edge_rows) > MAX_EDGES,
        }

    def node(self, node_id: str) -> dict:
        row = self.con.execute(
            "SELECT id, parent_id, kind, name, attrs FROM n WHERE id = ?", [node_id]
        ).fetchone()
        if row is None:
            raise KeyError(node_id)
        level = KIND_TO_LEVEL[row[2]]
        detail = {
            "id": row[0],
            "parent": row[1],
            "kind": row[2],
            "name": row[3],
            "attrs": json.loads(row[4] or "{}"),
        }
        detail["ancestors"] = self._ancestors(node_id)
        detail["children"] = self.con.execute(
            "SELECT count(*) FROM n WHERE parent_id = ?", [node_id]
        ).fetchone()[0]
        detail["depends_on"] = self._neighbours(node_id, level, outgoing=True)
        detail["used_by"] = self._neighbours(node_id, level, outgoing=False)
        detail["findings"] = self._findings_with(node_id)
        return detail

    def findings(self, level: str | None, limit: int, scope: str | None = None) -> list[dict]:
        """Findings at `level`, highest priority first; with a scope, only those touching it."""
        where, params = ["true"], []
        if level:
            where.append("level = ?")
            params.append(level)
        if level and scope:
            scope_level = self._level_of(scope)
            if scope_level not in TREE_LEVELS or level not in TREE_LEVELS:
                raise ValueError(f"unknown level {level}")
            where.append(f"""id IN (SELECT cm.finding FROM cycle_members cm
                JOIN (SELECT DISTINCT {level} AS node FROM ft WHERE {scope_level} = ?) s ON s.node = cm.node
                WHERE cm.level = ?)""")
            params += [scope, level]
        rows = self.con.execute(
            f"""
            SELECT id, kind, level, len(members), interest, effort, confidence, priority, members[1:8]
            FROM findings WHERE {" AND ".join(where)}
            ORDER BY priority DESC, len(members) DESC LIMIT {int(limit)}""",
            params,
        ).fetchall()
        keys = ("id", "kind", "level", "size", "interest", "effort", "confidence", "priority", "sample")
        return [dict(zip(keys, row, strict=True)) for row in rows]

    def search(self, text: str, level: str | None) -> list[dict]:
        if len(text) < 2:
            return []
        kinds = [k for k, lvl in KIND_TO_LEVEL.items() if level in (None, lvl)]
        rows = self.con.execute(
            f"""
            SELECT id, kind, name FROM n
            WHERE kind IN ({", ".join("?" for _ in kinds)}) AND id ILIKE ?
            ORDER BY length(id) LIMIT 30""",
            [*kinds, f"%{text}%"],
        ).fetchall()
        return [{"id": i, "kind": k, "name": name} for i, k, name in rows]

    # --- helpers -------------------------------------------------------------------------------

    def _level_of(self, node_id: str) -> str:
        row = self.con.execute("SELECT kind FROM n WHERE id = ?", [node_id]).fetchone()
        if row is None:
            raise KeyError(node_id)
        return KIND_TO_LEVEL[row[0]]

    def _resolve_scope(self, view: GraphView) -> GraphView:
        if view.level not in TREE_LEVELS:
            raise ValueError(f"unknown level {view.level}")
        if not view.scope:
            return view
        scope_level = self._level_of(view.scope)
        if TREE_LEVELS.index(scope_level) >= TREE_LEVELS.index(view.level):
            raise ValueError(f"cannot show {view.level} nodes inside a {scope_level}")
        return replace(view, scope_level=scope_level)

    def _code_edges(self, view: GraphView) -> list[dict]:
        tests = "true" if view.include_tests else "NOT a.is_test AND NOT b.is_test"
        src, dst, in_scope = view.endpoints("a", "b")
        rows = self.con.execute(
            f"""
            SELECT {src} AS s, {dst} AS d, sum(e.weight) AS w, count(*) AS file_edges,
                   bool_or(a.repo <> b.repo) AS cross_repo
            FROM code_edges e JOIN ft a ON a.file = e.src JOIN ft b ON b.file = e.dst
            WHERE {tests} AND {in_scope}
            GROUP BY 1, 2 HAVING s <> d AND sum(e.weight) >= $min_weight""",
            view.params(min_weight=view.min_weight),
        ).fetchall()
        return [
            {"src": s, "dst": d, "weight": w, "file_edges": f, "cross_repo": c, "type": "code"}
            for s, d, w, f, c in rows
        ]

    def _build_edges(self, view: GraphView) -> list[dict]:
        src, dst, in_scope = view.endpoints("a", "b")
        rows = self.con.execute(
            f"""
            SELECT {src} AS s, {dst} AS d, count(*) AS w, bool_or(a.repo <> b.repo)
            FROM build_edges e JOIN mt a ON a.module = e.src JOIN mt b ON b.module = e.dst
            WHERE {in_scope} GROUP BY 1, 2 HAVING s <> d""",
            view.params(),
        ).fetchall()
        return [
            {"src": s, "dst": d, "weight": w, "file_edges": w, "cross_repo": c, "type": "build"}
            for s, d, w, c in rows
        ]

    def _nodes(self, view: GraphView, edge_rows: list[dict]) -> list[dict]:
        tests = "true" if view.include_tests else "NOT is_test"
        in_scope = f"{view.scope_level} = $scope" if view.scope else "true"
        level = view.level
        rows = self.con.execute(
            f"""
            SELECT {level} AS id, any_value(repo), any_value(service), any_value(module), count(*), sum(loc)
            FROM ft WHERE {tests} AND {in_scope} GROUP BY 1""",
            view.params(),
        ).fetchall()
        ids = {row[0] for row in rows}
        ghosts = ({e["src"] for e in edge_rows} | {e["dst"] for e in edge_rows}) - ids
        names = self._names(ids | ghosts)
        cycles = self._cycles(level, ids)
        nodes = [
            {
                "id": i,
                "label": names.get(i, i),
                "repo": repo,
                "service": service,
                "module": module,
                "files": files,
                "loc": loc,
                "cycle": cycles.get(i),
                "ghost": False,
            }
            for i, repo, service, module, files, loc in rows
        ]
        nodes += [
            {"id": g, "label": names.get(g, g), "repo": repo_of(g), "ghost": True, "files": 0, "loc": 0}
            for g in ghosts
        ]
        return nodes

    def _names(self, ids: set[str]) -> dict[str, str]:
        if not ids:
            return {}
        self.con.register("wanted", _table(ids))
        rows = self.con.execute("SELECT n.id, n.name FROM n JOIN wanted w ON w.id = n.id").fetchall()
        self.con.unregister("wanted")
        return dict(rows)

    def _cycles(self, level: str, ids: set[str]) -> dict[str, dict]:
        rows = self.con.execute(
            "SELECT node, finding, size FROM cycle_members WHERE level = ?", [level]
        ).fetchall()
        return {node: {"finding": finding, "size": size} for node, finding, size in rows if node in ids}

    def _ancestors(self, node_id: str) -> list[dict]:
        chain = []
        current = node_id
        while current:
            row = self.con.execute("SELECT parent_id, kind, name FROM n WHERE id = ?", [current]).fetchone()
            if row is None:
                break
            chain.append({"id": current, "kind": row[1], "name": row[2]})
            current = row[0]
        return chain[::-1]

    def _neighbours(self, node_id: str, level: str, outgoing: bool) -> list[dict]:
        mine, other = ("a", "b") if outgoing else ("b", "a")
        rows = self.con.execute(
            f"""
            SELECT {other}.{level} AS node, sum(e.weight) AS refs, count(*) AS file_edges,
                   any_value({"e.src" if outgoing else "e.dst"}) AS example_from, any_value({"e.dst" if outgoing else "e.src"}) AS example_to
            FROM code_edges e JOIN ft a ON a.file = e.src JOIN ft b ON b.file = e.dst
            WHERE {mine}.{level} = ? AND {other}.{level} <> ?
            GROUP BY 1 ORDER BY refs DESC LIMIT 25""",
            [node_id, node_id],
        ).fetchall()
        return [{"id": n, "refs": r, "file_edges": f, "example": [x, y]} for n, r, f, x, y in rows]

    def _findings_with(self, node_id: str) -> list[dict]:
        rows = self.con.execute(
            """
            SELECT f.id, f.kind, f.level, len(f.members), f.priority, f.details
            FROM findings f WHERE list_contains(f.members, ?) ORDER BY f.priority DESC LIMIT 10""",
            [node_id],
        ).fetchall()
        result = []
        for fid, kind, level, size, priority, details in rows:
            data = json.loads(details)
            result.append(
                {
                    "id": fid,
                    "kind": kind,
                    "level": level,
                    "size": size,
                    "priority": priority,
                    "cut": data.get("cut", [])[:5],
                    "cut_edges": data.get("cut_edges"),
                }
            )
        return result


def _table(ids: set[str]):
    import pyarrow as pa

    return pa.table({"id": sorted(ids)})
