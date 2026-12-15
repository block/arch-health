"""The priority queue: findings sorted by interest × confidence / effort (docs/adrs/007)."""

from __future__ import annotations

import json

from archhealth.ids import local_part
from archhealth.store import Snapshot


def priority_queue(snapshot: Snapshot, top: int) -> list[dict]:
    con = snapshot.connect()
    rows = con.sql(f"""
        SELECT id, kind, level, members, anchors, interest, effort, confidence, priority, details
        FROM findings WHERE interest > 0
        ORDER BY priority DESC, interest DESC LIMIT {int(top)}
    """).fetchall()
    columns = ("id", "kind", "level", "members", "anchors", "interest", "effort", "confidence", "priority")
    items = []
    for row in rows:
        item = dict(zip(columns, row[:-1], strict=True))
        details = json.loads(row[-1])
        item["size"] = details["size"]
        item["services"] = details.get("services", [])
        item["suggested_move"] = _suggested_move(details)
        item["acceptance"] = (
            f"`archhealth diff` shows finding {item['id']} gone and no new findings; "
            "the repo-wide build and tests pass"
        )
        items.append(item)
    return items


def _suggested_move(details: dict) -> str:
    cut = details.get("cut", [])
    if not cut:
        return "No cut found"
    lightest = cut[0]
    example = lightest["examples"][0] if lightest["examples"] else None
    move = f"Remove the dependency {local_part(lightest['src'])} → {local_part(lightest['dst'])} ({lightest['weight']:.0f} refs)"
    if example:
        move += f", for example in `{local_part(example['src'])}` on `{local_part(example['dst'])}`"
    if details["cut_edges"] > 1:
        move += f". The full cut is {details['cut_edges']} edges, {details['cut_weight']:.0f} refs"
    return move + "."


def render_queue(items: list[dict]) -> str:
    lines = ["# Priority queue", ""]
    for rank, item in enumerate(items, 1):
        lines += [
            f"## {rank}. {item['kind']} at {item['level']} level, {item['size']} members",
            "",
            f"- priority {item['priority']:.2f} = interest {item['interest']:.0f} × confidence "
            f"{item['confidence']:.2f} / effort {item['effort']:.0f}",
            f"- services: {', '.join(local_part(s) for s in item['services'][:8])}",
            f"- suggested move: {item['suggested_move']}",
            f"- anchors: {', '.join('`' + local_part(a) + '`' for a in item['anchors'][:5])}",
            f"- acceptance: {item['acceptance']}",
            "",
        ]
    return "\n".join(lines)
