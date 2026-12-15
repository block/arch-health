"""Ownership metrics from hand-built history."""

from datetime import UTC, datetime, timedelta

import duckdb
import pytest

from archhealth.core.ownership import ownership_tables

START = datetime(2026, 1, 1, tzinfo=UTC)


def add_changes(con, author, count, **options):
    files = options.get("files", ("f1",))
    merge, files_changed = options.get("merge", False), options.get("files_changed", 1)
    days = options.get("days", 0)
    for _ in range(count):
        number = con.execute("SELECT count(*) FROM changesets").fetchall()[0][0]
        cid = f"c{number}"
        con.execute(
            "INSERT INTO changesets VALUES (?, 'r', 'sha', ?, ?, '{}', ?, ?)",
            [cid, START + timedelta(days=days), author, merge, files_changed],
        )
        con.executemany("INSERT INTO change_items VALUES (?, ?)", [(cid, f) for f in files])


@pytest.fixture
def con():
    con = duckdb.connect()
    con.execute("CREATE TABLE file_tree (file VARCHAR, module VARCHAR, is_test BOOLEAN)")
    con.executemany(
        "INSERT INTO file_tree VALUES (?, ?, ?)",
        [("f1", "M1", False), ("f2", "M1", False), ("f3", "M2", False), ("t1", "M1", True)],
    )
    con.execute(
        "CREATE TABLE changesets (id VARCHAR, repo VARCHAR, commit_sha VARCHAR, time TIMESTAMPTZ, author VARCHAR,"
        " keys VARCHAR, is_merge BOOLEAN, files_changed INTEGER)"
    )
    con.execute("CREATE TABLE change_items (changeset_id VARCHAR, node_id VARCHAR)")
    return con


def metrics(con, level):
    return {(r["metric"], r["node"]): r for table in ownership_tables(con, level) for r in table.to_pylist()}


def test_ownership_counts_changes_authors_and_minor_contributors(con):
    add_changes(con, "Alice@Example.com", 30)
    add_changes(con, "12345+alice@users.noreply.github.com", 8)  # reads as `alice`, a different author
    add_changes(con, "bob@example.com", 1)
    add_changes(con, "carol@example.com", 1)
    add_changes(con, "dave@example.com", 1, merge=True)  # merges are left out
    add_changes(con, "erin@example.com", 1, files_changed=51)  # so are mass changes
    add_changes(con, "frank@example.com", 1, files=("t1",))  # and test files
    rows = metrics(con, "file")
    # alice@example.com (30), alice (8), bob (1), carol (1): 40 changes, bob and carol under 5% (2).
    assert rows[("distinct_authors", "f1")]["value"] == 4
    assert rows[("minor_contributors", "f1")]["value"] == 2
    assert rows[("top_owner_share", "f1")]["value"] == pytest.approx(30 / 40)
    assert ("distinct_authors", "t1") not in rows
    assert ("distinct_authors", "f2") not in rows


def test_github_noreply_addresses_become_the_login(con):
    add_changes(con, "alice", 3)
    add_changes(con, "12345+Alice@users.noreply.github.com", 1)
    add_changes(con, "alice@users.noreply.github.com", 1)
    rows = metrics(con, "file")
    assert rows[("distinct_authors", "f1")]["value"] == 1
    assert rows[("top_owner_share", "f1")]["value"] == 1


def test_module_changes_count_a_changeset_once_however_many_files_it_touches(con):
    add_changes(con, "alice", 2, files=("f1", "f2"))
    add_changes(con, "bob", 1, files=("f3",), days=60)
    rows = metrics(con, "module")
    assert rows[("top_owner_share", "M1")]["value"] == 1
    # 2 changes over a 60-day window: 1 per 30 days; the count is kept in the details.
    assert rows[("change_frequency", "M1")]["value"] == pytest.approx(1.0)
    assert rows[("change_frequency", "M1")]["details"] == '{"changes": 2}'
    assert rows[("distinct_authors", "M2")]["value"] == 1


def test_no_history_means_no_rows(con):
    assert ownership_tables(con, "file") == []
