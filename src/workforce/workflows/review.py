"""Finished work is checked by QA, then approved by the Lead, before the owner sees it."""

import logging
from dataclasses import dataclass
from functools import partial

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce import flow
from workforce.agents.policy import out_of_scope
from workforce.agents.prompts import lead_review_prompt, qa_prompt
from workforce.agents.protocol import Verdict
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.github.client import ChecksState, GitHubError
from workforce.labels import agent_label
from workforce.models import Agent, Project, Role, Task, TaskStatus, pk, utcnow
from workforce.sandbox.client import SandboxError
from workforce.training import incidents
from workforce.workflows.base import Job, Staff, load_actor

log = logging.getLogger(__name__)
S = TaskStatus


CHECKS = "The checks"  # who a decision made by code, not by an agent, is recorded as from


@dataclass(frozen=True)
class _Gate:
    passed: bool
    report: str


class Review:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff

    def pending(self, session: Session) -> list[Job]:
        board, chain = Board(session), ChainOfCommand(session)
        jobs: list[Job] = []
        for task in board.with_status(S.IN_LEAD_REVIEW):
            lead = chain.lead_of(task.team_id)
            run = partial(self.run, pk(task))
            jobs.append(Job(f"lead-review:{task.id}", lead.id if lead else None, run, task.urgent))
        for task in board.with_status(S.IN_QA):
            reviewer = _reviewer_for(session, task)
            run = partial(self.run, pk(task))
            jobs.append(Job(f"qa:{task.id}", reviewer.id if reviewer else None, run, task.urgent))
        return jobs

    def run(self, task_id: int) -> None:
        """Never raises: a failed review blocks the task with the reason recorded."""
        try:
            self._review(task_id)
        except Exception as exc:
            log.exception("Review of task %s failed", task_id)
            with session_scope(self._engine) as session:
                Board(session).transition(
                    task_id, S.BLOCKED, actor="reviewer", detail=f"{type(exc).__name__}: {exc}"
                )

    def _review(self, task_id: int) -> None:
        with session_scope(self._engine) as session:
            board = Board(session)
            task = board.get_task(task_id)
            if task.status not in (S.IN_QA, S.IN_LEAD_REVIEW):
                return
            is_qa = task.status is S.IN_QA
            next_status = S.IN_LEAD_REVIEW if is_qa else S.AWAITING_SIGNOFF
            reviewer = (
                _reviewer_for(session, task)
                if is_qa
                else ChainOfCommand(session).lead_of(task.team_id)
            )
            if reviewer is None or reviewer.id is None:
                skipped = "No reviewer on the team; QA skipped" if is_qa else "Team has no Lead"
                where = flow.advance(session, task, next_status, actor="dispatcher", detail=skipped)
                if where is S.AWAITING_SIGNOFF:
                    hand_over(self._staff, session, task)
                return
            actor = load_actor(session, reviewer.id)
            project = session.get_one(Project, task.project_id)
            qa_report = next(
                (e.detail for e in reversed(board.events(task_id)) if e.kind == "qa"), ""
            )

        assert task.branch is not None
        # Code first: work that fails the project's own checks never costs a review.
        branch = task.branch
        gate = self._run_checks(task, project) if is_qa else None
        if gate is not None and not gate.passed:
            with session_scope(self._engine) as session:
                task = Board(session).get_task(task_id)
                sent_back = Verdict(notes=[], team_notes=[], decision="changes", report=gate.report)
                self._apply(session, task, CHECKS, sent_back, "qa", next_status)
            return
        prompt = (
            qa_prompt(task, self._staff.diff(project, branch), gate.report if gate else "")
            if is_qa
            else lead_review_prompt(task, qa_report)
        )
        about = f"{'qa' if is_qa else 'approval'}:{task_id}"
        run = self._staff.consult(actor, prompt, Verdict, about=about, ref=f"origin/{task.branch}")
        verdict = run.require()

        with session_scope(self._engine) as session:
            task = Board(session).get_task(task_id)
            task.cost_usd += run.outcome.cost_usd
            kind = "qa" if is_qa else "approval"
            self._apply(session, task, actor.label, verdict, kind, next_status)
            routine = is_qa and verdict.approved and gate is not None
            # Only straight from QA: a flow step in between is not skipped over.
            if routine and task.status is S.IN_LEAD_REVIEW and self._routine(project, task):
                # QA approved, every check passed and nothing protected was touched: the
                # Lead's approval would add nothing, so it is not asked for.
                board = Board(session)
                board.log(
                    task,
                    CHECKS,
                    "approval",
                    "Approved without the Lead: QA approved it, every check passed and no "
                    "protected file was changed.",
                )
                where = flow.advance(
                    session, task, S.AWAITING_SIGNOFF, actor=CHECKS, detail="Approved"
                )
                if where is S.AWAITING_SIGNOFF:
                    hand_over(self._staff, session, task)

    def _run_checks(self, task: Task, project: Project) -> "_Gate | None":
        """Run the project's checks on the finished branch. ``None`` if there is nothing
        to run them with; a failing gate carries what the author must be told."""
        sandbox = self._staff.deps.sandbox
        checks = self._staff.project_checks(
            project, team_id=task.team_id, agent_id=task.assignee_id
        )
        if sandbox is None or not checks.plain or task.branch is None:
            return None
        passed: list[str] = []
        with self._staff.checkout_of(project, task.branch, f"checks/task-{task.id}") as checkout:
            for name, command in sorted(checks.plain.items()):
                try:
                    result = sandbox.run(checkout, command, checks)
                except SandboxError as exc:
                    log.warning("Checks for task %s could not be run: %s", task.id, exc)
                    return None  # the reviewer decides, as before there was a gate
                if result.exit_code != 0:
                    return _Gate(
                        False,
                        f"The project's check {name!r} failed (exit code {result.exit_code}), "
                        "so this was not sent for review. Fix it and report again.\n"
                        f"The end of its output:\n{result.output}",
                    )
                passed.append(name)
        return _Gate(True, f"every check passed: {', '.join(passed)}")

    def _routine(self, project: Project, task: Task) -> bool:
        """Whether the change touches nothing that needs a Lead's own eyes."""
        assert task.branch is not None
        changed = self._staff.files_changed(project, task.branch)
        guarded = (*project.protected, *project.owner_only)
        return bool(changed) and not out_of_scope(changed, ["*"], guarded)

    def _apply(
        self,
        session: Session,
        task: Task,
        name: str,
        verdict: Verdict,
        kind: str,
        next_status: TaskStatus,
    ) -> None:
        board = Board(session)
        assert task.id is not None and task.assignee_id is not None
        if verdict.approved:
            board.log(task, name, kind, verdict.report)
            if kind == "qa" and verdict.checks:
                board.log(task, name, "checks", "\n".join(verdict.checks))
            where = flow.advance(session, task, next_status, actor=name, detail="Approved")
            if where is S.AWAITING_SIGNOFF:
                hand_over(self._staff, session, task)
            return
        send_back(session, task, name, verdict.report, self._staff.deps.max_review_rounds)


def hand_over(staff: Staff, session: Session, task: Task) -> None:
    """A task has reached the owner: put the checklist on its pull request, and, where
    the gate is on, wait for the repository's own checks before he is told."""
    _put_checks_on_pull_request(staff, session, task)
    if staff.deps.ci_gate and task.pr_url:
        task.ci, task.ci_since, task.ci_looked_at = ChecksState.WAITING, utcnow(), None
        session.add(task)


def _put_checks_on_pull_request(staff: Staff, session: Session, task: Task) -> None:
    """Best effort: the checklist is also in the inbox, so a GitHub failure is not fatal."""
    checks = Board(session).checks(pk(task))
    if not checks or not task.pr_url or task.assignee_id is None:
        return
    author = agent_label(session, task.assignee_id)
    body = f"Task #{task.id}, by {author}.\n\n{task.summary}\n\n{checklist(checks)}"
    try:
        staff.deps.github.update_pull_request_body(task.pr_url, body)
    except GitHubError:
        log.warning("Could not add the checklist to %s", task.pr_url, exc_info=True)


def send_back(session: Session, task: Task, by: str, report: str, max_rounds: int) -> None:
    """Work that did not pass goes back to its author with the reason. Too many rounds of
    that and it stops, with a question for whoever can break the deadlock."""
    board = Board(session)
    assert task.id is not None and task.assignee_id is not None
    task.review_rounds += 1
    flow.start_over(task)  # its flow's steps are done again next time round
    board.log(task, by, "feedback", report)
    if task.review_rounds < max_rounds:
        board.transition(task.id, S.READY, actor=by, detail="Changes requested")
        return
    reason = f"Sent back {task.review_rounds} times in review"
    board.transition(task.id, S.BLOCKED, actor=by, detail=reason)
    incidents.report(
        session,
        task.assignee_id,
        incidents.REVIEW,
        f"{reason} on task {task.title!r}. Latest feedback: {report}",
        task_id=task.id,
    )
    assignee = session.get_one(Agent, task.assignee_id)
    ChainOfCommand(session).ask(
        assignee,
        f"{reason}. Latest feedback: {report}\nHow should this task proceed?",
        task_id=task.id,
    )


def checklist(checks: list[str]) -> str:
    return "## To check yourself\n" + "\n".join(f"- [ ] {check}" for check in checks)


def _reviewer_for(session: Session, task: Task) -> Agent | None:
    """A team member whose role may review, other than the author of the work."""
    query = (
        select(Agent)
        .join(Role, col(Role.id) == col(Agent.role_id))
        .where(Agent.team_id == task.team_id, col(Role.can_review).is_(True))
        .where(col(Agent.id) != task.assignee_id)
        .order_by(col(Agent.id))
    )
    return session.exec(query).first()
