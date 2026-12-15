"""Weekly snapshots share one history extraction, and each sees only its own window of it."""

from datetime import date

import duckdb
import pytest

from archhealth.core.analyze import analyze
from archhealth.gitsource import RepoSpec
from archhealth.pipeline import ExtractOptions, extract
from archhealth.schema import SYSTEM_ID
from archhealth.series import SERIES_PATH
from archhealth.store import HISTORY_EXTENT, Snapshot, latest_snapshot
from archhealth.viz.explorer import Explorer
from archhealth.viz.queries import GraphQueries
from archhealth.viz.rollup import Rollup
from archhealth.weekly import WeeklyOptions, run_weekly, week_starts

from conftest import LIBRARY, SERVER, commit, make_repo, write

LEDGER = "file:acme/server:ledger/service/src/main/kotlin/com/example/server/ledger/Ledger.kt"
LEDGER_SOURCE = SERVER["ledger/service/src/main/kotlin/com/example/server/ledger/Ledger.kt"]


def at(monkeypatch, day: str) -> None:
    for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(name, f"{day}T12:00:00Z")


@pytest.fixture
def dated_repos(tmp_path, monkeypatch) -> list[RepoSpec]:
    """Both repos start on 1 January 2026; Ledger.kt changes on 10 and 20 January."""
    at(monkeypatch, "2026-01-01")
    library = make_repo(tmp_path / "java", LIBRARY)
    server = make_repo(tmp_path / "server", SERVER)
    for day in ("2026-01-10", "2026-01-20"):
        at(monkeypatch, day)
        write(
            server,
            {
                "ledger/service/src/main/kotlin/com/example/server/ledger/Ledger.kt": f"{LEDGER_SOURCE}// {day}\n"
            },
        )
        commit(server, f"change ledger on {day} (#2)")
    monkeypatch.delenv("GIT_AUTHOR_DATE")
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    return [RepoSpec("acme/server", server, "main"), RepoSpec("acme/lib", library, "main")]


def test_week_starts_are_seven_days_apart():
    assert week_starts(date(2025, 12, 31), date(2026, 1, 14)) == [
        date(2025, 12, 31),
        date(2026, 1, 7),
        date(2026, 1, 14),
    ]


def test_each_week_sees_its_own_commits_and_history(tmp_path, dated_repos):
    store = tmp_path / "store"
    options = WeeklyOptions(date(2026, 1, 5), date(2026, 1, 19))
    built = run_weekly(store, dated_repos, options)
    assert built == ["week-2026-01-05", "week-2026-01-12", "week-2026-01-19"]

    def ledger_changes(week: str) -> int:
        con = Snapshot(store, week).connect()
        return con.execute("SELECT count(*) FROM change_items WHERE node_id = ?", [LEDGER]).fetchone()[0]

    # The initial commit, then one more change by the 12th; the change on the 20th is after every week.
    assert [ledger_changes(week) for week in built] == [1, 2, 2]
    inputs = [Snapshot(store, week).info()["inputs"]["acme/server"] for week in built]
    assert inputs[0] != inputs[1] == inputs[2]


def test_series_has_one_point_per_week_and_resumes(tmp_path, dated_repos):
    store = tmp_path / "store"
    options = WeeklyOptions(date(2026, 1, 5), date(2026, 1, 12))
    run_weekly(store, dated_repos, options)
    series = duckdb.connect().execute(
        f"SELECT snapshot, value FROM '{store / SERIES_PATH}'"
        " WHERE node = ? AND metric = 'cycle_size' AND role = 'node' ORDER BY as_of",
        [LEDGER],
    )
    assert series.fetchall() == [("week-2026-01-05", 2.0), ("week-2026-01-12", 2.0)]
    system = duckdb.connect().execute(
        f"SELECT count(*) FROM '{store / SERIES_PATH}' WHERE role = 'scope' AND metric = 'cycle_count'"
        " AND level = 'file' AND node = ?",
        [SYSTEM_ID],
    )
    assert system.fetchone()[0] == 2
    assert run_weekly(store, dated_repos, options) == []


def test_explorer_walks_the_tree_and_reads_series(tmp_path, dated_repos):
    store = tmp_path / "store"
    run_weekly(store, dated_repos, WeeklyOptions(date(2026, 1, 5), date(2026, 1, 12)))
    queries = GraphQueries(Snapshot(store, "week-2026-01-12"))
    explorer = Explorer(queries.con, store)
    assert queries.meta() == queries.meta()  # a query mustn't leave a result open on the shared connection
    root = explorer.tree(None)
    assert {child["id"] for child in root["children"]} == {"repo:acme/server", "repo:acme/lib"}
    package = explorer.tree(explorer.tree(LEDGER)["parent"])
    assert [step["kind"] for step in package["path"]] == ["system", "repo", "service", "module", "package"]
    ledger = next(child for child in package["children"] if child["id"] == LEDGER)
    assert ledger["metrics"]["cycle_size"] == 2
    series = {(s["role"], s["metric"]): s["points"] for s in explorer.series(LEDGER)["series"]}
    assert [value for _, value in series[("node", "cycle_size")]] == [2.0, 2.0]


def test_the_tree_rolls_scores_up_from_everything_below(tmp_path, dated_repos):
    store = tmp_path / "store"
    run_weekly(store, dated_repos, WeeklyOptions(date(2026, 1, 12), date(2026, 1, 12)))
    queries = GraphQueries(Snapshot(store, "week-2026-01-12"))
    explorer = Explorer(queries.con, store)
    rollup = Rollup(queries.con)
    root = rollup.children(None)
    assert root["scores"]["loc"] == sum(repo["loc"] for repo in root["children"])
    assert root["scores"]["files"] == sum(repo["files"] for repo in root["children"])
    server = rollup.children("repo:acme/server")["scores"]
    package = rollup.children(explorer.tree(LEDGER)["parent"])
    ledger = next(child for child in package["children"] if child["id"] == LEDGER)
    assert (root["scores"]["largest_cycle"], root["scores"]["cycle_loc_share"]) == (1, 0)  # no package cycles
    # Ledger.kt and Entry.kt are in one file cycle: one finding, counted once for their package.
    assert (ledger["findings"], package["scores"]["findings"], server["findings"]) == (1, 1, 1)
    # A commit counts once per node, however many files below it changed.
    assert ledger["changes_30d"] == max(child["changes_30d"] for child in package["children"])
    assert server["changes_30d"] == ledger["changes_30d"]


def test_a_plain_extract_invalidates_the_weekly_history_and_becomes_latest(tmp_path, dated_repos):
    store = tmp_path / "store"
    run_weekly(store, dated_repos, WeeklyOptions(date(2026, 1, 5), date(2026, 1, 5)))
    extent = store / "history" / HISTORY_EXTENT
    assert extent.exists()
    assert not (store / "snapshots" / "history").exists()
    snapshot = extract(store, dated_repos, ExtractOptions(snapshot_id="adhoc"))
    analyze(snapshot)
    assert not extent.exists()  # it replaced the history weekly extracted
    assert latest_snapshot(store).id == "adhoc"


def test_a_week_before_a_repo_existed_covers_the_others(tmp_path, dated_repos, monkeypatch):
    at(monkeypatch, "2025-12-20")
    older = make_repo(tmp_path / "older", LIBRARY)
    monkeypatch.delenv("GIT_AUTHOR_DATE")
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    repos = [dated_repos[0], RepoSpec("acme/lib", older, "main")]
    built = run_weekly(tmp_path / "store", repos, WeeklyOptions(date(2025, 12, 29), date(2026, 1, 5)))
    assert built == ["week-2025-12-29", "week-2026-01-05"]
    assert list(Snapshot(tmp_path / "store", built[0]).info()["inputs"]) == ["acme/lib"]
    assert sorted(Snapshot(tmp_path / "store", built[1]).info()["inputs"]) == ["acme/lib", "acme/server"]


def test_the_explorer_follows_a_fixed_cohort_and_sizes(tmp_path, dated_repos):
    store = tmp_path / "store"
    run_weekly(store, dated_repos, WeeklyOptions(date(2026, 1, 5), date(2026, 1, 12)))
    queries = GraphQueries(Snapshot(store, "week-2026-01-12"))
    explorer = Explorer(queries.con, store)
    sizes = {
        (s["metric"], len(s["points"])) for s in explorer.series(SYSTEM_ID)["series"] if s["role"] == "node"
    }
    assert {("loc", 2), ("file_count", 2)} <= sizes
    cohort = explorer.cohort("repo:acme/lib", "service", None)
    assert cohort["members"] == 2  # common and protos
    loc = next(s for s in cohort["series"] if s["metric"] == "loc")
    assert len(loc["points"]) == 2 and loc["points"][0][1] > 0
    assert explorer.cohort(SYSTEM_ID, "bogus", None)["members"] == 0
    assert isinstance(explorer.size_correlation(), list)  # too few nodes here for any rho
    inside = {
        (s["metric"], s["level"]): s["points"]
        for s in explorer.series("repo:acme/lib")["series"]
        if s["role"] == "scope"
    }
    assert inside[("node_count", "service")][0][1] == 2
