import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import Engine

from workforce.db import init_db, make_engine, session_scope
from workforce.seed import seed

SEED = {
    "projects": [{"name": "Demo", "repo_owner": "acme", "repo_name": "demo"}],
    "teams": [
        {"name": "Alpha", "type": "code", "project": "Demo"},
        {"name": "Beta", "type": "research", "project": "Demo"},
    ],
    "roles": [
        {
            "name": "Engineer",
            "purpose": "Write code.",
            "instructions": "Be careful.",
            "allowed_tools": ["Read", "Edit", "Write"],
            "write_scope": ["src/*", "README.md"],
            "model": "test-model",
        }
    ],
    "agents": [
        {"name": "Ada", "role": "Engineer", "team": "Alpha"},
        {"name": "Bo", "role": "Engineer", "team": "Alpha"},
        {"name": "Cy", "role": "Engineer", "team": "Beta"},
    ],
}


@dataclass(frozen=True)
class Ids:
    project: int = 1
    alpha: int = 1
    beta: int = 2
    ada: int = 1
    bo: int = 2
    cy: int = 3


@pytest.fixture
def ids() -> Ids:
    return Ids()


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(engine)
    with session_scope(engine) as session:
        seed(session, {key: [dict(row) for row in rows] for key, rows in SEED.items()})
    yield engine
    engine.dispose()


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """A local bare repository standing in for github.com/acme/demo."""
    bare = tmp_path / "remotes" / "acme" / "demo"
    bare.mkdir(parents=True)
    git(bare, "init", "--bare", "--initial-branch=main")
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "--initial-branch=main")
    (source / "README.md").write_text("# demo\n")
    git(source, "add", "-A")
    git(source, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "init")
    git(source, "push", str(bare), "main")
    return bare
