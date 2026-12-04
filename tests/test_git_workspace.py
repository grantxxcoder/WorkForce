from pathlib import Path

import pytest

from tests.conftest import git
from workforce.workspace.git import GitWorkspace


@pytest.fixture
def workspace(tmp_path: Path, remote: Path) -> GitWorkspace:
    return GitWorkspace(
        repos_dir=tmp_path / "repos",
        worktrees_dir=tmp_path / "worktrees",
        remote_base=str(remote.parent.parent),
    )


def test_clone_then_fetch_reuses_the_same_clone(workspace):
    first = workspace.sync_clone("acme", "demo", token="")
    marker = first / ".git" / "marker"
    marker.touch()
    assert workspace.sync_clone("acme", "demo", token="") == first
    assert marker.exists()


def test_interrupted_clone_is_replaced(workspace, tmp_path):
    """A clone killed part-way leaves a .git with no commits; it must not be reused."""
    broken = tmp_path / "repos" / "acme" / "demo"
    broken.mkdir(parents=True)
    git(broken, "init")

    clone = workspace.sync_clone("acme", "demo", token="")
    worktree = workspace.add_worktree(clone, name="ada/task-1", branch="wf/t", base_branch="main")
    assert (worktree / "README.md").exists()


def test_leftover_scratch_directory_does_not_block_cloning(workspace, tmp_path):
    leftover = tmp_path / "repos" / "acme" / "demo.partial"
    leftover.mkdir(parents=True)
    (leftover / "junk").touch()

    clone = workspace.sync_clone("acme", "demo", token="")
    assert (clone / "README.md").exists()
    assert not leftover.exists()
