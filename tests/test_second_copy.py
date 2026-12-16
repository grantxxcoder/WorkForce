"""scripts/second-copy: try a change beside the running WorkForce, then promote it.

Docker and curl are stood in for; git is real.
"""

import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/second-copy"

DOCKER = """#!/usr/bin/env bash
# Records what it was asked. Starting the bad version scribbles on the database.
echo "$PWD :: $*" >> "$SHIMS/docker.log"
if [[ " $* " == *" up "* && "$PWD" == "$MAIN" ]]; then
  if [ "$(git -C "$MAIN" rev-parse HEAD)" = "$(cat "$SHIMS/bad" 2>/dev/null)" ]; then
    echo "migrated by the bad version" > "$MAIN/data/workforce.db"
  fi
fi
exit 0
"""
CURL = """#!/usr/bin/env bash
# The running WorkForce does not answer while it is on the bad version; the second copy
# fails one page when told to.
url="${@: -1}"
if [[ "$url" == *":8000/"* ]]; then
  [ "$(git -C "$MAIN" rev-parse HEAD)" = "$(cat "$SHIMS/bad" 2>/dev/null)" ] && exit 22
fi
if [[ "$url" == *":8001/"* && -f "$SHIMS/second-fails" && "$url" == *"/office/inbox" ]]; then
  exit 22
fi
exit 0
"""


def make_database(path: Path) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE note (text TEXT)")
        connection.execute("INSERT INTO note VALUES ('the real database')")


def read_database(path: Path) -> str:
    """What the database holds; a file that is no longer a database says so."""
    try:
        with sqlite3.connect(path) as connection:
            return str(connection.execute("SELECT text FROM note").fetchone()[0])
    except sqlite3.DatabaseError:
        return "not a database"


def git(where: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


class Setup:
    def __init__(self, tmp_path: Path) -> None:
        self.origin = tmp_path / "origin.git"
        self.main = tmp_path / "WorkForce"
        self.copy = tmp_path / "WorkForce-second-copy"
        self.shims = tmp_path / "shims"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.main)], check=True)
        git(self.main, "config", "user.email", "t@example.com")
        git(self.main, "config", "user.name", "T")
        (self.main / "scripts").mkdir()
        (self.main / "config").mkdir()
        shutil.copy(REPO / SCRIPT, self.main / SCRIPT)
        shutil.copy(REPO / "docker-compose.second.yml", self.main)
        (self.main / ".gitignore").write_text("data/\nconfig/seed.toml\n")
        (self.main / "config" / "seed.example.toml").write_text("")
        (self.main / "app.txt").write_text("one\n")
        git(self.main, "add", "-A")
        git(self.main, "commit", "-q", "-m", "first")
        git(self.main, "push", "-q", "origin", "main")
        self.first = git(self.main, "rev-parse", "HEAD")
        # The change to try, pushed as a branch.
        git(self.main, "checkout", "-q", "-b", "feature")
        (self.main / "app.txt").write_text("two\n")
        git(self.main, "commit", "-q", "-am", "second")
        git(self.main, "push", "-q", "origin", "feature")
        self.change = git(self.main, "rev-parse", "HEAD")
        git(self.main, "checkout", "-q", "main")
        # What is running: a database and a seed file that are not in git.
        (self.main / "data").mkdir()
        make_database(self.main / "data" / "workforce.db")
        (self.main / "config" / "seed.toml").write_text("mine")
        self.shims.mkdir()
        for name, body in (("docker", DOCKER), ("curl", CURL)):
            (self.shims / name).write_text(body)
            (self.shims / name).chmod(0o755)

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "PATH": f"{self.shims}:{os.environ['PATH']}",
            "SHIMS": str(self.shims),
            "MAIN": str(self.main),
            "SECOND_COPY_POLL": "0",
            "SECOND_COPY_WAIT": "4",
        }
        return subprocess.run(
            ["bash", str(self.main / SCRIPT), *args], capture_output=True, text=True, env=env
        )

    def merge_on_github(self) -> None:
        git(self.origin, "update-ref", "refs/heads/main", self.change)

    @property
    def docker(self) -> str:
        log = self.shims / "docker.log"
        return log.read_text() if log.exists() else ""

    @property
    def database(self) -> str:
        return read_database(self.main / "data" / "workforce.db")


@pytest.fixture
def setup(tmp_path) -> Setup:
    return Setup(tmp_path)


def test_trying_a_change_builds_it_beside_the_real_one_on_a_copy_of_the_data(setup):
    done = setup.run("try", "feature")

    assert done.returncode == 0, done.stdout + done.stderr
    assert "The second copy is up: http://127.0.0.1:8001/office" in done.stdout
    assert git(setup.copy, "rev-parse", "HEAD") == setup.change
    assert (setup.copy / "app.txt").read_text() == "two\n"
    assert read_database(setup.copy / "data" / "workforce.db") == "the real database"
    assert (setup.copy / "config" / "seed.toml").read_text() == "mine"
    # Its own project name and file, so the running services are never touched.
    [up] = [line for line in setup.docker.splitlines() if " up " in line]
    assert up.startswith(f"{setup.copy} :: compose -p workforce-second -f docker-compose.second")
    assert git(setup.main, "rev-parse", "HEAD") == setup.first, "the real one did not move"
    assert "checks passed: yes" in setup.run("status").stdout


def test_a_second_copy_that_cannot_read_the_data_fails_and_changes_nothing(setup):
    (setup.shims / "second-fails").write_text("")

    done = setup.run("try", "feature")

    assert done.returncode == 1
    assert "FAILED  /office/inbox" in done.stdout
    assert "The WorkForce you run is untouched." in done.stderr
    setup.merge_on_github()
    refused = setup.run("promote")
    assert refused.returncode == 1 and "did not pass its checks" in refused.stderr
    assert git(setup.main, "rev-parse", "HEAD") == setup.first


def test_promoting_waits_for_the_owner_to_merge_it_himself(setup):
    assert setup.run("promote").returncode == 1, "nothing has been tried"
    setup.run("try", "feature")

    refused = setup.run("promote")

    assert refused.returncode == 1
    assert "is not merged into main yet. Merge it on GitHub first" in refused.stderr
    assert git(setup.main, "rev-parse", "HEAD") == setup.first


def test_promoting_backs_up_the_data_updates_the_real_one_and_stops_the_copy(setup):
    setup.run("try", "feature")
    setup.merge_on_github()

    done = setup.run("promote")

    assert done.returncode == 0, done.stdout + done.stderr
    assert "Promoted." in done.stdout
    assert git(setup.main, "rev-parse", "HEAD") == setup.change
    [backup] = (setup.main / "data" / "backups").iterdir()
    assert read_database(backup) == "the real database"
    lines = setup.docker.splitlines()
    assert f"{setup.main} :: compose up -d --build" in lines
    assert lines[-1].endswith("-f docker-compose.second.yml down")
    assert "There is no second copy" in setup.run("status").stdout


def test_a_promotion_that_does_not_come_up_puts_the_old_version_and_the_data_back(setup):
    setup.run("try", "feature")
    setup.merge_on_github()
    (setup.shims / "bad").write_text(setup.change)  # the new version will not answer

    done = setup.run("promote")

    assert done.returncode == 1
    assert "It did not come up. Putting the old version back." in done.stdout
    assert "the old version" in done.stderr and "your database are back" in done.stderr
    assert git(setup.main, "rev-parse", "HEAD") == setup.first
    assert setup.database == "the real database", "what the bad version did to it is undone"


def test_local_changes_are_never_overwritten_by_a_promotion(setup):
    setup.run("try", "feature")
    setup.merge_on_github()
    (setup.main / "app.txt").write_text("my own edit\n")

    refused = setup.run("promote")

    assert refused.returncode == 1 and "has changes of its own" in refused.stderr
    assert (setup.main / "app.txt").read_text() == "my own edit\n"
