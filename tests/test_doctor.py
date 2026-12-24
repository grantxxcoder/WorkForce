"""The health check: what is wrong with the setup, and how to fix it."""

import threading
import time
from dataclasses import replace
from pathlib import Path

from sqlmodel import Session

from tests.conftest import git
from workforce import intake, workspaces
from workforce.doctor import NOT_FROM_HERE, Probes, examine, report
from workforce.models import Brief, PlanStatus, Project, RunJob, RunStatus, Task, TaskStatus
from workforce.sandbox.setup import STAMP, deps_home, fingerprint
from workforce.staffing import Overlay
from workforce.workspace.git import GitWorkspace


def probes(tmp_path: Path, **changes) -> Probes:
    healthy = {
        "github_token": lambda: "token",
        "repo_problem": lambda owner, repo: "",
        "is_cloned": lambda owner, repo: True,
        "sandbox_problem": lambda: "",
        "installer_problem": lambda: "",
        "deps_dir": tmp_path / "deps",
        "repos_dir": tmp_path / "repos",
        "office_password": True,
    }
    return Probes(**{**healthy, **changes})


def wrong(findings) -> list[str]:
    return [finding.what for finding in findings if not finding.ok]


def test_a_healthy_setup_says_so(engine, ids, tmp_path):
    with Session(engine) as session:
        findings = examine(session, probes(tmp_path))
    # The test company has no Coach, a project with no checks and a team with no Lead.
    assert wrong(findings) == [
        "There is a Coach",
        "Demo: has no checks, so nothing proves a change works",
        "Beta: has a Lead",
    ]
    assert "3 thing(s) to fix." in report(findings)
    assert "OK    GitHub accepts the App's credentials" in report(findings)


def test_each_setup_fault_is_named_with_its_fix(engine, ids, tmp_path):
    (tmp_path / "repos" / "acme").mkdir(parents=True)
    with Session(engine) as session:
        project = session.get_one(Project, ids.project)
        project.checks, project.deps, project.setup_command = {"test": "t"}, [".venv"], "s"
        owner, repo = project.repo_owner, project.repo_name
        (tmp_path / "repos" / owner).mkdir(parents=True, exist_ok=True)
        (tmp_path / "repos" / owner / f"{repo}.partial").mkdir()
        blocked = Task(project_id=ids.project, team_id=ids.alpha, title="t", created_by="o")
        blocked.status, blocked.blocked_reason = TaskStatus.BLOCKED, "Agent made no changes."
        session.add(blocked)
        failed = Brief(team_id=ids.alpha, text="b", created_by="owner")
        failed.status, failed.detail = PlanStatus.FAILED, "GitError: git clone failed"
        session.add(failed)
        session.flush()
        findings = examine(
            session,
            probes(
                tmp_path,
                repo_problem=lambda owner, repo: "git ls-remote failed: Repository not found",
                is_cloned=lambda owner, repo: False,
                sandbox_problem=lambda: "does not answer (ConnectError)",
                office_password=False,
            ),
        )
        by_what = {finding.what: finding.fix for finding in findings if not finding.ok}

    text = "\n".join(f"{what} -> {fix}" for what, fix in by_what.items())
    assert "cannot be read (git ls-remote failed: Repository not found) -> GitHub, Settings" in text
    assert (
        "there is a copy of the repository -> docker compose run --rm api workforce fetch" in text
    )
    assert "no half-finished download is lying about -> rm -rf data/repos/" in text
    assert (
        "dependencies are installed for the sandbox -> docker compose run --rm sandbox-setup"
        in text
    )
    assert "someone on its teams may run the checks -> Office, Actions, Roles: tick Run" in text
    assert "The sandbox: does not answer (ConnectError) -> docker compose up -d sandbox" in text
    assert "The office has a password -> Add WORKFORCE_OFFICE_PASSWORD" in text
    assert f"Task {blocked.id} is blocked: Agent made no changes. -> /retry {blocked.id}" in text
    assert "could not be planned: GitError: git clone failed -> " in text and "--brief" in text


def test_github_refusing_is_reported_once_and_repositories_are_not_tried(engine, ids, tmp_path):
    def refuse() -> str:
        raise RuntimeError("401 Bad credentials")

    tried = []
    with Session(engine) as session:
        findings = examine(
            session,
            probes(tmp_path, github_token=refuse, repo_problem=lambda *a: tried.append(a) or ""),
        )
    assert "GitHub refused the App's credentials: 401 Bad credentials" in wrong(findings)
    assert tried == []


def test_two_agents_starting_on_a_new_project_do_not_wreck_each_others_download(
    remote: Path, tmp_path: Path
):
    """Seen live: two briefs for a project nobody had worked on yet, planned together."""
    git = GitWorkspace(
        repos_dir=tmp_path / "repos",
        worktrees_dir=tmp_path / "worktrees",
        remote_base=str(remote.parent.parent),
    )
    owner, repo = remote.parent.name, remote.name
    slow, real = [], git._clone

    def slow_clone(url, clone, *, token):
        slow.append(1)
        time.sleep(0.3)  # long enough for the other to arrive mid-download
        real(url, clone, token=token)

    git._clone = slow_clone
    errors: list[Exception] = []

    def go():
        try:
            git.sync_clone(owner, repo, token="")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(slow) == 1  # the others waited, then found it already there
    assert git.is_cloned(owner, repo)


def test_dependencies_are_installed_by_themselves_the_first_time_they_are_missing(
    harness, engine, ids, tmp_path
):
    """Seen live: a first task failed its checks because nobody had run sandbox-setup."""
    staff = harness.staff
    staff.deps = replace(staff.deps, deps_dir=tmp_path / "deps")
    with Session(engine) as session:
        project = session.get_one(Project, ids.project)
        session.expunge(project)
    staff.ensure_deps(project)  # nothing to install for a project with no setup command
    assert harness.installer.refreshed == []

    project.setup_command, project.deps = "uv sync", [".venv"]
    staff.ensure_deps(project)
    assert harness.installer.refreshed == ["Demo"]

    (deps_home(tmp_path / "deps", "Demo") / ".venv").mkdir(parents=True)
    staff.ensure_deps(project)  # already there: nothing more is asked of the installer
    assert harness.installer.refreshed == ["Demo"]


def test_what_is_not_a_fault_is_not_reported_as_one(engine, ids, tmp_path):
    """Seen live: a docs team flagged for having no Configurator, a task that was only
    waiting for its run, and services that simply cannot be reached from that container."""
    with Session(engine) as session:
        waiting = Task(project_id=ids.project, team_id=ids.alpha, title="t", created_by="o")
        waiting.status = TaskStatus.BLOCKED
        waiting.blocked_reason = "Waiting for the run it asked for: test"
        session.add(waiting)
        session.flush()
        findings = examine(
            session,
            probes(
                tmp_path,
                sandbox_problem=lambda: NOT_FROM_HERE,
                installer_problem=lambda: NOT_FROM_HERE,
            ),
        )
        said = report(findings)
    assert f"OK    Task {waiting.id} is waiting, not stuck: Waiting for the run" in said
    assert "OK    The sandbox: not checked from this container. Run it there: docker" in said
    assert not any("sandbox" in what or "Task" in what for what in wrong(findings))


def test_a_check_that_cannot_finish_in_time_is_named(engine, ids, tmp_path):
    """Seen live: three tasks reached the owner because the test check kept being stopped
    at 60 seconds, and nobody below him could see why."""
    with Session(engine) as session:
        for code in (0, 124, 124):  # lint passes; test keeps being stopped
            session.add(
                RunJob(
                    project_id=ids.project,
                    name="lint" if code == 0 else "test",
                    key="k",
                    command="c",
                    kind="check",
                    exit_code=code,
                    seconds=60,
                    status=RunStatus.DONE if code == 0 else RunStatus.STOPPED,
                )
            )
        session.flush()
        said = report(examine(session, probes(tmp_path)))
    assert "FIX   Demo: the 'test' check keeps being stopped for time" in said
    assert "raise WORKFORCE_CHECK_TIMEOUT_SECONDS" in said
    assert "'lint'" not in said


def straight(findings) -> list[str]:
    return [what for what in wrong(findings) if "straight to team" in what]


def a_workspace_with_a_team(session: Session, ids, template: int) -> tuple[int, str]:
    person, _, team = workspaces.create(
        session, Overlay(None), name="Personal", credential="personal",
        team_name="Side projects", template_id=template, project_id=ids.project,
    )  # fmt: skip
    session.flush()
    assert team is not None
    intake.set_workspace(session, person.id, to=team.id)
    session.flush()
    return person.id, team.name


def test_a_workspace_sending_requests_to_a_team_with_no_lead_is_flagged(engine, ids, tmp_path):
    with Session(engine) as session:
        _, team = a_workspace_with_a_team(session, ids, template=ids.beta)  # Beta has no Lead
        found = straight(examine(session, probes(tmp_path)))
    assert found == [
        f"The workspace Personal sends its requests straight to team {team}, which has no Lead"
    ]


def test_a_workspace_sending_requests_to_a_team_with_a_lead_is_not_flagged(engine, ids, tmp_path):
    with Session(engine) as session:
        a_workspace_with_a_team(session, ids, template=ids.alpha)  # Alpha has a Lead
        assert straight(examine(session, probes(tmp_path))) == []


def test_a_workspace_sending_requests_to_the_captain_is_not_flagged(engine, ids, tmp_path):
    with Session(engine) as session:
        workspaces.create(
            session, Overlay(None), name="Personal", credential="personal",
            team_name="Side projects", template_id=ids.beta, project_id=ids.project,
        )  # fmt: skip
        session.flush()
        assert straight(examine(session, probes(tmp_path))) == []


def test_dependencies_are_reinstalled_when_the_code_asks_for_others(harness, engine, ids, tmp_path):
    staff = harness.staff
    staff.deps = replace(staff.deps, deps_dir=tmp_path / "deps")
    with Session(engine) as session:
        project = session.get_one(Project, ids.project)
        session.expunge(project)
    project.setup_command, project.deps, project.checks = "uv sync", [".venv"], {"test": "t"}
    source = tmp_path / "source"  # a working copy of the repository agents clone from

    def push(text: str, message: str) -> None:
        (source / "pyproject.toml").write_text(text)
        git(source, "add", "-A")
        git(source, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)
        git(source, "push", "-q", str(harness.remote), "main")

    push("[project]\nname = 'demo'\n", "a manifest")
    clone = staff.deps.git.sync_clone(project.repo_owner, project.repo_name, token="")
    home = deps_home(tmp_path / "deps", "Demo")
    (home / ".venv").mkdir(parents=True)
    (home / STAMP).write_text(fingerprint(clone, "origin/main"))

    staff.ensure_deps(project)
    assert harness.installer.refreshed == [], "they match the code: nothing to do"

    push("[project]\nname = 'demo'\ndependencies = ['x']\n", "a new dependency")
    staff.deps.git.sync_clone(project.repo_owner, project.repo_name, token="")
    with Session(engine) as session:
        project_row = session.get_one(Project, ids.project)
        project_row.setup_command, project_row.deps = "uv sync", [".venv"]
        project_row.checks = {"test": "t"}
        session.add(project_row)
        session.commit()
        found = examine(session, probes(tmp_path, repos_dir=clone.parent.parent))
    assert "Demo: the sandbox's dependencies are older than the code" in wrong(found)
    fix = next(f.fix for f in found if "older than the code" in f.what)
    assert fix.startswith("docker compose run --rm sandbox-setup Demo")

    staff.ensure_deps(project)
    assert harness.installer.refreshed == ["Demo"], "and it is put right before the next task"
