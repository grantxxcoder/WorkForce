"""Board rules: who may move a task where, and the audit trail of every change."""

from collections.abc import Sequence

from sqlmodel import Session, col, select

from workforce.labels import agent_label
from workforce.models import Agent, Task, TaskEvent, TaskStatus, Team, utcnow

S = TaskStatus

ALLOWED_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    S.BACKLOG: frozenset({S.READY}),
    S.READY: frozenset({S.IN_PROGRESS, S.BACKLOG}),
    # Straight to done is only for a step of a team's flow. A team's path can switch QA
    # or the Lead off, or put the Lead first (see ``flow``).
    S.IN_PROGRESS: frozenset(
        {S.IN_QA, S.IN_LEAD_REVIEW, S.AWAITING_SIGNOFF, S.BLOCKED, S.READY, S.IN_STEP, S.DONE}
    ),
    S.IN_QA: frozenset({S.IN_LEAD_REVIEW, S.AWAITING_SIGNOFF, S.READY, S.BLOCKED, S.IN_STEP}),
    S.IN_LEAD_REVIEW: frozenset({S.IN_QA, S.AWAITING_SIGNOFF, S.READY, S.BLOCKED, S.IN_STEP}),
    S.IN_STEP: frozenset(
        {S.IN_QA, S.IN_LEAD_REVIEW, S.AWAITING_SIGNOFF, S.IN_STEP, S.READY, S.BLOCKED}
    ),
    S.AWAITING_SIGNOFF: frozenset({S.DONE, S.READY, S.BLOCKED}),
    S.BLOCKED: frozenset({S.READY, S.BACKLOG, S.IN_QA, S.IN_LEAD_REVIEW, S.IN_STEP}),
    S.DONE: frozenset(),
    S.CANCELLED: frozenset(),
}
# A task can be cancelled at any point except while an agent is running it or once done.
for _status in (
    S.BACKLOG, S.READY, S.IN_QA, S.IN_LEAD_REVIEW, S.AWAITING_SIGNOFF, S.BLOCKED, S.IN_STEP
):  # fmt: skip
    ALLOWED_TRANSITIONS[_status] |= {S.CANCELLED}


MAX_RETRIES = 3
"""How many times a blocked task may be retried before it must be cancelled or replaced."""


class BoardError(Exception):
    """A request that breaks a board rule."""


class NotFoundError(BoardError):
    pass


class InvalidTransitionError(BoardError):
    pass


class Board:
    """All task mutations go through here so that every one of them is logged."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_task(self, task_id: int) -> Task:
        task = self._session.get(Task, task_id)
        if task is None:
            raise NotFoundError(f"Task {task_id} does not exist")
        return task

    def list_tasks(self, project_id: int | None = None) -> list[Task]:
        query = select(Task).order_by(col(Task.id))
        if project_id is not None:
            query = query.where(Task.project_id == project_id)
        return list(self._session.exec(query))

    def events(self, task_id: int) -> list[TaskEvent]:
        query = select(TaskEvent).where(TaskEvent.task_id == task_id).order_by(col(TaskEvent.id))
        return list(self._session.exec(query))

    def create_task(
        self,
        *,
        team_id: int,
        title: str,
        description: str = "",
        created_by: str,
        brief_id: int | None = None,
        urgent: bool = False,
        files: Sequence[str] = (),
    ) -> Task:
        team = self._session.get(Team, team_id)
        if team is None:
            raise NotFoundError(f"Team {team_id} does not exist")
        task = Task(
            project_id=team.project_id,
            team_id=team_id,
            title=title,
            description=description,
            created_by=created_by,
            brief_id=brief_id,
            urgent=urgent,
            files=list(files),
        )
        self._session.add(task)
        self._session.flush()
        self.log(task, created_by, "created", title)
        return task

    def assign(self, task_id: int, agent_id: int, *, actor: str) -> Task:
        task = self.get_task(task_id)
        agent = self._session.get(Agent, agent_id)
        if agent is None:
            raise NotFoundError(f"Agent {agent_id} does not exist")
        if agent.team_id != task.team_id:
            raise BoardError(f"{agent.name} is not on the team that owns task {task_id}")
        if task.status in (S.IN_PROGRESS, S.DONE):
            raise BoardError(f"Task {task_id} is {task.status.value}; it cannot be reassigned")
        task.assignee_id = agent_id
        self._touch(task)
        self.log(task, actor, "assigned", agent_label(self._session, agent_id))
        return task

    def transition(self, task_id: int, to: TaskStatus, *, actor: str, detail: str = "") -> Task:
        task = self.get_task(task_id)
        if to not in ALLOWED_TRANSITIONS[task.status]:
            raise InvalidTransitionError(
                f"Task {task_id} cannot move from {task.status.value} to {to.value}"
            )
        if to is S.IN_PROGRESS and task.assignee_id is None:
            raise BoardError(f"Task {task_id} has no assignee")
        previous = task.status
        task.status = to
        task.blocked_reason = detail if to is S.BLOCKED else None
        self._touch(task)
        self.log(task, actor, "status", f"{previous.value} -> {to.value}: {detail}".rstrip(": "))
        return task

    def retry(self, task_id: int, *, actor: str) -> Task:
        """Send a blocked task back to the stage it was blocked in, at most a few times."""
        task = self.get_task(task_id)
        if task.status is not S.BLOCKED:
            raise BoardError(f"Task {task_id} is not blocked")
        retries = sum(event.kind == "retry" for event in self.events(task_id))
        if retries >= MAX_RETRIES:
            raise BoardError(
                f"Task {task_id} has already been retried {retries} times, which is the limit. "
                "Fix the cause and create a new task, or cancel this one."
            )
        self.log(task, actor, "retry", f"{retries + 1} of {MAX_RETRIES}")
        came_from = self.blocked_from(task_id)
        stage: TaskStatus = came_from if came_from in (S.IN_QA, S.IN_LEAD_REVIEW) else S.READY
        if came_from is S.IN_STEP and task.steps_running:
            stage = S.IN_STEP  # the steps it was waiting on are tried again, not the work
        elif stage is S.READY:
            # The work is done again, so every step of its path after it is done again:
            # an approval given before is not kept for work that may change.
            task.steps_done, task.steps_running = [], []
        return self.transition(task_id, stage, actor=actor, detail="Retry")

    def blocked_from(self, task_id: int) -> TaskStatus:
        """The stage a blocked task was in when it got stuck, read from its history."""
        for event in reversed(self.events(task_id)):
            if event.kind == "status" and " -> blocked" in event.detail:
                return S(event.detail.split(" -> ")[0])
        return S.IN_PROGRESS

    def with_status(self, status: TaskStatus) -> list[Task]:
        query = select(Task).where(Task.status == status).order_by(col(Task.id))
        return list(self._session.exec(query))

    def feedback(self, task_id: int) -> list[str]:
        """Review feedback given on this task so far, oldest first."""
        return [event.detail for event in self.events(task_id) if event.kind == "feedback"]

    def checks(self, task_id: int) -> list[str]:
        """What QA last said the owner should check for himself on this task."""
        found = [event.detail for event in self.events(task_id) if event.kind == "checks"]
        return found[-1].splitlines() if found else []

    def release_interrupted(self, *, actor: str) -> int:
        """Block tasks left in progress by a worker that stopped mid-run."""
        stranded = list(self._session.exec(select(Task).where(Task.status == S.IN_PROGRESS)))
        for task in stranded:
            assert task.id is not None
            self.transition(task.id, S.BLOCKED, actor=actor, detail="Worker stopped mid-task")
        return len(stranded)

    def log(self, task: Task, actor: str, kind: str, detail: str = "") -> None:
        assert task.id is not None
        self._session.add(TaskEvent(task_id=task.id, actor=actor, kind=kind, detail=detail))

    def _touch(self, task: Task) -> None:
        task.updated_at = utcnow()
        self._session.add(task)
