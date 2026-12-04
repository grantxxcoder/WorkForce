"""A worker takes one ready task through to an open pull request, then hands it to QA."""

import logging
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session

from workforce.agents.policy import out_of_scope
from workforce.agents.prompts import task_prompt
from workforce.agents.protocol import extract_question
from workforce.agents.runner import AgentOutcome, AgentRequest
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.models import Project, Task, TaskStatus
from workforce.workflows.base import Actor, Job, Staff, load_actor, slug

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Assignment:
    task: Task
    actor: Actor
    project: Project
    prompt: str


@dataclass(frozen=True)
class _Result:
    status: TaskStatus
    detail: str
    cost_usd: float = 0.0
    summary: str = ""
    question: str | None = None
    branch: str | None = None
    pr_url: str | None = None


class Execution:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff

    def pending(self, session: Session) -> list[Job]:
        return [
            Job(f"task:{task.id}", task.assignee_id, partial(self.run, task.id))
            for task in Board(session).with_status(TaskStatus.READY)
            if task.id is not None and task.assignee_id is not None
        ]

    def run(self, task_id: int) -> None:
        """Never raises: any failure blocks the task with the reason recorded."""
        assignment = self._claim(task_id)
        if assignment is None:
            return
        try:
            result = self._execute(assignment)
        except Exception as exc:
            log.exception("Task %s failed", task_id)
            result = _Result(TaskStatus.BLOCKED, f"{type(exc).__name__}: {exc}")
        self._record(assignment, result)

    def _claim(self, task_id: int) -> _Assignment | None:
        # A short session: nothing may hold the database while the agent runs.
        with session_scope(self._engine) as session:
            board = Board(session)
            task = board.get_task(task_id)
            if task.status is not TaskStatus.READY or task.assignee_id is None:
                return None
            actor = load_actor(session, task.assignee_id)
            board.transition(task_id, TaskStatus.IN_PROGRESS, actor=actor.agent.name)
            prompt = task_prompt(
                task,
                ChainOfCommand(session).clarifications(task_id=task_id),
                board.feedback(task_id),
            )
            project = session.get_one(Project, task.project_id)
            return _Assignment(task, actor, project, prompt)

    def _execute(self, assignment: _Assignment) -> _Result:
        task, actor, project = assignment.task, assignment.actor, assignment.project
        deps = self._staff.deps
        agent_slug = slug(actor.agent.name)
        branch = task.branch or f"wf/{agent_slug}/task-{task.id}-{slug(task.title)[:40]}"

        clone = deps.git.sync_clone(
            project.repo_owner, project.repo_name, token=deps.tokens.token()
        )
        resuming = deps.git.remote_branch_exists(clone, branch)
        worktree = deps.git.add_worktree(
            clone,
            name=f"{agent_slug}/task-{task.id}",
            branch=branch,
            start_point=f"origin/{branch if resuming else project.default_branch}",
        )
        try:
            outcome = deps.runner.run(
                AgentRequest(
                    system_prompt=self._staff.system_prompt(actor),
                    prompt=assignment.prompt,
                    worktree=worktree,
                    allowed_tools=actor.role.allowed_tools,
                    write_scope=actor.role.write_scope,
                    model=actor.role.model,
                    max_turns=actor.role.max_turns,
                    budget_usd=actor.role.task_budget_usd,
                )
            )
            outcome = self._staff.finish(actor, outcome)
            return self._deliver(assignment, outcome, worktree, branch)
        finally:
            deps.git.remove_worktree(clone, worktree)

    def _deliver(
        self, assignment: _Assignment, outcome: AgentOutcome, worktree: Path, branch: str
    ) -> _Result:
        task, actor, project = assignment.task, assignment.actor, assignment.project
        deps, cost = self._staff.deps, outcome.cost_usd

        def blocked(reason: str, question: str | None = None) -> _Result:
            deps.git.discard_changes(worktree)
            return _Result(TaskStatus.BLOCKED, reason, cost, question=question)

        if not outcome.ok:
            return blocked(f"Agent stopped with an error: {outcome.summary}")
        question = extract_question(outcome.summary)
        if question is not None:
            return blocked(f"Waiting for an answer: {question}", question)
        changed = deps.git.changed_files(worktree)
        if not changed:
            return blocked(f"Agent made no changes. It said: {outcome.summary}")
        violations = out_of_scope(changed, actor.role.write_scope)
        if violations:
            return blocked(f"Changes outside write scope were discarded: {', '.join(violations)}")

        signature = f"Task #{task.id}, by {actor.agent.name} ({actor.role.name})."
        deps.git.commit_all(
            worktree,
            message=f"{task.title}\n\n{signature}",
            author=actor.agent.name,
            email=f"{slug(actor.agent.name)}@workforce.invalid",
        )
        deps.git.push(worktree, branch, token=deps.tokens.token())
        pr_url = deps.github.open_pull_request(
            owner=project.repo_owner,
            repo=project.repo_name,
            head=branch,
            base=project.default_branch,
            title=task.title,
            body=f"{signature}\n\n{outcome.summary}",
        )
        return _Result(
            TaskStatus.IN_QA, pr_url, cost, summary=outcome.summary, branch=branch, pr_url=pr_url
        )

    def _record(self, assignment: _Assignment, result: _Result) -> None:
        task_id, agent = assignment.task.id, assignment.actor.agent
        assert task_id is not None
        with session_scope(self._engine) as session:
            board = Board(session)
            task = board.get_task(task_id)
            task.cost_usd += result.cost_usd
            task.summary = result.summary or task.summary
            task.branch = result.branch or task.branch
            task.pr_url = result.pr_url or task.pr_url
            board.log(task, agent.name, "run", f"cost_usd={result.cost_usd:.4f}")
            board.transition(task_id, result.status, actor=agent.name, detail=result.detail)
            if result.question is not None:
                ChainOfCommand(session).ask(agent, result.question, task_id=task_id)
