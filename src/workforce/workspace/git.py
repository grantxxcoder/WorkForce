"""Git plumbing: one clone per repo, one isolated worktree and branch per task."""

import base64
import fcntl
import os
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class GitError(RuntimeError):
    pass


class GitWorkspace:
    def __init__(self, *, repos_dir: Path, worktrees_dir: Path, remote_base: str) -> None:
        self._repos_dir = repos_dir
        self._worktrees_dir = worktrees_dir
        self._remote_base = remote_base.rstrip("/")

    def sync_clone(self, owner: str, repo: str, *, token: str) -> Path:
        """Clone the repo on first use, otherwise fetch. Returns the clone path.

        One at a time per repository: two agents starting on a new project at the same
        moment would otherwise both clone into the same scratch folder and wreck it.
        """
        clone = self._repos_dir / owner / repo
        with _locked(clone.with_name(f"{clone.name}.lock")):
            if clone.exists() and not self._is_healthy(clone):
                shutil.rmtree(clone)  # left broken by an interrupted run; start again
            if clone.exists():
                self._git(clone, "fetch", "--prune", "origin", token=token)
            else:
                self._clone(f"{self._remote_base}/{owner}/{repo}", clone, token=token)
        return clone

    def reachable(self, owner: str, repo: str, *, token: str) -> str:
        """Empty if the repository can be read with this token; otherwise what git said."""
        self._repos_dir.mkdir(parents=True, exist_ok=True)
        url = f"{self._remote_base}/{owner}/{repo}"
        try:
            self._git(self._repos_dir, "ls-remote", "--heads", url, token=token)
        except GitError as exc:
            return str(exc)
        return ""

    def is_cloned(self, owner: str, repo: str) -> bool:
        clone = self.clone_path(owner, repo)
        return clone.exists() and self._is_healthy(clone)

    def _clone(self, url: str, clone: Path, *, token: str) -> None:
        """Clone into a scratch directory and rename, so a clone is never half there."""
        partial = clone.with_name(f"{clone.name}.partial")
        shutil.rmtree(partial, ignore_errors=True)
        partial.parent.mkdir(parents=True, exist_ok=True)
        self._git(partial.parent, "clone", url, partial.name, token=token)
        partial.rename(clone)

    def _is_healthy(self, clone: Path) -> bool:
        try:
            self._git(clone, "rev-parse", "--verify", "HEAD")
        except GitError:
            return False
        return True

    def add_worktree(self, clone: Path, *, name: str, branch: str, start_point: str) -> Path:
        """Create a fresh worktree on ``branch``, starting from ``start_point``."""
        worktree = self._fresh_path(clone, name)
        self._git(clone, "worktree", "add", "-B", branch, str(worktree), start_point)
        return worktree

    def add_detached_worktree(self, clone: Path, *, name: str, ref: str) -> Path:
        """Create a read-only style checkout of ``ref`` that belongs to no branch."""
        worktree = self._fresh_path(clone, name)
        self._git(clone, "worktree", "add", "--detach", str(worktree), ref)
        return worktree

    def clone_path(self, owner: str, repo: str) -> Path:
        """Where this machine's copy of a repository is kept."""
        return self._repos_dir / owner / repo

    def move_to(self, worktree: Path, ref: str) -> None:
        """Bring a detached checkout to ``ref``, leaving files git does not track."""
        self._git(worktree, "checkout", "--force", "--detach", ref)

    def _fresh_path(self, clone: Path, name: str) -> Path:
        worktree = self._worktrees_dir / name
        self.remove_worktree(clone, worktree)
        worktree.parent.mkdir(parents=True, exist_ok=True)
        return worktree

    def remote_branch_exists(self, clone: Path, branch: str) -> bool:
        try:
            self._git(clone, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}")
        except GitError:
            return False
        return True

    def diff(self, clone: Path, *, base: str, head: str) -> str:
        """What ``head`` changed since it branched from ``base``."""
        return self._git(clone, "diff", f"{base}...{head}")

    def files_changed(self, clone: Path, *, base: str, head: str) -> list[str]:
        """Paths ``head`` changed since it branched from ``base``."""
        listed = self._git(clone, "diff", "--name-only", f"{base}...{head}")
        return [line for line in listed.splitlines() if line]

    def remove_worktree(self, clone: Path, worktree: Path) -> None:
        if worktree.exists():
            self._git(clone, "worktree", "remove", "--force", str(worktree))
        shutil.rmtree(worktree, ignore_errors=True)
        self._git(clone, "worktree", "prune")

    def changed_files(self, worktree: Path) -> list[str]:
        """Paths (relative, POSIX) that differ from HEAD, including untracked files."""
        output = self._git(worktree, "status", "--porcelain", "-z", "--untracked-files=all")
        entries = [entry for entry in output.split("\0") if entry]
        paths: list[str] = []
        skip_next = False
        for entry in entries:
            if skip_next:  # the original path of a rename; the new path was already recorded
                skip_next = False
                paths.append(entry)
                continue
            status, path = entry[:2], entry[3:]
            paths.append(path)
            skip_next = "R" in status or "C" in status
        return sorted(set(paths))

    def discard_changes(self, worktree: Path) -> None:
        self._git(worktree, "reset", "--hard")
        self._git(worktree, "clean", "-fd")

    def commit_all(self, worktree: Path, *, message: str, author: str, email: str) -> None:
        self._git(worktree, "add", "-A")
        self._git(
            worktree, "-c", f"user.name={author}", "-c", f"user.email={email}",
            "commit", "-m", message,
        )  # fmt: skip

    def push(self, worktree: Path, branch: str, *, token: str) -> None:
        # Force is safe here: task branches are owned by exactly one agent, and a
        # retried task must replace its earlier attempt.
        self._git(worktree, "push", "--force", "origin", f"{branch}:{branch}", token=token)

    def _git(self, cwd: Path, *args: str, token: str = "") -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=_git_env(token),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise GitError(f"git {args[0]} failed: {result.stderr.strip()}")
        return result.stdout


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Hold a lock file, across threads and across the containers that share the folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _git_env(token: str) -> dict[str, str]:
    """Pass the token through the environment so it never appears in argv or on disk."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env |= {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraheader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
        }
    return env
