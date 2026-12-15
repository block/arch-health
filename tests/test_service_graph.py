import csv

import pytest

from archhealth.cli import main
from archhealth.core.service_graph import service_report
from archhealth.service_import import import_facts
from archhealth.store import create_snapshot
from archhealth.writer import TableWriter


@pytest.fixture
def snapshot(tmp_path):
    snap = create_snapshot(tmp_path, {}, "sample")
    rows = [
        ("a", "b", "rpc", "observed_runtime"),
        ("a", "b", "rpc", "declared"),
        ("a", "topic", "produces", "observed_code"),
        ("topic", "b", "consumes", "declared"),
        ("b", "topic2", "produces", "declared"),
        ("topic2", "a", "consumes", "observed_code"),
        ("b", "topic3", "produces", "declared"),
        ("topic3", "a", "consumes", "declared"),
        ("b", "c", "rpc", "observed_runtime"),
        ("isolated", "", "covered_rpc", "declared"),
    ]
    path = tmp_path / "facts.csv"
    with path.open("w", newline="") as dest:
        writer = csv.writer(dest)
        writer.writerow(["src", "dst", "kind", "source", "confidence"])
        writer.writerows((a, b, k, "fixture", conf) for a, b, k, conf in rows)
    assert (
        main(["import-service-edges", "--store", str(tmp_path), "--snapshot", "sample", "--file", str(path)])
        == 0
    )
    return snap


def test_deduplicates_dependencies_and_retains_topics(snapshot):
    report = service_report(snapshot.connect())
    assert report["graphs"]["rpc"]["nodes"]["isolated"] == {"fan_in": 0, "fan_out": 0, "cycle_size": 1}
    assert "isolated" not in report["graphs"]["pubsub"]["nodes"]
    assert report["graphs"]["combined"]["nodes"]["a"] == {"fan_in": 1, "fan_out": 1, "cycle_size": 2}
    assert report["edges"][0] == {"src": "a", "dst": "b", "via": {"rpc": [], "pubsub": ["topic2", "topic3"]}}
    assert report["graphs"]["combined"]["cycles"] == [{"members": ["a", "b"], "example": ["a", "b", "a"]}]


def test_observations_must_cover_both_legs(snapshot):
    report = service_report(snapshot.connect(), observed_only=True)
    assert [e["via"] for e in report["edges"]] == [{"rpc": []}, {"rpc": []}]
    assert "isolated" not in report["graphs"]["rpc"]["nodes"]
    assert not service_report(snapshot.connect(), exclude_top_topics=3)["graphs"]["pubsub"]["cycles"]


def test_native_edges_can_close_mixed_cycle(snapshot):
    out = TableWriter(snapshot.table_dir, "native")
    for node in ("b", "c"):
        out.write("nodes", {"id": node, "kind": "service"})
    out.write(
        "edges",
        {"src": "c", "dst": "b", "kind": "pubsub", "source": "fixture", "confidence": "observed_code"},
    )
    out.close()
    report = service_report(snapshot.connect(), observed_only=True)
    assert report["graphs"]["combined"]["cycles"] == [{"members": ["b", "c"], "example": ["b", "c", "b"]}]
    assert report["graphs"]["pubsub"]["cycles"] == []


@pytest.mark.parametrize(
    "bad",
    [
        "a,b,rpc,source,bogus",
        "a,,rpc,s,declared",
        "a,b,rpc,s,declared,extra",
        "a,b,rpc,s",
        " ,b,rpc,s,declared",
    ],
)
def test_failed_import_preserves_partition(snapshot, bad, tmp_path):
    part = snapshot.table_dir("service_facts") / "external-0000.parquet"
    original = part.read_bytes()
    path = tmp_path / "bad.csv"
    path.write_text("src,dst,kind,source,confidence\n" + bad + "\n")
    with pytest.raises(ValueError, match="bad.csv:2"):
        import_facts(snapshot, path)
    assert part.read_bytes() == original
