"""Takes one claimed task from the board through to an open pull request."""

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine

from workforce.agents.policy import out_of_scope
from workforce.agents.prompts import QUESTION_PREFIX, build_system_prompt, build_task_prompt
from workforce.agents.runner import AgentOutcome, AgentRequest, AgentRunner
from workforce.board.service import Board
from workforce.db import session_scope
from workforce.github.auth import TokenProvider
from workforce.github.client import GitHubClient
from workforce.models import Agent, Project, Role, Task, TaskStatus
from workforce.workspace.git import GitWorkspace

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class WorkerDeps:
    runner: AgentRunner
    git: GitWorkspace
    github: GitHubClient
    tokens: TokenProvider


@dataclass(frozen=True)
class _Assignment:
    task: Task
    agent: Agent
    role: Role
    project: Project


@dataclass(frozen=True)
class _Result:
    status: TaskStatus
    detail: str
    cost_usd: float = 0.0
    branch: str | None = None
    pr_url: str | None = None


class TaskWorker:
    def __init__(self, engine: Engine, deps: WorkerDeps) -> None:
        self._engine = engine
        self._deps = deps

    def run(self, task_id: int) -> None:
        """Never raises: any failure blocks the task with the reason recorded."""
        assignment = self._load(task_id)
        try:
            result = self._execute(assignment)
        except Exception as exc:
            log.exception("Task %s failed", task_id)
            result = _Result(TaskStatus.BLOCKED, f"{type(exc).__name__}: {exc}")
        self._record(assignment, result)

    def _load(self, task_id: int) -> _Assignment:
        # A short session: nothing may hold the database while the agent runs.
        with session_scope(self._engine) as session:
            task = Board(session).get_task(task_id)
            agent = session.get_one(Agent, task.assignee_id)
            role = session.get_one(Role, agent.role_id)
            project = session.get_one(Project, task.project_id)
            return _Assignment(task, agent, role, project)

    def _execute(self, assignment: _Assignment) -> _Result:
        task, agent, role, project = (
            assignment.task, assignment.agent, assignment.role, assignment.project,
        )  # fmt: skip
        git, token = self._deps.git, self._deps.tokens.token()
        agent_slug = _slug(agent.name)
        branch = f"wf/{agent_slug}/task-{task.id}-{_slug(task.title)[:40]}"

        clone = git.sync_clone(project.repo_owner, project.repo_name, token=token)
        worktree = git.add_worktree(
            clone,
            name=f"{agent_slug}/task-{task.id}",
            branch=branch,
            base_branch=project.default_branch,
        )
        try:
            outcome = self._deps.runner.run(
                AgentRequest(
                    system_prompt=build_system_prompt(agent, role),
                    prompt=build_task_prompt(task),
                    worktree=worktree,
                    allowed_tools=role.allowed_tools,
                    write_scope=role.write_scope,
                    model=role.model,
                    max_turns=role.max_turns,
                    budget_usd=role.task_budget_usd,
                )
            )
            return self._deliver(assignment, outcome, worktree, branch)
        finally:
            git.remove_worktree(clone, worktree)

    def _deliver(
        self, assignment: _Assignment, outcome: AgentOutcome, worktree: Path, branch: str
    ) -> _Result:
        task, agent, role, project = (
            assignment.task, assignment.agent, assignment.role, assignment.project,
        )  # fmt: skip
        git, cost = self._deps.git, outcome.cost_usd

        def blocked(reason: str) -> _Result:
            git.discard_changes(worktree)
            return _Result(TaskStatus.BLOCKED, reason, cost)

        if not outcome.ok:
            return blocked(f"Agent stopped with an error: {outcome.summary}")
        if outcome.summary.lstrip().startswith(QUESTION_PREFIX):
            return blocked(outcome.summary.strip())
        changed = git.changed_files(worktree)
        if not changed:
            return blocked(f"Agent made no changes. It said: {outcome.summary}")
        violations = out_of_scope(changed, role.write_scope)
        if violations:
            return blocked(f"Changes outside write scope were discarded: {', '.join(violations)}")

        git.commit_all(
            worktree,
            message=f"{task.title}\n\nTask #{task.id}, by {agent.name} ({role.name}).",
            author=agent.name,
            email=f"{_slug(agent.name)}@workforce.invalid",
        )
        git.push(worktree, branch, token=self._deps.tokens.token())
        pr_url = self._deps.github.open_pull_request(
            owner=project.repo_owner,
            repo=project.repo_name,
            head=branch,
            base=project.default_branch,
            title=task.title,
            body=f"Task #{task.id}, by {agent.name} ({role.name}).\n\n{outcome.summary}",
        )
        return _Result(TaskStatus.IN_REVIEW, pr_url, cost, branch=branch, pr_url=pr_url)

    def _record(self, assignment: _Assignment, result: _Result) -> None:
        task_id = assignment.task.id
        assert task_id is not None
        with session_scope(self._engine) as session:
            board = Board(session)
            task = board.get_task(task_id)
            task.cost_usd += result.cost_usd
            task.branch = result.branch or task.branch
            task.pr_url = result.pr_url or task.pr_url
            board.log(task, assignment.agent.name, "run", f"cost_usd={result.cost_usd:.4f}")
            board.transition(
                task_id, result.status, actor=assignment.agent.name, detail=result.detail
            )


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"
