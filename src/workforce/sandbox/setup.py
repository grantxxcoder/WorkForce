"""Installing a project's dependencies for the sandbox. Only the owner runs this.

It is the one step that needs the internet, so it runs in its own short-lived container
that has no secrets, and installs exactly what the default branch's lock file pins.
"""

import hashlib
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class SetupError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProjectSetup:
    name: str
    repo_owner: str
    repo_name: str
    default_branch: str
    setup_command: str
    deps: list[str]


def project_from_seed(seed_file: Path, name: str) -> ProjectSetup:
    projects: list[dict[str, Any]] = tomllib.loads(seed_file.read_text()).get("projects", [])
    for entry in projects:
        if entry["name"].lower() == name.lower():
            return ProjectSetup(
                name=entry["name"],
                repo_owner=entry["repo_owner"],
                repo_name=entry["repo_name"],
                default_branch=entry.get("default_branch", "main"),
                setup_command=entry.get("setup_command", ""),
                deps=list(entry.get("deps", [])),
            )
    known = ", ".join(entry["name"] for entry in projects) or "none"
    raise SetupError(f"No project called {name!r} in {seed_file} (found: {known})")


def deps_home(deps_dir: Path, project_name: str) -> Path:
    return deps_dir / project_name.lower().replace(" ", "-")


STAMP = ".workforce-deps"  # in a project's dependencies: what they were installed from
# The files that decide what a project depends on. A change to any of them means the
# installed dependencies no longer match the code.
_DEPENDENCY_FILES = (
    "pyproject.toml",
    "uv.lock",
    "requirements.txt",
    "constraints.txt",
    "poetry.lock",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
)


def fingerprint(clone: Path, ref: str) -> str:
    """A short mark of what a project depends on at ``ref``. "" if that cannot be read."""
    listed = subprocess.run(
        ["git", "-C", str(clone), "ls-tree", ref, "--", *_DEPENDENCY_FILES],
        capture_output=True,
        check=False,
    )
    if listed.returncode != 0 or not listed.stdout.strip():
        return ""
    return hashlib.sha256(listed.stdout).hexdigest()[:16]


def outdated(clone: Path, ref: str, home: Path) -> bool:
    """Whether the installed dependencies were made from other files than the code has now.

    Dependencies installed before this was recorded count as outdated, once. When the
    code cannot be read there is nothing to compare, so they are left alone.
    """
    wanted = fingerprint(clone, ref)
    if not wanted:
        return False
    stamp = home / STAMP
    return (stamp.read_text().strip() if stamp.is_file() else "") != wanted


def install(project: ProjectSetup, *, repos_dir: Path, deps_dir: Path) -> Path:
    """Check out the default branch and run the project's setup command there."""
    if not project.setup_command:
        raise SetupError(f"{project.name} has no setup_command in the seed file")
    clone = repos_dir / project.repo_owner / project.repo_name
    if not clone.exists():
        raise SetupError(
            f"There is no copy of {project.repo_name} yet. Download it first:\n"
            f"  docker compose run --rm api workforce fetch {project.name}\n"
            "then run this again."
        )
    home = deps_home(deps_dir, project.name)
    # Built beside the current copy and swapped in at the end, so a failed install
    # leaves the working one in place and running checks lose it only for an instant.
    fresh, old = home.with_name(f"{home.name}.new"), home.with_name(f"{home.name}.old")
    for leftover in (fresh, old):
        shutil.rmtree(leftover, ignore_errors=True)
    fresh.mkdir(parents=True)
    _export(clone, f"origin/{project.default_branch}", fresh)
    done = subprocess.run(project.setup_command, shell=True, cwd=fresh, check=False)
    if done.returncode != 0:
        raise SetupError(f"{project.setup_command!r} failed with exit code {done.returncode}")
    missing = [name for name in project.deps if not (fresh / name).exists()]
    if missing:
        raise SetupError(f"Setup finished but did not create: {', '.join(missing)}")
    (fresh / STAMP).write_text(fingerprint(clone, f"origin/{project.default_branch}"))
    if home.exists():
        home.rename(old)
    fresh.rename(home)
    shutil.rmtree(old, ignore_errors=True)
    return home


def _export(clone: Path, ref: str, into: Path) -> None:
    with tempfile.TemporaryFile() as archive:
        done = subprocess.run(
            ["git", "-C", str(clone), "archive", "--format=tar", ref],
            stdout=archive,
            stderr=subprocess.PIPE,
            check=False,
        )
        if done.returncode != 0:
            raise SetupError(f"Could not read {ref}: {done.stderr.decode().strip()}")
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            tar.extractall(into, filter="data")
