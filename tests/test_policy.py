from pathlib import Path

import pytest

from workforce.agents.policy import check_tool_call, in_scope, out_of_scope, unsupported_tools

SCOPE = ["src/*", "README.md"]


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    root = tmp_path / "wt"
    (root / "src").mkdir(parents=True)
    return root


def check(tool: str, worktree: Path, **tool_input: str) -> str | None:
    return check_tool_call(tool, tool_input, worktree=worktree, write_scope=SCOPE)


def test_scope_globs_cross_directories():
    assert in_scope("src/a/b.py", SCOPE)
    assert in_scope("README.md", SCOPE)
    assert not in_scope("docs/README.md", SCOPE)
    assert out_of_scope(["src/a.py", "setup.cfg"], SCOPE) == ["setup.cfg"]


def test_write_inside_scope_is_allowed(worktree):
    assert check("Write", worktree, file_path="src/new.py") is None
    assert check("Edit", worktree, file_path=str(worktree / "README.md")) is None


def test_write_outside_scope_is_refused(worktree):
    assert "write scope" in check("Write", worktree, file_path="setup.cfg")


def test_read_anywhere_in_worktree_is_allowed(worktree):
    assert check("Read", worktree, file_path="setup.cfg") is None
    assert check("Grep", worktree, pattern="x") is None


@pytest.mark.parametrize("path", ["/etc/passwd", "../outside.txt", "src/../../outside.txt"])
def test_paths_outside_worktree_are_refused(worktree, path):
    assert "outside your workspace" in check("Read", worktree, file_path=path)
    assert "outside your workspace" in check("Glob", worktree, path=path)


def test_symlink_escape_is_refused(worktree, tmp_path):
    (worktree / "src" / "link").symlink_to(tmp_path)
    assert "outside your workspace" in check("Write", worktree, file_path="src/link/x.py")


def test_git_directory_is_off_limits(worktree):
    assert ".git" in check("Read", worktree, file_path=".git/config")


def test_ungoverned_tools_are_refused(worktree):
    assert "not permitted" in check("Bash", worktree, command="ls")
    assert unsupported_tools(["Read", "Bash", "WebFetch"]) == ["Bash", "WebFetch"]
