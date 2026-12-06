"""A worker takes one ready task through to an open pull request, then hands it to QA."""

import logging
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session

from workforce.agents.policy import out_of_scope
from workforce.agents.prompts import task_prompt
from workforce.agents.protocol import WorkReport
from workforce.agents.runner import AgentRequest
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.models import Project, Task, TaskStatus, pk
from workforce.packages import registry
from workforce.packages import service as packages
from workforce.packages.installer import PackageSpec
from workforce.training import incidents
from workforce.workflows.base import Actor, Job, Run, Staff, load_actor, slug

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Assignment:
    task: Task
    actor: Actor
    project: Project
    prompt: str
    package: PackageSpec | None = None  # set when the task is to add an approved package


@dataclass(frozen=True)
class _PackageAsk:
    package: PackageSpec
    reason: str
    facts: str


@dataclass(frozen=True)
class _Result:
    status: TaskStatus
    detail: str
    cost_usd: float = 0.0
    summary: str = ""
    question: str | None = None
    package: _PackageAsk | None = None
    branch: str | None = None
    pr_url: str | None = None


class Execution:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff

    def pending(self, session: Session) -> list[Job]:
        return [
            Job(f"task:{task.id}", task.assignee_id, partial(self.run, task.id), task.urgent)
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
            board.transition(task_id, TaskStatus.IN_PROGRESS, actor=actor.label)
            prompt = task_prompt(
                task,
                ChainOfCommand(session).clarifications(task_id=task_id),
                board.feedback(task_id),
            )
            project = session.get_one(Project, task.project_id)
            approved = packages.for_install_task(session, task_id)
            package = (
                PackageSpec(approved.name, approved.version, approved.dev, approved.ecosystem)
                if approved
                else None
            )
            return _Assignment(task, actor, project, prompt, package)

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
            run = self._staff.run(
                actor,
                AgentRequest(
                    system_prompt=self._staff.system_prompt(actor),
                    prompt=assignment.prompt,
                    worktree=worktree,
                    allowed_tools=actor.role.allowed_tools,
                    write_scope=actor.role.write_scope,
                    model=actor.role.model,
                    max_turns=actor.role.max_turns,
                    budget_usd=actor.role.task_budget_usd,
                    reply_model=WorkReport,
                    checks=self._staff.checks_for(actor),
                    protected=self._staff.protected_from(actor),
                    add_package=assignment.package,
                ),
                WorkReport,
                about=f"task:{task.id}",
            )
            return self._deliver(assignment, run, worktree, branch)
        finally:
            deps.git.remove_worktree(clone, worktree)

    def _deliver(
        self, assignment: _Assignment, run: Run[WorkReport], worktree: Path, branch: str
    ) -> _Result:
        task, actor, project = assignment.task, assignment.actor, assignment.project
        deps, cost, report = self._staff.deps, run.outcome.cost_usd, run.reply

        def blocked(reason: str, question: str | None = None) -> _Result:
            deps.git.discard_changes(worktree)
            return _Result(TaskStatus.BLOCKED, reason, cost, question=question)

        if report is None:
            return blocked(f"Agent stopped with an error: {run.outcome.summary}")
        if report.status == "question":
            return blocked(f"Waiting for an answer: {report.question}", report.question)
        if report.status == "package":
            name, version = report.package_name, report.package_version
            # Which registry the name belongs to is read from the project, never guessed.
            kind = registry.ecosystem_of(worktree) or registry.NPM
            problem = registry.valid(name, version, kind.key)
            if problem:
                return blocked(f"It asked for a package that cannot be considered: {problem}")
            wanted = PackageSpec(name, version, report.package_dev, kind.key)
            if deps.installer is None:
                return blocked(
                    f"It asked for the package {wanted}, but packages cannot be added here: "
                    "no installer service is running."
                )
            facts = (
                deps.package_facts(kind.key, wanted.name, wanted.version)
                if deps.package_facts
                else ""
            )
            ask = _PackageAsk(wanted, report.package_reason, facts or "- Nothing was checked.")
            deps.git.discard_changes(worktree)
            waiting = f"Waiting for a decision on package {wanted}"
            return _Result(TaskStatus.BLOCKED, waiting, cost, package=ask)
        signature = f"Task #{task.id}, by {actor.label}."
        description = f"{signature}\n\n{report.summary}"
        changed = deps.git.changed_files(worktree)
        if not changed and task.pr_url:
            # A rework where the files were already right and only the report needed
            # correcting: keep the branch as it is and put the new report on the PR.
            deps.github.update_pull_request_body(task.pr_url, description)
            return _Result(
                TaskStatus.IN_QA,
                "Report corrected; no file changes were needed",
                cost,
                summary=report.summary,
                branch=branch,
                pr_url=task.pr_url,
            )
        if not changed:
            return blocked(f"Agent made no changes. It said: {report.summary}")
        protected = self._staff.protected_from(actor)
        violations = out_of_scope(changed, actor.role.write_scope, protected)
        if violations:
            outside = out_of_scope(violations, actor.role.write_scope)
            guarded = [path for path in violations if path not in outside]
            reason = " ".join(
                f"{what} were discarded: {', '.join(paths)}."
                for what, paths in (
                    ("Changes outside write scope", outside),
                    ("Changes to protected files", guarded),
                )
                if paths
            ).rstrip(".")
            with session_scope(self._engine) as session:
                incidents.report(session, pk(actor.agent), incidents.SCOPE, reason, task_id=task.id)
            return blocked(reason)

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
            body=description,
        )
        return _Result(
            TaskStatus.IN_QA, pr_url, cost, summary=report.summary, branch=branch, pr_url=pr_url
        )

    def _record(self, assignment: _Assignment, result: _Result) -> None:
        task_id, agent, label = assignment.task.id, assignment.actor.agent, assignment.actor.label
        assert task_id is not None
        with session_scope(self._engine) as session:
            board = Board(session)
            task = board.get_task(task_id)
            task.cost_usd += result.cost_usd
            task.summary = result.summary or task.summary
            task.branch = result.branch or task.branch
            task.pr_url = result.pr_url or task.pr_url
            board.log(task, label, "run", f"cost_usd={result.cost_usd:.4f}")
            board.transition(task_id, result.status, actor=label, detail=result.detail)
            if result.question is not None:
                ChainOfCommand(session).ask(agent, result.question, task_id=task_id)
            if result.package is not None:
                wanted = result.package.package
                packages.open_request(
                    session,
                    agent,
                    task,
                    name=wanted.name,
                    version=wanted.version,
                    dev=wanted.dev,
                    ecosystem=wanted.ecosystem,
                    reason=result.package.reason,
                    facts=result.package.facts,
                )
