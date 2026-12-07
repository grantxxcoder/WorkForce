"""Everything the owner can do: give direction, answer questions, see what needs attention."""

from dataclasses import dataclass
from typing import TypeVar

from sqlmodel import Session, col, select

from workforce.board.service import Board, BoardError, NotFoundError
from workforce.chain import OWNER, ChainOfCommand
from workforce.github.client import ChecksState, GitHubClient
from workforce.models import (
    Brief,
    Directive,
    PlanStatus,
    Question,
    QuestionStatus,
    Task,
    TaskStatus,
    Team,
)
from workforce.training import incidents

P = TypeVar("P", Directive, Brief)

ERROR_REPORT = (
    "ERROR REPORT from the owner. Something is broken: get the cause found and fixed. "
    "Change only what the fix needs.\n\nThe error, word for word:\n{message}"
)


@dataclass(frozen=True)
class Inbox:
    """What is waiting on the owner."""

    questions: list[Question]
    awaiting_signoff: list[Task]
    blocked: list[Task]
    failed_directives: list[Directive]
    failed_briefs: list[Brief]

    @property
    def is_empty(self) -> bool:
        return not (
            self.questions
            or self.awaiting_signoff
            or self.blocked
            or self.failed_directives
            or self.failed_briefs
        )


class OwnerDesk:
    def __init__(self, session: Session) -> None:
        self._session = session

    def direct(self, text: str, *, urgent: bool = False) -> Directive:
        """Ask the Captain for something."""
        directive = Directive(text=text, urgent=urgent)
        self._session.add(directive)
        self._session.flush()
        return directive

    def report_error(self, message: str) -> Directive:
        """Hand the Captain an error to get fixed. It goes ahead of other waiting work."""
        if not message.strip():
            raise BoardError("There is no error message to report")
        return self.direct(ERROR_REPORT.format(message=message.strip()), urgent=True)

    def brief_team(self, team_id: int, text: str) -> Brief:
        """Hand work straight to a team's Lead, bypassing the Captain."""
        if self._session.get(Team, team_id) is None:
            raise NotFoundError(f"Team {team_id} does not exist")
        brief = Brief(team_id=team_id, text=text, created_by=OWNER)
        self._session.add(brief)
        self._session.flush()
        return brief

    def answer(self, question_id: int, text: str) -> Question:
        question = self._session.get(Question, question_id)
        if question is None:
            raise NotFoundError(f"Question {question_id} does not exist")
        if question.recipient_id is not None or question.status is not QuestionStatus.OPEN:
            raise BoardError(f"Question {question_id} is not waiting on the owner")
        ChainOfCommand(self._session).answer(question_id, text, answered_by=OWNER)
        return question

    def approve(self, task_id: int, github: GitHubClient) -> Task:
        """Sign off: merge the task's pull request, then mark the task done."""
        board = Board(self._session)
        task = board.get_task(task_id)
        if task.status is not TaskStatus.AWAITING_SIGNOFF:
            raise BoardError(f"Task {task_id} is {task.status.value}, not awaiting sign-off")
        if not task.pr_url:
            raise BoardError(f"Task {task_id} has no pull request to merge")
        github.merge_pull_request(task.pr_url)
        return board.transition(task_id, TaskStatus.DONE, actor=OWNER, detail="Merged")

    def request_changes(self, task_id: int, feedback: str) -> Task:
        """Send work awaiting sign-off back to its author."""
        board = Board(self._session)
        task = board.get_task(task_id)
        if task.status is not TaskStatus.AWAITING_SIGNOFF:
            raise BoardError(f"Task {task_id} is not awaiting sign-off")
        board.log(task, OWNER, "feedback", feedback)
        if task.assignee_id is not None:
            incidents.report(
                self._session,
                task.assignee_id,
                incidents.REJECTED,
                f"The owner sent back task {task.title!r} after QA and the Lead approved it: "
                f"{feedback}",
                task_id=task_id,
            )
        return board.transition(task_id, TaskStatus.READY, actor=OWNER, detail="Changes requested")

    def cancel(self, task_id: int, reason: str = "") -> Task:
        """Stop a task for good and close any questions still open about it."""
        task = Board(self._session).transition(
            task_id, TaskStatus.CANCELLED, actor=OWNER, detail=reason
        )
        ChainOfCommand(self._session).withdraw_for_task(task_id, reason="Task cancelled")
        return task

    def replan(self, plan_id: int, *, brief: bool = False) -> Directive | Brief:
        """Give a request (or a brief) whose planning failed back to its planner.

        Any questions already answered about it are kept, so nothing has to be asked twice.
        """
        kind = "Brief" if brief else "Request"
        row: Directive | Brief | None = (
            self._session.get(Brief, plan_id) if brief else self._session.get(Directive, plan_id)
        )
        if row is None:
            raise NotFoundError(f"{kind} {plan_id} does not exist")
        if row.status is not PlanStatus.FAILED:
            raise BoardError(
                f"{kind} {plan_id} is {row.status.value}; only failed ones are replanned"
            )
        row.status, row.detail = PlanStatus.OPEN, ""
        self._session.add(row)
        return row

    def withdraw(self, request_id: int) -> Directive:
        """Take back a request that has not been turned into work: still waiting, waiting
        on a question, or failed in planning. Its open questions are closed."""
        directive = self._session.get(Directive, request_id)
        if directive is None:
            raise NotFoundError(f"Request {request_id} does not exist")
        if directive.status is PlanStatus.PLANNED:
            raise BoardError(
                f"Request {request_id} has already been planned; cancel its tasks instead"
            )
        directive.status = PlanStatus.PLANNED
        directive.detail = "Withdrawn by the owner"
        self._session.add(directive)
        ChainOfCommand(self._session).withdraw_for_directive(request_id, reason="Request withdrawn")
        return directive

    def inbox(self) -> Inbox:
        board = Board(self._session)
        waiting_on_answer = select(Question.task_id).where(
            col(Question.status) != QuestionStatus.ANSWERED, col(Question.task_id).is_not(None)
        )
        blocked = self._session.exec(
            select(Task)
            .where(Task.status == TaskStatus.BLOCKED, col(Task.id).not_in(waiting_on_answer))
            .order_by(col(Task.id))
        )
        return Inbox(
            questions=ChainOfCommand(self._session).open_for_owner(),
            # A task whose pull request is still being checked is not his to look at yet.
            awaiting_signoff=[
                task
                for task in board.with_status(TaskStatus.AWAITING_SIGNOFF)
                if task.ci != ChecksState.WAITING
            ],
            blocked=list(blocked),
            failed_directives=self._failed(Directive),
            failed_briefs=self._failed(Brief),
        )

    def _failed(self, model: type[P]) -> list[P]:
        query = select(model).where(model.status == PlanStatus.FAILED).order_by(col(model.id))
        return list(self._session.exec(query))
