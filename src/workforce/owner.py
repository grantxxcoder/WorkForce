"""Everything the owner can do: give direction, answer questions, see what needs attention."""

from dataclasses import dataclass, field
from typing import TypeVar

from sqlalchemy import update
from sqlmodel import Session, col, select

from workforce import flow, people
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
    pk,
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
    plans_waiting: list[Brief] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (
            self.questions
            or self.awaiting_signoff
            or self.blocked
            or self.failed_directives
            or self.failed_briefs
            or self.plans_waiting
        )


class OwnerDesk:
    """What one person can ask for and settle. With nobody named it is the host's desk.

    Everyone's desk works the same way; each reaches only what is theirs.
    """

    def __init__(self, session: Session, person_id: int | None = None) -> None:
        self._session = session
        self._person = person_id

    def _mine_task(self, task_id: int) -> None:
        task = self._session.get(Task, task_id)
        if task is not None and not people.owns_team(self._session, self._person, task.team_id):
            raise BoardError(f"Task {task_id} is not yours")

    def _mine_question(self, question: Question) -> bool:
        return people.owns_agent(self._session, self._person, question.asker_id)

    def direct(self, text: str, *, urgent: bool = False) -> Directive:
        """Ask your Captain for something."""
        directive = Directive(text=text, urgent=urgent, person_id=self._person)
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
        if not people.owns_team(self._session, self._person, team_id):
            raise BoardError("That team is not yours")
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
        if not self._mine_question(question):
            raise BoardError(f"Question {question_id} is not yours to answer")
        ChainOfCommand(self._session).answer(question_id, text, answered_by=OWNER)
        return question

    def approve(self, task_id: int, github: GitHubClient) -> Task:
        """Sign off: merge the task's pull request, then mark the task done."""
        board = Board(self._session)
        task = board.get_task(task_id)
        self._mine_task(task_id)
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
        self._mine_task(task_id)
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
        flow.start_over(task)  # its flow's steps are done again next time round
        return board.transition(task_id, TaskStatus.READY, actor=OWNER, detail="Changes requested")

    def cancel(self, task_id: int, reason: str = "") -> Task:
        """Stop a task for good and close any questions still open about it."""
        self._mine_task(task_id)
        board = Board(self._session)
        task = board.transition(task_id, TaskStatus.CANCELLED, actor=OWNER, detail=reason)
        ChainOfCommand(self._session).withdraw_for_task(task_id, reason="Task cancelled")
        # A step of a flow dropped: the work it belongs to carries on without it.
        flow.part_finished(self._session, task, done=False)
        # The work dropped: so are its steps still under way.
        for part in self._session.exec(select(Task).where(Task.step_of == task_id)):
            if part.status not in (TaskStatus.DONE, TaskStatus.CANCELLED, TaskStatus.IN_PROGRESS):
                board.transition(
                    pk(part), TaskStatus.CANCELLED, actor=OWNER, detail="Its work was dropped"
                )
                ChainOfCommand(self._session).withdraw_for_task(pk(part), reason="Task cancelled")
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
        theirs = (
            people.owns_team(self._session, self._person, row.team_id)
            if isinstance(row, Brief)
            else row.person_id == self._person
        )
        if not theirs:
            raise BoardError(f"{kind} {plan_id} is not yours")
        if row.status is not PlanStatus.FAILED:
            raise BoardError(
                f"{kind} {plan_id} is {row.status.value}; only failed ones are replanned"
            )
        row.status, row.detail = PlanStatus.OPEN, ""
        self._session.add(row)
        return row

    def _waiting_plan(self, brief_id: int, plan_round: int | None) -> Brief:
        brief = self._session.get(Brief, brief_id)
        if brief is None:
            raise NotFoundError(f"Brief {brief_id} does not exist")
        if not people.owns_team(self._session, self._person, brief.team_id):
            raise BoardError(f"Brief {brief_id} is not yours")
        if brief.status is not PlanStatus.AWAITING_APPROVAL:
            raise BoardError(f"Brief {brief_id} has no plan waiting for you")
        if plan_round is not None and plan_round != brief.plan_round:
            raise BoardError(
                f"That plan for brief {brief_id} was replaced by a newer one: plan "
                f"{brief_id}.{brief.plan_round}. Look at that one before saying yes or no."
            )
        return brief

    def _settle(self, brief: Brief, status: PlanStatus, detail: str) -> None:
        """Take the brief out of waiting, unless someone else already did: two answers to
        one plan never both count."""
        moved = self._session.execute(
            update(Brief)
            .where(col(Brief.id) == brief.id, col(Brief.status) == PlanStatus.AWAITING_APPROVAL)
            .where(col(Brief.plan_round) == brief.plan_round)
            .values(status=status, detail=detail)
        )
        if moved.rowcount != 1:  # type: ignore[attr-defined]
            raise BoardError(f"Brief {brief.id}'s plan was already settled")
        self._session.refresh(brief)

    def plan_tasks(self, brief_id: int) -> list[Task]:
        query = select(Task).where(Task.brief_id == brief_id, Task.status == TaskStatus.BACKLOG)
        return list(self._session.exec(query.order_by(col(Task.id))))

    def approve_plan(self, brief_id: int, plan_round: int | None = None) -> list[Task]:
        """Yes to a Lead's plan: its tasks start. ``plan_round`` names the plan he saw."""
        brief = self._waiting_plan(brief_id, plan_round)
        self._settle(brief, PlanStatus.PLANNED, "You approved the plan")
        board = Board(self._session)
        tasks = self.plan_tasks(brief_id)
        for task in tasks:
            board.transition(pk(task), TaskStatus.READY, actor=OWNER, detail="Plan approved")
        return tasks

    def redo_plan(self, brief_id: int, feedback: str, plan_round: int | None = None) -> Brief:
        """No to a Lead's plan: its tasks are dropped and the Lead plans again with what
        you said. Those who looked at the request first are not asked again."""
        if not feedback.strip():
            raise BoardError("Say what the Lead should change in the plan")
        brief = self._waiting_plan(brief_id, plan_round)
        self._settle(brief, PlanStatus.OPEN, "Sent back to the Lead to plan again")
        board = Board(self._session)
        for task in self.plan_tasks(brief_id):
            board.transition(pk(task), TaskStatus.CANCELLED, actor=OWNER, detail="Plan redone")
        brief.feedback = feedback.strip()
        self._session.add(brief)
        return brief

    def withdraw(self, request_id: int) -> Directive:
        """Take back a request that has not been turned into work: still waiting, waiting
        on a question, or failed in planning. Its open questions are closed."""
        directive = self._session.get(Directive, request_id)
        if directive is None:
            raise NotFoundError(f"Request {request_id} does not exist")
        if directive.person_id != self._person:
            raise BoardError(f"Request {request_id} is not yours")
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
        mine = {
            team.id for team in self._session.exec(select(Team)) if team.person_id == self._person
        }
        return Inbox(
            questions=[
                question
                for question in ChainOfCommand(self._session).open_for_owner()
                if self._mine_question(question)
            ],
            # A task whose pull request is still being checked is not his to look at yet.
            awaiting_signoff=[
                task
                for task in board.with_status(TaskStatus.AWAITING_SIGNOFF)
                if task.ci != ChecksState.WAITING and task.team_id in mine
            ],
            blocked=[task for task in blocked if task.team_id in mine],
            failed_directives=[
                row for row in self._failed(Directive) if row.person_id == self._person
            ],
            failed_briefs=[row for row in self._failed(Brief) if row.team_id in mine],
            plans_waiting=[
                brief
                for brief in self._session.exec(
                    select(Brief)
                    .where(Brief.status == PlanStatus.AWAITING_APPROVAL)
                    .order_by(col(Brief.id))
                )
                if brief.team_id in mine
            ],
        )

    def _failed(self, model: type[P]) -> list[P]:
        query = select(model).where(model.status == PlanStatus.FAILED).order_by(col(model.id))
        return list(self._session.exec(query))
