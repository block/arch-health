import pytest

from archhealth import extractors, ids
from archhealth.gitsource import RepoSpec
from archhealth.schema import SYSTEM_ID


@pytest.mark.parametrize(
    ("node_id", "repo", "local"),
    [
        (ids.repo_id("acme/billing"), "repo:acme/billing", "repo:acme/billing"),
        (ids.service_id("acme/billing", "ledger"), "repo:acme/billing", "ledger"),
        (ids.module_id("acme/billing", "ledger/api"), "repo:acme/billing", "ledger/api"),
        (ids.package_id("acme/billing", "ledger/api", ""), "repo:acme/billing", "ledger/api:(default)"),
        (
            ids.file_id("acme/billing", "ledger/api/src/main/A.java"),
            "repo:acme/billing",
            "ledger/api/src/main/A.java",
        ),
        (SYSTEM_ID, SYSTEM_ID, SYSTEM_ID),
    ],
)
def test_ids_name_their_repo_and_local_part(node_id, repo, local):
    assert ids.repo_of(node_id) == repo
    assert ids.local_part(node_id) == local


@pytest.mark.parametrize("name", ["acme:billing", "acme__billing"])
def test_repo_names_that_would_break_ids_or_part_names_are_rejected(name):
    with pytest.raises(ValueError):
        RepoSpec.parse(f"{name}=/tmp/x")


def test_extractors_are_selected_by_name_and_unknown_names_fail():
    assert list(extractors.select(("build", "jvm"))) == ["build", "jvm"]
    assert extractors.snapshot_extractors(("jvm", "git")) == ("jvm",)
    with pytest.raises(ValueError, match="registered"):
        extractors.select(("jvm", "nope"))
