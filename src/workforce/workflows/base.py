"""Shared machinery for every workflow: who is acting, and how an agent is consulted."""

import logging
import re
import tempfile
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Generic, Literal

from sqlalchemy import Engine
from sqlmodel import Session

from workforce import engagement, machine, people, workspaces
from workforce.agents.policy import RUN_TOOL
from workforce.agents.prompts import build_system_prompt
from workforce.agents.protocol import ProtocolError, R, read_reply
from workforce.agents.runner import AgentOutcome, AgentRequest, AgentRunner
from workforce.db import session_scope
from workforce.github.auth import TokenProvider
from workforce.github.client import GitHubClient
from workforce.labels import format_label
from workforce.memory import MemoryStore
from workforce.models import Agent, Highlight, Project, Role, Team, Transcript, pk
from workforce.packages.installer import Installer
from workforce.sandbox.client import Checks, Sandbox
from workforce.sandbox.setup import deps_home, outdated
from workforce.style import owner_style
from workforce.training import incidents
from workforce.workspace.git import GitWorkspace

_MAX_DIFF_CHARS = 20_000
# Jobs done on the owner's projects. Only these may raise something for his attention;
# drills, coaching and conversation never do.
_REAL_WORK = ("task:", "qa:", "approval:", "brief:", "directive:", "question:")


log = logging.getLogger(__name__)
_INSTALLING = threading.Lock()  # one install at a time: they are large and slow


@dataclass(frozen=True)
class Deps:
    runner: AgentRunner
    git: GitWorkspace
    github: GitHubClient
    tokens: TokenProvider
    memory: MemoryStore
    max_review_rounds: int = 3
    deps_dir: Path | None = None  # set when a sandbox is available
    check_timeout_seconds: int = 600
    installer: Installer | None = None  # set when packages can be added
    runs_enabled: bool = False  # set when the run queue is working, so runs can be asked for
    sandbox: Sandbox | None = None  # where the system itself runs a project's checks
    chat_model: str | None = None  # a cheaper model for conversation; None: the role's own
    owner_name: str = ""  # what agents call the owner when they speak to him
    ladder: bool = False  # failed tasks climb the ladder before anyone is told
    ci_gate: bool = False  # wait for the repository's own checks before the owner is told
    ci_look_seconds: int = 60
    ci_wait_minutes: int = 30
    retries: int = 1  # plain retries on the ladder, before the one on a larger model
    model_ladder: tuple[str, ...] = ()  # smallest first; a last retry goes one step up
    # (kind of project, name, version) -> what is publicly known about the package
    package_facts: Callable[[str, str, str], str] | None = None


@dataclass(frozen=True)
class Job:
    """One unit of work the dispatcher may start. ``key`` identifies it while it runs."""

    key: str
    agent_id: int | None
    run: Callable[[], None]
    urgent: bool = False
    # Whose key it runs on, if not its agent's own workspace's: the Architect's
    # conversations are paid by the workspace they are held in. Held with that workspace.
    workspace: int | Literal["own"] | None = "own"


@dataclass(frozen=True)
class Actor:
    agent: Agent
    role: Role
    team: Team | None
    project: Project | None
    known_as: str = ""  # worked out while the database was open; see ``labels``

    @property
    def label(self) -> str:
        """As recorded in the audit trail: ``Atlas (Captain)``, or a role for the rest."""
        return self.known_as or format_label(self.agent, self.role)


@dataclass(frozen=True)
class Run(Generic[R]):
    """The result of one agent run. ``reply`` is ``None`` if the run failed or the reply
    did not follow its schema; ``outcome.summary`` then says why."""

    outcome: AgentOutcome
    reply: R | None

    def require(self) -> R:
        if self.reply is None:
            raise RunFailedError(self.outcome.summary)
        return self.reply


class RunFailedError(RuntimeError):
    pass


def load_actor(session: Session, agent_id: int) -> Actor:
    agent = session.get_one(Agent, agent_id)
    role = session.get_one(Role, agent.role_id)
    team = session.get(Team, agent.team_id) if agent.team_id is not None else None
    project = session.get(Project, team.project_id) if team is not None else None
    return Actor(agent, role, team, project, format_label(agent, role))


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


class Staff:
    """Runs agents with their memory loaded and their workspace prepared."""

    def __init__(self, engine: Engine, deps: Deps) -> None:
        self._engine = engine
        self.deps = deps

    def run(
        self,
        actor: Actor,
        request: AgentRequest,
        reply_model: type[R],
        *,
        about: str,
        charge_to: int | Literal["own"] | None = "own",
    ) -> Run[R]:
        """Run the agent, record the exchange, check its reply and file its notes.

        It runs on the key of its own workspace, or of ``charge_to`` if one is named, and
        that workspace pays. A workspace without its key does not run."""
        with session_scope(self._engine) as session:
            payer = (
                workspaces.get(session, charge_to)
                if charge_to != "own"
                else people.owner_of(session, actor.agent)
            )
            paid_by = workspaces.owner_id(payer)
            request = replace(request, env=workspaces.environment(payer))
        outcome = self.deps.runner.run(request)
        reply: R | None = None
        malformed = ""
        if outcome.ok:
            try:
                reply = read_reply(outcome.structured, outcome.summary, reply_model)
            except ProtocolError as exc:
                outcome = replace(outcome, ok=False, summary=f"{exc}\nRaw reply: {outcome.summary}")
                malformed = f"Reply about {about} did not follow the required format: {exc}"
        with session_scope(self._engine) as session:
            if malformed:
                incidents.report(session, pk(actor.agent), incidents.MALFORMED, malformed)
            session.add(
                Transcript(
                    agent_id=pk(actor.agent),
                    agent_label=actor.label,
                    about=about,
                    prompt=request.prompt,
                    reply=outcome.summary,
                    ok=outcome.ok,
                    cost_usd=outcome.cost_usd,
                    turns=outcome.turns,
                    charged_to=paid_by,
                )
            )
        if reply is not None and reply.highlight.strip() and about.startswith(_REAL_WORK):
            with session_scope(self._engine) as session:
                session.add(
                    Highlight(
                        agent_id=pk(actor.agent),
                        team_id=actor.team.id if actor.team else None,
                        about=about,
                        text=reply.highlight.strip()[:600],
                    )
                )
        if reply is not None:
            self.deps.memory.remember_for_agent(actor.agent.name, reply.notes, source=about)
            if actor.team is not None:
                self.deps.memory.remember_for_team(actor.team.name, reply.team_notes, source=about)
        return Run(outcome, reply)

    def ensure_deps(self, project: Project) -> None:
        """Install a project's dependencies for the sandbox if they are not there, or were
        installed from other files than the code has now.

        Done by the installer service before anyone works on a project, so nobody has to
        remember a setup command, and a check never fails for want of a dependency that
        arrived with an update.
        """
        deps = self.deps
        if deps.installer is None or deps.deps_dir is None:
            return
        if not project.setup_command or not project.deps:
            return
        home = deps_home(deps.deps_dir, project.name)
        clone = deps.git.clone_path(project.repo_owner, project.repo_name)
        with _INSTALLING:
            present = all((home / name).exists() for name in project.deps)
            if present and not outdated(clone, f"origin/{project.default_branch}", home):
                return
            why = "its dependency files changed" if present else "none are installed"
            log.info("Installing dependencies for %s: %s", project.name, why)
            deps.installer.refresh(project.name)

    def checks_for(self, actor: Actor) -> Checks:
        """The project's checks, if this agent's role may run them and a sandbox exists."""
        project, deps_dir = actor.project, self.deps.deps_dir
        if project is None or deps_dir is None or RUN_TOOL not in actor.role.allowed_tools:
            return Checks()
        home = deps_home(deps_dir, project.name)
        return Checks(
            commands=dict(project.checks),
            links={name: str(home / name) for name in project.deps},
            timeout_seconds=self.deps.check_timeout_seconds,
            agent_id=actor.agent.id,
            team_id=actor.team.id if actor.team else None,
            project_id=project.id,
        )

    def project_checks(self, project: Project, *, team_id: int, agent_id: int | None) -> Checks:
        """A project's checks for the system itself to run, whatever any role may do."""
        deps_dir = self.deps.deps_dir
        if not project.checks or deps_dir is None:
            return Checks()
        home = deps_home(deps_dir, project.name)
        return Checks(
            commands=dict(project.checks),
            links={name: str(home / name) for name in project.deps},
            timeout_seconds=self.deps.check_timeout_seconds,
            agent_id=agent_id,
            team_id=team_id,
            project_id=project.id,
        )

    @contextmanager
    def checkout_of(self, project: Project, branch: str, name: str) -> Iterator[Path]:
        """A throwaway copy of a branch as it stands on GitHub."""
        git = self.deps.git
        clone = git.sync_clone(
            project.repo_owner, project.repo_name, token=self.deps.tokens.token()
        )
        worktree = git.add_detached_worktree(clone, name=name, ref=f"origin/{branch}")
        try:
            yield worktree
        finally:
            git.remove_worktree(clone, worktree)

    def files_changed(self, project: Project, branch: str) -> list[str]:
        git = self.deps.git
        clone = git.clone_path(project.repo_owner, project.repo_name)
        return git.files_changed(
            clone, base=f"origin/{project.default_branch}", head=f"origin/{branch}"
        )

    @staticmethod
    def protected_from(actor: Actor) -> tuple[str, ...]:
        """The project files this agent may not change: its protected files unless the
        agent's role may edit them, and always the ones only the owner changes."""
        if actor.project is None:
            return ()
        only_owner = tuple(actor.project.owner_only)
        if actor.role.config_editor:
            return only_owner
        return (*actor.project.protected, *only_owner)

    def system_prompt(self, actor: Actor) -> str:
        memory = self.deps.memory
        with session_scope(self._engine) as session:
            lessons = incidents.lessons_for(session, pk(actor.role))
            rules = engagement.guidance_for(session, actor.agent)
            style = owner_style(session)
            part, within = machine.share(session), machine.walls(session)
        # Only an agent who can run things needs to know what the machine can take.
        runs_things = RUN_TOOL in actor.role.allowed_tools
        return build_system_prompt(
            actor.agent,
            actor.role,
            agent_notes=memory.agent_notes(actor.agent.name),
            team_notes=memory.team_notes(actor.team.name) if actor.team else "",
            lessons=lessons,
            checks=self.checks_for(actor),
            owner_style=style,
            # Told apart in the prompt: a Configurator can change the first, nobody the second.
            protected=tuple(
                pattern
                for pattern in self.protected_from(actor)
                if actor.project is None or pattern not in actor.project.owner_only
            ),
            all_protected=tuple(actor.project.protected) if actor.project else (),
            owner_only=tuple(actor.project.owner_only) if actor.project else (),
            engagement=rules,
            machine_limits=machine.limits_for_agents(machine.profile(), part, within)
            if runs_things
            else "",
        )

    def consult(
        self,
        actor: Actor,
        prompt: str,
        reply_model: type[R],
        *,
        about: str,
        ref: str | None = None,
        web_search: bool = False,
        model: str | None = None,
        budget_usd: float | None = None,
        charge_to: int | Literal["own"] | None = "own",
    ) -> Run[R]:
        """Ask an agent something. It may read its project at ``ref`` but never write."""
        with self._reading_room(actor, ref) as directory:
            return self.run(
                actor,
                AgentRequest(
                    agent=actor.agent.name,
                    system_prompt=self.system_prompt(actor),
                    prompt=prompt,
                    worktree=directory,
                    allowed_tools=actor.role.allowed_tools,
                    write_scope=[],
                    model=model or actor.agent.model_under(actor.role),
                    max_turns=actor.role.max_turns,
                    budget_usd=actor.role.task_budget_usd if budget_usd is None else budget_usd,
                    reply_model=reply_model,
                    checks=self.checks_for(actor),
                    owner_only=tuple(actor.project.owner_only) if actor.project else (),
                    web_search=web_search,
                    web=actor.role.internet,
                    web_domains=tuple(actor.role.web_domains),
                ),
                reply_model,
                about=about,
                charge_to=charge_to,
            )

    def diff(self, project: Project, branch: str) -> str:
        git = self.deps.git
        clone = git.sync_clone(
            project.repo_owner, project.repo_name, token=self.deps.tokens.token()
        )
        text = git.diff(clone, base=f"origin/{project.default_branch}", head=f"origin/{branch}")
        if len(text) > _MAX_DIFF_CHARS:
            text = text[:_MAX_DIFF_CHARS] + "\n[diff truncated; read the files for the rest]"
        return text

    @contextmanager
    def _reading_room(self, actor: Actor, ref: str | None) -> Iterator[Path]:
        project = actor.project
        if not actor.role.allowed_tools or project is None:
            with tempfile.TemporaryDirectory() as empty:
                yield Path(empty)
            return
        git = self.deps.git
        clone = git.sync_clone(
            project.repo_owner, project.repo_name, token=self.deps.tokens.token()
        )
        worktree = git.add_detached_worktree(
            clone,
            name=f"{slug(actor.agent.name)}/read-{uuid.uuid4().hex[:8]}",
            ref=ref or f"origin/{project.default_branch}",
        )
        try:
            yield worktree
        finally:
            git.remove_worktree(clone, worktree)
