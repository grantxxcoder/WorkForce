"""Waiting for the repository's own checks before the owner is told a task is ready.

GitHub already runs the full suite on every pull request, on a bigger machine than the
one here. This asks it for the answer rather than making the owner read a red tick: a
pull request whose checks fail goes back to its author with the reason, and the owner
hears about a task only once they pass.
"""

import logging
from datetime import timedelta
from functools import partial

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce.board.service import Board
from workforce.db import session_scope
from workforce.github.client import ChecksState, GitHubError
from workforce.models import Task, TaskStatus, pk, utcnow
from workforce.workflows.base import Job, Staff
from workforce.workflows.review import send_back

log = logging.getLogger(__name__)

GITHUB = "GitHub"  # who a decision taken from a pull request's checks is recorded as from


class Integration:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff

    def pending(self, session: Session) -> list[Job]:
        """One job per task whose checks are worth asking about again."""
        due = utcnow() - timedelta(seconds=self._staff.deps.ci_look_seconds)
        waiting = session.exec(
            select(Task)
            .where(Task.status == TaskStatus.AWAITING_SIGNOFF, Task.ci == ChecksState.WAITING)
            .order_by(col(Task.id))
        )
        # No agent runs for any of this, so these jobs never hold an agent up.
        return [
            Job(f"ci:{task.id}", None, partial(self.run, pk(task)))
            for task in waiting
            if task.ci_looked_at is None or task.ci_looked_at <= due
        ]

    def run(self, task_id: int) -> None:
        """Never raises: GitHub being unreachable leaves the task where it is."""
        try:
            self._look(task_id)
        except GitHubError:
            log.warning("Could not read the checks for task %s", task_id, exc_info=True)
            with session_scope(self._engine) as session:
                session.get_one(Task, task_id).ci_looked_at = utcnow()

    def _look(self, task_id: int) -> None:
        with session_scope(self._engine) as session:
            task = session.get_one(Task, task_id)
            if task.status is not TaskStatus.AWAITING_SIGNOFF or not task.pr_url:
                return
            if task.ci_since is None:
                task.ci_since = utcnow()
            pr_url, waited = task.pr_url, utcnow() - task.ci_since

        verdict = self._staff.deps.github.checks_on(pr_url)
        limit = timedelta(minutes=self._staff.deps.ci_wait_minutes)

        with session_scope(self._engine) as session:
            board = Board(session)
            task = session.get_one(Task, task_id)
            task.ci_looked_at = utcnow()
            session.add(task)
            if verdict.state is ChecksState.WAITING:
                if waited < limit:
                    return
                board.log(
                    task,
                    GITHUB,
                    "checks",
                    f"Its checks had not finished after {self._staff.deps.ci_wait_minutes} "
                    f"minutes, so this is being handed over without them. See {pr_url}.",
                )
            elif verdict.state is ChecksState.FAILED:
                task.ci = ""
                rounds = self._staff.deps.max_review_rounds
                send_back(session, task, GITHUB, verdict.report, rounds)
                return
            elif verdict.state is ChecksState.PASSED:
                board.log(task, GITHUB, "checks", "Every check on the pull request passed.")
            task.ci = (
                ChecksState.PASSED if verdict.state is ChecksState.PASSED else ChecksState.NONE
            )
