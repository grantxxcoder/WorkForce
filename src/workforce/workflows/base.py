"""Shared machinery for every workflow: who is acting, and how an agent is consulted."""

import re
import tempfile
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session

from workforce.agents.prompts import build_system_prompt
from workforce.agents.protocol import Notes, split_notes
from workforce.agents.runner import AgentOutcome, AgentRequest, AgentRunner
from workforce.db import session_scope
from workforce.github.auth import TokenProvider
from workforce.github.client import GitHubClient
from workforce.labels import format_label
from workforce.memory import MemoryStore
from workforce.models import Agent, Project, Role, Team, Transcript, pk
from workforce.workspace.git import GitWorkspace

_MAX_DIFF_CHARS = 20_000


@dataclass(frozen=True)
class Deps:
    runner: AgentRunner
    git: GitWorkspace
    github: GitHubClient
    tokens: TokenProvider
    memory: MemoryStore
    max_review_rounds: int = 3


@dataclass(frozen=True)
class Job:
    """One unit of work the dispatcher may start. ``key`` identifies it while it runs."""

    key: str
    agent_id: int | None
    run: Callable[[], None]


@dataclass(frozen=True)
class Actor:
    agent: Agent
    role: Role
    team: Team | None
    project: Project | None

    @property
    def label(self) -> str:
        """Name with role, as recorded in the audit trail: ``Atlas (Captain)``."""
        return format_label(self.agent, self.role)


def load_actor(session: Session, agent_id: int) -> Actor:
    agent = session.get_one(Agent, agent_id)
    role = session.get_one(Role, agent.role_id)
    team = session.get(Team, agent.team_id) if agent.team_id is not None else None
    project = session.get(Project, team.project_id) if team is not None else None
    return Actor(agent, role, team, project)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


class Staff:
    """Runs agents with their memory loaded and their workspace prepared."""

    def __init__(self, engine: Engine, deps: Deps) -> None:
        self._engine = engine
        self.deps = deps

    def run(self, actor: Actor, request: AgentRequest, *, about: str) -> AgentOutcome:
        """Run the agent, record the exchange, file its notes, and return the outcome."""
        outcome = self.deps.runner.run(request)
        with session_scope(self._engine) as session:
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
                )
            )
        summary, notes = split_notes(outcome.summary)
        self.remember(actor, notes)
        return replace(outcome, summary=summary)

    def system_prompt(self, actor: Actor) -> str:
        memory = self.deps.memory
        return build_system_prompt(
            actor.agent,
            actor.role,
            agent_notes=memory.agent_notes(actor.agent.name),
            team_notes=memory.team_notes(actor.team.name) if actor.team else "",
        )

    def remember(self, actor: Actor, notes: Notes) -> None:
        self.deps.memory.remember_for_agent(actor.agent.name, notes.agent)
        if actor.team is not None:
            self.deps.memory.remember_for_team(actor.team.name, notes.team)

    def consult(
        self, actor: Actor, prompt: str, *, about: str, ref: str | None = None
    ) -> AgentOutcome:
        """Ask an agent something. It may read its project at ``ref`` but never write."""
        with self._reading_room(actor, ref) as directory:
            return self.run(
                actor,
                AgentRequest(
                    system_prompt=self.system_prompt(actor),
                    prompt=prompt,
                    worktree=directory,
                    allowed_tools=actor.role.allowed_tools,
                    write_scope=[],
                    model=actor.role.model,
                    max_turns=actor.role.max_turns,
                    budget_usd=actor.role.task_budget_usd,
                ),
                about=about,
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
