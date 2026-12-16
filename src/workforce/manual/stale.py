"""Which sections no longer match the code: decided by git, not by an agent."""

import subprocess
from dataclasses import dataclass
from pathlib import Path

from workforce.manual.sections import Section


@dataclass(frozen=True)
class Freshness:
    current: bool
    changes: list[str]  # "abc1234 Subject" for each commit since the last review

    @property
    def summary(self) -> str:
        if self.current:
            return "Matches the code"
        count = len(self.changes)
        return f"The code it covers changed {count} time{'s' if count != 1 else ''} since"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
    )


def head(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def freshness(root: Path, section: Section) -> Freshness:
    known = _git(root, "cat-file", "-e", f"{section.reviewed_at}^{{commit}}").returncode == 0
    if not known:
        return Freshness(False, [f"{section.reviewed_at[:7]} is not a commit in this repository"])
    log = _git(root, "log", "--format=%h %s", f"{section.reviewed_at}..HEAD", "--", *section.covers)
    changes = [line for line in log.stdout.splitlines() if line.strip()]
    return Freshness(not changes, changes)


def changes_since(root: Path, section: Section, *, limit: int = 15_000) -> str:
    """What changed in the files a section covers since its review, as one diff."""
    log = _git(
        root, "log", "-p", "--format=commit %h %s", f"{section.reviewed_at}..HEAD", "--",
        *section.covers,
    ).stdout  # fmt: skip
    if len(log) > limit:
        log = log[:limit] + "\n[cut short: read the files themselves for the rest]"
    return log
