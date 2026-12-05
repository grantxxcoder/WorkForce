"""Finished work is checked by QA, then approved by the Lead, before the owner sees it."""

import logging
from functools import partial

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce.agents.prompts import lead_review_prompt, qa_prompt
from workforce.agents.protocol import Verdict
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.github.client import GitHubError
from workforce.labels import agent_label
from workforce.models import Agent, Project, Role, Task, TaskStatus, pk
from workforce.training import incidents
from workforce.workflows.base import Actor, Job, Staff, load_actor

log = logging.getLogger(__name__)
S = TaskStatus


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
                board.transition(task_id, next_status, actor="dispatcher", detail=skipped)
                return
            actor = load_actor(session, reviewer.id)
            project = session.get_one(Project, task.project_id)
            qa_report = next(
                (e.detail for e in reversed(board.events(task_id)) if e.kind == "qa"), ""
            )

        assert task.branch is not None
        prompt = (
            qa_prompt(task, self._staff.diff(project, task.branch))
            if is_qa
            else lead_review_prompt(task, qa_report)
        )
        about = f"{'qa' if is_qa else 'approval'}:{task_id}"
        run = self._staff.consult(actor, prompt, Verdict, about=about, ref=f"origin/{task.branch}")
        verdict = run.require()

        with session_scope(self._engine) as session:
            task = Board(session).get_task(task_id)
            task.cost_usd += run.outcome.cost_usd
            self._apply(session, task, actor, verdict, "qa" if is_qa else "approval", next_status)

    def _apply(
        self,
        session: Session,
        task: Task,
        reviewer: Actor,
        verdict: Verdict,
        kind: str,
        next_status: TaskStatus,
    ) -> None:
        board, name = Board(session), reviewer.label
        assert task.id is not None and task.assignee_id is not None
        if verdict.approved:
            board.log(task, name, kind, verdict.report)
            if kind == "qa" and verdict.checks:
                board.log(task, name, "checks", "\n".join(verdict.checks))
            board.transition(task.id, next_status, actor=name, detail="Approved")
            if next_status is S.AWAITING_SIGNOFF:
                self._put_checks_on_pull_request(session, task)
            return
        task.review_rounds += 1
        board.log(task, name, "feedback", verdict.report)
        if task.review_rounds < self._staff.deps.max_review_rounds:
            board.transition(task.id, S.READY, actor=name, detail="Changes requested")
            return
        reason = f"Sent back {task.review_rounds} times in review"
        board.transition(task.id, S.BLOCKED, actor=name, detail=reason)
        incidents.report(
            session,
            task.assignee_id,
            incidents.REVIEW,
            f"{reason} on task {task.title!r}. Latest feedback: {verdict.report}",
            task_id=task.id,
        )
        assignee = session.get_one(Agent, task.assignee_id)
        ChainOfCommand(session).ask(
            assignee,
            f"{reason}. Latest feedback: {verdict.report}\nHow should this task proceed?",
            task_id=task.id,
        )

    def _put_checks_on_pull_request(self, session: Session, task: Task) -> None:
        """Best effort: the checklist is also in the inbox, so a GitHub failure is not fatal."""
        checks = Board(session).checks(pk(task))
        if not checks or not task.pr_url or task.assignee_id is None:
            return
        author = agent_label(session, task.assignee_id)
        body = f"Task #{task.id}, by {author}.\n\n{task.summary}\n\n{checklist(checks)}"
        try:
            self._staff.deps.github.update_pull_request_body(task.pr_url, body)
        except GitHubError:
            log.warning("Could not add the checklist to %s", task.pr_url, exc_info=True)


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
