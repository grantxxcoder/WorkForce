"""Database tables. The board is the single source of truth for the whole system."""

from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


class TeamType(StrEnum):
    CODE = "code"
    RESEARCH = "research"


class TaskStatus(StrEnum):
    BACKLOG = "backlog"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    IN_REVIEW = "in_review"
    BLOCKED = "blocked"
    DONE = "done"


class Project(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    repo_owner: str
    repo_name: str
    default_branch: str = "main"


class Team(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    type: TeamType
    project_id: int = Field(foreign_key="project.id")
    max_agents: int = 5


class Role(SQLModel, table=True):
    """A reusable template. Agents are named individuals instantiated from a role."""

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    purpose: str
    instructions: str
    output_contract: str = ""
    escalation_rules: str = ""
    allowed_tools: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    write_scope: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    internet: bool = False
    model: str
    task_budget_usd: float = 5.0
    max_turns: int = 40


class Agent(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    personality: str = ""
    role_id: int = Field(foreign_key="role.id")
    team_id: int = Field(foreign_key="team.id")
    is_lead: bool = False


class Task(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    team_id: int = Field(foreign_key="team.id", index=True)
    title: str
    description: str = ""
    status: TaskStatus = Field(default=TaskStatus.BACKLOG, index=True)
    assignee_id: int | None = Field(default=None, foreign_key="agent.id")
    created_by: str
    branch: str | None = None
    pr_url: str | None = None
    blocked_reason: str | None = None
    cost_usd: float = 0.0
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class TaskEvent(SQLModel, table=True):
    """Append-only audit trail of everything that happens to a task."""

    id: int | None = Field(default=None, primary_key=True)
    task_id: int = Field(foreign_key="task.id", index=True)
    actor: str
    kind: str
    detail: str = ""
    created_at: datetime = Field(default_factory=utcnow)
