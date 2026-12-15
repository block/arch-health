"""`archhealth serve`: a local web app to browse the whole graph, level by level, and a data
explorer to walk the source tree and chart each node's metrics over time.

The server answers JSON queries against the snapshot with DuckDB; the page draws them with
sigma.js. Everything is read-only and local.
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qs, urlparse

from archhealth.store import Snapshot
from archhealth.viz.explorer import Explorer
from archhealth.viz.queries import GraphQueries, GraphView
from archhealth.viz.rollup import Rollup

log = logging.getLogger(__name__)
STATIC = files("archhealth.viz") / "static"
CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}


def serve(snapshot: Snapshot, port: int) -> None:
    queries = GraphQueries(snapshot)
    handler = _handler(queries, Explorer(queries.con, snapshot.store), Rollup(queries.con))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    log.info("archhealth tree for snapshot %s on http://127.0.0.1:%d/", snapshot.id, port)
    log.info(
        "charts on http://127.0.0.1:%d/explorer.html, graph on http://127.0.0.1:%d/graph.html", port, port
    )
    server.serve_forever()


def _handler(queries: GraphQueries, explorer: Explorer, rollup: Rollup):
    lock = threading.Lock()
    routes = {
        "/api/meta": lambda q: queries.meta(),
        "/api/graph": lambda q: queries.graph(_graph_view(q)),
        "/api/node": lambda q: queries.node(q["id"]),
        "/api/findings": lambda q: queries.findings(
            q.get("level"), int(q.get("limit", "100")), q.get("scope") or None
        ),
        "/api/search": lambda q: queries.search(q.get("q", ""), q.get("level")),
        "/api/tree": lambda q: explorer.tree(q.get("id")),
        "/api/rollup": lambda q: rollup.children(q.get("id")),
        "/api/series": lambda q: explorer.series(q["id"]),
        "/api/cohort": lambda q: explorer.cohort(q["id"], q.get("level", ""), _int(q.get("since"))),
        "/api/size-correlation": lambda q: explorer.size_correlation(),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            route = routes.get(url.path)
            if route is None:
                self._static(url.path)
                return
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            try:
                with lock:
                    body = json.dumps(route(query)).encode()
            except (KeyError, ValueError) as error:
                self._send(400, "application/json", json.dumps({"error": str(error)}).encode())
                return
            self._send(200, "application/json", body)

        def _static(self, path: str) -> None:
            name = "index.html" if path in ("", "/") else path.lstrip("/")
            resource = STATIC / name
            if "/" in name or not resource.is_file():
                self._send(404, "text/plain", b"not found")
                return
            suffix = "." + name.rsplit(".", 1)[-1]
            self._send(200, CONTENT_TYPES.get(suffix, "application/octet-stream"), resource.read_bytes())

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            log.debug(format, *args)

    return Handler


def _graph_view(query: dict[str, str]) -> GraphView:
    return GraphView(
        level=query.get("level", "service"),
        scope=query.get("scope") or None,
        edges=query.get("edges", "code"),
        include_tests=query.get("tests") == "1",
        min_weight=float(query.get("min_weight", "1")),
    )


def _int(text: str | None) -> int | None:
    return int(text) if text else None
