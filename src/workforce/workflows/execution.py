"""A worker takes one ready task through to an open pull request, then hands it to QA."""

import logging
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce import flow, ladder
from workforce.agents.policy import out_of_scope
from workforce.agents.prompts import run_refused_too_often, stuck_on_task, task_prompt
from workforce.agents.protocol import WorkReport
from workforce.agents.runner import AgentRequest
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.models import Agent, Project, RunJob, RunStatus, Task, TaskStatus, pk
from workforce.packages import registry
from workforce.packages import service as packages
from workforce.packages.installer import PackageSpec
from workforce.runs import service as runs
from workforce.sandbox.client import Checks
from workforce.training import incidents
from workforce.workflows.base import Actor, Job, Run, Staff, load_actor, slug
from workforce.workflows.review import files_of, hand_over, move_on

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
class _RunAsk:
    name: str
    args: str
    minutes: int
    cores: int
    memory_gb: float
    reason: str
    checks: Checks


@dataclass(frozen=True)
class _Result:
    status: TaskStatus
    detail: str
    cost_usd: float = 0.0
    summary: str = ""
    question: str | None = None
    package: _PackageAsk | None = None
    run: _RunAsk | None = None
    branch: str | None = None
    pr_url: str | None = None
    failed: bool = False  # went wrong, as opposed to waiting for something; see ``ladder``
    outside: tuple[str, ...] = ()  # files it needed and may not change


LADDER = "The ladder"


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
            result = _Result(TaskStatus.BLOCKED, f"{type(exc).__name__}: {exc}", failed=True)
        self._record(assignment, result)

    def _claim(self, task_id: int) -> _Assignment | None:
        # A short session: nothing may hold the database while the agent runs.
        with session_scope(self._engine) as session:
            board = Board(session)
            task = board.get_task(task_id)
            if task.status is not TaskStatus.READY or task.assignee_id is None:
                return None
            actor = load_actor(session, task.assignee_id)
            flow.fix_path(session, task)  # a path changed from now on is for new work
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
        self._staff.ensure_deps(project)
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
                    agent=actor.agent.name,
                    system_prompt=self._staff.system_prompt(actor),
                    prompt=assignment.prompt,
                    worktree=worktree,
                    allowed_tools=actor.role.allowed_tools,
                    write_scope=actor.role.write_scope,
                    model=ladder.model_for(
                        task, actor.agent.model_under(actor.role), deps.model_ladder, deps.retries
                    ),
                    max_turns=actor.role.max_turns,
                    budget_usd=actor.role.task_budget_usd,
                    reply_model=WorkReport,
                    checks=self._staff.checks_for(actor),
                    protected=self._staff.protected_from(actor),
                    owner_only=tuple(actor.project.owner_only) if actor.project else (),
                    add_package=assignment.package,
                    web=actor.role.internet,
                    web_domains=tuple(actor.role.web_domains),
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

        def blocked(reason: str, outside: Sequence[str] = ()) -> _Result:
            """It went wrong. What happens next is the ladder's to decide."""
            deps.git.discard_changes(worktree)
            return _Result(TaskStatus.BLOCKED, reason, cost, failed=True, outside=tuple(outside))

        if report is None:
            return blocked(f"Agent stopped with an error: {run.outcome.summary}")
        if report.status == "question":
            deps.git.discard_changes(worktree)
            waiting = f"Waiting for an answer: {report.question}"
            return _Result(TaskStatus.BLOCKED, waiting, cost, question=report.question)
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
        if report.status == "run":
            checks = self._staff.checks_for(actor)
            if not checks or not deps.runs_enabled:
                return blocked("It asked for a run, but this agent has nothing it may run.")
            changed = deps.git.changed_files(worktree)
            problem, outside = self._scope_problem(actor, task, changed)
            if problem:
                return blocked(problem, outside)
            # What it wrote is saved on its branch: the run uses it, and so does the agent
            # when the task resumes.
            if changed:
                deps.git.commit_all(
                    worktree,
                    message=f"Work in progress on: {task.title}\n\n{signature}",
                    author=actor.label,
                    email=f"{slug(actor.agent.name)}@workforce.invalid",
                )
            deps.git.push(worktree, branch, token=deps.tokens.token())
            wanted_run = _RunAsk(
                report.run_name.strip(), report.run_args.strip(), report.run_minutes,
                report.run_cores, report.run_memory_gb, report.run_reason, checks,
            )  # fmt: skip
            waiting = f"Waiting for the run it asked for: {wanted_run.name} {wanted_run.args}"
            return _Result(TaskStatus.BLOCKED, waiting.strip(), cost, run=wanted_run, branch=branch)
        description = f"{signature}\n\n{report.summary}"
        changed = deps.git.changed_files(worktree)
        # Work it saved before asking for a run is already on the branch, so the worktree
        # itself is clean when the task resumes. That is finished work, not an empty hand.
        done_before = deps.git.files_changed(
            worktree, base=f"origin/{project.default_branch}", head="HEAD"
        )
        if not changed and task.pr_url:
            # A rework where the files were already right and only the report needed
            # correcting: keep the branch as it is and put the new report on the PR.
            if not flow.is_part(task):  # a step never rewrites its work's description
                deps.github.update_pull_request_body(task.pr_url, description)
            return _Result(
                TaskStatus.IN_QA,
                "Nothing needed changing"
                if flow.is_part(task)
                else "Report corrected; no file changes were needed",
                cost,
                summary=report.summary,
                branch=branch,
                pr_url=task.pr_url,
            )
        if not changed and not done_before:
            # Often the sign of a task given to someone who may not change its files.
            cannot = out_of_scope(
                task.files, actor.role.write_scope, self._staff.protected_from(actor)
            )
            return blocked(f"Agent made no changes. It said: {report.summary}", cannot)
        problem, outside = self._scope_problem(actor, task, changed)
        if problem:
            return blocked(problem, outside)

        if changed:
            deps.git.commit_all(
                worktree,
                message=f"{task.title}\n\n{signature}",
                author=actor.label,
                email=f"{slug(actor.agent.name)}@workforce.invalid",
            )
        deps.git.push(worktree, branch, token=deps.tokens.token())
        if flow.is_part(task) and task.pr_url:  # a step adds to its work's pull request
            return _Result(
                TaskStatus.IN_QA, task.pr_url, cost, summary=report.summary, branch=branch,
                pr_url=task.pr_url,
            )  # fmt: skip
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

    def _scope_problem(
        self, actor: Actor, task: Task, changed: list[str]
    ) -> tuple[str | None, list[str]]:
        """Why these changes may not be kept, reported as an incident, and which files."""
        protected = self._staff.protected_from(actor)
        violations = out_of_scope(changed, actor.role.write_scope, protected)
        if not violations:
            return None, []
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
        return reason, violations

    def _record(self, assignment: _Assignment, result: _Result) -> None:
        task_id, agent, label = assignment.task.id, assignment.actor.agent, assignment.actor.label
        assert task_id is not None
        # A step's part finishing moves its work on: under the lock, through the commit,
        # like every other record of a step being over.
        lock = flow.JOIN if flow.is_part(assignment.task) else nullcontext()
        with lock, session_scope(self._engine) as session:
            board = Board(session)
            task = board.get_task(task_id)
            task.cost_usd += result.cost_usd
            task.summary = result.summary or task.summary
            task.branch = result.branch or task.branch
            task.pr_url = result.pr_url or task.pr_url
            board.log(task, label, "run", f"cost_usd={result.cost_usd:.4f}")
            if result.failed and self._climb(session, board, assignment, task, result):
                return
            if not result.failed:
                task.last_failure = ""  # it got somewhere: the next run starts clean
            if result.status is TaskStatus.IN_QA:
                self._finished(session, task, label, result.detail)
                return
            board.transition(task_id, result.status, actor=label, detail=result.detail)
            if result.question is not None:
                ChainOfCommand(session).ask(agent, result.question, task_id=task_id)
            if result.package is not None:
                wanted = result.package.package
                filed = packages.open_request(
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
                packages.approve_if_clean(session, filed)
            if result.run is not None:
                self._ask_for_run(session, agent, task, result.run)

    def _climb(
        self, session: Session, board: Board, assignment: _Assignment, task: Task, result: _Result
    ) -> bool:
        """Take a failed task one rung up the ladder. False: nothing left but to tell someone."""
        actor, deps = assignment.actor, self._staff.deps
        if not deps.ladder:
            return False
        step = ladder.next_step(
            session,
            task,
            outside=list(result.outside),
            model=actor.agent.model_under(actor.role),
            ladder=deps.model_ladder,
            retries=deps.retries,
        )
        if step.ask_up:
            return self._ask_up(session, board, assignment, task, result)
        if not step.retry:
            return False
        task.last_failure = result.detail
        if step.assignee is None:
            task.attempts += 1
        else:
            task.rerouted = True
        task.branch = None if step.assignee else task.branch  # a new person starts afresh
        session.add(task)
        board.transition(
            pk(task), TaskStatus.READY, actor=LADDER, detail=f"{step.note}: {result.detail}"
        )
        if step.assignee is not None:
            board.assign(pk(task), pk(step.assignee), actor=LADDER)
        return True

    def _finished(self, session: Session, task: Task, label: str, detail: str) -> None:
        """Finished work goes on along its team's flow. A step of the flow is done, and
        the work it belongs to carries on."""
        if not flow.is_part(task):
            move_on(self._staff, session, task, actor=label, detail=detail)
            return
        Board(session).transition(pk(task), TaskStatus.DONE, actor=label, detail=detail)
        work = Board(session).get_task(task.step_of) if task.step_of else None
        files = files_of(self._staff, session, work) if work else None
        moved = flow.part_finished(session, task, done=True, files=files)
        if moved is not None and moved[1] is TaskStatus.AWAITING_SIGNOFF:
            hand_over(self._staff, session, moved[0])

    @staticmethod
    def _ask_up(
        session: Session, board: Board, assignment: _Assignment, task: Task, result: _Result
    ) -> bool:
        """Every retry code can give has failed: ask the Lead, word for word up the chain.

        The answer is relayed back down and the task has one more try (see ``ladder``)."""
        task.last_failure = result.detail
        task.asked_up = True
        session.add(task)
        question = stuck_on_task(task.attempts, result.detail)
        board.transition(
            pk(task),
            TaskStatus.BLOCKED,
            actor=LADDER,
            detail=f"{ladder.ASK_UP.note}: {result.detail}",
        )
        ChainOfCommand(session).ask(assignment.actor.agent, question, task_id=task.id)
        return True

    @staticmethod
    def _ask_for_run(session: Session, agent: Agent, task: Task, ask: _RunAsk) -> None:
        asked = f"RUN REQUEST: {ask.name} {ask.args}".strip() + f"\nWhy: {ask.reason}"
        if runs.refusals(session, pk(task)) >= runs.MAX_REFUSALS:
            # Code has said no three times: now it is a decision for the Lead and above.
            last = session.exec(
                select(RunJob)
                .where(RunJob.task_id == task.id, RunJob.status == RunStatus.REFUSED)
                .order_by(col(RunJob.id).desc())
            ).first()
            why = last.detail if last else "it does not fit this machine"
            ChainOfCommand(session).ask(agent, run_refused_too_often(asked, why), task_id=task.id)
            return
        runs.request_experiment(
            session,
            agent,
            task,
            branch=task.branch or "",
            name=ask.name,
            args=ask.args,
            minutes=ask.minutes,
            cores=ask.cores,
            memory_gb=ask.memory_gb,
            reason=ask.reason,
            checks=ask.checks,
        )
