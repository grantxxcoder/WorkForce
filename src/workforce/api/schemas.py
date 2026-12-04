"""Request and response shapes for the HTTP API."""

from pydantic import BaseModel, Field

from workforce.models import Task, TaskEvent, TaskStatus


class TaskCreate(BaseModel):
    team_id: int
    title: str = Field(min_length=1, max_length=200)
    description: str = ""


class TaskAssign(BaseModel):
    agent_id: int


class TaskTransition(BaseModel):
    status: TaskStatus
    detail: str = ""


class TaskDetail(BaseModel):
    task: Task
    events: list[TaskEvent]


class BoardView(BaseModel):
    project_id: int
    columns: dict[TaskStatus, list[Task]]
