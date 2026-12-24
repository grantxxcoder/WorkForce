"""A health check the owner can run: what is wrong with the setup, and the fix for each.

Everything here is looked at by code. It answers "why did that fail?" for the failures
that come from setup rather than from the work: a repository that cannot be reached, a
project whose dependencies were never installed, a team with nobody to lead it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlmodel import Session, col, select

from workforce import workspaces
from workforce.agents.policy import RUN_TOOL
from workforce.flow import KINDS, team_path
from workforce.models import (
    Agent,
    AgentKind,
    Brief,
    PlanStatus,
    Project,
    Role,
    RunJob,
    Task,
    TaskStatus,
)
from workforce.runs.scheduler import OUT_OF_TIME
from workforce.sandbox.setup import deps_home, outdated
from workforce.teams import active_teams


@dataclass(frozen=True)
class Finding:
    ok: bool
    what: str
    fix: str = ""

    def line(self) -> str:
        return f"OK    {self.what}" if self.ok else f"FIX   {self.what}\n      -> {self.fix}"


@dataclass(frozen=True)
class Probes:
    """The outside world, so the checks themselves can be tested without it."""

    github_token: Callable[[], str]  # raises if GitHub will not give one
    repo_problem: Callable[[str, str], str]  # owner, repo -> "" or what git said
    is_cloned: Callable[[str, str], bool]
    sandbox_problem: Callable[[], str]
    installer_problem: Callable[[], str]
    deps_dir: Path
    repos_dir: Path
    office_password: bool


NOT_FROM_HERE = "not from here"
IN_WORKER = "Run it there: docker compose run --rm worker workforce doctor"
WAITING = "Waiting for"
_RECENT_RUNS = 20  # how far back the doctor looks for a check that cannot finish


def _compose(command: str) -> str:
    return f"docker compose run --rm api workforce {command}"


def examine(session: Session, probes: Probes) -> list[Finding]:
    found: list[Finding] = []

    def check(ok: bool, what: str, fix: str) -> bool:
        found.append(Finding(ok, what, "" if ok else fix))
        return ok

    def service(name: str, problem: str) -> None:
        if problem == NOT_FROM_HERE:
            # Only the worker is on the sandbox's network; from anywhere else this is unknown.
            check(True, f"The {name}: not checked from this container. {IN_WORKER}", "")
            return
        what = f"The {name} answers" if not problem else f"The {name}: {problem}"
        check(not problem, what, f"docker compose up -d {name}, then docker compose logs {name}")

    try:
        probes.github_token()
        github = check(True, "GitHub accepts the App's credentials", "")
    except Exception as exc:
        fix = "Check the App id, installation id and private key in workforce.env"
        github = check(False, f"GitHub refused the App's credentials: {exc}", fix)
    service("sandbox", probes.sandbox_problem())
    service("installer", probes.installer_problem())

    agents = list(session.exec(select(Agent)))
    roles = {role.id: role for role in session.exec(select(Role))}
    for kind in (AgentKind.CAPTAIN, AgentKind.COACH):
        fix = f'Add an agent with kind = "{kind.value}" to config/seed.toml and seed again'
        check(any(a.kind is kind for a in agents), f"There is a {kind.value.title()}", fix)

    teams = active_teams(session)
    for project in session.exec(select(Project).order_by(col(Project.id))):
        on_it = [team for team in teams if team.project_id == project.id]
        if on_it:
            _project(check, probes, project, check_github=github)
            for name in _keeps_running_out_of_time(session, project):
                check(
                    False,
                    f"{project.name}: the {name!r} check keeps being stopped for time",
                    "Each try is now given more time than the last, so retry the task once. "
                    "If it still stops, the check is too slow for this machine: make it "
                    "faster, or raise WORKFORCE_CHECK_TIMEOUT_SECONDS in workforce.env",
                )
        for team in on_it:
            members = [a for a in agents if a.team_id == team.id]
            _team(check, team.name, members, roles)
            _path_roles(check, team.name, team_path(session, team), members, roles)
        if on_it:
            ids = {team.id for team in on_it}
            _cover(check, project, [a for a in agents if a.team_id in ids], roles)

    for workspace in workspaces.everyone(session):
        if workspace.credential:
            name = workspaces.KEY_PREFIX + workspace.credential
            check(
                workspaces.key_present(workspace),
                f"The workspace {workspace.name} has its key, {name}",
                f"Add {name}=<the API key> to workforce.env, then docker compose up -d. Until "
                "then that workspace starts no work",
            )

    fix = "Add WORKFORCE_OFFICE_PASSWORD=... to workforce.env, then docker compose up -d"
    check(probes.office_password, "The office has a password", fix)
    for task in session.exec(select(Task).where(Task.status == TaskStatus.BLOCKED)):
        why = (task.blocked_reason or "no reason recorded").splitlines()[0][:110]
        if why.startswith(WAITING):
            # Not stuck: it resumes by itself when the answer, package or run arrives.
            check(True, f"Task {task.id} is waiting, not stuck: {why}", "")
            continue
        fix = f"/retry {task.id} once the cause above is fixed, or /cancel {task.id}"
        check(False, f"Task {task.id} is blocked: {why}", fix)
    for brief in session.exec(select(Brief).where(Brief.status == PlanStatus.FAILED)):
        why = (brief.detail or "no reason recorded").splitlines()[0][:110]
        fix = f"{_compose(f'replan {brief.id} --brief')} once the cause above is fixed"
        check(False, f"Brief {brief.id} could not be planned: {why}", fix)
    return found


def _keeps_running_out_of_time(session: Session, project: Project) -> list[str]:
    """Checks of this project whose latest run was stopped at its time limit.

    A check that cannot finish blocks review however good the work is, and the agent
    doing the work cannot see why, so it ends up asking the owner.
    """
    recent = session.exec(
        select(RunJob)
        .where(RunJob.project_id == project.id, RunJob.kind == "check")
        .order_by(col(RunJob.id).desc())
        .limit(_RECENT_RUNS)
    )
    latest: dict[str, int | None] = {}
    for job in recent:
        latest.setdefault(job.name, job.exit_code)
    return sorted(name for name, code in latest.items() if code == OUT_OF_TIME)


Check = Callable[[bool, str, str], bool]


def _project(check: Check, probes: Probes, project: Project, *, check_github: bool) -> None:
    name, owner, repo = project.name, project.repo_owner, project.repo_name
    if check_github:
        problem = probes.repo_problem(owner, repo)
        last = problem.splitlines()[-1] if problem else ""
        what = f"{owner}/{repo} can be read" if not problem else f"cannot be read ({last})"
        fix = "GitHub, Settings, Applications, your App, Configure: add this repository"
        check(not problem, f"{name}: {what}", fix)
    fix = f"{_compose(f'fetch {name}')}  (or it is downloaded with the first task)"
    check(probes.is_cloned(owner, repo), f"{name}: there is a copy of the repository", fix)
    stale = probes.repos_dir / owner / f"{repo}.partial"
    fix = f"rm -rf data/repos/{owner}/{repo}.partial"
    check(not stale.exists(), f"{name}: no half-finished download is lying about", fix)
    if not project.checks:
        fix = "Add [projects.checks] (test, lint) to its entry in config/seed.toml"
        check(False, f"{name}: has no checks, so nothing proves a change works", fix)
    elif project.deps:
        home = deps_home(probes.deps_dir, name)
        missing = ", ".join(dep for dep in project.deps if not (home / dep).exists())
        fix = (
            f"docker compose run --rm sandbox-setup {name}  (missing: {missing}; it is "
            "also done by itself when the next task starts)"
        )
        check(not missing, f"{name}: dependencies are installed for the sandbox", fix)
        clone = probes.repos_dir / owner / repo
        if not missing and outdated(clone, f"origin/{project.default_branch}", home):
            fix = (
                f"docker compose run --rm sandbox-setup {name}  (the project's dependency "
                "files changed after they were installed, so checks may fail on a "
                "dependency the sandbox lacks; it is also done by itself when the next "
                "task starts)"
            )
            check(False, f"{name}: the sandbox's dependencies are older than the code", fix)


def _team(check: Check, name: str, members: list[Agent], roles: dict[int | None, Role]) -> None:
    fix = "Add a Lead for this team in config/seed.toml, or copy a full team in the office"
    check(any(a.kind is AgentKind.LEAD for a in members), f"{name}: has a Lead", fix)
    workers = [a for a in members if a.kind is AgentKind.WORKER]
    builders = [a for a in workers if not roles[a.role_id].can_review]
    fix = "Add a worker (an engineer or a documenter) to this team"
    check(bool(builders), f"{name}: has someone who can take tasks", fix)


def _path_roles(
    check: Check,
    name: str,
    path: list[dict[str, Any]],
    members: list[Agent],
    roles: dict[int | None, Role],
) -> None:
    """A step that asks for a role nobody on the team holds can never be done."""
    held = {roles[a.role_id].name for a in members}
    for step in path:
        if step["kind"] in KINDS and step["role"] not in held:
            fix = f"Add an agent with the {step['role']} role to this team, or change its path"
            what = (
                f"Team {name}: step '{step['id']}' needs a {step['role']}, "
                "but nobody on the team has that role"
            )
            check(False, what, fix)


def _cover(
    check: Check, project: Project, members: list[Agent], roles: dict[int | None, Role]
) -> None:
    """What a project needs from its teams taken together. A docs team needs neither."""
    workers = [a for a in members if a.kind is AgentKind.WORKER]
    if project.checks:
        can_run = any(RUN_TOOL in roles[a.role_id].allowed_tools for a in workers)
        fix = "Office, Actions, Roles: tick Run for the engineer and QA roles"
        check(can_run, f"{project.name}: someone on its teams may run the checks", fix)
    if project.protected:
        fix = "Add an agent whose role has config_editor = true to one of its teams"
        has = any(roles[a.role_id].config_editor for a in workers)
        check(has, f"{project.name}: a Configurator can change its protected files", fix)


def report(findings: list[Finding]) -> str:
    wrong = [finding for finding in findings if not finding.ok]
    verdict = "Everything checks out." if not wrong else f"{len(wrong)} thing(s) to fix."
    return "\n".join([*(finding.line() for finding in findings), "", verdict])
